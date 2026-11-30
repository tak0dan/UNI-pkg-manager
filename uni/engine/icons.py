"""Find an icon for software that has none in the catalogue, including software that is not installed.

Looked up in this order, stopping at the first hit:
 1. an installed copy (its menu entry, the icon theme folders, pixmaps);
 2. the package file already in a pacman, paru or yay cache;
 3. the repository package itself, downloaded if it is small;
 4. the AUR recipe: an image among its sources, or inside a small source archive.

Archives are untrusted. Nothing is ever unpacked to disk: member names are listed, one image is
chosen, and only its bytes are read, with a size limit and a check that they really are an image.
Misses are remembered for a week so the same package is not downloaded again and again.
"""
from __future__ import annotations

import glob
import hashlib
import json
import os
import re
import subprocess
import tempfile
import threading
import time
import urllib.parse
import urllib.request

from . import index

CACHE = os.path.join(index.CACHE, "found-icons")
MISSES = os.path.join(CACHE, "misses.json")
MISS_TTL = 7 * 86400
MAX_ICON = 3 * 1024 * 1024
MAX_ARCHIVE = 30 * 1024 * 1024
AUR_PLAIN = "https://aur.archlinux.org/cgit/aur.git/plain/{file}?h={base}"
ICON_ROOTS = ["/usr/share/icons/hicolor", "/usr/local/share/icons/hicolor",
              os.path.expanduser("~/.local/share/icons/hicolor"),
              "/var/lib/flatpak/exports/share/icons/hicolor",
              os.path.expanduser("~/.local/share/flatpak/exports/share/icons/hicolor")]
PIXMAPS = ["/usr/share/pixmaps", "/usr/local/share/pixmaps"]
PACKAGE_CACHES = ["/var/cache/pacman/pkg", os.path.expanduser("~/.cache/paru/clone/{name}"),
                  os.path.expanduser("~/.cache/yay/{name}")]
SIZES = ["128x128", "256x256", "scalable", "192x192", "512x512", "96x96", "64x64", "48x48"]
IMAGE = re.compile(r"\.(png|svg|svgz|xpm|jpe?g|ico)$", re.I)
ARCHIVE = re.compile(r"\.(tar(\.(gz|xz|bz2|zst))?|tgz|zip)$", re.I)
NAME = re.compile(r"^[a-zA-Z0-9@_+][a-zA-Z0-9@._+-]*$")
VARIANT = re.compile(r"(-(bin|git|nightly|beta|dev|stable|appimage|electron\d*|wayland))+$")
_lock = threading.Lock()


def stems(name: str) -> list:
    """Names an icon for this package is likely to carry: discord-ptb-bin -> discord-ptb-bin, discord-ptb."""
    base = VARIANT.sub("", name.lower())
    return list(dict.fromkeys([name.lower(), base]))


def sniff(data: bytes) -> str:
    """The file extension the bytes really are, or "" when they are not an image Qt can show."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if data.startswith(b"/* XPM */"):
        return "xpm"
    if data.startswith(b"\x00\x00\x01\x00"):
        return "ico"
    head = data[:2000].lstrip()
    if head.startswith((b"<?xml", b"<svg", b"<!DOCTYPE svg", b"<!--")) and b"<svg" in data[:4000]:
        return "svg"
    return ""


def _store(key: str, data: bytes) -> str:
    ext = sniff(data)
    if not ext or len(data) > MAX_ICON:
        return ""
    os.makedirs(CACHE, exist_ok=True)
    path = os.path.join(CACHE, hashlib.sha1(key.encode()).hexdigest() + "." + ext)
    with open(path + ".tmp", "wb") as f:
        f.write(data)
    os.replace(path + ".tmp", path)
    return path


def score(member: str, names: list) -> int:
    """How likely an archive member is the application's icon. 0 means it is not a candidate."""
    low = member.lower()
    if not IMAGE.search(low) or re.search(r"screenshot|banner|splash|background|/test|node_modules|/docs?/", low):
        return 0
    stem = IMAGE.sub("", low.rsplit("/", 1)[-1])
    named = any(stem == n or stem.endswith("." + n) for n in names)
    themed = "/icons/hicolor/" in low and "/apps/" in low
    pixmap = "share/pixmaps/" in low
    if themed:
        value = 60 if named else 25
    elif pixmap:
        value = 55 if named else 15
    elif named:
        value = 40
    elif stem in ("icon", "logo", "app", "appicon", "app-icon", "app_icon"):
        value = 20 - min(low.count("/"), 8)        # the one nearest the top of the tree
    else:
        return 0
    size = next((len(SIZES) - n for n, s in enumerate(SIZES) if s in low), 0)
    fmt = {"png": 3, "svg": 3, "svgz": 2, "jpg": 1, "jpeg": 1, "xpm": 0, "ico": 0}[low.rsplit(".", 1)[-1]]
    return value * 100 + size * 10 + fmt


