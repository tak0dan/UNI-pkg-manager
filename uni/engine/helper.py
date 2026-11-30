#!/usr/bin/python3 -I
"""The only part of UNI that runs as root. Started through pkexec.

It takes one JSON argument naming package operations and runs them with pacman and snap.
Because polkit may keep the user's authorisation for a few minutes (auth_admin_keep), this
program accepts as little as possible: fixed operations, plain package names, absolute paths
to the tools, no files, no addresses, no extra options.

    sunstore-helper '{"remove": ["a"], "install": ["b", "c"], "upgrade": true,
                      "snap_install": [], "snap_remove": []}'
"""
import json
import re
import subprocess
import sys

PACMAN = "/usr/bin/pacman"
SNAP = "/usr/bin/snap"
NAME = re.compile(r"[a-zA-Z0-9@_+][a-zA-Z0-9@._+-]{0,127}")
LISTS = ("remove", "install", "snap_remove", "snap_install")
MAX_NAMES = 300
ENV = {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "LANG": "C.UTF-8", "TERM": "xterm-256color"}


def commands(request: str) -> list:
    """The argv lists for a request, or ValueError. Nothing runs unless the whole request is valid."""
    data = json.loads(request)
    if not isinstance(data, dict) or set(data) - {*LISTS, "upgrade"}:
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
            if not isinstance(name, str) or not NAME.fullmatch(name):
                raise ValueError(f"not a package name: {name!r}")
        names[key] = value
    out = []
    if names["remove"]:
        out.append([PACMAN, "-Rns", "--noconfirm", "--", *names["remove"]])
    if upgrade:
        out.append([PACMAN, "-Syu", "--noconfirm"])
    if names["install"]:
        out.append([PACMAN, "-S", "--noconfirm", "--needed", "--", *names["install"]])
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
        code = subprocess.run(command, env=ENV, check=False).returncode
        if code:
            return code
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
