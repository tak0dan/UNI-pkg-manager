"""What can be updated, as structured items, one report per source. A source that fails is
reported as failed and never reads as "up to date".

    check(backends, native=...) -> [Report]      live, read-only queries
    cached() -> ([Report], checked)              the last check
    guard(sections, backends) -> (sections, notes, ok)   "update everything" without what the rules hide
"""

from __future__ import annotations

import json
import os
import re
import shutil
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass, field
from datetime import date

from .. import backends as unib
from .. import config, detect
from ..backends import BackendError, Step
from . import files, preview, rules as unirules


@dataclass
class Item:
    source: str
    name: str
    old: str = ""
    new: str = ""
    flags: list[str] = field(default_factory=list)  # native-hold, version-unknown, needs-root, needs-review


@dataclass
class Report:
    source: str
    ok: bool
    items: list[Item] = field(default_factory=list)
    error: str = ""
    seconds: float = 0.0
    supported: bool = True  # False: uni has no way to list this source's updates (still not "up to date")


def _ask(backend, argv: list[str], ok: tuple = (0,), empty: tuple = (), timeout: int = 180) -> str:
    """Output of a listing command. `empty`: exit codes that, with no output, mean nothing to update."""
    rc, out = unib.run(argv, timeout)
    if rc in empty and not out.strip():
        return ""
    if rc not in ok:
        raise BackendError(backend.id, f"'{' '.join(argv[:3])}' failed (exit {rc})")
    return out


_ARROW = re.compile(r"^(\S+) (\S+) -> (\S+)(.*)$")


def parse_arrows(source: str, out: str) -> list[Item]:
    items = []
    for line in out.splitlines():
        m = _ARROW.match(line.strip())
        if m:
            flags = ["native-hold"] if "ignored" in m[4] else []
            if source == "aur":
                flags.append("needs-review")
                if m[1].endswith(("-git", "-svn", "-hg", "-bzr")):
                    flags.append("version-unknown")
            items.append(Item(source, m[1], m[2], m[3], flags))
    return items


def _pacman(b):
    if shutil.which("checkupdates"):
        return parse_arrows("pacman", _ask(b, ["checkupdates"], ok=(0,), empty=(2,)))
    return parse_arrows("pacman", _ask(b, ["pacman", "-Qu"], empty=(1,)))


def _aur(b):
    return parse_arrows("aur", _ask(b, [b.binary, "-Qua"], empty=(1,)))


_APT = re.compile(r"^([^/\s]+)/\S+ (\S+) \S+ \[upgradable from: (\S+?)\]")


def parse_apt(source: str, out: str, held: set[str] = frozenset()) -> list[Item]:
    return [Item(source, m[1], m[3], m[2], ["native-hold"] if m[1] in held else [])
            for m in map(_APT.match, out.splitlines()) if m]


def _apt(b):
    held = set(unib.run(["apt-mark", "showhold"])[1].split())
    return parse_apt(b.id, _ask(b, ["apt", "list", "--upgradable"]), held)


def parse_dnf(out: str) -> list[tuple[str, str]]:
    found = []
    for line in out.splitlines():
        if line.startswith("Obsoleting"):
            break
        parts = line.split()
        if len(parts) == 3 and "." in parts[0] and not line[0].isspace():
            found.append((parts[0].rsplit(".", 1)[0], parts[1]))
    return found


def _dnf(b):
    found = parse_dnf(_ask(b, ["dnf", "-q", "check-update"], ok=(0, 100)))
    if not found:
        return []
    _, out = unib.run(["rpm", "-q", "--qf", "%{NAME}\t%{VERSION}-%{RELEASE}\n", "--", *[n for n, _ in found]])
    have = dict(line.split("\t", 1) for line in out.splitlines() if "\t" in line)
    return [Item("dnf", name, have.get(name, ""), new) for name, new in found]


def parse_zypper(out: str) -> list[Item]:
    items = []
    for line in out.splitlines():
        parts = [p.strip() for p in line.split("|")]
        if len(parts) >= 5 and parts[0] == "v":
            items.append(Item("zypper", parts[2], parts[3], parts[4]))
    return items


def _zypper(b):
    return parse_zypper(_ask(b, ["zypper", "--non-interactive", "list-updates"]))


