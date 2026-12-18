"""Turn Archipelago PrintJSON packets into Events."""

from __future__ import annotations

from typing import Any

from .datapackage import DataPackage
from .events import Event, EventKind, Player

SIMPLE_KINDS = {
    "Goal": EventKind.GOAL,
    "Release": EventKind.RELEASE,
    "Collect": EventKind.COLLECT,
    "Join": EventKind.JOIN,
    "Part": EventKind.PART,
    "Chat": EventKind.CHAT,
}


# ClientStatus values from the Archipelago protocol.
STATUS_GOAL = 30
HINT_STATUS_FOUND = 40


class Session:
    """What we know about the connected room: players, games, names and progress."""

    def __init__(self, datapackage: DataPackage) -> None:
        self.datapackage = datapackage
        self.players: dict[int, Player] = {}
        self.groups: set[int] = set()  # item-link groups: not real players
        self.my_slot: int | None = None
        self.team: int = 0
        # My slot's locations, and room data read from the server's data storage.
        self.checked: set[int] = set()
        self.missing: set[int] = set()
        self.hints: list[dict[str, Any]] = []
        self.statuses: dict[int, int] = {}
        # Players who released or collected. The server follows each Release or Collect
        # notice with one ItemSend per item, hundreds for a big world: we show only the notice.
        self.released: set[int] = set()
        self.collected: set[int] = set()

    def load_connected(self, packet: dict[str, Any]) -> None:
        self.my_slot = packet["slot"]
        self.team = packet.get("team", 0)
        slot_info = packet.get("slot_info", {})
        self.checked = set(packet.get("checked_locations") or [])
        self.missing = set(packet.get("missing_locations") or [])
        self.hints, self.statuses = [], {}
        self.released, self.collected = set(), set()
        self.groups = {int(s) for s, info in slot_info.items() if int(info.get("type", 1)) & 2}
        self.players = {}
        for p in packet.get("players", []):
            if p.get("team", 0) != self.team:
                continue
            info = slot_info.get(str(p["slot"]), {})
            self.players[p["slot"]] = Player(
                slot=p["slot"], name=p.get("name") or p.get("alias", ""), game=info.get("game", "")
            )
        # Groups (item links) appear only in slot_info.
        for slot_str, info in slot_info.items():
            slot = int(slot_str)
            if slot not in self.players:
                self.players[slot] = Player(slot=slot, name=info.get("name", f"Slot {slot}"),
                                            game=info.get("game", ""))

    # -- room progress ---------------------------------------------------------

    @property
    def real_players(self) -> list[Player]:
        """Players in slot order, without item-link groups."""
        return [p for s, p in sorted(self.players.items()) if s != 0 and s not in self.groups]

    def storage_keys(self) -> list[str]:
        """Read-only data storage keys to watch: my hints and everyone's goal status."""
        if self.my_slot is None:
            return []
        keys = [f"_read_hints_{self.team}_{self.my_slot}"]
        keys += [f"_read_client_status_{self.team}_{p.slot}" for p in self.real_players]
        return keys

    def update_room(self, packet: dict[str, Any]) -> None:
        """Apply a RoomUpdate packet."""
        new = set(packet.get("checked_locations") or [])
        self.checked |= new
        self.missing -= new

    def set_data(self, key: str, value: Any) -> None:
        """Apply a data storage value (from Retrieved or SetReply)."""
        if key == f"_read_hints_{self.team}_{self.my_slot}":
            self.hints = [h for h in (value or []) if isinstance(h, dict)]
            return
        prefix = f"_read_client_status_{self.team}_"
        if key.startswith(prefix):
            try:
                self.statuses[int(key[len(prefix):])] = int(value or 0)
            except (TypeError, ValueError):
                pass

    def open_hints(self) -> list[tuple[str, str, str]]:
        """Hints for items I still need: (item, finder name, location), not yet found."""
        out = []
        for h in self.hints:
            if h.get("found") or h.get("status") == HINT_STATUS_FOUND or h.get("receiving_player") != self.my_slot:
                continue
            finder = self.player(h.get("finding_player"))
            me = self.me
            item = self.datapackage.item_name(me.game if me else "", int(h.get("item", 0)))
            location = self.datapackage.location_name(finder.game if finder else "", int(h.get("location", 0)))
            out.append((item, finder.name if finder else "?", location))
        return out

    def goal_done(self, slot: int) -> bool:
        return self.statuses.get(slot, 0) >= STATUS_GOAL

    @property
    def me(self) -> Player | None:
        return self.players.get(self.my_slot) if self.my_slot is not None else None

    def player(self, slot: int | None) -> Player | None:
        if slot is None:
            return None
        if slot == 0:
            return self.players.get(0) or Player(slot=0, name="Archipelago", game="Archipelago")
        return self.players.get(slot) or Player(slot=slot, name=f"Slot {slot}", game="")

    # -- text rendering --------------------------------------------------------

    def render_parts(self, parts: list[dict[str, Any]]) -> str:
        out = []
        for part in parts:
            ptype = part.get("type", "text")
            text = part.get("text", "")
            if ptype == "player_id":
                p = self.player(int(text))
                out.append(p.name if p else text)
            elif ptype == "item_id":
                owner = self.player(part.get("player"))
                out.append(self.datapackage.item_name(owner.game if owner else "", int(text)))
            elif ptype == "location_id":
                owner = self.player(part.get("player"))
                out.append(self.datapackage.location_name(owner.game if owner else "", int(text)))
            else:
                out.append(text)
        return "".join(out)

    # -- packet -> event ----------------------------------------------------------

    def _bulk(self, finder: int | None, receiver: int | None) -> bool:
        """Whether an ItemSend is part of a release or collect we already announced.

        A release checks every location left in the player's world and a collect every
        location holding the player's items (their own world's included), so once either
        happened no ordinary check can produce such an item again: hiding them for the
        rest of the session is safe.
        """
        return finder in self.released or receiver in self.collected

    def parse_print_json(self, packet: dict[str, Any]) -> Event | None:
        ptype = packet.get("type")
        text = self.render_parts(packet.get("data", []))

        if ptype in ("ItemSend", "ItemCheat", "Hint"):
            if ptype in ("ItemCheat", "Hint") and packet.get("team", self.team) != self.team:
                return None
            net_item = packet.get("item") or {}
            if ptype == "ItemSend" and self._bulk(net_item.get("player"), packet.get("receiving")):
                return None
            sender = self.player(net_item.get("player"))
            receiver = self.player(packet.get("receiving"))
            item = self.datapackage.item_name(receiver.game if receiver else "", net_item.get("item", 0))
            location = self.datapackage.location_name(sender.game if sender else "",
                                                      net_item.get("location", 0))
            return Event(
                kind=EventKind.HINT if ptype == "Hint" else EventKind.ITEM,
                sender=sender,
                receiver=receiver,
                item=item,
                location=location,
                flags=net_item.get("flags", 0),
                hint_found=packet.get("found") if ptype == "Hint" else None,
                text=text,
                raw_type=ptype,
            )

        if ptype in SIMPLE_KINDS:
            if packet.get("team", self.team) != self.team:
                return None
            slot = packet.get("slot")
            if ptype == "Goal" and slot is not None:
                self.statuses[slot] = STATUS_GOAL
            if ptype == "Release" and slot is not None:
                self.released.add(slot)
            if ptype == "Collect" and slot is not None:
                self.collected.add(slot)
            if (ptype == "Chat" and packet.get("slot") == self.my_slot
                    and str(packet.get("message", "")).startswith("!admin")):
                return None  # our own admin commands (sending traps): not chat worth showing
            return Event(kind=SIMPLE_KINDS[ptype], sender=self.player(packet.get("slot")),
                         message=packet.get("message"), text=text, raw_type=ptype)

        if ptype == "ServerChat":
            return Event(kind=EventKind.SERVER_CHAT, message=packet.get("message"), text=text,
                         raw_type=ptype)

        if ptype == "Countdown":
            return Event(kind=EventKind.COUNTDOWN, message=text, text=text, raw_type=ptype)

        # Tutorial, TagsChanged, CommandResult, AdminCommandResult and untyped messages.
        if not text.strip():
            return None
        return Event(kind=EventKind.OTHER, message=text, text=text, raw_type=ptype)
