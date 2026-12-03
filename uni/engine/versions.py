"""Other versions of a package: list them, go back to one, or install the same one again.
A source that cannot do it says why; nothing is guessed."""

from __future__ import annotations

import json
import os
import re

from .. import backends as unib
from ..backends import BackendError, Step
from .rules import NAME, VERSION

PACMAN_CACHE = "/var/cache/pacman/pkg/"
LISTABLE = ("pacman", "apt", "dnf", "zypper", "winget", "msstore", "choco", "npm", "pnpm")
REINSTALLABLE = ("pacman", "apt", "dnf", "zypper", "xbps", "flatpak", "pkg", "winget", "msstore", "choco")


def _check(name: str, version: str | None = None) -> None:
    if not NAME.fullmatch(name):
        raise ValueError(f"not a package name: {name!r}")
    if version is not None and not VERSION.fullmatch(version):
        raise ValueError(f"not a version: {version!r}")


def pacman_cache(name: str) -> dict[str, str]:
    """version -> package file, from pacman's own cache."""
    rc, out = unib.run(["pacman-conf", "CacheDir"])
    found = {}
    for folder in (out.split() if rc == 0 and out.strip() else [PACMAN_CACHE]):
        try:
            entries = os.listdir(folder)
        except OSError:
            continue
        for entry in entries:
            parts = entry.rsplit("-", 3)
            if len(parts) == 4 and parts[0] == name and ".pkg.tar" in parts[3] and not entry.endswith((".sig", ".part")):
                found[f"{parts[1]}-{parts[2]}"] = os.path.join(folder, entry)
    return found


def _ask(source: str, argv: list[str]) -> str:
    rc, out = unib.run(argv, 120)
    if rc:
        raise BackendError(source, f"'{' '.join(argv[:3])}' failed (exit {rc})")
    return out


def available(backend, name: str) -> list[str]:
    """The versions this source can install now."""
    _check(name)
    sid = backend.id
    if sid == "pacman":
        found = list(pacman_cache(name))  # shortcut: cache only; add the Arch archive if users need older ones
    elif sid == "apt":
        rows = [line.split("|") for line in _ask(sid, ["apt-cache", "madison", name]).splitlines()]
        found = [r[1].strip() for r in rows if len(r) >= 3 and r[0].strip() == name]
    elif sid == "dnf":
        found = _ask(sid, ["dnf", "-q", "repoquery", "--showduplicates", "--qf", "%{version}-%{release}\n", name]).split()
    elif sid == "zypper":
        out = _ask(sid, ["zypper", "--non-interactive", "search", "--details", "--match-exact", name])
        rows = [[p.strip() for p in line.split("|")] for line in out.splitlines()]
        found = [r[3] for r in rows if len(r) >= 4 and r[1] == name and r[2] == "package"]
    elif sid in ("winget", "msstore"):
        out = _ask(sid, ["winget", "show", "--id", name, "--exact", "--versions", "--source", sid])
        lines = [line.strip() for line in out.splitlines()]
        rule = next((i for i, line in enumerate(lines) if line and set(line) == {"-"}), None)
        found = [] if rule is None else [line for line in lines[rule + 1:] if line]
    elif sid == "choco":
        out = _ask(sid, ["choco", "search", name, "--exact", "--all-versions", "-r"])
        found = [line.split("|")[1] for line in out.splitlines() if line.lower().startswith(name.lower() + "|")]
    elif sid in ("npm", "pnpm"):
        try:
            data = json.loads(_ask(sid, ["npm", "view", "--json", "--", name, "versions"]))
        except ValueError as exc:
            raise BackendError(sid, f"cannot read the version list ({exc})") from exc
        found = list(reversed(data if isinstance(data, list) else [data]))
    else:
        raise BackendError(sid, "this source cannot list other versions")
    return [v for v in dict.fromkeys(found) if isinstance(v, str) and VERSION.fullmatch(v)]


def install_version(backend, name: str, version: str, yes: bool = False) -> list[Step]:
    """Steps that put exactly this version in place, older ones included."""
    _check(name, version)
    sid = backend.id
    if sid not in (*LISTABLE, "pip"):
        raise BackendError(sid, "this source cannot install a chosen version")
    if sid == "pip":
        return backend.install([unib.Candidate(sid, name, pin=version)], yes)
    if version not in available(backend, name):
        raise BackendError(sid, f"version {version} of {name} is not available")
    y = ["-y"] if yes else []
    if sid == "pacman":
        # a local file from pacman's own cache; its signature checking stays as configured
        return [Step(["pacman", "-U", *(["--noconfirm"] if yes else []), "--", pacman_cache(name)[version]], True)]
    if sid == "apt":
        return [Step(["apt", "install", "--allow-downgrades", *y, "--", f"{name}={version}"], True, interactive=not yes)]
    if sid == "dnf":
        have = unib.run(["rpm", "-q", "--qf", "%{VERSION}-%{RELEASE}", "--", name])[1].strip()
        older = unib.run(["rpmdev-vercmp", version, have])[0] == 12  # optional tool; install works for newer
        return [Step(["dnf", "downgrade" if older or not have else "install", *y, f"{name}-{version}"], True,
                     interactive=not yes)]
    if sid == "zypper":
        return [Step(["zypper", *(["--non-interactive"] if yes else []), "install", "--oldpackage", "--",
                      f"{name}={version}"], True, interactive=not yes)]
    if sid in ("winget", "msstore"):
        return [Step(["winget", "install", "--id", name, "--exact", "--source", sid, "--version", version, "--force"])]
    if sid == "choco":
        return [Step(["choco", "install", name, "--version", version, "--allow-downgrade", *y], interactive=not yes)]
    return backend.install([unib.Candidate(sid, name, pin=version)], yes)


def reinstall(backend, name: str, yes: bool = False) -> list[Step]:
    _check(name)
    sid = backend.id
    if sid not in REINSTALLABLE:
        raise BackendError(sid, "this source cannot reinstall a package in place")
    if not backend.installed(name):
        raise BackendError(sid, f"{name} is not installed")
    y = ["-y"] if yes else []
    quiet = ["--non-interactive"] if yes else []
    argv = {
        "pacman": ["pacman", "-S", *(["--noconfirm"] if yes else []), "--", name],
        "apt": ["apt", "install", "--reinstall", *y, "--", name],
        "pkg": ["pkg", "reinstall", *y, name],
        "dnf": ["dnf", "reinstall", *y, name],
        "zypper": ["zypper", *quiet, "install", "--force", "--", name],
        "xbps": ["xbps-install", "-f", *y, name],
        "flatpak": ["flatpak", "install", "--reinstall", *y, name],
        "winget": ["winget", "install", "--id", name, "--exact", "--source", "winget", "--force"],
        "msstore": ["winget", "install", "--id", name, "--exact", "--source", "msstore", "--force"],
        "choco": ["choco", "install", name, "--force", *y],
    }[sid]
    if sid == "flatpak":
        # flatpak needs the remote the app came from
        rc, out = unib.run(backend.cmd(["flatpak", "info", "--show-origin", name]))
        if rc or not re.fullmatch(r"[A-Za-z0-9][\w.-]*", out.strip()):
            raise BackendError(sid, f"cannot tell which remote {name} came from")
        argv.insert(-1, out.strip())
        return [backend.step(argv, backend.windows(), interactive=not yes)]
    return [Step(argv, backend.needs_root, interactive=not yes)]
