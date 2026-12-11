"""Package source adapters: upstream data providers for the catalogue.

Every adapter answers one question: "what does this source offer right now?" It returns
    (rows, validator)   fresh data, plus the validator to remember (ETag / repository fingerprint ...)
    (UNCHANGED, None)   the source says nothing changed: the catalogue keeps its snapshot, nothing is rebuilt
or raises SourceUnavailable. An unavailable source is *never* read as an empty one: the refresh engine keeps that source's
last good snapshot and records the failure.
"""
from __future__ import annotations

import glob
import gzip
import io
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
import zipfile

from . import native, system
from .identity import normalize

UNCHANGED = "unchanged"
PARSER_VERSION = 3          # bump when row parsing changes: forces one full re-fetch of every source

AUR_DUMP = "https://aur.archlinux.org/packages-meta-v1.json.gz"
FLATHUB_APPSTREAM = "https://dl.flathub.org/repo/appstream/x86_64/appstream.xml.gz"
APPIMAGE_FEED = "https://appimage.github.io/feed.json"
APPIMAGE_DB = "https://appimage.github.io/database/"
FLATHUB_ICON = "https://dl.flathub.org/repo/appstream/x86_64/icons/128x128/{}.png"
XML_LANG = "{http://www.w3.org/XML/1998/namespace}lang"


class SourceUnavailable(Exception):
    pass


def offline() -> bool:
    return os.environ.get("SUNSHINE_STORE_OFFLINE") == "1"


def row(source, name, version="", desc="", repo="", app_id="", votes=0, pop=0.0, url="", maintainer="", ood=0, icon="", cats="",
        is_app=0, title="", key=None):
    """One catalogue record, in catalogue.COLS order."""
    return (source, name, name.lower(), key if key is not None else normalize(name), title, version, desc, repo, app_id,
            votes, pop, url, maintainer, ood, icon, cats, is_app)


def _http(url: str, validator: str | None, force: bool) -> tuple:
    """Conditional GET. Returns (bytes | None when unchanged, new validator JSON)."""
    if offline():
        raise SourceUnavailable("offline")
    req = urllib.request.Request(url, headers={"User-Agent": "sunshine-store-indexer"})
    old = {}
    if validator and not force:
        try:
            old = json.loads(validator)
        except ValueError:
            old = {}
    if old.get("etag"):
        req.add_header("If-None-Match", old["etag"])
    if old.get("lm"):
        req.add_header("If-Modified-Since", old["lm"])
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            data = r.read()
            return data, json.dumps({"etag": r.headers.get("ETag"), "lm": r.headers.get("Last-Modified")})
    except urllib.error.HTTPError as e:
        if e.code == 304:
            return None, validator
        raise SourceUnavailable(f"HTTP {e.code}")
    except (urllib.error.URLError, OSError, TimeoutError) as e:
        raise SourceUnavailable(str(getattr(e, "reason", e)))


class Source:
    name = ""
    label = ""
    min_rows = 100                  # a snapshot smaller than this is treated as a failed fetch, not as an empty source
    min_interval = 0                # seconds between checks (the cheap ones check on every refresh)

    def fetch(self, validator: str | None, force: bool = False):
        raise NotImplementedError


# ------------------------------------------------------------------------------------------------ pacman
class Pacman(Source):
    name, label, min_rows = "pacman", "Reading repositories…", 100

    def _fingerprint(self) -> str:
        files = sorted(glob.glob("/var/lib/pacman/sync/*.db") + glob.glob("/usr/share/swcatalog/xml/*.xml.gz")
                       + glob.glob("/var/lib/swcatalog/xml/*.xml.gz"))
        parts = []
        for f in files:
            try:
                st = os.stat(f)
                parts.append(f"{f}:{st.st_mtime_ns}:{st.st_size}")
            except OSError:
                pass
        return "|".join(parts)

    def fetch(self, validator, force=False):
        fp = self._fingerprint()
        if not fp:
            raise SourceUnavailable("no pacman databases found")
        if validator == fp and not force:
            return UNCHANGED, None
        try:
            out = subprocess.run(["pacman", "-Si"], capture_output=True, text=True, timeout=120,
                                 env={"LC_ALL": "C", "PATH": "/usr/bin:/bin"}).stdout
        except (OSError, subprocess.SubprocessError) as e:
            raise SourceUnavailable(str(e))
        apps = _appstream_apps()
        rows = []
        for block in out.split("\n\n"):
            f = dict(re.findall(r"^(Repository|Name|Version|Description|URL)\s*:\s*(.*)$", block, re.M))
            if "Name" not in f:
                continue
            a = apps.get(f["Name"]) or {}
            rows.append(row("pacman", f["Name"], f.get("Version", ""), a.get("summary") or f.get("Description", ""), f.get("Repository", ""),
                            url=f.get("URL", ""), icon=a.get("icon", ""), cats=a.get("cats", ""), is_app=1 if a else 0,
                            title=a.get("title", "")))
        return rows, fp


