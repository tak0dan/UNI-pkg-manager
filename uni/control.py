"""Command line for update control: what can be updated, the rules, other versions."""

from __future__ import annotations

import json
import time
from dataclasses import asdict
from datetime import date, timedelta
from datetime import datetime

from . import config, resolver
from .backends import BackendError
from .engine import buildfiles, history, preview, rules as unirules, updates, upkeep, versions
from .queue import Action, Queue
from .render import emit_json, table, warn
from .sunshine_anim import spin
from .transaction import UnsafeCommand, execute

NAMES = ("updates", "rules", "versions", "downgrade", "reinstall", "history", "orphans", "clean", "pacnew", "buildfile")


def add_parsers(sub, run_flags) -> None:
    s = sub.add_parser("updates")
    s.add_argument("--source", action="append")
    s.add_argument("--cached", action="store_true")
    group = s.add_mutually_exclusive_group()
    group.add_argument("--json", action="store_true")
    group.add_argument("--events", action="store_true")
    r = sub.add_parser("rules").add_subparsers(dest="action", required=True)
    r.add_parser("list").add_argument("--json", action="store_true")
    for kind in (*unirules.KINDS, "remove"):
        a = r.add_parser(kind)
        a.add_argument("name")
        if kind == "skip":
            a.add_argument("value", metavar="VERSION")
        if kind == "level":
            a.add_argument("value", choices=unirules.LEVELS)
        if kind == "pause":
            when = a.add_mutually_exclusive_group(required=True)
            when.add_argument("--days", type=int)
            when.add_argument("--until", dest="value", metavar="YYYY-MM-DD")
        a.add_argument("--from", dest="source")
        if kind != "remove":
            a.add_argument("--note", default="")
    h = sub.add_parser("history").add_subparsers(dest="action")
    a = h.add_parser("list")
    a.add_argument("-n", "--count", type=int, default=20)
    a.add_argument("--status", choices=("ok", "failed"))
    a.add_argument("--op")
    a.add_argument("--source")
    a.add_argument("--json", action="store_true")
    a = h.add_parser("show")
    a.add_argument("id")
    a.add_argument("--json", action="store_true")
    for name in ("rerun", "revert"):
        h.add_parser(name).add_argument("id")
    h.add_parser("export").add_argument("file")
    h.add_parser("clear").add_argument("-y", "--yes", action="store_true")
    for name in ("orphans", "clean"):
        a = sub.add_parser(name)
        a.add_argument("--from", dest="source")
        run_flags(a)
        if name == "orphans":
            a.add_argument("--remove", action="store_true")
            a.add_argument("--json", action="store_true")
        else:
            a.add_argument("--keep", type=int, help="versions of each package to keep (pacman)")
    sub.add_parser("pacnew").add_argument("--json", action="store_true")
    a = sub.add_parser("buildfile")
    a.add_argument("name")
    a.add_argument("--from", dest="source", help="aur or pacman (default: official first, then the AUR)")
    a.add_argument("--file", default="PKGBUILD")
    a.add_argument("--json", action="store_true")
    for name in ("versions", "downgrade", "reinstall"):
        a = sub.add_parser(name)
        a.add_argument("name")
        if name == "downgrade":
            a.add_argument("version")
            a.add_argument("--hold", action="store_true", help="hold the package at this version afterwards")
        a.add_argument("--from", dest="source")
        if name == "versions":
            a.add_argument("--json", action="store_true")
        else:
            run_flags(a)


def _line(item, reason: str = "") -> list[str]:
    note = reason or ("version unknown until built" if "version-unknown" in item.flags else "")
    return [preview.clean(v) for v in (item.source, item.name, item.old, item.new, note)]