def pick_member(members: list, names: list) -> str:
    best = max(members, key=lambda m: score(m, names), default="")
    return best if best and score(best, names) > 0 else ""


def _literal(member: str) -> str:
    """bsdtar reads member arguments as patterns: escape the pattern characters."""
    return re.sub(r"([\\*?\[\]])", r"\\\1", member)


def from_archive(archive: str, names: list, key: str) -> str:
    try:
        listing = subprocess.run(["bsdtar", "-tf", archive], capture_output=True, text=True,
                                 errors="replace", timeout=60).stdout.splitlines()
        # A few candidates in order: the best one may be a symlink, which reads as empty.
        ranked = sorted((m for m in listing if score(m, names) > 0), key=lambda m: -score(m, names))[:4]
        for member in ranked:
            proc = subprocess.Popen(["bsdtar", "-xOf", archive, "--", _literal(member)],
                                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            watchdog = threading.Timer(60, proc.kill)
            watchdog.start()
            try:
                data = proc.stdout.read(MAX_ICON + 1)
            finally:
                proc.kill()
                proc.wait()
                proc.stdout.close()
                watchdog.cancel()
            path = _store(key, data)
            if path:
                return path
    except (OSError, subprocess.SubprocessError):
        pass
    return ""


def _fetch(url: str, limit: int) -> bytes:
    if not url.startswith(("https://", "http://")):
        raise ValueError("not a web address")
    req = urllib.request.Request(url, headers={"User-Agent": "sunshine-store"})
    with urllib.request.urlopen(req, timeout=20) as r:
        if int(r.headers.get("Content-Length") or 0) > limit:
            raise ValueError("too large")
        data = r.read(limit + 1)
    if len(data) > limit:
        raise ValueError("too large")
    return data


def _run(cmd: list, timeout: int = 20) -> str:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                              env={"LC_ALL": "C", "PATH": "/usr/bin:/bin"}).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def themed_icon(name: str) -> str:
    if os.path.isabs(name):
        return name if os.path.isfile(name) else ""
    for root in ICON_ROOTS:
        for size in SIZES:
            for ext in ("png", "svg"):
                path = os.path.join(root, size, "apps", f"{name}.{ext}")
                if os.path.isfile(path):
                    return path
    for root in PIXMAPS:
        for ext in ("png", "svg", "xpm"):
            path = os.path.join(root, f"{name}.{ext}")
            if os.path.isfile(path):
                return path
    return ""


def local_icon(name: str) -> str:
    for line in _run(["pacman", "-Qlq", name]).splitlines():
        if line.endswith(".desktop") and "/applications/" in line:
            try:
                with open(line, encoding="utf-8", errors="replace") as f:
                    found = re.search(r"^Icon=(.+)$", f.read(), re.M)
            except OSError:
                continue
            path = themed_icon(found.group(1).strip()) if found else ""
            if path:
                return path
    for stem in stems(name):
        path = themed_icon(stem)
        if path:
            return path
    return ""


def cached_package(name: str) -> str:
    # name-version-release-arch.pkg.tar.ext: the tail has exactly three dashes, so "discord" never takes discord-ptb.
    exact = re.compile(re.escape(name) + r"-[^-]+-[^-]+-[^-]+\.pkg\.tar\.[a-z0-9]+$")
    hits = []
    for pattern in PACKAGE_CACHES:
        folder = pattern.format(name=name)
        hits += [p for p in glob.glob(os.path.join(glob.escape(folder), glob.escape(name) + "-*.pkg.tar.*"))
                 if exact.match(os.path.basename(p))]
    return max(hits, key=os.path.getmtime, default="")


def repo_icon(name: str) -> str:
    """Download the repository package only when it is small, read its icon, and delete it again."""
    out = _run(["pacman", "-Sddp", "--print-format", "%l|%s", name]).strip().splitlines()
    if len(out) != 1 or "|" not in out[0]:
        return ""
    url, size = out[0].rsplit("|", 1)
    if url.startswith("file://"):
        return from_archive(urllib.parse.unquote(url[7:]), stems(name), "repo:" + name)
    if not size.isdigit() or not 0 < int(size) <= MAX_ARCHIVE:
        return ""
    return _from_url(url, name, "repo:" + name)


