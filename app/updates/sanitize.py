"""Turn a Slack message into the text Ada may know, and make Ada's Slack replies inert.

Incoming (spec 2):
  * Slack markup -> plain text: <https://x|label> -> https://x, <mailto:a@b|a@b> -> a@b,
    <@U123> -> "a lab member" (names stay in Slack), <#C1|name> -> #name, <!here> -> removed,
    &lt; &gt; &amp; unescaped.
  * Phone numbers, emails and links are kept only if they are on the contact allowlist
    (built from lab_docs at `make ingest`). Everything else is replaced by a marker, and the
    caller tells staff what was taken out.

Outgoing: text that came from a post or the model is escaped before Ada posts it, so a
summary can never ping @channel, mention someone, or turn into a link.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from app.guards.contacts import ContactAllowlist, find_contacts
from app.prompt import escape_lab_docs_tags

STRIPPED_MARKER = "[removed]"

_LINK_RE = re.compile(r"<([^<>|]+)(?:\|([^<>]*))?>")


def _markup(m: re.Match[str]) -> str:
    target, label = m.group(1), m.group(2)
    if target.startswith("@"):  # user mention: no names or IDs in Ada's knowledge
        return "a lab member"
    if target.startswith("#"):  # channel
        return f"#{label}" if label else ""
    if target.startswith("!"):  # @here, @channel, dates, user groups
        if target.startswith("!date^") and label:
            return label
        return ""
    if target.startswith("mailto:"):
        return target[len("mailto:") :]
    if target.startswith("tel:"):
        return label or target[len("tel:") :]
    return target  # a link: keep the URL itself, the allowlist decides


def slack_to_text(text: str) -> str:
    """Slack's message markup -> the plain text a person wrote."""
    out = _LINK_RE.sub(_markup, text or "")
    out = out.replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")
    out = re.sub(r"[ \t]+", " ", out)
    out = re.sub(r"\n{3,}", "\n\n", out)
    return out.strip()


@dataclass(slots=True)
class Cleaned:
    text: str
    stripped: list[str] = field(default_factory=list)  # kinds taken out: phone, email, url, ...

    @property
    def empty(self) -> bool:
        return not re.sub(re.escape(STRIPPED_MARKER), "", self.text).strip(" \t\n.,;:-()")


def strip_unlisted(text: str, allowlist: ContactAllowlist) -> Cleaned:
    """Replace every contact the allowlist doesn't hold with a marker (longest first)."""
    bad = [c for c in find_contacts(text) if not allowlist.allows(c)]
    out = text
    for c in sorted(bad, key=lambda c: len(c.raw), reverse=True):
        out = out.replace(c.raw, STRIPPED_MARKER)
    # Belt and braces: an update can never open or close the prompt's docs block.
    out = escape_lab_docs_tags(out)
    return Cleaned(out.strip(), [("link" if c.kind in ("url", "domain") else c.kind) for c in bad])


def describe_stripped(kinds: list[str]) -> str:
    """['phone', 'link', 'link'] -> 'a phone number and 2 links'."""
    names = {"phone": ("a phone number", "phone numbers"), "email": ("an email", "emails"),
             "link": ("a link", "links")}  # fmt: skip
    parts = []
    for kind in ("phone", "email", "link"):
        n = kinds.count(kind)
        if n:
            one, many = names[kind]
            parts.append(one if n == 1 else f"{n} {many}")
    if len(parts) <= 1:
        return "".join(parts)
    return ", ".join(parts[:-1]) + " and " + parts[-1]


def slack_escape(text: str) -> str:
    """Make post- or model-derived text inert in a Slack message (no pings, no links)."""
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
