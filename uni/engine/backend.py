"""Sunshine Store backend: instant local catalog search, plus pacman / AUR / Flatpak actions."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass, field

from .. import detect
from . import native, system
from . import actions
from . import appimage
from . import categories
from . import identity
from . import index
from . import prefs
from . import windows

WINDOWS = sys.platform == "win32"
NO_WINDOW = {"creationflags": 0x08000000} if WINDOWS else {}   # no console flashing up behind the app
SOURCES = prefs.ALL_SOURCES
ORDERS = {
    "aur-first": ("aur", "pacman", "flatpak", "appimage", "snap", "wine"),
    "arch-first": ("pacman", "aur", "flatpak", "appimage", "snap", "wine"),
    "pacman-flatpak": ("pacman", "flatpak", "appimage", "aur", "snap", "wine"),
}
ORDER_LABELS = {
    "aur-first": "AUR → Pacman → Flatpak → AppImage → Snap",
    "arch-first": "Pacman → AUR → Flatpak → AppImage → Snap  (official Arch packages first)",
    "pacman-flatpak": "Pacman → Flatpak → AppImage → AUR → Snap  (safest first)",
}
DEFAULT_ORDER = SOURCES                    # already in the preferred order for this system


def source_order(cfg: dict) -> tuple:
    """The user's hierarchy; settings saved before 0.6 named one of three fixed orders."""
    if "hierarchy" not in cfg and cfg.get("order") in ORDERS and not WINDOWS:
        return tuple(detect.foreign_last(ORDERS[cfg["order"]], system.family() or system.native()))
    return prefs.hierarchy(cfg)


def refresh_sources(cfg: dict) -> list:
    """Rescan managers after setup and update the live source list."""
    global SOURCES, DEFAULT_ORDER
    new = prefs.refresh_sources(cfg)
    SOURCES = prefs.ALL_SOURCES
    DEFAULT_ORDER = SOURCES
    return new
VARIANT_SUFFIXES = index.SUFFIXES
AUR_RPC = "https://aur.archlinux.org/rpc/v5"

CONFIG_PATH = os.path.join(os.environ.get("XDG_CONFIG_HOME", os.path.expanduser("~/.config")), "sunshine-store", "config.json")

# Interests asked on first launch: id, emoji, label, curated apps, AppStream categories.
# The first-run page and the home shelves use the main categories.
INTERESTS = [(c.id, c.emoji, c.label, list(c.winget if WINDOWS else c.featured), list(c.cats))
             for c in categories.CATEGORIES if c.id not in ("fonts", "accessibility")]
# ids saved by versions before 0.6
OLD_INTERESTS = {"web": "internet", "create": "graphics", "study": "office", "code": "development", "tools": "utilities"}


class NoCatalog(Exception):
    """The local catalog has not been built yet."""


@dataclass
class RelGroup:
    """Software related to the one searched for: "Clients & front-ends for Discord", "Fork of Firefox" ..."""
    title: str
    sub: str
    kind: str
    direction: str                 # "in": others point at the anchor; "out": the anchor points at them
    total: int
    entries: list = field(default_factory=list)      # [(App, confidence, evidence, origin)]


class Results(list):
    """Search results (Apps, best first) plus what the catalogue knows around them."""
    related: list
    generation: int
    stale: list

    def __init__(self, apps=()):
        super().__init__(apps)
        self.related, self.generation, self.stale = [], 0, []


@dataclass
class Pkg:
    name: str
    source: str                    # "aur" | "pacman" | "flatpak"
    title: str = ""
    version: str = ""
    desc: str = ""
    installed: bool = False
    votes: int = 0
    popularity: float = 0.0
    url: str = ""
    repo: str = ""
    app_id: str = ""
    maintainer: str = ""
    out_of_date: bool = False
    icon: str = ""                 # absolute path, http(s) URL, or theme icon name
    cats: str = ""
    first_seen: int = 0            # when the catalogue first saw it (0 = indexed before tracking started)

    @property
    def is_new(self) -> bool:
        return bool(self.first_seen) and time.time() - self.first_seen < index.NEW_DAYS * 86400

    @property
    def ident(self) -> str:
        return self.app_id or self.name

    @property
    def label(self) -> str:
        return self.title or self.name

    @property
    def is_variant(self) -> bool:
        return self.name.endswith(VARIANT_SUFFIXES)


