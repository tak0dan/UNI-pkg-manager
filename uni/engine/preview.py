"""What a transaction would do, asked before it runs. Read-only queries only: nothing here needs
root, refreshes a repository or changes the system.

    summarize("install", [("pacman", "firefox")], backends) -> Summary

pacman, apt and xbps can say everything that would change. Other sources list what was asked for
and are marked incomplete: a summary never claims more than the manager told it.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field

from .. import backends as unib


@dataclass
class Change:
    action: str  # install | upgrade | downgrade | reinstall | remove
    source: str
    name: str
    old: str = ""
    new: str = ""
    size: int | None = None  # download size in bytes, when the manager says


@dataclass
class Summary:
    changes: list[Change] = field(default_factory=list)
    incomplete: list[str] = field(default_factory=list)  # sources that could not say everything
    notes: list[str] = field(default_factory=list)
    download: int | None = None  # total, only when known for every source that downloads

    def to_dict(self) -> dict:
        return asdict(self)

    def render(self) -> list[str]:
        if not self.changes and not self.notes:
            return []
        lines = ["Summary"]
        for action in ("install", "upgrade", "downgrade", "reinstall", "remove"):
            rows = [c for c in self.changes if c.action == action]
            if not rows:
                continue
            lines.append(f"  to {action} ({len(rows)}):")
            for c in rows:
                version = f"{c.old} -> {c.new}" if c.old and c.new and c.old != c.new else (c.new or c.old)
                size = f"  {human(c.size)}" if c.size else ""
                lines.append(clean(f"    {c.source:<8} {c.name} {version}{size}".rstrip()))
        lines.append("  download: " + ("unknown" if self.download is None else human(self.download)))
        if self.incomplete:
            lines.append(f"  incomplete for {', '.join(self.incomplete)}: dependencies and other changes "
                         "may not be listed")
        lines += [f"  {clean(n)}" for n in self.notes]
        return lines


def clean(text: str) -> str:
    """Names and versions come from outside: no control characters reach the terminal."""
    return "".join(ch for ch in text if ch.isprintable())


def human(size: int) -> str:
    value = float(size)
    for unit in ("B", "KiB", "MiB", "GiB"):
        if value < 1024 or unit == "GiB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return str(size)


def safe_name(name: str) -> bool:
    return bool(name) and not name.startswith("-") and not any(ch.isspace() or not ch.isprintable() for ch in name)


def _action(old: str, new: str) -> str:
    if not old:
        return "install"
    return "reinstall" if old == new else "upgrade"


def _pacman_installed(names: list[str]) -> dict[str, str]:
    _, out = unib.run(["pacman", "-Q", "--", *names])  # exits 1 when one is missing, the rest are listed
    return dict(line.split(None, 1) for line in out.splitlines() if len(line.split()) == 2)


def _pacman(op, names, flags):
    fmt = ["--print", "--print-format", "%n %v %s"]
    if op == "remove":
        letters = ("s" if "cascade" in flags else "") + \
                  ("dd" if "nocheck" in flags else "d" if "nodeps" in flags else "")
        rc, out = unib.run(["pacman", "-R" + letters, *fmt, "--", *names])
    else:
        rc, out = unib.run(["pacman", "-S", *fmt, "--", *names])
    if rc:
        return None
    rows = [p for p in (line.split() for line in out.splitlines()) if len(p) == 3 and p[2].isdigit()]
    if not rows:
        return None
    have = _pacman_installed([r[0] for r in rows])
    if op == "remove":
        return [Change("remove", "pacman", n, old=v) for n, v, _ in rows], 0
    changes = [Change(_action(have.get(n, ""), v), "pacman", n, have.get(n, ""), v, int(s)) for n, v, s in rows]
    return changes, sum(c.size for c in changes)


# "Inst name [old] (new Debian:12 [amd64])", "Remv name [old]"
_APT_LINE = re.compile(r"^(Inst|Remv|Purg) (\S+)(?: \[([^\]]*)\])?(?: \((\S+))?")
_APT_URI = re.compile(r"^'[^']*' (\S+) (\d+)")


def parse_apt_simulation(out: str, source: str = "apt") -> list[Change]:
    changes = []
    for line in out.splitlines():
        m = _APT_LINE.match(line)
        if not m:
            continue
        verb, name, old, new = m.groups()
        if verb == "Inst":
            changes.append(Change(_action(old or "", new or ""), source, name, old or "", new or ""))
        else:
            changes.append(Change("remove", source, name, old=old or new or ""))
    return changes


def _apt(op, names, flags, source="apt"):
    verb = "install" if op != "remove" else ("purge" if "purge" in flags else "remove")
    if op == "upgrade":
        argv = ["upgrade"]
    else:
        argv = [verb, "--", *names]
    rc, out = unib.run(["apt-get", "-s", *argv])
    if rc:
        return None
    changes = parse_apt_simulation(out, source)
    if op == "remove":
        return changes, 0
    rc, uris = unib.run(["apt-get", "-qq", "--print-uris", *argv])
    if rc:
        return changes, None
    sizes = {m[1].split("_")[0]: int(m[2]) for m in map(_APT_URI.match, uris.splitlines()) if m}
    for c in changes:
        c.size = sizes.get(c.name.split(":")[0])
    return changes, sum(sizes.values())


def parse_xbps_dry_run(out: str) -> list[Change]:
    """"pkgver action arch repository installed-size download-size"."""
    changes = []
    for line in out.splitlines():
        parts = line.split()
        if len(parts) < 2 or parts[1] not in ("install", "update", "reinstall", "downgrade", "remove"):
            continue
        name, version = unib.split_pkgver(parts[0])
        action = "upgrade" if parts[1] == "update" else parts[1]
        size = int(parts[5]) if len(parts) > 5 and parts[5].isdigit() else None
        if action == "remove":
            changes.append(Change(action, "xbps", name, old=version))
        else:
            changes.append(Change(action, "xbps", name, new=version, size=size))
    return changes


def _xbps(op, names, flags):
    if op == "remove":
        rc, out = unib.run(["xbps-remove", "-n", *(["-R"] if "cascade" in flags else []), *names])
    else:
        rc, out = unib.run(["xbps-install", "-n", *names])
    changes = parse_xbps_dry_run(out)
    if rc not in (0, 17) or not changes:
        return None
    sizes = [c.size for c in changes if c.action != "remove"]
    return changes, None if None in sizes else sum(sizes)


FULL = {"pacman": _pacman, "apt": _apt, "pkg": lambda o, n, f: _apt(o, n, f, "pkg"), "xbps": _xbps}


def summarize(op: str, items: list[tuple[str, str]], flags: frozenset[str] = frozenset(),
              versions: dict[tuple[str, str], str] | None = None) -> Summary:
    """`op`: install or remove; `items`: (source, name as the native command takes it)."""
    bad = [name for _, name in items if not safe_name(name)]
    if bad:
        raise ValueError(f"refusing to ask about '{clean(bad[0])}': it could be read as an option")
    versions = versions or {}
    groups: dict[str, list[str]] = {}
    for source, name in items:
        groups.setdefault(source, []).append(name)
    summary = Summary()
    total, known = 0, True
    for source, names in groups.items():
        asked = FULL[source](op, names, flags) if source in FULL else None
        if asked is None:
            summary.incomplete.append(source)
            summary.changes += [Change(op, source, n, **{"old" if op == "remove" else "new":
                                versions.get((source, n), "")}) for n in names]
            if source in FULL:
                summary.notes.append(f"could not ask {source} what else would change")
            known = known and op == "remove"
            continue
        changes, size = asked
        summary.changes += changes
        if size is None:
            known = False
        else:
            total += size
    summary.download = total if known else None
    return summary


def for_plan(plan) -> Summary:
    versions = {(c.source, c.arg): c.pin or c.version for _, c in plan.items}
    return summarize(plan.op, list(versions), plan.flags, versions)