def _updates(args, ctx) -> int:
    rules = unirules.load()
    sources = [ctx.concrete(s) for s in args.source] if args.source else None
    unknown = [s for s in sources or [] if s not in ctx.backends]
    if unknown:
        warn(f"not available on this system: {', '.join(unknown)}")
        return 1
    on_report = None
    if args.events:
        on_report = lambda r: print(json.dumps({"v": 1, "type": "source", **asdict(r)}), flush=True)  # noqa: E731
    if args.cached:
        reports, checked = updates.cached()
        if not checked:
            warn("nothing has been checked yet; run `uni updates`")
            return 1
        reports = [r for r in reports if not sources or r.source in sources]
    else:
        with spin("Looking for updates", animate=not (args.json or args.events or ctx.verbose)):
            reports = updates.check(ctx.backends, ctx.native, sources, on_report)
        checked = datetime.now().timestamp()
    offered, hidden = unirules.apply([i for r in reports for i in r.items], rules, date.today())
    failed = [r for r in reports if not r.ok]
    code = 1 if any(r.supported for r in failed) or not reports else 0
    if args.events:
        print(json.dumps({"v": 1, "type": "done", "code": code, "offered": len(offered), "hidden": len(hidden)}))
        return code
    if args.json:
        emit_json({"checked": checked, "sources": [asdict(r) for r in reports],
                   "offered": [asdict(i) for i in offered],
                   "hidden": [asdict(i) | {"reason": why} for i, why in hidden]})
        return code
    if args.cached:
        print(f"checked {datetime.fromtimestamp(checked):%Y-%m-%d %H:%M}")
    if offered:
        print(table(["Source", "Name", "Installed", "New", "Note"], [_line(i) for i in offered]))
    elif not failed and reports:
        print("everything is up to date" + (" apart from hidden updates" if hidden else ""))
    if hidden:
        print(f"\n{len(hidden)} hidden by rules:")
        print(table(["Source", "Name", "Installed", "New", "Why"], [_line(i, why) for i, why in hidden]))
    for r in failed:
        warn(f"{r.source}: could not check: {r.error}")
    if not reports:
        warn("no package manager to check")
    return code


def _source(args, ctx) -> str:
    source = ctx.concrete(args.source) if args.source else ctx.native
    if source not in ctx.backends:
        raise ValueError(f"'{source}' is not available on this system" if source else "name a source with --from")
    return source


def _rules(args, ctx) -> int:
    if args.action == "list":
        today = date.today()
        found = [r for r in unirules.load() if not r.expired(today)]
        if args.json:
            emit_json([asdict(r) for r in found])
        elif found:
            print(table(["Source", "Name", "Rule"], [[r.source, r.name, preview.clean(r.describe())] for r in found]))
        else:
            print("no update rules")
        return 0
    source = args.source or ctx.native
    if not source:
        raise ValueError("name a source with --from")
    source = ctx.concrete(source)
    if args.action == "remove":
        count = unirules.remove(source, args.name)
        print(f"removed {count} rule(s) for {source} {args.name}")
        return 0 if count else 3
    value = getattr(args, "value", None) or ""
    if args.action == "pause" and args.days is not None:
        if args.days < 1:
            raise ValueError("--days must be at least 1")
        value = (date.today() + timedelta(days=args.days)).isoformat()
    unirules.add(unirules.Rule(source, args.name, args.action, value, args.note))
    print(f"{source} {args.name}: {unirules.Rule(source, args.name, args.action, value).describe()}")
    if args.action == "hold" and source in updates.ROLLING:
        warn("holding a system package on a rolling system risks a partial upgrade; remove the hold when you can")
    return 0


def run_confirmed(steps, cfg, args, source: str, label: str, question: str) -> int:
    """Show the commands, ask, run. Nothing runs on anything but a yes."""
    quiet = {**cfg, "safety": {**cfg["safety"], "snapper": False}} if args.dry_run else cfg
    for step in steps:
        print("  $ " + " ".join(step.argv))
    if args.dry_run:
        return 0
    if not args.yes and not _yes(question):
        print("nothing was changed")
        return 4
    started, info = time.time(), {}
    rc = execute(steps, quiet, dry_run=False, label=label, info=info)
    history.record(label.split()[0], [{"source": source, "name": args.name}], [s.argv for s in steps], rc, started,
                   snapshot=info.get("snapshot"))
    return rc


def _history_line(e: dict) -> list[str]:
    names = " ".join(f"{p['source']}:{p['name']}" for p in e.get("packages", []))
    return [preview.clean(str(v)) for v in (e["id"], f"{datetime.fromtimestamp(e.get('time', 0)):%Y-%m-%d %H:%M}",
                                            e.get("origin", ""), e.get("op", ""), e.get("reason", ""), names[:60])]


def _history(args) -> int:
    action = args.action or "list"
    if action == "list":
        found = history.search(getattr(args, "status", None), getattr(args, "op", None),
                               getattr(args, "source", None))
        found = found[-max(getattr(args, "count", 20), 1):]
        if getattr(args, "json", False):
            emit_json(found)
        elif found:
            print(table(["Id", "When", "From", "Operation", "Result", "Packages"], [_history_line(e) for e in found]))
        else:
            print("no history yet")
        return 0
    if action == "clear":
        if not args.yes and not _yes("Delete the whole history?"):
            print("nothing was changed")
            return 4
        history.clear()
        return 0
    if action == "export":
        with open(args.file, "x", encoding="utf-8") as fh:  # never over an existing file
            json.dump({"format": "uni.history", "version": 1, "entries": history.entries()}, fh, indent=1)
        print(f"exported to {args.file}")
        return 0
    entry = history.find(args.id)
    if action == "show":
        if args.json:
            emit_json(entry)
            return 0
        print("  ".join(_history_line(entry)))
        if entry.get("snapshot"):
            print(f"snapshot: {entry['snapshot']}")
        for line in [*(f"$ {c}" for c in entry.get("commands", [])), *entry.get("output", [])]:
            print(preview.clean(line))
        return 0
    wanted = (history.again if action == "rerun" else history.revert)(entry)
    Queue().add(*[Action(op, source, name, "flathub" if source == "flatpak" and op == "install" else None)
                  for op, source, name in wanted])
    for op, source, name in wanted:
        print(preview.clean(f"queued: {op} {source}:{name}"))
    print("run it with: uni queue run")
    return 0