def _appstream_apps() -> dict:
    """{pkgname: dict(title, summary, icon, cats)} from the distro AppStream catalogs."""
    apps = {}
    for path in glob.glob("/usr/share/swcatalog/xml/*.xml.gz") + glob.glob("/var/lib/swcatalog/xml/*.xml.gz"):
        try:
            with gzip.open(path, "rb") as f:
                root = ET.parse(f).getroot()
        except (OSError, ET.ParseError):
            continue
        origin = root.get("origin", "")
        for c in root.iter("component"):
            if c.get("type") not in ("desktop-application", "console-application", "web-application"):
                continue
            pkg = (c.findtext("pkgname") or "").strip()
            if not pkg:
                continue
            title = summary = ""
            for n in c.findall("name"):
                if not n.get(XML_LANG):
                    title = (n.text or "").strip()
            for n in c.findall("summary"):
                if not n.get(XML_LANG):
                    summary = (n.text or "").strip()
            icon = ""
            for i in c.findall("icon"):
                if i.get("type") == "cached" and i.text:
                    for size in ("128x128", "64x64"):
                        p = f"/usr/share/swcatalog/icons/{origin}/{size}/{i.text.strip()}"
                        if os.path.exists(p):
                            icon = p
                            break
                elif i.get("type") == "stock" and i.text and not icon:
                    icon = i.text.strip()
            cats = ",".join(x.text.strip() for x in c.findall("categories/category") if x.text)
            apps.setdefault(pkg, {"title": title, "summary": summary, "icon": icon, "cats": cats})
    return apps


# ------------------------------------------------------------------------------------------------ apt, dnf, zypper
class Native(Source):
    """The distribution's own repositories on a Debian, Fedora or openSUSE base."""
    min_rows = 100

    def __init__(self, kind: str):
        self.name, self.label = kind, f"Reading the {native.LABELS[kind]} repositories…"

    def _fingerprint(self) -> str:
        parts = []
        for pattern in native.FINGERPRINT_GLOBS[self.name]:
            for path in sorted(glob.glob(pattern)):
                try:
                    st = os.stat(path)
                    parts.append(f"{path}:{st.st_mtime_ns}:{st.st_size}")
                except OSError:
                    pass
        return "|".join(parts)

    def fetch(self, validator, force=False):
        fp = self._fingerprint()
        if fp and validator == fp and not force:
            return UNCHANGED, None
        found = native.parse_catalog(self.name, native.run(native.CATALOG_COMMANDS[self.name], 300))
        if not found:
            raise SourceUnavailable(f"{self.name} returned no packages (refresh the package lists first)")
        apps = _appstream_apps()
        rows = []
        for p in found:
            a = apps.get(p["name"]) or {}
            rows.append(row(self.name, p["name"], p["version"], a.get("summary") or p["desc"], p["repo"], url=p["url"],
                            icon=a.get("icon", ""), cats=a.get("cats", ""), is_app=1 if a else 0, title=a.get("title", "")))
        return rows, fp


