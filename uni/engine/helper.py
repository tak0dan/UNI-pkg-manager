#!/usr/bin/python3 -I
"""The only part of UNI that runs as root. Started through pkexec.

It takes one JSON argument naming package operations and runs them with the system's native manager
(pacman, apt, dnf, zypper or xbps, decided here from /etc/os-release and never by the caller) and snap.
Because polkit may keep the user's authorisation for a few minutes (auth_admin_keep), this
program accepts as little as possible: fixed operations, plain package names, absolute paths
to the tools, no files, no addresses, no extra options.

    sunstore-helper '{"remove": ["a"], "install": ["b", "c"], "upgrade": true,
                      "snap_install": [], "snap_remove": []}'
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys

PACMAN = "/usr/bin/pacman"
APT = "/usr/bin/apt-get"
DNF = "/usr/bin/dnf"
ZYPPER = "/usr/bin/zypper"
XBPS_INSTALL = "/usr/bin/xbps-install"
XBPS_REMOVE = "/usr/bin/xbps-remove"
OS_RELEASE = "/etc/os-release"
BASES = (("pacman", ("arch",)), ("apt", ("debian", "ubuntu")), ("dnf", ("fedora", "rhel", "centos")),
         ("zypper", ("suse", "sles", "opensuse")),
         ("xbps", ("void",)))
SNAP = "/usr/bin/snap"
NAME = re.compile(r"[a-zA-Z0-9@_+][a-zA-Z0-9@._+-]{0,127}")
LISTS = ("remove", "install", "snap_remove", "snap_install")
MAX_NAMES = 300
ENV = {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "LANG": "C.UTF-8", "TERM": "xterm-256color", "DEBIAN_FRONTEND": "noninteractive"}
# apt must treat names as names (never as patterns) and keep the user's changed settings files
APT_OPTIONS = ["-y", "-o", "APT::Cmd::Pattern-Only=true", "-o", "Dpkg::Options::=--force-confdef",
               "-o", "Dpkg::Options::=--force-confold"]


def system() -> tuple:
    """(native manager, is rolling openSUSE)."""
    values = {}
    try:
        with open(OS_RELEASE, encoding="utf-8") as fh:
            for line in fh:
                key, sep, value = line.strip().partition("=")
                if sep:
                    values[key] = value.strip("\"'")
    except OSError:
        pass
    ids = [values.get("ID", ""), *values.get("ID_LIKE", "").split()]
    for ident in ids:
        for manager, bases in BASES:
            if ident in bases or (manager == "zypper" and ident.startswith("opensuse")):
                return manager, values.get("ID", "") in ("opensuse-tumbleweed", "opensuse-slowroll")
    raise ValueError("this system has no package manager the helper knows")


def native_commands(base: tuple, remove: list, upgrade: bool, install: list, overwrite: list | None = None) -> list:
    manager, rolling = base
    out = []
    over = [a for path in (overwrite or []) for a in ("--overwrite", path)] if base[0] == "pacman" else []
    if manager == "pacman":
        if remove:
            out.append([PACMAN, "-Rns", "--noconfirm", "--", *remove])
        if upgrade:
            out.append([PACMAN, "-Syu", "--noconfirm", *over])
        if install:
            out.append([PACMAN, "-S", "--noconfirm", "--needed", *over, "--", *install])
    elif manager == "apt":
        if remove:
            out.append([APT, "remove", *APT_OPTIONS, "--", *remove])
        if upgrade:
            out += [[APT, "update"], [APT, "upgrade", "--with-new-pkgs", *APT_OPTIONS]]
        if install:
            out.append([APT, "install", *APT_OPTIONS, "--", *install])
    elif manager == "dnf":
        if remove:
            out.append([DNF, "remove", "-y", "--", *remove])
        if upgrade:
            out.append([DNF, "upgrade", "--refresh", "-y"])
        if install:
            out.append([DNF, "install", "-y", "--", *install])
    elif manager == "xbps":
        if remove:
            out.append([XBPS_REMOVE, "-y", "--", *remove])
        if upgrade:  # xbps has to be current before it upgrades anything else
            out += [[XBPS_INSTALL, "-S", "-u", "-y", "xbps"], [XBPS_INSTALL, "-S", "-u", "-y"]]
        if install:
            out.append([XBPS_INSTALL, "-S", "-y", "--", *install])
    else:
        quiet = [ZYPPER, "--non-interactive"]
        if remove:
            out.append([*quiet, "remove", "--", *remove])
        if upgrade:
            out += [[*quiet, "refresh"], [*quiet, "dist-upgrade" if rolling else "update"]]
        if install:
            out.append([*quiet, "install", "--", *install])
    return out


def _owned(path: str) -> bool:
    """Some installed package owns this file (pacman -Qo)."""
    try:
        return subprocess.run([PACMAN, "-Qqo", "--", path], env=ENV, stdin=subprocess.DEVNULL, capture_output=True,
                              check=False).returncode == 0
    except OSError:
        return False


def commands(request: str, base: tuple | None = None) -> list:
    """The argv lists for a request, or ValueError. Nothing runs unless the whole request is valid."""
    data = json.loads(request)
    if not isinstance(data, dict) or set(data) - {*LISTS, "upgrade", "overwrite"}:
        raise ValueError("unknown request")
    upgrade = data.get("upgrade", False)
    if not isinstance(upgrade, bool):
        raise ValueError("upgrade must be true or false")
    names = {}
    for key in LISTS:
        value = data.get(key, [])
        if not isinstance(value, list) or len(value) > MAX_NAMES:
            raise ValueError(f"{key} must be a list of at most {MAX_NAMES} names")
        for name in value:
            # "x-" tells apt to remove x, and a name ending in .rpm or .deb could be a file lying around
            if not isinstance(name, str) or not NAME.fullmatch(name) or name.endswith(("-", ".rpm", ".deb")):
                raise ValueError(f"not a package name: {name!r}")
        names[key] = value
    overwrite = data.get("overwrite", [])
    if not isinstance(overwrite, list) or len(overwrite) > MAX_NAMES:
        raise ValueError("overwrite must be a list of file paths")
    for path in overwrite:
        # only a plain absolute path of a file that some package already owns (never a pattern, never a path that climbs)
        if (not isinstance(path, str) or not path.startswith("/") or any(c in path for c in "*?[]\n\0")
                or os.path.normpath(path) != path or not _owned(path)):
            raise ValueError(f"cannot overwrite: {path!r}")
    out = []
    if names["remove"] or names["install"] or upgrade:
        out = native_commands(base or system(), names["remove"], upgrade, names["install"], overwrite)
    # snap has no "--": the name pattern already forbids anything starting with "-".
    if names["snap_remove"]:
        out.append([SNAP, "remove", *names["snap_remove"]])
    if names["snap_install"]:
        out.extend([SNAP, "install", name] for name in names["snap_install"])
    if not out:
        raise ValueError("nothing to do")
    return out


def main(argv: list) -> int:
    try:
        if len(argv) != 1:
            raise ValueError("expected one JSON argument")
        todo = commands(argv[0])
    except ValueError as exc:
        print(f"sunstore-helper: refused: {exc}", file=sys.stderr)
        return 2
    for command in todo:
        print("# " + " ".join(command), flush=True)
        code = subprocess.run(command, env=ENV, cwd="/", check=False).returncode
        if code:
            return code
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
