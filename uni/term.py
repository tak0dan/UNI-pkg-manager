"""Drawing nmtui-style dialogs with plain ANSI sequences (curses does not exist on Windows).

`render` turns a Dialog into screen lines and has no side effects; `Screen` puts them on the
terminal and reads keys. Both Windows (msvcrt) and POSIX terminals are supported.
"""

from __future__ import annotations

import os
import re
import shutil
import sys
from dataclasses import dataclass, field

ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
RESET = "\x1b[0m"
DESKTOP = "\x1b[0;37;44m"   # blue backdrop
BOX = "\x1b[0;30;47m"       # grey window
TITLE = "\x1b[0;1;31;47m"
CURSOR = "\x1b[0;1;37;41m"  # red highlight bar
BUTTON = "\x1b[0;30;47m"
SHADOW = "\x1b[0;37;40m"
HINT = "\x1b[0;30;46m"


@dataclass
class Item:
    key: str
    label: str
    checked: bool | None = None  # None: a plain menu line; True/False: a checkbox


@dataclass
class Dialog:
    title: str
    items: list[Item] = field(default_factory=list)
    text: list[str] = field(default_factory=list)
    buttons: tuple[str, ...] = ("OK", "Back")
    hint: str = "↑/↓ move   Space toggle   Enter select   Tab buttons   Esc back"
    cursor: int = 0
    button: int | None = None  # the focused button, or None while the list has focus
    scroll: int = 0


def _fit(text: str, width: int) -> str:
    if len(text) > width:
        text = text[: max(0, width - 1)] + "…"
    return text.ljust(width)


def _wrap(lines: list[str], width: int) -> list[str]:
    import textwrap

    out: list[str] = []
    for line in lines:
        out += textwrap.wrap(line, width, subsequent_indent="  ") or [""]
    return out


