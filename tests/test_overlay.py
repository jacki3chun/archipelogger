"""The OBS overlay: page, live updates, filtering, and settings."""

import asyncio
import json

import aiohttp
import pytest

from archipelogger.config import parse_config
from archipelogger.overlay.server import (OverlayServer, OverlaySink, event_payload, overlay_allows,
                                          write_standalone_page)
from archipelogger.rules import ConfigError, Filters

from .conftest import item_send


async def receive_json(ws, timeout=5):
    msg = await asyncio.wait_for(ws.receive(), timeout)
    return json.loads(msg.data)


def test_serves_the_page_and_pushes_events(session):
    async def scenario():
        server = OverlayServer(port=0)
        await server.start()
        try:
            base = f"http://127.0.0.1:{server.port}"
            async with aiohttp.ClientSession() as http:
                async with http.get(f"{base}/") as resp:
                    assert resp.status == 200 and "Archipelogger overlay" in await resp.text()
                async with http.get(f"{base}/overlay.js") as resp:
                    js = await resp.text()
                    assert resp.status == 200 and "textContent" in js and "innerHTML" not in js
                async with http.get(f"{base}/overlay.css") as resp:
                    assert resp.status == 200 and resp.content_type == "text/css"

                async with http.ws_connect(f"{base}/ws") as ws:
                    assert await receive_json(ws) == {"type": "recent", "events": []}
                    event = session.parse_print_json(item_send(2, 1, 100, 600, flags=1))
                    await server.publish(event_payload(event, session.my_slot))
                    pushed = await receive_json(ws)
                assert pushed["type"] == "event"
                assert pushed["event"]["item"] == "Hookshot" and pushed["event"]["me"] is True

                # A page opened later (OBS reloading) gets recent events to catch up.
                async with http.ws_connect(f"{base}/ws") as ws:
                    recent = await receive_json(ws)
                assert [e["item"] for e in recent["events"]] == ["Hookshot"]
        finally:
            await server.stop()

    asyncio.run(scenario())


def test_standalone_page_needs_no_other_files(tmp_path):
    path = tmp_path / "new folder" / "overlay.html"
    write_standalone_page(path)
    page = path.read_text(encoding="utf-8")
    assert 'id="feed"' in page and "new WebSocket" in page and ".card" in page
    assert "src=" not in page and "href=" not in page
    path.write_text("from an older version", encoding="utf-8")
    write_standalone_page(path)
    assert path.read_text(encoding="utf-8") == page


def test_listens_on_this_computer_only():
    assert OverlayServer().host == "127.0.0.1"


def test_port_in_use_raises():
    async def scenario():
        first = OverlayServer(port=0)
        await first.start()
        try:
            with pytest.raises(OSError):
                await OverlayServer(port=first.port).start()
        finally:
            await first.stop()

    asyncio.run(scenario())


def test_payload_fields(session):
    own = session.parse_print_json(item_send(1, 1, 102, 500, flags=4))
    payload = event_payload(own, session.my_slot)
    assert payload["self_find"] and payload["category"] == "trap" and payload["emoji"] == "💥"
    others = session.parse_print_json(item_send(2, 3, 100, 600, flags=2))
    assert event_payload(others, session.my_slot)["me"] is False


def test_chat_and_server_text_need_opt_in(session):
    chat = session.parse_print_json({"cmd": "PrintJSON", "type": "Chat", "team": 0, "slot": 2,
                                     "message": "hi", "data": [{"text": "Alice: hi"}]})
    other = session.parse_print_json({"cmd": "PrintJSON", "data": [{"text": "Hint points: 0"}]})
    everything = Filters.from_dict({"events": ["chat", "other", "item"]})
    assert not overlay_allows(chat, everything, relay_chat=False, me=session.me)
    assert overlay_allows(chat, everything, relay_chat=True, me=session.me)
    assert not overlay_allows(other, everything, relay_chat=True, me=session.me)


def test_terminal_sink_publishes(session):
    async def scenario():
        sink = OverlaySink(Filters.from_dict({}), relay_chat=False, port=0)
        task = asyncio.create_task(sink.run())
        for _ in range(100):
            if sink.server._runner is not None:
                break
            await asyncio.sleep(0.01)
        try:
            async with aiohttp.ClientSession() as http, \
                    http.ws_connect(f"http://127.0.0.1:{sink.server.port}/ws") as ws:
                await receive_json(ws)  # recent
                sink.handle(session.parse_print_json(item_send(2, 3, 100, 600, flags=1)), session)  # filtered
                sink.handle(session.parse_print_json(item_send(2, 1, 100, 600, flags=1)), session)
                pushed = await receive_json(ws)
            assert pushed["event"]["receiver"] == "Robin"
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(scenario())


def test_overlay_config(tmp_path):
    base = {"archipelago": {"server": "localhost", "slot": "Robin"}}
    config = parse_config({**base, "sinks": {"overlay": {"enabled": True, "port": 9000,
                                                         "filters": {"items": ["trap"]}}}}, tmp_path)
    assert config.overlay.enabled and config.overlay.port == 9000 and not config.overlay.relay_chat
    assert config.overlay.filters.base.items == {"trap"}
    with pytest.raises(ConfigError, match="port"):
        parse_config({**base, "sinks": {"overlay": {"port": 80}}}, tmp_path)
