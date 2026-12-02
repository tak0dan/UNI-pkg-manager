# SPDX-License-Identifier: GPL-3.0-or-later
"""`uni store`: the terminal store belongs to Sunshine Store, so UNI only starts it, or says how to get it.

Sunshine Store 0.9.x still calls this (`sunshine-store-tui` ran `uni store`, `sunshine-store --tui`
imports this module), so it stays as the way across versions.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys

LAUNCHER = "sunshine-store-tui"
# set while the launcher runs: seeing it again means an old launcher that only calls back into uni
_LOOP = "UNI_STORE_LAUNCH"


def find_launcher() -> str | None:
    """The store's terminal command: on PATH, or where the per-user installers put it."""
    local = os.environ.get("LOCALAPPDATA")
    extra = os.path.join(local, "uni", "bin") if sys.platform == "win32" and local else os.path.expanduser("~/.local/bin")
    return shutil.which(LAUNCHER) or shutil.which(LAUNCHER, path=extra)


def main(argv: list[str] | None = None) -> int:
    from ..cli import store_install_command

    command = find_launcher()
    if command and not os.environ.get(_LOOP):
        try:
            return subprocess.call([command, *(argv or [])], env={**os.environ, _LOOP: "1"})
        except KeyboardInterrupt:
            return 130
        except OSError as exc:
            print(f"cannot start the terminal store ({command}): {exc.strerror or exc}", file=sys.stderr)
            return 1
    state = "is older than this UNI and has no terminal store of its own" if command else "is not installed"
    verb = "update" if command else "install"
    print(f"The terminal store is part of Sunshine Store, which {state}.\n"
          f"To {verb} it:  {store_install_command()}", file=sys.stderr)
    return 1
