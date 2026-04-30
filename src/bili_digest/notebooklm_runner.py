"""Subprocess wrapper around the `notebooklm` CLI (notebooklm-py PyPI package).

We intentionally don't `import notebooklm` — the CLI is the contract. The CLI is
already structured for scripting (`--json` everywhere, stable exit codes), and
keeping it a subprocess means a notebooklm-py bug can't crash our long-running
ingest loop.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path


class NotebookLMError(RuntimeError):
    pass


@dataclass
class GenerateReportResult:
    notebook_id: str
    artifact_id: str
    report_path: Path


class NotebookLMRunner:
    def __init__(
        self,
        *,
        profile: str | None = None,
        source_wait_timeout: int = 600,
        artifact_wait_timeout: int = 900,
    ):
        if not shutil.which("notebooklm"):
            raise NotebookLMError(
                "`notebooklm` CLI not found. `uv sync` should install it via notebooklm-py."
            )
        self.profile = profile
        self.source_wait_timeout = source_wait_timeout
        self.artifact_wait_timeout = artifact_wait_timeout

    # ─── public API ───────────────────────────────────────────────────────

    def auth_check(self) -> tuple[bool, str]:
        """Returns (ok, message). Doesn't raise."""
        try:
            out = self._run(["auth", "check", "--json"], json_out=True)
        except NotebookLMError as e:
            return False, str(e)
        if not isinstance(out, dict):
            return False, f"unexpected auth-check output: {out!r}"

        # notebooklm-py uses {"status": "ok" | "error", "checks": {...}}
        # Older / variant builds may use "ok" / "authenticated" / "logged_in".
        status = out.get("status")
        ok = (
            status == "ok"
            or bool(out.get("ok") or out.get("authenticated") or out.get("logged_in"))
        )
        # Build a compact summary for the doctor row.
        if ok:
            details = out.get("details") or {}
            account = details.get("account") or details.get("email") or ""
            summary = f"ok ({account})" if account else "ok"
        else:
            summary = json.dumps(out, ensure_ascii=False)[:200]
        return ok, summary

    def generate_briefing(
        self,
        *,
        title: str,
        source_path: Path,
        out_report: Path,
        report_prompt: str,
        report_format: str = "briefing-doc",
    ) -> GenerateReportResult:
        """Full per-video pipeline: create → source add → source wait → generate → download.

        Idempotent at the per-call level (a fresh notebook each time). For wholesale
        retry, the caller deletes the previous notebook out of band.
        """
        # 1. create notebook
        created = self._run(["create", title, "--json"], json_out=True)
        notebook_id = self._extract_id(created, prefer="id")
        if not notebook_id:
            raise NotebookLMError(f"create did not return a notebook id: {created!r}")

        try:
            # 2. add source (file or URL — auto-detected by notebooklm)
            added = self._run(
                ["source", "add", str(source_path), "-n", notebook_id, "--json"],
                json_out=True,
            )
            source_id = self._extract_id(added, prefer="id")
            if not source_id:
                raise NotebookLMError(f"source add did not return an id: {added!r}")

            # 3. wait for source to finish indexing
            self._run(
                [
                    "source", "wait", source_id,
                    "-n", notebook_id,
                    "--timeout", str(self.source_wait_timeout),
                ],
                json_out=False,
            )

            # 4. generate report (block until done — easier than polling task_id ourselves)
            gen_out = self._run(
                [
                    "generate", "report",
                    "--format", report_format,
                    "--append", report_prompt,
                    "-n", notebook_id,
                    "--wait",
                    "--retry", "3",
                    "--json",
                ],
                json_out=True,
                timeout=self.artifact_wait_timeout + 60,
            )
            artifact_id = self._extract_id(gen_out, prefer="artifact_id")
            if not artifact_id:
                raise NotebookLMError(f"generate report did not return artifact_id: {gen_out!r}")

            # 5. download
            out_report.parent.mkdir(parents=True, exist_ok=True)
            self._run(
                [
                    "download", "report", str(out_report),
                    "-n", notebook_id,
                    "-a", artifact_id,
                    "--force",
                ],
                json_out=False,
            )

            if not out_report.exists() or out_report.stat().st_size == 0:
                raise NotebookLMError(f"download report produced no file at {out_report}")

            return GenerateReportResult(
                notebook_id=notebook_id,
                artifact_id=artifact_id,
                report_path=out_report,
            )
        except Exception:
            # On failure, leave the notebook for forensics — `bili-digest gc` cleans up later.
            raise

    # ─── primitives ───────────────────────────────────────────────────────

    def _run(
        self,
        args: list[str],
        *,
        json_out: bool,
        timeout: int = 300,
    ):
        cmd = ["notebooklm"]
        if self.profile:
            cmd += ["-p", self.profile]
        cmd += args

        env = dict(os.environ)
        if self.profile:
            env["NOTEBOOKLM_PROFILE"] = self.profile

        try:
            cp = subprocess.run(
                cmd, capture_output=True, text=True, timeout=timeout, env=env, check=True
            )
        except subprocess.CalledProcessError as e:
            stderr = (e.stderr or "").strip()[:600]
            stdout = (e.stdout or "").strip()[:300]
            raise NotebookLMError(
                f"notebooklm {' '.join(args[:2])} failed (rc={e.returncode}): "
                f"{stderr or stdout or '<no output>'}"
            ) from e
        except subprocess.TimeoutExpired as e:
            raise NotebookLMError(f"notebooklm {' '.join(args[:2])} timed out after {timeout}s") from e

        if not json_out:
            return cp.stdout

        text = cp.stdout.strip()
        if not text:
            raise NotebookLMError(f"notebooklm {' '.join(args[:2])} returned empty stdout")
        try:
            return json.loads(text)
        except json.JSONDecodeError as e:
            # CLI sometimes prints status lines before the JSON; try last line.
            for line in reversed(text.splitlines()):
                line = line.strip()
                if line.startswith("{") or line.startswith("["):
                    try:
                        return json.loads(line)
                    except json.JSONDecodeError:
                        pass
            raise NotebookLMError(f"notebooklm {' '.join(args[:2])} non-JSON output: {text[:300]}") from e

    @staticmethod
    def _extract_id(payload, *, prefer: str) -> str | None:
        """Best-effort id extraction across CLI variants.

        Tries a list of likely keys, supports both flat dicts and nested {"data": {...}}.
        """
        if not isinstance(payload, dict):
            return None

        candidates = [prefer, "id", "notebook_id", "artifact_id", "source_id", "task_id"]
        for key in candidates:
            if key in payload and isinstance(payload[key], str):
                return payload[key]
        # Nested under 'data'
        data = payload.get("data")
        if isinstance(data, dict):
            for key in candidates:
                if key in data and isinstance(data[key], str):
                    return data[key]
        # Nested under 'artifact' / 'source' / 'notebook'
        for sub_key in ("artifact", "source", "notebook"):
            sub = payload.get(sub_key)
            if isinstance(sub, dict):
                for key in ("id", prefer):
                    if key in sub and isinstance(sub[key], str):
                        return sub[key]
        return None