def _xbps(b):
    out = _ask(b, ["xbps-install", "-un"])  # -n without -S: nothing is synced or changed
    items = []
    for change in preview.parse_xbps_dry_run(out):
        if change.action == "upgrade":
            rc, have = unib.run(["xbps-query", "-p", "pkgver", change.name])
            old = unib.split_pkgver(have.strip())[1] if rc == 0 and have.strip() else ""
            items.append(Item("xbps", change.name, old, change.new))
    return items


def _tabbed(out: str) -> dict[str, str]:
    rows = [line.split("\t") for line in out.splitlines()]
    return {r[0].strip(): r[1].strip() for r in rows if len(r) >= 2 and r[0].strip() != "Application ID"}


def _flatpak(b):
    new = _tabbed(_ask(b, b.cmd(["flatpak", "remote-ls", "--updates", "--columns=application,version"])))
    have = _tabbed(unib.run(b.cmd(["flatpak", "list", "--columns=application,version"]))[1]) if new else {}
    return [Item("flatpak", ref, have.get(ref, ""), version) for ref, version in new.items()]


def _columns(out: str) -> dict[str, str]:
    """Name and version of a table with a header line."""
    return {p[0]: p[1] for p in (line.split() for line in out.splitlines()[1:]) if len(p) >= 2}


def _snap(b):
    new = _columns(_ask(b, b.cmd(["snap", "refresh", "--list"])))
    have = _columns(unib.run(b.cmd(["snap", "list"]))[1]) if new else {}
    return [Item("snap", name, have.get(name, ""), version) for name, version in new.items()]


def _brew(b):
    out = _ask(b, ["brew", "outdated", "--json=v2"])
    try:
        data = json.loads(out)
        return [Item("brew", r["name"], (r.get("installed_versions") or [""])[-1], r.get("current_version", ""),
                     ["native-hold"] if r.get("pinned") else [])
                for r in [*data.get("formulae", []), *data.get("casks", [])]]
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise BackendError("brew", f"cannot read what brew answered ({exc})") from exc


def _winget(b):
    out = _ask(b, ["winget", "upgrade", "--source", b.source_name, "--accept-source-agreements"],
               ok=(0, *unib.WINGET_NOTHING_TO_DO))
    return [Item(b.id, r["Id"], r.get("Version", ""), r["Available"])
            for r in unib._parse_winget_table(out) if r.get("Available")]


def _choco(b):
    rows = [line.split("|") for line in _ask(b, ["choco", "outdated", "-r"], ok=(0, 2)).splitlines()]
    return [Item("choco", r[0], r[1], r[2], ["native-hold"] if r[3].strip() == "true" else [])
            for r in rows if len(r) == 4]


def _language(b):
    return [Item(b.id, name, old, new) for name, old, new in b.outdated()]


LISTERS = {"pacman": _pacman, "aur": _aur, "paru": _aur, "yay": _aur, "apt": _apt, "pkg": _apt, "dnf": _dnf,
           "zypper": _zypper, "xbps": _xbps, "flatpak": _flatpak, "snap": _snap, "brew": _brew,
           "winget": _winget, "msstore": _winget, "choco": _choco,
           **{source: _language for source in detect.LANGUAGE_SOURCES}}
ROOT = ("pacman", "apt", "dnf", "zypper", "xbps", "snap")


def selected(available: dict, native: str | None, only: list[str] | None = None) -> list[str]:
    """The sources "everything" means: the same choice `uni update` makes."""
    chosen = []
    for sid in detect.ordered(available, native):
        if sid in ("paru", "yay", "appimage") or (only and sid not in only):
            continue
        if not only and detect.is_foreign(sid, native):
            continue
        if sid in detect.LANGUAGE_SOURCES and not (only or available[sid].options.get("enabled")):
            continue
        chosen.append(sid)
    return chosen


def with_helper(available: dict, native: str | None) -> dict:
    """The sources, plus the AUR when pacman is the system and a helper is installed but not listed."""
    if "aur" in available or "pacman" not in available or native != "pacman":
        return available
    helper = next((h for h in ("paru", "yay") if shutil.which(h)), None)
    return {**available, "aur": unib.AurBackend({"helper": helper})} if helper else available


