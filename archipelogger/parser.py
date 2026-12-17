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


class Session:
    """What we know about the connected room: players, games and names."""

    def __init__(self, datapackage: DataPackage) -> None:
        self.datapackage = datapackage
        self.players: dict[int, Player] = {}
        self.my_slot: int | None = None
        self.team: int = 0

    def load_connected(self, packet: dict[str, Any]) -> None:
        self.my_slot = packet["slot"]
        self.team = packet.get("team", 0)
        slot_info = packet.get("slot_info", {})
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

    def parse_print_json(self, packet: dict[str, Any]) -> Event | None:
        ptype = packet.get("type")
        text = self.render_parts(packet.get("data", []))

        if ptype in ("ItemSend", "ItemCheat", "Hint"):
            if ptype in ("ItemCheat", "Hint") and packet.get("team", self.team) != self.team:
                return None
            net_item = packet.get("item") or {}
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
