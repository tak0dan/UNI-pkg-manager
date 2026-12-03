# SPDX-License-Identifier: GPL-3.0-or-later
"""Add-ons: themes, icons, cursors, wallpapers and more from the KDE Store.

The KDE Store is read through the public Open Collaboration Services (OCS) API. Add-ons are
installed for the current user only; nothing here needs a password.

What is downloaded was uploaded by strangers, so:
  - downloads use https, are limited in size, and are checked against the published checksum;
  - archives are unpacked in a staging folder, refusing paths and links that leave it;
  - only recognised theme folders or files are moved into place, and no script is ever run;
  - a folder that exists and was not installed from here is never overwritten.

  python3 addons.py install <kind> <content id> <file number>
  python3 addons.py remove  <content id>
  python3 addons.py list
"""
from __future__ import annotations

import hashlib
import http.client
import json
import os
import re
import shutil
import sys
import tarfile
import tempfile
import urllib.parse
import urllib.request
import zipfile
from dataclasses import dataclass, field

WINDOWS = sys.platform == "win32"
API = "https://api.kde-look.org/ocs/v1/content/data"
HOME = os.path.expanduser("~")
DATA = os.environ.get("XDG_DATA_HOME") or os.path.join(HOME, ".local", "share")
MAX_DOWNLOAD = 600 * 1024 * 1024
MAX_UNPACKED = 2 * 1024 * 1024 * 1024
MAX_MEMBERS = 250_000
IMAGES = (".png", ".jpg", ".jpeg", ".webp", ".bmp", ".svg", ".jxl")


@dataclass(frozen=True)
class Kind:
    id: str
    label: str
    emoji: str
    categories: str                  # OCS category ids, joined with "x"
    folder: tuple                    # under the data folder
    markers: tuple = ()              # a directory holding any of these is one theme
    files: tuple = ()                # or the add-on is loose files with these extensions
    runs_code: bool = False
    hint: str = ""


KINDS = (
    Kind("icons", "Icons", "🗂", "132", ("icons",), ("index.theme",), hint="System Settings → Colors & Themes → Icons"),
    Kind("cursors", "Cursors", "🖱", "107", ("icons",), ("cursors/",), hint="System Settings → Colors & Themes → Cursors"),
    Kind("global", "Global themes", "🌈", "722", ("plasma", "look-and-feel"), ("metadata.json", "metadata.desktop"),
         runs_code=True, hint="System Settings → Colors & Themes → Global Theme"),
    Kind("plasma", "Plasma styles", "🪟", "104", ("plasma", "desktoptheme"), ("metadata.json", "metadata.desktop"),
         hint="System Settings → Colors & Themes → Plasma Style"),
    Kind("colors", "Color schemes", "🎨", "112", ("color-schemes",), files=(".colors",),
         hint="System Settings → Colors & Themes → Colors"),
    Kind("decorations", "Window decorations", "🔲", "114", ("aurorae", "themes"), ("metadata.desktop", "decoration.svg", "decoration.svgz"),
         hint="System Settings → Colors & Themes → Window Decorations"),
    Kind("widgets", "Plasma widgets", "🧩", "706x707x708x709x710x711x712", ("plasma", "plasmoids"), ("metadata.json",),
         runs_code=True, hint="Right-click the desktop → Add or Manage Widgets"),
    Kind("splash", "Splash screens", "🚀", "716", ("plasma", "look-and-feel"), ("metadata.json", "metadata.desktop"),
         runs_code=True, hint="System Settings → Colors & Themes → Splash Screen"),
    Kind("effects", "Window effects", "✨", "719", ("kwin", "effects"), ("metadata.json",), runs_code=True,
         hint="System Settings → Window Management → Desktop Effects"),
    Kind("scripts", "Window scripts", "📜", "720", ("kwin", "scripts"), ("metadata.json",), runs_code=True,
         hint="System Settings → Window Management → KWin Scripts"),
    Kind("wallplugins", "Wallpaper plugins", "🌀", "715", ("plasma", "wallpapers"), ("metadata.json",), runs_code=True,
         hint="Desktop and Wallpaper → Wallpaper type"),
    Kind("emoticons", "Emoticons", "😀", "113", ("emoticons",), ("emoticons.xml", "icondef.xml", "theme"),
         hint="Your chat program's emoticon settings"),
    Kind("gtk", "GTK themes", "🧱", "135", ("themes",), ("index.theme", "gtk-2.0/", "gtk-3.0/", "gtk-4.0/"),
         hint="System Settings → Colors & Themes → Application Style → GNOME/GTK"),
    Kind("shell", "GNOME Shell themes", "🐚", "134", ("themes",), ("gnome-shell/",), hint="GNOME Tweaks → Appearance"),
    Kind("konsole", "Terminal colors", "⌨", "462", ("konsole",), files=(".colorscheme",), hint="Konsole → Edit profile → Appearance"),
    Kind("wallpapers", "Wallpapers", "🖼", "296x297x298x299x307x360", ("wallpapers",), files=IMAGES,
         hint="Right-click the desktop → Desktop and Wallpaper"),
)
BY_ID = {k.id: k for k in KINDS}
SORTS = (("down", "Most downloaded"), ("rating", "Highest rated"), ("new", "Newest"))


