"""The chat bot: answers !commands and turns Channel Points redemptions into traps."""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any

import aiohttp

from ..config import CommandsConfig, TrapsConfig, TwitchConfig
from ..events import Event
from ..parser import Session
from .auth import CHAT_SCOPE, REWARDS_SCOPE, TokenStore, TwitchAuth, TwitchAuthError
from .chat import API_BASE, RateLimiter, TwitchChatClient, TwitchError
from .commands import ChatCommands
from .eventsub import EVENTSUB_URL, EventSubClient, Subscription
from .traps import TrapManager, TrapsUnavailable

if TYPE_CHECKING:
    from ..ap_client import ArchipelagoClient

log = logging.getLogger(__name__)

CHAT_MESSAGE = "channel.chat.message"
REDEMPTION = "channel.channel_points_custom_reward_redemption.add"


class TwitchBot:
    """Runs next to the Archipelago client; give it the client with attach()."""

    def __init__(self, config: TwitchConfig, chat: TwitchChatClient | None = None,
                 limiter: RateLimiter | None = None, api_base: str = API_BASE,
                 eventsub_url: str = EVENTSUB_URL) -> None:
        self.config = config
        self.chat = chat or TwitchChatClient(
            config, TwitchAuth(TokenStore(config.token_file), config.client_id), api_base)
        self.limiter = limiter or RateLimiter(moderator=True)
        self.client: ArchipelagoClient | None = None
        self.traps_api_base = api_base
        self.traps = TrapManager(config.traps, self.chat, self.say, api_base) if config.traps.enabled else None
        self.commands = ChatCommands(config.commands, self._session)
        self.eventsub = EventSubClient(self.chat, self._subscriptions, self._on_notification,
                                       eventsub_url, api_base)
        self._http: aiohttp.ClientSession | None = None
        self._tasks: set[asyncio.Task] = set()

    # -- wiring ----------------------------------------------------------------------------

    def attach(self, client: ArchipelagoClient) -> None:
        self.client = client
        if self.traps:
            self.traps.client = client

    def handle(self, event: Event, session: Session) -> None:
        pass  # the bot reacts to Twitch, not to Archipelago events

    def on_ap_status(self, status: str, detail: str) -> None:
        """Pause the traps reward while not connected to Archipelago."""
        if self.traps is None or status not in ("online", "offline"):
            return
        self.traps.online = status == "online"
        self._spawn(self._sync_paused())

    def apply(self, commands: CommandsConfig, traps: TrapsConfig) -> None:
        """Settings changed in the window: use them from now on."""
        self.commands.config = commands
        if self.traps is not None:
            reward_changed = (traps.title, traps.cost, traps.cooldown) != (
                self.traps.config.title, self.traps.config.cost, self.traps.config.cooldown)
            self.traps.config = traps
            if not traps.enabled:
                self.traps.reward_id = None  # turned off: the window hides the reward; ignore redemptions
            elif reward_changed and self.traps.reward_id is not None:
                self._spawn(self._update_reward())

    def _session(self) -> Session | None:
        return self.client.session if self.client else None

    def _spawn(self, coro: Any) -> None:
        try:
            task = asyncio.get_running_loop().create_task(coro)
        except RuntimeError:  # no loop yet: the state is applied when the bot starts
            coro.close()
            return
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    # -- running ----------------------------------------------------------------------------

    async def run(self) -> None:
        async with aiohttp.ClientSession() as http:
            self._http = http
            workers = [asyncio.create_task(self.traps.run(http))] if self.traps else []
            try:
                await self.eventsub.run(http)
            finally:
                for task in workers + list(self._tasks):
                    task.cancel()
                if self.traps and self.traps.reward_id:
                    self.traps.online = False
                    try:  # pause the reward on the way out, so nobody redeems it for nothing
                        await asyncio.wait_for(self.traps.sync_paused(http), 5)
                    except (Exception, asyncio.CancelledError):
                        log.warning("Could not pause the Channel Points reward; pause it on Twitch if needed")
                self._http = None

    async def _subscriptions(self, http: aiohttp.ClientSession) -> list[Subscription]:
        await self.chat.check_permission(http)  # own channel or one it moderates
        token = await self.chat.auth.token(http)
        broadcaster = await self.chat.broadcaster_id(http)
        subs = []
        if self.config.commands.enabled:
            if CHAT_SCOPE in token.scopes:
                subs.append(Subscription(CHAT_MESSAGE, {"broadcaster_user_id": broadcaster, "user_id": token.user_id},
                                         purpose="read chat for !commands"))
            else:
                log.error("Sign in to Twitch again on the Twitch tab: archipelogger needs permission to "
                          "read chat to answer !commands.")
        if self.traps is None:
            await self._hide_reward(http, token)
        else:
            try:
                reward_id = await self.traps.ensure_reward(http)
            except TrapsUnavailable as exc:
                log.error("Traps: %s", exc)
            else:
                subs.append(Subscription(REDEMPTION, {"broadcaster_user_id": broadcaster, "reward_id": reward_id},
                                         purpose="see Channel Points redemptions"))
        return subs

    async def _hide_reward(self, http: aiohttp.ClientSession, token: Any) -> None:
        """Traps are off: make sure no reward of ours is left showing (best effort)."""
        if REWARDS_SCOPE not in token.scopes or token.user_id != await self.chat.broadcaster_id(http):
            return
        try:
            await TrapManager(self.config.traps, self.chat, self.say, self.traps_api_base).hide_reward(http)
        except (TrapsUnavailable, TwitchError, aiohttp.ClientError, OSError) as exc:
            log.debug("Could not check for a Channel Points reward to hide: %s", exc)

    async def _on_notification(self, sub_type: str, event: dict[str, Any]) -> None:
        if sub_type == CHAT_MESSAGE:
            reply = self.commands.reply_for(event)
            if reply:
                self._spawn(self.say(reply, event.get("message_id")))
        elif sub_type == REDEMPTION and self.traps is not None:
            self.traps.submit(event)

    async def say(self, text: str, reply_to: str | None = None) -> None:
        http = self._http
        if http is None:
            return
        await self.limiter.acquire()
        try:
            await self.chat.send(http, text, reply_to=reply_to)
        except (TwitchAuthError, TwitchError, aiohttp.ClientError, asyncio.TimeoutError, OSError) as exc:
            log.warning("Could not answer in Twitch chat: %s", exc)

    async def _sync_paused(self) -> None:
        if self.traps is None or self._http is None:
            return
        try:
            await self.traps.sync_paused(self._http)
        except (TrapsUnavailable, TwitchAuthError, TwitchError, aiohttp.ClientError, OSError) as exc:
            log.warning("Could not pause or resume the Channel Points reward: %s", exc)

    async def _update_reward(self) -> None:
        if self.traps is None or self._http is None:
            return
        try:
            await self.traps.ensure_reward(self._http)
        except (TrapsUnavailable, TwitchAuthError, TwitchError, aiohttp.ClientError, OSError) as exc:
            log.error("Traps: %s", exc)
