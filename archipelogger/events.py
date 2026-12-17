"""A single, output-agnostic event format built from Archipelago PrintJSON packets."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum

# NetworkItem flag bits, from the Archipelago network protocol.
FLAG_PROGRESSION = 0b001
FLAG_USEFUL = 0b010
FLAG_TRAP = 0b100


class EventKind(StrEnum):
    ITEM = "item"
    HINT = "hint"
    GOAL = "goal"
    RELEASE = "release"
    COLLECT = "collect"
    JOIN = "join"
    PART = "part"
    CHAT = "chat"
    SERVER_CHAT = "server_chat"
    COUNTDOWN = "countdown"
    OTHER = "other"


ALL_EVENT_KINDS = frozenset(EventKind)
ITEM_CATEGORIES = frozenset({"progression", "useful", "filler", "trap"})


def item_categories(flags: int) -> frozenset[str]:
    """Categories an item belongs to. An item can be several, e.g. progression + useful."""
    cats = set()
    if flags & FLAG_PROGRESSION:
        cats.add("progression")
    if flags & FLAG_USEFUL:
        cats.add("useful")
    if flags & FLAG_TRAP:
        cats.add("trap")
    if not cats:
        cats.add("filler")
    return frozenset(cats)


@dataclass(frozen=True)
class Player:
    slot: int
    name: str
    game: str


@dataclass(frozen=True)
class Event:
    kind: EventKind
    # For item and hint events: sender found the item, receiver gets it.
    # For single-player events (goal, join, chat...): the player is in `sender`.
    sender: Player | None = None
    receiver: Player | None = None
    item: str | None = None
    location: str | None = None
    flags: int = 0
    hint_found: bool | None = None
    message: str | None = None
    # Plain-text rendering of the packet as the server worded it; a fallback for
    # packet types we do not model.
    text: str = ""
    raw_type: str | None = None
    # Set on a trap a Twitch viewer sent with Channel Points: the viewer's display name.
    redeemed_by: str | None = None
    timestamp: datetime = field(default_factory=datetime.now)

    @property
    def categories(self) -> frozenset[str]:
        return item_categories(self.flags)

    @property
    def players(self) -> tuple[Player, ...]:
        """Distinct players involved in the event."""
        out: list[Player] = []
        for p in (self.sender, self.receiver):
            if p is not None and all(p.slot != q.slot for q in out):
                out.append(p)
        return tuple(out)

    @property
    def is_self_find(self) -> bool:
        return (
            self.kind == EventKind.ITEM
            and self.sender is not None
            and self.receiver is not None
            and self.sender.slot == self.receiver.slot
        )