@dataclass
class App:
    """One logical application, possibly offered by several sources."""
    key: str
    items: dict = field(default_factory=dict)       # source -> Pkg (best candidate)
    variants: list = field(default_factory=list)    # other AUR packages: -bin, -git, ...

    def pick(self, order=DEFAULT_ORDER) -> Pkg:
        for s in order:
            if s == "aur" and "pacman" in self.items:   # like an AUR helper: the official repositories answer first
                s = "pacman"
            if s in self.items:
                return self.items[s]
        return next(iter(self.items.values()))

    @property
    def installed(self) -> bool:
        return any(p.installed for p in self.items.values())

    @property
    def is_new(self) -> bool:
        return any(p.is_new for p in self.items.values())

    @property
    def label(self) -> str:
        """The software's own name ("Discord"), not the name of whichever package happens to be preferred."""
        for p in self.items.values():
            if p.title:
                return p.title
        return self.pick().label

    @property
    def sources(self):
        return [s for s in SOURCES if s in self.items]

    @property
    def icon(self) -> str:
        for p in self.items.values():
            if p.icon:
                return p.icon
        return ""


# ---------------------------------------------------------------- config
def load_config() -> dict:
    try:
        with open(CONFIG_PATH) as f:
            cfg = json.load(f)
    except (OSError, ValueError):
        cfg = {}
    if isinstance(cfg, dict):
        prefs.adopt_new_sources(cfg)                     # a package manager installed since last time
    return cfg


def save_config(cfg: dict) -> None:
    os.makedirs(os.path.dirname(CONFIG_PATH), exist_ok=True)
    tmp = CONFIG_PATH + ".tmp"
    with open(tmp, "w") as f:
        json.dump(cfg, f, indent=1)
    os.replace(tmp, CONFIG_PATH)


# ---------------------------------------------------------------- background service
UNIT = "uni-catalog.timer"


def _systemctl(*args):
    try:
        return subprocess.run(["systemctl", "--user", *args], capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.SubprocessError):
        return None


def service_enabled() -> bool:
    if WINDOWS:
        return False
    r = _systemctl("is-enabled", UNIT)
    return bool(r and r.stdout.strip() == "enabled")


def set_service(on: bool) -> bool:
    r = _systemctl("enable" if on else "disable", "--now", UNIT)
    return bool(r and r.returncode == 0)


SOURCE_LABEL = {"winget": "winget", "msstore": "Microsoft Store", "aur": "AUR", **native.LABELS, "brew": "Homebrew",
                "npm": "npm", "pnpm": "pnpm", "pip": "PyPI / pip", "flatpak": "Flathub", "appimage": "AppImage", "snap": "Snap"}


def _age(hours) -> str:
    if hours is None:
        return "never"
    if hours < 1:
        return f"{int(hours * 60)} minutes ago"
    return f"{hours:.1f} hours ago" if hours < 48 else f"{hours / 24:.0f} days ago"


def catalog_summary() -> str:
    s = index.status()
    if not s["built"]:
        return "Catalog not built yet."
    ago = "never"
    if s["last_refresh"]:
        ago = _age((time.time() - s["last_refresh"]) / 3600)
    run = "  ·  refreshing in the background…" if s.get("running") else ""
    return f"{s['packages']:,} packages · catalogue generation {s['generation']} · updated {ago} · {s['active_hours']} h of active use since{run}"


def source_lines() -> list:
    """[(state, text)] per source for Settings: available / stale / unavailable with the age of its data."""
    out = []
    for x in index.source_status():
        name = SOURCE_LABEL.get(x["source"], x["source"])
        if x["state"] == "unavailable":
            out.append((x["state"], f"{name}: not indexed yet"))
        else:
            tail = f" — {x['error']}" if x["error"] else ""
            out.append((x["state"], f"{name}: {x['count']:,} records, checked {_age(x['age_hours'])}" + (f" (stale{tail}; still searchable)" if x["state"] == "stale" else "")))
    return out


def stale_notes() -> list:
    return [f"{SOURCE_LABEL.get(x['source'], x['source'])} results are from {_age(x['age_hours'])}" for x in index.source_status() if x["state"] == "stale"]


# ---------------------------------------------------------------- installed state
_cache: dict = {}


