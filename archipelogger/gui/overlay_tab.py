"""The Overlay tab: run the OBS overlay page, build its address, and choose what it shows."""

from __future__ import annotations

import asyncio
import logging
import threading
import tkinter as tk
import webbrowser
from collections.abc import Callable
from dataclasses import dataclass
from tkinter import ttk
from typing import TYPE_CHECKING, Any
from urllib.parse import urlencode

from ..overlay.server import (DEFAULT_PORT, OverlayServer, event_payload, overlay_allows, sample_event_payload,
                              write_standalone_page)
from ..rules import Filters
from .output_filters import OutputFilters

if TYPE_CHECKING:
    from .app import App
    from .worker import EventMsg

log = logging.getLogger("archipelogger.overlay")

MUTED = "#6e7781"
SIZES = [("Small", 0.8), ("Normal", 1.0), ("Large", 1.3), ("Extra large", 1.6)]
THEMES = [("Dark cards", "dark"), ("Light cards", "light"), ("Text only", "clear")]
SIDES = [("Left", "left"), ("Right", "right")]
ORDERS = [("At the bottom", "bottom"), ("At the top", "top")]
DEFAULT_STYLE = {"max": 6, "fade": 15, "align": "left", "newest": "bottom", "scale": 1.0, "theme": "dark"}
OBS_HELP = ("In OBS: Sources → + → Browser. Paste the address, and set Width 600 and Height 800 "
            "(or what fits your layout). OBS and archipelogger can be opened in any order. Changing "
            "the look or port here changes the address: paste the new one into OBS.")
PAGE_NAME = "overlay.html"


@dataclass(frozen=True)
class OverlayMsg:
    kind: str  # started | failed | stopped
    text: str = ""


