"""Install and remove in a terminal: plain questions, then the run.

Pick a package where names tie, confirm a fork or replacement, review the plan, confirm, run. The
plan itself is built by planner.py. Native output is shown as it arrives and kept for the
transaction log; commands that must prompt get the terminal.
"""

from __future__ import annotations

import asyncio
import subprocess
from collections.abc import Callable

from . import planner, resolver
from .engine import preview
from .model import Candidate
from .planner import Draft, Plan, PlanError
from .transaction import UnsafeCommand, arun


def _answer(prompt: str) -> str | None:
    """The typed line, or None when the person gave up (Ctrl+C, end of input)."""
    try:
        return input(prompt).strip().lower()
    except (EOFError, KeyboardInterrupt):
        print()
        return None


def _pick(d: Draft, res, ctx: resolver.Context) -> Candidate | None:
    print(f"\nSeveral packages match '{res.term}':")
    for i, c in enumerate(res.ranked, 1):
        print(f"  {i}) {c.source:<8} {c.ref}  {c.version}  {c.description}".rstrip())
        print(f"       $ {planner.preview(d, c, ctx)}")
    while True:
        text = _answer(f"Number [1-{len(res.ranked)}, Enter = 1, q cancels]: ")
        if text is None or text == "q":
            return None
        if not text:
            return res.ranked[0]
        if text.isdecimal() and 1 <= int(text) <= len(res.ranked):
            return res.ranked[int(text) - 1]


def run(d: Draft, ctx: resolver.Context, cfg: dict, confirm_foreign: Callable[[list[str], bool], bool],
        on_done: Callable[[Plan, int, list[str]], None],
        before_run: Callable[[Plan, dict], None] = lambda plan, info: None) -> int:
    """Returns the transaction's exit code. `on_done` is called once something was decided and run."""
    for res in d.resolutions:
        for note in res.notes:
            print(note)
        for hint in res.hints:
            print(f"also in {hint.source} as {hint.ref} (off; use --{hint.source})")

    chosen: list[Candidate] = []
    for i, res in enumerate(d.resolutions):
        if res.replacement and i in d.forks():
            if _answer(f"'{res.replacement}' is a different project replacing '{res.term}'. "
                       "Use it instead? [y/N] ") not in ("y", "yes"):
                print("refused: replacement not confirmed; nothing was changed")
                return 4
        if res.tie and res.skipped is None:
            picked = _pick(d, res, ctx)
            if picked is None:
                print(f"cancelled: '{res.term}' not chosen; nothing was changed")
                return 1
            chosen.append(picked)
        else:
            chosen.append(planner.default_choice(res))

    try:
        plan = planner.finalize(d, chosen, ctx, cfg, assume_yes=True)
    except PlanError as exc:
        print(exc.message)
        print("not run: the plan is invalid; nothing was changed")
        return exc.code
    summary = preview.for_plan(plan).render() if plan.steps else []
    for line in plan.render(cfg["general"]["sudo"]) + summary:
        print(line)
    if not plan.steps:
        print("nothing to do: every requested package is already installed")
        on_done(plan, 0, [])
        return 0
    if not confirm_foreign(plan.foreign, d.intent.allow_foreign):
        return 4
    if _answer("Run this? [Y/n] ") not in ("", "y", "yes"):
        print("cancelled before running anything")
        return 1

    output: list[str] = []
    info: dict = {}
    before_run(plan, info)

    def emit(line: str) -> None:
        output.append(line)
        print(line, flush=True)

    try:
        rc = asyncio.run(arun(plan.steps, cfg, plan.label, emit,
                              lambda argv: subprocess.run(argv, check=False).returncode, info))
    except UnsafeCommand as exc:
        emit(str(exc))
        rc = 4
    except OSError as exc:
        emit(f"error: cannot start a command: {exc}")
        rc = 127
    except KeyboardInterrupt:
        emit("aborted")
        rc = 130
    on_done(plan, rc, output)
    return rc