def _run(cmd, timeout=45) -> str:
    if WINDOWS:
        return actions.unib.run(cmd, timeout)[1]
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=detect.query_env()).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def winget_programs(fresh: bool = False) -> list:
    """What `winget list` reports. It takes seconds, so the answer is kept for a few minutes."""
    if not WINDOWS:
        return []
    t, v = _cache.get("winget", (0, []))
    if fresh or time.time() - t > 300:
        v = actions.unib._parse_winget_table(_run(["winget", "list", "--accept-source-agreements"], 180))
        _cache["winget"] = (time.time(), v)
    return v


def installed_winget(source: str = "") -> set:
    return {r["Id"] for r in winget_programs() if not source or r.get("Source", "").lower() == source}


def wsl_flatpak() -> bool:
    """Flatpak exists on Windows only inside WSL. Asking takes a moment, so the answer is kept."""
    if "wslfp" not in _cache:
        _cache["wslfp"] = (time.time(), WINDOWS and actions.unib.FlatpakBackend().available())
    return _cache["wslfp"][1]


def msstore_search(query: str) -> list:
    """Live Microsoft Store results as (key, Pkg). The store publishes no index to search offline."""
    if not WINDOWS:
        return []
    have = installed_winget()
    out = []
    for r in actions.unib.MsStoreBackend()._rows(query)[:30]:
        name = r.get("Name") or r["Id"]
        out.append((index.normalize(name), Pkg(name=r["Id"], source="msstore", title=name, repo="Microsoft Store",
                                               version="" if r.get("Version") in (None, "Unknown") else r["Version"],
                                               desc="From the Microsoft Store", installed=r["Id"] in have)))
    return out


def installed_native(fresh=False) -> set:
    """Names of the packages the distribution's own manager has installed."""
    kind = system.native()
    if not kind:
        return set()
    t, v = _cache.get("native", (0, set()))
    if fresh or time.time() - t > 30:
        v = set(_run(["pacman", "-Qq"]).split()) if kind == "pacman" else native.installed(kind)
        _cache["native"] = (time.time(), v)
    return v


def installed_flatpak(fresh=False) -> set:
    if not (wsl_flatpak() if WINDOWS else shutil.which("flatpak")):
        return set()
    t, v = _cache.get("fp", (0, set()))
    if fresh or time.time() - t > 60:
        v = set(_run((["wsl", "-e"] if WINDOWS else []) + ["flatpak", "list", "--app", "--columns=application"]).split())
        _cache["fp"] = (time.time(), v)
    return v


def installed_appimage() -> set:
    return appimage.installed_repos()


def installed_snap() -> set:
    if not shutil.which("snap"):
        return set()
    t, v = _cache.get("snap", (0, set()))
    if time.time() - t > 60:
        v = {l.split()[0] for l in _run(["snap", "list"]).splitlines()[1:] if l.strip()}
        _cache["snap"] = (time.time(), v)
    return v


def language_source_available(source: str) -> bool:
    if source in ("npm", "pnpm"):
        return shutil.which(source) is not None
    if source == "pip":
        import importlib.util
        return shutil.which("pip") is not None or importlib.util.find_spec("pip") is not None
    return False


def language_installed_pkgs() -> list:
    """List packages managed in the user's npm/pnpm prefixes and isolated pip environments."""
    from .. import langpkg
    out = []
    for source in ("npm", "pnpm", "pip"):
        if language_source_available(source):
            for name in sorted(langpkg.installed(source), key=str.casefold):
                out.append(Pkg(name=name, source=source, title=name, installed=True,
                               desc=("Installed in its own virtual environment" if source == "pip" else
                                     f"Installed in the Sunshine Store {source} prefix")))
    return out


def brew_installed_pkgs() -> list:
    if not shutil.which("brew"):
        return []
    out = []
    for kind in ("formula", "cask"):
        _rc, text = actions.unib.run(["brew", "list", f"--{kind}", "--versions"])
        for line in text.splitlines():
            fields = line.split()
            if fields:
                out.append(Pkg(name=fields[0], source="brew", title=fields[0], version=" ".join(fields[1:]),
                               installed=True, repo=f"Homebrew {kind}"))
    return out


def windows_pkgs(fresh: bool = False) -> list:
    """Installed Windows apps/games (Wine, Proton, Steam launchers) as Pkg objects, cached briefly."""
    t, v = _cache.get("win", (0, []))
    if fresh or time.time() - t > 15:
        v = []
        for e in windows.entries():
            kind = {"wine": "Wine", "proton": "Proton", "steam": "Steam"}[e["kind"]]
            v.append(Pkg(name=e["name"], source="wine", title=e["name"], desc=e["comment"] or f"Windows app, runs with {kind}", installed=True,
                         app_id=e["path"], repo=kind, icon=e["icon"], version="", cats="Wine"))
        _cache["win"] = (time.time(), v)
    return v