def check_source(backend) -> Report:
    started = time.monotonic()
    report = Report(backend.id, True)
    try:
        if backend.id not in LISTERS:
            report.supported = False
            raise BackendError(backend.id, "uni cannot list updates for this source")
        report.items = LISTERS[backend.id](backend)
        if backend.id in ROOT:
            for item in report.items:
                item.flags.append("needs-root")
        report.items.sort(key=lambda i: i.name.lower())
    except (BackendError, OSError, ValueError, KeyError) as exc:
        report.ok, report.error = False, preview.clean(str(exc))
    report.seconds = round(time.monotonic() - started, 2)
    return report


def check(available: dict, native: str | None, only: list[str] | None = None, on_report=None) -> list[Report]:
    """Every selected source at once; `on_report` hears each as it answers. The result is cached."""
    available = with_helper(available, native)
    sources = selected(available, native, only)
    done: dict[str, Report] = {}
    if sources:
        with ThreadPoolExecutor(len(sources)) as pool:
            for future in as_completed([pool.submit(check_source, available[s]) for s in sources]):
                report = future.result()
                done[report.source] = report
                if on_report:
                    on_report(report)
    reports = [done[s] for s in sources]
    if not only:
        try:
            files.save(cache_path(), "updates", {"checked": time.time(), "reports": [asdict(r) for r in reports]})
        except (OSError, files.FileError):
            pass  # the cache is a convenience
    return reports


def cache_path():
    return config.state_dir() / "updates.json"


def cached() -> tuple[list[Report], float]:
    """([], 0) when there is no usable cache."""
    try:
        data = files.load(cache_path(), "updates")
        if not data:
            return [], 0.0
        return ([Report(**{**r, "items": [Item(**i) for i in r["items"]]}) for r in data["reports"]],
                float(data["checked"]))
    except (files.FileError, KeyError, TypeError, ValueError):
        return [], 0.0


def pending(available: dict, sources: list[str], once: frozenset = frozenset()) -> preview.Summary:
    """The transaction summary of "update": what each source would upgrade, rules applied. apt can
    also name what comes in and goes out with it; for the rest only the pending packages are known."""
    summary = preview.Summary()
    try:
        rules = unirules.load()
    except unirules.RulesError as exc:
        summary.notes.append(str(exc))
        return summary
    hidden_total, total = 0, 0
    for sid in sources:
        backend = available.get(sid)
        if backend is None:
            continue
        report = check_source(backend)
        if not report.ok:
            summary.incomplete.append(sid)
            summary.notes.append(f"could not list the updates of {sid}: {report.error}")
            continue
        offered, hidden = unirules.apply(report.items, rules, date.today(), once)
        hidden_total += len(hidden)
        # apt's own simulation is exact, but knows nothing of the rules
        asked = preview.FULL[sid]("upgrade", [], frozenset()) if sid in ("apt", "pkg") and not hidden else None
        if asked is not None:
            summary.changes += asked[0]
            total = None if total is None or asked[1] is None else total + asked[1]
            continue
        summary.changes += [preview.Change("upgrade", sid, i.name, i.old, i.new) for i in offered]
        if offered:
            summary.incomplete.append(sid)
    summary.download = None if summary.incomplete else total
    if hidden_total:
        summary.notes.append(f"{hidden_total} update(s) hidden by rules (uni updates)")
    return summary


# ------------------------------------------------------------------------------- update without what is hidden
ROLLING = ("pacman", "xbps")


def hidden_names(backend, rules: list, once: frozenset = frozenset()):
    """(offered items, excluded names) for one source, or None when no rule touches it.
    Raises BackendError when rules apply and the source cannot say what it offers."""
    sid = unirules.source_id(backend.id)
    today = date.today()
    ruled = {r.name for r in rules if r.source == sid and not r.expired(today) and (sid, r.name) not in once}
    if not ruled:
        return None
    report = check_source(backend)
    if not report.ok:
        raise BackendError(backend.id, f"{report.error}; not updating, because rules hold packages of this source")
    offered, hidden = unirules.apply(report.items, rules, today, once)
    # shortcut: a refresh inside the update can bring a version newer than the one judged here; pin
    # versions per manager if level rules must be exact on rolling systems.
    excluded = {i.name for i, _ in hidden} | (ruled - {i.name for i in offered})
    if not excluded:
        return None
    bad = [n for n in excluded | {i.name for i in offered} if not unirules.NAME.fullmatch(n)]
    if bad:
        raise BackendError(backend.id, f"unexpected package name {preview.clean(bad[0])!r}; not updating")
    return offered, sorted(excluded)


