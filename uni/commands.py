"""uni's own maintenance commands: options, scan, update, enable, disable, queue, migrate."""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict
from pathlib import Path

from . import backends, config, configfile, control, detect, menu, migrate, resolver, scan, sources_setup, update
from .engine import updates
from .names import foreign_manager
from .queue import MOVES, Action, Queue
from .transaction import execute
from .render import emit_json, warn
from .sunshine_anim import spin

NAMES = ("options", "scan", "update", "upgrade", "enable", "disable", "queue", "migrate", *control.NAMES)

HELP = """maintenance commands:
  uni options                      settings and tasks in a full-screen menu
  uni scan [--write]               detect package managers (--write ranks them; winget first on Windows)
  uni update [SOURCE...] [-y] [--dry-run] [--once SOURCE:NAME]
  uni updates [--source S] [--cached] [--json | --events]
  uni rules list | hold|skip|pause|level NAME [VALUE] [--from S] [--note TEXT] | remove NAME
  uni versions NAME [--from S]      uni downgrade NAME VERSION [--from S] [--hold]
  uni reinstall NAME [--from S] [-y] [--dry-run]
  uni enable SOURCE [-y] [--dry-run]    set up and switch on flatpak, snap, ...
  uni disable SOURCE
  uni queue add install|remove NAME... [--from SOURCE]
  uni queue list | clear [--finished] | run [-y] [--dry-run] [--events]
  uni queue move ID next|last|up|down | remove ID | cancel ID|--all | retry ID|--all
  uni history [list | show ID | rerun ID | revert ID | export FILE | clear]
  uni orphans [--remove]      uni clean [--keep N]      (both take --from S)      uni pacnew
  uni buildfile NAME [--from aur|pacman] [--file F]    read a build script before installing
  uni migrate [--dry-run] [-y] [--reinstall-managed] [--export FILE | --import FILE]   (Windows)"""


def _parser(prog: str) -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog=prog)
    sub = p.add_subparsers(dest="command", required=True)

    def run_flags(s):
        s.add_argument("-y", "--yes", action="store_true")
        s.add_argument("--dry-run", action="store_true")

    sub.add_parser("options")
    s = sub.add_parser("scan")
    s.add_argument("--write", action="store_true")
    s.add_argument("--json", action="store_true")
    for name in ("update", "upgrade"):
        s = sub.add_parser(name)
        s.add_argument("sources", nargs="*")
        run_flags(s)
        s.add_argument("--allow-foreign-manager", dest="allow_foreign", action="store_true")
        s.add_argument("--once", action="append", metavar="SOURCE:NAME",
                       help="update this package now despite its rules")
    control.add_parsers(sub, run_flags)
    s = sub.add_parser("enable")
    s.add_argument("source")
    run_flags(s)
    sub.add_parser("disable").add_argument("source")
    s = sub.add_parser("queue")
    q = s.add_subparsers(dest="action", required=True)
    a = q.add_parser("add")
    a.add_argument("op", choices=("install", "remove"))
    a.add_argument("names", nargs="+")
    a.add_argument("--from", "--with", dest="source")
    a.add_argument("--allow-foreign-manager", dest="allow_foreign", action="store_true")
    q.add_parser("list").add_argument("--json", action="store_true")
    q.add_parser("clear").add_argument("--finished", action="store_true")
    m = q.add_parser("move")
    m.add_argument("id", type=int)
    m.add_argument("where", choices=MOVES)
    q.add_parser("remove").add_argument("id", type=int)
    for name in ("cancel", "retry"):
        m = q.add_parser(name)
        which = m.add_mutually_exclusive_group(required=True)
        which.add_argument("id", type=int, nargs="?")
        which.add_argument("--all", action="store_true", help="every waiting (cancel) or failed (retry) item")
    r = q.add_parser("run")
    run_flags(r)
    r.add_argument("--events", action="store_true", help="one JSON object per line; needs --yes")
    r.add_argument("--allow-foreign-manager", dest="allow_foreign", action="store_true")
    s = sub.add_parser("migrate")
    run_flags(s)
    s.add_argument("--reinstall-managed", action="store_true")
    group = s.add_mutually_exclusive_group()
    group.add_argument("--export", type=Path)
    group.add_argument("--import", dest="import_file", type=Path)
    return p


def _confirm(question: str, yes: bool) -> bool:
    if yes:
        return True
    try:
        return input(f"{question} [y/N] ").strip().lower() in ("y", "yes")
    except EOFError:
        return False


