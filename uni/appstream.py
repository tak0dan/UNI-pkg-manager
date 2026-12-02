"""Local AppStream metadata: which application ids belong to which distro packages.

Two kinds of catalogue are read, both from this machine and both offline:

- the distribution's own catalogue (Arch `archlinux-appstream-data`, Debian/Ubuntu DEP-11 YAML,
  Fedora `appstream-data`, openSUSE): each application component names the distro *package* that
  ships it (`pkgname`);
- Flathub's catalogue, which flatpak keeps for the `flathub` remote. Other remotes are not read.

The link is made only when both sides publish the same component id (letter case and a legacy
`.desktop` suffix aside). The distribution wrote its side from the files inside its own package, so
an id nobody but the impostor uses (org.evil.firefox) links to nothing.

Parsing Flathub takes seconds, so the few fields that are needed are cached in uni's cache folder
until a catalogue file changes. A missing or broken catalogue only means less evidence.
"""

from __future__ import annotations

import gzip
import json
import lzma
import os
import re
import xml.etree.ElementTree as ET
from pathlib import Path

APP_TYPES = frozenset({"desktop-application", "desktop", "console-application"})
DISTRO_DIRS = tuple(f"{base}/{kind}" for base in ("usr/share/swcatalog", "var/lib/swcatalog", "var/cache/swcatalog")
                    for kind in ("xml", "yaml")) + tuple(
    f"{base}/{kind}" for base in ("usr/share/app-info", "var/lib/app-info", "var/cache/app-info")
    for kind in ("xmls", "yaml"))
CACHE_VERSION = 2


def id_keys(component_id: str) -> set[str]:
    """The forms under which two catalogues may spell the same id."""
    key = component_id.strip().casefold()
    keys = {key} if key.count(".") >= 2 else set()
    if key.endswith(".desktop") and key[:-8].count(".") >= 2:
        keys.add(key[:-8])
    return keys


def _open(path: Path):
    if path.suffix == ".gz":
        return gzip.open(path, "rb")
    if path.suffix == ".xz":
        return lzma.open(path, "rb")
    return open(path, "rb")


def parse_xml(stream, flathub: bool = False):
    """Yield (id, pkgname, homepage) for every application component. For Flathub the second
    field is the application id from the bundle ref: it is what flatpak installs, while the
    component id may still carry a legacy `.desktop` suffix."""
    root = None
    for event, elem in ET.iterparse(stream, events=("start", "end")):
        if root is None:
            root = elem
            continue
        if event != "end" or elem.tag != "component":
            continue
        if elem.get("type") in APP_TYPES:
            ident = (elem.findtext("id") or "").strip()
            homepage = next((u.text or "" for u in elem.findall("url") if u.get("type") == "homepage"), "")
            second = (elem.findtext("pkgname") or "").strip()
            if flathub:
                bundle = (elem.findtext("bundle") or "").strip().split("/")
                second = bundle[1] if len(bundle) == 4 and bundle[0] == "app" else ""
            if ident:
                yield ident, second, homepage.strip()
        root.clear()


def parse_dep11(lines):
    """The same from DEP-11 YAML. Only three flat fields and Url.homepage are needed, so no YAML library."""
    doc: dict[str, str] = {}
    section = ""

    def finish():
        if doc.get("Type") in APP_TYPES and doc.get("ID"):
            return doc["ID"], doc.get("Package", ""), doc.get("homepage", "")
        return None

    for line in lines:
        line = line.rstrip("\n")
        if line == "---":
            found = finish()
            if found:
                yield found
            doc, section = {}, ""
            continue
        top = re.match(r"^([A-Za-z-]+):\s*(.*)$", line)
        if top:
            section = top.group(1)
            if section in ("Type", "ID", "Package") and top.group(2):
                doc[section] = top.group(2).strip().strip("'\"")
        elif section == "Url":
            url = re.match(r"^\s+homepage:\s*(\S+)", line)
            if url:
                doc["homepage"] = url.group(1).strip("'\"")
    found = finish()
    if found:
        yield found


def read_catalogue(path: Path, flathub: bool = False):
    with _open(path) as stream:
        if ".yml" in path.name or ".yaml" in path.name:
            yield from parse_dep11(line.decode("utf-8", "replace") for line in stream)
        else:
            yield from parse_xml(stream, flathub)