class AddonError(Exception):
    pass


def available_kinds() -> tuple:
    """Linux theme formats mean nothing on Windows; wallpapers work everywhere."""
    return tuple(k for k in KINDS if not WINDOWS or k.id == "wallpapers")


def base_dir(kind: Kind) -> str:
    if WINDOWS:
        return os.path.join(HOME, "Pictures", "Sunshine Wallpapers")
    return os.path.join(DATA, *kind.folder)


def manifest_path() -> str:
    return os.path.join(DATA, "sunshine-store", "addons.json")


# ------------------------------------------------------------------------------------------------ the store's API
@dataclass
class File:
    number: int
    name: str
    size_kb: int
    link: str
    md5: str = ""


@dataclass
class Addon:
    id: str
    kind: str
    name: str
    author: str = ""
    summary: str = ""
    description: str = ""
    downloads: int = 0
    score: int = 0
    version: str = ""
    page: str = ""
    preview: str = ""
    previews: list = field(default_factory=list)
    files: list = field(default_factory=list)


def _int(value) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _plain(html: str) -> str:
    text = re.sub(r"<(br|/p|/li|/h\d)[^>]*>", "\n", html or "")
    text = re.sub(r"<[^>]+>|\[/?[a-z*]+[^\]]*\]", "", text)
    for a, b in (("&hearts;", "♥"), ("&nbsp;", " "), ("&lt;", "<"), ("&gt;", ">"), ("&quot;", '"'), ("&amp;", "&")):
        text = text.replace(a, b)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def parse(entry: dict, kind: str) -> Addon:
    files = []
    for n in range(1, 60):
        name, link = entry.get(f"downloadname{n}"), entry.get(f"downloadlink{n}")
        if not name and not link:
            break
        if name and link and str(link).startswith("https://"):
            files.append(File(n, str(name), _int(entry.get(f"downloadsize{n}")), str(link),
                              str(entry.get(f"downloadmd5sum{n}") or "")))
    previews = [entry[f"smallpreviewpic{n}"] for n in range(1, 7) if entry.get(f"smallpreviewpic{n}")]
    return Addon(str(entry.get("id", "")), kind, str(entry.get("name") or "Unnamed"), str(entry.get("personid") or ""),
                 _plain(entry.get("summary", "")), _plain(entry.get("description", "")), _int(entry.get("downloads")),
                 _int(entry.get("score")), str(entry.get("version") or ""), str(entry.get("detailpage") or ""),
                 previews[0] if previews else "", previews, files)


def _api(url: str) -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": "sunshine-store"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            data = json.loads(r.read(20 * 1024 * 1024))
    except (OSError, ValueError) as exc:
        raise AddonError(f"The KDE Store did not answer: {exc}") from exc
    if data.get("status") != "ok":
        raise AddonError(f"The KDE Store refused the request: {data.get('message') or data.get('statuscode')}")
    return data


def browse(kind: str, search: str = "", sort: str = "down", page: int = 0, size: int = 30) -> tuple:
    """([Addon], total number of matches)."""
    query = {"categories": BY_ID[kind].categories, "sortmode": sort, "page": page, "pagesize": size, "format": "json"}
    if search:
        query["search"] = search
    data = _api(API + "?" + urllib.parse.urlencode(query))
    return [parse(e, kind) for e in data.get("data") or []], _int(data.get("totalitems"))


