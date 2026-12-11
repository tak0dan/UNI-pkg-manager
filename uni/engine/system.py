"""What this computer is, and so which package sources the store offers.

The distribution's base decides the native manager (a command called "pacman" on Debian is the
game, not a package manager). The other sources are offered when their tool is really there.
Detection runs every time the program starts; after an installation or an update of UNI the
result is also written down (see `rescan_after_update`).
"""

from __future__ import annotations

import json
import importlib.util
import os
import shutil
import sys

from .. import __version__, detect

NATIVE_SOURCES = detect.NATIVE_SOURCES
WINDOWS_SOURCES = ("winget", "msstore", "flatpak")
AUR_HELPERS = ("paru", "yay")
LANGUAGE_SOURCES = ("npm", "pnpm", "pip")
OTHER_MANAGERS = ("winget", "choco", "scoop", "flatpak", "snap", "nix", "brew", *LANGUAGE_SOURCES)


def _present(tool: str, which) -> bool:
    # pip is also commonly installed as `python -m pip` without a pip executable on PATH.
    if tool == "brew" and not which(tool):     # Homebrew on Linux lives outside PATH until the shell is set up
        return any(os.access(os.path.expanduser(p), os.X_OK) for p in ("/home/linuxbrew/.linuxbrew/bin/brew", "~/.linuxbrew/bin/brew"))
    return bool(which(tool)) or (tool == "pip" and which is shutil.which and importlib.util.find_spec("pip") is not None)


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


def linux_sources(os_release: dict | None = None, which=shutil.which) -> tuple:
    """Offer every supported manager found on PATH, with this system's manager first.

    Other native managers are kept at the end by the settings hierarchy; they can be useful on
    deliberately mixed systems, but never silently outrank the manager this distribution owns.
    """
    release = detect.read_os_release() if os_release is None else os_release
    base = native(release, which)
    if detect.is_termux(release):
        return tuple(s for s in (base, *LANGUAGE_SOURCES) if s and _present(s, which))

    found = {name for name in NATIVE_SOURCES if detect.tools_present(name, which)}
    found.update(name for name in OTHER_MANAGERS if _present(name, which))
    found.update(("appimage", "wine"))                 # virtual sources, available without a manager binary
    if base == "pacman":
        found.add("aur")
    first = (["aur"] if base == "pacman" and "aur" in found else []) + ([base] if base in found else [])
    native_rest = [s for s in NATIVE_SOURCES if s in found and s not in first]
    other = []
    default_order = tuple(dict.fromkeys((*detect.STORE_ORDER, *detect.ORDER)))
    for source in default_order:
        if source in found and source not in first and source not in native_rest:
            other.append(source)
    if "wine" in found and "wine" not in other:
        other.append("wine")
    return tuple(first + other + native_rest)


def available_sources(os_release: dict | None = None, which=shutil.which) -> tuple:
    if sys.platform == "win32":
        return (*WINDOWS_SOURCES, *(s for s in LANGUAGE_SOURCES if _present(s, which)))
    if sys.platform == "darwin":
        found = {s for s in NATIVE_SOURCES if detect.tools_present(s, which)}
        found.update(s for s in ("brew", *LANGUAGE_SOURCES, "winget", "choco", "scoop", "nix") if _present(s, which))
        return tuple(s for s in ("brew", *LANGUAGE_SOURCES, "winget", "choco", "scoop", "nix",
                                 *NATIVE_SOURCES) if s in found)
    return linux_sources(os_release, which)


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
