"""End-to-end: the real client against a small fake Archipelago server."""

import asyncio
import json

import pytest
from aiohttp import web

from archipelogger.ap_client import ArchipelagoClient, FatalConnectionError
from archipelogger.config import ArchipelagoConfig
from archipelogger.datapackage import DataPackage

from .conftest import CONNECTED, GAMES, item_send


class FakeServer:
    def __init__(self, refuse: list[str] | None = None) -> None:
        self.refuse = refuse
        self.received: list[dict] = []

    async def handler(self, request):
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        await ws.send_json([{"cmd": "RoomInfo", "password": False, "games": list(GAMES),
                             "datapackage_checksums": {g: d["checksum"] for g, d in GAMES.items()}}])
        async for msg in ws:
            for packet in json.loads(msg.data):
                self.received.append(packet)
                if packet["cmd"] == "GetDataPackage":
                    games = {g: GAMES[g] for g in packet["games"]}
                    await ws.send_json([{"cmd": "DataPackage", "data": {"games": games}}])
                elif packet["cmd"] == "Connect":
                    if self.refuse:
                        await ws.send_json([{"cmd": "ConnectionRefused", "errors": self.refuse}])
                        continue
                    await ws.send_json([CONNECTED])
                    await ws.send_json([item_send(2, 1, 100, 600, flags=1)])
                    await ws.close()
        return ws

    async def start(self):
        app = web.Application()
        app.router.add_get("/", self.handler)
        self.runner = web.AppRunner(app)
        await self.runner.setup()
        site = web.TCPSite(self.runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        return f"ws://127.0.0.1:{port}"

    async def stop(self):
        await self.runner.cleanup()


def test_connects_resolves_and_caches(tmp_path):
    async def scenario():
        server = FakeServer()
        url = await server.start()
        events = []
        got_two = asyncio.Event()

        def on_event(event, session):
            events.append(event)
            if len(events) == 2:
                got_two.set()

        client = ArchipelagoClient(ArchipelagoConfig(server=url, slot="Robin"),
                                   DataPackage(tmp_path), on_event)
        client_task = asyncio.create_task(client.run())
        # The server closes after one event; the client reconnects (2s backoff) and gets another.
        await asyncio.wait_for(got_two.wait(), timeout=10)
        client_task.cancel()
        await server.stop()
        return server, events

    server, events = asyncio.run(scenario())
    assert events[0].item == "Hookshot" and events[0].sender.name == "Alice"
    cmds = [p["cmd"] for p in server.received if p["cmd"] not in ("Get", "SetNotify")]
    # Names were downloaded once, then served from the cache on reconnect.
    assert cmds == ["GetDataPackage", "Connect", "Connect"]
    connect = server.received[1]
    assert connect["tags"] == ["TextOnly"] and connect["name"] == "Robin" and connect["items_handling"] == 0
    assert len(list(tmp_path.glob("*.json"))) == len(GAMES)


def test_refused_is_fatal(tmp_path):
    async def scenario():
        server = FakeServer(refuse=["InvalidSlot"])
        url = await server.start()
        client = ArchipelagoClient(ArchipelagoConfig(server=url, slot="Nobody"),
                                   DataPackage(tmp_path), lambda e, s: None)
        try:
            with pytest.raises(FatalConnectionError, match="InvalidSlot"):
                await asyncio.wait_for(client.run(), timeout=10)
        finally:
            await server.stop()

    asyncio.run(scenario())
