"""A pretend machine for resolver tests.

The backends are the real classes, so plans hold the real native command lines; only their
*questions* (query, search, installed) are answered from memory. Nothing runs and nothing is
fetched: Repology is off unless a test hands in its own answers.
"""
from __future__ import annotations

import copy
import tempfile
from pathlib import Path

from uni import appstream, backends, config, frontends, planner, repology, resolver
from uni.backends import BackendError
from uni.model import Candidate

CLASSES = {
    "pacman": backends.PacmanBackend, "apt": backends.AptBackend, "dnf": backends.DnfBackend,
    "zypper": backends.ZypperBackend, "flatpak": backends.FlatpakBackend, "snap": backends.SnapBackend,
    "nix": backends.NixBackend, "winget": backends.WingetBackend, "msstore": backends.MsStoreBackend,
    "choco": backends.ChocoBackend, "scoop": backends.ScoopBackend, "brew": backends.BrewBackend,
    "appimage": backends.AppImageBackend, "aur": backends.AurBackend,
    "npm": backends.NpmBackend, "pnpm": backends.PnpmBackend, "pip": backends.PipBackend,
}
SHIPPED = resolver.PackageDB.load([resolver.DATA_PACKAGES])


class _NoIndex:
    def get(self, name):
        return None


def fake(source: str, packages=(), installed=(), offline=False):
    """`packages`: names, or Candidate objects, that the source has."""
    table: dict[str, list[Candidate]] = {}
    for item in packages:
        if isinstance(item, str):
            kind = "flathub" if source == "flatpak" else None
            if item.startswith("cask:"):
                item, kind = item[5:], "cask"
            item = Candidate(source, item, "1.0", remote=kind)
        table.setdefault(item.ref, []).append(item)
    base = CLASSES[source]

    class Fake(base):
        asked: list = []

        def query(self, name):
            self.asked.append(name)
            if offline:
                raise BackendError(self.id, "could not be reached")
            if source in ("winget", "choco", "scoop"):
                return [c for ref, cs in table.items() if ref.casefold() == name.casefold() for c in cs]
            return list(table.get(name, []))

        def search(self, term):
            return [c for ref, cs in table.items() if term.lower() in ref.lower() for c in cs]

        def installed(self, ref):
            return ref in installed

    if base is backends.AurBackend:
        backend = Fake({"helper": "paru"})
    elif base is backends.NixBackend:
        backend = Fake(index=_NoIndex())
    else:
        backend = Fake()
    backend.asked = []
    return backend


def world(native: str, order: list[str], packages: dict[str, list] | None = None, db=None, stream=None,
          pins=None, repo=None, installed=None, offline=()):
    """A resolver context: `order` is the user's priority list, first is highest."""
    packages = packages or {}
    cfg = copy.deepcopy(config.DEFAULTS)
    cfg["safety"]["snapper"] = False
    cfg["sources"] = {("native" if sid == native else sid): {"enabled": True, "priority": n}
                      for n, sid in enumerate(order, 1)}
    cfg["pins"] = pins or {}
    made = {sid: fake(sid, packages.get(sid, ()), (installed or {}).get(sid, ()), sid in offline)
            for sid in dict.fromkeys([*order, *packages])}
    repo = repo or repology.Repology(False, Path(tempfile.mkdtemp()), 1)
    return resolver.Context(cfg, made, native, db if db is not None else SHIPPED, repo,
                            stream or appstream.AppStream())


def catalogue(source: str) -> list[str]:
    """Every name the shipped table says `source` has (primary names and variants)."""
    keys = [source] + (["cask"] if source == "brew" else [])
    out = []
    for table in (SHIPPED.aliases, SHIPPED.variants):
        for per in table.values():
            for key in keys:
                out += [("cask:" + n if key == "cask" else n) for n in per.get(key, [])]
    return list(dict.fromkeys(out))


def run(ctx, line: str):
    """Plan a command line such as 'apt install firefox'. Returns (intent, draft, plan or None)."""
    syntax, *args = line.split()
    parse_ctx = frontends.ParseCtx(
        known_sources=frozenset(ctx.cfg["sources"]) | frozenset(ctx.backends) | frozenset(frontends.SOURCE_FLAGS),
        remotes=lambda: set())
    intent = frontends.parse(syntax, args, parse_ctx)
    draft = planner.draft(intent, ctx)
    if not draft.ok or draft.ties() or draft.forks():
        return intent, draft, None
    plan = planner.finalize(draft, [planner.default_choice(r) for r in draft.resolutions], ctx, ctx.cfg,
                            assume_yes=intent.yes)
    return intent, draft, plan
