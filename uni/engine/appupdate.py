"""Is there a newer Sunshine Store, and how is it installed here?

Arch-based systems ask the AUR, because that is where their package comes from. Every other
system, Windows included, asks for the project's newest release tag (git's listing, which has no
request limit and does not depend on somebody also publishing a release page) and updates with the
installer of that tag. Nothing is installed without the user saying so.

    python -m uni.engine.appupdate run v0.8.0     (what the store runs after "Update" on non-Arch systems)
"""

from __future__ import annotations

import http.client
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
TAGS_URL = f"https://github.com/{REPO}.git/info/refs?service=git-upload-pack"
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


def release_tags(listing: bytes) -> list:
    """The whole plain version tags in git's listing: no pre-releases, nothing cut short."""
    names = (t.decode("ascii", "replace") for t in re.findall(rb"refs/tags/([^\s\x00^]+)", listing))
    return [n for n in names if "." in n and VERSION.fullmatch(n)]


def _fetch(url: str):
    """The AUR's answer as a dict; for TAGS_URL the list of release tags."""
    req = urllib.request.Request(url, headers={"User-Agent": "sunshine-store"})
    with urllib.request.urlopen(req, timeout=15) as r:
        body = r.read(2_000_000)
    return release_tags(body) if url == TAGS_URL else json.loads(body)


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
            tags = [t for t in fetch(TAGS_URL) if isinstance(t, str) and VERSION.fullmatch(t)]
            found = max(tags, key=parse, default="")
    except (OSError, http.client.HTTPException, ValueError, AttributeError, TypeError):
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
        if not helper:
            return []
        from .actions import aur_review_flags

        return [helper, "-S", *aur_review_flags(helper), PACKAGE]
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
            if not r.geturl().startswith("https://"):
                raise OSError(f"redirected away from HTTPS to {r.geturl()}")
            script = r.read(1_000_000)
    except (OSError, http.client.HTTPException) as exc:
        print(f"Could not download the installer: {exc}", file=sys.stderr)
        return 1
    # A cut-off answer or a sign-in page must not run: it could even "succeed" without doing anything.
    if not (script.startswith(b"#!") and script.rstrip().endswith(b'main "$@"')):
        print("The download is not a complete installer. Nothing was changed.", file=sys.stderr)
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
