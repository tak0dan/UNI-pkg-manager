"""Host detection, and the one place that says which package manager comes before which.

The hierarchy everywhere in uni: the system's native manager first, then the cross-distribution
sources, and another distribution's package manager (a "foreign" one) at the very bottom. uni never
installs or updates through a foreign manager without a confirmation of its own.
"""

from __future__ import annotations

import os
import shutil
import sys
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

OS_RELEASE = Path("/etc/os-release")
ANDROID_BUILD_PROP = Path("/system/build.prop")

# Managers that own the system they were made for:
# name -> (os-release ids (ID / ID_LIKE) it is native to, tools that prove it is really there).
# Several tools are asked for because names clash: Debian's "pacman" command is a game.
MANAGERS: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "pacman": (("arch",), ("pacman", "pacman-conf")),
    "apt": (("debian", "ubuntu"), ("apt-get", "apt-cache", "dpkg-query")),
    "dnf": (("fedora", "rhel", "centos"), ("dnf", "rpm")),
    "zypper": (("suse", "sles", "opensuse"), ("zypper", "rpm")),
    "xbps": (("void",), ("xbps-install", "xbps-query", "xbps-remove")),
    "pkg": ((), ("pkg", "apt", "apt-cache", "dpkg-query")),  # Termux on Android: no os-release
}
NATIVE_SOURCES = tuple(MANAGERS)
# On a system uni does not know: the first of these that is really there. pacman last (name clash),
# pkg never (it only means something inside Termux).
UNKNOWN_FALLBACK = ("apt", "dnf", "zypper", "xbps", "pacman")

# Every source that belongs to one kind of system -> the native manager of that system.
SYSTEM_SOURCES = {**{name: name for name in MANAGERS}, "aur": "pacman", "paru": "pacman", "yay": "pacman"}

WINDOWS_ORDER = ("winget", "choco", "scoop")

# Package sources of one programming language, on any system. Off until switched on, never chosen
# for a plain name, and always ranked behind the system's own manager and the app sources.
LANGUAGE_SOURCES = ("npm", "pnpm", "pip")
LANGUAGE_TOOLS = {"npm": ("npm",), "pnpm": ("pnpm",), "pip": ("pipx", "pip", "pip3")}  # any one will do

# The order of all sources, for listing and for running several of them (updates, the queue, scans).
ORDER = (*MANAGERS, "winget", "msstore", "choco", "scoop", "aur", "paru", "yay", "flatpak", "snap", "nix",
         "brew", "appimage", *LANGUAGE_SOURCES)
# `uni`'s default priorities (lower is preferred), the base of the user's config.toml.
PRIORITY = {"native": 1, "msstore": 2, "flatpak": 3, "snap": 4, "aur": 5, "nix": 6, "choco": 7, "scoop": 7,
            "appimage": 8, "brew": 9, "npm": 10, "pnpm": 11, "pip": 12}
# The store's default order of the sources behind the native manager.
STORE_ORDER = ("aur", "flatpak", "appimage", "snap", "wine", *LANGUAGE_SOURCES)


# ------------------------------------------------------------------------------------------ platform

def is_android(env: Mapping[str, str] | None = None) -> bool:
    """The device runs Android, whether uni is in Termux or in a distribution inside it."""
    if env is None:
        if sys.platform == "android" or hasattr(sys, "getandroidapilevel") or ANDROID_BUILD_PROP.exists():
            return True
        env = os.environ
    return bool(env.get("ANDROID_ROOT") and env.get("ANDROID_DATA")) or _termux_env(env)


def _termux_env(env: Mapping[str, str]) -> bool:
    return bool(env.get("TERMUX_VERSION")) or "com.termux" in env.get("PREFIX", "")


def is_termux(os_release: Mapping[str, str] | None = None, env: Mapping[str, str] | None = None) -> bool:
    """uni runs in Termux's own userland (Android's libc), where `pkg` is the package manager.
    A distribution inside Termux (proot-distro) has its own os-release and is that distribution."""
    if sys.platform == "win32" or not _termux_env(os.environ if env is None else env):
        return False
    rel = read_os_release() if os_release is None else os_release
    return rel.get("ID", "android") == "android"


def os_platform() -> str:
    """sys.platform, with Android counted as the Linux it is for package sources."""
    return "linux" if sys.platform == "android" else sys.platform


