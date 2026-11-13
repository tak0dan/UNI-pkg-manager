"""AppImage support: the AppImageHub catalogue for lookups, GitHub releases for downloads.

Installed AppImages live in ~/Applications (one file per app, named after the catalogue entry) with a
launcher in ~/.local/share/applications. `python -m uni.appimage install|remove <name>` does the work, so a
transaction step is an ordinary command like for every other backend.
"""

from __future__ import annotations

import json
import re
import stat
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

FEED = "https://appimage.github.io/feed.json"
USER_AGENT = "uni-pkg-manager (appimage backend)"
APP_DIR = Path.home() / "Applications"
DESKTOP_DIR = Path.home() / ".local/share/applications"
_BAD_ARCH = re.compile(r"arm|aarch|i386|i686", re.I)


class AppImageError(Exception):
    pass


def _get(url: str, timeout: int = 30) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", text or "")).strip()


def feed(cache_dir: Path, hours: float = 24) -> list[dict]:
    """The catalogue, cached on disk (the raw feed is ~10 MB)."""
    path = cache_dir / "appimage-feed.json"
    if path.exists() and time.time() - path.stat().st_mtime < hours * 3600:
        try:
            return json.loads(path.read_text())
        except ValueError:
            pass
    try:
        items = json.loads(_get(FEED, 60))["items"]
    except (OSError, ValueError, KeyError) as exc:
        if path.exists():
            return json.loads(path.read_text())
        raise AppImageError(f"cannot fetch the AppImage catalogue: {exc}") from exc
    slim = [{"name": i["name"], "description": _clean(i.get("description", ""))[:200],
             "github": next((l["url"] for l in (i.get("links") or []) if l.get("type") == "GitHub"), "")}
            for i in items]
    cache_dir.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(slim))
    return slim


def search(items: list[dict], term: str, limit: int = 30) -> list[dict]:
    """Entries that can be installed (GitHub-hosted), best matches first."""
    t = term.lower()
    exact = [i for i in items if i["name"].lower() == t]
    part = [i for i in items if t in i["name"].lower() and i not in exact]
    desc = [i for i in items if t in i["description"].lower() and i not in exact and i not in part]
    return [i for i in exact + part + desc if i["github"]][:limit]


def installed_path(name: str) -> Path:
    return APP_DIR / f"{name}.AppImage"


def _asset_api(repo: str) -> tuple[str, str]:
    rels = json.loads(_get(f"https://api.github.com/repos/{repo}/releases?per_page=5"))
    for rel in rels:
        if rel.get("draft"):
            continue
        for a in rel.get("assets", []):
            if a["name"].lower().endswith(".appimage") and not _BAD_ARCH.search(a["name"]):
                return a["name"], a["browser_download_url"]
    raise AppImageError(f"{repo}: no x86_64 .AppImage in the latest releases")


def _asset_web(repo: str) -> tuple[str, str]:
    """The same lookup through the public release pages (no API quota)."""
    req = urllib.request.Request(f"https://github.com/{repo}/releases/latest", headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=30) as resp:
        tag = urllib.parse.unquote(resp.geturl().rsplit("/tag/", 1)[-1])
    html = _get(f"https://github.com/{repo}/releases/expanded_assets/{urllib.parse.quote(tag)}").decode(errors="replace")
    for href in re.findall(r'href="(/[^"]+/releases/download/[^"]+)"', html):
        name = urllib.parse.unquote(href.rsplit("/", 1)[-1])
        if name.lower().endswith(".appimage") and not _BAD_ARCH.search(name):
            return name, "https://github.com" + href
    raise AppImageError(f"{repo}: no x86_64 .AppImage in the latest release")


def _asset(repo: str) -> tuple[str, str]:
    try:
        return _asset_api(repo)
    except (OSError, ValueError):   # rate limit or network hiccup: use the web page
        return _asset_web(repo)


def install(name: str, cache_dir: Path) -> None:
    item = next((i for i in feed(cache_dir) if i["name"] == name), None)
    if not item or not item["github"]:
        raise AppImageError(f"{name}: not in the AppImage catalogue")
    fname, url = _asset(item["github"])
    APP_DIR.mkdir(parents=True, exist_ok=True)
    dest = installed_path(name)
    print(f"downloading {fname}")
    tmp = dest.with_suffix(".part")
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=60) as resp, open(tmp, "wb") as f:
        while chunk := resp.read(1 << 20):
            f.write(chunk)
    with open(tmp, "rb") as f:
        magic = f.read(4)
    if tmp.stat().st_size < 100_000 or magic != b"\x7fELF":
        tmp.unlink()
        raise AppImageError(f"{fname}: the download is not an AppImage")
    tmp.chmod(tmp.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    tmp.replace(dest)
    DESKTOP_DIR.mkdir(parents=True, exist_ok=True)
    (DESKTOP_DIR / f"appimage-{name}.desktop").write_text(
        f"[Desktop Entry]\nType=Application\nName={name}\nComment={item['description'][:100]}\n"
        f"Exec={dest} %U\nTerminal=false\nCategories=Utility;\nX-UNI-AppImage={name}\n")
    print(f"installed {dest}")


def remove(name: str) -> None:
    for p in (installed_path(name), DESKTOP_DIR / f"appimage-{name}.desktop"):
        p.unlink(missing_ok=True)
    print(f"removed {name}")


def main(argv: list[str]) -> int:
    from .config import cache_dir

    try:
        if len(argv) == 2 and argv[0] == "install":
            install(argv[1], cache_dir())
        elif len(argv) == 2 and argv[0] == "remove":
            remove(argv[1])
        else:
            print("usage: python -m uni.appimage install|remove NAME", file=sys.stderr)
            return 2
    except (AppImageError, OSError, ValueError) as exc:
        print(f"appimage: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
