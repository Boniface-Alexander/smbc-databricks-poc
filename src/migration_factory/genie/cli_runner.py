"""
Headless Databricks Genie Code CLI Runner (`genie exec`) with bounded parallel batch execution & live log streaming.

Auto-detects whether the official Databricks Genie Code CLI (`genie`) is installed locally.
When present (and signed in via `databricks auth login`), allows UI buttons to execute `/importBI`
batches directly in the background without switching browser tabs. When absent, the UI falls back
seamlessly to Copy Command + Open in Databricks.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def _safe_exists(path: str | None) -> bool:
    if not path:
        return False
    try:
        return Path(path).exists()
    except OSError:
        return False


def detect_genie_cli() -> dict[str, Any]:
    """Detects local Databricks Genie Code CLI, Databricks CLI, and hosted Databricks App runtime."""
    hosted_app = bool(os.environ.get("DATABRICKS_APP_NAME") or os.environ.get("DATABRICKS_APP_PORT"))
    candidates = [
        shutil.which("genie"),
        shutil.which("genie-code"),
        str(Path.home() / ".local" / "bin" / "genie"),
        str(Path.home() / ".databricks" / "bin" / "genie"),
    ]
    binary = "" if hosted_app else next((c for c in candidates if _safe_exists(c)), "")
    dbx_candidates = [shutil.which("databricks"), "/opt/homebrew/bin/databricks", "/usr/local/bin/databricks", str(Path.home() / ".local" / "bin" / "databricks")]
    dbx_cli = "" if hosted_app else next((c for c in dbx_candidates if _safe_exists(c)), "")
    return {
        "installed": bool(binary) and not hosted_app,
        "hosted_databricks_app": hosted_app,
        "binary_path": binary,
        "databricks_cli_installed": bool(dbx_cli),
        "install_command": "curl -fsSL https://github.com/databricks/genie-code-cli/releases/latest/download/install.sh | bash",
        "login_command": "databricks auth login --host https://<your-workspace>",
    }


class GenieCliRunner:
    """Thread-safe background job runner for `genie exec` across single or parallel bulk batches."""

    def __init__(self, max_concurrent: int = 3) -> None:
        self._lock = threading.Lock()
        self._jobs: dict[str, dict[str, Any]] = {}
        self._pool = ThreadPoolExecutor(max_workers=max(1, max_concurrent))

    def get_batch_job(self, batch_id: str) -> dict[str, Any] | None:
        with self._lock:
            job = self._jobs.get(batch_id)
            return dict(job) if job else None

    def get_run_jobs(self, run_id: str) -> dict[str, dict[str, Any]]:
        with self._lock:
            return {
                bid: dict(j)
                for bid, j in self._jobs.items()
                if j.get("run_id") == run_id
            }

    def start_batch(self, run_id: str, batch_id: str, prompt: str, cwd: str | None = None) -> dict[str, Any]:
        info = detect_genie_cli()
        if not info["installed"]:
            raise RuntimeError(
                "Databricks Genie Code CLI (`genie`) is not installed on this host. "
                f"Install via `{info['install_command']}` and authenticate with `databricks auth login`, "
                "or click Copy Command + Open in Databricks."
            )

        now = datetime.now(timezone.utc).isoformat()
        with self._lock:
            existing = self._jobs.get(batch_id)
            if existing and existing.get("status") in ("queued", "running"):
                return dict(existing)
            self._jobs[batch_id] = {
                "run_id": run_id,
                "batch_id": batch_id,
                "status": "queued",
                "logs": [f"[{now}] Queued `genie exec` for batch {batch_id}…"],
                "exit_code": None,
                "started_at": now,
                "finished_at": None,
            }

        self._pool.submit(self._execute_one, info["binary_path"], batch_id, prompt, cwd)
        return self.get_batch_job(batch_id) or {}

    def start_batches_parallel(self, run_id: str, batches: list[tuple[str, str]], cwd: str | None = None) -> list[dict[str, Any]]:
        return [self.start_batch(run_id, bid, prompt, cwd=cwd) for bid, prompt in batches]

    def _append_log(self, batch_id: str, line: str) -> None:
        with self._lock:
            job = self._jobs.get(batch_id)
            if job is not None:
                job["logs"].append(line.rstrip("\r\n"))
                if len(job["logs"]) > 200:
                    job["logs"] = job["logs"][-200:]

    def _execute_one(self, binary: str, batch_id: str, prompt: str, cwd: str | None) -> None:
        with self._lock:
            if batch_id in self._jobs:
                self._jobs[batch_id]["status"] = "running"
        self._append_log(batch_id, f"Starting: {binary} exec --approve-for-me --skip-git-repo-check <prompt> < /dev/null")
        try:
            env = dict(os.environ)
            extra_bins = [str(Path.home() / ".local" / "bin"), "/opt/homebrew/bin", "/usr/local/bin"]
            cur_path = env.get("PATH", "")
            missing = [b for b in extra_bins if b not in cur_path.split(":")]
            if missing:
                env["PATH"] = ":".join(missing + ([cur_path] if cur_path else []))
            proc = subprocess.Popen(
                [
                    binary,
                    "exec",
                    "--approve-for-me",
                    "--skip-git-repo-check",
                    "--color",
                    "never",
                    prompt,
                ],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                cwd=cwd,
                env=env,
            )
            assert proc.stdout is not None
            for line in proc.stdout:
                self._append_log(batch_id, line)
            rc = proc.wait(timeout=600)
            finished = datetime.now(timezone.utc).isoformat()
            with self._lock:
                if batch_id in self._jobs:
                    self._jobs[batch_id]["exit_code"] = rc
                    self._jobs[batch_id]["status"] = "succeeded" if rc == 0 else "failed"
                    self._jobs[batch_id]["finished_at"] = finished
            self._append_log(batch_id, f"Completed with exit code {rc}.")
        except Exception as exc:
            finished = datetime.now(timezone.utc).isoformat()
            self._append_log(batch_id, f"Error executing Genie Code CLI: {exc}")
            with self._lock:
                if batch_id in self._jobs:
                    self._jobs[batch_id]["exit_code"] = -1
                    self._jobs[batch_id]["status"] = "failed"
                    self._jobs[batch_id]["finished_at"] = finished

