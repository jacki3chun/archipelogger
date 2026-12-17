"""The Twitch tab: chat settings, sign-in, a test message, and what to post."""

from __future__ import annotations

import asyncio
import logging
import threading
import tkinter as tk
import webbrowser
from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from pathlib import Path
from tkinter import messagebox, ttk
from typing import TYPE_CHECKING, Any

import aiohttp

from ..config import TwitchConfig, normalize_channel
from ..rules import Filters
from ..twitch.auth import (DeviceCode, TokenStore, TwitchAuth, TwitchAuthError, finish_device_flow,
                           start_device_flow)
from .output_filters import OutputFilters
from ..twitch.chat import TEST_MESSAGE, ChannelNotAllowed, TwitchChatClient, TwitchError

if TYPE_CHECKING:
    from .app import App

log = logging.getLogger("archipelogger.twitch")

REGISTER_URL = "https://dev.twitch.tv/console/apps/create"
HELP_TEXT = ('One-time setup: register an app at dev.twitch.tv (button on the right). Any name; '
             'OAuth Redirect URL "http://localhost"; Category "Chat Bot"; Client Type "Public". '
             'Then paste its Client ID here.')
MUTED = "#6e7781"


@dataclass(frozen=True)
class TwitchMsg:
    kind: str  # code | signed_in | signin_failed | test_ok | test_failed
    text: str = ""
    device: DeviceCode | None = None