def render(d: Dialog, cols: int, rows: int) -> list[str]:
    """The full screen, `rows` lines of exactly `cols` visible characters."""
    cols, rows = max(cols, 24), max(rows, 10)
    labels = [(("[*] " if i.checked else "[ ] ") if i.checked is not None else "  ") + i.label
              for i in d.items]
    widest = max([len(t) for t in labels + d.text] + [len(d.title) + 6, 40])
    width = min(widest + 6, cols - 4)
    inner = width - 4
    text = _wrap(d.text, inner)
    # Borders, buttons and blank lines take 6 rows; the text gives way before the list does.
    room = rows - 3 - 6
    text = text[: max(0, room - min(len(labels), 3))]
    visible = max(0, min(len(labels), room - len(text) - (1 if text else 0)))
    if visible:
        d.scroll = max(min(d.scroll, d.cursor), d.cursor - visible + 1)
        d.scroll = max(0, min(d.scroll, len(labels) - visible))

    def body(content: str, style: str = BOX) -> str:
        return f"{BOX}│ {style}{_fit(content, inner)}{BOX} │"

    heading = f"┤ {d.title[: inner - 4]} ├"
    left = (width - 2 - len(heading)) // 2
    window = [f"{BOX}┌{'─' * left}{TITLE}{heading}{BOX}{'─' * (width - 2 - left - len(heading))}┐", body("")]
    window += [body(t) for t in text]
    if text and visible:
        window.append(body(""))
    for index in range(d.scroll, d.scroll + visible):
        focused = index == d.cursor and d.button is None
        mark = ""
        if index == d.scroll and d.scroll > 0:
            mark = " ▲"
        elif index == d.scroll + visible - 1 and index < len(labels) - 1:
            mark = " ▼"
        window.append(body(_fit(labels[index], inner - len(mark)) + mark, CURSOR if focused else BOX))
    window.append(body(""))
    plain = "   ".join(f"<{b}>" for b in d.buttons)
    pad = max(0, inner - len(plain))
    styled = "   ".join((CURSOR if d.button == n else BUTTON) + f"<{b}>" + BOX
                        for n, b in enumerate(d.buttons))
    window.append(f"{BOX}│ {' ' * (pad // 2)}{styled}{' ' * (pad - pad // 2)} │")
    window.append(f"{BOX}└{'─' * (width - 2)}┘")

    x = (cols - width) // 2
    y = max(0, (rows - 1 - len(window)) // 2)
    screen = []
    for r in range(rows - 1):
        k = r - y
        shadowed = 1 <= k <= len(window)
        if 0 <= k < len(window):
            tail = f"{SHADOW}  " if shadowed else f"{DESKTOP}  "
            screen.append(f"{DESKTOP}{' ' * x}{window[k]}{tail}{DESKTOP}{' ' * (cols - x - width - 2)}{RESET}")
        elif k == len(window):
            screen.append(f"{DESKTOP}{' ' * (x + 2)}{SHADOW}{' ' * width}{DESKTOP}"
                          f"{' ' * (cols - x - width - 2)}{RESET}")
        else:
            screen.append(f"{DESKTOP}{' ' * cols}{RESET}")
    screen.append(f"{HINT}{_fit(' ' + d.hint, cols)}{RESET}")
    return screen


def handle(d: Dialog, key: str) -> tuple[str, str] | None:
    """Apply one key. Returns (action, item key) when the dialog is done or a box changed.

    Actions: "back", "select" (a menu line), "toggle" (a checkbox), or a button name in lower case.
    """
    current = d.items[d.cursor].key if d.items else ""
    if key in ("esc", "q"):
        return ("back", current)
    if key == "tab":
        if d.button is None:
            d.button = 0
        elif d.button + 1 < len(d.buttons):
            d.button += 1
        else:
            d.button = None if d.items else 0
    elif key in ("left", "right") and d.button is not None:
        d.button = (d.button + (1 if key == "right" else -1)) % len(d.buttons)
    elif key in ("up", "down", "home", "end", "k", "j"):
        if d.button is not None and d.items:
            d.button = None
        elif d.items:
            if key == "home":
                d.cursor = 0
            elif key == "end":
                d.cursor = len(d.items) - 1
            else:
                d.cursor = (d.cursor + (1 if key in ("down", "j") else -1)) % len(d.items)
    elif key in ("enter", "space"):
        if d.button is not None or not d.items:
            name = d.buttons[d.button or 0].lower()
            return ("back" if name in ("back", "quit", "cancel", "no") else name, current)
        item = d.items[d.cursor]
        if item.checked is not None:
            return ("toggle", item.key)
        return ("select", item.key)
    return None


_ESCAPES = {"[A": "up", "[B": "down", "[C": "right", "[D": "left", "[H": "home", "[F": "end",
            "OA": "up", "OB": "down", "OC": "right", "OD": "left"}
_WINDOWS_ARROWS = {"H": "up", "P": "down", "K": "left", "M": "right", "G": "home", "O": "end"}
_NAMED = {"\r": "enter", "\n": "enter", " ": "space", "\t": "tab", "\x1b": "esc", "\x03": "esc"}


class Screen:
    """The real terminal. Use as a context manager; `suspend` hands it back for commands."""

    def __enter__(self):
        if sys.platform == "win32":
            os.system("")  # turns on ANSI sequence processing in the Windows console
        for stream in (sys.stdout,):
            if hasattr(stream, "reconfigure"):
                stream.reconfigure(encoding="utf-8", errors="replace")
        self.resume()
        return self

    def __exit__(self, *exc):
        self.suspend()
        return False

    def resume(self) -> None:
        sys.stdout.write("\x1b[?1049h\x1b[?25l\x1b[2J")
        sys.stdout.flush()

    def suspend(self) -> None:
        sys.stdout.write(f"{RESET}\x1b[?25h\x1b[?1049l")
        sys.stdout.flush()

    def draw(self, d: Dialog) -> None:
        size = shutil.get_terminal_size((80, 24))
        sys.stdout.write("\x1b[H" + "\r\n".join(render(d, size.columns, size.lines)))
        sys.stdout.flush()

    def key(self) -> str:
        if sys.platform == "win32":
            import msvcrt

            ch = msvcrt.getwch()
            if ch in ("\x00", "\xe0"):
                return _WINDOWS_ARROWS.get(msvcrt.getwch(), "")
            return _NAMED.get(ch, ch)
        import select
        import termios
        import tty

        fd = sys.stdin.fileno()
        old = termios.tcgetattr(fd)
        try:
            tty.setcbreak(fd)
            data = os.read(fd, 1)
            if not data:
                return "esc"
            if data == b"\x1b":
                if not select.select([fd], [], [], 0.05)[0]:
                    return "esc"
                return _ESCAPES.get(os.read(fd, 2).decode(errors="ignore"), "")
            ch = data.decode(errors="ignore")
            return _NAMED.get(ch, ch)
        finally:
            termios.tcsetattr(fd, termios.TCSADRAIN, old)
