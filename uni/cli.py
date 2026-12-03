"""Entry point: wires config, detection, resolution, questions and transactions together."""

from __future__ import annotations

import dataclasses
import os
import re
import shutil
import sys
import time
from dataclasses import asdict
from pathlib import Path

from . import __version__, backends, config, detect, frontends, planner, resolver
from .appstream import LazyAppStream
from .backends import Step
from .engine import history, preview
from .frontends import ParseCtx
from .names import foreign_manager
from .model import Candidate, Intent, Invalid, Passthrough
from .planner import Plan, PlanError
from .render import (emit_json, format_entry, make_trace, read_log, record, search_table, warn,
                     write_transaction)
from .repology import Repology
from .sunshine_anim import spin
from .transaction import UnsafeCommand, execute

USAGE = """usage:
  uni install NAME...   uni remove NAME...   uni search TERM...
  uni detect            uni log [-n COUNT]
  (in a terminal, install and remove open a picker when textual is installed; UNI_PLAIN=1 asks plainly)
  uni cli ...           the same commands (also: uni-cli ...)
  language packages only when named: uni install --from npm|pnpm|pip NAME
  (`sunstore` is the same program; pacman, apt, dnf, zypper, flatpak, winget, choco, scoop and brew
  syntax also work. The syntax and the spelling of a name only say which program you mean: the
  source comes from your priority list, unless you name one with --from SOURCE.)"""

EXIT_OK, EXIT_ERROR, EXIT_AMBIGUOUS, EXIT_NOT_FOUND, EXIT_REFUSED = 0, 1, 2, 3, 4

# `uni -S steam`, `uni -Syu`, `uni -Rns foo`: pacman-style first word selects pacman syntax.
PACMAN_FLAGS = re.compile(r"^-[SRQUFTDV][A-Za-z]*$")


def _take_flag(argv: list[str], *flags: str) -> tuple[bool, list[str]]:
    kept = [a for a in argv if a not in flags]
    return len(kept) != len(argv), kept


def _take_option(argv: list[str], flag: str) -> tuple[str | None, list[str]]:
    """Remove `flag VALUE` or `flag=VALUE` from anywhere in argv."""
    rest: list[str] = []
    value = None
    i = 0
    while i < len(argv):
        if argv[i] == flag and i + 1 < len(argv):
            value = argv[i + 1]
            i += 2
            continue
        if argv[i].startswith(flag + "="):
            value = argv[i].partition("=")[2]
        else:
            rest.append(argv[i])
        i += 1
    return value, rest


# uni-only options that can come before the native command word.
_LEADING_VALUE_OPTIONS = {"--with", "--from"}
_LEADING_FLAGS = {"--yes", "-y", "--dry-run", "--json", "--accept-replacement", frontends.ALLOW_FOREIGN}


def _guess_syntax(argv: list[str]) -> tuple[str | None, list[str]]:
    """`uni apt install x`, `uni -S x` and `uni --with flatpak -S x` select a syntax without --as."""
    i = 0
    while i < len(argv):
        token = argv[i]
        if token in _LEADING_VALUE_OPTIONS and i + 1 < len(argv):
            i += 2
        elif token in _LEADING_FLAGS or (token.startswith("--") and token[2:] in frontends.SOURCE_FLAGS):
            i += 1
        else:
            break
    head = argv[i] if i < len(argv) else ""
    if head in frontends.FRONTENDS and head != "uni":
        return head, argv[:i] + argv[i + 1:]
    if head and PACMAN_FLAGS.match(head):
        # pacman's parser needs its own command word first; uni's options follow it.
        return "pacman", argv[i:] + argv[:i]
    return None, argv


def _flatpak_remotes() -> set[str]:
    rc, out = backends.run(["flatpak", "remotes", "--columns=name"])
    if rc:
        return set()
    return {line.strip() for line in out.splitlines() if line.strip() and line.strip() != "Name"}


