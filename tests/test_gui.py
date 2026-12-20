"""Smoke tests for the window: feed, live filtering, player settings and saving."""

import tkinter as tk
import tomllib

import pytest

from .conftest import item_send

from archipelogger.gui.app import App
from archipelogger.gui.worker import EventMsg, StatusMsg


@pytest.fixture(scope="module")
def tk_root():
    # One Tk per process: creating several in a row intermittently fails on Windows.
    try:
        root = tk.Tk()
    except tk.TclError:  # no display
        pytest.skip("no display available for tkinter")
    root.withdraw()
    yield root
    root.destroy()


@pytest.fixture
def app(tmp_path, session, tk_root):
    root = tk.Toplevel(tk_root)
    root.withdraw()
    app = App(root, tmp_path / "config.toml")
    app.slot_var.set("Robin")
    players = tuple(sorted(session.players.values(), key=lambda p: p.slot))
    app.queue.put(StatusMsg("online", "Robin @ test", players))
    # Robin receives progression from Alice; Alice sends filler to Bob.
    for packet in (item_send(2, 1, 100, 600, flags=1), item_send(2, 3, 101, 600, flags=0)):
        app.queue.put(EventMsg(session.parse_print_json(packet), session.me))
    app._poll()
    yield app
    root.destroy()


def feed_text(app):
    return app.feed.get("1.0", "end")


def test_feed_shows_filtered_events(app):
    text = feed_text(app)
    assert "Alice sent Hookshot to Robin (Brinstar Pillar)" in text
    assert "Bob" not in text
    assert app.count_var.get() == "1 shown, 1 hidden by filters"
    assert app.tree.item("Robin")["text"] == "Robin (you)"
    assert app.tree.item("Alice")["values"][0] == "Metroid"


def test_changing_filters_rerenders_and_saves(app, tmp_path):
    app.feed_controls.scope_var.set("all")
    app.feed_controls.item_vars["filler"].set(True)
    app._on_filters_changed()
    assert "Alice sent Rupee to Bob" in feed_text(app)
    app._save()
    saved = tomllib.loads((tmp_path / "config.toml").read_text(encoding="utf-8"))
    assert saved["filters"]["scope"] == "all"
    assert "filler" in saved["filters"]["items"]
    assert saved["archipelago"]["server"] == "archipelago.gg:38281"


def test_follow_player_with_own_item_types(app, tmp_path):
    app.tree.selection_set("Alice")
    app._load_player_editor()
    app.p_follow_var.set(True)
    app.p_custom_var.set(True)
    app.p_item_vars["filler"].set(True)
    app._on_player_changed()
    assert "Alice sent Rupee to Bob" in feed_text(app)
    assert app.tree.item("Alice")["values"][1] == "✓"
    app._save()
    saved = tomllib.loads((tmp_path / "config.toml").read_text(encoding="utf-8"))
    assert saved["filters"]["players"]["Alice"] == {
        "follow": True, "items": ["progression", "useful", "filler", "trap"]}

    # Unticking everything removes the entry again.
    app.p_follow_var.set(False)
    app.p_custom_var.set(False)
    app._on_player_changed()
    assert "Alice" not in app.fdata.get("players", {})
    assert "Rupee" not in feed_text(app)


def test_twitch_tab_settings_and_own_filters(app, tmp_path):
    tab = app.twitch_tab
    assert tab.account_var.get() == "Not signed in."
    tab.client_id_var.set(" abc123 ")
    tab.channel_var.set("#Robin")
    tab.enabled_var.set(True)
    tab._on_setting()
    assert app.data["sinks"]["twitch"]["client_id"] == "abc123"
    assert tab._config().channel == "robin"
    assert tab._config().relay_chat is False  # Archipelago chat is opt-in
    assert tab.summary_var.get() == "Messages will go to twitch.tv/robin's chat once you sign in."

    # Own filters: only goals go to chat, while the feed keeps its settings.
    tab.output.same_var.set(False)
    tab.output._on_same_toggled()
    for key, var in tab.output.controls.event_vars.items():
        var.set(key == "goal")
    tab.output._on_filters_changed()
    # Chat kinds stay in the list; the relay checkbox decides whether chat is posted.
    assert tab.current_filters().base.events == {"goal", "chat", "server_chat"}
    assert "item" in app.filters.base.events
    app._save()
    saved = tomllib.loads((tmp_path / "config.toml").read_text(encoding="utf-8"))
    assert saved["sinks"]["twitch"]["filters"]["events"] == ["goal", "chat", "server_chat"]
    assert saved["sinks"]["twitch"]["relay_chat"] is False
    assert saved["sinks"]["twitch"]["enabled"] is True

    # Back to "same as the feed": the override is removed.
    tab.output.same_var.set(True)
    tab.output._on_same_toggled()
    assert "filters" not in app.data["sinks"]["twitch"]
    assert tab.current_filters().base.events == app.filters.base.events


def _free_port():
    import socket

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _pump(app, until, timeout=5.0):
    import time

    end = time.monotonic() + timeout
    while time.monotonic() < end:
        app._poll()
        app.root.update()
        if until():
            return True
        time.sleep(0.02)
    return False


