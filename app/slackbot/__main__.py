"""Ada's Slack bot (M8).

  python -m app.slackbot run      the bot (`make slack-bot`); Ctrl-C stops it
  python -m app.slackbot check    tokens, channel, membership: read-only (`make slack-check`)
  python -m app.slackbot list     live updates here, no Slack needed (`make updates-list`)
  python -m app.slackbot audit    last audit events WITHOUT message text (`make updates-audit`)

Tokens come only from config `slack_env_file` (default ~/ada/.env).
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from app.config import REPO_ROOT, Settings, load_settings
from app.slackbot.env import (
    APP_TOKEN,
    BOT_TOKEN,
    CHANNEL_ID,
    EnvFileError,
    SlackSecrets,
    load_secrets,
    mask,
    read_env_file,
)
from app.updates.audit import AuditLog
from app.updates.expiry import describe
from app.updates.store import UpdateStore

# What M8 calls (D88): read the channel, post thread replies, hear @mentions and 🔁.
# The read scopes depend on the channel type (D89): public = channels:*, private = groups:*.
BASE_SCOPES = ("app_mentions:read", "chat:write", "reactions:read")
PUBLIC_SCOPES = ("channels:history", "channels:read")
PRIVATE_SCOPES = ("groups:history", "groups:read")
NEEDED_SCOPES = BASE_SCOPES + PRIVATE_SCOPES  # the strict default (slack_require_private)


def needed_scopes(require_private: bool) -> tuple[str, ...]:
    return BASE_SCOPES + (PRIVATE_SCOPES if require_private else PUBLIC_SCOPES)


def secrets_for(settings: Settings) -> SlackSecrets:
    return load_secrets(Path(settings.slack_env_file), settings.slack_channel_id)


def git_ignored(path: Path) -> str:
    """'ignored' / 'NOT IGNORED' / 'outside the repo' for a path near the repo."""
    try:
        rel = path.resolve().relative_to(REPO_ROOT.resolve())
    except ValueError:
        return "outside the repo (can't be committed)"
    r = subprocess.run(["git", "-C", str(REPO_ROOT), "check-ignore", "-q", str(rel)], check=False)
    return "gitignored" if r.returncode == 0 else "NOT IGNORED by git"


def cmd_run(settings: Settings) -> int:
    from app.slackbot.bolt import StartupError, run

    if not settings.slack_enabled:
        print("slack_enabled is false in config.yaml: not starting.")
        return 2
    try:
        secrets = secrets_for(settings)
    except EnvFileError as exc:
        print(f"FAIL {exc}")
        return 2
    if secrets.loose_permissions:
        logging.warning("%s is readable by others: chmod 600 %s", secrets.path, secrets.path)
    try:
        asyncio.run(run(settings, secrets))
    except StartupError as exc:
        print(f"FAIL {exc}")
        return 2
    except Exception as exc:
        from slack_sdk.errors import SlackApiError

        if not isinstance(exc, SlackApiError):
            raise
        print(f"FAIL {_err(exc)}. Run `make slack-check` for details.")
        return 2
    except KeyboardInterrupt:
        pass
    return 0


class Report:
    def __init__(self) -> None:
        self.fails = 0

    def line(self, status: str, what: str) -> None:
        self.fails += status == "FAIL"
        print(f"{status:4} {what}")


def cmd_check(settings: Settings) -> int:
    """Read-only: the env file, then what Slack says about the tokens and the channel."""
    r = Report()
    path = Path(settings.slack_env_file).expanduser()
    r.line("OK" if settings.slack_enabled else "FAIL", f"slack_enabled: {settings.slack_enabled}")
    if not path.is_file():
        r.line("FAIL", f"env file {path}: not found")
        return 1
    values = read_env_file(path)
    for key in (APP_TOKEN, BOT_TOKEN, CHANNEL_ID):
        shown = values.get(key, "") if key == CHANNEL_ID else mask(values.get(key, ""))
        r.line("OK" if values.get(key) else "FAIL", f"{key}: {shown}")
    ignored = git_ignored(path)
    r.line("FAIL" if "NOT" in ignored else "OK", f"env file {path}: {ignored}")
    try:
        secrets = secrets_for(settings)
    except EnvFileError as exc:
        r.line("FAIL", str(exc))
        return 1
    mode = oct(path.stat().st_mode & 0o777)
    if secrets.loose_permissions:
        r.line("WARN", f"env file permissions {mode}: run chmod 600 {path}")
    else:
        r.line("OK", f"env file permissions {mode}")
    asyncio.run(_slack_check(secrets, r, settings.slack_require_private))
    print(f"\n{'PASS' if not r.fails else f'{r.fails} FAIL'}: nothing was posted to Slack.")
    return 1 if r.fails else 0


def _err(exc: Exception) -> str:
    """Slack's error code, plus which scope it wanted when that's the problem."""
    from slack_sdk.errors import SlackApiError

    if isinstance(exc, SlackApiError):
        resp = exc.response
        msg = f"Slack says {resp.get('error')}"
        if resp.get("needed"):
            msg += f" (needs scope: {resp.get('needed')}; token has: {resp.get('provided')})"
        return msg
    return f"{type(exc).__name__}: {exc}"


async def _slack_check(secrets: SlackSecrets, r: Report, require_private: bool = True) -> None:
    """Each Web API call Ada makes, one line each, so a missing scope names itself."""
    from slack_sdk.web.async_client import AsyncWebClient

    web = AsyncWebClient(token=secrets.bot_token)
    ch = secrets.channel_id
    try:  # auth.test needs no scope: is the token valid at all?
        auth = await web.auth_test()
    except Exception as exc:  # bad token, revoked, or no route to slack.com
        r.line("FAIL", f"bot token: {_err(exc)}")
        return
    r.line("OK", f"bot token: @{auth.get('user')} in workspace {auth.get('team')}")
    headers = {str(k).lower(): str(v) for k, v in (auth.headers or {}).items()}
    granted = {x.strip() for x in headers.get("x-oauth-scopes", "").split(",") if x.strip()}
    needed = needed_scopes(require_private)
    if granted:
        missing = sorted(set(needed) - granted)
        if missing:
            r.line("FAIL", f"bot scopes: MISSING {', '.join(missing)} (add, then reinstall)")
        else:
            r.line("OK", f"bot scopes: {', '.join(needed)}")
        r.line("INFO", f"token has: {', '.join(sorted(granted))}")
    else:
        r.line("WARN", "bot scopes: Slack didn't list them; see the lines below")

    try:
        info = (await web.conversations_info(channel=ch)).get("channel") or {}
        r.line("OK", f"channel info (groups:read): #{info.get('name')}")
        priv, member = bool(info.get("is_private")), bool(info.get("is_member"))
        if require_private:
            r.line("OK" if priv else "FAIL", f"channel is private: {priv}")
        else:
            r.line("INFO", f"channel is {'private' if priv else 'public'} "
                   "(allowed: slack_require_private is false, D89)")  # fmt: skip
        r.line("OK" if member else "FAIL", f"Ada is in the channel: {member}")
    except Exception as exc:
        r.line("FAIL", f"channel info: {_err(exc)}")
        if "channels:read" in _err(exc):
            r.line("FAIL", "the channel is PUBLIC: add the bot scope channels:read and reinstall")
    try:
        resp = await web.conversations_members(channel=ch, limit=1000)
        r.line("OK", f"channel members (groups:read): {len(resp.get('members') or [])}")
    except Exception as exc:
        r.line("FAIL", f"channel members: {_err(exc)}")
    try:
        await web.conversations_history(channel=ch, limit=1)
        r.line("OK", "read channel history")
    except Exception as exc:
        r.line("FAIL", f"read history: {_err(exc)}")
    try:
        resp = await AsyncWebClient().apps_connections_open(app_token=secrets.app_token)
        r.line("OK" if resp.get("url") else "FAIL", "app token: Socket Mode connection allowed")
    except Exception as exc:
        r.line("FAIL", f"app token: {_err(exc)}")
    event = "message.groups" if require_private else "message.channels"
    r.line("INFO", f"can't be checked from here: Event Subscriptions must include {event}, "
           "app_mention, reaction_added")  # fmt: skip


def cmd_list(settings: Settings) -> int:
    tz = ZoneInfo(settings.timezone)
    now = datetime.now(tz)
    store = UpdateStore(settings.updates_path)
    live = store.live(now)
    print(f"{len(live)} live update(s) in {settings.updates_dir} "
          f"(index: {settings.updates_index_file})")  # fmt: skip
    for u in live:
        exp = describe(u.last_day_date(), now.date(), "never")
        print(f"- {u.posted_at[:16]}  expires {exp:<14} [{u.expiry_rule}]  {u.summary}")
    return 0


def cmd_audit(settings: Settings, last: int) -> int:
    audit = AuditLog(settings.content_path(settings.slack_audit_file))
    lines = audit.summary_lines(last)
    print(f"last {len(lines)} audit event(s), message text left out:")
    for ln in lines:
        print("  " + ln)
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m app.slackbot")
    ap.add_argument("command", nargs="?", default="run", choices=["run", "check", "list", "audit"])
    ap.add_argument("--last", type=int, default=40, help="audit: how many events")
    args = ap.parse_args(argv)
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    # slack_sdk logs request details at DEBUG only; keep it at INFO so nothing sensitive prints
    logging.getLogger("slack_sdk").setLevel(logging.INFO)
    logging.getLogger("slack_bolt").setLevel(logging.INFO)
    settings = load_settings()
    if args.command == "check":
        return cmd_check(settings)
    if args.command == "list":
        return cmd_list(settings)
    if args.command == "audit":
        return cmd_audit(settings, args.last)
    return cmd_run(settings)


if __name__ == "__main__":
    sys.exit(main())
