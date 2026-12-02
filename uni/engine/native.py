"""The distribution's own repositories on Debian, Fedora and openSUSE bases: what they offer,
what is installed and what can be updated. (pacman has its own code in sources.py and backend.py.)

Parsing is kept apart from running, so it can be tested on any system.
"""

from __future__ import annotations

import os
import re
import subprocess
import xml.etree.ElementTree as ET

from .. import detect
from ..backends import parse_xbps_search, split_pkgver

LABELS = {"pacman": "Pacman", "apt": "APT", "dnf": "DNF", "zypper": "Zypper", "xbps": "XBPS", "pkg": "Termux"}
APT_LIKE = ("apt", "pkg")  # Termux's packages live in apt's databases


def run(argv: list, timeout: int = 90, ok: tuple = (0,)) -> str:
    """Output of a query, or "" when it failed."""
    try:
        proc = subprocess.run(argv, capture_output=True, text=True, errors="replace", timeout=timeout, env=detect.query_env(), check=False)
    except (OSError, subprocess.SubprocessError):
        return ""
    return proc.stdout if proc.returncode in ok else ""


# ------------------------------------------------------------------------------------------------ the catalogue
CATALOG_COMMANDS = {
    "apt": ["apt-cache", "dumpavail"],
    # dnf 4 adds its own newline and dnf 5 does not, so one is asked for and blank lines are skipped
    "dnf": ["dnf", "-q", "repoquery", "--available", "--latest-limit=1", "--qf",
            "%{name}\t%{version}-%{release}\t%{reponame}\t%{url}\t%{summary}\n"],
    "zypper": ["zypper", "--non-interactive", "--xmlout", "search", "--type", "package"],
    "xbps": ["xbps-query", "-R", "-s", ""],
    "pkg": ["apt-cache", "dumpavail"],
}
# files that change when the repository lists change
FINGERPRINT_GLOBS = {
    "apt": ("/var/lib/apt/lists/*Packages*",),
    "dnf": ("/var/cache/dnf/*/repodata/*primary*", "/var/cache/libdnf5/*/repodata/*primary*"),
    "zypper": ("/var/cache/zypp/solv/*/solv",),
    "xbps": ("/var/db/xbps/*/*-repodata",),
    "pkg": (detect.prefix().removesuffix("/usr") + "/usr/var/lib/apt/lists/*Packages*",),
}


def parse_catalog(kind: str, text: str) -> list:
    """[{name, version, desc, repo, url}], one per package name."""
    found: dict = {}

    def add(name, version="", desc="", repo="", url=""):
        if name and name not in found:
            found[name] = {"name": name, "version": version, "desc": desc, "repo": repo, "url": url}

    if kind == "xbps":
        for _, name, version, desc in parse_xbps_search(text):
            add(name, version, desc)
    elif kind in APT_LIKE:
        for block in text.split("\n\n"):
            f = dict(re.findall(r"^(Package|Version|Description|Description-en|Homepage|Section):[ \t]*(.*)$", block, re.M))
            add(f.get("Package"), f.get("Version", ""), f.get("Description") or f.get("Description-en", ""),
                f.get("Section", ""), f.get("Homepage", ""))
    elif kind == "dnf":
        for line in text.splitlines():
            parts = line.split("\t", 4)
            if len(parts) == 5:
                add(parts[0], parts[1], parts[4], parts[2], parts[3])
    elif kind == "zypper":
        try:
            root = ET.fromstring(text)
        except ET.ParseError:
            return []
        for s in root.iter("solvable"):
            if s.get("kind", "package") == "package":
                add(s.get("name"), s.get("edition", ""), s.get("summary", ""), s.get("repository", ""))
    return list(found.values())


# ------------------------------------------------------------------------------------------------ installed
def parse_dpkg(text: str) -> set:
    """From dpkg-query lines "name<TAB>ii ". Removed packages that left settings behind do not count."""
    out = set()
    for line in text.splitlines():
        name, _, status = line.partition("\t")
        if status.startswith("ii"):
            out.add(name.split(":")[0])
    return out


def parse_xbps_list(text: str) -> list:
    """(name, version, description) from `xbps-query -l`: "ii name-1.0_1  text"."""
    rows = []
    for line in text.splitlines():
        parts = line.split(None, 2)
        if len(parts) >= 2 and parts[0] == "ii":
            rows.append((*split_pkgver(parts[1]), parts[2].strip() if len(parts) > 2 else ""))
    return rows


def installed(kind: str, runner=run) -> set:
    if kind == "xbps":
        return {name for name, _, _ in parse_xbps_list(runner(["xbps-query", "-l"]))}
    if kind in APT_LIKE:
        return parse_dpkg(runner(["dpkg-query", "-W", "-f=${binary:Package}\t${db:Status-Abbrev}\n"]))
    return set(runner(["rpm", "-qa", "--qf", "%{NAME}\n"]).split())


