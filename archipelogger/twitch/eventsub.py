"""Receive Twitch chat messages and Channel Points redemptions over an EventSub WebSocket.

Twitch sends a welcome with a session id; subscriptions must be created for that session
(through the Helix API) within 10 seconds. Twitch then sends notifications, keepalives
when it is quiet, and a reconnect URL before it moves the session elsewhere. The client
must send nothing itself (only pong replies to Twitch's pings, which aiohttp does).
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

import aiohttp

from .auth import TwitchAuthError
from .chat import API_BASE, TwitchChatClient, TwitchError

log = logging.getLogger(__name__)

EVENTSUB_URL = "wss://eventsub.wss.twitch.tv/ws"
KEEPALIVE_MARGIN = 10  # seconds of silence tolerated beyond Twitch's keepalive interval


@dataclass(frozen=True)
class Subscription:
    type: str
    condition: dict[str, str]
    version: str = "1"
    # Shown if Twitch refuses this subscription.
    purpose: str = ""


class EventSubError(Exception):
    pass


class EventSubClient:
    """Keeps an EventSub session open and hands each notification to `on_notification`.

    `subscriptions` is called on every new session (it may look up ids, create the
    Channel Points reward...) and returns what to subscribe to.
    """

    def __init__(self, chat: TwitchChatClient,
                 subscriptions: Callable[[aiohttp.ClientSession], Awaitable[list[Subscription]]],
                 on_notification: Callable[[str, dict[str, Any]], Awaitable[None]],
                 url: str = EVENTSUB_URL, api_base: str = API_BASE) -> None:
        self.chat = chat
        self.subscriptions = subscriptions
        self.on_notification = on_notification
        self.url = url
        self.api_base = api_base
        self._seen: deque[str] = deque(maxlen=200)  # Twitch may deliver a message twice
        self._problem: str | None = None
        self._subscribed = False

    async def run(self, http: aiohttp.ClientSession) -> None:
        delay = 2
        while True:
            self._subscribed = False
            try:
                await self._session(http)
            except TwitchAuthError as exc:
                self._report(str(exc))
                delay = 60  # waiting for a new sign-in
            except EventSubError as exc:
                self._report(str(exc))
            except (TwitchError, aiohttp.ClientError, asyncio.TimeoutError, OSError) as exc:
                self._report(f"Twitch connection problem: {exc or type(exc).__name__}")
            if self._subscribed:
                delay = 2  # it worked for a while: reconnect quickly
            await asyncio.sleep(delay)
            delay = min(delay * 2, 120)

    def _report(self, problem: str) -> None:
        if problem != self._problem:
            log.error("Twitch chat commands and traps: %s", problem)
            self._problem = problem
        else:
            log.debug("%s", problem)

    async def _session(self, http: aiohttp.ClientSession) -> None:
        ws = await http.ws_connect(self.url, autoping=True, heartbeat=None)
        try:
            session = await self._welcome(ws)
            await self._subscribe(http, session["id"])
            self._subscribed = True
            if self._problem:
                log.info("Twitch chat commands and traps are working again")
                self._problem = None
            keepalive = session.get("keepalive_timeout_seconds") or 10
            while True:
                message = await self._next(ws, keepalive)
                mtype = message["metadata"].get("message_type")
                if mtype == "notification":
                    await self._dispatch(message)
                elif mtype == "session_reconnect":
                    # Open the new connection first; the subscriptions move with the session.
                    new = await http.ws_connect(message["payload"]["session"]["reconnect_url"],
                                                autoping=True, heartbeat=None)
                    try:
                        session = await self._welcome(new)
                    except BaseException:
                        await new.close()
                        raise
                    await ws.close()
                    ws = new
                    keepalive = session.get("keepalive_timeout_seconds") or keepalive
                    log.debug("Moved to a new Twitch EventSub connection")
                elif mtype == "revocation":
                    sub = message["payload"].get("subscription") or {}
                    raise EventSubError(f"Twitch stopped sending {sub.get('type')} "
                                        f"({sub.get('status')}); sign in again if this repeats")
        finally:
            await ws.close()

    async def _welcome(self, ws: aiohttp.ClientWebSocketResponse) -> dict[str, Any]:
        message = await self._next(ws, 10)
        if message["metadata"].get("message_type") != "session_welcome":
            raise EventSubError("Twitch did not send a welcome")
        return message["payload"]["session"]

    async def _next(self, ws: aiohttp.ClientWebSocketResponse, keepalive: float) -> dict[str, Any]:
        while True:
            try:
                msg = await ws.receive(timeout=keepalive + KEEPALIVE_MARGIN)
            except asyncio.TimeoutError:
                raise EventSubError("Twitch went quiet; reconnecting") from None
            if msg.type == aiohttp.WSMsgType.TEXT:
                try:
                    data = json.loads(msg.data)
                except ValueError:
                    continue
                if isinstance(data, dict) and isinstance(data.get("metadata"), dict):
                    return data
                continue
            if msg.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSING,
                            aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.ERROR):
                raise EventSubError(f"Twitch closed the connection (code {ws.close_code})")

    async def _dispatch(self, message: dict[str, Any]) -> None:
        message_id = message["metadata"].get("message_id")
        if message_id in self._seen:
            return
        self._seen.append(message_id)
        payload = message.get("payload") or {}
        sub_type = (payload.get("subscription") or {}).get("type", "")
        try:
            await self.on_notification(sub_type, payload.get("event") or {})
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("Handling a Twitch %s notification failed", sub_type)

    async def _subscribe(self, http: aiohttp.ClientSession, session_id: str) -> None:
        wanted = await self.subscriptions(http)
        if not wanted:
            raise EventSubError("nothing to listen to")
        ok = 0
        for sub in wanted:
            body = {"type": sub.type, "version": sub.version, "condition": sub.condition,
                    "transport": {"method": "websocket", "session_id": session_id}}
            for attempt in range(2):
                headers, _ = await self.chat._headers(http, force_refresh=attempt > 0)
                async with http.post(f"{self.api_base}/eventsub/subscriptions", json=body,
                                     headers=headers) as resp:
                    status, text = resp.status, await resp.text()
                if status == 401 and attempt == 0:
                    continue
                break
            if status in (200, 202, 409):
                ok += 1
            elif status in (401, 403):
                log.error("Twitch refused to let archipelogger %s. Sign in to Twitch again on the "
                          "Twitch tab to give it permission. (%s)", sub.purpose or sub.type, text[:200])
            else:
                log.error("Could not subscribe to Twitch %s: HTTP %s %s", sub.type, status, text[:200])
        if not ok:
            raise EventSubError("Twitch accepted none of the subscriptions")
