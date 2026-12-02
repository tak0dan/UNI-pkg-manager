"""Sunshine OS terminal visuals: the website's moving graph and its logo animation. Stdlib only.

    from uni.sunshine_anim import spin, success
    with spin("Ranking the mirrors"):        # the graph line is erased on exit, also on errors and Ctrl+C
        subprocess.run(cmd, capture_output=True)     # nothing else may write to the terminal inside the block
    success("System updated")                # the website's hero animation, the name strip reading this text

Keep logo-site.bin next to this file. The OS tools run the same file:  python3 sunshine_anim.py --success TEXT [--night]
Nothing animated (and no escape codes) when the stream is not a terminal, NO_COLOR is set, TERM is dumb/linux (or unset
outside Windows), the stream encoding lacks the characters, or animate=False. Then spin() writes nothing at all.
"""
from __future__ import annotations

import contextlib
import json
import math
import os
import shutil
import signal
import sys
import threading
import time
import unicodedata
import zlib

DATA = os.path.join(os.path.dirname(os.path.abspath(__file__)), "logo-site.bin")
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
        (GRAPHS["wave"] + GRAPHS["pulse"] + GRAPHS["eq"] + "▀▄─").encode(stream.encoding or "ascii")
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


# ---------------------------------------------------------------- the website's hero animation (index.html of the site)
# Colours of the site's default theme.
CREST, HOVER, LIT, MID, DIM = (255, 242, 184), (255, 210, 92), (255, 177, 46), (255, 138, 58), (217, 83, 30)
FIELD, BRAND = (11, 8, 22), LIT
NAME_ROWS = (CREST, HOVER, LIT, LIT, MID, MID, DIM)      # one colour per row of the 5x7 letters
CUT_AT, CUT_DUR, HALO_AT, NAME_AT, END_AT = 4.7, 1.1, 4.5, 5.85, 7.6      # seconds, as on the site; END_AT: name complete
# Picture in stage cells (the site's 64x76 logo with the halo around it): x -18..81, y 2..74, strip cut at y 27..37.
X0, WIDTH, TOP, BAND0, BAND1, BOTTOM = -18, 99, 2, 27, 37, 74

