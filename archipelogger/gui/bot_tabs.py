"""The Commands and Traps tabs: what the chat bot answers, and Channel Points traps."""

from __future__ import annotations

import logging
import tkinter as tk
from dataclasses import dataclass
from pathlib import Path
from tkinter import messagebox, ttk
from typing import TYPE_CHECKING, Any

from ..config import COMMANDS, TRAP_TITLE, ConfigError, parse_commands, parse_traps
from ..twitch.auth import CHAT_SCOPE, REWARDS_SCOPE, TokenStore
from ..twitch.traps import automatic_trap_items, read_admin_password, save_admin_password

if TYPE_CHECKING:
    from .app import App

log = logging.getLogger("archipelogger.gui")

MUTED = "#6e7781"
WARN = "#9a6700"
ERROR = "#cf222e"
OK = "#1a7f37"


@dataclass(frozen=True)
class TrapMsg:
    """Result of the "Send test trap" button."""
    player: str
    item: str | None
    error: str | None


def _number(var: tk.StringVar, default: int, low: int, high: int) -> int:
    try:
        return min(max(int(var.get().strip()), low), high)
    except ValueError:
        return default


def _twitch_data(app: App) -> dict[str, Any]:
    return app.data.setdefault("sinks", {}).setdefault("twitch", {})


def push_bot_options(app: App) -> None:
    """Send the current command and trap settings to the running bot."""
    if app.worker is None:
        return
    t = _twitch_data(app)
    try:
        commands = parse_commands(t.get("commands") or {})
        traps = parse_traps(t.get("traps") or {}, app.config_path.parent)
    except ConfigError as exc:
        log.error("Bot settings are invalid: %s", exc)
        return
    app.worker.set_bot_options(commands, traps)


class _BotTab:
    title = ""
    key = ""

    def __init__(self, app: App) -> None:
        self.app = app
        self.data: dict[str, Any] = _twitch_data(app).setdefault(self.key, {})
        self.tab = ttk.Frame(app.notebook, padding=10)
        app.notebook.add(self.tab, text=self.title)

    def _restart_note(self, parent: tk.Widget) -> ttk.Label:
        label = ttk.Label(parent, foreground=WARN, text="")
        label.pack(anchor="w", pady=(2, 6))
        return label

    def _changed(self, needs_restart: bool = False) -> None:
        if needs_restart:
            self.restart_note.configure(
                text="Reconnect for this to take effect." if self.app.worker is not None else "")
        push_bot_options(self.app)
        self.app._schedule_save()

    def _token_scopes(self) -> tuple[str, ...] | None:
        path = Path(_twitch_data(self.app).get("token_file") or ".twitch-token.json")
        if not path.is_absolute():
            path = self.app.config_path.parent / path
        token = TokenStore(path).load()
        return token.scopes if token else None

    def set_status(self, text: str, error: bool = False) -> None:
        self.status_var.set(text)
        self.status_label.configure(foreground=ERROR if error else OK)

    def on_connected(self) -> None:
        self.restart_note.configure(text="")