# ------------------------------------------------------------------------------------------------ AUR
class Aur(Source):
    name, label, min_rows, min_interval = "aur", "Updating the AUR…", 1000, 3600

    def fetch(self, validator, force=False):
        data, new = _http(AUR_DUMP, validator, force)
        if data is None:
            return UNCHANGED, None
        try:
            items = json.loads(gzip.decompress(data))
        except (OSError, ValueError) as e:
            raise SourceUnavailable(f"bad AUR data: {e}")
        rows = [row("aur", r["Name"], r.get("Version", ""), r.get("Description") or "", votes=r.get("NumVotes", 0),
                    pop=r.get("Popularity", 0.0), url=r.get("URL") or "", maintainer=r.get("Maintainer") or "",
                    ood=1 if r.get("OutOfDate") else 0) for r in items if r.get("Name")]
        return rows, new


# ------------------------------------------------------------------------------------------------ Flathub
class Flathub(Source):
    name, label, min_rows, min_interval = "flatpak", "Updating Flathub…", 200, 6 * 3600

    def fetch(self, validator, force=False):
        data, new = _http(FLATHUB_APPSTREAM, validator, force)
        if data is None:
            return UNCHANGED, None
        try:
            root = ET.parse(io.BytesIO(gzip.decompress(data))).getroot()
        except (OSError, ET.ParseError) as e:
            raise SourceUnavailable(f"bad Flathub data: {e}")
        rows = []
        for c in root.iter("component"):
            if c.get("type") not in ("desktop-application", "desktop", None):
                continue
            cid = (c.findtext("id") or "").strip()
            if not cid or "." not in cid:
                continue
            cid = re.sub(r"\.desktop$", "", cid)
            title = summary = ""
            for n in c.findall("name"):
                if not n.get(XML_LANG):
                    title = (n.text or "").strip()
            for n in c.findall("summary"):
                if not n.get(XML_LANG):
                    summary = (n.text or "").strip()
            cats = ",".join(x.text.strip() for x in c.findall("categories/category") if x.text)
            rows.append(row("flatpak", title or cid.rsplit(".", 1)[-1], desc=summary, repo="flathub", app_id=cid,
                            icon=FLATHUB_ICON.format(cid), cats=cats, is_app=1, title=title, key=normalize(cid)))
        return rows, new


# ------------------------------------------------------------------------------------------------ AppImage
class AppImage(Source):
    name, label, min_rows, min_interval = "appimage", "Updating AppImages…", 100, 24 * 3600

    def fetch(self, validator, force=False):
        data, new = _http(APPIMAGE_FEED, validator, force)
        if data is None:
            return UNCHANGED, None
        try:
            items = json.loads(data).get("items", [])
        except ValueError as e:
            raise SourceUnavailable(f"bad AppImage feed: {e}")
        rows = []
        for it in items:
            try:
                gh = next((l["url"] for l in (it.get("links") or []) if l.get("type") == "GitHub"), "")
                nm = (it.get("name") or "").replace("_", " ").strip()
                if not gh or not nm:
                    continue
                icons = it.get("icons") or []
                author = ((it.get("authors") or [{}])[0] or {}).get("name") or ""
                cats = ",".join(str(c) for c in (it.get("categories") or []) if c)
                rows.append(row("appimage", nm, desc=it.get("description") or "", repo="appimage.github.io", app_id=gh,
                                url="https://github.com/" + gh, maintainer=str(author), icon=(APPIMAGE_DB + icons[0]) if icons else "",
                                cats=cats, is_app=1, title=nm))
            except (TypeError, AttributeError, KeyError, IndexError):
                continue
        return rows, new


# ------------------------------------------------------------------------------------------------ winget (Windows)
WINGET_INDEX = "https://cdn.winget.microsoft.com/cache/source2.msix"
_WINGET_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]*$")


_LOCALE = re.compile(r"^[a-z]{2,3}(-[A-Za-z]{2,8})?$")


def categories_for_tags(tags: set) -> str:
    """winget has free-form tags; translate them into the freedesktop names the category pages use."""
    from . import categories

    found = []
    for top in categories.CATEGORIES:
        subs = [s for s in top.subs if s.cats and tags.intersection(s.tags)]
        if subs or tags.intersection(top.tags):
            found += [top.cats[0]] if top.cats else []
            found += [s.cats[0] for s in subs]
    return ",".join(dict.fromkeys(found))


