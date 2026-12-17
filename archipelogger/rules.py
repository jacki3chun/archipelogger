"""Per-player filters deciding which events an output shows.

`scope` and `items` apply to item and hint events, the ones that name two players.
Single-player events (goal, chat, join...) are shown for everyone unless muted.
A player entry overrides the base filters for events involving that player.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Any

from .events import ALL_EVENT_KINDS, ITEM_CATEGORIES, Event, EventKind, Player

SCOPES = ("involves_me", "all")
DEFAULT_EVENTS = ("item", "hint", "goal", "release", "collect", "chat", "server_chat", "countdown")
DEFAULT_ITEMS = ("progression", "useful", "trap")


class ConfigError(ValueError):
    pass


@dataclass(frozen=True)
class Rule:
    events: frozenset[str]
    items: frozenset[str]
    self_finds: bool = True
    follow: bool = False
    mute: bool = False


@dataclass(frozen=True)
class Filters:
    scope: str = "involves_me"
    base: Rule = field(default_factory=lambda: Rule(frozenset(DEFAULT_EVENTS), frozenset(DEFAULT_ITEMS)))
    players: dict[str, Rule] = field(default_factory=dict)  # keyed by casefolded slot name

    @classmethod
    def from_dict(cls, data: dict[str, Any], where: str = "filters") -> "Filters":
        data = dict(data)
        scope = data.pop("scope", "involves_me")
        if scope not in SCOPES:
            raise ConfigError(f"[{where}] scope must be one of {', '.join(SCOPES)}, got {scope!r}")
        players_data = data.pop("players", {}) or {}
        if "follow" in data or "mute" in data:
            raise ConfigError(f"[{where}] follow and mute only make sense under [{where}.players.\"Name\"]")
        base = _rule_from_dict(Rule(frozenset(DEFAULT_EVENTS), frozenset(DEFAULT_ITEMS)), data, where)
        players = {}
        for name, pdata in players_data.items():
            if not isinstance(pdata, dict):
                raise ConfigError(f"[{where}.players.\"{name}\"] must be a table")
            players[name.casefold()] = _rule_from_dict(base, pdata, f'{where}.players."{name}"')
        return cls(scope=scope, base=base, players=players)

    def rule_for(self, player: Player) -> Rule | None:
        return self.players.get(player.name.casefold())

    def allows(self, event: Event, me: Player | None) -> bool:
        if event.redeemed_by:
            return True  # a viewer's Channel Points trap: always worth showing
        involved = event.players
        me_involved = me is not None and any(p.slot == me.slot for p in involved)

        if not me_involved and any((r := self.rule_for(p)) and r.mute for p in involved):
            return False

        if event.kind not in (EventKind.ITEM, EventKind.HINT):
            rule = self._first_override(involved) or self.base
            return event.kind in rule.events

        if me_involved:
            rule = (me and self.rule_for(me)) or self.base
        else:
            followed = [r for p in involved if (r := self.rule_for(p)) and r.follow]
            if followed:
                rule = followed[0]
            elif self.scope == "all":
                rule = self._first_override(involved) or self.base
            else:
                return False

        if event.kind not in rule.events:
            return False
        if event.kind == EventKind.HINT:
            return True
        if event.is_self_find and not rule.self_finds:
            return False
        return bool(event.categories & rule.items)

    def _first_override(self, players: tuple[Player, ...]) -> Rule | None:
        for p in players:
            if (r := self.rule_for(p)) is not None:
                return r
        return None


def _rule_from_dict(base: Rule, data: dict[str, Any], where: str) -> Rule:
    known = {"events", "items", "self_finds", "follow", "mute"}
    unknown = set(data) - known
    if unknown:
        raise ConfigError(f"[{where}] unknown setting(s): {', '.join(sorted(unknown))}")
    changes: dict[str, Any] = {}
    if "events" in data:
        changes["events"] = _string_set(data["events"], ALL_EVENT_KINDS, f"[{where}] events")
    if "items" in data:
        changes["items"] = _string_set(data["items"], ITEM_CATEGORIES, f"[{where}] items")
    for key in ("self_finds", "follow", "mute"):
        if key in data:
            if not isinstance(data[key], bool):
                raise ConfigError(f"[{where}] {key} must be true or false")
            changes[key] = data[key]
    # Player entries inherit everything except follow/mute.
    return replace(base, **{"follow": False, "mute": False, **changes})


def _string_set(value: Any, allowed: frozenset[str], what: str) -> frozenset[str]:
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise ConfigError(f"{what} must be a list of strings")
    bad = [v for v in value if v not in allowed]
    if bad:
        raise ConfigError(f"{what}: unknown value(s) {', '.join(bad)}; "
                          f"choose from {', '.join(sorted(allowed))}")
    return frozenset(value)


def merge_filter_dicts(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    """Overlay an output's own filters on the global ones (player entries merge per player)."""
    merged = {k: v for k, v in base.items() if k != "players"}
    merged.update({k: v for k, v in override.items() if k != "players"})
    players = {k: dict(v) for k, v in (base.get("players") or {}).items()}
    for name, pdata in (override.get("players") or {}).items():
        players.setdefault(name, {}).update(pdata)
    if players:
        merged["players"] = players
    return merged
