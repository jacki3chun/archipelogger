"""The "what to send" section shared by the Twitch and Overlay tabs.

An output either follows the Feed's filters or has its own (saved as [sinks.<name>.filters]).
Archipelago chat is never shown through an event checkbox here: it has its own opt-in,
because anyone in the multiworld can type anything there.
"""

from __future__ import annotations

import logging
import tkinter as tk
from collections.abc import Callable
from tkinter import ttk
from typing import TYPE_CHECKING, Any

from ..rules import ConfigError, Filters, merge_filter_dicts

if TYPE_CHECKING:
    from .app import App

log = logging.getLogger(__name__)

MUTED = "#6e7781"
WARN = "#9a6700"
CHAT_EVENTS = ("chat", "server_chat")
HIDDEN_EVENTS = frozenset({"chat", "server_chat", "other"})


class OutputFilters:
    def __init__(self, parent: tk.Widget, app: App, sink_data: dict[str, Any], on_change: Callable[[], None],
                 verb: str, chat_label: str, chat_warning: str) -> None:
        from .app import FilterControls  # avoid a circular import at module load

        self.app = app
        self.data = sink_data
        self.on_change = on_change
        has_own = isinstance(sink_data.get("filters"), dict)
        self.same_var = tk.BooleanVar(value=not has_own)
        ttk.Checkbutton(parent, text=f"{verb} the same events as the Feed shows", variable=self.same_var,
                        command=self._on_same_toggled).pack(anchor="w", pady=(0, 8))
        values = merge_filter_dicts(app.fdata, sink_data.get("filters") or {})
        self.controls = FilterControls(parent, values, self._on_filters_changed,
                                       scope_title=f"Items and hints to {verb.lower()}",
                                       hide_events=HIDDEN_EVENTS)
        self.controls.set_enabled(has_own)
        ttk.Label(parent, foreground=MUTED, wraplength=300, justify="left",
                  text="Follow and Mute on the Filters tab apply here too.").pack(anchor="w", pady=(8, 0))
        self.relay_var = tk.BooleanVar(value=bool(sink_data.get("relay_chat", False)))
        ttk.Checkbutton(parent, text=chat_label, variable=self.relay_var,
                        command=self._on_relay_toggled).pack(anchor="w", pady=(10, 0))
        ttk.Label(parent, foreground=WARN, wraplength=300, justify="left", text=chat_warning).pack(anchor="w")

    @property
    def relay_chat(self) -> bool:
        return self.relay_var.get()

    def current_filters(self) -> Filters:
        try:
            return Filters.from_dict(merge_filter_dicts(self.app.fdata, self.data.get("filters") or {}))
        except ConfigError as exc:
            log.error("Filter settings are invalid: %s", exc)
            return self.app.filters

    def sync_from_feed(self) -> None:
        """Keep the greyed-out copy of the Feed's filters up to date."""
        if self.same_var.get():
            self.controls.load(self.app.fdata)

    def _own_filters(self) -> dict[str, Any]:
        values = self.controls.read()
        # Chat is governed by the relay checkbox, not by a hidden event checkbox.
        values["events"] = [e for e in values["events"] if e not in HIDDEN_EVENTS] + list(CHAT_EVENTS)
        return values

    def _on_relay_toggled(self) -> None:
        self.data["relay_chat"] = self.relay_var.get()
        self.on_change()

    def _on_same_toggled(self) -> None:
        if self.same_var.get():
            self.data.pop("filters", None)
            self.controls.load(self.app.fdata)
        else:
            self.data["filters"] = self._own_filters()
        self.controls.set_enabled(not self.same_var.get())
        self.on_change()

    def _on_filters_changed(self) -> None:
        if not self.same_var.get():
            self.data["filters"] = self._own_filters()
        self.on_change()
