"""The updates index: what the kiosk searches next to lab_docs (M8).

Written by the Slack bot (`UpdatesIndexer.rebuild`) after every post, edit, delete, renewal
and expiry sweep: data/rag/updates.json, atomically, with one vector per live update.
Read by the kiosk (`UpdatesFeed.entries`) on every search: a stat call, re-parsed only when
the file changed, so a new update is answerable on the next question with no restart.

Fail safe on the kiosk side: a missing, unreadable or wrong-model file means "no updates"
(lab_docs still work), and an update past its expiry is never served, even if the bot is
down and hasn't swept it yet.
"""

from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.ollama_client import OllamaClient
from app.rag.ingest import DocChunk
from app.rag.store import IndexedChunk, normalize
from app.updates.store import Update, text_sha

log = logging.getLogger(__name__)

FEED_FORMAT = 1
UPDATE_TITLE = "Staff update"


@dataclass(frozen=True, slots=True)
class UpdateChunk(DocChunk):
    """A staff update in the retriever: a DocChunk that knows when it was posted and expires."""

    posted_at: str = ""  # ISO 8601, lab time zone
    expires_at: str = ""  # ISO 8601, "" = never


def update_chunk(u: Update) -> UpdateChunk:
    return UpdateChunk(
        id=f"update:{u.slack_ts}",
        source_file=f"update-{u.slack_ts}",
        title=UPDATE_TITLE,
        heading=UPDATE_TITLE,
        text=u.text,
        last_updated=u.posted_at[:10],
        posted_at=u.posted_at,
        expires_at=u.expires_at or "",
    )


class UpdatesIndexer:
    """Bot side: embed the live updates and write the index (vectors reused when unchanged)."""

    def __init__(self, client: OllamaClient, embed_model: str, path: Path, keep_alive: str) -> None:
        self._client = client
        self.embed_model = embed_model
        self.path = path
        self.keep_alive = keep_alive

    def _cached_vectors(self) -> dict[str, list[float]]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if data.get("embed_model") != self.embed_model:
                return {}
            return {u["sha"]: u["vector"] for u in data.get("updates", [])}
        except (OSError, ValueError, KeyError, TypeError):
            return {}

    async def rebuild(self, updates: list[Update]) -> int:
        """Write the index for exactly these updates. Returns how many were embedded anew."""
        cache = self._cached_vectors()
        chunks = [update_chunk(u) for u in updates]
        shas = [text_sha(c.embed_text) for c in chunks]
        todo = [i for i, s in enumerate(shas) if s not in cache]
        if todo:
            vecs = await self._client.embed(
                self.embed_model, [chunks[i].embed_text for i in todo], keep_alive=self.keep_alive
            )
            if len(vecs) != len(todo):
                raise RuntimeError(f"asked for {len(todo)} embeddings, got {len(vecs)}")
            for i, v in zip(todo, vecs, strict=True):
                cache[shas[i]] = normalize(v)
        rows = []
        dims = 0
        for u, c, s in zip(updates, chunks, shas, strict=True):
            vec = cache[s]
            dims = dims or len(vec)
            rows.append({
                "ts": u.slack_ts, "sha": s, "posted_at": c.posted_at,
                "expires_at": c.expires_at, "text": c.text, "vector": [round(x, 6) for x in vec],
            })  # fmt: skip
        data = {
            "format": FEED_FORMAT,
            "embed_model": self.embed_model,
            "dims": dims,
            "built_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "updates": rows,
        }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".json.tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f)
        os.replace(tmp, self.path)  # atomic: the kiosk never reads half a file
        return len(todo)


class UpdatesFeed:
    """Kiosk side: the live update chunks, re-read whenever the index file changes."""

    def __init__(self, path: Path, embed_model: str, clock: Any = None) -> None:
        self.path = path
        self.embed_model = embed_model
        self._clock = clock or (lambda: datetime.now(UTC))
        self._key: tuple[int, int, int] | None = None
        self._entries: list[IndexedChunk] = []
        self.problem: str = ""  # last reason the feed is empty, for logs and health

    def _load(self) -> list[IndexedChunk]:
        data = json.loads(self.path.read_text(encoding="utf-8"))
        if data.get("format") != FEED_FORMAT:
            raise ValueError(f"format {data.get('format')}, expected {FEED_FORMAT}")
        if data.get("embed_model") != self.embed_model:
            raise ValueError(
                f"built with {data.get('embed_model')}, config says {self.embed_model} "
                "(restart `make slack-bot` to rebuild)"
            )
        out = []
        for r in data.get("updates", []):
            chunk = UpdateChunk(
                id=f"update:{r['ts']}", source_file=f"update-{r['ts']}", title=UPDATE_TITLE,
                heading=UPDATE_TITLE, text=str(r["text"]), last_updated=str(r["posted_at"])[:10],
                posted_at=str(r["posted_at"]), expires_at=str(r.get("expires_at") or ""),
            )  # fmt: skip
            out.append(IndexedChunk(chunk, [float(x) for x in r["vector"]]))
        return out

    def entries(self) -> list[IndexedChunk]:
        try:
            st = self.path.stat()
        except FileNotFoundError:
            self._key, self._entries, self.problem = None, [], ""
            return []
        except OSError as exc:
            self.problem = f"can't stat {self.path.name}: {exc}"
            return []
        key = (st.st_ino, st.st_mtime_ns, st.st_size)
        if key != self._key:
            try:
                self._entries, self.problem = self._load(), ""
                log.info("staff updates: %d loaded from %s", len(self._entries), self.path.name)
            except (OSError, ValueError, KeyError, TypeError) as exc:
                self._entries, self.problem = [], f"{self.path.name} unusable: {exc}"
                log.error("staff updates OFF: %s", self.problem)
            self._key = key
        now = self._clock()
        return [e for e in self._entries if not _expired(e.chunk, now)]


def _expired(chunk: DocChunk, now: datetime) -> bool:
    exp = getattr(chunk, "expires_at", "")
    return bool(exp) and now >= datetime.fromisoformat(exp)
