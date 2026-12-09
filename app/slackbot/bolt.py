"""The Slack side of M8: Socket Mode (one outbound websocket, no public URL), Bolt handlers
that pass events to UpdateService, and the Web API calls Ada is allowed to make.

Allowed calls (spec 0.5): read membership/history/info of ONE channel (public or private,
D89); post thread replies in it. Nothing else is called, and no code path here can reach a
visitor's words: this process never opens transcripts, the kiosk, or the chat pipeline.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import signal
from dataclasses import dataclass
from typing import Any

import httpx
from slack_bolt.adapter.socket_mode.async_handler import AsyncSocketModeHandler
from slack_bolt.async_app import AsyncApp
from slack_sdk.web.async_client import AsyncWebClient

from app.config import LOOPBACK_HOSTS, Settings
from app.guards import load_allowlist
from app.killswitch import KillSwitch
from app.lines import LineBook
from app.ollama_client import OllamaClient
from app.slackbot.env import SlackSecrets
from app.updates.audit import AuditLog
from app.updates.feed import UpdatesIndexer
from app.updates.safety import build_update_guard
from app.updates.service import Deps, UpdateService
from app.updates.store import UpdateStore
from app.updates.summary import Summarizer
from app.updates.texts import SlackTexts

log = logging.getLogger(__name__)


class StartupError(RuntimeError):
    pass


class WebPort:
    """SlackPort over the Web API, pinned to one channel."""

    def __init__(self, web: AsyncWebClient, channel_id: str, team_url: str) -> None:
        self.web = web
        self.channel_id = channel_id
        self.team_url = team_url if team_url.endswith("/") else team_url + "/"

    async def is_member(self, user_id: str) -> bool:
        cursor = None
        while True:
            resp = await self.web.conversations_members(
                channel=self.channel_id, limit=1000, cursor=cursor
            )
            if user_id in (resp.get("members") or []):
                return True
            cursor = (resp.get("response_metadata") or {}).get("next_cursor")
            if not cursor:
                return False

    async def reply(self, thread_ts: str, text: str) -> str | None:
        resp = await self.web.chat_postMessage(
            channel=self.channel_id, thread_ts=thread_ts, text=text,
            unfurl_links=False, unfurl_media=False,
        )  # fmt: skip
        return resp.get("ts")

    async def fetch(self, ts: str) -> dict[str, Any] | None:
        resp = await self.web.conversations_history(
            channel=self.channel_id, latest=ts, oldest=ts, inclusive=True, limit=1
        )
        for m in resp.get("messages") or []:
            if m.get("ts") == ts and m.get("subtype") != "tombstone":
                return dict(m)
        return None

    def permalink(self, ts: str) -> str:
        return f"{self.team_url}archives/{self.channel_id}/p{ts.replace('.', '')}"


def screen_check(settings: Settings) -> Any:
    host = settings.kiosk_host if settings.kiosk_host in LOOPBACK_HOSTS else "127.0.0.1"
    url = f"http://{host}:{settings.kiosk_port}/healthz"

    async def up() -> bool:
        try:
            async with httpx.AsyncClient(timeout=1.5) as c:
                return (await c.get(url)).status_code == 200
        except httpx.HTTPError:
            return False

    return up


@dataclass(slots=True)
class ChannelInfo:
    bot_user_id: str
    bot_name: str
    team: str
    team_url: str
    channel_name: str
    is_private: bool
    bot_in_channel: bool
    members: int


async def channel_info(web: AsyncWebClient, channel_id: str) -> ChannelInfo:
    auth = await web.auth_test()
    info = (await web.conversations_info(channel=channel_id)).get("channel") or {}
    members = 0
    cursor = None
    while True:
        resp = await web.conversations_members(channel=channel_id, limit=1000, cursor=cursor)
        members += len(resp.get("members") or [])
        cursor = (resp.get("response_metadata") or {}).get("next_cursor")
        if not cursor:
            break
    return ChannelInfo(
        bot_user_id=str(auth.get("user_id")),
        bot_name=str(auth.get("user")),
        team=str(auth.get("team")),
        team_url=str(auth.get("url") or ""),
        channel_name=str(info.get("name", "?")),
        is_private=bool(info.get("is_private")),
        bot_in_channel=bool(info.get("is_member")),
        members=members,
    )


def require_safe_channel(info: ChannelInfo, require_private: bool = True) -> None:
    """Refuse to start unless Ada is in the channel, and (if configured) it's private.

    PM 2026-12-09 (D89): the channel stays public, so config `slack_require_private` is
    false; channel membership is still checked on every post and command.
    """
    if require_private and not info.is_private:
        raise StartupError(
            f"#{info.channel_name} is not private and slack_require_private is true: make it "
            "private, or set slack_require_private: false (PM decision), then start again."
        )
    if not info.bot_in_channel:
        raise StartupError(f"Ada isn't in #{info.channel_name}: /invite @{info.bot_name} there.")


def build_service(
    settings: Settings,
    ollama: OllamaClient,
    port: WebPort,
    bot_user_id: str,
) -> UpdateService:
    lines = LineBook.from_settings(settings)
    allowlist, warnings = load_allowlist(settings, lines)
    for w in warnings:
        log.warning("contact allowlist: %s", w)
    return UpdateService(
        Deps(
            settings=settings,
            store=UpdateStore(settings.updates_path),
            indexer=UpdatesIndexer(
                ollama, settings.embed_model, settings.updates_index_path, settings.keep_alive
            ),
            guard=build_update_guard(settings, ollama),
            summarizer=Summarizer(ollama, settings),
            allowlist=allowlist,
            kill=KillSwitch.from_settings(settings),
            audit=AuditLog(settings.content_path(settings.slack_audit_file)),
            texts=SlackTexts.load(settings.content_path("content/slack_updates.yaml")),
            port=port,
            bot_user_id=bot_user_id,
            screen_up=screen_check(settings),
        )
    )


async def run(settings: Settings, secrets: SlackSecrets) -> None:
    """The bot process: connect, catch up, then handle events + an hourly sweep forever."""
    web = AsyncWebClient(token=secrets.bot_token)
    info = await channel_info(web, secrets.channel_id)
    require_safe_channel(info, settings.slack_require_private)
    log.info("connected as @%s to #%s (%s, %s, %d members)", info.bot_name, info.channel_name,
             "private" if info.is_private else "PUBLIC", info.team, info.members)  # fmt: skip

    async with OllamaClient.from_settings(settings) as ollama:
        port = WebPort(web, secrets.channel_id, info.team_url)
        service = build_service(settings, ollama, port, info.bot_user_id)
        app = AsyncApp(client=web, request_verification_enabled=False)

        @app.event("message")
        async def _message(event: dict[str, Any]) -> None:
            await service.handle_event(event)

        @app.event("app_mention")
        async def _mention(event: dict[str, Any]) -> None:
            await service.handle_event(event)

        @app.event("reaction_added")
        async def _reaction(event: dict[str, Any]) -> None:
            await service.handle_event(event)

        handler = AsyncSocketModeHandler(app, secrets.app_token)
        await handler.connect_async()
        log.info("Socket Mode connected; catching up on edits/deletes")
        await service.start()
        log.info("ready: %d live update(s)", len(service.d.store.live(service.now())))

        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            with contextlib.suppress(NotImplementedError):
                loop.add_signal_handler(sig, stop.set)
        try:
            while not stop.is_set():
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(stop.wait(), timeout=settings.update_sweep_s)
                if not stop.is_set():
                    try:
                        await service.sweep()
                    except Exception:
                        log.exception("expiry sweep failed (tries again next hour)")
        finally:
            await handler.close_async()
            log.info("Slack bot stopped")