def fetch(content_id: str, kind: str) -> Addon:
    """One add-on with fresh download links (the links expire)."""
    if not content_id.isdigit():
        raise AddonError("not an add-on id")
    data = _api(f"{API}/{content_id}?format=json").get("data") or []
    if not data:
        raise AddonError("That add-on no longer exists.")
    return parse(data[0], kind)


# ------------------------------------------------------------------------------------------------ unpacking
def _inside(path: str, root: str) -> bool:
    path, root = os.path.realpath(path), os.path.realpath(root)
    return path == root or path.startswith(root + os.sep)


def unpack(archive: str, filename: str, into: str) -> bool:
    """Unpack a tar or zip archive into `into`. False when the file is not an archive."""
    low = filename.lower()
    if low.endswith(".zip"):
        with zipfile.ZipFile(archive) as z:
            infos = z.infolist()
            if len(infos) > MAX_MEMBERS or sum(i.file_size for i in infos) > MAX_UNPACKED:
                raise AddonError("The archive is unreasonably large.")
            for info in infos:
                name = info.filename.replace("\\", "/")
                if name.startswith("/") or re.match(r"^[a-zA-Z]:", name) or ".." in name.split("/"):
                    raise AddonError(f"The archive tries to write outside its folder: {name}")
            z.extractall(into)           # links stored in a zip come out as ordinary files
        return True
    if re.search(r"\.(tar|tar\.gz|tgz|tar\.xz|txz|tar\.bz2|tbz2|tar\.zst)$", low):
        if not hasattr(tarfile, "data_filter"):
            raise AddonError("This Python is too old to unpack archives safely.")
        try:
            with tarfile.open(archive) as t:
                total = count = 0
                for member in t:
                    count += 1
                    total += max(0, member.size)
                    if count > MAX_MEMBERS or total > MAX_UNPACKED:
                        raise AddonError("The archive is unreasonably large.")
                    try:
                        # "data": no absolute paths, no "..", no links leaving the folder, no devices
                        t.extract(member, into, filter="data")
                    except tarfile.FilterError as exc:
                        if member.islnk() or member.issym():
                            continue                 # themes often carry a stray absolute link: skip just it
                        raise AddonError(f"The archive is not safe to unpack: {exc}") from exc
        except tarfile.TarError as exc:
            raise AddonError(f"Cannot read the archive: {exc}") from exc
        return True
    if re.search(r"\.(7z|rar)$", low):
        raise AddonError("7z and rar archives are not supported. Open the add-on's web page to get it by hand.")
    return False


def _has_marker(folder: str, markers: tuple) -> bool:
    return any(os.path.isdir(os.path.join(folder, m[:-1])) if m.endswith("/") else os.path.isfile(os.path.join(folder, m))
               for m in markers)


def theme_roots(staging: str, markers: tuple) -> list:
    """The outermost folders that look like a theme of this kind."""
    found = []
    for folder, dirs, _files in os.walk(staging):
        if _has_marker(folder, markers):
            found.append(folder)
            dirs[:] = []
    return found


def wanted_files(staging: str, extensions: tuple) -> list:
    return sorted(os.path.join(folder, name) for folder, _d, names in os.walk(staging) for name in names
                  if name.lower().endswith(extensions) and not os.path.islink(os.path.join(folder, name))
                  and "screenshot" not in name.lower() and "preview" not in name.lower())


def drop_escaping_links(roots: list) -> int:
    """Links that were harmless in staging could point elsewhere after the move: keep only links
    that stay inside the folders being installed."""
    dropped = 0
    for root in roots:
        for folder, dirs, files in os.walk(root):
            for name in dirs + files:
                path = os.path.join(folder, name)
                if os.path.islink(path):
                    target = os.readlink(path)
                    resolved = os.path.normpath(os.path.join(folder, target))
                    if os.path.isabs(target) or not any(_inside(resolved, r) for r in roots):
                        os.remove(path)
                        dropped += 1
    return dropped


