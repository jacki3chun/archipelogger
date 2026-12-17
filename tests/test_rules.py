import pytest

from archipelogger.rules import ConfigError, Filters, merge_filter_dicts

from .conftest import item_send

PROG, USEFUL, TRAP, FILLER = 1, 2, 4, 0


def ev(session, finder, receiver, flags=PROG):
    return session.parse_print_json(item_send(finder, receiver, 100, 500, flags))


def test_defaults_show_my_important_items_only(session):
    f = Filters.from_dict({})
    me = session.me
    assert f.allows(ev(session, 2, 1, PROG), me)       # received
    assert f.allows(ev(session, 1, 2, TRAP), me)       # sent
    assert not f.allows(ev(session, 2, 1, FILLER), me)  # filler hidden by default
    assert not f.allows(ev(session, 2, 3, PROG), me)   # between others


def test_scope_all(session):
    f = Filters.from_dict({"scope": "all"})
    assert f.allows(ev(session, 2, 3, PROG), session.me)


def test_follow_player_with_own_items(session):
    f = Filters.from_dict({"players": {"alice": {"follow": True, "items": ["progression", "filler"]}}})
    assert f.allows(ev(session, 2, 3, FILLER), session.me)   # Alice -> Bob, Alice's rule
    assert not f.allows(ev(session, 2, 3, USEFUL), session.me)
    assert not f.allows(ev(session, 1, 2, FILLER), session.me)  # involves me: base rule


def test_mute(session):
    f = Filters.from_dict({"scope": "all", "players": {"Bob": {"mute": True}}})
    assert not f.allows(ev(session, 2, 3, PROG), session.me)
    assert f.allows(ev(session, 3, 1, PROG), session.me)  # involves me, still shown
    goal = session.parse_print_json({"cmd": "PrintJSON", "type": "Goal", "team": 0, "slot": 3, "data": []})
    assert not f.allows(goal, session.me)


def test_my_own_entry_overrides_for_me(session):
    f = Filters.from_dict({"players": {"Robin": {"items": ["progression", "useful", "filler", "trap"],
                                                "self_finds": False}}})
    assert f.allows(ev(session, 2, 1, FILLER), session.me)
    assert not f.allows(ev(session, 1, 1, PROG), session.me)


def test_single_player_events_ignore_scope(session):
    f = Filters.from_dict({})
    goal = session.parse_print_json({"cmd": "PrintJSON", "type": "Goal", "team": 0, "slot": 3, "data": []})
    join = session.parse_print_json({"cmd": "PrintJSON", "type": "Join", "team": 0, "slot": 3, "data": []})
    assert f.allows(goal, session.me)
    assert not f.allows(join, session.me)  # join not in default events


@pytest.mark.parametrize("bad", [
    {"scope": "nope"},
    {"events": ["item", "explosion"]},
    {"items": "progression"},
    {"follow": True},
    {"players": {"Alice": {"colour": "red"}}},
])
def test_invalid_filters(bad):
    with pytest.raises(ConfigError):
        Filters.from_dict(bad)


def test_merge_filter_dicts():
    merged = merge_filter_dicts(
        {"scope": "involves_me", "items": ["progression"], "players": {"Alice": {"follow": True}}},
        {"scope": "all", "players": {"Alice": {"items": ["trap"]}, "Bob": {"mute": True}}},
    )
    assert merged == {"scope": "all", "items": ["progression"],
                      "players": {"Alice": {"follow": True, "items": ["trap"]}, "Bob": {"mute": True}}}