class OverlayHost:
    """Runs the overlay server on its own thread and event loop."""

    def __init__(self, port: int, post: Callable[[OverlayMsg], None]) -> None:
        self.port = port
        self.post = post
        self.server = OverlayServer(port)
        self._loop: asyncio.AbstractEventLoop | None = None
        self._stop: asyncio.Event | None = None
        self._stop_requested = threading.Event()
        threading.Thread(target=lambda: asyncio.run(self._main()), name="overlay", daemon=True).start()

    async def _main(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._stop = asyncio.Event()
        try:
            await self.server.start()
        except OSError as exc:
            self.post(OverlayMsg("failed", f"Port {self.port} is not available ({exc.strerror or exc}). "
                                           "Pick another port."))
            return
        self.post(OverlayMsg("started", self.server.url))
        if not self._stop_requested.is_set():
            await self._stop.wait()
        await self.server.stop()
        self.post(OverlayMsg("stopped"))

    def stop(self) -> None:
        self._stop_requested.set()
        if self._loop is not None and self._stop is not None and not self._loop.is_closed():
            self._loop.call_soon_threadsafe(self._stop.set)

    def publish(self, payload: dict[str, Any]) -> None:
        self.server.publish_threadsafe(payload)


class OverlayTab:
    def __init__(self, app: App) -> None:
        self.app = app
        sinks = app.data.setdefault("sinks", {})
        self.odata: dict[str, Any] = sinks.setdefault("overlay", {})
        self.odata.setdefault("enabled", False)
        self.odata.setdefault("port", DEFAULT_PORT)
        self.odata.setdefault("relay_chat", False)
        style = self.odata.setdefault("style", {})
        for key, value in DEFAULT_STYLE.items():
            style.setdefault(key, value)
        self.host: OverlayHost | None = None
        self.filters: Filters | None = None
        self._running = False
        self._restart_job: str | None = None
        self.page = app.config_path.with_name(PAGE_NAME)
        self._page_ok = self._write_page()
        self._build()
        self.filters = self.output.current_filters()
        self._update_url()
        if self.enabled_var.get():
            self._start()

    # -- layout -------------------------------------------------------------------------

    def _build(self) -> None:
        tab = ttk.Frame(self.app.notebook, padding=10)
        self.app.notebook.add(tab, text="Overlay")
        left = ttk.Frame(tab)
        left.pack(side="left", fill="both", expand=True, padx=(0, 16))
        right = ttk.Frame(tab)
        right.pack(side="left", fill="y")
        o, style = self.odata, self.odata["style"]

        self.enabled_var = tk.BooleanVar(value=bool(o.get("enabled")))
        ttk.Checkbutton(left, text="Show events in an OBS overlay", variable=self.enabled_var,
                        command=self._on_enabled).pack(anchor="w")
        self.status_var = tk.StringVar(value="Off.")
        self.status_label = ttk.Label(left, textvariable=self.status_var, foreground=MUTED,
                                      wraplength=460, justify="left")
        self.status_label.pack(anchor="w", pady=(2, 6))

        box = ttk.LabelFrame(left, text="Address for OBS", padding=8)
        box.pack(fill="x")
        box.columnconfigure(1, weight=1)
        self.url_var = tk.StringVar()
        ttk.Entry(box, textvariable=self.url_var, state="readonly").grid(row=0, column=0, columnspan=4,
                                                                        sticky="ew")
        buttons = ttk.Frame(box)
        buttons.grid(row=1, column=0, columnspan=4, sticky="w", pady=(6, 0))
        ttk.Button(buttons, text="Copy", command=self._copy_url).pack(side="left")
        ttk.Button(buttons, text="Preview sample cards", command=self._preview).pack(side="left", padx=6)
        self.test_btn = ttk.Button(buttons, text="Send test event", command=self._send_test)
        self.test_btn.pack(side="left")
        ttk.Label(box, text=OBS_HELP, foreground=MUTED, wraplength=440, justify="left").grid(
            row=2, column=0, columnspan=4, sticky="w", pady=(8, 0))
        ttk.Label(box, text="Port").grid(row=3, column=0, sticky="w", pady=(8, 0))
        self.port_var = tk.StringVar(value=str(o.get("port", DEFAULT_PORT)))
        ttk.Spinbox(box, from_=1024, to=65535, textvariable=self.port_var, width=8,
                    command=self._on_port).grid(row=3, column=1, sticky="w", pady=(8, 0))
        self.port_var.trace_add("write", lambda *_: self._on_port())

        box = ttk.LabelFrame(left, text="Look", padding=8)
        box.pack(fill="x", pady=(10, 0))
        self.max_var = tk.StringVar(value=str(style["max"]))
        self.fade_var = tk.StringVar(value=_fmt(style["fade"]))
        self.side_var = tk.StringVar(value=_label(SIDES, style["align"]))
        self.order_var = tk.StringVar(value=_label(ORDERS, style["newest"]))
        self.size_var = tk.StringVar(value=_label(SIZES, style["scale"]))
        self.theme_var = tk.StringVar(value=_label(THEMES, style["theme"]))
        rows = [
            ("Cards on screen", ttk.Spinbox(box, from_=1, to=30, width=6, textvariable=self.max_var,
                                            command=self._on_style)),
            ("Fade after (seconds, 0 = never)", ttk.Spinbox(box, from_=0, to=600, increment=5, width=6,
                                                           textvariable=self.fade_var, command=self._on_style)),
            ("Side", _combo(box, self.side_var, SIDES)),
            ("Newest card", _combo(box, self.order_var, ORDERS)),
            ("Size", _combo(box, self.size_var, SIZES)),
            ("Style", _combo(box, self.theme_var, THEMES)),
        ]
        for i, (label, widget) in enumerate(rows):
            ttk.Label(box, text=label).grid(row=i, column=0, sticky="w", padx=(0, 10), pady=1)
            widget.grid(row=i, column=1, sticky="w", pady=1)
        for var in (self.max_var, self.fade_var, self.side_var, self.order_var, self.size_var, self.theme_var):
            var.trace_add("write", lambda *_: self._on_style())

        self.output = OutputFilters(
            right, self.app, o, self._on_output_changed, verb="Show", chat_label="Also show Archipelago chat",
            chat_warning=("Anyone in the multiworld can type anything in Archipelago chat, and it would "
                          "appear on your stream. Off unless you trust everyone in the room."))

    # -- address ----------------------------------------------------------------------------

    def _write_page(self) -> bool:
        try:
            write_standalone_page(self.page)
            return True
        except OSError as exc:
            log.warning("Could not save the overlay page to %s (%s). Open archipelogger before OBS.",
                        self.page, exc)
            return False

    def url(self, demo: bool = False) -> str:
        """The saved page for OBS, so it loads even before archipelogger is open.

        The preview uses the web server's copy: Windows drops a file address's options when
        opening it in a browser. So does OBS if the page could not be saved.
        """
        style = self.odata["style"]
        query = {k: _fmt(style[k]) for k in ("max", "fade", "align", "newest", "scale", "theme")}
        if demo:
            query["demo"] = "1"
        elif self._page_ok:
            return f"{self.page.as_uri()}?{urlencode({'port': self.odata['port'], **query})}"
        return f"http://localhost:{self.odata['port']}/?{urlencode(query)}"

    def _update_url(self) -> None:
        self.url_var.set(self.url())

    def _copy_url(self) -> None:
        self.app.root.clipboard_clear()
        self.app.root.clipboard_append(self.url())
        self._set_status("Address copied. Paste it into an OBS Browser source.", ok=True)

    def _preview(self) -> None:
        if not self._running:
            self._set_status("Turn on the overlay first.", error=True)
            return
        webbrowser.open(self.url(demo=True))

    def _send_test(self) -> None:
        if not self._running or self.host is None:
            self._set_status("Turn on the overlay first.", error=True)
            return
        self.host.publish(sample_event_payload())
        self._set_status("Test card sent to the overlay.", ok=True)

    # -- settings -----------------------------------------------------------------------------

    def _on_style(self) -> None:
        style = self.odata["style"]
        style["max"] = _clamp_int(self.max_var.get(), 1, 30, style["max"])
        style["fade"] = _clamp_num(self.fade_var.get(), 0, 3600, style["fade"])
        style["align"] = _value(SIDES, self.side_var.get(), style["align"])
        style["newest"] = _value(ORDERS, self.order_var.get(), style["newest"])
        style["scale"] = _value(SIZES, self.size_var.get(), style["scale"])
        style["theme"] = _value(THEMES, self.theme_var.get(), style["theme"])
        self._update_url()
        self.app._schedule_save()

    def _on_port(self) -> None:
        port = _clamp_int(self.port_var.get(), 1024, 65535, None)
        if port is None or port == self.odata.get("port"):
            return
        self.odata["port"] = port
        self._update_url()
        self.app._schedule_save()
        if self.enabled_var.get():
            if self._restart_job is not None:
                self.app.root.after_cancel(self._restart_job)
            self._restart_job = self.app.root.after(800, self._restart)

    def _on_enabled(self) -> None:
        self.odata["enabled"] = self.enabled_var.get()
        self.app._schedule_save()
        if self.enabled_var.get():
            self._start()
        else:
            self._stop()

    def _on_output_changed(self) -> None:
        self.push_filters()
        self.app._schedule_save()

    def push_filters(self) -> None:
        self.output.sync_from_feed()
        self.filters = self.output.current_filters()

    # -- server --------------------------------------------------------------------------------

    def _start(self) -> None:
        self._stop()
        self._set_status("Starting…")
        self.host = OverlayHost(int(self.odata["port"]), self.app.queue.put)

    def _stop(self) -> None:
        if self.host is not None:
            self.host.stop()
            self.host = None
        self._running = False
        self._set_status("Off.")

    def _restart(self) -> None:
        self._restart_job = None
        if self.enabled_var.get():
            self._start()

    def on_message(self, msg: OverlayMsg) -> None:
        if self.host is None:
            return
        if msg.kind == "started":
            self._running = True
            self._set_status("Running. Add the address below to OBS. (Only this computer can open it.)", ok=True)
        elif msg.kind == "failed":
            self._running = False
            self.host = None
            self._set_status(msg.text, error=True)
            log.error("Overlay: %s", msg.text)

    def handle(self, msg: EventMsg) -> None:
        if self._running and self.host is not None and self.filters is not None and \
                overlay_allows(msg.event, self.filters, self.output.relay_chat, msg.me):
            self.host.publish(event_payload(msg.event, msg.me.slot if msg.me else None))

    def shutdown(self) -> None:
        if self.host is not None:
            self.host.stop()

    def _set_status(self, text: str, ok: bool = False, error: bool = False) -> None:
        self.status_var.set(text)
        self.status_label.configure(foreground="#cf222e" if error else "#1a7f37" if ok else MUTED)


# -- small helpers ---------------------------------------------------------------------------


def _combo(parent: tk.Widget, var: tk.StringVar, choices: list[tuple[str, Any]]) -> ttk.Combobox:
    return ttk.Combobox(parent, textvariable=var, values=[label for label, _ in choices], state="readonly",
                        width=14)


def _label(choices: list[tuple[str, Any]], value: Any) -> str:
    return next((label for label, v in choices if v == value), choices[0][0])


def _value(choices: list[tuple[str, Any]], label: str, default: Any) -> Any:
    return next((v for lbl, v in choices if lbl == label), default)


def _clamp_int(text: str, low: int, high: int, default: Any) -> Any:
    try:
        return min(high, max(low, int(float(text))))
    except ValueError:
        return default


def _clamp_num(text: str, low: float, high: float, default: Any) -> Any:
    try:
        value = min(high, max(low, float(text)))
    except ValueError:
        return default
    return int(value) if value == int(value) else value


def _fmt(value: Any) -> str:
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)
