"""Wire the Archipelago client to the outputs and run them together."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from typing import Any, Protocol

from .ap_client import ArchipelagoClient
from .config import Config
from .datapackage import DataPackage
from .events import Event
from .parser import Session

log = logging.getLogger(__name__)


class Sink(Protocol):
    def handle(self, event: Event, session: Session) -> None: ...


def make_dispatch(sinks: list[Any]) -> Callable[[Event, Session], None]:
    def dispatch(event: Event, session: Session) -> None:
        for sink in sinks:
            try:
                sink.handle(event, session)
            except Exception:
                log.exception("%s failed on an event", type(sink).__name__)
    return dispatch


def build_client(config: Config, sinks: list[Any],
                 on_status: Callable[[str, str], None] | None = None) -> ArchipelagoClient:
    """Create the client. Sinks with attach() get the client; with on_ap_status(), its status."""
    listeners = [s.on_ap_status for s in sinks if hasattr(s, "on_ap_status")]

    def status(state: str, detail: str) -> None:
        if on_status is not None:
            on_status(state, detail)
        for listener in listeners:
            try:
                listener(state, detail)
            except Exception:
                log.exception("A status listener failed")

    client = ArchipelagoClient(config.archipelago, DataPackage(config.cache_dir), make_dispatch(sinks),
                               raw_packet_log=config.raw_packet_log, on_status=status)
    for sink in sinks:
        if hasattr(sink, "attach"):
            sink.attach(client)
    return client


def twitch_sinks(config: Config) -> list[Any]:
    """The Twitch outputs the config asks for: posting events, and the chat bot."""
    from .twitch.bot import TwitchBot
    from .twitch.chat import TwitchChatSink

    out: list[Any] = []
    sink = None
    if config.twitch.enabled:
        sink = TwitchChatSink(config.twitch)
        out.append(sink)
    if config.twitch.bot_enabled:
        out.append(TwitchBot(config.twitch, chat=sink.chat if sink else None,
                             limiter=sink.limiter if sink else None))
    return out


async def run_with_sinks(client: ArchipelagoClient, sinks: list[Any]) -> None:
    """Run the client plus every sink that has background work (like sending to Twitch)."""
    tasks = [asyncio.create_task(_guard(sink)) for sink in sinks if hasattr(sink, "run")]
    try:
        await client.run()
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def _guard(sink: Any) -> None:
    while True:
        try:
            await sink.run()
            return
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("%s stopped unexpectedly; restarting it in 5s", type(sink).__name__)
            await asyncio.sleep(5)