class BackgroundJob:
    """Run one coroutine on its own thread and event loop, cancellable from the window."""

    def __init__(self, factory: Callable[[], Coroutine[Any, Any, None]]) -> None:
        self._factory = factory
        self._loop: asyncio.AbstractEventLoop | None = None
        self._task: asyncio.Task | None = None
        self._cancelled = threading.Event()
        threading.Thread(target=lambda: asyncio.run(self._main()), daemon=True).start()

    async def _main(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._task = asyncio.current_task()
        if self._cancelled.is_set():
            return
        try:
            await self._factory()
        except asyncio.CancelledError:
            pass

    def cancel(self) -> None:
        self._cancelled.set()
        if self._loop is not None and self._task is not None:
            self._loop.call_soon_threadsafe(self._task.cancel)


class TwitchTab:
    def __init__(self, app: App) -> None:
        self.app = app
        sinks = app.data.setdefault("sinks", {})
        self.tdata: dict[str, Any] = sinks.setdefault("twitch", {})
        self._signin_job: BackgroundJob | None = None
        self._dialog: SignInDialog | None = None
        self._build()
        self.refresh_account()

    # -- settings helpers ---------------------------------------------------------

    @property
    def token_file(self) -> Path:
        path = Path(self.tdata.get("token_file") or ".twitch-token.json")
        return path if path.is_absolute() else self.app.config_path.parent / path

    def _config(self) -> TwitchConfig:
        return TwitchConfig(
            enabled=True, client_id=self.client_id_var.get().strip(),
            channel=normalize_channel(self.channel_var.get()), relay_chat=self.output.relay_chat,
            emoji=self.emoji_var.get(), batch_seconds=2, max_messages_per_batch=3,
            token_file=self.token_file, filters=self.current_filters())

    def current_filters(self) -> Filters:
        return self.output.current_filters()

    def push_filters(self) -> None:
        """Called when any filter changes: keep the mirror up to date and tell the running output."""
        self.output.sync_from_feed()
        if self.app.worker is not None:
            self.app.worker.set_twitch_options(self.current_filters(), self.output.relay_chat)

    # -- layout -------------------------------------------------------------------------

    def _build(self) -> None:
        tab = ttk.Frame(self.app.notebook, padding=10)
        self.app.notebook.add(tab, text="Twitch")
        left = ttk.Frame(tab)
        left.pack(side="left", fill="both", expand=True, padx=(0, 16))
        right = ttk.Frame(tab)
        right.pack(side="left", fill="y")
        t = self.tdata

        self.enabled_var = tk.BooleanVar(value=bool(t.get("enabled")))
        ttk.Checkbutton(left, text="Post events to Twitch chat", variable=self.enabled_var,
                        command=self._on_setting).pack(anchor="w")
        self.restart_note = ttk.Label(left, foreground="#9a6700", text="")
        self.restart_note.pack(anchor="w", pady=(2, 6))

        box = ttk.LabelFrame(left, text="Setup", padding=8)
        box.pack(fill="x")
        box.columnconfigure(1, weight=1)
        self.client_id_var = tk.StringVar(value=t.get("client_id", ""))
        self.channel_var = tk.StringVar(value=t.get("channel", ""))
        ttk.Label(box, text="Client ID").grid(row=0, column=0, sticky="w", padx=(0, 8))
        ttk.Entry(box, textvariable=self.client_id_var).grid(row=0, column=1, sticky="ew")
        ttk.Button(box, text="Register app…", command=lambda: webbrowser.open(REGISTER_URL)).grid(
            row=0, column=2, padx=(8, 0))
        ttk.Label(box, text=HELP_TEXT, foreground=MUTED, wraplength=430, justify="left").grid(
            row=1, column=0, columnspan=3, sticky="w", pady=(4, 8))
        ttk.Label(box, text="Post in channel").grid(row=2, column=0, sticky="w", padx=(0, 8))
        ttk.Entry(box, textvariable=self.channel_var).grid(row=2, column=1, sticky="ew")
        ttk.Label(box, text="Must be the signed-in account's own channel, or one it moderates.",
                  foreground=MUTED).grid(row=3, column=1, columnspan=2, sticky="w")
        self.emoji_var = tk.BooleanVar(value=bool(t.get("emoji", True)))
        ttk.Checkbutton(box, text="Start messages with an emoji for the event type", variable=self.emoji_var,
                        command=self._on_setting).grid(row=4, column=0, columnspan=3, sticky="w", pady=(8, 0))
        for var in (self.client_id_var, self.channel_var):
            var.trace_add("write", lambda *_: self._on_setting())

        box = ttk.LabelFrame(left, text="Account that posts", padding=8)
        box.pack(fill="x", pady=(10, 0))
        self.account_var = tk.StringVar()
        ttk.Label(box, textvariable=self.account_var).pack(anchor="w")
        self.summary_var = tk.StringVar()
        ttk.Label(box, textvariable=self.summary_var, foreground=MUTED, wraplength=430,
                  justify="left").pack(anchor="w")
        buttons = ttk.Frame(box)
        buttons.pack(anchor="w", pady=(6, 0))
        self.signin_btn = ttk.Button(buttons, text="Sign in…", command=self.sign_in)
        self.signin_btn.pack(side="left")
        self.signout_btn = ttk.Button(buttons, text="Sign out", command=self.sign_out)
        self.signout_btn.pack(side="left", padx=6)
        self.test_btn = ttk.Button(buttons, text="Send test message", command=self.send_test)
        self.test_btn.pack(side="left")
        ttk.Label(box, foreground=MUTED, wraplength=430, justify="left", text=(
            "Tip: sign in with a separate bot account and make it a moderator in your channel "
            "(type /mod botname in chat).")).pack(anchor="w", pady=(6, 0))

        self.status_var = tk.StringVar()
        self.status_label = ttk.Label(left, textvariable=self.status_var, wraplength=460, justify="left")
        self.status_label.pack(anchor="w", pady=(10, 0))

        self.output = OutputFilters(
            right, self.app, t, self._on_output_changed, verb="Post", chat_label="Also post Archipelago chat",
            chat_warning=("Anyone in the multiworld can type anything in Archipelago chat, and it would "
                          "appear in your Twitch chat under the posting account. Off unless you trust "
                          "everyone in the room."))

    # -- events ---------------------------------------------------------------------------

    def _on_setting(self) -> None:
        t = self.tdata
        t["enabled"] = self.enabled_var.get()
        t["client_id"] = self.client_id_var.get().strip()
        t["channel"] = self.channel_var.get().strip()
        t["emoji"] = self.emoji_var.get()
        t.pop("moderator", None)  # no longer used: moderator status is checked with Twitch
        self.restart_note.configure(
            text="Reconnect for changes to take effect." if self.app.worker is not None else "")
        self.refresh_account()
        self.app._schedule_save()

    def _on_output_changed(self) -> None:
        self.push_filters()
        self.app._schedule_save()

    def set_status(self, text: str, error: bool = False) -> None:
        self.status_var.set(text)
        self.status_label.configure(foreground="#cf222e" if error else "#1a7f37")

    def on_log(self, level: int, text: str) -> None:
        if level >= logging.WARNING:
            self.set_status(text, error=True)
        elif "working again" in text or "Signed in" in text:
            self.set_status(text)

    # -- account --------------------------------------------------------------------------

    def refresh_account(self) -> None:
        token = TokenStore(self.token_file).load()
        client_id = self.client_id_var.get().strip()
        if token is None:
            self.account_var.set("Not signed in.")
        elif token.client_id and client_id and token.client_id != client_id:
            self.account_var.set(f"Signed in as {token.login}, but for a different Client ID: sign in again.")
        else:
            self.account_var.set(f"Signed in as {token.login}.")
        channel = normalize_channel(self.channel_var.get())
        if token is not None and channel:
            self.summary_var.set(f"Messages will be posted by {token.login} in twitch.tv/{channel}'s chat.")
        elif channel:
            self.summary_var.set(f"Messages will go to twitch.tv/{channel}'s chat once you sign in.")
        else:
            self.summary_var.set("")
        self.signout_btn.configure(state="normal" if token else "disabled")
        self.test_btn.configure(state="normal" if token else "disabled")

    def sign_in(self) -> None:
        client_id = self.client_id_var.get().strip()
        if not client_id:
            messagebox.showinfo("Twitch", "Paste your app's Client ID first (see the setup note).")
            return
        post = self.app.queue.put

        async def flow() -> None:
            try:
                async with aiohttp.ClientSession() as http:
                    device = await start_device_flow(http, client_id)
                    post(TwitchMsg("code", device=device))
                    token = await finish_device_flow(http, client_id, device)
                TokenStore(self.token_file).save(token)
                post(TwitchMsg("signed_in", token.login))
            except TwitchAuthError as exc:
                post(TwitchMsg("signin_failed", str(exc)))
            except (aiohttp.ClientError, asyncio.TimeoutError, OSError) as exc:
                post(TwitchMsg("signin_failed", f"Could not reach Twitch: {exc}"))

        self._dialog = SignInDialog(self.app.root, on_cancel=self._cancel_sign_in)
        self._signin_job = BackgroundJob(flow)

    def _cancel_sign_in(self) -> None:
        if self._signin_job is not None:
            self._signin_job.cancel()
            self._signin_job = None
        self._dialog = None

    def sign_out(self) -> None:
        if messagebox.askyesno("Twitch", "Sign out of Twitch? archipelogger will stop posting until "
                                         "you sign in again."):
            TokenStore(self.token_file).clear()
            self.refresh_account()
            self.set_status("")

    def send_test(self) -> None:
        config = self._config()
        if not config.client_id or not config.channel:
            messagebox.showinfo("Twitch", "Fill in the Client ID and Channel first.")
            return
        self.test_btn.configure(state="disabled")
        post = self.app.queue.put

        async def test() -> None:
            chat = TwitchChatClient(config, TwitchAuth(TokenStore(config.token_file), config.client_id))
            try:
                async with aiohttp.ClientSession() as http:
                    ok = await chat.send(http, TEST_MESSAGE)
                post(TwitchMsg("test_ok" if ok else "test_failed",
                               f"#{config.channel}" if ok else "Twitch did not post it (see the Log tab)."))
            except (ChannelNotAllowed, TwitchAuthError, TwitchError) as exc:
                post(TwitchMsg("test_failed", str(exc)))
            except (aiohttp.ClientError, asyncio.TimeoutError, OSError) as exc:
                post(TwitchMsg("test_failed", f"Could not reach Twitch: {exc}"))

        BackgroundJob(test)

    def on_message(self, msg: TwitchMsg) -> None:
        if msg.kind == "code" and self._dialog is not None and msg.device is not None:
            self._dialog.show_code(msg.device)
        elif msg.kind == "signed_in":
            if self._dialog is not None:
                self._dialog.close()
            self._dialog = self._signin_job = None
            self.refresh_account()
            self.set_status(f"Signed in to Twitch as {msg.text}.")
            log.info("Signed in to Twitch as %s", msg.text)
        elif msg.kind == "signin_failed":
            if self._dialog is not None:
                self._dialog.show_error(msg.text)
            self._signin_job = None
            log.error("Twitch sign-in: %s", msg.text)
        elif msg.kind == "test_ok":
            self.test_btn.configure(state="normal")
            self.set_status(f"Test message sent to {msg.text}.")
        elif msg.kind == "test_failed":
            self.refresh_account()
            self.set_status(msg.text, error=True)
            log.error("Twitch test message: %s", msg.text)


class SignInDialog:
    def __init__(self, parent: tk.Misc, on_cancel: Callable[[], None]) -> None:
        self.on_cancel = on_cancel
        self.top = tk.Toplevel(parent)
        self.top.title("Sign in to Twitch")
        self.top.resizable(False, False)
        self.top.transient(parent)
        self.top.protocol("WM_DELETE_WINDOW", self.cancel)
        frame = ttk.Frame(self.top, padding=16)
        frame.pack(fill="both", expand=True)
        self.text_var = tk.StringVar(value="Contacting Twitch…")
        ttk.Label(frame, textvariable=self.text_var, wraplength=380, justify="left").pack(anchor="w")
        self.code_var = tk.StringVar()
        ttk.Label(frame, textvariable=self.code_var, font=("Consolas", 22, "bold")).pack(pady=10)
        self.status_var = tk.StringVar()
        self.status_label = ttk.Label(frame, textvariable=self.status_var, foreground=MUTED,
                                      wraplength=380, justify="left")
        self.status_label.pack(anchor="w")
        buttons = ttk.Frame(frame)
        buttons.pack(fill="x", pady=(12, 0))
        self.open_btn = ttk.Button(buttons, text="Open Twitch", state="disabled")
        self.open_btn.pack(side="left")
        self.copy_btn = ttk.Button(buttons, text="Copy code", state="disabled")
        self.copy_btn.pack(side="left", padx=6)
        self.cancel_btn = ttk.Button(buttons, text="Cancel", command=self.cancel)
        self.cancel_btn.pack(side="right")

    def show_code(self, device: DeviceCode) -> None:
        self.text_var.set("Twitch opened in your browser. Sign in with the account that should post "
                          "the messages (for example your bot account), check the code matches, "
                          "and approve.")
        self.code_var.set(device.user_code)
        self.status_var.set("Waiting for you to approve…")
        self.open_btn.configure(state="normal", command=lambda: webbrowser.open(device.verification_uri))
        self.copy_btn.configure(state="normal", command=lambda: self._copy(device.user_code))
        webbrowser.open(device.verification_uri)

    def _copy(self, code: str) -> None:
        self.top.clipboard_clear()
        self.top.clipboard_append(code)
        self.status_var.set("Code copied. Waiting for you to approve…")

    def show_error(self, text: str) -> None:
        self.status_var.set(text)
        self.status_label.configure(foreground="#cf222e")
        self.cancel_btn.configure(text="Close")

    def cancel(self) -> None:
        self.on_cancel()
        self.close()

    def close(self) -> None:
        if self.top.winfo_exists():
            self.top.destroy()
