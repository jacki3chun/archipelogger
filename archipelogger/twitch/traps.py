"""Channel Points traps: a viewer redeems a reward, a trap item lands in a player's game.

archipelogger creates the reward itself, because Twitch only lets the app that created a
reward mark its redemptions as done or refund them. Whenever a trap cannot be sent, the
viewer's points are refunded. The reward is paused while archipelogger is not connected
to Archipelago, so viewers cannot redeem it when nothing would happen.

Traps are sent with the Archipelago server's admin command /send, which needs the
server's admin password (server_password).
"""

from __future__ import annotations

import asyncio
import logging
import os
import random
import re
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

import aiohttp

from ..config import TrapsConfig
from ..events import FLAG_TRAP, Event, EventKind, Player
from .auth import REWARDS_SCOPE
from .chat import API_BASE, TwitchChatClient

if TYPE_CHECKING:
    from ..ap_client import ArchipelagoClient

log = logging.getLogger(__name__)

PROMPT = ('Type the name of a player to trap, or "random". Your points are refunded if the trap '
          'cannot be sent.')
TRAP_WORD = re.compile(r"\btraps?\b", re.IGNORECASE)
RANDOM_WORDS = {"", "random", "any", "anyone", "someone", "?"}


class TrapsUnavailable(Exception):
    pass


def automatic_trap_items(names: list[str]) -> list[str]:
    """Item names that look like traps ("Ice Trap", "Trap: Slowness"...)."""
    return [n for n in names if TRAP_WORD.search(n)]


