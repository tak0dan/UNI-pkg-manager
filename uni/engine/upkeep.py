"""Looking after the system: packages nothing needs any more, the download cache, and settings
files a package update left beside yours. Listing is read-only; every change is returned as
commands for the caller to show and confirm."""

from __future__ import annotations

import os
import shutil

from .. import backends as unib
from ..backends import BackendError, Step
from .preview import parse_apt_simulation
from .rules import NAME

ORPHANS = ("pacman", "apt", "dnf", "zypper", "xbps")
CLEANABLE = (*ORPHANS, "flatpak", "brew")
LEFTOVERS = (".pacnew", ".pacsave", ".dpkg-dist", ".dpkg-new", ".ucf-dist", ".rpmnew", ".rpmsave", ".rpmorig")


def _list(source: str, argv: list[str], empty: tuple = ()) -> str:
    rc, out = unib.run(argv, 180)
    if rc in empty and not out.strip():
        return ""
    if rc:
        raise BackendError(source, f"'{' '.join(argv[:3])}' failed (exit {rc})")
    return out


def orphans(backend) -> list[str]:
    """Packages installed as a dependency that nothing needs now."""
    sid = backend.id
    if sid == "pacman":
        names = _list(sid, ["pacman", "-Qtdq"], empty=(1,)).split()
    elif sid == "apt":
        out = _list(sid, ["apt-get", "-s", "autoremove"])
        names = [c.name for c in parse_apt_simulation(out) if c.action == "remove"]
    elif sid == "dnf":
        names = _list(sid, ["dnf", "-q", "repoquery", "--unneeded", "--qf", "%{name}\n"]).split()
    elif sid == "zypper":
        out = _list(sid, ["zypper", "--non-interactive", "packages", "--unneeded"])
        rows = [[p.strip() for p in line.split("|")] for line in out.splitlines()]
        names = [r[2] for r in rows if len(r) >= 5 and r[0].startswith("i")]
    elif sid == "xbps":
        names = [unib.split_pkgver(line.split()[0])[0] for line in _list(sid, ["xbps-query", "-O"]).splitlines()
                 if line.strip()]
    else:
        raise BackendError(sid, "this source cannot list unneeded packages")
    return [n for n in dict.fromkeys(names) if NAME.fullmatch(n)]


def remove_orphans(backend, names: list[str], yes: bool = False) -> list[Step]:
    sid = backend.id
    if sid not in ORPHANS:
        raise BackendError(sid, "this source cannot remove unneeded packages")
    if not names:
        return []
    if any(not NAME.fullmatch(n) for n in names):
        raise ValueError("unexpected package name; nothing is removed")
    y = ["-y"] if yes else []
    argv = {
        "pacman": ["pacman", "-Rns", *(["--noconfirm"] if yes else []), "--", *names],
        "apt": ["apt", "autoremove", *y],
        "dnf": ["dnf", "autoremove", *y],
        "zypper": ["zypper", *(["--non-interactive"] if yes else []), "remove", "--clean-deps", "--", *names],
        "xbps": ["xbps-remove", "-o", *y],
    }[sid]
    return [Step(argv, True, interactive=not yes)]


def clean(backend, keep: int | None = None, yes: bool = False) -> list[Step]:
    """Commands that empty the download cache. `keep`: newest versions of each package to keep,
    which only pacman (through paccache) can do."""
    sid = backend.id
    if keep is not None and (sid != "pacman" or not shutil.which("paccache")):
        raise BackendError(sid, "keeping a number of versions needs pacman's paccache (package pacman-contrib)")
    if keep is not None and keep < 0:
        raise ValueError("--keep cannot be negative")
    y = ["-y"] if yes else []
    if sid == "pacman":
        if shutil.which("paccache"):
            return [Step(["paccache", "-r", f"-k{3 if keep is None else keep}"], True)]
        return [Step(["pacman", "-Sc", *(["--noconfirm"] if yes else [])], True, interactive=not yes)]
    if sid == "apt":
        return [Step(["apt-get", "clean"], True)]
    if sid == "dnf":
        return [Step(["dnf", "clean", "packages"], True)]
    if sid == "zypper":
        return [Step(["zypper", "clean"], True)]
    if sid == "xbps":
        return [Step(["xbps-remove", "-O", *y], True, interactive=not yes)]
    if sid == "flatpak":
        return [backend.step(["flatpak", "uninstall", "--unused", *y], backend.windows(), interactive=not yes)]
    if sid == "brew":
        return [Step(["brew", "cleanup"])]
    raise BackendError(sid, "uni does not clean this source's cache")


def leftovers(root: str = "/etc", since: float = 0.0) -> tuple[list[str], int]:
    """(settings files left by package updates, folders that could not be looked into).
    `since`: only files that appeared or changed after this time."""
    found, unread = [], []
    for folder, _dirs, names in os.walk(root, onerror=unread.append):
        for name in names:
            if name.endswith(LEFTOVERS) or ".new-" in name and root == "/etc" and shutil.which("xbps-install"):
                path = os.path.join(folder, name)
                try:
                    if os.lstat(path).st_ctime >= since:
                        found.append(path)
                except OSError:
                    continue
    return sorted(found), len(unread)