def build_context(cfg: dict) -> tuple[resolver.Context, detect.Host]:
    available = backends.make_backends(cfg)
    host = detect.probe(set(available))
    db = resolver.PackageDB.load([resolver.DATA_PACKAGES, config.config_dir() / "packages.toml"])
    repology = Repology(
        enabled=cfg["resolver"]["repology"],
        cache=config.cache_dir() / "repology",
        ttl_hours=cfg["resolver"]["cache_hours"],
    )
    return resolver.Context(cfg, available, host.native, db, repology,
                            LazyAppStream(config.cache_dir())), host


def _detect(ctx: resolver.Context, host: detect.Host, json_out: bool) -> int:
    enabled = [{"source": s, "priority": ctx.priority(s)} for s in ctx.enabled_ids()]
    from .engine import system

    info = {
        "platform": detect.platform_name(),
        "is_android": system.is_android(),
        "os": host.pretty,
        "id": host.os_id,
        "id_like": host.os_like,
        "native": host.native,
        "available": host.available,
        "enabled_sources": enabled,
        "config": str(config.default_config_path()),
    }
    if json_out:
        emit_json(info)
        return EXIT_OK
    print(f"OS:               {host.pretty} (ID={host.os_id} ID_LIKE={host.os_like or '-'})")
    print(f"Native manager:   {host.native or 'none detected'}")
    print(f"Available:        {', '.join(host.available) or 'none'}")
    print("Enabled sources:  " + (", ".join(f"{e['source']}({e['priority']})" for e in enabled) or "none"))
    print(f"Config:           {info['config']}")
    return EXIT_OK


def _ask(prompt: str) -> bool:
    """A yes/no question. Anything but y or yes is a no, and end-of-input is a no."""
    try:
        return input(prompt).strip().lower() in ("y", "yes")
    except EOFError:
        return False


def _run_bootstrap(target: str, cfg: dict, yes: bool, present: set[str], dry_run: bool = False) -> int:
    """Install a missing package manager. Every command is shown and confirmed before it runs."""
    from . import bootstrap

    if target not in bootstrap.TARGETS:
        warn(f"cannot bootstrap '{target}'; choose one of {', '.join(bootstrap.TARGETS)}")
        return EXIT_ERROR
    if target in present:
        print(f"{target} is already installed")
        return EXIT_OK
    recipe = bootstrap.recipe(target, present)
    if recipe is None:
        warn(f"no way to install {target} on this system")
        return EXIT_ERROR
    for line in recipe.description:
        print(line)
    if recipe.manual:
        warn(f"uni cannot restore {target} unattended; follow the steps above and run uni again")
        return EXIT_ERROR
    for line in bootstrap.describe_steps(recipe.steps):
        print(line)
    if dry_run:
        return EXIT_OK
    interactive = sys.stdin.isatty() and sys.stdout.isatty()
    if not yes and not interactive:
        warn(f"bootstrapping {target} runs installers; each command needs a confirmation, "
             "so rerun in a terminal or pass --yes to approve them all")
        return EXIT_REFUSED

    # Each command is its own decision: a declined one stops here, and a failed one may be
    # followed by its fallback, which is asked about separately.
    quiet_cfg = {**cfg, "safety": {**cfg["safety"], "snapper": False}}
    for step in recipe.steps:
        for attempt in [step, *step.fallback]:
            command = " ".join(attempt.argv)
            if not yes and not _ask(f"Run this command? [y/N]\n  $ {command}\n> "):
                print(f"not run: {target} was not installed")
                record({"type": "transaction", "op": "bootstrap", "syntax": "uni", "resolved": [target],
                        "rc": EXIT_REFUSED})
                return EXIT_REFUSED
            # The attempt runs alone: its own fallback would otherwise run without a confirmation.
            alone = dataclasses.replace(attempt, fallback=[])
            rc = execute([alone], quiet_cfg, dry_run=False, label=f"bootstrap {target}")
            if rc == 0:
                break
            warn(f"command failed (exit {rc})")
        else:
            record({"type": "transaction", "op": "bootstrap", "syntax": "uni", "resolved": [target], "rc": 1})
            warn(f"could not install {target}")
            return EXIT_ERROR
    record({"type": "transaction", "op": "bootstrap", "syntax": "uni", "resolved": [target], "rc": 0})
    if not shutil.which(target):
        warn(f"{target} is still not found on PATH; open a new terminal and run uni again")
        return EXIT_ERROR
    print(f"{target} installed")
    return EXIT_OK