def read_admin_password(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8").strip()
    except (FileNotFoundError, OSError, UnicodeDecodeError):
        return ""


def save_admin_password(path: Path, password: str) -> None:
    """Keep the Archipelago admin password in its own file (not config.toml). Empty deletes it."""
    password = password.strip()
    if not password:
        try:
            path.unlink()
        except FileNotFoundError:
            pass
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(password, encoding="utf-8")
    os.replace(tmp, path)


class TrapManager:
    def __init__(self, config: TrapsConfig, chat: TwitchChatClient,
                 say: Callable[[str], Awaitable[None]], api_base: str = API_BASE,
                 rng: random.Random | None = None) -> None:
        self.config = config
        self.chat = chat
        self.say = say  # post a message in chat
        self.api_base = api_base
        self.rng = rng or random.Random()
        self.client: ArchipelagoClient | None = None
        self.reward_id: str | None = None
        self.online = False
        self._paused: bool | None = None
        self.queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()

    # -- who and what ------------------------------------------------------------------

    def trap_items(self, game: str) -> list[str]:
        chosen = self.config.items or {}
        if game in chosen:
            return list(chosen[game])
        session = self.client.session if self.client else None
        return automatic_trap_items(session.datapackage.item_names(game)) if session else []

    def targets(self) -> list[Player]:
        session = self.client.session if self.client else None
        if session is None:
            return []
        return [p for p in session.real_players if self.config.allows_player(p.name) and self.trap_items(p.game)]

    def pick_target(self, text: str) -> tuple[Player | None, str]:
        """The player a redemption is for, or None and the reason."""
        targets = self.targets()
        if not targets:
            return None, "nobody can get traps right now"
        wanted = text.strip().lstrip("@").casefold()
        if wanted in RANDOM_WORDS:
            return self.rng.choice(targets), ""
        for p in targets:
            if p.name.casefold() == wanted:
                return p, ""
        starts = [p for p in targets if p.name.casefold().startswith(wanted)]
        if len(starts) == 1:
            return starts[0], ""
        # Never repeat the viewer's text back: name the valid choices instead.
        return None, f"that is not a player who can get traps (choose {', '.join(p.name for p in targets)} or random)"

    # -- the reward on Twitch ------------------------------------------------------------

    def _reward_body(self) -> dict[str, Any]:
        body: dict[str, Any] = {
            "title": self.config.title, "cost": self.config.cost, "prompt": PROMPT, "is_enabled": True,
            "is_user_input_required": True, "should_redemptions_skip_request_queue": False,
            "is_global_cooldown_enabled": self.config.cooldown > 0,
        }
        if self.config.cooldown > 0:
            body["global_cooldown_seconds"] = self.config.cooldown
        return body

    async def _request(self, http: aiohttp.ClientSession, method: str, path: str,
                       params: list[tuple[str, str]], body: dict[str, Any] | None = None) -> dict[str, Any]:
        headers, _ = await self.chat._headers(http)
        async with http.request(method, f"{self.api_base}{path}", params=params, json=body,
                                headers=headers) as resp:
            status, text = resp.status, await resp.text()
            data = await resp.json(content_type=None) if text.strip().startswith("{") else {}
        if status == 200:
            return data
        message = str(data.get("message") or text[:200])
        if status == 403 and "partner or affiliate" in message.lower():
            raise TrapsUnavailable("Channel Points rewards need a Twitch Affiliate or Partner channel.")
        if status == 400 and "duplicate" in message.lower():
            raise TrapsUnavailable(f'There is already a Channel Points reward called "{self.config.title}" '
                                   f"that archipelogger did not create. Choose another title on the Traps tab, "
                                   f"or delete that reward on Twitch.")
        if status in (401, 403):
            raise TrapsUnavailable(f"Twitch refused to manage the reward ({message}). Sign in to Twitch "
                                   f"again as the channel owner.")
        raise TrapsUnavailable(f"Twitch API error {status}: {message}")

    async def _our_rewards(self, http: aiohttp.ClientSession) -> tuple[str, list[dict[str, Any]]]:
        """The broadcaster id, and the rewards this app created (only those can be managed)."""
        token = await self.chat.auth.token(http)
        if REWARDS_SCOPE not in token.scopes:
            raise TrapsUnavailable("Sign in to Twitch again on the Twitch tab: archipelogger needs "
                                   "permission to create the Channel Points reward.")
        broadcaster = await self.chat.broadcaster_id(http)
        if broadcaster != token.user_id:
            raise TrapsUnavailable(f"Only the channel owner can have Channel Points rewards: sign in to "
                                   f"Twitch as {self.chat.config.channel} (signed in as {token.login}).")
        data = await self._request(http, "GET", "/channel_points/custom_rewards",
                                   [("broadcaster_id", broadcaster), ("only_manageable_rewards", "true")])
        return broadcaster, list(data.get("data") or [])

    async def ensure_reward(self, http: aiohttp.ClientSession) -> str:
        """Create the reward, or bring the one archipelogger created up to date. Returns its id.

        Rewards this app created are reused even if renamed, so changing the title renames
        the reward instead of leaving the old one behind.
        """
        broadcaster, ours = await self._our_rewards(http)
        title = self.config.title.casefold()
        ours.sort(key=lambda r: str(r.get("title", "")).casefold() != title)  # the same title first
        body = self._reward_body()
        if ours:
            reward_id = ours[0]["id"]
            await self._request(http, "PATCH", "/channel_points/custom_rewards",
                                [("broadcaster_id", broadcaster), ("id", reward_id)], body)
            for extra in ours[1:]:  # older copies: keep them hidden
                if extra.get("is_enabled", True):
                    await self._request(http, "PATCH", "/channel_points/custom_rewards",
                                        [("broadcaster_id", broadcaster), ("id", extra["id"])],
                                        {"is_enabled": False})
        else:
            created = await self._request(http, "POST", "/channel_points/custom_rewards",
                                          [("broadcaster_id", broadcaster)], body)
            reward_id = created["data"][0]["id"]
            log.info('Created the Channel Points reward "%s"', self.config.title)
        self.reward_id = reward_id
        self._paused = None
        await self.refund_leftovers(http)
        await self.sync_paused(http)
        return reward_id

    async def hide_reward(self, http: aiohttp.ClientSession) -> int:
        """Hide the reward from viewers (traps turned off). Returns how many were hidden."""
        broadcaster, ours = await self._our_rewards(http)
        hidden = 0
        for reward in ours:
            if reward.get("is_enabled", True):
                await self._request(http, "PATCH", "/channel_points/custom_rewards",
                                    [("broadcaster_id", broadcaster), ("id", reward["id"])], {"is_enabled": False})
                hidden += 1
        if hidden:
            log.info('Channel Points reward "%s" hidden: traps are off', ours[0].get("title", self.config.title))
        self.reward_id = None
        return hidden

    async def sync_paused(self, http: aiohttp.ClientSession) -> None:
        """Pause the reward while not connected to Archipelago."""
        paused = not self.online
        if self.reward_id is None or self._paused == paused:
            return
        broadcaster = await self.chat.broadcaster_id(http)
        await self._request(http, "PATCH", "/channel_points/custom_rewards",
                            [("broadcaster_id", broadcaster), ("id", self.reward_id)], {"is_paused": paused})
        self._paused = paused
        log.info('Channel Points reward "%s" %s', self.config.title, "paused" if paused else "is live")

    async def refund_leftovers(self, http: aiohttp.ClientSession) -> None:
        """Refund redemptions left waiting (for example if archipelogger was closed abruptly)."""
        broadcaster = await self.chat.broadcaster_id(http)
        data = await self._request(http, "GET", "/channel_points/custom_rewards/redemptions",
                                   [("broadcaster_id", broadcaster), ("reward_id", self.reward_id or ""),
                                    ("status", "UNFULFILLED"), ("first", "50")])
        ids = [r["id"] for r in data.get("data") or [] if r.get("id")]
        if ids:
            await self._set_status(http, ids, "CANCELED")
            log.info("Refunded %d trap redemption(s) left from before", len(ids))

    async def _set_status(self, http: aiohttp.ClientSession, ids: list[str], status: str) -> None:
        broadcaster = await self.chat.broadcaster_id(http)
        params = [("broadcaster_id", broadcaster), ("reward_id", self.reward_id or "")]
        params += [("id", i) for i in ids]
        await self._request(http, "PATCH", "/channel_points/custom_rewards/redemptions", params,
                            {"status": status})

    # -- redemptions -----------------------------------------------------------------------

    def submit(self, event: dict[str, Any]) -> None:
        if self.reward_id and (event.get("reward") or {}).get("id") == self.reward_id:
            self.queue.put_nowait(event)

    async def run(self, http: aiohttp.ClientSession) -> None:
        """Handle redemptions one at a time."""
        while True:
            event = await self.queue.get()
            try:
                await self.handle(http, event)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Handling a trap redemption failed")

    async def handle(self, http: aiohttp.ClientSession, event: dict[str, Any]) -> None:
        from ..ap_client import AdminError

        viewer = event.get("user_name") or event.get("user_login") or "someone"
        if event.get("status", "unfulfilled") != "unfulfilled":
            return
        if self.client is None or not self.client.online:
            await self._refund(http, event, viewer, "traps are paused (not connected to Archipelago)")
            return
        target, why = self.pick_target(str(event.get("user_input") or ""))
        if target is None:
            await self._refund(http, event, viewer, why)
            return
        item = self.rng.choice(self.trap_items(target.game))
        try:
            await self.client.send_item(target.name, item, read_admin_password(self.config.admin_password_file))
        except AdminError as exc:
            log.error("Trap from %s for %s failed: %s", viewer, target.name, exc)
            await self._refund(http, event, viewer, "the trap could not be sent")
            return
        try:
            await self._set_status(http, [event["id"]], "FULFILLED")
        except TrapsUnavailable as exc:
            log.warning("Could not mark the redemption as done: %s", exc)
        log.info("%s sent %s to %s with Channel Points", viewer, item, target.name)
        self.client.on_event(Event(kind=EventKind.ITEM, receiver=target, item=item, location="Channel Points",
                                   flags=FLAG_TRAP, redeemed_by=viewer, raw_type="ChannelPoints",
                                   text=f"{viewer} sent {item} to {target.name}"), self.client.session)

    async def _refund(self, http: aiohttp.ClientSession, event: dict[str, Any], viewer: str, reason: str) -> None:
        outcome = "Your points were refunded."
        try:
            await self._set_status(http, [event["id"]], "CANCELED")
        except TrapsUnavailable as exc:
            log.error("Could not refund a trap redemption: %s", exc)
            outcome = "Ask the streamer for a refund."
        await self.say(f"@{viewer} {reason}. {outcome}")

    async def send_test(self, player: str) -> str:
        """Send a trap without Channel Points (the window's test button). Returns the item."""
        from ..ap_client import AdminError

        if self.client is None or not self.client.online:
            raise AdminError("Not connected to Archipelago")
        session = self.client.session
        target = next((p for p in session.real_players if p.name.casefold() == player.casefold()), None)
        if target is None:
            raise AdminError(f"{player} is not in this room")
        items = self.trap_items(target.game)
        if not items:
            raise AdminError(f"{target.game} has no trap items: pick some with Choose trap items…")
        item = self.rng.choice(items)
        await self.client.send_item(target.name, item, read_admin_password(self.config.admin_password_file))
        return item