def find_distro_files(root: Path) -> list[Path]:
    found: dict[Path, Path] = {}
    for rel in DISTRO_DIRS:
        folder = root / rel
        if not folder.is_dir():
            continue
        for path in sorted(folder.iterdir()):
            if re.search(r"\.(xml|yml|yaml)(\.gz|\.xz)?$", path.name) and "flatpak" not in path.name:
                found.setdefault(path.resolve(), path)
    return list(found.values())


def find_flathub_files(root: Path, home: Path) -> list[Path]:
    for base in (home / ".local/share/flatpak", root / "var/lib/flatpak"):
        for arch in sorted((base / "appstream/flathub").glob("*")):
            for name in ("active/appstream.xml.gz", "active/appstream.xml"):
                if (arch / name).is_file():
                    return [arch / name]
    return []


class AppStream:
    """`distro` rows describe the host's native packages; `flathub` rows describe Flathub apps."""

    def __init__(self, distro: list = (), flathub: list = ()):
        self.packages: dict[str, set[str]] = {}  # package -> component ids
        self.by_key: dict[str, set[str]] = {}  # id key -> packages
        self.package_home: dict[str, str] = {}
        self.flathub: dict[str, str] = {}  # app id -> homepage
        self.flathub_keys: dict[str, set[str]] = {}
        self.warnings: list[str] = []
        for ident, package, homepage in distro:
            if not package:
                continue
            self.packages.setdefault(package, set()).add(ident)
            if homepage:
                self.package_home.setdefault(package, homepage)
            for key in id_keys(ident):
                self.by_key.setdefault(key, set()).add(package)
        for ident, app, homepage in flathub:
            app = app or ident
            self.flathub[app] = homepage
            for key in id_keys(ident) | id_keys(app):
                self.flathub_keys.setdefault(key, set()).add(app)

    def packages_for(self, app_id: str) -> list[str]:
        """Distro packages that ship a component with this id."""
        return sorted({p for key in id_keys(app_id) for p in self.by_key.get(key, ())})

    def apps_for(self, package: str) -> list[str]:
        """Flathub application ids that the distro package's own components also carry."""
        return sorted({a for ident in self.packages.get(package, ()) for key in id_keys(ident)
                       for a in self.flathub_keys.get(key, ())})

    def __bool__(self) -> bool:
        return bool(self.packages or self.flathub)


class LazyAppStream:
    """Loads on first use, so commands that need no evidence stay fast."""

    def __init__(self, cache: Path | None, root: Path | None = None, home: Path | None = None):
        self.cache = cache
        self.root = root or Path(os.environ.get("UNI_APPSTREAM_ROOT") or "/")
        self.home = home or Path.home()
        self._loaded: AppStream | None = None

    def load(self) -> AppStream:
        if self._loaded is None:
            self._loaded = self._load()
        return self._loaded

    def _load(self) -> AppStream:
        groups = {"distro": find_distro_files(self.root), "flathub": find_flathub_files(self.root, self.home)}
        try:
            signature = [[str(p), p.stat().st_mtime, p.stat().st_size] for g in groups.values() for p in g]
        except OSError:
            signature = []
        path = self.cache / "appstream.json" if self.cache else None
        if path is not None:
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                if data["version"] == CACHE_VERSION and data["signature"] == signature:
                    return AppStream(data["distro"], data["flathub"])
            except (OSError, ValueError, KeyError, TypeError):
                pass
        rows: dict[str, list] = {"distro": [], "flathub": []}
        warnings = []
        for group, files in groups.items():
            for file in files:
                try:
                    rows[group].extend(read_catalogue(file, flathub=group == "flathub"))
                except (OSError, EOFError, ET.ParseError, lzma.LZMAError, ValueError) as exc:
                    warnings.append(f"AppStream catalogue {file} could not be read: {exc}")
        if path is not None and signature and not warnings:
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                tmp = path.with_name(path.name + ".tmp")
                tmp.write_text(json.dumps({"version": CACHE_VERSION, "signature": signature, **rows}), encoding="utf-8")
                os.replace(tmp, path)
            except OSError:
                pass
        loaded = AppStream(rows["distro"], rows["flathub"])
        loaded.warnings = warnings
        return loaded