def _yes(question: str) -> bool:
    try:
        return input(f"{question} [y/N] ").strip().lower() in ("y", "yes")
    except (EOFError, KeyboardInterrupt):
        return False


def _upkeep(args, cfg: dict, ctx) -> int:
    source = _source(args, ctx)
    backend = ctx.backends[source]
    args.name = source
    if args.command == "clean":
        steps = upkeep.clean(backend, args.keep, args.yes)
        return run_confirmed(steps, cfg, args, source, f"clean {source}", "Delete cached downloads?")
    found = upkeep.orphans(backend)
    if args.json:
        emit_json(found)
    else:
        print("\n".join(found) or "no unneeded packages")
    if not args.remove or not found:
        return 0
    steps = upkeep.remove_orphans(backend, found, args.yes)
    return run_confirmed(steps, cfg, args, source, f"orphans {source}", f"Remove these {len(found)} packages?")


def _pacnew(args) -> int:
    found, unread = upkeep.leftovers()
    if args.json:
        emit_json({"files": found, "unreadable_folders": unread})
        return 0
    print("\n".join(map(preview.clean, found)) or "no settings files are waiting to be merged")
    if unread:
        warn(f"{unread} folder(s) could not be read without root and were not searched")
    return 0


def _buildfile(args, ctx) -> int:
    sources = [ctx.concrete(args.source)] if args.source else ["pacman", "aur"]
    for number, source in enumerate(sources, 1):
        try:
            with spin("Fetching the build file", animate=not (args.json or ctx.verbose)):
                found = buildfiles.fetch(args.name, source, args.file)
            break
        except buildfiles.BuildFileError as exc:
            if number == len(sources) or "is not in" not in str(exc):
                warn(f"{preview.clean(args.name)}: {preview.clean(str(exc))}")
                return 3 if "not " in str(exc) else 1
    if args.json:
        emit_json(asdict(found))
        return 0
    print(found.text)
    note = f"\n{found.file} of {found.name} ({found.source}, built as {found.base}): {found.url}"
    warn(note.strip())
    if found.install_file:
        warn(f"it also runs an install script: uni buildfile {found.name} --from {found.source} "
             f"--file {found.install_file}")
    for risk in found.warnings:
        warn(f"look at line {risk['line']}: {risk['why']}: {risk['text']}")
    return 0


def main(args, cfg: dict, ctx: resolver.Context) -> int:
    try:
        if args.command == "updates":
            return _updates(args, ctx)
        if args.command == "rules":
            return _rules(args, ctx)
        if args.command == "history":
            return _history(args)
        if args.command in ("orphans", "clean"):
            return _upkeep(args, cfg, ctx)
        if args.command == "pacnew":
            return _pacnew(args)
        if args.command == "buildfile":
            return _buildfile(args, ctx)
        source = _source(args, ctx)
        backend = ctx.backends[source]
        if args.command == "versions":
            found = versions.available(backend, args.name)
            if args.json:
                emit_json(found)
            else:
                print("\n".join(found) or "no versions found")
            return 0 if found else 3
        if args.command == "reinstall":
            steps = versions.reinstall(backend, args.name, args.yes)
            return run_confirmed(steps, cfg, args, source, f"reinstall {args.name}", f"Reinstall {args.name}?")
        steps = versions.install_version(backend, args.name, args.version, args.yes)
        rc = run_confirmed(steps, cfg, args, source, f"downgrade {args.name} {args.version}",
                           f"Replace {args.name} with version {args.version}?")
        if rc == 0 and not args.dry_run:
            if args.hold:
                unirules.add(unirules.Rule(source, args.name, "hold", note=f"after downgrade to {args.version}"))
                print(f"{args.name} is held; `uni rules remove {args.name} --from {source}` releases it")
            else:
                print(f"the next update will replace it again; to keep it: uni rules hold {args.name} --from {source}")
        return rc
    except (unirules.RulesError, BackendError, UnsafeCommand, ValueError, OSError, config.ConfigError) as exc:
        warn(str(exc))
        return 4 if isinstance(exc, (BackendError, UnsafeCommand)) else 1
