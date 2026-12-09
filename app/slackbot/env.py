"""~/ada/.env: the Slack tokens and channel ID, read by the bot only (spec 2).

Values never leave this process: not logged, not put in os.environ (so no child process or
crash dump inherits them), and only shown masked ("xoxb-…, 57 chars").
"""

from __future__ import annotations

import re
import stat
from dataclasses import dataclass
from pathlib import Path

APP_TOKEN = "ADA_SLACK_APP_TOKEN"
BOT_TOKEN = "ADA_SLACK_BOT_TOKEN"
CHANNEL_ID = "ADA_SLACK_CHANNEL_ID"
REQUIRED = (APP_TOKEN, BOT_TOKEN, CHANNEL_ID)

_LINE_RE = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*?)\s*$")


class EnvFileError(RuntimeError):
    pass


def read_env_file(path: Path) -> dict[str, str]:
    """KEY=VALUE lines; '#' comments; optional 'export'; single or double quotes stripped."""
    out: dict[str, str] = {}
    for raw in path.read_text(encoding="utf-8").splitlines():
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        m = _LINE_RE.match(raw)
        if not m:
            continue
        key, value = m.group(1), m.group(2)
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        elif " #" in value:
            value = value.split(" #", 1)[0].rstrip()
        out[key] = value
    return out


def mask(value: str) -> str:
    if not value:
        return "(empty)"
    head = value.split("-", 1)[0] + "-" if "-" in value[:6] else value[:2]
    return f"{head}…, {len(value)} chars"


@dataclass(frozen=True, slots=True)
class SlackSecrets:
    app_token: str
    bot_token: str
    channel_id: str
    path: Path
    loose_permissions: bool  # readable by group/others: warn, chmod 600

    def __repr__(self) -> str:  # never print a token by accident
        return (
            f"SlackSecrets(app={mask(self.app_token)}, bot={mask(self.bot_token)}, "
            f"channel={self.channel_id}, path={self.path})"
        )

    __str__ = __repr__


def problems(values: dict[str, str]) -> list[str]:
    """What's wrong with the values, without ever echoing them."""
    out = [f"{k} is missing" for k in REQUIRED if not values.get(k)]
    if values.get(APP_TOKEN) and not values[APP_TOKEN].startswith("xapp-"):
        out.append(f"{APP_TOKEN} should start with xapp- (the App-Level token, Socket Mode)")
    if values.get(BOT_TOKEN) and not values[BOT_TOKEN].startswith("xoxb-"):
        out.append(f"{BOT_TOKEN} should start with xoxb- (the Bot User OAuth token)")
    if values.get(CHANNEL_ID) and not re.fullmatch(r"[CG][A-Z0-9]{6,}", values[CHANNEL_ID]):
        out.append(f"{CHANNEL_ID} should look like C0123ABCD (channel details, About tab)")
    return out


def load_secrets(path: Path, channel_override: str = "") -> SlackSecrets:
    path = path.expanduser()
    if not path.is_file():
        raise EnvFileError(f"{path} not found (copy .env.example there and fill it in)")
    values = read_env_file(path)
    if channel_override:
        values[CHANNEL_ID] = channel_override
    bad = problems(values)
    if bad:
        raise EnvFileError(f"{path}: " + "; ".join(bad))
    mode = path.stat().st_mode
    return SlackSecrets(
        app_token=values[APP_TOKEN],
        bot_token=values[BOT_TOKEN],
        channel_id=values[CHANNEL_ID],
        path=path,
        loose_permissions=bool(mode & (stat.S_IRWXG | stat.S_IRWXO)),
    )