def package_id(folder: str) -> str:
    """KDE only finds a package when its folder is named after the id in its metadata."""
    try:
        with open(os.path.join(folder, "metadata.json"), encoding="utf-8") as f:
            value = json.load(f)["KPlugin"]["Id"]
    except (OSError, ValueError, KeyError, TypeError):
        return ""
    return value if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,120}", value) else ""


def safe_name(name: str) -> str:
    cleaned = re.sub(r'[\x00-\x1f<>:"/\\|?*]+', "-", name).strip(" .-")
    return cleaned[:120] or "addon"


# ------------------------------------------------------------------------------------------------ install / remove
def load() -> dict:
    try:
        with open(manifest_path(), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _save(manifest: dict) -> None:
    os.makedirs(os.path.dirname(manifest_path()), exist_ok=True)
    tmp = manifest_path() + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(manifest, f, indent=1)
    os.replace(tmp, manifest_path())


def place(download: str, filename: str, kind: Kind, title: str, owned: set) -> list:
    """Install a downloaded file. Returns the paths created."""
    target = base_dir(kind)
    os.makedirs(target, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".sunshine-", dir=target) as staging:
        if unpack(download, filename, staging):
            moves = []
            if kind.markers:
                roots = theme_roots(staging, kind.markers)
                if not roots:
                    raise AddonError(f"This archive does not contain a theme of this kind ({kind.label}).")
                dropped = drop_escaping_links(roots)
                if dropped:
                    print(f"Skipped {dropped} link(s) that pointed outside the theme.")
                for root in roots:
                    name = package_id(root) if kind.runs_code else ""
                    if not name:
                        name = safe_name(title) if os.path.samefile(root, staging) else os.path.basename(root)
                    moves.append((root, os.path.join(target, name)))
            else:
                files = wanted_files(staging, kind.files)
                if not files:
                    raise AddonError(f"No usable file ({', '.join(kind.files)}) in this archive.")
                if kind.id == "wallpapers":
                    folder = os.path.join(target, safe_name(title))
                    bundle = os.path.join(staging, ".bundle")
                    os.makedirs(bundle)
                    for path in files:
                        shutil.copy2(path, os.path.join(bundle, safe_name(os.path.basename(path))))
                    moves.append((bundle, folder))
                else:
                    moves = [(p, os.path.join(target, safe_name(os.path.basename(p)))) for p in files]
        else:
            if not kind.files or not filename.lower().endswith(kind.files):
                raise AddonError(f"'{filename}' is not something the store can install as {kind.label}.")
            if kind.id == "wallpapers":      # its own folder, as for archives: two add-ons may ship the same file name
                bundle = os.path.join(staging, ".bundle")
                os.makedirs(bundle)
                shutil.move(download, os.path.join(bundle, safe_name(filename)))
                moves = [(bundle, os.path.join(target, safe_name(title)))]
            else:
                moves = [(download, os.path.join(target, safe_name(filename)))]

        # Check every destination before moving anything.
        seen = set()
        for _src, dst in moves:
            if os.path.dirname(os.path.normpath(dst)) != os.path.normpath(target) or dst in seen:
                raise AddonError("Two parts of this add-on want the same place.")
            seen.add(dst)
            if os.path.lexists(dst) and dst not in owned:
                raise AddonError(f"{dst} already exists and was not installed by the store. It was left untouched.")
        placed = []
        for src, dst in moves:
            if os.path.isdir(dst) and not os.path.islink(dst):
                shutil.rmtree(dst)
            elif os.path.lexists(dst):
                os.remove(dst)
            shutil.move(src, dst)
            placed.append(dst)
        return placed


def download_url(url: str) -> str:
    """The KDE Store puts the file name into its links as it is, spaces and all, and urllib refuses those."""
    parts = urllib.parse.urlsplit(url)
    return urllib.parse.urlunsplit(parts._replace(path=urllib.parse.quote(parts.path, safe="/%:@!$&'()*+,;=~-._"),
                                                  query=urllib.parse.quote(parts.query, safe="=&%/:+,;@!$'()*~-._")))


def _download(url: str, path: str, md5: str) -> None:
    if not url.startswith("https://"):
        raise AddonError("Refusing a download that is not https.")
    url = download_url(url)
    digest = hashlib.md5()          # the store publishes MD5: this detects damage, not tampering
    req = urllib.request.Request(url, headers={"User-Agent": "sunshine-store"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r, open(path, "wb") as out:
            total = int(r.headers.get("Content-Length") or 0)
            done, shown = 0, -1
            while True:
                chunk = r.read(256 * 1024)
                if not chunk:
                    break
                done += len(chunk)
                if done > MAX_DOWNLOAD:
                    raise AddonError("The download is larger than 600 MB.")
                digest.update(chunk)
                out.write(chunk)
                if total and done * 100 // total != shown:
                    shown = done * 100 // total
                    print(f"\r downloading [{shown:3d}%]", end="", flush=True)
        print(flush=True)
    except (OSError, ValueError, http.client.HTTPException) as exc:
        raise AddonError(f"Download failed: {exc}") from exc
    if md5 and digest.hexdigest() != md5.lower():
        raise AddonError("The download does not match the published checksum. Try again.")


def install(kind_id: str, content_id: str, number: int) -> list:
    kind = BY_ID.get(kind_id)
    if kind is None or kind not in available_kinds():
        raise AddonError("That kind of add-on cannot be installed on this system.")
    addon = fetch(content_id, kind_id)
    chosen = next((f for f in addon.files if f.number == number), None)
    if chosen is None:
        raise AddonError("That file is no longer offered.")
    print(f"{addon.name}: {chosen.name} from the KDE Store", flush=True)
    manifest = load()
    entry = manifest.get(content_id, {})
    owned = {p for e in manifest.values() if e is entry for p in e.get("paths", [])}
    with tempfile.TemporaryDirectory(prefix="sunshine-addon-") as tmp:
        path = os.path.join(tmp, "download")
        _download(chosen.link, path, chosen.md5)
        placed = place(path, chosen.name, kind, addon.name, owned)
    manifest[content_id] = {"name": addon.name, "kind": kind_id, "version": addon.version, "file": chosen.name,
                            "paths": sorted(set(entry.get("paths", [])) | set(placed))}
    _save(manifest)
    for p in placed:
        print(f"installed: {p}")
    if not WINDOWS and kind.hint:
        print(f"Choose it in: {kind.hint}")
    return placed


def remove(content_id: str) -> int:
    manifest = load()
    entry = manifest.get(content_id)
    if entry is None:
        raise AddonError("The store did not install that add-on.")
    kind = BY_ID[entry["kind"]]
    base = os.path.normpath(base_dir(kind))
    for path in entry.get("paths", []):
        # Only direct children of the add-on folder: a damaged manifest must not delete anything else.
        if os.path.dirname(os.path.normpath(path)) != base:
            print(f"left alone (outside {base}): {path}")
            continue
        if os.path.isdir(path) and not os.path.islink(path):
            shutil.rmtree(path)
        elif os.path.lexists(path):
            os.remove(path)
        print(f"removed: {path}")
    del manifest[content_id]
    _save(manifest)
    return 0


def wallpaper_image(content_id: str) -> str:
    """The largest image of an installed wallpaper, for "set as wallpaper"."""
    found = []
    for path in load().get(content_id, {}).get("paths", []):
        if os.path.isdir(path):
            found += wanted_files(path, IMAGES)
        elif path.lower().endswith(IMAGES):
            found.append(path)
    found = [p for p in found if os.path.isfile(p) and not p.endswith(".svg")]
    return max(found, key=os.path.getsize, default="")


def set_windows_wallpaper(path: str) -> bool:
    if not WINDOWS or not os.path.isfile(path):
        return False
    import ctypes
    SPI_SETDESKWALLPAPER, SAVE_AND_NOTIFY = 20, 3
    return bool(ctypes.windll.user32.SystemParametersInfoW(SPI_SETDESKWALLPAPER, 0, os.path.abspath(path), SAVE_AND_NOTIFY))


def main(argv: list) -> int:
    for stream in (sys.stdout, sys.stderr):      # a piped Windows console is not UTF-8: names in any script must not crash
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    try:
        if len(argv) == 4 and argv[0] == "install" and argv[3].isdigit():
            install(argv[1], argv[2], int(argv[3]))
            return 0
        if len(argv) == 2 and argv[0] == "remove":
            return remove(argv[1])
        if argv == ["list"]:
            print(json.dumps(load(), indent=1))
            return 0
    except AddonError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
