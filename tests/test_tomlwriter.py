import tomllib
from pathlib import Path

from archipelogger import tomlwriter
from archipelogger.config import parse_config

ROOT = Path(__file__).resolve().parent.parent


def test_round_trip():
    data = {
        "cache_dir": ".cache/datapackage",
        "archipelago": {"server": "archipelago.gg:38281", "slot": "Robin", "password": 'p"a\\ss\n'},
        "filters": {"scope": "all", "items": ["progression", "trap"], "self_finds": False,
                    "players": {"Alice B.": {"follow": True}, "Bob": {"items": []}, "ñandú": {"mute": True}}},
        "sinks": {"console": {"enabled": True, "color": False}},
        "numbers": {"a": 1, "b": 2.5},
        "empty": {},
    }
    text = tomlwriter.dumps(data, header="hello\nworld")
    assert text.startswith("# hello\n# world\n")
    assert tomllib.loads(text) == data


def test_example_config_round_trips():
    with (ROOT / "config.example.toml").open("rb") as f:
        data = tomllib.load(f)
    again = tomllib.loads(tomlwriter.dumps(data))
    assert again == data
    parse_config(again, base_dir=ROOT)
