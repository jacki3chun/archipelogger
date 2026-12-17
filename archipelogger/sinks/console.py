"""Print events to the terminal."""

from __future__ import annotations

import sys
from typing import TextIO

from ..config import ConsoleConfig
from ..events import Event, EventKind
from ..formatter import format_event, primary_category
from ..parser import Session

RESET = "\x1b[0m"
COLORS = {
    "progression": "\x1b[95m",  # magenta, like the AP clients
    "useful": "\x1b[94m",
    "filler": "\x1b[96m",
    "trap": "\x1b[91m",
    EventKind.HINT: "\x1b[93m",
    EventKind.GOAL: "\x1b[92m",
    "dim": "\x1b[90m",
}


class ConsoleSink:
    def __init__(self, config: ConsoleConfig, out: TextIO | None = None) -> None:
        self.config = config
        self.out = out or sys.stdout
        if hasattr(self.out, "reconfigure"):
            # A redirected Windows console may use a code page without every character in
            # item names; show a replacement character instead of failing the line.
            self.out.reconfigure(errors="replace")
        if config.color and sys.platform == "win32":
            _enable_windows_ansi()

    def handle(self, event: Event, session: Session) -> None:
        if not self.config.filters.allows(event, session.me):
            return
        stamp = event.timestamp.strftime("%H:%M:%S")
        text = format_event(event)
        if self.config.color:
            color = self._color(event)
            line = f"{COLORS['dim']}{stamp}{RESET} {color}{text}{RESET if color else ''}"
        else:
            line = f"{stamp} {text}"
        print(line, file=self.out, flush=True)

    @staticmethod
    def _color(event: Event) -> str:
        if event.kind == EventKind.ITEM:
            return COLORS[primary_category(event)]
        return COLORS.get(event.kind, "")


def _enable_windows_ansi() -> None:
    try:
        import ctypes

        kernel32 = ctypes.windll.kernel32
        handle = kernel32.GetStdHandle(-11)
        mode = ctypes.c_uint32()
        if kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
            kernel32.SetConsoleMode(handle, mode.value | 0x0004)  # ENABLE_VIRTUAL_TERMINAL_PROCESSING
    except Exception:
        pass