FONT = {k: v.split() for k, v in {
    # S U N H I E O are the website's own glyphs; the rest are drawn in the same 5x7 style
    "S": ".#### #.... #.... .###. ....# ....# ####.", "U": "#...# #...# #...# #...# #...# #...# .###.",
    "N": "#...# ##..# #.#.# #..## #...# #...# #...#", "H": "#...# #...# #...# ##### #...# #...# #...#",
    "I": "##### ..#.. ..#.. ..#.. ..#.. ..#.. #####", "E": "##### #.... #.... ####. #.... #.... #####",
    "O": ".###. #...# #...# #...# #...# #...# .###.", "A": ".###. #...# #...# ##### #...# #...# #...#",
    "B": "####. #...# #...# ####. #...# #...# ####.", "C": ".#### #.... #.... #.... #.... #.... .####",
    "D": "####. #...# #...# #...# #...# #...# ####.", "F": "##### #.... #.... ####. #.... #.... #....",
    "G": ".#### #.... #.... #.### #...# #...# .###.", "J": "..### ...#. ...#. ...#. ...#. #..#. .##..",
    "K": "#...# #..#. #.#.. ##... #.#.. #..#. #...#", "L": "#.... #.... #.... #.... #.... #.... #####",
    "M": "#...# ##.## #.#.# #.#.# #...# #...# #...#", "P": "####. #...# #...# ####. #.... #.... #....",
    "Q": ".###. #...# #...# #...# #.#.# #..#. .##.#", "R": "####. #...# #...# ####. #.#.. #..#. #...#",
    "T": "##### ..#.. ..#.. ..#.. ..#.. ..#.. ..#..", "V": "#...# #...# #...# #...# #...# .#.#. ..#..",
    "W": "#...# #...# #...# #.#.# #.#.# ##.## #...#", "X": "#...# #...# .#.#. ..#.. .#.#. #...# #...#",
    "Y": "#...# #...# .#.#. ..#.. ..#.. ..#.. ..#..", "Z": "##### ....# ...#. ..#.. .#... #.... #####",
    "0": ".###. #...# #..## #.#.# ##..# #...# .###.", "1": "..#.. .##.. ..#.. ..#.. ..#.. ..#.. .###.",
    "2": ".###. #...# ....# ...#. ..#.. .#... #####", "3": "####. ....# ....# .###. ....# ....# ####.",
    "4": "...#. ..##. .#.#. #..#. ##### ...#. ...#.", "5": "##### #.... ####. ....# ....# #...# .###.",
    "6": ".###. #.... #.... ####. #...# #...# .###.", "7": "##### ....# ...#. ..#.. .#... .#... .#...",
    "8": ".###. #...# #...# .###. #...# #...# .###.", "9": ".###. #...# #...# .#### ....# ....# .###.",
    " ": "..... ..... ..... ..... ..... ..... .....", ".": "..... ..... ..... ..... ..... .##.. .##..",
    ",": "..... ..... ..... ..... .##.. ..#.. .#...", "!": "..#.. ..#.. ..#.. ..#.. ..#.. ..... ..#..",
    "-": "..... ..... ..... .###. ..... ..... .....", "'": "..#.. ..#.. ..... ..... ..... ..... .....",
    ":": "..... .##.. .##.. ..... .##.. .##.. .....",
    # Ukrainian letters that have no Latin twin
    "Б": "##### #.... #.... ####. #...# #...# ####.", "Г": "##### #.... #.... #.... #.... #.... #....",
    "Ґ": "....# ##### #.... #.... #.... #.... #....", "Д": "..##. .#.#. .#.#. .#.#. .#.#. ##### #...#",
    "Є": ".#### #.... #.... ####. #.... #.... .####", "Ж": "#.#.# #.#.# .###. ..#.. .###. #.#.# #.#.#",
    "З": ".###. #...# ....# ..##. ....# #...# .###.", "И": "#...# #...# #..## #.#.# ##..# #...# #...#",
    "Й": ".###. #...# #..## #.#.# ##..# #...# #...#", "Ї": ".#.#. ..... .###. ..#.. ..#.. ..#.. .###.",
    "Л": "..### .#..# .#..# .#..# .#..# .#..# #...#", "П": "##### #...# #...# #...# #...# #...# #...#",
    "У": "#...# #...# #...# .#### ....# ...#. .##..", "Ф": "..#.. .###. #.#.# #.#.# #.#.# .###. ..#..",
    "Ц": "#..#. #..#. #..#. #..#. #..#. ##### ....#", "Ч": "#...# #...# #...# .#### ....# ....# ....#",
    "Ш": "#.#.# #.#.# #.#.# #.#.# #.#.# #.#.# #####", "Щ": "#.#.# #.#.# #.#.# #.#.# #.#.# ##### ....#",
    "Ь": "#.... #.... #.... ####. #...# #...# ####.", "Ю": "#..#. #.#.# #.#.# ###.# #.#.# #.#.# #..#.",
    "Я": ".#### #...# #...# .#### ..#.# .#..# #...#",
}.items()}
for _cyrillic, _latin in zip("АВЕКМНОРСТХІ’", "ABEKMHOPCTXI'"):
    FONT[_cyrillic] = FONT[_latin]


def _clean(message: str) -> str:
    """One line, without emoji and other symbols that have no letter shape."""
    kept = "".join(c for c in message if unicodedata.category(c)[0] not in "SC" or c.isspace())
    return " ".join(kept.split()).upper()


def _name_width(line: str) -> int:
    return len(line) * 6 - 1


def name_lines(text: str, width: int) -> list[str] | None:
    """The text as at most two lines of pixel letters no wider than width; None when that is impossible."""
    if not text or any(c not in FONT for c in text):
        return None
    lines: list[str] = []
    for word in text.split():
        joined = f"{lines[-1]} {word}" if lines else word
        if lines and _name_width(joined) <= width:
            lines[-1] = joined
        else:
            lines.append(word)
    return lines if len(lines) <= 2 and all(_name_width(l) <= width for l in lines) else None


def _hash(i: int, j: int) -> float:
    """The site's cell hash (JavaScript arithmetic: 32-bit xor, double multiplication)."""
    h = ((i * 374761393 + j * 668265263) ^ 0x5BD1E995) & 0xFFFFFFFF
    h = int(float(h ^ (h >> 13)) * 1274126177.0) & 0xFFFFFFFF
    return (h ^ (h >> 16)) / 4294967295


def _ease(x: float) -> float:
    x = min(1.0, max(0.0, x))
    return 4 * x ** 3 if x < 0.5 else 1 - (-2 * x + 2) ** 3 / 2


def _mix(a, b, k: float):
    return tuple(round(a[n] * k + b[n] * (1 - k)) for n in range(3))


