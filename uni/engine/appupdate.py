"""Is there a newer Sunshine Store, and how is it installed here?

Arch-based systems ask the AUR, because that is where their package comes from. Every other
system, Windows included, asks the project's GitHub releases and updates with the installer of
that release. Nothing is installed without the user saying so.

    python -m uni.engine.appupdate run v0.8.0     (what the store runs after "Update" on non-Arch systems)
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.request
from dataclasses import dataclass

from . import system

PACKAGE = "sunshine-store"
REPO = "tak0dan/sunshine-store"
AUR_URL = f"https://aur.archlinux.org/rpc/v5/info?arg[]={PACKAGE}"
GITHUB_URL = f"https://api.github.com/repos/{REPO}/releases/latest"
RELEASE_PAGE = f"https://github.com/{REPO}/releases/tag/"
RAW = f"https://raw.githubusercontent.com/{REPO}/"
# Versions end up in addresses and commands, so only plain release numbers are accepted.
VERSION = re.compile(r"v?(\d{1,6}(?:\.\d{1,6}){0,3})")


@dataclass(frozen=True)
class Update:
    version: str            # "0.8.0"
    channel: str            # "aur" or "github"
    page: str


def parse(version: str) -> tuple:
    """(0, 8, 0) from "0.8.0", "v0.8.0" or the AUR's "1:0.8.0-2"; () when it is not a release number."""
    plain = str(version or "").split(":")[-1].split("-")[0]
    m = VERSION.fullmatch(plain)
    if not m:
        return ()
    numbers = [int(x) for x in m[1].split(".")]
    while numbers and numbers[-1] == 0:                    # 0.8 and 0.8.0 are the same release
        numbers.pop()
    return tuple(numbers) or (0,)


def _fetch(url: str) -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": "sunshine-store", "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.loads(r.read(2_000_000))


def check(current: str, os_release: dict | None = None, fetch=_fetch) -> Update | None:
    """The newer release, or None: also when offline or when the answer makes no sense."""
    if os.environ.get("SUNSHINE_STORE_OFFLINE") == "1":
        return None
    arch = system.is_arch(os_release)
    try:
        if arch:
            results = fetch(AUR_URL).get("results") or []
            found = next((r.get("Version") for r in results if r.get("Name") == PACKAGE), "")
        else:
            release = fetch(GITHUB_URL)
            found = "" if release.get("draft") or release.get("prerelease") else release.get("tag_name", "")
    except (OSError, ValueError, AttributeError, TypeError):
        return None
    newer = parse(found)
    if not newer or not parse(current) or newer <= parse(current):
        return None
    version = str(found).split(":")[-1].split("-")[0].removeprefix("v")
    return Update(version, "aur" if arch else "github", RELEASE_PAGE + "v" + version)


def command(update: Update, which=shutil.which) -> list:
    """What to run in a terminal to install it; [] when this has to be done by hand (no AUR helper)."""
    if not VERSION.fullmatch(update.version):
        return []
    if update.channel == "aur":
        helper = next((h for h in system.AUR_HELPERS if which(h)), "")
        return [helper, "-S", PACKAGE] if helper else []
    tag = "v" + update.version
    if sys.platform == "win32":
        script = f"$env:SUNSTORE_REF='{tag}'; irm {RAW}{tag}/install.ps1 | iex"
        return ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-NoExit", "-Command", script]
    from .actions import python

    return [python(), "-m", "uni.engine.appupdate", "run", tag]


def run_installer(tag: str) -> int:
    """Linux without the AUR: download that release's install.sh and run it."""
    if not VERSION.fullmatch(tag):
        print(f"not a release: {tag!r}", file=sys.stderr)
        return 2
    url = f"{RAW}{tag}/install.sh"
    print(f"Downloading {url}", flush=True)
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "sunshine-store"}), timeout=30) as r:
            script = r.read(1_000_000)
    except OSError as exc:
        print(f"Could not download the installer: {exc}", file=sys.stderr)
        return 1
    with tempfile.TemporaryDirectory() as folder:
        path = os.path.join(folder, "install.sh")
        with open(path, "wb") as fh:
            fh.write(script)
        return subprocess.call(["sh", path], env={**os.environ, "SUNSTORE_REF": tag})


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "run":
        sys.exit(run_installer(sys.argv[2]))
    sys.exit(__doc__)
