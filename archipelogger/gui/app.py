"""The archipelogger desktop window (tkinter, part of Python's standard library)."""

from __future__ import annotations

import copy
import logging
import queue
import shutil
import sys
import tkinter as tk
import tomllib
from collections import deque
from pathlib import Path
from tkinter import messagebox, ttk
from typing import Any

from .. import __version__, tomlwriter
from ..paths import resource_path
from ..config import parse_config, read_toml
from ..events import EventKind, Player
from ..formatter import format_event, primary_category
from ..rules import DEFAULT_EVENTS, DEFAULT_ITEMS, ConfigError, Filters
from .bot_tabs import CommandsTab, TrapMsg, TrapsTab
from .overlay_tab import OverlayMsg, OverlayTab
from .twitch_tab import TwitchMsg, TwitchTab
from .worker import ClientWorker, EventMsg, LogMsg, QueueLogHandler, StatusMsg

log = logging.getLogger("archipelogger.gui")

MAX_EVENTS = 5000
POLL_MS = 100
SAVE_DELAY_MS = 600

EVENT_LABELS = [
    ("item", "Items"), ("hint", "Hints"), ("goal", "Goals"), ("release", "Releases"),
    ("collect", "Collects"), ("chat", "Player chat"), ("server_chat", "Server messages"),
    ("countdown", "Countdowns"), ("join", "Players joining"), ("part", "Players leaving"),
    ("other", "Other server text"),
]
ITEM_LABELS = [("progression", "Progression"), ("useful", "Useful"), ("filler", "Filler"), ("trap", "Traps")]

FEED_BG = "#1e1f22"
FEED_COLORS = {
    "time": "#7d8590", "progression": "#d68cff", "useful": "#6cb6ff", "filler": "#56d4dd",
    "trap": "#ff7b72", "hint": "#e3b341", "goal": "#7ee787", "plain": "#d4d4d4",
}
STATUS_COLORS = {"online": "#1a7f37", "connecting": "#9a6700", "offline": "#9a6700",
                 "stopped": "#6e7781", "error": "#cf222e"}

DEFAULT_DATA: dict[str, Any] = {
    "cache_dir": ".cache/datapackage",
    "archipelago": {"server": "archipelago.gg:38281", "slot": "", "password": ""},
    "filters": {"scope": "involves_me", "events": list(DEFAULT_EVENTS), "items": list(DEFAULT_ITEMS),
                "self_finds": True},
    "sinks": {"console": {"enabled": True, "color": True},
              "twitch": {"enabled": False, "client_id": "", "channel": "", "relay_chat": False, "emoji": True}},
}
SAVE_HEADER = ("archipelogger settings, saved by the archipelogger window.\n"
               "See config.example.toml for what each option does.")


