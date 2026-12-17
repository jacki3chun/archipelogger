import pytest

from archipelogger.datapackage import DataPackage
from archipelogger.parser import Session

GAMES = {
    "Archipelago": {"item_name_to_id": {"Nothing": -1}, "location_name_to_id": {"Cheat Console": -1},
                    "checksum": "aaa"},
    "Zelda": {"item_name_to_id": {"Hookshot": 100, "Rupee": 101, "Ice Trap": 102},
              "location_name_to_id": {"Lost Woods": 500, "Kakariko Well": 501}, "checksum": "zzz"},
    "Metroid": {"item_name_to_id": {"Morph Ball": 200, "Missile": 201},
                "location_name_to_id": {"Brinstar Pillar": 600}, "checksum": "mmm"},
}

CONNECTED = {
    "cmd": "Connected", "team": 0, "slot": 1,
    "players": [
        {"team": 0, "slot": 1, "alias": "Robin", "name": "Robin"},
        {"team": 0, "slot": 2, "alias": "Alice", "name": "Alice"},
        {"team": 0, "slot": 3, "alias": "Bob", "name": "Bob"},
    ],
    "slot_info": {
        "1": {"name": "Robin", "game": "Zelda", "type": 1, "group_members": []},
        "2": {"name": "Alice", "game": "Metroid", "type": 1, "group_members": []},
        "3": {"name": "Bob", "game": "Zelda", "type": 1, "group_members": []},
    },
}


def item_send(finder: int, receiver: int, item: int, location: int, flags: int = 0) -> dict:
    return {
        "cmd": "PrintJSON", "type": "ItemSend", "receiving": receiver,
        "item": {"item": item, "location": location, "player": finder, "flags": flags},
        "data": [{"type": "player_id", "text": str(finder)}, {"text": " sent "},
                 {"type": "item_id", "text": str(item), "player": receiver, "flags": flags}],
    }


@pytest.fixture
def session() -> Session:
    dp = DataPackage()
    for game, data in GAMES.items():
        dp.add_game(game, data)
    s = Session(dp)
    s.load_connected(CONNECTED)
    return s
