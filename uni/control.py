"""Command line for update control: what can be updated, the rules, other versions."""

from __future__ import annotations

import json
from dataclasses import asdict
from datetime import date, timedelta
from datetime import datetime

from . import resolver
from .backends import BackendError
from .engine import preview, rules as unirules, updates, versions
from .render import emit_json, table, warn
from .sunshine_anim import spin
from .transaction import UnsafeCommand, execute

NAMES = ("updates", "rules", "versions", "downgrade", "reinstall")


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
    code = 1 if failed or not reports else 0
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


def run_confirmed(steps, cfg, args, label: str, question: str) -> int:
    """Show the commands, ask, run. Nothing runs on anything but a yes."""
    quiet = {**cfg, "safety": {**cfg["safety"], "snapper": False}} if args.dry_run else cfg
    for step in steps:
        print("  $ " + " ".join(step.argv))
    if args.dry_run:
        return 0
    if not args.yes:
        try:
            answer = input(f"{question} [y/N] ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            answer = ""
        if answer not in ("y", "yes"):
            print("nothing was changed")
            return 4
    return execute(steps, quiet, dry_run=False, label=label)


def main(args, cfg: dict, ctx: resolver.Context) -> int:
    try:
        if args.command == "updates":
            return _updates(args, ctx)
        if args.command == "rules":
            return _rules(args, ctx)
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
            return run_confirmed(steps, cfg, args, f"reinstall {args.name}", f"Reinstall {args.name}?")
        steps = versions.install_version(backend, args.name, args.version, args.yes)
        rc = run_confirmed(steps, cfg, args, f"downgrade {args.name} {args.version}",
                           f"Replace {args.name} with version {args.version}?")
        if rc == 0 and not args.dry_run:
            if args.hold:
                unirules.add(unirules.Rule(source, args.name, "hold", note=f"after downgrade to {args.version}"))
                print(f"{args.name} is held; `uni rules remove {args.name} --from {source}` releases it")
            else:
                print(f"the next update will replace it again; to keep it: uni rules hold {args.name} --from {source}")
        return rc
    except (unirules.RulesError, BackendError, UnsafeCommand, ValueError) as exc:
        warn(str(exc))
        return 4 if isinstance(exc, (BackendError, UnsafeCommand)) else 1