def restrict(backend, steps: list[Step], offered: list[Item], excluded: list[str], yes: bool) -> list[Step]:
    """The update steps of one source, changed so that nothing in `excluded` is updated."""
    sid = backend.id
    y = [("-y" if sid != "zypper" else "--non-interactive")] if yes else []
    names = [i.name for i in offered]
    joined = ",".join(excluded)
    extend = lambda mark, extra: [Step(s.argv + extra, s.root, s.label, s.interactive, s.fallback, s.ok_codes)  # noqa: E731
                                  if mark in s.argv else s for s in steps]
    if sid == "pacman":
        return extend("-Syu", ["--ignore", joined])
    if sid in ("aur", "paru", "yay"):
        return extend("-Sua", ["--ignore", joined])
    if sid == "dnf":
        return extend("upgrade", [f"--exclude={joined}"])
    if sid == "choco":
        return extend("upgrade", [f"--except={joined}"])
    # The rest cannot exclude, so exactly the offered packages are named. Naming none would mean all.
    interactive = not yes
    if sid == "apt":
        # shortcut: apt may still upgrade a ruled package when a listed one requires the newer one; use a
        # temporary apt preferences file through a typed helper field if that ever bites.
        refresh = [s for s in steps if "update" in s.argv]
        pinned = [f"{i.name}={i.new}" for i in offered if unirules.VERSION.fullmatch(i.new)]
        return refresh + [Step(["apt", "install", "--only-upgrade", *y, "--", *pinned], True,
                               interactive=interactive)] if pinned else []
    if sid == "pkg":
        return [Step(["pkg", "install", *y, *names], interactive=interactive)] if names else []
    if not names:
        return []
    if sid == "zypper":
        refresh = [s for s in steps if "refresh" in s.argv]
        return refresh + [Step(["zypper", *y, "update", "--", *names], True, interactive=interactive)]
    if sid == "xbps":
        return [Step(["xbps-install", "-S", "-u", *y, *names], True, interactive=interactive)]
    if sid == "flatpak":
        return [backend.step(["flatpak", "update", *y, *names], backend.windows(), interactive=interactive)]
    if sid == "snap":
        return [backend.step(["snap", "refresh", *names], True)]
    if sid == "brew":
        return [Step(["brew", "update"]), Step(["brew", "upgrade", *names])]
    if sid in ("winget", "msstore"):
        return [Step(["winget", "upgrade", "--id", n, "--exact", "--source", sid, *(["--silent"] if yes else []),
                      "--accept-package-agreements", "--accept-source-agreements"],
                     ok_codes=unib.WINGET_NOTHING_TO_DO) for n in names]
    if sid in ("npm", "pnpm"):
        return backend.install([unib.Candidate(sid, i.name, pin=i.new) for i in offered], yes)
    if sid == "pip":
        pipx = backend._pipx_listing()
        return [Step(["pipx", "upgrade", i.name]) if i.name in pipx
                else Step(backend._pip("install", "--upgrade", "--", f"{i.name}=={i.new}")) for i in offered]
    return []


def guard(found: list[tuple[str, list[Step]]], available: dict, yes: bool = False,
          once: frozenset = frozenset()) -> tuple[list[tuple[str, list[Step]]], list[str], bool]:
    """Apply the update rules to `update.sections`: (sections, notes, ok). A source that cannot be
    guarded is left out, and ok is then False."""
    try:
        rules = unirules.load()
    except unirules.RulesError as exc:
        return [], [f"nothing is updated: {exc}"], False
    if not rules:
        return found, [], True
    kept, notes, ok = [], [], True
    for sid, steps in found:
        # `update.sections` adds the AUR step even when no AUR backend is configured
        backend = available.get(sid) or unib.AurBackend({"helper": steps[0].argv[0]})
        try:
            held = hidden_names(backend, rules, once)
            if held:
                offered, excluded = held
                steps = restrict(backend, steps, offered, excluded, yes)
                notes.append(f"{sid}: not updating {', '.join(excluded)} (uni rules list)")
                if sid in ROLLING:
                    notes.append(f"{sid}: holding packages on a rolling system risks a partial upgrade")
        except (BackendError, OSError, ValueError) as exc:
            notes.append(f"left out: {exc}")
            ok = False
            continue
        if steps:
            kept.append((sid, steps))
    return kept, notes, ok
