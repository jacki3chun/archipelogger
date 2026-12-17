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


# Chat commands viewers can use, with a short description for the window and docs.
COMMANDS = {
    "checks": "How many of your locations are checked",
    "hints": "Your open hints: items you need and where they are",
    "goal": "Who has reached their goal",
    "players": "Players in the room and their games",
}
TRAP_TITLE = "Send an Archipelago trap"


@dataclass(frozen=True)
class CommandSetting:
    enabled: bool = True
    mods_only: bool = False
    cooldown: int = 30  # seconds between two answers to this command


@dataclass(frozen=True)
class CommandsConfig:
    enabled: bool = False
    user_cooldown: int = 15  # seconds before the same viewer gets another answer
    commands: dict[str, CommandSetting] | None = None

    def setting(self, name: str) -> CommandSetting:
        return (self.commands or {}).get(name, CommandSetting())


@dataclass(frozen=True)
class TrapsConfig:
    enabled: bool = False
    title: str = TRAP_TITLE
    cost: int = 500
    cooldown: int = 60  # seconds between two redemptions, enforced by Twitch; 0 = none
    players: tuple[str, ...] = ()  # slot names that agreed to get traps
    items: dict[str, tuple[str, ...]] | None = None  # game -> trap item names; missing = automatic
    admin_password_file: Path = Path(".archipelago-admin")

    def allows_player(self, name: str) -> bool:
        return name.casefold() in {p.casefold() for p in self.players}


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
    commands: CommandsConfig = CommandsConfig()
    traps: TrapsConfig = TrapsConfig()

    @property
    def bot_enabled(self) -> bool:
        """Whether archipelogger reads the channel's chat or Channel Points."""
        return self.commands.enabled or self.traps.enabled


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
    commands = parse_commands(_table(twitch, "commands", "sinks.twitch.commands"))
    traps = parse_traps(_table(twitch, "traps", "sinks.twitch.traps"), base_dir)
    if (commands.enabled or traps.enabled) and not (client_id and channel):
        raise ConfigError("[sinks.twitch] client_id and channel are needed for chat commands and traps")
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
            commands=commands,
            traps=traps,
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


def _int(data: dict[str, Any], key: str, default: int, low: int, high: int, where: str) -> int:
    value = data.get(key, default)
    if not isinstance(value, int) or isinstance(value, bool) or not low <= value <= high:
        raise ConfigError(f"[{where}] {key} must be a whole number from {low} to {high}")
    return value


def parse_commands(data: dict[str, Any]) -> CommandsConfig:
    where = "sinks.twitch.commands"
    settings = {}
    for name in COMMANDS:
        c = _table(data, name, f"{where}.{name}")
        settings[name] = CommandSetting(
            enabled=_bool(c, "enabled", True, f"{where}.{name}"),
            mods_only=_bool(c, "mods_only", False, f"{where}.{name}"),
            cooldown=_int(c, "cooldown", 30, 0, 3600, f"{where}.{name}"))
    return CommandsConfig(enabled=_bool(data, "enabled", False, where),
                          user_cooldown=_int(data, "user_cooldown", 15, 0, 3600, where),
                          commands=settings)


def parse_traps(data: dict[str, Any], base_dir: Path) -> TrapsConfig:
    where = "sinks.twitch.traps"
    title = _str(data, "title", where) or TRAP_TITLE
    if len(title) > 45:
        raise ConfigError(f"[{where}] title can be at most 45 characters (a Twitch limit)")
    players = data.get("players", [])
    if not isinstance(players, list) or not all(isinstance(p, str) for p in players):
        raise ConfigError(f"[{where}] players must be a list of slot names")
    items_table = _table(data, "items", f"{where}.items")
    items: dict[str, tuple[str, ...]] = {}
    for game, names in items_table.items():
        if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
            raise ConfigError(f'[{where}.items] "{game}" must be a list of item names')
        items[game] = tuple(n.strip() for n in names if n.strip())
    pw_file = Path(_str(data, "admin_password_file", where) or ".archipelago-admin")
    return TrapsConfig(
        enabled=_bool(data, "enabled", False, where), title=title,
        cost=_int(data, "cost", 500, 1, 1_000_000_000, where),
        cooldown=_int(data, "cooldown", 60, 0, 604800, where),
        players=tuple(p.strip() for p in players if p.strip()), items=items,
        admin_password_file=pw_file if pw_file.is_absolute() else base_dir / pw_file)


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