class App:
    def __init__(self, root: tk.Tk | tk.Toplevel, config_path: Path) -> None:
        self.root = root
        self.config_path = config_path.resolve()
        self.data, self._backup_before_save = self._load_data()
        self.queue: queue.Queue = queue.Queue()
        self.worker: ClientWorker | None = None
        self.history: deque[EventMsg] = deque(maxlen=MAX_EVENTS)
        self.room_players: list[Player] = []
        self.me: Player | None = None
        self.filters = self._build_filters()
        self._save_job: str | None = None
        self._loading_player = False
        self._shown = 0

        handler = QueueLogHandler(self.queue)
        pkg_log = logging.getLogger("archipelogger")
        pkg_log.addHandler(handler)
        pkg_log.setLevel(logging.INFO)

        root.title(f"Archipelogger {__version__}")
        _set_icon(root)
        root.minsize(820, 560)
        root.geometry("1000x740")
        self._build_ui()
        self._refresh_players()
        self._rerender_feed()
        root.protocol("WM_DELETE_WINDOW", self._on_close)
        root.after(POLL_MS, self._poll)
        log.info("archipelogger %s; settings file: %s", __version__, self.config_path)

    # -- settings ---------------------------------------------------------------

    def _load_data(self) -> tuple[dict[str, Any], bool]:
        if not self.config_path.is_file():
            return copy.deepcopy(DEFAULT_DATA), False
        try:
            data = read_toml(self.config_path)
        except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
            messagebox.showwarning(
                "Archipelogger",
                f"Could not read {self.config_path.name}:\n{exc}\n\nStarting with default settings. "
                f"Your file will be kept as {self.config_path.name}.bak when settings are saved.")
            return copy.deepcopy(DEFAULT_DATA), True
        for key, value in DEFAULT_DATA.items():
            if isinstance(value, dict):
                section = data.setdefault(key, {})
                if isinstance(section, dict):
                    for k, v in value.items():
                        section.setdefault(k, copy.deepcopy(v))
            else:
                data.setdefault(key, value)
        sinks = data.get("sinks")
        if isinstance(sinks, dict) and isinstance(sinks.get("twitch", {}), dict):
            twitch = sinks.setdefault("twitch", {})
            for k, v in DEFAULT_DATA["sinks"]["twitch"].items():
                twitch.setdefault(k, v)
        return data, False

    def _schedule_save(self) -> None:
        if self._save_job is not None:
            self.root.after_cancel(self._save_job)
        self._save_job = self.root.after(SAVE_DELAY_MS, self._save)

    def _save(self) -> None:
        self._save_job = None
        try:
            if self._backup_before_save and self.config_path.is_file():
                shutil.copyfile(self.config_path, self.config_path.with_name(self.config_path.name + ".bak"))
                self._backup_before_save = False
            self.config_path.parent.mkdir(parents=True, exist_ok=True)
            self.config_path.write_text(tomlwriter.dumps(self.data, SAVE_HEADER), encoding="utf-8")
        except OSError as exc:
            log.error("Could not save settings to %s: %s", self.config_path, exc)

    @property
    def fdata(self) -> dict[str, Any]:
        return self.data.setdefault("filters", {})

    def _build_filters(self) -> Filters:
        try:
            return Filters.from_dict(self.fdata)
        except ConfigError as exc:
            log.error("Filter settings are invalid, using defaults: %s", exc)
            return Filters.from_dict({})

    # -- layout -------------------------------------------------------------------

    def _build_ui(self) -> None:
        style = ttk.Style(self.root)
        if "vista" in style.theme_names():
            style.theme_use("vista")

        top = ttk.Frame(self.root, padding=(10, 10, 10, 4))
        top.pack(fill="x")
        ap = self.data.setdefault("archipelago", {})
        self.server_var = tk.StringVar(value=ap.get("server", ""))
        self.slot_var = tk.StringVar(value=ap.get("slot", ""))
        self.password_var = tk.StringVar(value=ap.get("password", ""))
        self.entries = []
        for label, var, width, show in (("Server", self.server_var, 28, ""), ("Slot", self.slot_var, 18, ""),
                                        ("Password", self.password_var, 14, "•")):
            ttk.Label(top, text=label).pack(side="left", padx=(0, 4))
            entry = ttk.Entry(top, textvariable=var, width=width, show=show)
            entry.pack(side="left", padx=(0, 12))
            entry.bind("<Return>", lambda e: self._toggle_connection())
            self.entries.append(entry)
        self.connect_btn = ttk.Button(top, text="Connect", command=self._toggle_connection, width=12)
        self.connect_btn.pack(side="left")

        self.status_var = tk.StringVar(value="● Offline")
        self.status_label = tk.Label(top, textvariable=self.status_var, fg=STATUS_COLORS["stopped"],
                                     anchor="w")
        self.status_label.pack(side="left", padx=12, fill="x", expand=True)

        self.notebook = ttk.Notebook(self.root)
        self.notebook.pack(fill="both", expand=True, padx=10, pady=(4, 10))
        self._build_feed_tab()
        self._build_filters_tab()
        self.twitch_tab = TwitchTab(self)
        self.commands_tab = CommandsTab(self)
        self.traps_tab = TrapsTab(self)
        self.overlay_tab = OverlayTab(self)
        self._build_log_tab()

    def _build_feed_tab(self) -> None:
        tab = ttk.Frame(self.notebook, padding=6)
        self.notebook.add(tab, text="Feed")
        self.feed = _scrolled_text(tab, bg=FEED_BG, fg=FEED_COLORS["plain"])
        for tag, color in FEED_COLORS.items():
            self.feed.tag_configure(tag, foreground=color)
        bottom = ttk.Frame(tab)
        bottom.pack(fill="x", pady=(6, 0))
        self.autoscroll_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(bottom, text="Auto-scroll", variable=self.autoscroll_var).pack(side="left")
        ttk.Button(bottom, text="Clear", command=self._clear_feed).pack(side="left", padx=8)
        self.count_var = tk.StringVar()
        ttk.Label(bottom, textvariable=self.count_var, foreground="#6e7781").pack(side="right")

    def _build_filters_tab(self) -> None:
        tab = ttk.Frame(self.notebook, padding=10)
        self.notebook.add(tab, text="Filters")
        left = ttk.Frame(tab)
        left.pack(side="left", fill="y", padx=(0, 16))
        self.feed_controls = FilterControls(left, self.fdata, self._on_filters_changed)

        right = ttk.LabelFrame(tab, text="Players", padding=8)
        right.pack(side="left", fill="both", expand=True)
        ttk.Label(right, foreground="#6e7781", wraplength=460, justify="left", text=(
            "Follow shows a player's items and hints even when they don't involve you. "
            "Mute hides everything involving them (except what involves you). "
            "The room's players appear here once connected.")).pack(anchor="w", pady=(0, 6))
        cols = ("game", "follow", "mute", "items")
        self.tree = ttk.Treeview(right, columns=cols, selectmode="browse", height=10)
        self.tree.heading("#0", text="Player")
        for col, title, width in (("game", "Game", 170), ("follow", "Follow", 60), ("mute", "Mute", 60),
                                  ("items", "Item types", 170)):
            self.tree.heading(col, text=title)
            self.tree.column(col, width=width, anchor="w" if col in ("game", "items") else "center")
        self.tree.column("#0", width=150)
        self.tree.pack(fill="both", expand=True)
        self.tree.bind("<<TreeviewSelect>>", lambda e: self._load_player_editor())

        editor = ttk.Frame(right, padding=(0, 8, 0, 0))
        editor.pack(fill="x")
        self.p_name_var = tk.StringVar(value="Select a player")
        ttk.Label(editor, textvariable=self.p_name_var, font=("Segoe UI", 9, "bold")).grid(
            row=0, column=0, columnspan=6, sticky="w")
        self.p_follow_var = tk.BooleanVar()
        self.p_mute_var = tk.BooleanVar()
        self.p_custom_var = tk.BooleanVar()
        self.p_item_vars = {k: tk.BooleanVar() for k, _ in ITEM_LABELS}
        self.p_widgets = [
            ttk.Checkbutton(editor, text="Follow", variable=self.p_follow_var, command=self._on_player_changed),
            ttk.Checkbutton(editor, text="Mute", variable=self.p_mute_var, command=self._on_player_changed),
            ttk.Checkbutton(editor, text="Own item types:", variable=self.p_custom_var,
                            command=self._on_player_changed),
        ]
        for i, w in enumerate(self.p_widgets):
            w.grid(row=1, column=i, sticky="w", padx=(0, 10))
        self.p_item_widgets = []
        for i, (key, label) in enumerate(ITEM_LABELS):
            w = ttk.Checkbutton(editor, text=label, variable=self.p_item_vars[key],
                                command=self._on_player_changed)
            w.grid(row=2, column=i, sticky="w", padx=(0, 10))
            self.p_item_widgets.append(w)
        self._set_player_editor_state(False)

    def _build_log_tab(self) -> None:
        tab = ttk.Frame(self.notebook, padding=6)
        self.notebook.add(tab, text="Log")
        self.log_text = _scrolled_text(tab)
        self.log_text.tag_configure("warn", foreground="#9a6700")
        self.log_text.tag_configure("error", foreground="#cf222e")

    # -- connection -----------------------------------------------------------------

    def connect_on_start(self) -> None:
        """--connect: connect right away if the server and slot are filled in."""
        if self.worker is None and self.server_var.get().strip() and self.slot_var.get().strip():
            self._toggle_connection()

    def _toggle_connection(self) -> None:
        if self.worker is not None:
            self.connect_btn.configure(state="disabled", text="Stopping…")
            self.worker.stop()
            return
        ap = self.data.setdefault("archipelago", {})
        ap.update(server=self.server_var.get().strip(), slot=self.slot_var.get().strip(),
                  password=self.password_var.get())
        try:
            config = parse_config(self.data, base_dir=self.config_path.parent)
        except ConfigError as exc:
            messagebox.showerror("Archipelogger", str(exc))
            return
        self._save()
        self.worker = ClientWorker(config, self.queue)
        self.worker.start()
        self.twitch_tab.restart_note.configure(text="")
        self.commands_tab.on_connected()
        self.traps_tab.on_connected()
        self.connect_btn.configure(text="Disconnect")
        for entry in self.entries:
            entry.configure(state="disabled")

    def _on_status(self, msg: StatusMsg) -> None:
        if msg.status == "online":
            self.room_players = [p for p in msg.players if p.slot != 0]
            slot = self.slot_var.get().strip().casefold()
            self.me = next((p for p in self.room_players if p.name.casefold() == slot), None)
            self._refresh_players()
            self.traps_tab.set_room(msg.item_names)
            self._rerender_feed()
            self._set_status("online", f"● Online: {msg.detail}")
        elif msg.status == "connecting":
            self._set_status("connecting", f"● Connecting to {msg.detail}…")
        elif msg.status == "offline":
            self._set_status("offline", f"● Disconnected, {msg.detail}")
        elif msg.status == "stopped":
            self.worker = None
            self.connect_btn.configure(state="normal", text="Connect")
            for entry in self.entries:
                entry.configure(state="normal")
            if msg.detail == "disconnected":
                self._set_status("stopped", "● Offline")
            else:
                self._set_status("error", f"● {msg.detail}")

    def _set_status(self, kind: str, text: str) -> None:
        self.status_var.set(text)
        self.status_label.configure(fg=STATUS_COLORS[kind])

    # -- queue ------------------------------------------------------------------------

    def _poll(self) -> None:
        new_events = []
        try:
            for _ in range(1000):
                msg = self.queue.get_nowait()
                if isinstance(msg, EventMsg):
                    self.history.append(msg)
                    new_events.append(msg)
                    self.overlay_tab.handle(msg)
                elif isinstance(msg, StatusMsg):
                    self._on_status(msg)
                elif isinstance(msg, LogMsg):
                    self._append_log(msg)
                elif isinstance(msg, TwitchMsg):
                    self.twitch_tab.on_message(msg)
                    self.commands_tab.refresh()
                    self.traps_tab.refresh()
                elif isinstance(msg, TrapMsg):
                    self.traps_tab.on_message(msg)
                elif isinstance(msg, OverlayMsg):
                    self.overlay_tab.on_message(msg)
        except queue.Empty:
            pass
        if new_events:
            self._append_events(new_events)
        self.root.after(POLL_MS, self._poll)

    def _append_log(self, msg: LogMsg) -> None:
        if msg.name.startswith("archipelogger.overlay") and msg.level >= logging.WARNING:
            self.overlay_tab._set_status(msg.text.split(" ", 2)[-1], error=True)
        if msg.name.startswith("archipelogger.twitch"):
            text = msg.text.split(" ", 2)[-1]
            self.twitch_tab.on_log(msg.level, text)
            if msg.name.startswith("archipelogger.twitch.traps") or "Traps:" in text:
                self.traps_tab.on_log(msg.level, text)
            elif msg.name.startswith(("archipelogger.twitch.bot", "archipelogger.twitch.eventsub")):
                if msg.level >= logging.WARNING:
                    self.commands_tab.set_status(text, error=True)
        elif msg.name == "archipelogger.ap_client" and "admin" in msg.text.lower():
            self.traps_tab.on_log(msg.level, msg.text.split(" ", 2)[-1])
        tag = "error" if msg.level >= logging.ERROR else "warn" if msg.level >= logging.WARNING else ""
        self.log_text.configure(state="normal")
        self.log_text.insert("end", msg.text + "\n", tag)
        self.log_text.see("end")
        self.log_text.configure(state="disabled")

    # -- feed ---------------------------------------------------------------------------

    def _append_events(self, msgs: list[EventMsg]) -> None:
        self.feed.configure(state="normal")
        for msg in msgs:
            if self.filters.allows(msg.event, msg.me):
                self._insert_event(msg)
        excess = self._shown - MAX_EVENTS
        if excess > 0:
            self.feed.delete("1.0", f"{excess + 1}.0")
            self._shown -= excess
        self.feed.configure(state="disabled")
        if self.autoscroll_var.get():
            self.feed.see("end")
        self._update_count()

    def _insert_event(self, msg: EventMsg) -> None:
        event = msg.event
        if event.kind == EventKind.ITEM:
            tag = primary_category(event)
        elif event.kind == EventKind.HINT:
            tag = "hint"
        elif event.kind == EventKind.GOAL:
            tag = "goal"
        else:
            tag = "plain"
        self.feed.insert("end", event.timestamp.strftime("%H:%M:%S  "), "time")
        self.feed.insert("end", format_event(event) + "\n", tag)
        self._shown += 1

    def _rerender_feed(self) -> None:
        self.feed.configure(state="normal")
        self.feed.delete("1.0", "end")
        self._shown = 0
        for msg in self.history:
            if self.filters.allows(msg.event, msg.me):
                self._insert_event(msg)
        self.feed.configure(state="disabled")
        self.feed.see("end")
        self._update_count()

    def _clear_feed(self) -> None:
        self.history.clear()
        self._rerender_feed()

    def _update_count(self) -> None:
        total = len(self.history)
        hidden = total - self._shown
        self.count_var.set(f"{self._shown} shown, {hidden} hidden by filters" if hidden > 0
                           else f"{total} events")

    # -- filters ------------------------------------------------------------------------

    def _on_filters_changed(self) -> None:
        self.fdata.update(self.feed_controls.read())
        self._apply_filters()

    def _apply_filters(self) -> None:
        self.filters = self._build_filters()
        self._rerender_feed()
        self.twitch_tab.push_filters()
        self.overlay_tab.push_filters()
        self._schedule_save()

    def _player_entries(self) -> dict[str, Any]:
        players = self.fdata.get("players")
        if not isinstance(players, dict):
            players = self.fdata["players"] = {}
        return players

    def _player_key(self, name: str) -> str | None:
        return next((k for k in self._player_entries() if k.casefold() == name.casefold()), None)

    def _refresh_players(self) -> None:
        selected = self.tree.selection()
        self.tree.delete(*self.tree.get_children())
        names: dict[str, tuple[str, str]] = {}  # casefold -> (display name, game)
        for p in self.room_players:
            names[p.name.casefold()] = (p.name, p.game)
        for key in self._player_entries():
            names.setdefault(key.casefold(), (key, "(not in this room)"))
        me = self.me.name.casefold() if self.me else self.slot_var.get().strip().casefold()
        for folded, (name, game) in names.items():
            entry = self._player_entries().get(self._player_key(name) or "", {})
            items = entry.get("items")
            label = f"{name} (you)" if folded == me else name
            self.tree.insert("", "end", iid=name, text=label, values=(
                game, "✓" if entry.get("follow") else "", "✓" if entry.get("mute") else "",
                ", ".join(items) if isinstance(items, list) else "default"))
        if selected and self.tree.exists(selected[0]):
            self.tree.selection_set(selected[0])

    def _selected_player(self) -> str | None:
        sel = self.tree.selection()
        return sel[0] if sel else None

    def _set_player_editor_state(self, enabled: bool) -> None:
        state = "normal" if enabled else "disabled"
        for w in self.p_widgets:
            w.configure(state=state)
        custom = enabled and self.p_custom_var.get()
        for w in self.p_item_widgets:
            w.configure(state="normal" if custom else "disabled")

    def _load_player_editor(self) -> None:
        name = self._selected_player()
        self._loading_player = True
        try:
            if name is None:
                self.p_name_var.set("Select a player")
                self._set_player_editor_state(False)
                return
            entry = self._player_entries().get(self._player_key(name) or "", {})
            self.p_name_var.set(name)
            self.p_follow_var.set(bool(entry.get("follow")))
            self.p_mute_var.set(bool(entry.get("mute")))
            items = entry.get("items")
            self.p_custom_var.set(isinstance(items, list))
            current = set(items if isinstance(items, list) else self.fdata.get("items", DEFAULT_ITEMS))
            for key, var in self.p_item_vars.items():
                var.set(key in current)
            self._set_player_editor_state(True)
        finally:
            self._loading_player = False

    def _on_player_changed(self) -> None:
        if self._loading_player:
            return
        name = self._selected_player()
        if name is None:
            return
        players = self._player_entries()
        key = self._player_key(name) or name
        entry = players.setdefault(key, {})
        for setting, var in (("follow", self.p_follow_var), ("mute", self.p_mute_var)):
            if var.get():
                entry[setting] = True
            else:
                entry.pop(setting, None)
        if self.p_custom_var.get():
            entry["items"] = [k for k, _ in ITEM_LABELS if self.p_item_vars[k].get()]
        else:
            entry.pop("items", None)
        if not entry:
            del players[key]
        self._set_player_editor_state(True)
        self._refresh_players()
        self._apply_filters()

    # -- shutdown ----------------------------------------------------------------------------

    def _on_close(self) -> None:
        if self._save_job is not None:
            self.root.after_cancel(self._save_job)
            self._save()
        if self.worker is not None:
            self.worker.stop()
            self.worker.join(5)  # lets the bot pause the Channel Points reward
        self.overlay_tab.shutdown()
        self.root.destroy()


