"""Item and location names per game, with an on-disk cache keyed by the server's checksums."""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

# Locations the server itself uses for !getitem and server-sent items.
SPECIAL_LOCATIONS = {-1: "Cheat Console", -2: "Server"}


class DataPackage:
    def __init__(self, cache_dir: Path | None = None) -> None:
        self.cache_dir = cache_dir
        self._items: dict[str, dict[int, str]] = {}
        self._locations: dict[str, dict[int, str]] = {}

    # -- loading -------------------------------------------------------------

    def load_cached(self, checksums: dict[str, str]) -> list[str]:
        """Load every game whose checksum is in the cache. Returns the games still missing."""
        missing = []
        for game, checksum in checksums.items():
            path = self._cache_path(game, checksum)
            if path is not None and path.is_file():
                try:
                    self.add_game(game, json.loads(path.read_text(encoding="utf-8")))
                    continue
                except (OSError, ValueError) as exc:
                    log.warning("Ignoring unreadable cache file %s: %s", path, exc)
            missing.append(game)
        return missing

    def add_games(self, games: dict[str, Any]) -> None:
        """Add the `data.games` mapping from a DataPackage packet, caching each game."""
        for game, data in games.items():
            self.add_game(game, data)
            path = self._cache_path(game, data.get("checksum"))
            if path is not None:
                try:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text(json.dumps(data), encoding="utf-8")
                except OSError as exc:
                    log.warning("Could not cache data package for %s: %s", game, exc)

    def add_game(self, game: str, data: dict[str, Any]) -> None:
        self._items[game] = {int(i): n for n, i in data.get("item_name_to_id", {}).items()}
        self._locations[game] = {int(i): n for n, i in data.get("location_name_to_id", {}).items()}

    def _cache_path(self, game: str, checksum: str | None) -> Path | None:
        if self.cache_dir is None or not checksum:
            return None
        safe_game = re.sub(r"[^A-Za-z0-9_.-]+", "_", game)[:80]
        safe_sum = re.sub(r"[^A-Za-z0-9]+", "", checksum)[:64]
        return self.cache_dir / f"{safe_game}-{safe_sum}.json"

    # -- lookups -------------------------------------------------------------

    def item_name(self, game: str, item_id: int) -> str:
        name = self._items.get(game, {}).get(item_id)
        if name is None:
            name = self._search(self._items, item_id)
        return name or f"Unknown item {item_id}"

    def item_names(self, game: str) -> list[str]:
        """Every item name of a game, sorted."""
        return sorted(self._items.get(game, {}).values(), key=str.casefold)

    def location_name(self, game: str, location_id: int) -> str:
        if location_id in SPECIAL_LOCATIONS:
            return SPECIAL_LOCATIONS[location_id]
        name = self._locations.get(game, {}).get(location_id)
        if name is None:
            name = self._search(self._locations, location_id)
        return name or f"Unknown location {location_id}"

    @staticmethod
    def _search(tables: dict[str, dict[int, str]], id_: int) -> str | None:
        # Fallback when a game is unknown: IDs are usually unique across games.
        for table in tables.values():
            if id_ in table:
                return table[id_]
        return None
