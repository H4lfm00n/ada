"""content/slack_updates.yaml: Ada's words in the staff channel (designer-owned, M8).

Loaded once at bot start. Every key the bot uses must exist, and each template may only use
the placeholders the bot fills, so a typo fails at startup instead of in front of staff.
"""

from __future__ import annotations

import string
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

# key -> placeholders the bot provides for it
TEMPLATES: dict[str, set[str]] = {
    "confirm": {"summary", "expires"},
    "confirm_edit": {"summary", "expires"},
    "never": set(),
    "stripped": {"what"},
    "reject": {"reason"},
    "reject_edit": {"reason"},
    "index_error": set(),
    "renew_prompt": {"expires", "days"},
    "renewed": {"expires"},
    "paused": {"reason"},
    "paused_reason": {"reason"},
    "pause_default_reason": set(),
    "already_paused": {"reason"},
    "resumed": set(),
    "not_paused": set(),
    "still_paused": {"reason"},
    "status": {"state", "chat_model", "screen", "count", "next"},
    "status_up": set(),
    "status_paused": {"reason"},
    "screen_online": set(),
    "screen_offline": set(),
    "next_none": set(),
    "next_item": {"summary", "expires"},
    "list_header": {"count"},
    "list_item": {"summary", "expires", "link"},
    "list_empty": set(),
    "forgotten": set(),
    "forget_missing": set(),
    "forget_usage": set(),
    "help": set(),
}
REASONS: dict[str, set[str]] = {
    "injection": set(),
    "blocklist": set(),
    "too_long": {"max_chars"},
    "empty": set(),
    "safety": {"code"},
    "guard_error": set(),
}


class TextsError(ValueError):
    pass


def _fields(template: str) -> set[str]:
    return {f for _, f, _, _ in string.Formatter().parse(template) if f}


@dataclass(frozen=True, slots=True)
class SlackTexts:
    templates: dict[str, str]
    reasons: dict[str, str]

    @classmethod
    def load(cls, path: Path) -> SlackTexts:
        try:
            data: Any = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        except (OSError, yaml.YAMLError) as exc:
            raise TextsError(f"{path.name}: {exc}") from exc
        problems: list[str] = []

        def check(where: str, table: dict[str, set[str]], src: Any) -> dict[str, str]:
            out: dict[str, str] = {}
            if not isinstance(src, dict):
                problems.append(f"{where}: missing")
                return out
            for key, allowed in table.items():
                v = src.get(key)
                if not isinstance(v, str):
                    problems.append(f"{where}{key}: missing or not text")
                    continue
                try:
                    extra = _fields(v) - allowed
                except ValueError as exc:
                    problems.append(f"{where}{key}: {exc}")
                    continue
                if extra:
                    problems.append(f"{where}{key}: unknown placeholder(s) {sorted(extra)}")
                out[key] = v
            return out

        templates = check("", TEMPLATES, data)
        reasons = check(
            "reasons.", REASONS, data.get("reasons") if isinstance(data, dict) else None
        )
        if problems:
            raise TextsError(f"{path.name}: " + "; ".join(problems))
        return cls(templates, reasons)

    def t(self, key: str, **values: object) -> str:
        return self.templates[key].format(**values)

    def reason(self, key: str, **values: object) -> str:
        return self.reasons[key].format(**values)
