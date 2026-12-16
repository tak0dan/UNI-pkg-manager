"""Whether the Microsoft Store can be reached through winget, and if not, why.

Read-only: nothing is installed, registered or changed by looking. The answer carries the line that
showed it, so the sources pages can say why the Store is unavailable and what fixes it.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import time
from dataclasses import dataclass

from . import config

# winget checks the Store's certificate against fixed values; a network that inspects TLS replaces it.
PINNING = "0x8a15005e"
AGREEMENTS = ("0x8a150046", "source agreements")
NETWORK = ("0x80072ee7", "0x80072efd", "0x80072ee2", "0x80072f8f", "0x80072f7d", "internetopenurl", "could not connect")
NO_PACKAGE = (0x8A150014, 0x8A150014 - (1 << 32))     # Windows reports the code signed or unsigned
PROBE_ID = "9WZDNCRFJ3TJ"
FLAGS = ["--accept-source-agreements", "--disable-interactivity"]
TTL = 3600
BAD_TTL = 600            # a broken store would otherwise make every program wait for winget again

WHY = {
    "ok": ("Works", ""),
    "not-windows": ("Only on Windows", ""),
    "no-winget": ("Needs winget", "Set up installs or repairs App Installer, which provides winget."),
    "app-missing": ("The Microsoft Store app is not installed for this user",
                    "Run 'wsreset -i' in PowerShell, wait a few minutes, then check again."),
    "source-missing": ("winget has no 'msstore' source", "Set up resets winget's sources."),
    "agreements": ("The store's source agreements are not accepted", "Set up resets winget's sources and accepts them."),
    "pinning": (f"This network blocks it (error {PINNING}, certificate check)",
                "Run 'uni enable msstore' in PowerShell: it turns on Microsoft's certificate pinning bypass "
                "after you type yes."),
    "network": ("The store cannot be reached over the network", "Check the connection, proxy or firewall, then check again."),
    "error": ("winget cannot reach the Microsoft Store", "Set up updates the source. If that does not help, "
              "'winget source reset --force' (it removes sources you added)."),
}

_memory: dict = {}


@dataclass(frozen=True)
class Status:
    code: str
    evidence: str = ""

    @property
    def ok(self) -> bool:
        return self.code == "ok"

    @property
    def reason(self) -> str:
        text = WHY[self.code][0]
        return f"{text}: {self.evidence}" if self.evidence and self.code in ("error", "network") else text

    @property
    def fix(self) -> str:
        return WHY[self.code][1]


def _run(argv, timeout=60):
    from . import backends

    return backends.run(argv, timeout=timeout)


def _powershell(script: str, run) -> str | None:
    """What a query printed, or None when PowerShell could not answer."""
    rc, out = run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script], timeout=60)
    return out.strip() if rc == 0 else None


def winget_path(which=None, run=None) -> str | None:
    """winget's own path. Its app execution alias is missing from the PATH of elevated, service and
    other users' processes, so App Installer's own folder is asked as a second way."""
    keep = which is None and run is None             # only this machine's real answer is remembered
    which, run = which or shutil.which, run or _run
    found = which("winget")
    if found or sys.platform != "win32":
        return found
    if keep and "winget" in _memory:
        return _memory["winget"]
    folder = _powershell("(Get-AppxPackage -Name Microsoft.DesktopAppInstaller).InstallLocation", run)
    path = os.path.join(folder.splitlines()[-1].strip(), "winget.exe") if folder else ""
    path = path if path and os.path.isfile(path) else None
    if keep:
        _memory["winget"] = path
    return path


def _last_line(out: str) -> str:
    lines = [line.split("\r")[-1].strip() for line in out.splitlines()]
    return next((line for line in reversed(lines) if line and set(line) - set("-\\|/ ")), "")


def _probe(which, run) -> Status:
    winget = winget_path(which, run)
    if winget is None:
        return Status("no-winget", "winget is not on PATH and App Installer is not registered for this user")
    store = _powershell("(Get-AppxPackage -Name Microsoft.WindowsStore).Name", run)
    if store == "":
        return Status("app-missing", "Get-AppxPackage Microsoft.WindowsStore found nothing")
    rc, out = run([winget, "source", "list", "--disable-interactivity"], timeout=60)
    if rc == 0 and "msstore" not in out.lower():
        return Status("source-missing", "'winget source list' does not list msstore")
    rc, out = run([winget, "search", "--id", PROBE_ID, "--source", "msstore", *FLAGS], timeout=90)
    low, line = out.lower(), _last_line(out) or f"winget exited with {rc}"
    if PINNING in low or rc in (0x8A15005E, 0x8A15005E - (1 << 32)):
        return Status("pinning", line)
    if rc == 0 or rc in NO_PACKAGE:
        return Status("ok")
    if any(mark in low for mark in AGREEMENTS):
        return Status("agreements", line)
    if any(mark in low for mark in NETWORK):
        return Status("network", line)
    return Status("error", line)


def _cache_file():
    return config.cache_dir() / "msstore.json"


def forget() -> None:
    _memory.clear()
    try:
        _cache_file().unlink()
    except OSError:
        pass


def detect_msstore(which=None, run=None, fresh: bool = False) -> Status:
    """The Store's status. Asking winget takes seconds, so the answer for this machine is kept for an
    hour when it is good and for ten minutes when it is not. `fresh` asks again."""
    if sys.platform != "win32":
        return Status("not-windows")
    real = which is None and run is None
    if real and not fresh:
        if "status" in _memory:
            return _memory["status"]
        try:
            saved = json.loads(_cache_file().read_text(encoding="utf-8"))
            if saved["code"] in WHY and 0 <= time.time() - saved["at"] < (TTL if saved["code"] == "ok" else BAD_TTL):
                return Status(saved["code"], saved.get("evidence", ""))
        except (OSError, ValueError, KeyError, TypeError):
            pass
    status = _probe(which or shutil.which, run or _run)
    if real:
        _memory["status"] = status
        try:
            _cache_file().parent.mkdir(parents=True, exist_ok=True)
            _cache_file().write_text(json.dumps({"code": status.code, "evidence": status.evidence, "at": time.time()}), encoding="utf-8")
        except OSError:
            pass
    return status
