"""ANSI-цвета. Отключаются, если stdout не TTY."""

from __future__ import annotations

import os
import sys


def _enabled() -> bool:
    if os.environ.get("NO_COLOR"):
        return False
    if os.environ.get("FORCE_COLOR"):
        return True
    return hasattr(sys.stdout, "isatty") and sys.stdout.isatty()


class C:
    on = _enabled()
    RESET = "\033[0m" if on else ""
    BOLD = "\033[1m" if on else ""
    DIM = "\033[2m" if on else ""
    ITALIC = "\033[3m" if on else ""
    RED = "\033[31m" if on else ""
    GREEN = "\033[32m" if on else ""
    YELLOW = "\033[33m" if on else ""
    BLUE = "\033[34m" if on else ""
    MAGENTA = "\033[35m" if on else ""
    CYAN = "\033[36m" if on else ""
    WHITE = "\033[37m" if on else ""
    GRAY = "\033[90m" if on else ""
    BRIGHT_GREEN = "\033[92m" if on else ""
    BRIGHT_CYAN = "\033[96m" if on else ""
    BRIGHT_BLUE = "\033[94m" if on else ""
    BRIGHT_YELLOW = "\033[93m" if on else ""
    BRIGHT_MAGENTA = "\033[95m" if on else ""


def paint(text: str, *styles: str) -> str:
    if not C.on:
        return text
    return "".join(styles) + text + C.RESET