def _from_url(url: str, name: str, key: str) -> str:
    try:
        data = _fetch(url, MAX_ARCHIVE)
    except (OSError, ValueError):
        return ""
    with tempfile.NamedTemporaryFile(suffix=".archive") as tmp:
        tmp.write(data)
        tmp.flush()
        return from_archive(tmp.name, stems(name), key)


def parse_sources(srcinfo: str) -> list:
    """(file name, address or "") for each `source =` line of a .SRCINFO."""
    out = []
    for line in srcinfo.splitlines():
        m = re.match(r"\s*source(?:_x86_64)?\s*=\s*(\S+)", line)
        if not m:
            continue
        value, _, url = m.group(1).rpartition("::")
        file = value or url.split("?")[0].split("#")[0].rstrip("/").rsplit("/", 1)[-1]
        out.append((file, url if "://" in url else ""))
    return out


def aur_icon(name: str) -> str:
    try:
        info = _fetch(AUR_PLAIN.format(file=".SRCINFO", base=urllib.parse.quote(name)), 200_000)
    except (OSError, ValueError):
        return ""
    sources = parse_sources(info.decode(errors="replace"))
    names = stems(name)
    images = sorted((s for s in sources if IMAGE.search(s[0])),
                    key=lambda s: not any(n in s[0].lower() for n in names))
    for file, url in images[:3]:
        try:
            data = _fetch(url or AUR_PLAIN.format(file=urllib.parse.quote(file), base=urllib.parse.quote(name)), MAX_ICON)
        except (OSError, ValueError):
            continue
        path = _store("aur:" + name, data)
        if path:
            return path
    for file, url in [s for s in sources if s[1] and ARCHIVE.search(s[0])][:2]:
        path = _from_url(url, name, "aur:" + name)
        if path:
            return path
    return ""


def _misses() -> dict:
    try:
        with open(MISSES) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _remember_miss(key: str) -> None:
    with _lock:
        now = time.time()
        data = {k: t for k, t in _misses().items() if now - t < MISS_TTL}
        data[key] = now
        os.makedirs(CACHE, exist_ok=True)
        with open(MISSES + ".tmp", "w") as f:
            json.dump(data, f)
        os.replace(MISSES + ".tmp", MISSES)


def windows_icon(title: str) -> str:
    """The .exe or .ico that Windows shows for an installed program ("path,index" in the registry)."""
    try:
        import winreg
    except ImportError:
        return ""
    want = re.sub(r"[^a-z0-9]+", "", title.lower())
    if not want:
        return ""
    base = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"
    for hive, path in ((winreg.HKEY_LOCAL_MACHINE, base), (winreg.HKEY_CURRENT_USER, base),
                       (winreg.HKEY_LOCAL_MACHINE, base.replace("SOFTWARE\\", "SOFTWARE\\WOW6432Node\\"))):
        try:
            with winreg.OpenKey(hive, path) as root:
                for n in range(winreg.QueryInfoKey(root)[0]):
                    try:
                        with winreg.OpenKey(root, winreg.EnumKey(root, n)) as key:
                            shown = winreg.QueryValueEx(key, "DisplayName")[0]
                            if re.sub(r"[^a-z0-9]+", "", shown.lower()) != want:
                                continue
                            icon = winreg.QueryValueEx(key, "DisplayIcon")[0].split(",")[0].strip().strip('"')
                            if os.path.isfile(icon):
                                return icon
                    except OSError:
                        continue
        except OSError:
            continue
    return ""


def resolve(source: str, name: str, download: bool = True) -> str:
    """Path of an icon for a pacman or AUR package, or "". Safe to call from a worker thread."""
    if source not in ("pacman", "aur") or not NAME.match(name):
        return ""
    key = f"{source}:{name}"
    base = os.path.join(CACHE, hashlib.sha1(key.encode()).hexdigest())
    for ext in ("png", "svg", "jpg", "xpm", "ico"):
        if os.path.isfile(f"{base}.{ext}"):
            return f"{base}.{ext}"
    found = local_icon(name)
    if found:
        return found
    package = cached_package(name)
    if package:
        found = from_archive(package, stems(name), key)
        if found:
            return found
    if not download or time.time() - _misses().get(key, 0) < MISS_TTL:
        return ""
    found = (repo_icon(name) if source == "pacman" else "") or aur_icon(name)
    if not found:
        _remember_miss(key)
    return found
