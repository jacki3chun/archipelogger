"""Load and validate config.toml."""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .rules import ConfigError, Filters, merge_filter_dicts


@dataclass(frozen=True)
class ArchipelagoConfig:
    server: str
    slot: str
    password: str = ""


@dataclass(frozen=True)
class ConsoleConfig:
    enabled: bool
    color: bool
    filters: Filters


@dataclass(frozen=True)
class TwitchConfig:
    enabled: bool
    client_id: str
    channel: str
    relay_chat: bool
    emoji: bool
    batch_seconds: float
    max_messages_per_batch: int
    token_file: Path
    filters: Filters


@dataclass(frozen=True)
class OverlayConfig:
    enabled: bool
    port: int
    relay_chat: bool
    filters: Filters


@dataclass(frozen=True)
class Config:
    archipelago: ArchipelagoConfig
    console: ConsoleConfig
    twitch: TwitchConfig
    overlay: OverlayConfig
    cache_dir: Path
    raw_packet_log: Path | None


def load_config(path: Path) -> Config:
    try:
        data = read_toml(path)
    except FileNotFoundError:
        raise ConfigError(f"{path} not found. Copy config.example.toml to {path.name} and edit it.")
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:
        raise ConfigError(f"{path}: {exc}") from exc
    return parse_config(data, base_dir=path.resolve().parent)


def parse_config(data: dict[str, Any], base_dir: Path) -> Config:
    ap = _table(data, "archipelago")
    server = ap.get("server")
    slot = ap.get("slot")
    if not isinstance(server, str) or not server.strip():
        raise ConfigError("[archipelago] server is required, e.g. \"archipelago.gg:38281\"")
    if not isinstance(slot, str) or not slot.strip():
        raise ConfigError("[archipelago] slot is required: your slot (player) name")
    password = ap.get("password", "")
    if not isinstance(password, str):
        raise ConfigError("[archipelago] password must be a string")

    global_filters = _table(data, "filters")
    Filters.from_dict(global_filters)  # validate even if no output uses it as-is

    sinks = _table(data, "sinks")
    console = _table(sinks, "console", "sinks.console")
    console_filters = Filters.from_dict(
        merge_filter_dicts(global_filters, _table(console, "filters", "sinks.console.filters")),
        where="sinks.console.filters",
    )

    twitch = _table(sinks, "twitch", "sinks.twitch")
    twitch_filters = Filters.from_dict(
        merge_filter_dicts(global_filters, _table(twitch, "filters", "sinks.twitch.filters")),
        where="sinks.twitch.filters",
    )
    twitch_enabled = _bool(twitch, "enabled", False, "sinks.twitch")
    client_id = _str(twitch, "client_id", "sinks.twitch")
    channel = normalize_channel(_str(twitch, "channel", "sinks.twitch"))
    if twitch_enabled and not client_id:
        raise ConfigError("[sinks.twitch] client_id is required to post to Twitch: register an app "
                          "at dev.twitch.tv/console (client type Public) and paste its Client ID")
    if twitch_enabled and not channel:
        raise ConfigError("[sinks.twitch] channel is required: the Twitch channel to post in")
    batch_seconds = twitch.get("batch_seconds", 2)
    max_batch = twitch.get("max_messages_per_batch", 3)
    if not isinstance(batch_seconds, (int, float)) or isinstance(batch_seconds, bool) or not 0 <= batch_seconds <= 60:
        raise ConfigError("[sinks.twitch] batch_seconds must be a number from 0 to 60")
    if not isinstance(max_batch, int) or isinstance(max_batch, bool) or not 1 <= max_batch <= 20:
        raise ConfigError("[sinks.twitch] max_messages_per_batch must be a whole number from 1 to 20")
    token_file = Path(_str(twitch, "token_file", "sinks.twitch") or ".twitch-token.json")

    overlay = _table(sinks, "overlay", "sinks.overlay")
    overlay_filters = Filters.from_dict(
        merge_filter_dicts(global_filters, _table(overlay, "filters", "sinks.overlay.filters")),
        where="sinks.overlay.filters",
    )
    port = overlay.get("port", 8765)
    if not isinstance(port, int) or isinstance(port, bool) or not 1024 <= port <= 65535:
        raise ConfigError("[sinks.overlay] port must be a whole number from 1024 to 65535")

    cache_dir = Path(data.get("cache_dir", ".cache/datapackage"))
    raw_log = data.get("raw_packet_log") or None
    return Config(
        archipelago=ArchipelagoConfig(server=server.strip(), slot=slot.strip(), password=password),
        console=ConsoleConfig(
            enabled=_bool(console, "enabled", True, "sinks.console"),
            color=_bool(console, "color", True, "sinks.console"),
            filters=console_filters,
        ),
        twitch=TwitchConfig(
            enabled=twitch_enabled,
            client_id=client_id,
            channel=channel,
            relay_chat=_bool(twitch, "relay_chat", False, "sinks.twitch"),
            emoji=_bool(twitch, "emoji", True, "sinks.twitch"),
            batch_seconds=float(batch_seconds),
            max_messages_per_batch=max_batch,
            token_file=token_file if token_file.is_absolute() else base_dir / token_file,
            filters=twitch_filters,
        ),
        overlay=OverlayConfig(
            enabled=_bool(overlay, "enabled", False, "sinks.overlay"),
            port=port,
            relay_chat=_bool(overlay, "relay_chat", False, "sinks.overlay"),
            filters=overlay_filters,
        ),
        cache_dir=cache_dir if cache_dir.is_absolute() else base_dir / cache_dir,
        raw_packet_log=(base_dir / raw_log) if raw_log else None,
    )


def read_toml(path: Path) -> dict[str, Any]:
    """Parse a TOML file, accepting the byte-order mark some Windows editors add."""
    return tomllib.loads(path.read_bytes().decode("utf-8-sig"))


def _table(data: dict[str, Any], key: str, where: str | None = None) -> dict[str, Any]:
    value = data.get(key, {})
    if not isinstance(value, dict):
        raise ConfigError(f"[{where or key}] must be a table")
    return value


def _bool(data: dict[str, Any], key: str, default: bool, where: str) -> bool:
    value = data.get(key, default)
    if not isinstance(value, bool):
        raise ConfigError(f"[{where}] {key} must be true or false")
    return value


def _str(data: dict[str, Any], key: str, where: str) -> str:
    value = data.get(key, "")
    if not isinstance(value, str):
        raise ConfigError(f"[{where}] {key} must be a string")
    return value.strip()


def normalize_channel(value: str) -> str:
    """Accept "name", "#name", "@name" or a twitch.tv URL."""
    value = value.strip().rstrip("/")
    value = re.sub(r"^(https?://)?(www\.)?twitch\.tv/", "", value, flags=re.I)
    return value.lstrip("#@").lower()
