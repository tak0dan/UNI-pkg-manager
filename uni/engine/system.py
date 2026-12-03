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

NATIVE_SOURCES = detect.NATIVE_SOURCES
WINDOWS_SOURCES = ("winget", "msstore", "flatpak")
AUR_HELPERS = ("paru", "yay")


def is_android() -> bool:
    """For front ends: the device runs Android (the store defaults to its mobile interface there)."""
    return detect.is_android()


def platform_facts(os_release: dict | None = None, which=shutil.which) -> dict:
    """What this computer is. `platform` is windows, macos, android or linux; `termux` says uni runs in
    Termux itself rather than in a distribution (which, on a phone, is still `is_android`)."""
    release = detect.read_os_release() if os_release is None else os_release
    return {"platform": detect.platform_name(), "is_android": is_android(), "termux": detect.is_termux(release),
            "distro": release.get("ID", ""), "native": native(release, which)}


def native(os_release: dict | None = None, which=shutil.which) -> str:
    """The native manager to use, or "" when there is none the store can drive."""
    if sys.platform in ("win32", "darwin"):
        return ""
    release = detect.read_os_release() if os_release is None else os_release
    return detect.native_manager(release, lambda name: detect.tools_present(name, which)) or ""


def family(os_release: dict | None = None) -> str:
    """The manager this system was made for, installed or not; "" for a system uni does not know."""
    release = detect.read_os_release() if os_release is None else os_release
    return detect.family_of(release) or ""


def is_arch(os_release: dict | None = None) -> bool:
    return family(os_release) == "pacman"


def front_end_knows_languages() -> bool:
    """A front end says it can show npm, pnpm and pip by setting this before it imports the engine.
    Sunshine Store up to 0.10 cannot, and crashes on a source it has no name for."""
    return os.environ.get("UNI_FRONT_END_LANGUAGES") == "1"


def linux_sources(os_release: dict | None = None, which=shutil.which) -> tuple:
    """Sources to offer, in the default order: the native manager first, except that on Arch the AUR leads
    (an AUR helper wraps pacman). AppImage and Windows programs (Wine) need no manager, but neither runs in Termux."""
    release = detect.read_os_release() if os_release is None else os_release
    base = native(release, which)
    languages = tuple(s for s, tools in detect.LANGUAGE_TOOLS.items()
                      if front_end_knows_languages() and any(which(t) for t in tools))
    if detect.is_termux(release):
        return ((base,) if base else ()) + languages
    found = {"appimage", "wine", *languages} | {name for name in ("flatpak", "snap") if which(name)}
    if base == "pacman":
        found.add("aur")                               # the AUR can be searched without a helper
    first = ("aur",) if base == "pacman" else ()
    rest = tuple(s for s in detect.STORE_ORDER if s in found and s not in first)
    return first + ((base,) if base else ()) + rest


def available_sources(os_release: dict | None = None, which=shutil.which) -> tuple:
    return WINDOWS_SOURCES[:] if sys.platform == "win32" else linux_sources(os_release, which)


def record_path() -> str:
    base = os.environ.get("XDG_STATE_HOME") or os.path.join(os.path.expanduser("~"), ".local/state")
    return os.path.join(base, "uni", "system.json")


def snapshot(os_release: dict | None = None, which=shutil.which) -> dict:
    return {"version": __version__, **platform_facts(os_release, which), "sources": list(available_sources(os_release, which)),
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