def refresh_installed():
    if WINDOWS:
        _cache.pop("winget", None)
        _cache.pop("fp", None)
        return
    installed_native(True)
    installed_flatpak(True)
    windows_pkgs(True)


# ---------------------------------------------------------------- rows -> apps
def _pkg(row, hp, hf) -> Pkg:
    src = row["source"]
    if src == "flatpak":
        inst = row["app_id"] in hf
    elif src == "appimage":
        inst = row["app_id"] in installed_appimage()
    elif src == "winget":
        inst = row["name"] in installed_winget()
    else:
        inst = row["name"] in hp
    nm = row["app_id"] and row["name"] or row["name"]
    return Pkg(name=row["name"], source=src, title=row["title"], version=row["version"], desc=row["desc"], installed=inst,
               votes=row["votes"], popularity=row["pop"], url=row["url"], repo=row["repo"], app_id=row["app_id"],
               maintainer=row["maintainer"], out_of_date=bool(row["ood"]), icon=row["icon"], cats=row["cats"],
               first_seen=row["first_seen"] if "first_seen" in row.keys() else 0)


def rows_to_apps(rows, source: str | None = None, limit: int = 150) -> list:
    hp, hf = installed_native(), installed_flatpak()
    groups: dict = {}
    order: list = []
    for r in rows:
        if source and r["source"] != source:
            continue
        p = _pkg(r, hp, hf)
        key = r["ident"] if "ident" in r.keys() else r["key"]          # one card per software identity, not per package name
        app = groups.get(key)
        if app is None:
            app = groups[key] = App(key)
            order.append(key)
        if p.source == "aur" and p.is_variant:
            if len(app.variants) < 20:
                app.variants.append(p)
            continue
        cur = app.items.get(p.source)
        if cur is None or (p.source == "aur" and p.votes > cur.votes):
            app.items[p.source] = p
    out = []
    for k in order:
        a = groups[k]
        if not a.items and a.variants:               # only variants exist: promote the most voted
            best = max(a.variants, key=lambda v: v.votes)
            a.items["aur"] = best
            a.variants.remove(best)
        if a.items:
            out.append(a)
    return out[:limit]


def snap_search(query: str) -> list:
    """Live Snap Store search; only when snapd is installed (there is no bulk catalog to cache)."""
    if not shutil.which("snap"):
        return []
    try:
        url = "https://api.snapcraft.io/v2/snaps/find?fields=title,summary,version,publisher,media&q=" + urllib.parse.quote(query)
        req = urllib.request.Request(url, headers={"Snap-Device-Series": "16", "User-Agent": "sunshine-store"})
        with urllib.request.urlopen(req, timeout=8) as r:
            res = json.load(r).get("results", [])
    except Exception:
        return []
    have = installed_snap()
    out = []
    for x in res[:20]:
        s = x.get("snap", {})
        icon = next((m["url"] for m in s.get("media", []) if m.get("type") == "icon"), "")
        out.append(Pkg(name=x.get("name", ""), source="snap", title=s.get("title", ""), version=x.get("version", "") or "",
                       desc=s.get("summary", ""), installed=x.get("name", "") in have, icon=icon,
                       maintainer=(s.get("publisher") or {}).get("display-name", "")))
    return out


def language_search(query: str, source: str) -> list:
    """Live npm/pnpm/PyPI candidates as (identity, Pkg); PyPI lookup is exact-name only."""
    if not language_source_available(source):
        return []
    from .. import langpkg
    installed = langpkg.installed(source)
    out = []
    for candidate in langpkg.search(source, query):
        name = candidate.ref
        out.append((index.normalize(name), Pkg(name=name, source=source, title=name,
                                               version=candidate.version, desc=candidate.description,
                                               url=candidate.url, installed=name in installed)))
    return out


def brew_search(query: str) -> list:
    """Live formula/cask results from UNI's native Homebrew backend."""
    if not shutil.which("brew"):
        return []
    manager = actions.unib.BrewBackend()
    out = []
    for candidate in manager.search(query)[:30]:
        label = candidate.ref
        kind = "cask" if candidate.remote == "cask" else "formula"
        out.append((f"brew:{kind}:{label}", Pkg(name=label, source="brew", title=label,
                                                version=candidate.version, desc=candidate.description,
                                                url=candidate.url, installed=manager.installed(label),
                                                repo=f"Homebrew {kind}")))
    return out


