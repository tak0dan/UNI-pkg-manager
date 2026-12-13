# SPDX-License-Identifier: GPL-3.0-or-later
"""Every setting of the store in one place, plus themes and user profiles as files.

Theme and profile files may come from other people, so reading one is strict: unknown keys are
ignored, every value is checked against its type and range, colours must be #rrggbb (they are
put into the style sheet), and package names must look like package names. A profile can never
carry a command, and loading one installs nothing by itself.
"""
from __future__ import annotations

import json
import os
import re
import sys

from .. import detect
from . import categories, system
from . import themes_extra

WINDOWS = sys.platform == "win32"
SUNSHINE_SITE = "https://tak0dan.github.io/sunshineos-site/"
SUNSHINE_GITHUB = "https://github.com/tak0dan/SunshineOS"
ALL_SOURCES = system.available_sources()   # what this computer can use: its base and the managers found on it
# Every source there is. Saved settings may name any of them, so nothing is lost when a tool is missing for a while.
KNOWN_SOURCES = tuple(dict.fromkeys((*detect.ORDER, "wine")))
DEFAULT_RADIUS = 12
FILE_ONLY = ("show_sunshine_ad",)       # only editing the configuration file changes these
MAX_RADIUS = 24


class PrefsError(Exception):
    pass


# ------------------------------------------------------------------------------------------------ settings
def _bool(v):
    if not isinstance(v, bool):
        raise ValueError
    return v


def _int_between(low, high):
    def check(v):
        if isinstance(v, bool) or not isinstance(v, int) or not low <= v <= high:
            raise ValueError
        return v
    return check


def _choice(*options):
    def check(v):
        if v not in options:
            raise ValueError
        return v
    return check


def _subset(options):
    """A list of distinct known values, in the user's order. Unknown ones (another system's) are dropped."""
    def check(v):
        if not isinstance(v, list):
            raise ValueError
        return list(dict.fromkeys(x for x in v if isinstance(x, str) and x in options))
    return check


def _theme_id(v):
    if not isinstance(v, str) or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,60}", v):
        raise ValueError
    return v


_INTERESTS = tuple(c.id for c in categories.CATEGORIES)

# key -> (default, check)
SETTINGS = {
    "theme": ("sunshine-dusk", _theme_id),
    "radius": (-1, _int_between(-1, MAX_RADIUS)),     # -1: the theme decides
    "opacity": (0, _int_between(0, 100)),            # 0: the theme decides; otherwise percent (40-100)
    "hierarchy": (list(ALL_SOURCES), _subset(KNOWN_SOURCES)),
    "sources": (list(ALL_SOURCES), _subset(KNOWN_SOURCES)),
    "interests": ([], _subset(_INTERESTS)),
    "start_page": ("home", _choice("home", "installed", "updates", "addons", "queue")),
    "show_sunshine_ad": (True, _bool),
    "auto_terminal": (True, _bool),
    "term_height": (300, _int_between(150, 2000)),
    "remember_auth": (True, _bool),
    "fetch_icons": (True, _bool),
    "style_icons": (True, _bool),
    "msstore_search": (True, _bool),
    "check_updates": (True, _bool),
    "layout": ("modern", _theme_id),               # any front end's layout name
    "show_news": (True, _bool),
}


def default(key):
    value = SETTINGS[key][0]
    return list(value) if isinstance(value, list) else value


def adopt_new_sources(cfg: dict) -> list:
    """Append newly found managers to the hierarchy, but leave them switched off."""
    seen = cfg.get("seen_sources")
    if not isinstance(seen, list):
        prior = []
        for key in ("hierarchy", "sources"):
            value = cfg.get(key)
            if isinstance(value, list):
                prior.extend(s for s in value if isinstance(s, str))
        seen = list(dict.fromkeys(prior))
        if not seen:
            cfg["seen_sources"] = list(ALL_SOURCES)
            return []
        cfg["seen_sources"] = seen
    if seen == list(ALL_SOURCES):
        return []
    new = [s for s in ALL_SOURCES if s not in seen]
    if not isinstance(cfg.get("sources"), list):
        cfg["sources"] = list(seen)
    if not isinstance(cfg.get("hierarchy"), list):
        cfg["hierarchy"] = list(seen)
    cfg["hierarchy"] = cfg["hierarchy"] + [s for s in new if s not in cfg["hierarchy"]]
    cfg["seen_sources"] = list(ALL_SOURCES)
    return new


