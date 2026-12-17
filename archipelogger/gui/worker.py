"""Runs the Archipelago client on a background thread and reports back through a queue.

tkinter must only be touched from its own thread, so everything the client produces
(events, status changes, log lines) is put on a queue the window drains periodically.
"""

from __future__ import annotations

import asyncio
import logging
import queue
import threading
from dataclasses import dataclass
from typing import Any

from ..ap_client import FatalConnectionError
from ..config import Config
from ..events import Event, Player
from ..parser import Session
from ..rules import Filters
from ..runtime import build_client, run_with_sinks

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class EventMsg:
    event: Event
    me: Player | None


@dataclass(frozen=True)
class StatusMsg:
    status: str  # connecting | online | offline | stopped
    detail: str
    players: tuple[Player, ...] = ()


@dataclass(frozen=True)
class LogMsg:
    level: int
    text: str
    name: str = ""


class QueueLogHandler(logging.Handler):
    def __init__(self, out: queue.Queue) -> None:
        super().__init__()
        self.out = out
        self.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s", "%H:%M:%S"))

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self.out.put(LogMsg(record.levelno, self.format(record), record.name))
        except Exception:
            self.handleError(record)


class ClientWorker:
    def __init__(self, config: Config, out: queue.Queue) -> None:
        self.config = config
        self.out = out
        self._twitch: Any = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._task: asyncio.Task | None = None
        self._current_session: Session | None = None
        self._stop_requested = threading.Event()
        self._thread = threading.Thread(target=self._run, name="archipelago-client", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop_requested.set()
        loop, task = self._loop, self._task
        if loop is not None and task is not None:
            loop.call_soon_threadsafe(task.cancel)

    def set_twitch_options(self, filters: Filters, relay_chat: bool) -> None:
        """Apply changes made in the window to the running Twitch output."""
        loop, twitch = self._loop, self._twitch
        if loop is not None and twitch is not None:
            loop.call_soon_threadsafe(setattr, twitch, "filters", filters)
            loop.call_soon_threadsafe(setattr, twitch, "relay_chat", relay_chat)

    @property
    def alive(self) -> bool:
        return self._thread.is_alive()

    def _run(self) -> None:
        asyncio.run(self._main())

    async def _main(self) -> None:
        sinks: list[Any] = [_FeedSink(self)]
        if self.config.twitch.enabled:
            from ..twitch.chat import TwitchChatSink

            self._twitch = TwitchChatSink(self.config.twitch)
            sinks.append(self._twitch)
        client = build_client(self.config, sinks, on_status=self._on_status)
        self._current_session = client.session
        self._loop = asyncio.get_running_loop()
        self._task = asyncio.current_task()
        detail = "disconnected"
        try:
            if not self._stop_requested.is_set():
                await run_with_sinks(client, sinks)
        except asyncio.CancelledError:
            pass
        except FatalConnectionError as exc:
            detail = str(exc)
            log.error("%s", exc)
        except Exception as exc:  # keep the window alive whatever happens here
            detail = f"unexpected error: {exc}"
            log.exception("Client stopped unexpectedly")
        self.out.put(StatusMsg("stopped", detail))

    def _on_event(self, event: Event, session: Session) -> None:
        self.out.put(EventMsg(event, session.me))

    def _on_status(self, status: str, detail: str) -> None:
        players: tuple[Player, ...] = ()
        if status == "online":
            # The client keeps a reference on the session; take a snapshot for the window.
            session = self._current_session
            players = tuple(sorted(session.players.values(), key=lambda p: p.slot)) if session else ()
        self.out.put(StatusMsg(status, detail, players))


class _FeedSink:
    """Forwards every event to the window, which filters it for the feed itself."""

    def __init__(self, worker: ClientWorker) -> None:
        self.worker = worker

    def handle(self, event: Event, session: Session) -> None:
        self.worker._on_event(event, session)
