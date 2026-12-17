"""Answer !commands in Twitch chat with what the Archipelago client knows.

Answers are built only from room data, never from the viewer's text, so a command can
never be used to make the account say something chosen by a viewer.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

from ..config import CommandsConfig
from ..parser import Session
from .chat import MAX_MESSAGE_LEN, SEPARATOR, build_messages

ALIASES = {"check": "checks", "hint": "hints", "goals": "goal", "status": "goal", "player": "players"}
MOD_BADGES = {"broadcaster", "moderator"}


class ChatCommands:
    def __init__(self, config: CommandsConfig, session: Callable[[], Session | None],
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.config = config
        self.session = session
        self.clock = clock
        self._last_command: dict[str, float] = {}
        self._last_user: dict[str, float] = {}

    def command_name(self, text: str) -> str | None:
        text = text.strip()
        if not text.startswith("!") or len(text) < 2:
            return None
        word = text[1:].split(maxsplit=1)[0].casefold()
        word = ALIASES.get(word, word)
        return word if word in (self.config.commands or {}) else None

    def reply_for(self, event: dict[str, Any]) -> str | None:
        """The answer to a channel.chat.message event, or None to stay quiet."""
        # Shared chat: messages from the other channels in the session are not ours to answer.
        source = event.get("source_broadcaster_user_id")
        if source and source != event.get("broadcaster_user_id"):
            return None
        name = self.command_name(str((event.get("message") or {}).get("text", "")))
        if name is None:
            return None
        setting = self.config.setting(name)
        if not setting.enabled:
            return None
        badges = {b.get("set_id") for b in event.get("badges") or [] if isinstance(b, dict)}
        is_mod = bool(badges & MOD_BADGES)
        if setting.mods_only and not is_mod:
            return None
        now = self.clock()
        user = str(event.get("chatter_user_id", ""))
        if not is_mod:  # mods and the streamer skip the cooldowns
            if now - self._last_command.get(name, -1e9) < setting.cooldown:
                return None
            if now - self._last_user.get(user, -1e9) < self.config.user_cooldown:
                return None
        answer = self.answer(name)
        if answer:
            self._last_command[name] = now
            self._last_user[user] = now
        return answer

    def answer(self, name: str) -> str | None:
        session = self.session()
        me = session.me if session else None
        if session is None or me is None:
            return "Not connected to Archipelago right now."
        if name == "checks":
            done, total = len(session.checked), len(session.checked) + len(session.missing)
            if not total:
                return f"{me.name} ({me.game}) has no locations to check."
            return f"{me.name} ({me.game}): {done}/{total} locations checked ({done * 100 // total}%)"
        if name == "hints":
            hints = session.open_hints()
            if not hints:
                return f"{me.name} has no open hints."
            return _fit(f"{me.name}'s open hints: ",
                        [f"{item} at {finder}'s {location}" for item, finder, location in hints])
        if name == "goal":
            players = session.real_players
            done = [p.name for p in players if session.goal_done(p.slot)]
            playing = [p.name for p in players if not session.goal_done(p.slot)]
            head = f"Goal: {len(done)}/{len(players)} done"
            parts = []
            if done:
                parts.append("✔ " + ", ".join(done))
            if playing:
                parts.append("still playing: " + ", ".join(playing))
            return _fit(head + " — ", parts) if parts else head
        if name == "players":
            players = session.real_players
            return _fit(f"{len(players)} players: ", [f"{p.name} ({p.game})" for p in players])
        return None


def _fit(prefix: str, lines: list[str]) -> str:
    """One chat message: the prefix, then as many lines as fit, then "(+N more)"."""
    body = build_messages(lines, max_messages=1, max_len=MAX_MESSAGE_LEN - len(prefix))
    return prefix + body[0] if body else prefix.rstrip(" —:" + SEPARATOR)
