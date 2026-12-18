"""Post events to Twitch chat through the Helix Send Chat Message API."""

from __future__ import annotations

import asyncio
import logging
import time
from collections import deque
from collections.abc import Awaitable, Callable
from typing import Any

import aiohttp

from ..config import TwitchConfig
from ..events import Event, EventKind
from ..formatter import emoji_for, format_event, primary_category
from ..parser import Session
from .auth import AUTH_BASE, TokenStore, TwitchAuth, TwitchAuthError

log = logging.getLogger(__name__)

API_BASE = "https://api.twitch.tv/helix"
MAX_MESSAGE_LEN = 500
SEPARATOR = " | "
WINDOW_SECONDS = 30
TEST_MESSAGE = "archipelogger is connected ✔"
PERMISSION_RECHECK_SECONDS = 600
MAX_MODERATION_PAGES = 50
# Text anyone in the multiworld can write. Only posted when relay_chat is on.
CHAT_KINDS = frozenset({EventKind.CHAT, EventKind.SERVER_CHAT})
# Never posted: free-form server text such as command results.
NEVER_POSTED = frozenset({EventKind.OTHER})


class TwitchError(Exception):
    pass


class ChannelNotAllowed(TwitchError):
    """The signed-in account neither owns nor moderates the target channel."""


def neutralize(message: str) -> str:
    """Make sure a message can never be read as a chat command ("/ban", ".timeout"...)."""
    stripped = message.lstrip()
    # "!" too: our posts must never trigger a chat bot's command (ours or another bot's).
    if stripped[:1] in ("/", ".", "\\", "!"):
        return "▸ " + stripped
    return stripped


class RateLimiter:
    """Twitch chat limits, with a safety margin. Going over gets a bot ignored for an hour.

    Regular accounts: 20 messages per 30s and 1 per second. Moderators, VIPs and the
    broadcaster: 100 per 30s. archipelogger only posts as the channel owner or a moderator,
    so the sink uses the moderator limits; the regular ones remain for completeness.
    """

    def __init__(self, moderator: bool = True, clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep) -> None:
        self.limit = 90 if moderator else 18
        self.min_interval = 0.35 if moderator else 1.1
        self.clock = clock
        self.sleep = sleep
        self.sent: deque[float] = deque()

    async def acquire(self) -> None:
        while True:
            now = self.clock()
            while self.sent and now - self.sent[0] >= WINDOW_SECONDS:
                self.sent.popleft()
            wait = 0.0
            if len(self.sent) >= self.limit:
                wait = self.sent[0] + WINDOW_SECONDS - now
            elif self.sent and now - self.sent[-1] < self.min_interval:
                wait = self.sent[-1] + self.min_interval - now
            if wait <= 0:
                self.sent.append(now)
                return
            await self.sleep(wait)


def build_messages(lines: list[str], max_messages: int, max_len: int = MAX_MESSAGE_LEN) -> list[str]:
    """Pack lines into as few chat messages as possible; summarize what does not fit."""
    lines = [_truncate(line, max_len) for line in lines if line.strip()]
    messages: list[str] = []
    current = ""
    used = 0
    for i, line in enumerate(lines):
        candidate = f"{current}{SEPARATOR}{line}" if current else line
        if len(candidate) <= max_len:
            current, used = candidate, i + 1
            continue
        if len(messages) + 1 >= max_messages:
            break
        messages.append(current)
        current, used = line, i + 1
    if current:
        messages.append(current)
    left = len(lines) - used
    if left > 0:
        suffix = f"{SEPARATOR}(+{left} more)"
        last = messages[-1]
        while len(last) + len(suffix) > max_len and SEPARATOR in last:
            last = last.rsplit(SEPARATOR, 1)[0]
            left += 1
            suffix = f"{SEPARATOR}(+{left} more)"
        messages[-1] = last + suffix
    return messages


def chat_group(event: Event) -> str:
    """Which message an event goes in: items by category, hints together, the rest together."""
    if event.kind == EventKind.ITEM:
        return primary_category(event)
    return "hint" if event.kind == EventKind.HINT else "event"