class FilterControls:
    """Scope, item type and event checkboxes, reading from and writing to a filters dict."""

    def __init__(self, parent: tk.Widget, values: dict[str, Any], on_change: Any,
                 scope_title: str = "Items and hints to show", hide_events: frozenset[str] = frozenset()) -> None:
        self.on_change = on_change
        self.widgets: list[ttk.Widget] = []
        box = ttk.LabelFrame(parent, text=scope_title, padding=8)
        box.pack(fill="x")
        self.scope_var = tk.StringVar(value=values.get("scope", "involves_me"))
        for text, value in (("Only ones I send or receive", "involves_me"), ("Everyone's", "all")):
            self._add(ttk.Radiobutton(box, text=text, value=value, variable=self.scope_var,
                                      command=on_change)).pack(anchor="w")
        self.self_finds_var = tk.BooleanVar(value=values.get("self_finds", True))
        self._add(ttk.Checkbutton(box, text="Include items I find for myself", variable=self.self_finds_var,
                                  command=on_change)).pack(anchor="w", pady=(6, 0))

        box = ttk.LabelFrame(parent, text="Item types", padding=8)
        box.pack(fill="x", pady=(10, 0))
        items = set(values.get("items", DEFAULT_ITEMS))
        self.item_vars: dict[str, tk.BooleanVar] = {}
        for key, label in ITEM_LABELS:
            var = tk.BooleanVar(value=key in items)
            self._add(ttk.Checkbutton(box, text=label, variable=var, command=on_change)).pack(anchor="w")
            self.item_vars[key] = var

        box = ttk.LabelFrame(parent, text="Events", padding=8)
        box.pack(fill="x", pady=(10, 0))
        events = set(values.get("events", DEFAULT_EVENTS))
        self.event_vars: dict[str, tk.BooleanVar] = {}
        shown = [(k, label) for k, label in EVENT_LABELS if k not in hide_events]
        for i, (key, label) in enumerate(shown):
            var = tk.BooleanVar(value=key in events)
            self._add(ttk.Checkbutton(box, text=label, variable=var, command=on_change)).grid(
                row=i % 6, column=i // 6, sticky="w", padx=(0, 12))
            self.event_vars[key] = var

    def _add(self, widget: ttk.Widget) -> ttk.Widget:
        self.widgets.append(widget)
        return widget

    def read(self) -> dict[str, Any]:
        return {
            "scope": self.scope_var.get(),
            "self_finds": self.self_finds_var.get(),
            "items": [k for k, _ in ITEM_LABELS if self.item_vars[k].get()],
            "events": [k for k, _ in EVENT_LABELS if k in self.event_vars and self.event_vars[k].get()],
        }

    def load(self, values: dict[str, Any]) -> None:
        self.scope_var.set(values.get("scope", "involves_me"))
        self.self_finds_var.set(values.get("self_finds", True))
        items = set(values.get("items", DEFAULT_ITEMS))
        for key, var in self.item_vars.items():
            var.set(key in items)
        events = set(values.get("events", DEFAULT_EVENTS))
        for key, var in self.event_vars.items():
            var.set(key in events)

    def set_enabled(self, enabled: bool) -> None:
        for widget in self.widgets:
            widget.configure(state="normal" if enabled else "disabled")


def _set_icon(root: tk.Misc) -> None:
    icon = resource_path("assets/archipelogger.ico")
    if sys.platform == "win32" and icon.is_file():
        try:
            root.iconbitmap(default=str(icon))
        except tk.TclError:
            pass


def _scrolled_text(parent: tk.Widget, **colors: str) -> tk.Text:
    frame = ttk.Frame(parent)
    frame.pack(fill="both", expand=True)
    text = tk.Text(frame, wrap="word", state="disabled", font=("Consolas", 10), relief="flat",
                   padx=8, pady=6, **colors)
    scroll = ttk.Scrollbar(frame, orient="vertical", command=text.yview)
    text.configure(yscrollcommand=scroll.set)
    scroll.pack(side="right", fill="y")
    text.pack(side="left", fill="both", expand=True)
    return text


def run(config_path: Path, connect: bool = False) -> int:
    if sys.platform == "win32":
        try:
            import ctypes

            ctypes.windll.shcore.SetProcessDpiAwareness(1)  # sharp text on scaled displays
        except Exception:
            pass
    root = tk.Tk()
    app = App(root, config_path)
    if connect:
        root.after(300, app.connect_on_start)
    root.mainloop()
    return 0