def parse_winget_index(path: str, icons: dict) -> list:
    """Rows from the index database inside winget's published source package."""
    db = sqlite3.connect(path)
    try:
        tags: dict = {}
        for package, tag in db.execute("SELECT m.package, t.tag FROM tags2_map m JOIN tags2 t ON t.rowid = m.tag"):
            tags.setdefault(package, []).append(tag)
        packages = [r for r in db.execute("SELECT rowid, id, name, moniker, latest_version FROM packages")
                    if r[1] and _WINGET_ID.match(r[1])]
        ids = {r[1] for r in packages}
        # A moniker ("firefox") is shared by editions of one program: the shortest id is the program itself.
        holder: dict = {}
        for _rowid, pid, _name, moniker, _version in packages:
            if moniker and (moniker not in holder or (len(pid), pid) < (len(holder[moniker]), holder[moniker])):
                holder[moniker] = pid
        rows = []
        for rowid, pid, name, moniker, version in packages:
            mine = {t.lower() for t in tags.get(rowid, [])}
            words = [t for t in sorted(mine) if t.isascii()][:5]
            publisher = pid.split(".")[0]
            named = normalize(name or pid)
            canonical = bool(moniker) and holder.get(moniker) == pid
            key = normalize(moniker) if canonical else named
            # "Mozilla.Firefox.af" is a translation of "Mozilla.Firefox": found by search, not shown in categories.
            base, _, tail = pid.rpartition(".")
            translation = base in ids and bool(_LOCALE.match(tail)) and "(" in (name or "")
            rows.append(row("winget", pid, version or "", " · ".join([f"by {publisher}", ", ".join(words)]).strip(" ·"),
                            repo="winget", maintainer=publisher, icon=icons.get(key) or icons.get(named, ""),
                            cats="" if translation else categories_for_tags(mine),
                            is_app=0 if translation else 1, title=name or pid, key=key))
        return rows
    finally:
        db.close()


class Winget(Source):
    """winget publishes its whole index as a small signed package holding an SQLite database."""
    name, label, min_rows, min_interval = "winget", "Reading the winget index…", 1000, 12 * 3600

    def _flathub_icons(self) -> dict:
        """winget has almost no icons. Flathub publishes icons for many of the same programs."""
        try:
            rows, _ = Flathub().fetch(None, True)
        except Exception:                                   # icons are optional: never fail the catalogue
            return {}
        return {r[3]: r[14] for r in rows if r[14]}

    def fetch(self, validator, force=False):
        data, new = _http(WINGET_INDEX, validator, force)
        if data is None:
            return UNCHANGED, None
        with tempfile.TemporaryDirectory() as tmp:
            try:
                with zipfile.ZipFile(io.BytesIO(data)) as package:
                    blob = package.read("Public/index.db")
                path = os.path.join(tmp, "index.db")
                with open(path, "wb") as f:
                    f.write(blob)
                rows = parse_winget_index(path, self._flathub_icons())
            except (zipfile.BadZipFile, KeyError, sqlite3.Error, OSError) as e:
                raise SourceUnavailable(f"bad winget index: {e}")
        return rows, new


def default_sources() -> list:
    if sys.platform == "win32":
        # Flathub is only worth indexing when Flatpak was enabled in WSL (`sunstore enable flatpak`).
        from .. import backends as unib

        return [Winget(), Flathub()] if unib.FlatpakBackend().available() else [Winget()]
    base = system.native()
    available = set(system.available_sources())
    found = [Pacman() if name == "pacman" else Native(name)
             for name in system.NATIVE_SOURCES if name in available]
    if "aur" in available:
        found.append(Aur())
    if "winget" in available:
        found.append(Winget())
    if base == "pkg":                                    # Termux databases are available; other native managers are not
        return found
    # Flathub is indexed even before Flatpak is installed on Arch, as before; elsewhere only when it is there.
    if base == "pacman" or "flatpak" in available:
        found.append(Flathub())
    if "appimage" in available:
        found.append(AppImage())
    return found
