"""Sunshine OS terminal visuals: the moving graph, same rules as the OS tools (ui.sh). Stdlib only.

    from uni.sunshine_anim import spin
    with spin("Ranking the mirrors"):        # the graph line is erased on exit, also on errors and Ctrl+C
        subprocess.run(cmd, capture_output=True)     # nothing else may write to the terminal inside the block

Nothing animated (and no escape codes) when the stream is not a terminal, NO_COLOR is set, TERM is dumb/linux (or unset
outside Windows), the stream encoding lacks the characters, or animate=False. Then spin() writes nothing at all.
"""
from __future__ import annotations

import contextlib
import os
import shutil
import signal
import sys
import threading
import time

GRAPHS = {"bars": "▁▂▃▄▅▆▇█▇▆▅▄▃▂", "wave": "∿∽≈∿~≋~∿∽≈∿~≋~", "eq": "▁▂▄▆█▆▄▂▁▃▅▇▅▃▁", "pulse": "·∘○◌◎●◉◎◌○∘·●◉○"}
DAY_TEXT, NIGHT_TEXT = "38;5;220", "38;2;196;167;231"
FRAME = 0.09


def is_night(night: bool | None = None) -> bool:
    if night is not None:
        return night
    hour = time.localtime().tm_hour
    return hour >= 22 or hour < 8


def fancy(stream=None, env=None) -> bool:
    stream = stream or sys.stdout
    env = os.environ if env is None else env
    try:
        if not stream.isatty() or env.get("NO_COLOR"):
            return False
        "".join(GRAPHS.values()).encode(stream.encoding or "ascii")
    except (AttributeError, ValueError, LookupError):
        return False
    if env.get("TERM", "" if os.name == "nt" else "dumb") in ("dumb", "linux"):
        return False
    return os.name != "nt" or _enable_vt(stream)


def _enable_vt(stream) -> bool:
    """Windows consoles print escape codes as text until virtual terminal processing is switched on."""
    try:
        import ctypes
        import msvcrt

        kernel = ctypes.windll.kernel32
        handle = ctypes.c_void_p(msvcrt.get_osfhandle(stream.fileno()))
        mode = ctypes.c_uint32()
        if not kernel.GetConsoleMode(handle, ctypes.byref(mode)):
            return False        # not a console (mintty and friends): stay plain
        return bool(mode.value & 4 or kernel.SetConsoleMode(handle, mode.value | 4))
    except (ImportError, AttributeError, OSError, ValueError):
        return False


def graph(i: int, width: int = 12, mode: str = "auto") -> str:
    """Frame i of the moving graph; "auto" changes graph every 14 frames."""
    chars = GRAPHS.get(mode) or list(GRAPHS.values())[i // 14 % 4]
    return "".join(chars[(i + k * 3 + k % 4 * 2) % len(chars)] for k in range(width))


def line(i: int, label: str, cols: int, seconds: int = 0, mode: str = "auto") -> str:
    """The graph line without colour, always shorter than cols so that it never wraps."""
    width = 12 if cols >= 30 else min(6, max(cols - 1, 0))
    secs = f"  {seconds}s" if seconds >= 5 else ""
    room = cols - 3 - width - len(secs)
    label = " ".join(label.split())
    if len(label) > room:
        label = label[: room - 1] + "…" if room >= 2 else ""
    return f"{graph(i, width, mode)}  {label}{secs}"[: max(cols - 1, 0)]


def _size(stream) -> tuple[int, int]:
    try:
        size = os.get_terminal_size(stream.fileno())
        if size.columns > 0 and size.lines > 0:
            return size.columns, size.lines
    except (AttributeError, ValueError, OSError):
        pass
    return tuple(shutil.get_terminal_size())


@contextlib.contextmanager
def _hidden_cursor(stream):
    """Cursor hidden inside; shown again on any exit. TERM/HUP become SystemExit so that the finally blocks run."""
    saved = {}
    if threading.current_thread() is threading.main_thread():
        def leave(number, _frame):
            raise SystemExit(128 + number)
        for name in ("SIGTERM", "SIGHUP"):
            number = getattr(signal, name, None)
            if number is not None and signal.getsignal(number) == signal.SIG_DFL:
                saved[number] = signal.signal(number, leave)
    try:
        stream.write("\x1b[?25l")
        yield
    finally:
        stream.write("\x1b[?25h")
        stream.flush()
        for number, old in saved.items():
            signal.signal(number, old)


@contextlib.contextmanager
def spin(label: str, stream=None, *, night: bool | None = None, mode: str = "auto", animate: bool = True):
    """Move the graph while the block runs. Exceptions pass through unchanged."""
    stream = stream or sys.stdout
    if not (animate and fancy(stream)):
        yield
        return
    colour = NIGHT_TEXT if is_night(night) else DAY_TEXT
    stop = threading.Event()

    def draw():
        start, i = time.monotonic(), 0
        while not stop.is_set():
            text = line(i, label, _size(stream)[0], int(time.monotonic() - start), mode)
            stream.write(f"\r\x1b[{colour}m{text}\x1b[0m\x1b[K")
            stream.flush()
            i += 1
            stop.wait(FRAME)

    with _hidden_cursor(stream):
        thread = threading.Thread(target=draw, daemon=True)
        try:
            thread.start()
            yield
        finally:
            stop.set()
            if thread.ident:
                thread.join()
            stream.write("\r\x1b[K")


if __name__ == "__main__":
    with spin("Ranking the mirrors"):
        time.sleep(4)
