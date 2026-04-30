"""JSON-backed state store for processed/failed/skipped videos.

Single file at <data_dir>/state.json; loaded fully into memory on each access.
For our scale (low hundreds of bvids/year) this is fine; if it grows, swap to sqlite.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

DEFAULT_RETRY_BACKOFF = timedelta(days=7)
MAX_ATTEMPTS = 3


def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


class State:
    def __init__(self, path: Path):
        self.path = path
        self._data: dict[str, Any] = self._load()

    def _load(self) -> dict[str, Any]:
        if not self.path.exists():
            return {"last_run": None, "processed": {}, "failed": {}, "skipped": {}}
        try:
            return json.loads(self.path.read_text())
        except json.JSONDecodeError:
            # Don't blow up on a corrupt file; back it up and start fresh.
            backup = self.path.with_suffix(".corrupt.json")
            self.path.rename(backup)
            return {"last_run": None, "processed": {}, "failed": {}, "skipped": {}}

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._data, indent=2, ensure_ascii=False))
        tmp.replace(self.path)

    # ─── queries ──────────────────────────────────────────────────────────

    def is_processed(self, bvid: str) -> bool:
        return bvid in self._data["processed"]

    def is_skipped(self, bvid: str) -> bool:
        return bvid in self._data["skipped"]

    def should_retry(self, bvid: str) -> bool:
        """True if bvid is in failed and eligible to retry now."""
        rec = self._data["failed"].get(bvid)
        if not rec:
            return True  # never tried — caller should attempt
        if rec.get("attempts", 0) >= MAX_ATTEMPTS:
            return False
        next_retry = rec.get("next_retry_after")
        if next_retry and datetime.fromisoformat(next_retry) > datetime.now(timezone.utc).astimezone():
            return False
        return True

    def is_giving_up(self, bvid: str) -> bool:
        rec = self._data["failed"].get(bvid)
        return bool(rec and rec.get("attempts", 0) >= MAX_ATTEMPTS)

    def get_processed(self, bvid: str) -> dict | None:
        return self._data["processed"].get(bvid)

    # ─── mutations ────────────────────────────────────────────────────────

    def mark_processed(
        self,
        bvid: str,
        *,
        notebook_id: str,
        report_path: str,
        title: str = "",
        up_name: str = "",
    ) -> None:
        self._data["processed"][bvid] = {
            "ingested_at": _now_iso(),
            "notebook_id": notebook_id,
            "report_path": report_path,
            "title": title,
            "up_name": up_name,
            "pushed_at": None,
        }
        # Clear from failed if recovering.
        self._data["failed"].pop(bvid, None)

    def mark_pushed(self, bvid: str) -> None:
        rec = self._data["processed"].get(bvid)
        if rec:
            rec["pushed_at"] = _now_iso()

    def mark_failed(self, bvid: str, error: str) -> None:
        rec = self._data["failed"].get(bvid, {"first_seen": _now_iso(), "attempts": 0})
        rec["attempts"] = rec.get("attempts", 0) + 1
        rec["last_error"] = error
        rec["last_attempt_at"] = _now_iso()
        rec["next_retry_after"] = (
            datetime.now(timezone.utc).astimezone() + DEFAULT_RETRY_BACKOFF
        ).isoformat(timespec="seconds")
        self._data["failed"][bvid] = rec

    def mark_skipped(self, bvid: str, reason: str) -> None:
        self._data["skipped"][bvid] = {"reason": reason, "seen_at": _now_iso()}

    def reset(self, bvid: str) -> bool:
        """Remove bvid from all buckets so it can be reprocessed. Returns True if anything removed."""
        removed = False
        for bucket in ("processed", "failed", "skipped"):
            if bvid in self._data[bucket]:
                del self._data[bucket][bvid]
                removed = True
        return removed

    def set_last_run(self) -> None:
        self._data["last_run"] = _now_iso()

    def list_bucket(self, bucket: str) -> dict[str, Any]:
        if bucket not in ("processed", "failed", "skipped"):
            raise ValueError(f"unknown bucket: {bucket}")
        return dict(self._data[bucket])
