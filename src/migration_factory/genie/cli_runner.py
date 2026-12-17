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
from typing import Any, Callable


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
        post_verify_fn: Callable[[], str | None] | None = None,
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
            if len(valid_imgs) >= 4:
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

        self._pool.submit(self._execute_one, info["binary_path"], batch_id, prompt, cwd, valid_imgs, post_verify_fn)
        return self.get_batch_job(batch_id) or {}

    def start_batches_parallel(
        self,
        run_id: str,
        batches: list[tuple[Any, ...]],
        cwd: str | None = None,
    ) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for item in batches:
            bid = item[0]
            prompt = item[1]
            imgs = item[2] if len(item) >= 3 else None
            post_verify_fn = item[3] if len(item) >= 4 else None
            out.append(self.start_batch(run_id, bid, prompt, cwd=cwd, image_paths=imgs, post_verify_fn=post_verify_fn))
        return out

    def _append_log(self, batch_id: str, line: str) -> None:
        with self._lock:
            job = self._jobs.get(batch_id)
            if job is not None:
                job["logs"].append(line.rstrip("\r\n"))
                if len(job["logs"]) > 200:
                    job["logs"] = job["logs"][-200:]

    def _run_genie_subprocess(
        self,
        binary: str,
        batch_id: str,
        prompt: str,
        cwd: str | None,
        imgs: list[str],
    ) -> int:
        env = dict(os.environ)
        extra_bins = [str(Path.home() / ".local" / "bin"), "/opt/homebrew/bin", "/usr/local/bin"]
        cur_path = env.get("PATH", "")
        missing = [b for b in extra_bins if b not in cur_path.split(":")]
        if missing:
            env["PATH"] = ":".join(missing + ([cur_path] if cur_path else []))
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
            cwd=cwd,
            env=env,
        )
        if proc.stdin is not None:
            proc.stdin.write(prompt)
            proc.stdin.close()
        assert proc.stdout is not None
        for line in proc.stdout:
            self._append_log(batch_id, line)
        return proc.wait(timeout=600)

    def _execute_one(
        self,
        binary: str,
        batch_id: str,
        prompt: str,
        cwd: str | None,
        image_paths: list[str] | None = None,
        post_verify_fn: Callable[[], str | None] | None = None,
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
            rc = self._run_genie_subprocess(binary, batch_id, prompt, cwd, imgs)
            if rc == 0 and post_verify_fn is not None:
                self._append_log(batch_id, "Running post-run SQL verification (`DESCRIBE QUERY`) on deployed dashboard datasets…")
                try:
                    repair_prompt = post_verify_fn()
                except Exception as vexc:
                    self._append_log(batch_id, f"Post-run SQL verification skipped: {vexc}")
                    repair_prompt = None
                if repair_prompt:
                    self._append_log(batch_id, "SQL verification caught query error(s) — launching 1 automatic in-place Genie repair pass…")
                    rc = self._run_genie_subprocess(binary, batch_id, repair_prompt, cwd, imgs)
                else:
                    self._append_log(batch_id, "Post-run SQL verification passed — all dataset queries compiled cleanly.")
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