def confirm_foreign(managers: list[str], allowed: bool) -> bool:
    """The extra confirmation for another distribution's manager. Only a typed name or the
    dedicated option counts: -y and a bare Enter do not."""
    if not managers or allowed:
        return True
    names = " ".join(managers)
    if not sys.stdin.isatty():
        warn(f"not run: {names} is not this system's package manager. Rerun in a terminal to confirm, or add "
             f"{frontends.ALLOW_FOREIGN} if you are sure")
        return False
    try:
        answer = input(f"Type '{names}' to run another distribution's package manager here, "
                       "anything else cancels: ")
    except (EOFError, KeyboardInterrupt):
        print()
        answer = ""
    if answer.strip() == names:
        return True
    warn("not run: not confirmed; nothing was changed")
    return False


def _run_log(count: int) -> int:
    entries = read_log(count)
    if not entries:
        print("no activity yet")
        return EXIT_OK
    for entry in entries:
        print(format_entry(entry))
    return EXIT_OK


def _run_passthrough(p: Passthrough, ctx: resolver.Context, cfg: dict) -> int:
    backend = ctx.backends.get("pkg" if (p.backend, ctx.native) == ("apt", "pkg") else p.backend)  # Termux
    if backend is None:
        warn(f"'{p.backend}' is not available on this system")
        return EXIT_ERROR
    if not (p.read_only or p.dry_run) and not confirm_foreign(
            [backend.id] if foreign_manager(backend.id, ctx.native) else [], p.allow_foreign):
        return EXIT_REFUSED
    step = Step(p.argv, root=backend.needs_root and not p.read_only, label=p.syntax)
    run_cfg = cfg
    if p.read_only:  # queries change nothing, so no snapshot is taken
        run_cfg = {**cfg, "safety": {**cfg["safety"], "snapper": False}}
    started, info = time.time(), {}
    try:
        rc = execute([step], run_cfg, dry_run=p.dry_run, label=" ".join(p.argv), info=info)
    except UnsafeCommand as exc:
        warn(str(exc))
        return EXIT_REFUSED
    if not (p.read_only or p.dry_run):
        history.record("passthrough", [{"source": backend.id, "name": "*"}], [step.argv], rc, started,
                       snapshot=info.get("snapshot"))
    record({"type": "transaction", "op": "passthrough", "syntax": p.syntax, "argv": p.argv, "rc": rc})
    return rc


def _run_search(intent: Intent, ctx: resolver.Context, source: str | None) -> int:
    results: list[Candidate] = []
    with spin("Searching the package sources", animate=not (intent.json_out or ctx.verbose)):
        for term in intent.terms:
            results.extend(resolver.search(term, ctx, source))
    # a source that could not answer is not a source without matches
    for message in dict.fromkeys(ctx.warnings):
        warn(message)
    ctx.warnings.clear()
    for sid in ([source] if source else ctx.enabled_ids()):
        note = getattr(ctx.backends.get(sid), "search_note", "")
        if note:
            warn(note)
    if intent.json_out:
        emit_json([asdict(c) | {"priority": ctx.priority(c.source), "enabled": ctx.enabled(c.source)}
                   for c in results])
        return EXIT_OK
    if not results:
        print("no matches")
        return EXIT_OK
    rows = [
        (str(ctx.priority(c.source)) if ctx.enabled(c.source) else "-", c.source, c.ref, c.version,
         c.description, ctx.enabled(c.source) or source is not None)
        for c in results
    ]
    search_table(rows)
    return EXIT_OK