def refresh_sources(cfg: dict) -> list:
    """Rescan managers after setup; new ones join the hierarchy switched off."""
    global ALL_SOURCES
    previous = list(ALL_SOURCES)
    found = tuple(system.available_sources())
    if found == ALL_SOURCES:
        return adopt_new_sources(cfg)
    if not isinstance(cfg.get("sources"), list):
        cfg["sources"] = previous
    if not isinstance(cfg.get("hierarchy"), list):
        cfg["hierarchy"] = previous
    if "seen_sources" not in cfg:
        cfg["seen_sources"] = previous
    ALL_SOURCES = found
    SETTINGS["sources"] = (list(found), _subset(KNOWN_SOURCES))
    SETTINGS["hierarchy"] = (list(found), _subset(KNOWN_SOURCES))
    return adopt_new_sources(cfg)


def get(cfg: dict, key: str):
    """A setting's value, or its default when it is missing or damaged."""
    if key in cfg:
        try:
            return SETTINGS[key][1](cfg[key])
        except ValueError:
            pass
    return default(key)


def clean_settings(data: dict) -> dict:
    """Only the settings that are known and valid."""
    out = {}
    for key, (_default, check) in SETTINGS.items():
        if key in data:
            try:
                out[key] = check(data[key])
            except ValueError:
                pass
    return out


def hierarchy(cfg: dict) -> tuple:
    """Every source of this system in the user's order of preference."""
    chosen = get(cfg, "hierarchy") if "hierarchy" in cfg else []
    every = tuple(chosen) + tuple(s for s in ALL_SOURCES if s not in chosen)
    # A mixed system may deliberately use managers from more than one distribution.
    return every


def reset(cfg: dict) -> None:
    """Back to defaults. The queue and saved themes are the user's data and stay."""
    for key in [*SETTINGS, "order"]:            # favourites, like the queue and themes, are the user's data
        cfg.pop(key, None)


# ------------------------------------------------------------------------------------------------ favourites
def favourites(cfg: dict) -> list:
    """Apps the user marked, newest last, each checked like a profile entry."""
    raw = cfg.get("favourites")
    return [a for a in map(check_app, raw if isinstance(raw, list) else []) if a]


def is_favourite(cfg: dict, source: str, ref: str) -> bool:
    return any((a["source"], a["ref"]) == (source, ref) for a in favourites(cfg))


def toggle_favourite(cfg: dict, source: str, ref: str, label: str) -> bool:
    """True when the app is a favourite afterwards."""
    kept = [a for a in favourites(cfg) if (a["source"], a["ref"]) != (source, ref)]
    added = len(kept) == len(favourites(cfg))
    entry = check_app({"source": source, "ref": ref, "label": label})
    if added and entry:
        kept.append(entry)
    cfg["favourites"] = kept
    return added and entry is not None


# ------------------------------------------------------------------------------------------------ app list as a script
def install_script(apps: list, windows: bool = WINDOWS) -> str:
    """A script that reinstalls a list of apps, for a computer without the store. Every name is
    checked first, so nothing but package names can end up in it."""
    groups: dict = {}
    for entry in apps:
        app = check_app(entry)
        if app:
            groups.setdefault(app["source"], []).append(app["ref"])
    if windows:
        lines = ["# Reinstall my apps (made by Sunshine Store). Review it, then run it in PowerShell."]
        for source in ("winget", "msstore"):
            lines += [f"winget install --id {ref} --exact --source {source} --accept-package-agreements --accept-source-agreements"
                      for ref in sorted(groups.get(source, []))]
    else:
        lines = ["#!/bin/sh", "# Reinstall my apps (made by Sunshine Store). Review it before running."]
        for source, command in (("pacman", "sudo pacman -S --needed"), ("aur", "paru -S --needed"),
                                ("apt", "sudo apt install"), ("dnf", "sudo dnf install"), ("zypper", "sudo zypper install"),
                                ("xbps", "sudo xbps-install -S"), ("pkg", "pkg install"),
                                ("flatpak", "flatpak install flathub")):
            if groups.get(source):
                lines.append(f"{command} " + " ".join(sorted(groups[source])))
        lines += [f"sudo snap install {ref}" for ref in sorted(groups.get("snap", []))]
        lines += [f"uni appimage install {ref}" for ref in sorted(groups.get("appimage", []))]
    return "\n".join(lines) + "\n"