class CommandsTab(_BotTab):
    title = "Commands"
    key = "commands"

    def __init__(self, app: App) -> None:
        super().__init__(app)
        d = self.data
        for name in [k for k, v in d.items() if isinstance(v, dict) and k not in COMMANDS]:
            del d[name]  # commands that no longer exist (like !traps)
        self.enabled_var = tk.BooleanVar(value=bool(d.get("enabled")))
        ttk.Checkbutton(self.tab, text="Answer !commands in Twitch chat", variable=self.enabled_var,
                        command=self._on_enabled).pack(anchor="w")
        self.restart_note = self._restart_note(self.tab)

        grid = ttk.Frame(self.tab)
        grid.pack(anchor="w", pady=(4, 0))
        for col, text in enumerate(("Command", "What it answers", "On", "Mods only", "Cooldown (s)")):
            ttk.Label(grid, text=text, font=("Segoe UI", 9, "bold")).grid(row=0, column=col, sticky="w", padx=(0, 14))
        self.rows: dict[str, tuple[tk.BooleanVar, tk.BooleanVar, tk.StringVar]] = {}
        for row, (name, desc) in enumerate(COMMANDS.items(), start=1):
            c = d.get(name) if isinstance(d.get(name), dict) else {}
            on = tk.BooleanVar(value=c.get("enabled", True))
            mods = tk.BooleanVar(value=c.get("mods_only", False))
            cooldown = tk.StringVar(value=str(c.get("cooldown", 30)))
            ttk.Label(grid, text=f"!{name}").grid(row=row, column=0, sticky="w", pady=2)
            ttk.Label(grid, text=desc, foreground=MUTED).grid(row=row, column=1, sticky="w", padx=(0, 14))
            ttk.Checkbutton(grid, variable=on, command=self._on_change).grid(row=row, column=2)
            ttk.Checkbutton(grid, variable=mods, command=self._on_change).grid(row=row, column=3)
            ttk.Spinbox(grid, from_=0, to=3600, increment=5, width=6, textvariable=cooldown,
                        command=self._on_change).grid(row=row, column=4, sticky="w")
            cooldown.trace_add("write", lambda *_: self._on_change())
            self.rows[name] = (on, mods, cooldown)

        line = ttk.Frame(self.tab)
        line.pack(anchor="w", pady=(10, 0))
        ttk.Label(line, text="Each viewer gets one answer every").pack(side="left")
        self.user_cooldown_var = tk.StringVar(value=str(d.get("user_cooldown", 15)))
        ttk.Spinbox(line, from_=0, to=3600, increment=5, width=6, textvariable=self.user_cooldown_var,
                    command=self._on_change).pack(side="left", padx=4)
        ttk.Label(line, text="seconds.").pack(side="left")
        self.user_cooldown_var.trace_add("write", lambda *_: self._on_change())

        ttk.Label(self.tab, foreground=MUTED, wraplength=640, justify="left", text=(
            "Cooldowns stop a burst of viewers from flooding chat; mods and the streamer skip them. "
            "Answers are posted by the account signed in on the Twitch tab, as replies, and are built "
            "only from the room's data: a viewer's text is never repeated. Aliases: !check, !hint, "
            "!status, !player.")).pack(anchor="w", pady=(10, 0))
        self.scope_label = ttk.Label(self.tab, foreground=WARN, wraplength=640, justify="left")
        self.scope_label.pack(anchor="w", pady=(8, 0))
        self.status_var = tk.StringVar()
        self.status_label = ttk.Label(self.tab, textvariable=self.status_var, wraplength=640, justify="left")
        self.status_label.pack(anchor="w", pady=(8, 0))
        self.refresh()

    def refresh(self) -> None:
        scopes = self._token_scopes()
        if self.enabled_var.get() and scopes is not None and CHAT_SCOPE not in scopes:
            self.scope_label.configure(text="Sign in to Twitch again on the Twitch tab: archipelogger needs "
                                            "permission to read chat to answer commands.")
        elif self.enabled_var.get() and scopes is None:
            self.scope_label.configure(text="Sign in to Twitch on the Twitch tab first.")
        else:
            self.scope_label.configure(text="")

    def _on_enabled(self) -> None:
        self.data["enabled"] = self.enabled_var.get()
        self.refresh()
        self._changed(needs_restart=True)

    def _on_change(self) -> None:
        for name, (on, mods, cooldown) in self.rows.items():
            self.data[name] = {"enabled": on.get(), "mods_only": mods.get(),
                               "cooldown": _number(cooldown, 30, 0, 3600)}
        self.data["user_cooldown"] = _number(self.user_cooldown_var, 15, 0, 3600)
        self._changed()