def _report_resolution(d) -> None:
    for res in d.resolutions:
        for note in res.notes:
            warn(note)
        record({"type": "resolve", "term": res.term, "chosen": [c.describe() for c in res.ranked[:1]],
                "tie": res.tie, "hints": [c.describe() for c in res.hints], "error": res.error})


def _state(plan: Plan, ctx: resolver.Context) -> list[dict]:
    """The plan's packages and whether each is installed now, for history (and reverting)."""
    def installed(c):
        try:
            return bool(ctx.backends[c.source].installed(c.ref))
        except (backends.BackendError, OSError):
            return None

    return [{"source": c.source, "name": c.ref, "version": c.pin or c.version, "before": installed(c)}
            for _, c in plan.items]


def _run_transaction(intent: Intent, ctx: resolver.Context, cfg: dict) -> int:
    """draft -> choices -> plan -> run. Nothing changes before the plan is complete."""
    with spin("Looking up the package", animate=not (intent.json_out or ctx.verbose)):
        d = planner.draft(intent, ctx)
    _report_resolution(d)
    if not d.ok:
        for _, msg in d.failures:
            warn(msg)
        return d.failures[0][0]

    interactive = (sys.stdin.isatty() and sys.stdout.isatty()
                   and not (intent.yes or intent.json_out or intent.dry_run))
    if interactive:
        from . import interactive as questions
        from . import tui

        outcome: dict = {}
        started = time.time()

        def on_done(plan: Plan, rc: int, output: list[str]) -> None:
            path = write_transaction(intent.op, plan.label, [" ".join(c) for c in plan.commands()], output, rc)
            outcome.update(plan=plan, rc=rc, log=path)
            if plan.steps:
                history.record(intent.op, outcome.get("state") or _state(plan, ctx), plan.commands(), rc, started,
                               output=output, snapshot=outcome.get("info", {}).get("snapshot"))
            record({"type": "transaction", "op": intent.op, "syntax": intent.syntax,
                    "resolved": [c.describe() for _, c in plan.items], "rc": rc, "log": path})

        def before_run(plan: Plan, info: dict) -> None:
            outcome.update(state=_state(plan, ctx), info=info)

        if tui.usable():
            rc = tui.run_job(tui.Job(d, ctx, cfg, on_done, before_run))
        else:
            rc = questions.run(d, ctx, cfg, confirm_foreign, on_done, before_run)
        if "plan" in outcome:
            names = " ".join(c.ref for _, c in outcome["plan"].items)
            if outcome["plan"].steps:
                print(f"done: {intent.op} {names}" if rc == 0 else f"failed: {intent.op} {names} (exit {rc})")
            if outcome["log"]:
                print(f"full output: {outcome['log']}")
        return rc

    # Plain mode: no choices are made silently.
    for res in d.resolutions:
        if res.replacement and d.forks():
            warn(f"'{res.term}' resolves to '{res.replacement}', a different project; "
                 "rerun with --accept-replacement")
            return EXIT_REFUSED
        if res.tie and res.skipped is None:
            options = ", ".join(c.describe() for c in res.ranked)
            warn(f"'{res.term}' is ambiguous ({options}); run in a terminal to choose")
            return EXIT_AMBIGUOUS
    try:
        plan = planner.finalize(d, [planner.default_choice(res) for res in d.resolutions], ctx, cfg,
                                assume_yes=intent.yes)
    except PlanError as exc:
        warn(exc.message)
        return exc.code

    if intent.json_out:
        emit_json(plan.to_dict() | {"summary": preview.for_plan(plan).to_dict() if plan.steps else None})
        return EXIT_OK
    if not plan.steps:
        for line in plan.render(cfg["general"]["sudo"]):
            print(line)
        print("nothing to do: every requested package is already installed")
        return EXIT_OK
    for line in plan.render(cfg["general"]["sudo"]) + preview.for_plan(plan).render():
        print(line)
    if not intent.dry_run and not confirm_foreign(plan.foreign, intent.allow_foreign):
        return EXIT_REFUSED
    state = [] if intent.dry_run else _state(plan, ctx)
    started, info = time.time(), {}
    try:
        rc = execute(plan.steps, cfg, dry_run=intent.dry_run, label=plan.label, info=info)
    except UnsafeCommand as exc:
        warn(str(exc))
        return EXIT_REFUSED
    if not intent.dry_run:
        history.record(intent.op, state, plan.commands(), rc, started, snapshot=info.get("snapshot"))
    record({"type": "transaction", "op": intent.op, "syntax": intent.syntax, "dry_run": intent.dry_run,
            "resolved": [c.describe() for _, c in plan.items], "rc": rc})
    return rc


