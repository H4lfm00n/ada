"""What Ada does with each Slack event (SLACK-UPDATES-SPEC sections 1-4), Slack-library free.

The Bolt wiring (app/slackbot/bolt.py) passes raw event dicts to `handle_event`; Slack itself
is behind `SlackPort`, so every rule here is tested with Slack mocked.

    top-level text post by a channel member  -> check -> store -> re-index -> thread confirm
    edit of it                                -> same, re-confirmed (a rejected edit keeps the old)
    delete (or tombstone)                     -> removed + re-indexed
    @Ada pause|resume|status|list|forget      -> commands (members only)
    :repeat: reaction on an update / prompt   -> +30 days
    hourly sweep                              -> expired updates removed, renew prompts posted

Ignored, silently: other channels, non-members (audited without text), bots and apps, thread
replies, messages with files, and posts that @mention Ada (those are commands).
Nothing here reads anything a visitor said: the only text that reaches Slack is built from
content/slack_updates.yaml, staff posts, and the summary of a staff post.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Protocol
from zoneinfo import ZoneInfo

from app.config import Settings
from app.guards.chain import GuardDecision
from app.guards.contacts import ContactAllowlist
from app.killswitch import KillSwitch
from app.updates.audit import AuditLog
from app.updates.expiry import (
    RULE_DEFAULT,
    RULE_RENEWED,
    describe,
    end_of,
    parse_expiry,
)
from app.updates.sanitize import describe_stripped, slack_escape, slack_to_text, strip_unlisted
from app.updates.store import Update, UpdateStore, text_sha, valid_ts
from app.updates.texts import SlackTexts

log = logging.getLogger(__name__)

PERMALINK_RE = re.compile(r"/archives/([A-Z0-9]+)/p(\d{10})(\d{6})")
MAX_LIST = 25


class SlackPort(Protocol):
    """The only ways Ada touches Slack. All of them are scoped to the one channel."""

    channel_id: str

    async def is_member(self, user_id: str) -> bool:
        """Is this user in the channel right now? Errors raise (callers treat as 'no')."""
        ...

    async def reply(self, thread_ts: str, text: str) -> str | None:
        """Post a thread reply under `thread_ts`. Returns the new message's ts."""
        ...

    async def fetch(self, ts: str) -> dict[str, Any] | None:
        """The message with this ts, or None if it's gone. Errors raise."""
        ...

    def permalink(self, ts: str) -> str: ...


class Guarded(Protocol):
    async def check(self, text: str, context: Any = None) -> GuardDecision: ...


class Indexer(Protocol):
    async def rebuild(self, updates: list[Update]) -> int: ...


class Summarizes(Protocol):
    async def summarize(self, text: str) -> str: ...


@dataclass(slots=True)
class Deps:
    settings: Settings
    store: UpdateStore
    indexer: Indexer
    guard: Guarded
    summarizer: Summarizes
    allowlist: ContactAllowlist
    kill: KillSwitch
    audit: AuditLog
    texts: SlackTexts
    port: SlackPort
    bot_user_id: str
    screen_up: Callable[[], Awaitable[bool]] | None = None
    clock: Callable[[], datetime] | None = None