# ------------------------------------------------------------------------------------------------ themes
SKIN_IDS = tuple(w["skin"] for w in themes_extra.WORLDS)
THEME_COLORS = ("bg", "surface", "primary", "secondary", "accent")
_HEX = re.compile(r"#[0-9a-fA-F]{6}")


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:50] or "theme"


def clean_text(value, limit: int = 60) -> str:
    return re.sub(r"[\x00-\x1f<>]+", " ", str(value or "")).strip()[:limit]


def check_theme(data) -> dict:
    if not isinstance(data, dict):
        raise PrefsError("not a theme")
    label = clean_text(data.get("label"), 40)
    if not label:
        raise PrefsError("the theme has no name")
    theme = {"label": label, "id": "user-" + slug(label)}
    for key in THEME_COLORS:
        value = data.get(key)
        if not isinstance(value, str) or not _HEX.fullmatch(value):
            raise PrefsError(f"'{key}' must be a colour such as #1a2b3c")
        theme[key] = value.lower()
    opacity = data.get("opacity", 100)
    if isinstance(opacity, bool) or not isinstance(opacity, int) or not 40 <= opacity <= 100:
        raise PrefsError("'opacity' must be a whole number from 40 to 100")
    theme["opacity"] = opacity
    # A skin is one of the built-in ones, chosen by name: a theme file cannot bring drawing code.
    if data.get("skin") is not None:
        if data["skin"] not in SKIN_IDS:
            raise PrefsError("unknown skin")
        theme["skin"] = data["skin"]
    radius = data.get("radius")
    if radius is not None:
        if isinstance(radius, bool) or not isinstance(radius, int) or not 0 <= radius <= MAX_RADIUS:
            raise PrefsError("'radius' must be a whole number from 0 to 24")
        theme["radius"] = radius
    return theme


def export_theme(theme: dict, path: str) -> None:
    data = {"sunshine_theme": 1, "label": theme.get("label", "My theme"), "opacity": theme.get("opacity", 100),
            **{k: theme[k][:7] for k in THEME_COLORS}, **{k: theme[k] for k in ("skin", "radius") if k in theme}}
    _write(path, data)


def import_theme(path: str) -> dict:
    data = _read(path)
    if data.get("sunshine_theme") != 1:
        raise PrefsError("This is not a Sunshine Store theme file.")
    return check_theme(data)


def user_themes(cfg: dict) -> list:
    """Imported themes. A damaged entry is skipped, never shown."""
    out = []
    for entry in cfg.get("themes", []) if isinstance(cfg.get("themes"), list) else []:
        try:
            out.append(check_theme(entry))
        except PrefsError:
            continue
    return out


def add_theme(cfg: dict, theme: dict) -> None:
    cfg["themes"] = [t for t in user_themes(cfg) if t["id"] != theme["id"]] + [theme]


def delete_theme(cfg: dict, theme_id: str) -> None:
    cfg["themes"] = [t for t in user_themes(cfg) if t["id"] != theme_id]


# ------------------------------------------------------------------------------------------------ profiles
_APP_REF = {
    "pacman": r"[a-zA-Z0-9@_+][a-zA-Z0-9@._+-]{0,127}",
    "aur": r"[a-zA-Z0-9@_+][a-zA-Z0-9@._+-]{0,127}",
    "apt": r"[a-z0-9][a-z0-9.+-]{0,127}",
    "dnf": r"[a-zA-Z0-9][a-zA-Z0-9._+-]{0,127}",
    "zypper": r"[a-zA-Z0-9][a-zA-Z0-9._+-]{0,127}",
    "xbps": r"[a-zA-Z0-9][a-zA-Z0-9._+-]{0,127}",
    "pkg": r"[a-z0-9][a-z0-9.+-]{0,127}",
    "snap": r"[a-z0-9][a-z0-9-]{0,63}",
    "flatpak": r"[A-Za-z_][A-Za-z0-9_-]*(\.[A-Za-z0-9_-]+){2,}",
    "appimage": r"[A-Za-z0-9][A-Za-z0-9_.-]*/[A-Za-z0-9][A-Za-z0-9_.-]*",
    "winget": r"[A-Za-z0-9][A-Za-z0-9._+-]{0,127}",
    "msstore": r"[A-Z0-9]{10,16}",
}
MAX_APPS = 3000