def test_overlay_tab_address_and_server(app, tmp_path, session):
    import asyncio
    import json

    import aiohttp

    tab = app.overlay_tab
    look = "max=6&fade=15&align=left&newest=bottom&scale=1&theme=dark"
    # OBS gets a saved page, which loads even while archipelogger is closed.
    page = tmp_path / "overlay.html"
    assert page.is_file() and tab.url() == f"{page.as_uri()}?port=8765&{look}"
    assert tab.url(demo=True) == f"http://localhost:8765/?{look}&demo=1"
    tab._page_ok = False  # could not be saved: fall back to the web address
    assert tab.url() == f"http://localhost:8765/?{look}"
    tab._page_ok = True
    tab.side_var.set("Right")
    tab.theme_var.set("Text only")
    tab.max_var.set("4")
    assert "align=right" in tab.url_var.get() and "theme=clear" in tab.url_var.get() and "max=4" in tab.url_var.get()

    port = _free_port()
    tab.port_var.set(str(port))
    tab.enabled_var.set(True)
    tab._on_enabled()
    assert _pump(app, lambda: tab._running), tab.status_var.get()
    assert f"port={port}&" in tab.url_var.get()

    # An event that passes the filters reaches the overlay page.
    event = session.parse_print_json(item_send(2, 1, 100, 600, flags=1))
    tab.handle(EventMsg(event, session.me))

    async def read_recent():
        async with aiohttp.ClientSession() as http, http.ws_connect(f"http://127.0.0.1:{port}/ws") as ws:
            return json.loads((await ws.receive(timeout=5)).data)

    assert _pump(app, lambda: len(tab.host.server.recent) == 1)
    assert [e["item"] for e in asyncio.run(read_recent())["events"]] == ["Hookshot"]

    tab.enabled_var.set(False)
    tab._on_enabled()
    assert tab.status_var.get() == "Off."
    app._save()
    saved = tomllib.loads((tmp_path / "config.toml").read_text(encoding="utf-8"))
    assert saved["sinks"]["overlay"]["port"] == port
    assert saved["sinks"]["overlay"]["style"]["theme"] == "clear"
    assert saved["sinks"]["overlay"]["relay_chat"] is False


def test_connect_on_start_needs_server_and_slot(app, monkeypatch):
    calls = []
    monkeypatch.setattr(app, "_toggle_connection", lambda: calls.append(1))
    app.slot_var.set("")
    app.connect_on_start()
    assert calls == []
    app.slot_var.set("Robin")
    app.connect_on_start()
    assert calls == [1]


def test_commands_tab_saves_settings(app, tmp_path):
    tab = app.commands_tab
    tab.enabled_var.set(True)
    tab._on_enabled()
    on, mods, cooldown = tab.rows["hints"]
    mods.set(True)
    cooldown.set("45")
    tab.user_cooldown_var.set("abc")  # not a number: falls back to the default
    app._save()
    saved = tomllib.loads((tmp_path / "config.toml").read_text(encoding="utf-8"))["sinks"]["twitch"]["commands"]
    assert saved["enabled"] is True and saved["user_cooldown"] == 15
    assert saved["hints"] == {"enabled": True, "mods_only": True, "cooldown": 45}
    assert "Sign in to Twitch" in tab.scope_label.cget("text")


def test_traps_tab_players_items_and_password(app, tmp_path):
    tab = app.traps_tab
    tab.set_room({"Zelda": ("Hookshot", "Ice Trap", "Rupee"), "Metroid": ("Missile", "Morph Ball")})
    tab.enabled_var.set(True)
    tab._on_enabled()
    assert tab.data["players"] == ["Robin"]  # starts with yourself
    assert tab.tree.item("Robin")["values"][0] == "✓"
    assert tab.tree.item("Robin")["values"][2] == "1 automatic"
    assert tab.tree.item("Alice")["values"][2] == "none: can't get traps"
    tab.tree.selection_set("Bob")
    tab._toggle_selected()
    tab._set_items("Metroid", ["Missile"])
    assert tab.tree.item("Alice")["values"][2] == "1 chosen"
    tab.password_var.set("secret")
    app._save()
    text = (tmp_path / "config.toml").read_text(encoding="utf-8")
    saved = tomllib.loads(text)["sinks"]["twitch"]["traps"]
    assert saved["players"] == ["Robin", "Bob"] and saved["items"] == {"Metroid": ["Missile"]}
    assert "secret" not in text  # the admin password has its own file
    assert (tmp_path / ".archipelago-admin").read_text(encoding="utf-8") == "secret"
    tab._set_items("Metroid", None)  # back to automatic
    assert "items" not in tab.data


def test_trap_items_dialog(tk_root):
    from archipelogger.gui.bot_tabs import TrapItemsDialog

    result = []
    dialog = TrapItemsDialog(tk_root, "Zelda", ["Hookshot", "Ice Trap", "Fire Trap"], ["Ice Trap"],
                             on_done=result.append)
    assert dialog.shown == ["Fire Trap", "Ice Trap"]  # only trap-like names by default
    dialog.show_all_var.set(True)
    dialog._render()
    dialog.filter_var.set("hook")
    dialog.listbox.selection_set(0)
    dialog._read_selection()
    dialog._ok()
    assert result == [["Hookshot", "Ice Trap"]]


def test_turning_traps_off_hides_the_reward(app, monkeypatch):
    calls = []
    monkeypatch.setattr(app.traps_tab, "hide_reward", lambda: calls.append(1))
    tab = app.traps_tab
    tab.enabled_var.set(True)
    tab._on_enabled()
    assert calls == []
    tab.enabled_var.set(False)
    tab._on_enabled()
    assert calls == [1] and tab.data["enabled"] is False
