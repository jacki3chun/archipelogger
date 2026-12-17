"""A minimal text-only Archipelago client: connects to a slot and reports PrintJSON events."""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

import aiohttp

from .config import ArchipelagoConfig
from .datapackage import DataPackage
from .events import Event
from .parser import Session

log = logging.getLogger(__name__)

DEFAULT_PORT = 38281
CLIENT_VERSION = {"major": 0, "minor": 6, "build": 0, "class": "Version"}


class FatalConnectionError(Exception):
    """The server refused us in a way retrying will not fix (wrong slot, password...)."""


def candidate_urls(server: str) -> list[str]:
    """URLs to try for a server address. Without a scheme, try secure first, like the AP clients."""
    server = server.strip().rstrip("/")
    if "://" in server:
        return [server]
    host_part = server.rsplit("]", 1)[-1]  # ignore colons inside an IPv6 literal
    if ":" not in host_part:
        server = f"{server}:{DEFAULT_PORT}"
    return [f"wss://{server}", f"ws://{server}"]


class ArchipelagoClient:
    def __init__(
        self,
        config: ArchipelagoConfig,
        datapackage: DataPackage,
        on_event: Callable[[Event, Session], None],
        raw_packet_log: Path | None = None,
        on_status: Callable[[str, str], None] | None = None,
    ) -> None:
        self.config = config
        self.session = Session(datapackage)
        self.on_event = on_event
        self.raw_packet_log = raw_packet_log
        # Called with ("connecting" | "online" | "offline", detail text).
        self.on_status = on_status or (lambda status, detail: None)
        self._logged_in = False
        self._uuid = str(uuid.uuid4())
        self._url: str | None = None  # the URL that worked last time

    async def run(self) -> None:
        """Connect and keep reconnecting until a fatal error or cancellation."""
        delay = 2
        async with aiohttp.ClientSession() as http:
            while True:
                self._logged_in = False
                self.on_status("connecting", self.config.server)
                try:
                    await self._connect_any(http)
                except FatalConnectionError as exc:
                    self.on_status("offline", str(exc))
                    raise
                except (aiohttp.ClientError, OSError, asyncio.TimeoutError, ProtocolError) as exc:
                    log.warning("Connection problem: %s", exc or type(exc).__name__)
                if self._logged_in:
                    delay = 2
                self.on_status("offline", f"reconnecting in {delay}s")
                log.info("Reconnecting in %ss...", delay)
                await asyncio.sleep(delay)
                delay = min(delay * 2, 60)

    async def _connect_any(self, http: aiohttp.ClientSession) -> None:
        urls = [self._url] if self._url else candidate_urls(self.config.server)
        last_exc: Exception | None = None
        for url in urls:
            try:
                ws = await http.ws_connect(url, heartbeat=30, max_msg_size=0,
                                           timeout=aiohttp.ClientWSTimeout(ws_close=10))
            except (aiohttp.ClientError, OSError, asyncio.TimeoutError) as exc:
                log.debug("Could not open %s: %s", url, exc)
                last_exc = exc
                continue
            self._url = url
            log.info("Connected to %s", url)
            async with ws:
                await self._session(ws)
                return
        assert last_exc is not None
        raise last_exc

    async def _session(self, ws: aiohttp.ClientWebSocketResponse) -> None:
        """Run one connection until the server closes it."""
        async for msg in ws:
            if msg.type != aiohttp.WSMsgType.TEXT:
                if msg.type == aiohttp.WSMsgType.ERROR:
                    raise ProtocolError(f"websocket error: {ws.exception()}")
                continue
            try:
                packets = json.loads(msg.data)
            except ValueError as exc:
                raise ProtocolError(f"server sent invalid JSON: {exc}") from exc
            for packet in packets:
                self._log_raw(packet)
                await self._handle(ws, packet)
        log.warning("Server closed the connection")

    async def _handle(self, ws: aiohttp.ClientWebSocketResponse, packet: dict[str, Any]) -> None:
        cmd = packet.get("cmd")
        if cmd == "RoomInfo":
            await self._on_room_info(ws, packet)
        elif cmd == "DataPackage":
            self.session.datapackage.add_games(packet.get("data", {}).get("games", {}))
            await self._send_connect(ws)
        elif cmd == "Connected":
            self.session.load_connected(packet)
            me = self.session.me
            log.info("Logged in as %s (slot %s, %s) in a room of %d players",
                     me.name if me else self.config.slot, self.session.my_slot,
                     me.game if me else "?", len(self.session.players))
            self._logged_in = True
            self.on_status("online", f"{me.name if me else self.config.slot} @ {self.config.server}")
        elif cmd == "ConnectionRefused":
            errors = ", ".join(packet.get("errors", [])) or "no reason given"
            raise FatalConnectionError(f"Server refused the connection: {errors}{_hint(packet)}")
        elif cmd == "PrintJSON":
            event = self.session.parse_print_json(packet)
            if event is not None:
                self.on_event(event, self.session)
        elif cmd == "InvalidPacket":
            log.warning("Server rejected a packet: %s", packet.get("text", packet))

    async def _on_room_info(self, ws: aiohttp.ClientWebSocketResponse, packet: dict[str, Any]) -> None:
        if packet.get("password") and not self.config.password:
            log.warning("This room has a password but none is set in config.toml")
        checksums: dict[str, str] = packet.get("datapackage_checksums", {}) or {}
        games = set(packet.get("games", [])) | set(checksums)
        missing = set(self.session.datapackage.load_cached(checksums))
        missing |= games - set(checksums)  # servers without checksums: always fetch
        if missing:
            log.info("Downloading item names for %d game(s)", len(missing))
            await ws.send_json([{"cmd": "GetDataPackage", "games": sorted(missing)}])
        else:
            await self._send_connect(ws)

    async def _send_connect(self, ws: aiohttp.ClientWebSocketResponse) -> None:
        await ws.send_json([{
            "cmd": "Connect",
            "password": self.config.password,
            "game": "",
            "name": self.config.slot,
            "uuid": self._uuid,
            "version": CLIENT_VERSION,
            "items_handling": 0,
            "tags": ["TextOnly"],
            "slot_data": False,
        }])

    def _log_raw(self, packet: dict[str, Any]) -> None:
        if self.raw_packet_log is None:
            return
        try:
            with self.raw_packet_log.open("a", encoding="utf-8") as f:
                f.write(json.dumps(packet) + "\n")
        except OSError as exc:
            log.warning("Could not write raw packet log: %s", exc)
            self.raw_packet_log = None


class ProtocolError(Exception):
    pass


def _hint(packet: dict[str, Any]) -> str:
    errors = set(packet.get("errors", []))
    if "InvalidSlot" in errors:
        return " (check [archipelago] slot: it must match a player name in this room)"
    if "InvalidPassword" in errors:
        return " (check [archipelago] password)"
    return ""