def check_app(entry) -> dict | None:
    if not isinstance(entry, dict):
        return None
    source, ref = entry.get("source"), entry.get("ref")
    if source not in _APP_REF or not isinstance(ref, str) or not re.fullmatch(_APP_REF[source], ref):
        return None
    return {"source": source, "ref": ref, "label": clean_text(entry.get("label")) or ref}


def make_profile(name: str, cfg: dict, apps: list) -> dict:
    name = clean_text(name, 40)
    if not name:
        raise PrefsError("Give the profile a name.")
    settings = {key: get(cfg, key) for key in SETTINGS}
    settings["hierarchy"] = list(hierarchy(cfg))
    unique = {}
    for entry in apps:
        app = check_app(entry)
        if app:
            unique[(app["source"], app["ref"])] = app
    return {"sunshine_profile": 1, "name": name, "system": "windows" if WINDOWS else "linux", "settings": settings,
            "themes": user_themes(cfg), "apps": sorted(unique.values(), key=lambda a: (a["source"], a["ref"].lower()))}


def check_profile(data) -> dict:
    if not isinstance(data, dict) or data.get("sunshine_profile") != 1:
        raise PrefsError("This is not a Sunshine Store profile.")
    name = clean_text(data.get("name"), 40)
    if not name:
        raise PrefsError("the profile has no name")
    settings, themes_, apps = data.get("settings"), data.get("themes", []), data.get("apps", [])
    if not isinstance(settings, dict) or not isinstance(themes_, list) or not isinstance(apps, list) or len(apps) > MAX_APPS:
        raise PrefsError("the profile is damaged")
    kept = [a for a in map(check_app, apps) if a]
    return {"sunshine_profile": 1, "name": name, "system": "windows" if data.get("system") == "windows" else "linux",
            "settings": clean_settings(settings), "themes": user_themes({"themes": themes_}), "apps": kept,
            "skipped": len(apps) - len(kept)}


def profiles_dir(config_path: str) -> str:
    return os.path.join(os.path.dirname(config_path), "profiles")


def save_profile(profile: dict, folder: str) -> str:
    path = os.path.join(folder, slug(profile["name"]) + ".json")
    export_profile(profile, path)
    return path


def export_profile(profile: dict, path: str) -> None:
    _write(path, {k: v for k, v in profile.items() if k != "skipped"})


def import_profile(path: str) -> dict:
    return check_profile(_read(path))


def list_profiles(folder: str) -> list:
    """[(path, profile)] for every readable saved profile, by name."""
    out = []
    try:
        names = os.listdir(folder)
    except OSError:
        return out
    for name in names:
        if name.endswith(".json"):
            path = os.path.join(folder, name)
            try:
                out.append((path, import_profile(path)))
            except PrefsError:
                continue
    return sorted(out, key=lambda item: item[1]["name"].lower())


def apply_profile(cfg: dict, profile: dict) -> None:
    """Take over the profile's settings and themes. Programs are not touched here."""
    kept = {key: cfg[key] for key in FILE_ONLY if key in cfg}
    reset(cfg)
    cfg.update({k: v for k, v in profile["settings"].items() if k not in FILE_ONLY})
    cfg.update(kept)
    for theme in profile["themes"]:
        add_theme(cfg, theme)
    cfg["onboarded"] = True


def missing_apps(profile: dict, installed: set) -> tuple:
    """(apps to offer for install, apps this system cannot install). `installed` holds (source, ref)."""
    missing, foreign = [], []
    for app in profile["apps"]:
        if app["source"] not in ALL_SOURCES:
            foreign.append(app)
        elif (app["source"], app["ref"]) not in installed:
            missing.append(app)
    return missing, foreign


def _write(path: str, data: dict) -> None:
    try:
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
        os.replace(tmp, path)
    except OSError as exc:
        raise PrefsError(f"Cannot write {path}: {exc}") from exc


def _read(path: str) -> dict:
    try:
        if os.path.getsize(path) > 2 * 1024 * 1024:
            raise PrefsError("The file is too large to be a theme or profile.")
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError) as exc:
        raise PrefsError(f"Cannot read {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise PrefsError("The file does not hold a theme or profile.")
    return data
