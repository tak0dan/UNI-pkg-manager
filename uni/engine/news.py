# SPDX-License-Identifier: GPL-3.0-or-later
"""News for the front page: real feeds only (Arch Linux news and project releases).

A feed is data from the network: it is size-limited, may not declare a DTD (no entity tricks),
only plain text is taken from it, and only https links are kept. The last good answer is cached,
so the front page never waits and still has news offline.
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
import urllib.request
import xml.etree.ElementTree as ET
from html import unescape

from .catalogue import CACHE

RELEASES = "https://github.com/tak0dan/{}/releases.atom"
FEEDS = ((("Sunshine Store", RELEASES.format("sunshine-store")), ("UNI", RELEASES.format("UNI-pkg-manager")),
          ("Sunshine OS", RELEASES.format("SunshineOS"))) if sys.platform == "win32" else
         (("Arch Linux", "https://archlinux.org/feeds/news/"), ("Sunshine OS", RELEASES.format("SunshineOS")),
          ("Sunshine Store", RELEASES.format("sunshine-store"))))
MAX_BYTES = 1024 * 1024
MAX_AGE = 3 * 3600
ATOM = "{http://www.w3.org/2005/Atom}"


def _text(value: str, limit: int) -> str:
    plain = re.sub(r"<[^>]+>", " ", unescape(value or ""))
    plain = re.sub(r"\s+", " ", unescape(plain)).strip()
    return plain if len(plain) <= limit else plain[: limit - 1].rstrip() + "…"


def _date(value: str) -> str:
    """"2026-11-22T09:13:31Z" or "Wed, 21 Oct 2026 19:29:36 +0000" -> "2026-11-22"."""
    value = (value or "").strip()
    if re.match(r"\d{4}-\d{2}-\d{2}", value):
        return value[:10]
    try:
        from email.utils import parsedate_to_datetime

        return parsedate_to_datetime(value).date().isoformat()
    except (TypeError, ValueError):
        return ""


def parse(data: bytes, source: str, limit: int = 6) -> list:
    """RSS or Atom items as dicts. Raises ValueError for anything suspicious or unreadable."""
    if len(data) > MAX_BYTES or b"<!DOCTYPE" in data or b"<!ENTITY" in data:
        raise ValueError("feed refused")
    try:
        root = ET.fromstring(data)
    except ET.ParseError as exc:
        raise ValueError(f"bad feed: {exc}") from exc
    entries = root.findall(f"{ATOM}entry") or root.findall("channel/item")
    out = []
    for item in entries[:limit]:
        atom = item.tag.startswith(ATOM)
        link = item.find(f"{ATOM}link") if atom else None
        url = (link.get("href") if link is not None else item.findtext("link")) or ""
        title = _text(item.findtext(f"{ATOM}title" if atom else "title"), 110)
        if not title or not url.startswith("https://"):
            continue
        body = item.findtext(f"{ATOM}content" if atom else "description")
        when = item.findtext(f"{ATOM}updated" if atom else "pubDate")
        out.append({"source": source, "title": title, "url": url.strip(), "date": _date(when), "summary": _text(body, 220)})
    return out


def cache_path() -> str:
    return os.path.join(CACHE, "news.json")


def cached() -> list:
    try:
        with open(cache_path(), encoding="utf-8") as f:
            items = json.load(f)["items"]
        return [i for i in items if str(i.get("url", "")).startswith("https://")]
    except (OSError, ValueError, KeyError, AttributeError, TypeError):
        return []


def fresh() -> bool:
    try:
        return time.time() - os.path.getmtime(cache_path()) < MAX_AGE
    except OSError:
        return False


def latest(limit: int = 12) -> list:
    """Newest first. Uses the cache while it is fresh; keeps it when every feed fails."""
    if fresh() or os.environ.get("SUNSHINE_STORE_OFFLINE") == "1":
        return cached()[:limit]
    items = []
    for source, url in FEEDS:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "sunshine-store"})
            with urllib.request.urlopen(req, timeout=15) as r:
                items += parse(r.read(MAX_BYTES + 1), source, 4)
        except (OSError, ValueError):
            continue
    if not items:
        return cached()[:limit]
    items.sort(key=lambda i: i["date"], reverse=True)
    os.makedirs(CACHE, exist_ok=True)
    with open(cache_path() + ".tmp", "w", encoding="utf-8") as f:
        json.dump({"items": items}, f)
    os.replace(cache_path() + ".tmp", cache_path())
    return items[:limit]