def build_grouped_messages(groups: list[list[str]], max_messages: int) -> list[str]:
    """Pack each group into its own messages, so a burst reads one category at a time.

    Every group gets at least one message (ending in "(+N more)" if it has to); any
    messages left in the budget go to the groups that need them, first group first.
    """
    groups = [g for g in groups if any(line.strip() for line in g)]
    need = [len(build_messages(g, max_messages=len(g))) for g in groups]
    spare = max(0, max_messages - len(groups))
    out: list[str] = []
    for lines, n in zip(groups, need):
        extra = min(n - 1, spare)
        spare -= extra
        out += build_messages(lines, max_messages=1 + extra)
    return out


def _truncate(text: str, max_len: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= max_len else text[: max_len - 1] + "…"


class TwitchChatClient:
    """Low-level Helix calls: look up the channel and send one message."""

    def __init__(self, config: TwitchConfig, auth: TwitchAuth, api_base: str = API_BASE) -> None:
        self.config = config
        self.auth = auth
        self.api_base = api_base
        self._broadcaster_id: str | None = None
        self._role: str | None = None
        self._role_checked = 0.0

    async def _headers(self, http: aiohttp.ClientSession, force_refresh: bool = False) -> tuple[dict, str]:
        token = await self.auth.token(http, force_refresh=force_refresh)
        return ({"Authorization": f"Bearer {token.access_token}", "Client-Id": self.config.client_id},
                token.user_id)

    async def check_permission(self, http: aiohttp.ClientSession) -> str:
        """Return "broadcaster" or "moderator", or raise ChannelNotAllowed.

        archipelogger only posts where the account could moderate anyway, so it cannot be
        pointed at someone else's chat to spam it.
        """
        if self._role and time.monotonic() - self._role_checked < PERMISSION_RECHECK_SECONDS:
            return self._role
        broadcaster_id = await self.broadcaster_id(http)
        token = await self.auth.token(http)
        if broadcaster_id == token.user_id:
            role = "broadcaster"
        elif await self._moderates(http, token.user_id, broadcaster_id):
            role = "moderator"
        else:
            self._role = None
            raise ChannelNotAllowed(
                f"{token.login or 'The signed-in account'} is not the owner or a moderator of "
                f"#{self.config.channel}, so archipelogger will not post there. Post in your own "
                f"channel, or make the account a moderator there (type /mod {token.login or 'name'} "
                f"in that chat).")
        if role != self._role:
            log.info("Posting to #%s as %s (%s)", self.config.channel, token.login, role)
        self._role, self._role_checked = role, time.monotonic()
        return role

    async def _moderates(self, http: aiohttp.ClientSession, user_id: str, broadcaster_id: str) -> bool:
        headers, _ = await self._headers(http)
        cursor = None
        for _ in range(MAX_MODERATION_PAGES):
            params = {"user_id": user_id, "first": "100"}
            if cursor:
                params["after"] = cursor
            async with http.get(f"{self.api_base}/moderation/channels", params=params, headers=headers) as resp:
                if resp.status == 401:
                    raise TwitchAuthError("Sign in to Twitch again: archipelogger needs permission to see "
                                          "which channels the account moderates.")
                if resp.status != 200:
                    raise TwitchError(f"Could not check moderator status: HTTP {resp.status}")
                data = await resp.json()
            if any(c.get("broadcaster_id") == broadcaster_id for c in data.get("data") or []):
                return True
            cursor = (data.get("pagination") or {}).get("cursor")
            if not cursor:
                return False
        return False

    async def broadcaster_id(self, http: aiohttp.ClientSession) -> str:
        if self._broadcaster_id is None:
            headers, _ = await self._headers(http)
            async with http.get(f"{self.api_base}/users", params={"login": self.config.channel},
                                headers=headers) as resp:
                if resp.status != 200:
                    raise TwitchError(f"Could not look up channel {self.config.channel!r}: HTTP {resp.status}")
                data = (await resp.json()).get("data") or []
            if not data:
                raise TwitchError(f"There is no Twitch channel named {self.config.channel!r}")
            self._broadcaster_id = data[0]["id"]
        return self._broadcaster_id

    async def send(self, http: aiohttp.ClientSession, message: str, reply_to: str | None = None) -> bool:
        """Send one message, as a reply in a thread if reply_to is a message id.

        Returns True if Twitch accepted it.
        """
        await self.check_permission(http)
        broadcaster_id = await self.broadcaster_id(http)
        message = neutralize(message)
        force_refresh = False
        for attempt in range(3):
            headers, sender_id = await self._headers(http, force_refresh=force_refresh)
            force_refresh = False
            body = {"broadcaster_id": broadcaster_id, "sender_id": sender_id, "message": message}
            if reply_to:
                body["reply_parent_message_id"] = reply_to
            async with http.post(f"{self.api_base}/chat/messages", json=body, headers=headers) as resp:
                status = resp.status
                if status == 200:
                    result = ((await resp.json()).get("data") or [{}])[0]
                    if result.get("is_sent"):
                        return True
                    reason = result.get("drop_reason") or {}
                    log.warning("Twitch dropped a message (%s): %s", reason.get("code", "?"),
                                reason.get("message", ""))
                    return False
                text = await resp.text()
                reset = resp.headers.get("Ratelimit-Reset")
            if status == 401 and attempt == 0:
                force_refresh = True  # the token may have been revoked or expired early
                continue
            if status == 403:
                self._role = None  # permissions changed (unmodded, banned): check again next time
            if status == 429:
                wait = float(reset) - time.time() if reset else 5
                await asyncio.sleep(min(max(wait, 1), 30))
                continue
            raise TwitchError(_describe_failure(status, text, self.config.channel))
        raise TwitchError("Twitch kept rejecting the message (rate limit or sign-in)")


def _describe_failure(status: int, text: str, channel: str) -> str:
    if status == 401:
        return "Twitch rejected the sign-in. Sign in again."
    if status == 403:
        return (f"Not allowed to post in {channel} (is the account banned there, or missing the "
                f"chat permission? Signing in again can fix the latter). {text[:200]}")
    return f"Twitch API error {status}: {text[:200]}"


class TwitchChatSink:
    """Filters events, groups bursts, and posts them within Twitch's rate limits."""

    def __init__(self, config: TwitchConfig, auth: TwitchAuth | None = None,
                 api_base: str = API_BASE, limiter: RateLimiter | None = None) -> None:
        # Note: TwitchBot shares this sink's chat client and rate limiter.
        self.config = config
        self.filters = config.filters
        self.relay_chat = config.relay_chat
        self.auth = auth or TwitchAuth(TokenStore(config.token_file), config.client_id)
        self.chat = TwitchChatClient(config, self.auth, api_base)
        self.limiter = limiter or RateLimiter(moderator=True)
        self.queue: asyncio.Queue[tuple[str, str]] = asyncio.Queue()  # (group, line)
        self._problem: str | None = None

    def handle(self, event: Event, session: Session) -> None:
        if event.kind in NEVER_POSTED or (event.kind in CHAT_KINDS and not self.relay_chat):
            return
        if not self.filters.allows(event, session.me):
            return
        text = format_event(event)
        if self.config.emoji:
            text = f"{emoji_for(event)} {text}"
        self.queue.put_nowait((chat_group(event), text))

    async def run(self) -> None:
        async with aiohttp.ClientSession() as http:
            while True:
                entries = [await self.queue.get()]
                await asyncio.sleep(self.config.batch_seconds)
                while not self.queue.empty():
                    entries.append(self.queue.get_nowait())
                groups: dict[str, list[str]] = {}  # in order of first appearance
                for group, line in entries:
                    groups.setdefault(group, []).append(line)
                for message in build_grouped_messages(list(groups.values()),
                                                      self.config.max_messages_per_batch):
                    await self.limiter.acquire()
                    await self._send(http, message)

    async def _send(self, http: aiohttp.ClientSession, message: str) -> None:
        try:
            if await self.chat.send(http, message):
                if self._problem:
                    log.info("Twitch chat is working again")
                self._problem = None
            return
        except (TwitchAuthError, TwitchError) as exc:
            problem = str(exc)
        except (aiohttp.ClientError, asyncio.TimeoutError, OSError) as exc:
            problem = f"Could not reach Twitch: {exc}"
        if problem != self._problem:  # say it once, not for every message
            log.error("Twitch chat: %s", problem)
            self._problem = problem