HEAD_SIZE = 5     # results shown above the relationship groups; exactly these are not repeated inside them
REL_IN = {"client_for": "Clients & front-ends for", "integration_for": "Plugins & integrations for", "fork_of": "Forks & derivatives of"}
REL_OUT = {"client_for": "A client for", "integration_for": "Extends", "fork_of": "A fork of"}


def related_groups(anchors: list, exclude=()) -> list:
    """Typed relationships around software identities as RelGroups. anchors: [(ident, label)]. Identities in `exclude`
    (already in the main results) are left out so the same software never appears twice."""
    label = dict(anchors)
    groups = index.relations_for([i for i, _ in anchors], per_group=10)
    if not groups:
        return []
    others = list(dict.fromkeys(it["other"] for g in groups for it in g["items"] if it["other"] not in exclude))
    apps = {a.key: a for a in rows_to_apps(index.artifacts_of(others, per=6), limit=1000)}
    out = []
    for g in groups:
        entries = [(apps[it["other"]], it["confidence"], it["evidence"], it["origin"]) for it in g["items"] if it["other"] in apps]
        if not entries:
            continue
        who = label.get(g["anchor"], g["anchor"])
        if g["dir"] == "in":
            out.append(RelGroup(f"{REL_IN[g['kind']]} {who}", f"{g['total']} found through {who}", g["kind"], "in", g["total"], entries))
        else:
            out.append(RelGroup(f"{who}: {REL_OUT[g['kind']].lower()}", f"{who} is related to this software", g["kind"], "out", g["total"], entries))
    return out


def search_all(query: str, source: str | None = None) -> Results:
    """Search the local catalogue only (no network, so it is instant even offline). Snap Store results are merged in later by
    snap_extra(), and the result carries relationship groups for the software that matched."""
    if not index.exists():
        raise NoCatalog()
    res = Results(rows_to_apps(index.search(query), source))
    ql = query.lower()
    local = [p for p in windows_pkgs() if ql in p.name.lower()]
    if source in (None, "wine") and local:
        by_key = {a.key: a for a in res}
        front = []
        for p in local:
            k = index.normalize(p.name)
            a = by_key.get(k)
            if a is None:
                a = App(k)
                front.append(a)
            a.items["wine"] = p
        res = Results(front + list(res))
    res.generation = index.generation()
    res.stale = stale_notes()
    # anchors: the software the query names (exact identity / alias), else the best match
    want = identity.slug(query)
    anchors = [(a.key, a.label) for a in res if a.key == want and a.items.keys() - {"wine"}] or \
              [(a.key, a.label) for a in res[:1] if a.items.keys() - {"wine"}]
    try:                                               # the head of the list is what the user sees at once: don't repeat it below
        res.related = related_groups(anchors[:2], exclude={a.key for a in res[:HEAD_SIZE]})
    except Exception:                                  # relationships are an extra; never lose the search results over them
        res.related = []
    return res


def snap_extra(query: str, have_keys: list) -> list:
    """Live Snap Store results for the query, as [(key, Pkg)]; called after the local results are already on screen."""
    out = []
    for p in snap_search(query):
        out.append((index.normalize(p.name), p))
    return out


def resolve(names: list) -> list:
    """Curated names -> Apps in the given order (repo packages preferred over AUR for the same name)."""
    if not index.exists():
        raise NoCatalog()
    rows = index.by_names(names)
    hp, hf = installed_native(), installed_flatpak()
    by_name: dict = {}
    for r in rows:
        cur = by_name.get(r["name_l"])
        if cur is None or (cur["source"] == "aur" and r["source"] != "aur"):
            by_name[r["name_l"]] = r
    apps = []
    for n in names:
        r = by_name.get(n.lower())
        if r is None:
            continue
        a = App(r["ident"])
        a.items[r["source"]] = _pkg(r, hp, hf)
        # also offer the same app from other sources when the catalog has them
        for r2 in index.search(r["key"], 60):
            if r2["ident"] == r["ident"] and r2["source"] not in a.items and not (r2["source"] == "aur" and r2["name"].endswith(VARIANT_SUFFIXES)):
                a.items[r2["source"]] = _pkg(r2, hp, hf)
        apps.append(a)
    return apps


