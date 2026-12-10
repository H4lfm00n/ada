"""Live staff updates on disk: data/updates/<slack ts>.md, Markdown with YAML front matter.

Local only (gitignored, like transcripts): folder 0700, files 0600. One file per Slack
message, named by its timestamp, so an edit overwrites and a delete removes exactly one file.
Only the checked, cleaned text is stored here; the original goes to the audit log.
"""

from __future__ import annotations

import contextlib
import hashlib
import logging
import os
import re
from dataclasses import asdict, dataclass, replace
from datetime import date, datetime
from pathlib import Path
from typing import Any

import yaml

from app.updates.expiry import RULE_PERMANENT

log = logging.getLogger(__name__)

_TS_RE = re.compile(r"^\d{6,12}\.\d{1,9}$")
_FRONT_RE = re.compile(r"\A---\n(.*?)\n---\n?(.*)\Z", re.DOTALL)


def text_sha(text: str) -> str:
    return hashlib.sha256(text.strip().encode("utf-8")).hexdigest()


def valid_ts(ts: str) -> bool:
    return bool(_TS_RE.match(ts or ""))


@dataclass(frozen=True, slots=True)
class Update:
    slack_ts: str  # the message's ts: its id in the channel
    channel_id: str
    author_id: str
    posted_at: str  # ISO 8601, lab time zone
    expires_at: str | None  # ISO 8601 (midnight after last_day), None = never
    expiry_rule: str
    last_day: str | None  # YYYY-MM-DD, None = never
    summary: str
    text: str  # what Ada knows: Slack markup removed, unlisted contacts stripped
    source_sha: str  # sha256 of the plain original text: tells a real edit from a re-send
    edited_at: str | None = None
    renew_prompt_ts: str | None = None  # the "react to keep it" message, once posted

    @property
    def permanent(self) -> bool:
        return self.expiry_rule == RULE_PERMANENT or self.expires_at is None

    def expires_dt(self) -> datetime | None:
        return datetime.fromisoformat(self.expires_at) if self.expires_at else None

    def last_day_date(self) -> date | None:
        return date.fromisoformat(self.last_day) if self.last_day else None

    def expired(self, now: datetime) -> bool:
        exp = self.expires_dt()
        return exp is not None and now >= exp

    def with_(self, **changes: Any) -> Update:
        return replace(self, **changes)

    # -- file format ---------------------------------------------------------------------

    def to_markdown(self) -> str:
        meta = {k: v for k, v in asdict(self).items() if k != "text"}
        front = yaml.safe_dump(meta, sort_keys=False, allow_unicode=True).strip()
        return f"---\n{front}\n---\n{self.text.strip()}\n"

    @classmethod
    def from_markdown(cls, raw: str) -> Update:
        m = _FRONT_RE.match(raw)
        if not m:
            raise ValueError("no front matter")
        meta = yaml.safe_load(m.group(1)) or {}
        if not isinstance(meta, dict):
            raise ValueError("front matter is not a mapping")
        fields = {f for f in cls.__dataclass_fields__ if f != "text"}
        data = {k: (None if v is None else str(v)) for k, v in meta.items() if k in fields}
        return cls(text=m.group(2).strip(), **data)


class UpdateStore:
    def __init__(self, folder: Path) -> None:
        self.folder = folder

    def _path(self, ts: str) -> Path:
        if not valid_ts(ts):  # the ts becomes a file name: never let it be a path
            raise ValueError(f"not a Slack timestamp: {ts!r}")
        return self.folder / f"{ts}.md"

    def save(self, update: Update) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        with contextlib.suppress(OSError):
            os.chmod(self.folder, 0o700)
        path = self._path(update.slack_ts)
        tmp = path.with_suffix(".md.tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(update.to_markdown())
        os.replace(tmp, path)

    def get(self, ts: str) -> Update | None:
        if not valid_ts(ts):
            return None
        path = self._path(ts)
        if not path.is_file():
            return None
        try:
            return Update.from_markdown(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError, yaml.YAMLError) as exc:
            log.error("unreadable update %s (%s)", path.name, exc)
            return None

    def delete(self, ts: str) -> bool:
        if not valid_ts(ts):
            return False
        try:
            self._path(ts).unlink()
            return True
        except FileNotFoundError:
            return False

    def all(self) -> list[Update]:
        """Every readable update, oldest first. An unreadable file is logged and skipped."""
        if not self.folder.is_dir():
            return []
        out = []
        for path in sorted(self.folder.glob("*.md")):
            u = self.get(path.stem)
            if u is not None:
                out.append(u)
        return sorted(out, key=lambda u: float(u.slack_ts))

    def live(self, now: datetime) -> list[Update]:
        return [u for u in self.all() if not u.expired(now)]

    def find_by_prompt(self, ts: str) -> Update | None:
        return next((u for u in self.all() if u.renew_prompt_ts == ts), None)
