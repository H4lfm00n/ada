"""Local audit log of everything the Slack bot did (spec 2): who, when, original text, what
was stored, and the expiry. JSONL, 0600, on the GB10 only.

The original text can hold the very phone number that was stripped, which is why this file
is local and private and why `make updates-audit` prints it without any text.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

# Fields `summary_lines` may print (never text).
_SAFE = ("at", "event", "user", "ts", "rule", "expires", "stripped", "reason", "code", "live_s")


class AuditLog:
    def __init__(self, path: Path) -> None:
        self.path = path

    def write(self, event: str, **data: Any) -> None:
        record = {"at": datetime.now(UTC).isoformat(timespec="seconds"), "event": event, **data}
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with contextlib.suppress(OSError):
                os.chmod(self.path.parent, 0o700)
            fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            with os.fdopen(fd, "a", encoding="utf-8") as f:
                f.write(json.dumps(record, ensure_ascii=False) + "\n")
        except OSError as exc:  # never let logging stop the bot
            log.error("audit log write failed: %s", exc)

    def records(self) -> list[dict[str, Any]]:
        if not self.path.is_file():
            return []
        out = []
        for line in self.path.read_text(encoding="utf-8").splitlines():
            with contextlib.suppress(ValueError):
                out.append(json.loads(line))
        return out

    def summary_lines(self, last: int = 40) -> list[str]:
        """The last N events, without any message text (safe to paste into a chat)."""
        lines = []
        for r in self.records()[-last:]:
            parts = [f"{k}={r[k]}" for k in _SAFE if r.get(k) not in (None, "", [])]
            lines.append(" ".join(parts))
        return lines