def category_apps(cid: str, sub: str = "", limit: int = 60) -> tuple:
    """(title, [App...]) for a category or one of its subcategories: hand-picked apps, then the catalogue."""
    cid = OLD_INTERESTS.get(cid, cid)
    top, node = categories.get(cid), categories.get(cid, sub)
    if top is None or node is None:
        return cid, []
    apps = [] if sub else resolve(list(top.winget if WINDOWS else top.featured))[:limit]
    seen = {a.key for a in apps}
    cats, prefixes = list(node.cats), [] if WINDOWS else list(node.prefixes)
    if not apps and not cats and not prefixes and not WINDOWS:
        return node.label, []
    rows = index.category(cats, prefixes, limit * 5)
    if WINDOWS and not cats:                       # fonts: winget has only the tag
        rows = [r for r in index.search("font", 400)]
    for a in rows_to_apps(rows, limit=limit * 3):
        if len(apps) >= limit:
            break
        if a.key not in seen:
            seen.add(a.key)
            apps.append(a)
    title = f"{top.emoji}  {top.label}" + (f"  ·  {node.label}" if sub else "")
    return title, apps


def favourite_apps(entries: list) -> list:
    """App cards for the saved favourites that this catalogue still knows."""
    if not entries or not index.exists():
        return []
    rows = []
    for entry in entries[-24:]:
        rows += [r for r in index.search(entry["ref"], 40)
                 if r["source"] == entry["source"] and entry["ref"] in (r["name"], r["app_id"])][:1]
    return rows_to_apps(rows)


def interest_shelf(iid: str, per: int = 10) -> tuple:
    return category_apps(iid, "", per)


def trending_aur(n: int = 12) -> list:
    if not index.exists():
        return []
    return rows_to_apps(index.trending("aur", n * 3), "aur", n)


def trending_source(source: str, n: int = 12) -> list:
    """The most popular apps of one source (Flathub, AppImage ...), for a section of the front page."""
    if not index.exists():
        return []
    return rows_to_apps(index.trending(source, n * 3), source, n)


def related_software(ident: str, label: str) -> list:
    """Relationship groups for one product page (clients, plugins, forks of it; what it is a client or fork of)."""
    if not index.exists():
        return []
    return related_groups([(ident, label)])


def related(base: str) -> list:
    """AUR variants of an app, straight from the catalog: base, base-bin, base-git, base-beta-bin ..."""
    suf = "|".join(re.escape(x.lstrip("-")) for x in VARIANT_SUFFIXES + ("-esr", "-stable", "-lts", "-qt", "-gtk"))
    pat = re.compile(rf"^{re.escape(base)}(-({suf}))*$")
    hp, hf = installed_native(), installed_flatpak()
    out = [_pkg(r, hp, hf) for r in index.search(base, 800) if r["source"] == "aur" and pat.match(r["name"])]
    out.sort(key=lambda p: (p.name != base, p.name.endswith("-git"), p.name.endswith("-bin"), -p.votes, p.name))
    return out[:40]


def live_aur(name: str) -> dict:
    """Fresh votes/version/out-of-date for one AUR package (called when its page opens)."""
    try:
        req = urllib.request.Request(f"{AUR_RPC}/info?arg[]=" + urllib.parse.quote(name), headers={"User-Agent": "sunshine-store"})
        with urllib.request.urlopen(req, timeout=8) as r:
            res = json.load(r).get("results", [])
        if res:
            x = res[0]
            return {"version": x.get("Version", ""), "votes": x.get("NumVotes", 0), "out_of_date": bool(x.get("OutOfDate")),
                    "maintainer": x.get("Maintainer") or "", "popularity": x.get("Popularity", 0.0)}
    except Exception:
        pass
    return {}


# ---------------------------------------------------------------- actions
def run_command_for(p: Pkg) -> str:
    """What to type in a terminal to start the app once installed."""
    if p.source in ("winget", "msstore"):
        return f"Open the Start menu and type: {p.label}"
    if p.source == "flatpak":
        return f"flatpak run {p.app_id}"
    if p.source == "snap":
        return f"snap run {p.name}"
    if p.source == "appimage":
        e = appimage.load().get(p.app_id)
        return f'"{e["path"]}"' if e else f"~/Applications/{p.label.replace(' ', '')}*.AppImage"
    if p.source == "wine":
        for e in windows.entries():
            if e["path"] == p.app_id:
                return windows.run_command(e)
        return "wine start /unix <program.exe>"
    if p.installed:
        kind = system.native()
        if kind and kind != "pacman":
            paths = [f"{p.name} {path}" for path in native.files(kind, p.name)]
        else:
            paths = _run(["pacman", "-Ql", p.name]).splitlines()
        for line in paths:
            parts = line.split(" ", 1)
            if len(parts) == 2 and parts[1].startswith(detect.prefix() + "/bin/") and not parts[1].endswith("/"):
                return os.path.basename(parts[1])
    return p.name