class UpdateService:
    def __init__(self, deps: Deps) -> None:
        self.d = deps
        self.tz = ZoneInfo(deps.settings.timezone)
        self._lock = asyncio.Lock()
        self._mention = f"<@{deps.bot_user_id}>"

    # -- helpers -------------------------------------------------------------------------

    def now(self) -> datetime:
        return (self.d.clock or (lambda: datetime.now(self.tz)))().astimezone(self.tz)

    def _ts_time(self, ts: str) -> datetime:
        return datetime.fromtimestamp(float(ts), self.tz)

    def _expires(self, u: Update) -> str:
        return describe(u.last_day_date(), self.now().date(), self.d.texts.t("never"))

    async def _member(self, user: str | None) -> bool:
        if not user:
            return False
        try:
            return await self.d.port.is_member(user)
        except Exception as exc:  # can't tell = not a member (fail safe)
            log.warning("membership check failed for %s: %s", user, exc)
            return False

    async def _reply(self, thread_ts: str, text: str) -> str | None:
        try:
            return await self.d.port.reply(thread_ts, text)
        except Exception as exc:  # Slack down: the update itself still stands
            log.warning("thread reply failed: %s", exc)
            return None

    async def _reindex(self) -> None:
        await self.d.indexer.rebuild(self.d.store.live(self.now()))

    def _is_update_candidate(self, msg: dict[str, Any]) -> str | None:
        """Why this message can't be an update, or None if it can."""
        if msg.get("bot_id") or msg.get("app_id") or msg.get("subtype") == "bot_message":
            return "bot"
        if not msg.get("user"):
            return "no user"
        ts = str(msg.get("ts", ""))
        if not valid_ts(ts):
            return "no ts"
        if msg.get("thread_ts") and msg["thread_ts"] != ts:
            return "thread reply"
        if msg.get("files"):
            return "files"
        if self._mention in (msg.get("text") or ""):
            return "command"
        return None

    # -- entry point ---------------------------------------------------------------------

    async def handle_event(self, event: dict[str, Any]) -> None:
        """One Slack event. Never raises (a bad event must not stop the bot)."""
        try:
            await self._dispatch(event)
        except Exception:
            log.exception("event %s/%s failed", event.get("type"), event.get("subtype"))

    async def _dispatch(self, event: dict[str, Any]) -> None:
        etype = event.get("type")
        if etype == "reaction_added":
            item = event.get("item") or {}
            if item.get("channel") == self.d.port.channel_id:
                await self.on_reaction(event)
            return
        if event.get("channel") != self.d.port.channel_id:
            return  # Ada reads only her channel
        if etype == "app_mention":
            await self.on_command(event)
        elif etype == "message":
            sub = event.get("subtype")
            if sub is None:
                await self.on_post(event)
            elif sub == "message_changed":
                await self.on_edit(event.get("message") or {}, event.get("event_ts"))
            elif sub == "message_deleted":
                await self.on_delete(str(event.get("deleted_ts", "")), "deleted in Slack")

    # -- posts, edits, deletes -------------------------------------------------------------

    async def on_post(self, msg: dict[str, Any]) -> None:
        if self._is_update_candidate(msg):
            return
        async with self._lock:
            if self.d.store.get(msg["ts"]) is None:  # a retried event is not a second post
                await self._ingest(msg, None, float(msg["ts"]))

    async def on_edit(self, msg: dict[str, Any], event_ts: str | None = None) -> None:
        ts = str(msg.get("ts", ""))
        if msg.get("subtype") == "tombstone":  # parent with replies was deleted
            await self.on_delete(ts, "deleted in Slack")
            return
        if self._is_update_candidate(msg):
            return
        edited = (msg.get("edited") or {}).get("ts") or event_ts or time.time()
        async with self._lock:
            existing = self.d.store.get(ts)
            plain = slack_to_text(msg.get("text", ""))
            if existing and existing.source_sha == text_sha(plain):
                return  # an unfurl, a new thread reply, a re-send: the text didn't change
            await self._ingest(msg, existing, float(edited))

    async def on_delete(self, ts: str, why: str) -> None:
        async with self._lock:
            if not self.d.store.delete(ts):
                return
            await self._reindex()  # no new embeddings needed: works even if Ollama is down
            self.d.audit.write("delete", ts=ts, reason=why)
            log.info("update %s removed (%s)", ts, why)

    async def _ingest(self, msg: dict[str, Any], existing: Update | None, t_event: float) -> None:
        user, ts = str(msg["user"]), str(msg["ts"])
        edit = existing is not None
        if not await self._member(user):
            self.d.audit.write("ignored", user=user, ts=ts, reason="not a channel member")
            return
        plain = slack_to_text(msg.get("text", ""))
        if not plain:
            return
        cleaned = strip_unlisted(plain, self.d.allowlist)
        reject = None
        decision: GuardDecision | None = None
        if cleaned.empty:
            reject = self.d.texts.reason("empty")
        else:
            decision = await self.d.guard.check(cleaned.text)
            if not decision.allowed:
                reject = self._reason(decision)
        if reject:
            key = "reject_edit" if edit else "reject"
            await self._reply(ts, self.d.texts.t(key, reason=reject))
            self.d.audit.write(
                "reject_edit" if edit else "reject", user=user, ts=ts, original=plain,
                code=decision.code if decision else "empty",
                reason=decision.reason if decision else "nothing left after stripping",
            )  # fmt: skip
            return

        posted = datetime.fromisoformat(existing.posted_at) if existing else self._ts_time(ts)
        exp = parse_expiry(plain, posted, self.d.settings.update_default_ttl_days)
        rule, last_day, expires_at = exp.rule, exp.last_day, exp.expires_at
        if existing and existing.expiry_rule == RULE_RENEWED and exp.rule == RULE_DEFAULT:
            rule, last_day = RULE_RENEWED, existing.last_day_date()  # an edit keeps a renewal
            expires_at = existing.expires_dt()
        summary = await self.d.summarizer.summarize(cleaned.text)
        update = Update(
            slack_ts=ts, channel_id=self.d.port.channel_id, author_id=user,
            posted_at=posted.isoformat(timespec="seconds"),
            expires_at=expires_at.isoformat(timespec="seconds") if expires_at else None,
            expiry_rule=rule, last_day=last_day.isoformat() if last_day else None,
            summary=summary, text=cleaned.text, source_sha=text_sha(plain),
            edited_at=self.now().isoformat(timespec="seconds") if edit else None,
        )  # fmt: skip
        self.d.store.save(update)
        try:
            await self._reindex()
        except Exception as exc:  # put things back exactly as they were
            log.error("re-index failed, update %s not saved: %s", ts, exc)
            if existing:
                self.d.store.save(existing)
            else:
                self.d.store.delete(ts)
            await self._reply(ts, self.d.texts.t("index_error"))
            self.d.audit.write("index_error", user=user, ts=ts, reason=str(exc)[:200])
            return
        live_s = round(time.time() - t_event, 2)
        log.info("UPDATE %s %s live in %.1fs (expires %s, %s)", "edit" if edit else "post",
                 ts, live_s, update.last_day or "never", rule)  # fmt: skip
        reply = self.d.texts.t(
            "confirm_edit" if edit else "confirm",
            summary=slack_escape(summary),
            expires=self._expires(update),
        )
        if cleaned.stripped:
            reply += " " + self.d.texts.t("stripped", what=describe_stripped(cleaned.stripped))
        await self._reply(ts, reply)
        self.d.audit.write(
            "edit" if edit else "post", user=user, ts=ts, original=plain, stored=cleaned.text,
            summary=summary, expires=update.last_day or "never", rule=rule,
            stripped=cleaned.stripped, live_s=live_s,
        )  # fmt: skip

    def _reason(self, d: GuardDecision) -> str:
        r = self.d.texts
        if d.stage in ("error", "timeout"):
            return r.reason("guard_error")
        if d.stage == "rules" and d.code == "too_long":
            return r.reason("too_long", max_chars=self.d.settings.update_max_chars)
        if d.stage == "rules" and d.code in ("injection", "blocklist"):
            return r.reason(d.code)
        return r.reason("safety", code=d.code or "unknown")

    # -- reactions -----------------------------------------------------------------------

    async def on_reaction(self, event: dict[str, Any]) -> None:
        if event.get("reaction") != self.d.settings.update_renew_reaction:
            return
        ts = str((event.get("item") or {}).get("ts", ""))
        async with self._lock:
            u = self.d.store.get(ts) or self.d.store.find_by_prompt(ts)
            if u is None or u.permanent or not await self._member(event.get("user")):
                return
            days = self.d.settings.update_default_ttl_days
            today = self.now().date()
            last = max(u.last_day_date() or today, today) + timedelta(days=days)
            renewed = u.with_(
                expiry_rule=RULE_RENEWED, last_day=last.isoformat(),
                expires_at=end_of(last, self.tz).isoformat(timespec="seconds"),
                renew_prompt_ts=None,
            )  # fmt: skip
            self.d.store.save(renewed)
            await self._reindex()  # same text, cached vector: no Ollama call
            await self._reply(u.slack_ts, self.d.texts.t("renewed", expires=self._expires(renewed)))
            self.d.audit.write("renew", user=event.get("user"), ts=u.slack_ts,
                               expires=renewed.last_day, rule=RULE_RENEWED)  # fmt: skip

    # -- sweep, startup --------------------------------------------------------------------

    async def sweep(self) -> None:
        """Drop expired updates; post renew prompts two days before a default expiry."""
        now = self.now()
        async with self._lock:
            gone = [u for u in self.d.store.all() if u.expired(now)]
            for u in gone:
                self.d.store.delete(u.slack_ts)
                self.d.audit.write("expire", ts=u.slack_ts, expires=u.last_day, rule=u.expiry_rule)
            if gone:
                await self._reindex()
                log.info("expired %d update(s)", len(gone))
            before = timedelta(days=self.d.settings.update_renew_before_days)
            for u in self.d.store.live(now):
                exp = u.expires_dt()
                if (
                    exp is None
                    or u.renew_prompt_ts
                    or u.expiry_rule not in (RULE_DEFAULT, RULE_RENEWED)
                    or exp - now > before
                ):
                    continue
                text = self.d.texts.t(
                    "renew_prompt", expires=self._expires(u),
                    days=self.d.settings.update_default_ttl_days,
                )  # fmt: skip
                prompt_ts = await self._reply(u.slack_ts, text)
                if prompt_ts:
                    self.d.store.save(u.with_(renew_prompt_ts=prompt_ts))
                    self.d.audit.write("renew_prompt", ts=u.slack_ts, expires=u.last_day)

    async def start(self) -> None:
        """At bot start: rebuild the index, catch up on edits/deletes missed while off, sweep."""
        async with self._lock:
            await self._reindex()
        for u in self.d.store.all():
            try:
                msg = await self.d.port.fetch(u.slack_ts)
            except Exception as exc:  # can't tell: keep it (the next start tries again)
                log.warning("couldn't check update %s in Slack: %s", u.slack_ts, exc)
                continue
            if msg is None:
                await self.on_delete(u.slack_ts, "deleted while the bot was off")
            else:
                await self.on_edit(msg)
        await self.sweep()

    # -- commands ------------------------------------------------------------------------

    async def on_command(self, event: dict[str, Any]) -> None:
        user = event.get("user")
        if event.get("bot_id") or not await self._member(user):
            return
        thread = str(event.get("thread_ts") or event.get("ts"))
        raw = (event.get("text") or "").replace(self._mention, " ")
        words = raw.split(None, 1)
        cmd = words[0].lower().strip(":,.!") if words else ""
        arg = words[1].strip() if len(words) > 1 else ""
        t = self.d.texts
        if cmd == "pause":
            text = self._pause(slack_to_text(arg), user)
        elif cmd == "resume":
            text = self._resume(user)
        elif cmd == "status":
            text = await self._status()
        elif cmd == "list":
            text = self._list()
        elif cmd == "forget":
            text = await self._forget(arg, user)
        else:
            text = t.t("help")
        await self._reply(thread, text)
        self.d.audit.write("command", user=user, ts=str(event.get("ts")), reason=cmd or "help")

    def _reason_suffix(self, reason: str) -> str:
        return self.d.texts.t("paused_reason", reason=slack_escape(reason)) if reason else ""

    def _pause(self, reason: str, user: str | None) -> str:
        st = self.d.kill.state()
        if st.on:
            return self.d.texts.t("already_paused", reason=self._reason_suffix(st.reason))
        reason = reason or self.d.texts.t("pause_default_reason")
        self.d.kill.set(True, reason[:200], by=f"slack:{user}")
        return self.d.texts.t("paused", reason=self._reason_suffix(reason[:200]))

    def _resume(self, user: str | None) -> str:
        if not self.d.kill.state().on:
            return self.d.texts.t("not_paused")
        st = self.d.kill.set(False, "resumed from Slack", by=f"slack:{user}")
        if st.on:  # config out_of_order or an unreadable file still holds it on
            return self.d.texts.t("still_paused", reason=slack_escape(st.reason))
        return self.d.texts.t("resumed")

    async def _status(self) -> str:
        t = self.d.texts
        st = self.d.kill.state()
        state = t.t("status_paused", reason=slack_escape(st.reason)) if st.on else t.t("status_up")
        screen_up = False
        if self.d.screen_up is not None:
            try:
                screen_up = await self.d.screen_up()
            except Exception:
                screen_up = False
        live = self.d.store.live(self.now())
        dated = sorted((u for u in live if u.expires_at), key=lambda u: u.expires_at or "")
        nxt = (
            t.t(
                "next_item", summary=slack_escape(dated[0].summary), expires=self._expires(dated[0])
            )
            if dated
            else t.t("next_none")
        )
        return t.t(
            "status", state=state, chat_model=self.d.settings.chat_model,
            screen=t.t("screen_online" if screen_up else "screen_offline"),
            count=len(live), next=nxt,
        )  # fmt: skip

    def _list(self) -> str:
        t = self.d.texts
        live = self.d.store.live(self.now())
        if not live:
            return t.t("list_empty")
        lines = [t.t("list_header", count=len(live))]
        for u in live[-MAX_LIST:]:
            link = self.d.port.permalink(u.slack_ts)
            item = t.t("list_item", summary=slack_escape(u.summary), expires=self._expires(u),
                       link=link)  # fmt: skip
            lines.append(item)
        return "\n".join(lines)

    async def _forget(self, arg: str, user: str | None) -> str:
        m = PERMALINK_RE.search(arg)
        if not m:
            return self.d.texts.t("forget_usage")
        channel, ts = m.group(1), f"{m.group(2)}.{m.group(3)}"
        if channel != self.d.port.channel_id or self.d.store.get(ts) is None:
            return self.d.texts.t("forget_missing")
        await self.on_delete(ts, f"forget by {user}")
        return self.d.texts.t("forgotten")
