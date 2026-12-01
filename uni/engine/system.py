"""What this computer is, and so which package sources the store offers.

The distribution's base decides the native manager (a command called "pacman" on Debian is the
game, not a package manager). The other sources are offered when their tool is really there.
Detection runs every time the program starts; after an installation or an update of UNI the
result is also written down (see `rescan_after_update`).
"""

from __future__ import annotations

import json
import os
import shutil
import sys

from .. import __version__, detect

NATIVE_SOURCES = ("pacman", "apt", "dnf", "zypper")
NATIVE_TOOLS = {"pacman": ("pacman",), "apt": ("apt-get", "apt-cache", "dpkg-query"), "dnf": ("dnf", "rpm"),
                "zypper": ("zypper", "rpm")}
WINDOWS_SOURCES = ("winget", "msstore", "flatpak")
AUR_HELPERS = ("paru", "yay")


def native(os_release: dict | None = None, which=shutil.which) -> str:
    """The native manager to use, or "" when there is none the store can drive."""
    if sys.platform == "win32":
        return ""
    release = detect.read_os_release() if os_release is None else os_release
    have = lambda name: all(which(tool) for tool in NATIVE_TOOLS[name])  # noqa: E731
    family = detect.family_of(release)
    if family in NATIVE_SOURCES:
        return family if have(family) else ""
    # An unknown base: use the one there is. pacman comes last because of the name clash.
    return next((name for name in ("apt", "dnf", "zypper", "pacman") if have(name)), "")


def is_arch(os_release: dict | None = None) -> bool:
    release = detect.read_os_release() if os_release is None else os_release
    return sys.platform != "win32" and detect.family_of(release) == "pacman"


def linux_sources(os_release: dict | None = None, which=shutil.which) -> tuple:
    """Sources to offer, in the default order. AppImage and Windows programs (Wine) need no manager."""
    base = native(os_release, which)
    found = []
    if base == "pacman":
        found += ["aur", "pacman"]                     # the AUR can be searched without a helper
    elif base:
        found.append(base)
    if which("flatpak"):
        found.append("flatpak")
    found.append("appimage")
    if which("snap"):
        found.append("snap")
    found.append("wine")
    return tuple(found)


def available_sources(os_release: dict | None = None, which=shutil.which) -> tuple:
    return WINDOWS_SOURCES[:] if sys.platform == "win32" else linux_sources(os_release, which)


def record_path() -> str:
    base = os.environ.get("XDG_STATE_HOME") or os.path.join(os.path.expanduser("~"), ".local/state")
    return os.path.join(base, "uni", "system.json")


def snapshot(os_release: dict | None = None, which=shutil.which) -> dict:
    return {"version": __version__, "native": native(os_release, which), "sources": list(available_sources(os_release, which)),
            "aur_helper": next((h for h in AUR_HELPERS if which(h)), "")}


def rescan_after_update(path: str = "") -> dict | None:
    """On the first start after an installation or an update, detect again and save the result.
    Returns it then, and None on every other start."""
    path = path or record_path()
    try:
        with open(path, encoding="utf-8") as fh:
            if json.load(fh).get("version") == __version__:
                return None
    except (OSError, ValueError, AttributeError):
        pass
    found = snapshot()
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(found, fh, indent=2)
    except OSError:
        return None
    return found
