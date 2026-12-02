"""System scan: what this machine is, which package managers it has, and how uni should rank them."""

from __future__ import annotations

import shutil
import sys
from dataclasses import dataclass
from pathlib import Path

from . import backends, config, configfile, detect

# Providers a scan reports, per system; their order is detect.ordered.
WINDOWS_PROVIDERS = ("winget", "msstore", "choco", "scoop", "flatpak", "snap")
LINUX_PROVIDERS = (*detect.NATIVE_SOURCES, "flatpak", "aur", "snap", "nix", "appimage", "brew",
                   *detect.LANGUAGE_SOURCES)


@dataclass
class Scan:
    windows: bool
    pretty: str
    native: str | None
    present: list[str]  # providers whose tool exists on this machine, in rank order


def scan(cfg: dict) -> Scan:
    available = backends.make_backends(cfg)
    host = detect.probe(set(available))
    windows = sys.platform == "win32"
    order = WINDOWS_PROVIDERS if windows else LINUX_PROVIDERS
    present = detect.ordered((p for p in order if p in available and (p != "appimage" or not windows)),
                             host.native)
    pretty = host.pretty
    if windows:
        import platform

        pretty = f"Windows {platform.release()} ({platform.version()})"
    elif shutil.which("nixos-version"):
        pretty += " (declarative: change packages in your NixOS configuration)"
    return Scan(windows, pretty, host.native, present)


def apply(result: Scan, path: Path | None = None) -> list[str]:
    """Write the scan into the config. Returns a line for each change.

    On Windows winget goes to the top of the provider list with priority 1, and every other
    provider that is installed is enabled behind it. On Linux nothing is switched on behind
    the user's back: the native manager already ranks first.
    """
    changes: list[str] = []
    if not result.windows:
        return changes
    ranked = list(result.present)
    if "winget" not in ranked:
        ranked.insert(0, "winget")  # it is the provider Windows should end up with
    for position, name in enumerate(ranked, start=1):
        enabled = name in result.present
        configfile.set_source(name, enabled=enabled, priority=position, path=path, top=(position == 1))
        changes.append(f"{name}: priority {position}, {'enabled' if enabled else 'not installed yet'}")
    return changes


def report(result: Scan) -> list[str]:
    lines = [f"System:          {result.pretty}",
             f"Native manager:  {result.native or 'none detected'}",
             f"Providers found: {', '.join(result.present) or 'none'}"]
    if result.windows and "winget" not in result.present:
        lines.append("winget is missing. Run `uni bootstrap winget` to install it.")
    lines.append(f"Config:          {config.default_config_path()}")
    return lines