def platform_name() -> str:
    if sys.platform == "win32":
        return "windows"
    if sys.platform == "darwin":
        return "macos"
    return "android" if is_android() else "linux"


def prefix() -> str:
    """Where the system's programs live: /usr, or Termux's own tree."""
    return os.environ.get("PREFIX", "/usr") if is_termux() else "/usr"


def query_env() -> dict[str, str]:
    """The environment for read-only queries: predictable output, system tools only."""
    if is_termux():  # Termux programs need PREFIX, TMPDIR and the preloaded exec shim
        return {**os.environ, "LC_ALL": "C.UTF-8"}
    return {"LC_ALL": "C.UTF-8", "PATH": "/usr/sbin:/usr/bin:/sbin:/bin:/usr/local/bin"}


def read_os_release(path: Path | None = None) -> dict[str, str]:
    data: dict[str, str] = {}
    try:
        lines = (path or OS_RELEASE).read_text(encoding="utf-8").splitlines()
    except OSError:
        return data
    for line in lines:
        if "=" in line and not line.lstrip().startswith("#"):
            key, _, value = line.partition("=")
            data[key.strip()] = value.strip().strip('"').strip("'")
    return data


# ------------------------------------------------------------------------------------------ the native manager

def family_of(os_release: Mapping[str, str]) -> str | None:
    """The native manager this system uses, whether or not it is installed."""
    if sys.platform == "win32":
        return "winget"
    if sys.platform == "darwin":
        return "brew"
    if is_termux(os_release):
        return "pkg"
    for ident in [os_release.get("ID", "")] + os_release.get("ID_LIKE", "").split():
        for manager, (families, _tools) in MANAGERS.items():
            if ident in families or (manager == "zypper" and ident.startswith("opensuse")):
                return manager
    return None


def tools_present(manager: str, which: Callable | None = None) -> bool:
    which = which or shutil.which
    return all(which(tool) for tool in MANAGERS[manager][1])


def native_manager(os_release: Mapping[str, str], have: Callable[[str], bool]) -> str | None:
    """The native manager to use, or None. A known system whose own manager is missing gets none:
    another distribution's manager never takes its place."""
    family = family_of(os_release)
    if family is not None:
        return family if have(family) else None
    return next((m for m in UNKNOWN_FALLBACK if have(m)), None)


def native_backend(os_release: Mapping[str, str], available: set[str]) -> str | None:
    if sys.platform == "win32":
        return next((b for b in WINDOWS_ORDER if b in available), None)
    return native_manager(os_release, available.__contains__)


# ------------------------------------------------------------------------------------------ hierarchy

def is_foreign(source: str, native: str | None) -> bool:
    """True for a source that belongs to another kind of system than this one."""
    family = SYSTEM_SOURCES.get(source)
    return family is not None and family != native


def foreign_last(sources: Iterable[str], native: str | None) -> list[str]:
    """The same order, with language sources behind the others and every foreign source at the bottom."""
    return sorted(sources, key=lambda s: (is_foreign(s, native), s in LANGUAGE_SOURCES))


def ordered(sources: Iterable[str], native: str | None) -> list[str]:
    """Default order: the native manager, the others, foreign managers last."""
    rank = {s: i for i, s in enumerate(ORDER)}
    return sorted(sources, key=lambda s: (is_foreign(s, native), s in LANGUAGE_SOURCES, s != native, rank.get(s, len(rank))))


@dataclass
class Host:
    os_id: str
    os_like: str
    pretty: str
    native: str | None
    available: list[str] = field(default_factory=list)


def probe(available: set[str], os_release: dict[str, str] | None = None) -> Host:
    rel = read_os_release() if os_release is None else os_release
    if sys.platform == "win32" and not rel:
        rel = {"ID": "windows", "PRETTY_NAME": "Windows"}
    elif not rel and is_termux(rel):
        rel = {"ID": "android", "PRETTY_NAME": "Android (Termux)"}
    native = native_backend(rel, available)
    return Host(
        os_id=rel.get("ID", "unknown"),
        os_like=rel.get("ID_LIKE", ""),
        pretty=rel.get("PRETTY_NAME", rel.get("NAME", "unknown")),
        native=native,
        available=ordered(available, native),
    )