def _night_tint(colour, x: float):
    """Rose-pine night: pine on the left half, rose on the right, iris for the bright parts."""
    base = (156, 207, 216) if x < 32 else (234, 154, 151)
    t = min(1.0, sum(colour) / 765 * 0.7)
    return _mix((196, 167, 231), base, t)


def load_logo(path: str = DATA):
    with open(path, "rb") as handle:
        head, body = zlib.decompress(handle.read()).split(b"\n", 1)
    meta = json.loads(head)
    size = meta["w"] * meta["h"]
    if len(body) != size * meta["frames"]:
        raise ValueError(f"{path}: truncated")
    return meta, [body[i * size:(i + 1) * size] for i in range(meta["frames"])]


def _halo(grid, t: float) -> None:
    """Nine pixel rays on a half circle, appearing from the middle outwards, then breathing (the site's canvas 104x76 at -20,-20)."""
    for i in range(9):
        d = abs(i - 4)
        grow = 1 - (1 - min(1.0, max(0.0, (t - HALO_AT - 0.16 * d) / 0.3))) ** 2.2
        if grow <= 0:
            continue
        tt = t - HALO_AT - 1.9
        off = round(2 * math.sin(math.pi * (tt - 0.28 * d) / 3.2) ** 2) if 0 < tt and t < 90 else 0
        angle = math.radians(180 - 22.5 * i)
        dx, dy, px, py = math.cos(angle), -math.sin(angle), math.sin(angle), math.cos(angle)
        seen, s = set(), 0.0
        while s <= 7 * grow:
            half, f = 1.05 * (1 - s / 7) + 0.3, s / 7
            colour = LIT if f < 0.35 else HOVER if f < 0.7 else CREST
            u = -half
            while u <= half:
                x = math.floor(51 + dx * (41 + off + s) + px * u) - 20 - X0
                y = math.floor(70 + dy * (41 + off + s) + py * u) - 20
                if (x, y) not in seen and 0 <= x < WIDTH and 0 <= y < BOTTOM:
                    seen.add((x, y))
                    grid[y][x] = colour
                u += 0.5
            s += 0.5


def picture(meta, frames, t: float, night: bool = False):
    """The uncut picture at time t as rows of stage cells (None = transparent)."""
    grid = [[None] * WIDTH for _ in range(BOTTOM)]
    _halo(grid, t)
    index = meta["frames"] - 1 if t >= END_AT else min(meta["frames"] - 1, int(t * meta["fps"]))
    frame, colours, w = frames[index], [tuple(c) for c in meta["colors"]], meta["w"]
    for y in range(BOTTOM):
        for x in range(w):
            if frame[y * w + x]:
                grid[y][x - X0] = colours[frame[y * w + x] - 1]
    if night:
        grid = [[c and _night_tint(c, x + X0) for x, c in enumerate(row)] for row in grid]
    return grid


def _shrink(rows, d: int):
    """Every d x d block becomes one cell: its commonest colour, if at least a third of it is filled."""
    if d == 1:
        return [list(r) for r in rows]
    out = []
    for y in range(0, len(rows), d):
        line = []
        for x in range(0, WIDTH, d):
            block = [c for r in rows[y:y + d] for c in r[x:x + d] if c]
            line.append(max(set(block), key=lambda c: (block.count(c), c)) if len(block) * 3 >= d * d else None)
        out.append(line)
    return out


