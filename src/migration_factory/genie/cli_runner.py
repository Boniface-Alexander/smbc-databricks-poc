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

from migration_factory.config import MAX_CLI_ATTACHED_IMAGES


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
    auth_configured = (
        not hosted_app
        and _safe_exists(str(Path.home() / ".databrickscfg"))
        and _safe_exists(str(Path.home() / ".genie" / "config.toml"))
    )
    return {
        "installed": bool(binary) and not hosted_app,
        "hosted_databricks_app": hosted_app,
        "binary_path": binary,
        "databricks_cli_installed": bool(dbx_cli),
        "auth_configured": auth_configured,
        "install_command": "curl -fsSL https://github.com/databricks/genie-code-cli/releases/latest/download/install.sh | bash",
        "login_command": "databricks auth login --host https://<your-workspace>",
    }


def _detect_blocked_cli_output(logs: list[str]) -> str | None:
    """Detects headless `genie exec` outputs that stopped on a blocking question without creating objects."""
    # Ignore the runner's own header lines so prompt echoes/setup notes aren't misread
    body_lines = [
        ln.strip()
        for ln in logs[-50:]
        if ln.strip()
        and not ln.startswith("[")
        and not ln.startswith("Attaching ")
        and not ln.startswith("Starting:")
    ]
    if not body_lines:
        return None
    tail_lower = "\n".join(body_lines).lower()
    for marker in ("migration is blocked", "no resources were changed", "no resources were created", "no changes were made"):
        if marker in tail_lower:
            return f"Genie CLI halted without modifying resources ('{marker}')."
    last_non_empty = body_lines[-1].lower()
    if last_non_empty.endswith("?") and any(
        q in tail_lower for q in ("should i ", "would you like me to", "wait for access", "please confirm")
    ):
        return "Genie CLI paused with a question instead of completing deployment."
    return None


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

    def start_batch(
        self,
        run_id: str,
        batch_id: str,
        prompt: str,
        cwd: str | None = None,
        image_paths: list[str] | None = None,
    ) -> dict[str, Any]:
        info = detect_genie_cli()
        if not info["installed"]:
            raise RuntimeError(
                "Databricks Genie Code CLI (`genie`) is not installed on this host. "
                f"Install via `{info['install_command']}` and authenticate with `databricks auth login`, "
                "or click Copy Command + Open in Databricks."
            )

        valid_imgs: list[str] = []
        for p in image_paths or []:
            if p and _safe_exists(p) and p not in valid_imgs:
                valid_imgs.append(p)
            if len(valid_imgs) >= MAX_CLI_ATTACHED_IMAGES:
                break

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
                "attached_images": [Path(p).name for p in valid_imgs],
                "exit_code": None,
                "started_at": now,
                "finished_at": None,
            }

        self._pool.submit(self._execute_one, info["binary_path"], batch_id, prompt, cwd, valid_imgs)
        return self.get_batch_job(batch_id) or {}

    def start_batches_parallel(
        self,
        run_id: str,
        batches: list[tuple[str, str]] | list[tuple[str, str, list[str]]],
        cwd: str | None = None,
    ) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for item in batches:
            bid = item[0]
            prompt = item[1]
            imgs = item[2] if len(item) >= 3 else None  # type: ignore[misc]
            out.append(self.start_batch(run_id, bid, prompt, cwd=cwd, image_paths=imgs))
        return out

    def _append_log(self, batch_id: str, line: str) -> None:
        with self._lock:
            job = self._jobs.get(batch_id)
            if job is not None:
                job["logs"].append(line.rstrip("\r\n"))
                if len(job["logs"]) > 200:
                    job["logs"] = job["logs"][-200:]

    def _execute_one(
        self,
        binary: str,
        batch_id: str,
        prompt: str,
        cwd: str | None,
        image_paths: list[str] | None = None,
    ) -> None:
        with self._lock:
            if batch_id in self._jobs:
                self._jobs[batch_id]["status"] = "running"
        imgs = [p for p in (image_paths or []) if p and _safe_exists(p)]
        if imgs:
            self._append_log(batch_id, f"Attaching {len(imgs)} visual reference image(s) via -i: {', '.join(Path(p).name for p in imgs)}")
        img_summary = " ".join(f"-i {Path(p).name}" for p in imgs)
        self._append_log(
            batch_id,
            f"Starting: {binary} exec --approve-for-me --skip-git-repo-check {img_summary + ' ' if img_summary else ''}-- - (prompt via stdin)",
        )
        try:
            env = dict(os.environ)
            env.setdefault("PYTHONUTF8", "1")
            env.setdefault("PYTHONIOENCODING", "utf-8")
            extra_bins = [str(Path.home() / ".local" / "bin")]
            if os.name == "nt":
                extra_bins.extend([
                    str(Path.home() / "AppData" / "Local" / "Programs" / "Genie" / "bin"),
                    str(Path.home() / ".genie" / "packages" / "standalone" / "current" / "bin"),
                ])
            else:
                extra_bins.extend(["/opt/homebrew/bin", "/usr/local/bin"])
            cur_path = env.get("PATH", "")
            path_parts = cur_path.split(os.pathsep) if cur_path else []
            missing = [b for b in extra_bins if b not in path_parts and _safe_exists(b)]
            if missing:
                env["PATH"] = os.pathsep.join(missing + path_parts)
            cmd = [
                binary,
                "exec",
                "--approve-for-me",
                "--skip-git-repo-check",
                "--color",
                "never",
            ]
            for img_p in imgs:
                cmd.extend(["-i", img_p])
            # `--` ends variadic `-i <FILE>...` so `-` is parsed as [PROMPT] and read from stdin cleanly
            cmd.extend(["--", "-"])
            proc = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                cwd=cwd,
                env=env,
            )
            if proc.stdin is not None:
                proc.stdin.write(prompt)
                proc.stdin.close()
            assert proc.stdout is not None
            for line in proc.stdout:
                self._append_log(batch_id, line)
            rc = proc.wait(timeout=600)
            finished = datetime.now(timezone.utc).isoformat()
            blocked_reason: str | None = None
            with self._lock:
                if batch_id in self._jobs:
                    if rc == 0:
                        blocked_reason = _detect_blocked_cli_output(self._jobs[batch_id]["logs"])
                    self._jobs[batch_id]["exit_code"] = rc
                    self._jobs[batch_id]["status"] = "failed" if (rc != 0 or blocked_reason) else "succeeded"
                    self._jobs[batch_id]["finished_at"] = finished
            if blocked_reason:
                self._append_log(batch_id, f"Flagged: {blocked_reason}")
            self._append_log(batch_id, f"Completed with exit code {rc}.")
        except Exception as exc:
            finished = datetime.now(timezone.utc).isoformat()
            self._append_log(batch_id, f"Error executing Genie Code CLI: {exc}")
            with self._lock:
                if batch_id in self._jobs:
                    self._jobs[batch_id]["exit_code"] = -1
                    self._jobs[batch_id]["status"] = "failed"
                    self._jobs[batch_id]["finished_at"] = finished