def command_for(p: Pkg, remove: bool = False) -> str:
    if p.source in ("npm", "pnpm", "pip"):
        return f"uni install {p.name} --from {p.source}" if not remove else f"uni remove {p.name} --from {p.source}"
    if p.source == "brew":
        return f"brew {'uninstall' if remove else 'install'} {'--cask ' if p.repo == 'Homebrew cask' else ''}{p.name}"
    if p.source in ("winget", "msstore"):
        return f"winget {'uninstall' if remove else 'install'} --id {p.name} --exact --source {p.source}"
    if p.source == "wine":
        return f'uni winapps remove "{p.app_id}"' if remove else run_command_for(p)
    if p.source == "appimage":
        return f"uni appimage {'remove' if remove else 'install'} {p.app_id}"
    if p.source == "snap":
        return f"sudo snap {'remove' if remove else 'install'} {p.name}"
    if p.source in ("apt", "dnf", "zypper"):
        return f"sudo {p.source} {'remove' if remove else 'install'} {p.name}"
    if p.source == "xbps":
        return f"sudo xbps-{'remove' if remove else 'install -S'} {p.name}"
    if p.source == "pkg":
        return f"pkg {'uninstall' if remove else 'install'} {p.name}"
    if p.source == "pacman":
        return f"sudo pacman -{'Rns' if remove else 'S'} {p.name}"
    if p.source == "aur":
        if remove:
            return f"sudo pacman -Rns {p.name}"
        helper = "paru" if shutil.which("paru") else "yay"
        return " ".join([helper, "-S", *actions.aur_review_flags(helper), p.name])
    return f"flatpak {'uninstall' if remove else 'install flathub'} {p.app_id}"


# ---------------------------------------------------------------- updates (the commands themselves are in actions.py)
def list_updates() -> dict:
    """What can be updated right now: {'pacman': [...], 'aur': [...], 'flatpak': [...]} (lines of 'name old -> new')."""
    if WINDOWS:
        found = {}
        for source in ("winget", "msstore"):
            rows = actions.unib._parse_winget_table(
                _run(["winget", "upgrade", "--source", source, "--accept-source-agreements"], 180))
            found[source] = [f"{r.get('Name', r['Id'])}  {r.get('Version', '')} -> {r.get('Available', '')}"
                             for r in rows if r.get("Available")]
        from .. import langpkg
        for source in ("npm", "pnpm", "pip"):
            if source in system.available_sources():
                found[source] = langpkg.outdated(source)
        return found
    if sys.platform == "darwin":
        found = {"brew": [line.strip() for line in _run(["brew", "outdated"], 90).splitlines() if line.strip()]
                 if shutil.which("brew") else []}
        from .. import langpkg
        for source in ("npm", "pnpm", "pip"):
            if source in system.available_sources():
                found[source] = langpkg.outdated(source)
        return found
    kind = system.native()
    out = {kind or "pacman": [], "aur": [], "flatpak": []}
    if kind == "pacman":
        if shutil.which("checkupdates"):
            out["pacman"] = [l for l in _run(["checkupdates"], 90).splitlines() if l.strip()]
        else:
            out["pacman"] = [l for l in _run(["pacman", "-Qu"], 30).splitlines() if l.strip()]
    elif kind:
        out[kind] = native.updates(kind)
    helper = actions.aur_helper()
    if helper:
        out["aur"] = [l for l in _run([helper, "-Qua"], 90).splitlines() if l.strip()]
    if shutil.which("flatpak"):
        out["flatpak"] = [l.replace("\t", "  ") for l in _run(["flatpak", "remote-ls", "--updates", "--columns=application,version"], 90).splitlines() if l.strip()]
    from .. import langpkg
    for source in ("npm", "pnpm", "pip"):
        if source in system.available_sources():
            out[source] = langpkg.outdated(source)
    return out