class TrapsTab(_BotTab):
    title = "Traps"
    key = "traps"

    def __init__(self, app: App) -> None:
        super().__init__(app)
        self.item_names: dict[str, tuple[str, ...]] = {}
        d = self.data
        left = ttk.Frame(self.tab)
        left.pack(side="left", fill="y", padx=(0, 16))
        right = ttk.LabelFrame(self.tab, text="Who can get traps", padding=8)
        right.pack(side="left", fill="both", expand=True)

        self.enabled_var = tk.BooleanVar(value=bool(d.get("enabled")))
        ttk.Checkbutton(left, text="Let viewers send traps with Channel Points", variable=self.enabled_var,
                        command=self._on_enabled).pack(anchor="w")
        self.restart_note = self._restart_note(left)

        box = ttk.LabelFrame(left, text="Channel Points reward", padding=8)
        box.pack(fill="x")
        self.title_var = tk.StringVar(value=d.get("title") or TRAP_TITLE)
        self.cost_var = tk.StringVar(value=str(d.get("cost", 500)))
        self.cooldown_var = tk.StringVar(value=str(d.get("cooldown", 60)))
        ttk.Label(box, text="Title").grid(row=0, column=0, sticky="w", padx=(0, 8))
        ttk.Entry(box, textvariable=self.title_var, width=30).grid(row=0, column=1, sticky="w")
        ttk.Label(box, text="Cost").grid(row=1, column=0, sticky="w", pady=4)
        ttk.Spinbox(box, from_=1, to=1_000_000, increment=100, width=10, textvariable=self.cost_var,
                    command=self._on_change).grid(row=1, column=1, sticky="w")
        ttk.Label(box, text="Cooldown (s)").grid(row=2, column=0, sticky="w")
        ttk.Spinbox(box, from_=0, to=86400, increment=30, width=10, textvariable=self.cooldown_var,
                    command=self._on_change).grid(row=2, column=1, sticky="w")
        ttk.Label(box, foreground=MUTED, wraplength=330, justify="left", text=(
            "Needs a Twitch Affiliate or Partner channel, signed in on the Twitch tab as the channel "
            "owner. archipelogger creates this reward, pauses it while not connected to Archipelago, "
            "hides it when traps are off, and refunds the points whenever a trap can't be sent.")).grid(
            row=3, column=0, columnspan=2, sticky="w", pady=(6, 0))
        for var in (self.title_var, self.cost_var, self.cooldown_var):
            var.trace_add("write", lambda *_: self._on_change())

        box = ttk.LabelFrame(left, text="Archipelago admin password", padding=8)
        box.pack(fill="x", pady=(10, 0))
        self.password_var = tk.StringVar(value=read_admin_password(self.password_file))
        ttk.Entry(box, textvariable=self.password_var, show="•", width=30).pack(anchor="w")
        self.password_var.trace_add("write", lambda *_: self._on_password())
        ttk.Label(box, foreground=MUTED, wraplength=330, justify="left", text=(
            "The room's admin password (server_password), needed to send items; not a join password. "
            "On archipelago.gg set \"Server Password\" when generating, or type /option server_password "
            "<password> on the room's page. Saved in its own file, not in config.toml. Everyone in the "
            "room sees each trap's /send command in chat.")).pack(anchor="w", pady=(4, 0))

        self.scope_label = ttk.Label(left, foreground=WARN, wraplength=340, justify="left")
        self.scope_label.pack(anchor="w", pady=(8, 0))
        self.status_var = tk.StringVar()
        self.status_label = ttk.Label(left, textvariable=self.status_var, wraplength=340, justify="left")
        self.status_label.pack(anchor="w", pady=(4, 0))

        ttk.Label(right, foreground=MUTED, wraplength=420, justify="left", text=(
            "Only players marked here can get traps: ask them first. A viewer types a name when "
            "redeeming, or \"random\". Each game needs trap items: by default, items with \"Trap\" "
            "in their name.")).pack(anchor="w", pady=(0, 6))
        self.tree = ttk.Treeview(right, columns=("allowed", "game", "items"), selectmode="browse", height=10)
        self.tree.heading("#0", text="Player")
        for col, title, width in (("allowed", "Traps", 60), ("game", "Game", 160), ("items", "Trap items", 190)):
            self.tree.heading(col, text=title)
            self.tree.column(col, width=width, anchor="center" if col == "allowed" else "w")
        self.tree.column("#0", width=130)
        self.tree.pack(fill="both", expand=True)
        self.tree.bind("<Double-1>", lambda e: self._toggle_selected())
        buttons = ttk.Frame(right)
        buttons.pack(fill="x", pady=(8, 0))
        ttk.Button(buttons, text="Allow / don't allow", command=self._toggle_selected).pack(side="left")
        ttk.Button(buttons, text="Choose trap items…", command=self._choose_items).pack(side="left", padx=6)
        self.test_btn = ttk.Button(buttons, text="Send a test trap", command=self._send_test)
        self.test_btn.pack(side="left")
        self.refresh()

    # -- data ---------------------------------------------------------------------------

    @property
    def password_file(self) -> Path:
        path = Path(self.data.get("admin_password_file") or ".archipelago-admin")
        return path if path.is_absolute() else self.app.config_path.parent / path

    def _players(self) -> list[str]:
        players = self.data.get("players")
        if not isinstance(players, list):
            players = self.data["players"] = []
        return players

    def _allowed(self, name: str) -> bool:
        return name.casefold() in {p.casefold() for p in self._players()}

    def _items_for(self, game: str) -> tuple[list[str], bool]:
        """(trap items, chosen by hand) for a game."""
        chosen = self.data.get("items")
        if isinstance(chosen, dict) and isinstance(chosen.get(game), list):
            return list(chosen[game]), True
        return automatic_trap_items(list(self.item_names.get(game, ()))), False

    # -- view ------------------------------------------------------------------------------

    def set_room(self, item_names: dict[str, tuple[str, ...]] | None) -> None:
        if item_names:
            self.item_names = dict(item_names)
        self.refresh()

    def refresh(self) -> None:
        selected = self.tree.selection()
        self.tree.delete(*self.tree.get_children())
        rows: dict[str, tuple[str, str]] = {p.name.casefold(): (p.name, p.game) for p in self.app.room_players}
        for name in self._players():
            rows.setdefault(name.casefold(), (name, ""))
        me = self.app.me.name.casefold() if self.app.me else ""
        for folded, (name, game) in rows.items():
            if not game:
                items_text = "(not in this room)"
            else:
                items, by_hand = self._items_for(game)
                if not self.item_names.get(game) and not by_hand:
                    items_text = "connect to see"
                elif not items:
                    items_text = "none: can't get traps"
                else:
                    items_text = f"{len(items)} {'chosen' if by_hand else 'automatic'}"
            self.tree.insert("", "end", iid=name, text=f"{name} (you)" if folded == me else name,
                             values=("✓" if self._allowed(name) else "", game, items_text))
        if selected and self.tree.exists(selected[0]):
            self.tree.selection_set(selected[0])
        scopes = self._token_scopes()
        if self.enabled_var.get() and scopes is not None and REWARDS_SCOPE not in scopes:
            self.scope_label.configure(text="Sign in to Twitch again on the Twitch tab (as the channel owner): "
                                            "archipelogger needs permission to create the reward.")
        elif self.enabled_var.get() and scopes is None:
            self.scope_label.configure(text="Sign in to Twitch on the Twitch tab first, as the channel owner.")
        elif self.enabled_var.get() and not self.password_var.get().strip():
            self.scope_label.configure(text="Enter the Archipelago admin password.")
        else:
            self.scope_label.configure(text="")

    # -- events ----------------------------------------------------------------------------

    def _on_enabled(self) -> None:
        self.data["enabled"] = self.enabled_var.get()
        if self.enabled_var.get() and not self._players() and self.app.me is not None:
            self._players().append(self.app.me.name)  # start with yourself
        self.refresh()
        if self.enabled_var.get():
            self._changed(needs_restart=True)
        else:
            self._changed()  # the running bot stops taking redemptions right away
            self.restart_note.configure(text="")
            self.hide_reward()

    def hide_reward(self) -> None:
        """Hide the reward on Twitch now, so viewers don't see it while traps are off."""
        import aiohttp

        from ..twitch.auth import TwitchAuth, TwitchAuthError
        from ..twitch.chat import TwitchChatClient, TwitchError
        from ..twitch.traps import TrapManager, TrapsUnavailable
        from .twitch_tab import BackgroundJob

        config = self.app.twitch_tab._config()
        scopes = self._token_scopes()
        if not config.client_id or not config.channel or scopes is None or REWARDS_SCOPE not in scopes:
            return  # no reward can have been created
        tlog = logging.getLogger("archipelogger.twitch.traps")

        async def hide() -> None:
            chat = TwitchChatClient(config, TwitchAuth(TokenStore(config.token_file), config.client_id))
            try:
                async with aiohttp.ClientSession() as http:
                    manager = TrapManager(parse_traps(self.data, self.app.config_path.parent), chat, say=None)  # type: ignore[arg-type]
                    await manager.hide_reward(http)
            except (TrapsUnavailable, TwitchAuthError, TwitchError) as exc:
                tlog.warning("Could not hide the Channel Points reward: %s", exc)
            except (aiohttp.ClientError, OSError) as exc:
                tlog.warning("Could not hide the Channel Points reward: could not reach Twitch (%s)", exc)

        BackgroundJob(hide)

    def _on_change(self) -> None:
        self.data["title"] = self.title_var.get().strip()[:45] or TRAP_TITLE
        self.data["cost"] = _number(self.cost_var, 500, 1, 1_000_000_000)
        self.data["cooldown"] = _number(self.cooldown_var, 60, 0, 604800)
        self._changed()

    def _on_password(self) -> None:
        try:
            save_admin_password(self.password_file, self.password_var.get())
        except OSError as exc:
            self.set_status(f"Could not save the admin password: {exc}", error=True)
        self.refresh()

    def _selected(self) -> str | None:
        sel = self.tree.selection()
        if not sel:
            messagebox.showinfo("Traps", "Select a player first.")
            return None
        return sel[0]

    def _toggle_selected(self) -> None:
        name = self._selected()
        if name is None:
            return
        players = self._players()
        if self._allowed(name):
            players[:] = [p for p in players if p.casefold() != name.casefold()]
        else:
            players.append(name)
        self.refresh()
        self._changed()

    def _choose_items(self) -> None:
        name = self._selected()
        if name is None:
            return
        game = next((p.game for p in self.app.room_players if p.name == name), "")
        if not game or not self.item_names.get(game):
            messagebox.showinfo("Traps", "Connect to the room first to see that game's items.")
            return
        current, _ = self._items_for(game)
        TrapItemsDialog(self.app.root, game, list(self.item_names[game]), current,
                        on_done=lambda items: self._set_items(game, items))

    def _set_items(self, game: str, items: list[str] | None) -> None:
        chosen = self.data.setdefault("items", {})
        if items is None:
            chosen.pop(game, None)  # back to automatic
        else:
            chosen[game] = items
        if not chosen:
            self.data.pop("items", None)
        self.refresh()
        self._changed()

    def _send_test(self) -> None:
        name = self._selected()
        if name is None:
            return
        if self.app.worker is None:
            messagebox.showinfo("Traps", "Connect to Archipelago first.")
            return
        if not self.password_var.get().strip():
            messagebox.showinfo("Traps", "Enter the Archipelago admin password first.")
            return
        if not messagebox.askyesno("Traps", f"Send a random trap to {name} now? It lands in their game "
                                            f"like a real one."):
            return
        post = self.app.queue.put
        try:
            traps = parse_traps(self.data, self.app.config_path.parent)
        except ConfigError as exc:
            self.set_status(str(exc), error=True)
            return
        if not self.app.worker.send_test_trap(name, traps, lambda item, error: post(TrapMsg(name, item, error))):
            self.set_status("Wait until connected, then try again.", error=True)
            return
        self.set_status(f"Sending a trap to {name}…")

    def on_message(self, msg: TrapMsg) -> None:
        if msg.error:
            self.set_status(f"Test trap failed: {msg.error}", error=True)
        else:
            self.set_status(f"Sent {msg.item} to {msg.player}.")

    def on_log(self, level: int, text: str) -> None:
        if level >= logging.WARNING:
            self.set_status(text, error=True)
        elif "Channel Points" in text:
            self.set_status(text)


