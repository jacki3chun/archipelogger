from pathlib import Path

import pytest

from archipelogger.ap_client import candidate_urls
from archipelogger.config import load_config, parse_config
from archipelogger.rules import ConfigError

ROOT = Path(__file__).resolve().parent.parent


def test_example_config_loads():
    config = load_config(ROOT / "config.example.toml")
    assert config.archipelago.server == "archipelago.gg:38281"
    assert config.console.enabled
    assert config.cache_dir == ROOT / ".cache" / "datapackage"


def test_console_filters_layer_on_global():
    config = parse_config({
        "archipelago": {"server": "localhost", "slot": "Robin"},
        "filters": {"items": ["progression"]},
        "sinks": {"console": {"filters": {"scope": "all"}}},
    }, base_dir=ROOT)
    assert config.console.filters.scope == "all"
    assert config.console.filters.base.items == {"progression"}


def test_missing_slot():
    with pytest.raises(ConfigError, match="slot"):
        parse_config({"archipelago": {"server": "localhost"}}, base_dir=ROOT)


def test_candidate_urls():
    assert candidate_urls("archipelago.gg:38281") == ["wss://archipelago.gg:38281", "ws://archipelago.gg:38281"]
    assert candidate_urls("localhost") == ["wss://localhost:38281", "ws://localhost:38281"]
    assert candidate_urls("ws://localhost:1234/") == ["ws://localhost:1234"]


def test_config_with_byte_order_mark(tmp_path):
    path = tmp_path / "config.toml"
    path.write_bytes(b"\xef\xbb\xbf" + b'[archipelago]\nserver = "localhost"\nslot = "Robin"\n')
    assert load_config(path).archipelago.slot == "Robin"