# ---------------------------------------------------------------- installed list
def _desktop_entries() -> dict:
    import glob
    out = {}
    for path in glob.glob("/usr/share/applications/*.desktop"):
        icon, hidden, kind = "", False, ""
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                for line in f:
                    if line.startswith("["):
                        if line.strip() != "[Desktop Entry]" and kind:
                            break
                    elif line.startswith("Icon="):
                        icon = line[5:].strip()
                    elif line.startswith(("NoDisplay=true", "Hidden=true")):
                        hidden = True
                    elif line.startswith("Type="):
                        kind = line[5:].strip()
        except OSError:
            continue
        if kind == "Application" and not hidden:
            out[path] = icon
    return out


def _pacman_infos() -> dict:
    infos = {}
    for block in _run(["pacman", "-Qi"], 60).split("\n\n"):
        f = dict(re.findall(r"^(Name|Version|Description)\s*:\s*(.*)$", block, re.M))
        if "Name" in f:
            infos[f["Name"]] = (f.get("Version", ""), f.get("Description", ""))
    return infos


def live_winget(name: str) -> dict:
    """Description, publisher and licence from `winget show`, which the index does not carry."""
    out = _run(["winget", "show", "--id", name, "--exact", "--accept-source-agreements"], 60)
    fields, key = {}, ""
    for line in out.splitlines():
        m = re.match(r"^([A-Z][A-Za-z ]+):\s*(.*)$", line.rstrip())
        if m:
            key = m.group(1)
            fields[key] = m.group(2)
        elif key == "Description" and line.startswith("  "):
            fields[key] = (fields[key] + " " + line.strip()).strip()
    found = {"desc": fields.get("Description", ""), "maintainer": fields.get("Publisher", ""), "url": fields.get("Homepage", "")}
    return {k: v for k, v in found.items() if v}


def list_installed(apps_only: bool = True) -> list:
    if WINDOWS:
        out = []
        for r in winget_programs(True):
            source = r.get("Source", "").lower()
            managed = source in ("winget", "msstore")
            if apps_only and not managed:
                continue
            name = r.get("Name") or r["Id"]
            out.append(Pkg(name=r["Id"], source="msstore" if source == "msstore" else "winget", title=name,
                           version=r.get("Version", ""), installed=True,
                           desc="Updates are handled by winget" if managed else "Not tracked by a package manager"))
        for fid in sorted(installed_flatpak(True)):
            out.append(Pkg(name=fid.rsplit(".", 1)[-1], source="flatpak", app_id=fid, repo="flathub", installed=True))
        out.extend(brew_installed_pkgs())
        out.extend(language_installed_pkgs())
        return sorted(out, key=lambda p: p.label.lower())
    kind = system.native()
    if kind == "pacman":
        infos = _pacman_infos()
        foreign = set(_run(["pacman", "-Qmq"]).split())
        explicit = set(_run(["pacman", "-Qeq"]).split())
    else:
        infos = native.infos(kind) if kind else {}
        foreign = set()
        explicit = native.explicit(kind) if kind else set()
    icons = {}
    if apps_only:
        entries = _desktop_entries()
        if kind == "pacman":
            out = _run(["pacman", "-Qo", *entries.keys()], 60) if entries else ""
            for m in re.finditer(r"^(\S+) is owned by (\S+) ", out, re.M):
                icons.setdefault(m.group(2), entries.get(m.group(1), ""))
        elif kind:
            for name, path in native.owners(kind, list(entries)).items():
                icons.setdefault(name, entries.get(path, ""))
        # Android has no desktop entries, so there every package the user chose is listed
        names = [n for n in sorted(explicit) if n in icons or kind == "pkg"]
    else:
        names = sorted(explicit)
    pkgs = []
    for n in names:
        ver, desc = infos.get(n, ("", ""))
        pkgs.append(Pkg(name=n, source="aur" if n in foreign else kind, installed=True, version=ver, desc=desc, icon=icons.get(n, "")))
    for fid in sorted(installed_flatpak(True)):
        pkgs.append(Pkg(name=fid.rsplit(".", 1)[-1], source="flatpak", app_id=fid, repo="flathub", installed=True, icon=fid))
    for p in windows_pkgs(True):
        pkgs.append(p)
    for repo, e in appimage.load().items():
        pkgs.append(Pkg(name=e.get("name", repo), title=e.get("name", repo), source="appimage", app_id=repo, repo="appimage.github.io",
                        version=e.get("version", ""), installed=True, icon=e.get("icon", "")))
    pkgs.extend(brew_installed_pkgs())
    pkgs.extend(language_installed_pkgs())
    return pkgs
