"""A local web server for the OBS overlay: serves the page and pushes events to it.

It listens on 127.0.0.1 only, so the overlay is reachable from this computer (where OBS
runs) and not from the network.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
import weakref
from collections import deque
from pathlib import Path
from typing import Any

from aiohttp import WSMsgType, web

from ..events import Event, EventKind
from ..formatter import emoji_for, format_event, primary_category
from ..paths import resource_path
from ..rules import Filters

log = logging.getLogger(__name__)

HOST = "127.0.0.1"
DEFAULT_PORT = 8765
RECENT = 30
STATIC_FILES = {
    "/": ("index.html", "text/html"),
    "/overlay.css": ("overlay.css", "text/css"),
    "/overlay.js": ("overlay.js", "application/javascript"),
}
CHAT_KINDS = frozenset({EventKind.CHAT, EventKind.SERVER_CHAT})
NEVER_SHOWN = frozenset({EventKind.OTHER})


def event_payload(event: Event, me_slot: int | None) -> dict[str, Any]:
    """What the overlay page gets for one event (names are rendered as text there)."""
    return {
        "kind": str(event.kind),
        "category": primary_category(event),
        "emoji": emoji_for(event),
        "sender": event.sender.name if event.sender else None,
        "receiver": event.receiver.name if event.receiver else None,
        "item": event.item,
        "location": event.location,
        "hint_found": event.hint_found,
        "message": event.message,
        "text": format_event(event),
        "self_find": event.is_self_find,
        "me": me_slot is not None and any(p.slot == me_slot for p in event.players),
        "time": int(event.timestamp.timestamp() * 1000),
    }


def standalone_page() -> str:
    """The overlay as one HTML file, with its style and script inside."""
    def read(name: str) -> str:
        return resource_path(f"overlay/static/{name}").read_text(encoding="utf-8")

    page = read("index.html")
    for tag, inlined in (
        ('<link rel="stylesheet" href="overlay.css">', f"<style>\n{read('overlay.css')}</style>"),
        ('<script src="overlay.js"></script>', f"<script>\n{read('overlay.js')}</script>"),
    ):
        if tag not in page:
            raise ValueError(f"index.html has no {tag}")
        page = page.replace(tag, inlined)
    return page


def write_standalone_page(path: Path) -> None:
    """Save the page for OBS, which can then load it before archipelogger is running."""
    page = standalone_page()
    if path.is_file() and path.read_text(encoding="utf-8", errors="replace") == page:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(page, encoding="utf-8")


def overlay_allows(event: Event, filters: Filters, relay_chat: bool, me: Any) -> bool:
    if event.kind in NEVER_SHOWN or (event.kind in CHAT_KINDS and not relay_chat):
        return False
    return filters.allows(event, me)


class OverlayServer:
    def __init__(self, port: int = DEFAULT_PORT, host: str = HOST) -> None:
        self.port = port
        self.host = host
        self.recent: deque[dict[str, Any]] = deque(maxlen=RECENT)
        self._clients: weakref.WeakSet[web.WebSocketResponse] = weakref.WeakSet()
        self._runner: web.AppRunner | None = None
        self._loop: asyncio.AbstractEventLoop | None = None

    @property
    def url(self) -> str:
        return f"http://localhost:{self.port}/"

    async def start(self) -> None:
        """Start listening. Raises OSError if the port is taken."""
        app = web.Application()
        for path in STATIC_FILES:
            app.router.add_get(path, self._static)
        app.router.add_get("/ws", self._ws)
        runner = web.AppRunner(app, access_log=None)
        await runner.setup()
        site = web.TCPSite(runner, self.host, self.port)
        try:
            await site.start()
        except OSError:
            await runner.cleanup()
            raise
        if self.port == 0:  # tests ask for any free port
            self.port = site._server.sockets[0].getsockname()[1]  # type: ignore[union-attr]
        self._runner = runner
        self._loop = asyncio.get_running_loop()
        log.info("Overlay running at %s", self.url)

    async def stop(self) -> None:
        for ws in list(self._clients):
            await ws.close()
        if self._runner is not None:
            await self._runner.cleanup()
            self._runner = None

    # -- publishing ------------------------------------------------------------------

    async def publish(self, payload: dict[str, Any]) -> None:
        self.recent.append(payload)
        message = json.dumps({"type": "event", "event": payload})
        for ws in list(self._clients):
            try:
                await ws.send_str(message)
            except (ConnectionError, RuntimeError):
                pass

    def publish_threadsafe(self, payload: dict[str, Any]) -> None:
        """Publish from another thread (the window)."""
        if self._loop is not None and not self._loop.is_closed():
            asyncio.run_coroutine_threadsafe(self.publish(payload), self._loop)

    # -- handlers --------------------------------------------------------------------

    async def _static(self, request: web.Request) -> web.StreamResponse:
        name, content_type = STATIC_FILES[request.path]
        path = resource_path(f"overlay/static/{name}")
        return web.Response(body=path.read_bytes(), content_type=content_type, charset="utf-8",
                            headers={"Cache-Control": "no-store"})

    async def _ws(self, request: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse(heartbeat=30)
        await ws.prepare(request)
        self._clients.add(ws)
        await ws.send_str(json.dumps({"type": "recent", "events": list(self.recent)}))
        async for msg in ws:  # the page sends nothing; this waits for it to go away
            if msg.type == WSMsgType.ERROR:
                break
        self._clients.discard(ws)
        return ws


class OverlaySink:
    """Terminal mode: filter events and push them to the overlay server."""

    def __init__(self, filters: Filters, relay_chat: bool, port: int) -> None:
        self.filters = filters
        self.relay_chat = relay_chat
        self.server = OverlayServer(port)

    def handle(self, event: Event, session: Any) -> None:
        if not overlay_allows(event, self.filters, self.relay_chat, session.me):
            return
        payload = event_payload(event, session.my_slot)
        if self.server._loop is not None:
            asyncio.ensure_future(self.server.publish(payload))

    async def run(self) -> None:
        await self.server.start()
        try:
            await asyncio.Event().wait()
        finally:
            await self.server.stop()


def sample_event_payload() -> dict[str, Any]:
    """A made-up event for the window's "Send test event" button."""
    return {"kind": "item", "category": "progression", "emoji": "⭐", "sender": "Archipelogger",
            "receiver": "you", "item": "Test Item", "location": "Overlay check", "hint_found": None,
            "message": None, "text": "Archipelogger sent Test Item to you (Overlay check)",
            "self_find": False, "me": True, "time": int(time.time() * 1000)}