def layout(message: str, cols: int, rows: int):
    """How the animation fits a terminal: scale, name as pixel letters or as text, size. None: too small."""
    text = _clean(message)
    for d in (1, 2, 3, 4):
        wide = -(-WIDTH // d)
        if wide > cols:
            continue
        top = -(-(BAND0 - TOP) // d)
        top += top % 2
        bottom = -(-(BOTTOM - BAND1) // d)
        bottom += bottom % 2
        # at full size a long name may be wider than the picture; on a shrunken picture it is written as text instead
        lines = name_lines(text, cols - 1 if d == 1 else min(wide, cols - 1))
        for pixel in ((True, False) if lines else (False,)):
            strip = 2 + 4 * len(lines) if pixel else 3
            height = (top + bottom) // 2 + strip
            if height < rows:
                label = ""
                if not pixel:
                    room = min(wide, cols - 1) - 2
                    label = "   ".join(" ".join(word) for word in text.split())
                    if len(label) > room:
                        label = text if len(text) <= room else text[:room - 1] + "…"
                # span: width of the strip's two lines; pad: how far the rays beside the strip can move out of its way
                name = max((_name_width(l) for l in lines), default=0) if pixel else len(label)
                span = max(round(64 / d), name + 4 if name > 64 / d else 0)
                pad = max(0, math.ceil((span - 64 / d) / 2))
                pad = min(pad, (cols - wide) // 2)
                return {"d": d, "wide": wide + 2 * pad, "top": top, "bottom": bottom, "strip": strip, "height": height, "span": span, "pad": pad,
                        "lines": lines if pixel else None, "label": label}
    return None


def _encode(upper, lower, overlay) -> str:
    """One terminal row from two rows of cells (half blocks); overlay: {column: (character, colour)}."""
    out, style = [], ""
    for x in range(len(upper)):
        a, b = upper[x], lower[x]
        if x in overlay:
            char, fg, bg = overlay[x][0], overlay[x][1], None
        elif a and b:
            char, fg, bg = ("█", a, None) if a == b else ("▀", a, b)
        elif a or b:
            char, fg, bg = ("▀", a, None) if a else ("▄", b, None)
        else:
            char, fg, bg = " ", None, None
        want = ""
        if fg:
            want = "38;2;%d;%d;%d" % fg + (";48;2;%d;%d;%d" % bg if bg else "")
        if want != style:
            out.append(f"\x1b[0;{want}m" if want else "\x1b[0m")
            style = want
        out.append(char)
    return "".join(out).rstrip(" ") + ("\x1b[0m" if style else "")


def logo_frame(meta, frames, plan, t: float, night: bool = False) -> list[str]:
    """The terminal rows of the animation at time t; t >= END_AT is the resting picture. Always plan["height"] rows."""
    d, top, strip = plan["d"], plan["top"], plan["strip"]
    grid = picture(meta, frames, t if t < END_AT else 99.0, night)
    width = len(_shrink(grid[:1], d)[0])
    blank = [None] * width
    head = _shrink(grid[TOP:BAND0], d)
    head = [blank] * (top - len(head)) + head
    band = _shrink(grid[BAND0:BAND1], d)
    tail = _shrink(grid[BAND1:BOTTOM], d)
    tail += [blank] * (plan["bottom"] - len(tail))
    # the cut: the middle of the picture goes away while the strip opens to its full height
    p = _ease((t - CUT_AT) / CUT_DUR)
    keep, gap = round(len(band) * (1 - p)), round(2 * strip * p)
    middle = [list(r) for r in band[:keep // 2]] + [list(blank) for _ in range(gap)] + [list(r) for r in band[len(band) - (keep - keep // 2):]]
    # the halo rays beside the strip are not cut (the site's strip is only as wide as the logo); a name wider than the
    # logo pushes them outwards when the terminal has room, otherwise that pair is left out
    pad = plan["pad"]
    centre = (31.5 - X0) / d
    stage = (round(-X0 / d), round((64 - X0) / d))
    lo, hi = min(stage[0], math.floor(centre - plan["span"] / 2)), max(stage[1], math.ceil(centre + plan["span"] / 2) + 1)
    beside = [band[y] if 0 <= y < len(band) else blank for y in range((len(band) - len(middle)) // 2, (len(band) - len(middle)) // 2 + len(middle))]
    left_clear = all(x - pad < lo for r in band for x in range(stage[0]) if r[x])
    rays = left_clear and all(x + pad >= hi for r in band for x in range(stage[1], width) if r[x])      # both or neither

    def padded(row):
        return [None] * pad + list(row) + [None] * pad

    for n, row in enumerate(middle):
        wide_row = padded([c if stage[0] <= x < stage[1] else None for x, c in enumerate(row)])
        for x, c in enumerate(beside[n]):
            if c and rays and x < stage[0]:
                wide_row[x] = c
            elif c and rays and x >= stage[1]:
                wide_row[x + 2 * pad] = c
        middle[n] = wide_row
    cells = [padded(r) for r in head] + middle + [padded(r) for r in tail]
    width += 2 * pad
    centre += pad
    cells += [[None] * width for _ in range(top + 2 * strip + plan["bottom"] - len(cells))]
    overlays: dict[int, dict] = {}

    def tint(colour, column):
        return _night_tint(colour, (column - pad) * d + X0) if night else colour

    def edge(row, fraction):
        span = round(min(width, plan["span"]) * fraction)
        start = max(0, min(width - span, round(centre - span / 2)))
        for n in range(span):
            fade = min(1.0, (min(n, span - 1 - n) + 1) / max(1.0, span * 0.14))
            overlays.setdefault(row, {})[start + n] = ("─", tint(_mix(BRAND, FIELD, 0.7 * fade), start + n))

    if CUT_AT - 0.5 <= t < CUT_AT:
        edge((top + len(band) // 2) // 2, 1 - (1 - min(1.0, (t - CUT_AT + 0.5) / 0.5)) ** 3)
    elif t >= CUT_AT:
        first = (top + keep // 2) // 2
        last = max(first, (top + keep // 2 + gap + 1) // 2 - 1)
        edge(first, 1.0)
        edge(last, 1.0)
    if t >= NAME_AT:
        if plan["lines"]:
            for n, line in enumerate(plan["lines"]):
                total = _name_width(line)
                left = max(0, min(width - total, round(centre - total / 2)))
                for k, char in enumerate(line):
                    for r, bits in enumerate(FONT[char]):
                        for c, bit in enumerate(bits):
                            if bit != "#":
                                continue
                            column = k * 6 + c
                            shown = min(1.0, max(0.0, (t - NAME_AT - (column / total * 0.85 + _hash(column, r) * 0.5)) / 0.4))
                            shown = 1.0 if t >= END_AT else round(shown * 3) / 3
                            if shown > 0:
                                cells[top + 2 + 8 * n + r][left + column] = _mix(tint(NAME_ROWS[r], left + column), FIELD, shown)
        else:
            label = plan["label"]
            left = max(0, min(width - len(label), round(centre - len(label) / 2)))
            for k, char in enumerate(label):
                if t >= END_AT or t - NAME_AT >= k / max(1, len(label)) * 1.2:
                    overlays.setdefault(top // 2 + 1, {})[left + k] = (char, tint(HOVER, left + k))
    return [_encode(cells[2 * r], cells[2 * r + 1], overlays.get(r, {})) for r in range(plan["height"])]


def play_logo(message: str, stream, cols: int, rows: int, night: bool) -> bool:
    """Draws the animation below the earlier output and leaves the cursor under it. False: the terminal is too small."""
    plan = layout(message, cols, rows)
    if plan is None:
        return False
    meta, frames = load_logo()
    height = plan["height"]
    indent = " " * ((cols - plan["wide"]) // 2)
    shown: list[str] = [""] * height
    with _hidden_cursor(stream):
        # room first (this scrolls like any text), then only relative movement inside it; no wrapping while drawing
        stream.write("\n" * height + f"\x1b[{height}A\x1b[?7l")
        try:
            start, t, drawn = time.monotonic(), 0.0, False
            while True:
                lines = logo_frame(meta, frames, plan, t, night)
                parts = [f"\x1b[{height}A"] if drawn else []
                for n, line in enumerate(lines):
                    parts.append(f"\r{indent}{line}\x1b[K\n" if line != shown[n] or not drawn else "\n")
                stream.write("".join(parts))
                stream.flush()
                shown, drawn = lines, True
                if t >= END_AT:
                    return True
                time.sleep(max(0.0, 1 / meta["fps"] - (time.monotonic() - start - t)))
                t = min(END_AT, time.monotonic() - start)
        finally:
            stream.write("\x1b[?7h")


def success(message: str, stream=None, *, night: bool | None = None, animate: bool = True) -> None:
    """The website's logo animation with message in its name strip. Silent when the stream is not a terminal."""
    stream = stream or sys.stdout
    if not (animate and getattr(stream, "isatty", lambda: False)()):
        return
    night = is_night(night)
    message = " ".join(message.split())
    if not fancy(stream):
        stream.write(message + "\n")
    elif not play_logo(message, stream, *_size(stream), night):
        stream.write(f"\x1b[{NIGHT_TEXT if night else DAY_TEXT}m{message}\x1b[0m\n")


def main(argv: list[str]) -> int:
    """--success TEXT [--night|--day]: for the shell tools. Exit 3: nothing drawn, the caller prints its own line."""
    if len(argv) < 2 or argv[0] != "--success":
        print(main.__doc__, file=sys.stderr)
        return 2
    night = True if "--night" in argv[2:] else False if "--day" in argv[2:] else None
    if not fancy(sys.stdout):
        return 3
    try:
        return 0 if play_logo(argv[1], sys.stdout, *_size(sys.stdout), is_night(night)) else 3
    except KeyboardInterrupt:
        # die from the signal, so that the calling shell stops too
        signal.signal(signal.SIGINT, signal.SIG_DFL)
        os.kill(os.getpid(), signal.SIGINT)
        return 130


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
