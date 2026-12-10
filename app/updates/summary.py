"""One sentence for the Slack thread: what Ada will now tell visitors (spec 5).

The chat model sees the update text only (inside <update> tags), with the designer's
prompts/update_summary.md as the system prompt. Same num_ctx as the kiosk so Ollama never
reloads the chat model for this. If the model fails, staff still get a confirmation built
from the update's own first sentence.
"""

from __future__ import annotations

import logging
import re

from app.config import Settings
from app.interfaces import Message
from app.ollama_client import OllamaClient, OllamaError
from app.prompt import split_front_matter

log = logging.getLogger(__name__)

MAX_SUMMARY_CHARS = 220
_UPDATE_TAG_RE = re.compile(r"<\s*/?\s*update\s*>", re.IGNORECASE)


def first_sentence(text: str, limit: int = MAX_SUMMARY_CHARS) -> str:
    one = " ".join(text.split())
    m = re.search(r"(.+?[.!?])(\s|$)", one)
    s = m.group(1) if m else one
    return s if len(s) <= limit else s[: limit - 3].rstrip() + "..."


def tidy(raw: str) -> str:
    """The model's answer -> one plain sentence ending in punctuation."""
    line = next((ln.strip() for ln in raw.strip().splitlines() if ln.strip()), "")
    line = line.strip(" \"'`*")
    s = first_sentence(line)
    if s and s[-1] not in ".!?":
        s += "."
    return s


class Summarizer:
    def __init__(self, client: OllamaClient, settings: Settings) -> None:
        self._client = client
        self._settings = settings
        path = settings.content_path("prompts/update_summary.md")
        self.system = split_front_matter(path.read_text(encoding="utf-8"))[1].strip()

    async def summarize(self, text: str) -> str:
        st = self._settings
        body = _UPDATE_TAG_RE.sub("", text)
        try:
            raw = await self._client.chat(
                st.chat_model,
                [Message("system", self.system), Message("user", f"<update>\n{body}\n</update>")],
                think=st.think,
                options={"num_ctx": st.num_ctx, "temperature": 0.2, "num_predict": 80},
                keep_alive=st.keep_alive,
            )
            s = tidy(raw)
            if s:
                return s
        except OllamaError as exc:
            log.warning("summary failed, using the update's first sentence: %s", exc)
        return first_sentence(text)