class TrapItemsDialog:
    """Pick which items of a game count as traps."""

    def __init__(self, parent: tk.Misc, game: str, names: list[str], current: list[str], on_done) -> None:
        self.names = names
        self.selected = set(current)
        self.on_done = on_done
        self.top = tk.Toplevel(parent)
        self.top.title(f"Trap items: {game}")
        self.top.transient(parent)
        self.top.geometry("420x520")
        frame = ttk.Frame(self.top, padding=12)
        frame.pack(fill="both", expand=True)
        ttk.Label(frame, wraplength=390, justify="left", text=(
            f"Viewers' traps for {game} players are picked at random from the checked items. "
            "Any item of the game works, so you could also pick something harmless and funny.")).pack(anchor="w")
        self.filter_var = tk.StringVar()
        entry = ttk.Entry(frame, textvariable=self.filter_var)
        entry.pack(fill="x", pady=(8, 4))
        self.filter_var.trace_add("write", lambda *_: self._render())
        self.show_all_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(frame, text="Show all items, not only ones named like traps",
                        variable=self.show_all_var, command=self._render).pack(anchor="w")
        self.listbox = tk.Listbox(frame, selectmode="multiple", activestyle="none", exportselection=False)
        self.listbox.pack(fill="both", expand=True, pady=(4, 0))
        self.listbox.bind("<<ListboxSelect>>", lambda e: self._read_selection())
        self.count_var = tk.StringVar()
        ttk.Label(frame, textvariable=self.count_var, foreground=MUTED).pack(anchor="w", pady=(4, 0))
        buttons = ttk.Frame(frame)
        buttons.pack(fill="x", pady=(8, 0))
        ttk.Button(buttons, text="Automatic", command=self._automatic).pack(side="left")
        ttk.Button(buttons, text="Cancel", command=self.top.destroy).pack(side="right")
        ttk.Button(buttons, text="OK", command=self._ok).pack(side="right", padx=6)
        self.shown: list[str] = []
        self._render()

    def _render(self) -> None:
        text = self.filter_var.get().strip().casefold()
        pool = self.names if self.show_all_var.get() else automatic_trap_items(self.names)
        pool = sorted(set(pool) | self.selected, key=str.casefold)
        self.shown = [n for n in pool if text in n.casefold()]
        self.listbox.delete(0, "end")
        for i, name in enumerate(self.shown):
            self.listbox.insert("end", name)
            if name in self.selected:
                self.listbox.selection_set(i)
        self.count_var.set(f"{len(self.selected)} chosen")

    def _read_selection(self) -> None:
        picked = {self.shown[i] for i in self.listbox.curselection()}
        self.selected = (self.selected - set(self.shown)) | picked
        self.count_var.set(f"{len(self.selected)} chosen")

    def _automatic(self) -> None:
        self.on_done(None)
        self.top.destroy()

    def _ok(self) -> None:
        self.on_done(sorted(self.selected, key=str.casefold))
        self.top.destroy()