def _run_intent(intent: Intent, ctx: resolver.Context, cfg: dict, host: detect.Host) -> int:
    if intent.op == "detect":
        return _detect(ctx, host, intent.json_out)
    if intent.op == "log":
        return _run_log(intent.count)
    if intent.op == "bootstrap":
        from . import bootstrap as _bootstrap

        target = intent.terms[0] if intent.terms else _bootstrap.default_target(
            detect.family_of(detect.read_os_release()))
        if target is None:
            warn("nothing to bootstrap: this system has a native manager and no target was named")
            return EXIT_ERROR
        return _run_bootstrap(target, cfg, intent.yes, set(ctx.backends), intent.dry_run)
    if intent.json_out and intent.op in ("install", "remove") and not intent.dry_run:
        warn("--json works with search, detect and --dry-run")
        return EXIT_ERROR
    if intent.source is not None:
        intent.source = ctx.concrete(intent.source)
        if intent.source not in ctx.backends:
            warn(f"'{intent.source}' is not available on this system")
            return EXIT_ERROR
    if intent.op == "search":
        return _run_search(intent, ctx, intent.source)
    return _run_transaction(intent, ctx, cfg)


def full_usage() -> str:
    from . import commands
    from .engine import cli as engine_cli

    return f"{USAGE}\n\n{commands.HELP}\n\n{engine_cli.__doc__.strip()}"


def store_install_command() -> str:
    """How to get (or update) Sunshine Store on this system."""
    from .engine import system

    if sys.platform == "win32":
        return "irm https://raw.githubusercontent.com/tak0dan/sunshine-store/main/install.ps1 | iex"
    if system.is_arch():
        return "paru -S sunshine-store"
    return "curl -fsSL https://raw.githubusercontent.com/tak0dan/sunshine-store/main/install.sh | sh"


def gui_hint(which=shutil.which) -> str:
    """How to open the store (window and terminal), or how to get it when it is not installed."""
    if which("sunshine-store"):
        return "Sunshine Store:   sunshine-store   (in the terminal: uni store)"
    return f"Sunshine Store:   not installed yet; to install it: {store_install_command()}"


def _welcome() -> int:
    """`uni`, `sunstore` or `uni cli` with nothing after it: say what can be typed."""
    print(f"uni {__version__}: one command line for every package manager on this computer\n")
    print(full_usage())
    print(f"\n{gui_hint()}")
    return _offer_store()


def _offer_store() -> int:
    """After the welcome: Enter opens the terminal store. Only on a real terminal with the store installed."""
    from .engine import browser

    if not (sys.stdin and sys.stdout and sys.stdin.isatty() and sys.stdout.isatty()):
        return EXIT_OK                       # in a script there is nobody to press Enter
    if os.environ.get(browser._LOOP) or not browser.find_launcher():
        return EXIT_OK
    try:
        input("\nPress Enter to open the terminal store (Ctrl+C to stay in the shell)... ")
    except (EOFError, KeyboardInterrupt):
        print()
        return EXIT_OK
    return browser.main([])


