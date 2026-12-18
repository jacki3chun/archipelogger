from archipelogger.events import EventKind
from archipelogger.formatter import format_event

from .conftest import item_send


def test_item_send_resolves_names_per_game(session):
    # Alice (Metroid) finds Robin's (Zelda) Hookshot: the item is looked up in the
    # receiver's game, the location in the finder's game.
    event = session.parse_print_json(item_send(finder=2, receiver=1, item=100, location=600, flags=1))
    assert event.kind == EventKind.ITEM
    assert (event.sender.name, event.receiver.name) == ("Alice", "Robin")
    assert (event.item, event.location) == ("Hookshot", "Brinstar Pillar")
    assert event.categories == {"progression"}
    assert format_event(event) == "Alice sent Hookshot to Robin (Brinstar Pillar)"
    assert event.text == "Alice sent Hookshot"


def test_self_find(session):
    event = session.parse_print_json(item_send(finder=1, receiver=1, item=101, location=500))
    assert event.is_self_find
    assert event.categories == {"filler"}
    assert format_event(event) == "Robin found their Rupee (Lost Woods)"


def test_hint(session):
    packet = item_send(finder=3, receiver=2, item=200, location=501, flags=1)
    packet.update(type="Hint", found=False)
    event = session.parse_print_json(packet)
    assert event.kind == EventKind.HINT
    assert format_event(event) == "Hint: Alice's Morph Ball is at Kakariko Well in Bob's world (not found yet)"


def test_cheat_console_location(session):
    packet = item_send(finder=0, receiver=1, item=100, location=-1)
    packet.update(type="ItemCheat", team=0)
    event = session.parse_print_json(packet)
    assert event.location == "Cheat Console"
    assert event.sender.name == "Archipelago"


def test_unknown_ids_do_not_crash(session):
    event = session.parse_print_json(item_send(finder=9, receiver=1, item=99999, location=99999))
    assert event.item == "Unknown item 99999"
    assert event.sender.name == "Slot 9"


def test_simple_events(session):
    goal = session.parse_print_json({"cmd": "PrintJSON", "type": "Goal", "team": 0, "slot": 2,
                                     "data": [{"text": "Alice (Team #1) has completed their goal."}]})
    assert goal.kind == EventKind.GOAL and format_event(goal) == "Alice has completed their goal!"

    chat = session.parse_print_json({"cmd": "PrintJSON", "type": "Chat", "team": 0, "slot": 3,
                                     "message": "gg", "data": [{"text": "Bob: gg"}]})
    assert format_event(chat) == "Bob: gg"


def test_other_team_ignored(session):
    assert session.parse_print_json({"cmd": "PrintJSON", "type": "Goal", "team": 1, "slot": 2,
                                     "data": [{"text": "x"}]}) is None


def test_untyped_message_falls_back_to_text(session):
    event = session.parse_print_json({"cmd": "PrintJSON", "data": [{"text": "Now that you are connected..."}]})
    assert event.kind == EventKind.OTHER
    assert format_event(event) == "Now that you are connected..."


def _notice(kind: str, slot: int) -> dict:
    return {"cmd": "PrintJSON", "type": kind, "team": 0, "slot": slot,
            "data": [{"text": f"slot {slot} did a {kind}"}]}


def test_release_shows_only_the_notice(session):
    # Before Alice releases, her finds are shown as usual.
    assert session.parse_print_json(item_send(finder=2, receiver=1, item=100, location=600)) is not None
    release = session.parse_print_json(_notice("Release", 2))
    assert format_event(release) == "Alice released their remaining items"
    # The server then sends one ItemSend per released item: all hidden.
    assert session.parse_print_json(item_send(finder=2, receiver=1, item=101, location=600)) is None
    assert session.parse_print_json(item_send(finder=2, receiver=2, item=201, location=600)) is None
    # Other players' finds still show.
    assert session.parse_print_json(item_send(finder=3, receiver=2, item=200, location=501)) is not None


def test_collect_shows_only_the_notice(session):
    assert session.parse_print_json(_notice("Collect", 2)).kind == EventKind.COLLECT
    # Every item for the collecting player is part of the collect, own world included.
    assert session.parse_print_json(item_send(finder=1, receiver=2, item=200, location=500)) is None
    assert session.parse_print_json(item_send(finder=2, receiver=2, item=201, location=600)) is None
    # Her finds for other players still show.
    assert session.parse_print_json(item_send(finder=2, receiver=1, item=100, location=600)) is not None


def test_release_hiding_ignores_other_teams_and_resets_on_connect(session):
    other_team = _notice("Release", 2) | {"team": 1}
    assert session.parse_print_json(other_team) is None
    assert session.parse_print_json(item_send(finder=2, receiver=1, item=100, location=600)) is not None

    session.parse_print_json(_notice("Release", 2))
    from .conftest import CONNECTED
    session.load_connected(CONNECTED)  # a new connection, maybe to a new room
    assert session.parse_print_json(item_send(finder=2, receiver=1, item=100, location=600)) is not None


def test_admin_send_still_shows_after_release(session):
    session.parse_print_json(_notice("Release", 1))
    cheat = item_send(finder=0, receiver=1, item=102, location=-1)
    cheat.update(type="ItemCheat", team=0)
    assert session.parse_print_json(cheat) is not None