def explicit(kind: str, runner=run) -> set:
    """Packages the user asked for. Where the manager does not say, everything installed."""
    if kind in APT_LIKE:
        chosen = {x.split(":")[0] for x in runner(["apt-mark", "showmanual"]).split()}
    elif kind == "dnf":
        chosen = set(runner(["dnf", "-q", "repoquery", "--userinstalled", "--qf", "%{name}\n"]).split())
    elif kind == "xbps":
        chosen = {split_pkgver(x)[0] for x in runner(["xbps-query", "-m"]).split()}
    else:
        chosen = set()
    return chosen or installed(kind, runner)


def infos(kind: str, runner=run) -> dict:
    """{name: (version, summary)} of everything installed."""
    if kind == "xbps":
        return {name: (version, desc) for name, version, desc in parse_xbps_list(runner(["xbps-query", "-l"]))}
    if kind in APT_LIKE:
        text = runner(["dpkg-query", "-W", "-f=${Package}\t${Version}\t${binary:Summary}\n"])
    else:
        text = runner(["rpm", "-qa", "--qf", "%{NAME}\t%{VERSION}-%{RELEASE}\t%{SUMMARY}\n"])
    out = {}
    for line in text.splitlines():
        parts = line.split("\t", 2)
        if len(parts) == 3:
            out[parts[0]] = (parts[1], parts[2])
    return out


def owners(kind: str, paths: list, runner=run) -> dict:
    """{package: first of these files it owns}, to find which packages are applications."""
    out: dict = {}
    if not paths:
        return out
    if kind == "xbps":
        # one query for every desktop file: "name-1.0_1: /path (regular file)"
        wanted = set(paths)
        for line in runner(["xbps-query", "-o", "*.desktop"]).splitlines():
            pkgver, sep, rest = line.partition(": ")
            path = rest.split(" -> ")[0].rsplit(" (", 1)[0]
            if sep and path in wanted:
                out.setdefault(split_pkgver(pkgver)[0], path)
        return out
    if kind in APT_LIKE:
        # dpkg-query exits 1 when any file belongs to no package, and still lists the others
        for line in runner(["dpkg-query", "-S", *paths], ok=(0, 1)).splitlines():
            names, sep, path = line.partition(": ")
            if sep and not names.startswith("diversion"):
                out.setdefault(names.split(",")[0].split(":")[0], path)
        return out
    for path in paths:
        name = runner(["rpm", "-qf", "--qf", "%{NAME}\n", path]).split()
        if name:
            out.setdefault(name[0], path)
    return out


# ------------------------------------------------------------------------------------------------ updates
def parse_updates(kind: str, text: str) -> list:
    """Lines of "name old -> new"."""
    out = []
    for line in text.splitlines():
        if kind == "xbps":
            parts = line.split()  # "name-2.0_1 update x86_64 repository ..."
            if len(parts) >= 2 and parts[1] == "update":
                out.append("{} -> {}".format(*split_pkgver(parts[0])))
        elif kind in APT_LIKE:
            m = re.match(r"^([^/\s]+)/\S+\s+(\S+)\s+\S+\s+\[upgradable from: ([^\]]+)\]", line)
            if m:
                out.append(f"{m[1]} {m[3]} -> {m[2]}")
        elif kind == "dnf":
            if line.startswith(("Obsoleting", "Obsoletes")):
                break
            m = re.match(r"^(\S+)\.(?:x86_64|aarch64|noarch|i[3-6]86|armv7hl|ppc64le|s390x)\s+(\S+)\s+\S+", line)
            if m:
                out.append(f"{m[1]} -> {m[2]}")
        elif kind == "zypper":
            parts = [p.strip() for p in line.split("|")]
            if len(parts) >= 5 and parts[0] == "v":
                out.append(f"{parts[2]} {parts[3]} -> {parts[4]}")
    return out


UPDATE_COMMANDS = {"apt": (["apt", "list", "--upgradable"], (0,)),
                   "dnf": (["dnf", "-q", "check-update"], (0, 100)),          # 100 means "there are updates"
                   "zypper": (["zypper", "--non-interactive", "list-updates"], (0,)),
                   "xbps": (["xbps-install", "-M", "-u", "-n"], (0,)),
                   "pkg": (["apt", "list", "--upgradable"], (0,))}


def updates(kind: str, runner=run) -> list:
    argv, ok = UPDATE_COMMANDS[kind]
    return parse_updates(kind, runner(argv, 180, ok))


def files(kind: str, name: str, runner=run) -> list:
    query = {"apt": ["dpkg-query", "-L"], "pkg": ["dpkg-query", "-L"], "xbps": ["xbps-query", "-f"]}.get(kind, ["rpm", "-ql"])
    return [line.split(" -> ")[0] for line in runner([*query, name]).splitlines()]


def is_application_file(path: str) -> bool:
    return path.startswith("/usr/share/applications/") and os.path.splitext(path)[1] == ".desktop"