def main(argv: list[str] | None = None, prog: str | None = None) -> int:
    if argv is None:
        argv = sys.argv[1:]
        prog = prog or Path(sys.argv[0]).name
    as_syntax, argv = _take_option(list(argv), "--as")
    config_path, argv = _take_option(argv, "--config")
    prog = prog or "uni"
    cli_name = prog.lower().removesuffix(".exe") == "uni-cli"      # not a foreign syntax called "cli"
    if cli_name:
        prog = "uni"
    if argv[:1] == ["cli"] and (cli_name or not prog.startswith("uni-")):
        argv = argv[1:]
    if argv and argv[0] in ("-h", "--help", "help"):
        print(full_usage())
        return EXIT_OK
    if argv and argv[0] in ("-V", "--version"):
        print(f"uni {__version__}")
        return EXIT_OK

    if as_syntax is not None:
        syntax = as_syntax
    elif prog.startswith("uni-"):
        syntax = prog[4:]
    else:
        guessed, argv = _guess_syntax(argv)
        syntax = guessed or "uni"
    if syntax not in frontends.FRONTENDS:
        warn(f"unknown syntax '{syntax}'; choose one of {', '.join(frontends.FRONTENDS)}")
        return EXIT_ERROR
    from .engine import system

    system.rescan_after_update()             # after an installation or update, the package managers are detected again
    if syntax == "uni" and not argv and not prog.startswith("uni-"):
        return _welcome()
    # -v belongs to uni itself; foreign syntaxes keep their own -v.
    verbose, argv = _take_flag(argv, "--verbose") if syntax != "uni" else _take_flag(argv, "-v", "--verbose")

    if config_path is None:
        created = config.ensure_user_config()
        if created:
            warn(f"wrote default config to {created}")
    try:
        cfg = config.load(Path(config_path) if config_path else None)
    except config.ConfigError as exc:
        warn(str(exc))
        return EXIT_ERROR
    try:
        ctx, host = build_context(cfg)
    except (ValueError, OSError) as exc:
        warn(f"cannot load package data: {exc}")
        return EXIT_ERROR

    backends.TRACE = make_trace(verbose) if cfg["general"]["log"] or verbose else None
    ctx.verbose = verbose

    # uni's own maintenance commands. `uni apt update` and `uni -Syu` never reach this.
    if syntax == "uni" and argv:
        from . import commands
        from .engine import cli as engine_cli

        if argv[0] in engine_cli.NAMES:
            return engine_cli.main(argv)

        if argv[0] in commands.NAMES:
            return commands.main(argv, cfg, ctx, Path(config_path) if config_path else None, "uni")

    known = frozenset(cfg["sources"]) | frozenset(ctx.backends) | frozenset(frontends.SOURCE_FLAGS)
    parsed = frontends.parse(syntax, argv, ParseCtx(known_sources=known, remotes=_flatpak_remotes))

    if isinstance(parsed, Invalid):
        warn(parsed.message)
        return EXIT_ERROR
    if isinstance(parsed, Passthrough):
        return _run_passthrough(parsed, ctx, cfg)

    # On Windows with no package manager at all, install one first (asks, unless --yes), then go on.
    if isinstance(parsed, Intent) and host.native is None and parsed.op in ("install", "remove", "search"):
        from . import bootstrap as _bootstrap

        family = detect.family_of(detect.read_os_release())
        target = syntax if syntax in _bootstrap.TARGETS else _bootstrap.default_target(family)
        if target is None:
            warn("no native package manager found, and uni does not know how to restore one here")
            return EXIT_ERROR
        rc = _run_bootstrap(target, cfg, parsed.yes, set(ctx.backends), parsed.dry_run)
        if rc != EXIT_OK:
            return rc
        ctx, host = build_context(cfg)

    # Route mode: the syntax names its own source, unless the command already named one.
    if syntax in cfg["syntax"]["route"] and parsed.source is None:
        parsed.source = frontends.FRONTENDS[syntax].backend
    return _run_intent(parsed, ctx, cfg, host)