def _queue(args, cfg: dict, ctx: resolver.Context) -> int:
    queue = Queue()
    if args.action == "list":
        items = queue.items()
        if args.json:
            emit_json([asdict(e) for e in items])
            return 0
        for e in items:
            note = "" if e.state == "waiting" else f"  {e.state}" + (f": {e.reason}" if e.reason else "")
            print(f"{e.id:>3}  {e.op:<8} {e.source:<8} {e.ref}{note}")
        if not items:
            print("the queue is empty")
        return 0
    if args.action == "clear":
        queue.clear_finished() if args.finished else queue.clear()
        return 0
    if args.action in ("move", "remove"):
        queue.move(args.id, args.where) if args.action == "move" else queue.remove(args.id)
        return 0
    if args.action in ("cancel", "retry"):
        count = (queue.cancel if args.action == "cancel" else queue.retry)(args.id)
        print(f"{count} item(s)")
        return 0
    if args.action == "run":
        from .cli import confirm_foreign

        if args.events and not args.yes:
            warn("--events cannot answer questions; add --yes")
            return 4
        foreign = sorted({a.source for a in queue.load() if foreign_manager(a.source, ctx.native)})
        if not args.dry_run and not confirm_foreign(foreign, args.allow_foreign):
            return 4
        on_event = (lambda e: print(json.dumps({"v": 1, **e}), flush=True)) if args.events else None
        return menu.run_queue(queue, cfg, yes=args.yes, dry_run=args.dry_run, allow_foreign=True,
                              on_event=on_event)
    source = ctx.concrete(args.source) if args.source else None
    new = []
    for name in args.names:
        res = resolver.resolve(name, ctx, source, installed_only=args.op == "remove")
        if res.error:
            warn(res.error)
            return res.code or 1
        if res.tie:
            warn(f"'{name}' is ambiguous ({', '.join(c.describe() for c in res.ranked)}); use --from")
            return 2
        if res.replacement:
            warn(f"'{name}' resolves to '{res.replacement}', a different project; queue that name instead")
            return 4
        best = res.best
        if best.install_as or best.pin:
            warn(f"'{name}': the queue cannot keep a version, branch or architecture; install it directly")
            return 4
        if foreign_manager(best.source, ctx.native) and not args.allow_foreign:
            warn(f"'{name}' resolves to {best.source}, which is not this system's package manager; "
                 "add --allow-foreign-manager to queue it anyway")
            return 4
        new.append(Action(args.op, best.source, best.ref, best.remote))
    # Nothing is queued unless every name resolved.
    for a in queue.add(*new):
        print(f"{a.op:<8} {a.source:<8} {a.ref}")
    return 0


def _migrate(args, cfg: dict, windows: bool) -> int:
    if args.import_file:
        try:
            items = migrate.load(args.import_file)
        except (OSError, ValueError, TypeError, KeyError) as exc:
            warn(str(exc))
            return 1
        chosen = [i for i in items if i.package]
    else:
        if not windows:
            warn("migrate scans Windows programs; on Linux use `uni migrate --import FILE`")
            return 1
        try:
            items = migrate.scan(others=backends.make_backends(cfg), progress=warn)
        except RuntimeError as exc:
            warn(str(exc))
            return 1
        chosen = migrate.select(items, args.reinstall_managed)
    print("\n".join(migrate.summary(items)))
    if args.export:
        migrate.export(items, args.export)
        print(f"plan saved to {args.export}")
        return 0
    if not chosen:
        print("nothing to migrate")
        return 0
    print("\nCommands (nothing is uninstalled):")
    for item in chosen:
        print("  $ " + " ".join(migrate.step_for(item).argv))
    if args.dry_run:
        return 0
    if not _confirm(f"Reinstall {len(chosen)} program(s) now?", args.yes):
        print("nothing was changed")
        return 4
    return menu.run_migration(chosen, cfg)


def main(argv: list[str], cfg: dict, ctx: resolver.Context, config_path: Path | None, prog: str) -> int:
    try:
        args = _parser(prog).parse_args(argv)
    except SystemExit as exc:
        return int(exc.code or 0)
    command = args.command
    try:
        if command == "options":
            return menu.run(config_path)
        if command == "scan":
            with spin("Looking for package managers", animate=not (args.json or ctx.verbose)):
                result = scan.scan(cfg)
            if args.json:
                emit_json(vars(result))
            else:
                print("\n".join(scan.report(result)))
            if args.write:
                for line in scan.apply(result, config_path):
                    print(f"  {line}")
            return 0
        if command in ("update", "upgrade"):
            known = set(detect.ORDER)
            unknown = [s for s in args.sources if s not in known]
            if unknown:
                warn(f"unknown source(s): {', '.join(unknown)}")
                return 1
            found = update.sections(ctx.backends, yes=args.yes, only=args.sources or None, native=ctx.native)
            if not found:
                warn("nothing to update: no matching package manager was found")
                return 1
            once = frozenset()
            if args.once:
                once = frozenset((control.unirules.source_id(s), n) for s, _, n in
                                 (item.partition(":") for item in args.once))
            with spin("Looking for updates", animate=not ctx.verbose):
                reach = updates.with_helper(ctx.backends, ctx.native)
                summary = updates.pending(reach, [s for s, _ in found], once)
            for line in summary.render():
                print(line)
            if args.dry_run:
                found, notes, guarded = updates.guard(found, ctx.backends, args.yes, once)
                for note in notes:
                    print(note)
                for source, steps in found:
                    print(f"== {source} ==")
                    execute(steps, menu.update_cfg(source, cfg), dry_run=True, label=f"update {source}")
                return 0 if guarded else 1
            from .cli import confirm_foreign

            if not confirm_foreign([s for s, _ in found if foreign_manager(s, ctx.native)], args.allow_foreign):
                return 4
            return menu.run_update(found, cfg, args.yes, once)
        if command == "disable":
            if args.source not in cfg["sources"]:
                warn(f"unknown source '{args.source}'")
                return 1
            configfile.set_source(args.source, enabled=False, path=config_path)
            print(f"{args.source} is off")
            return 0
        if command == "enable":
            setup = sources_setup.recipe(args.source)
            for line in setup.notes:
                print(line)
            if setup.manual:
                return 1
            for step in setup.steps:
                print("  $ " + " ".join(step.argv))
            if args.dry_run:
                return 0
            if setup.steps and not _confirm("Run these commands?", args.yes):
                print("nothing was changed")
                return 4
            if setup.steps:
                rc = menu.enable_source(args.source, setup, cfg, config_path)
            else:
                configfile.set_source(args.source, enabled=True, path=config_path)
                rc = 0
            print(f"{args.source} is on" if rc == 0 else f"{args.source} was not enabled")
            return rc
        if command in control.NAMES:
            return control.main(args, cfg, ctx)
        if command == "queue":
            return _queue(args, cfg, ctx)
        return _migrate(args, cfg, windows=sys.platform == "win32")
    except (config.ConfigError, ValueError, OSError) as exc:
        warn(str(exc))
        return 1
