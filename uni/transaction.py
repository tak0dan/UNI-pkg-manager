"""Run native commands, with the safety rules applied around them.

- Arch: refuse any pacman command that refreshes (-y) without upgrading (-u)
  while installing packages. A partial upgrade breaks Arch systems.
- snapper: when enabled and installed, take a pre/post snapshot around the
  whole transaction. If the pre-snapshot fails, the transaction does not run.
- A step may carry fallbacks: if it fails, they run in order (used when a
  package manager is bootstrapped via another manager, then from source). At most
  MAX_ATTEMPTS are made, a provider that failed is not tried again in the same run,
  and nothing else is tried after a signature or checksum failure.
- Every step is checked against the real system afterwards, and its inverse is
  written to an undo script before it runs (checked.py).

Two runners share these rules: `execute` for plain terminals (native output and
prompts go straight to the terminal) and `arun` for a front end that keeps the
output (it streams to `emit`; helpers that must prompt get the terminal handed over).
"""

from __future__ import annotations

import asyncio
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

from .backends import Step, resolve_argv
from .checked import CHECK_FAILED, SKIPPED, Run

MAX_ATTEMPTS = 4
INTEGRITY_CODES = (0x8A150011, 0x8A150011 - (1 << 32), 0x8A15005E, 0x8A15005E - (1 << 32))   # winget: hash, certificate
INTEGRITY_TEXT = re.compile(r"hash (mismatch|does not match)|checksum[^\n]*(mismatch|fail|did not)|"
                            r"signature[^\n]*(invalid|fail|unknown|could not)|invalid or corrupted package|0x8a150011", re.I)


class UnsafeCommand(Exception):
    pass


def is_root() -> bool:
    """True when already privileged. Windows has no sudo-style escalation, so it counts as not root."""
    return hasattr(os, "geteuid") and os.geteuid() == 0


def elevate(step: Step, sudo: str) -> list[str]:
    """The argv as it will run: with the privilege command in front when the step needs it."""
    needs = step.root and not is_root() and sys.platform != "win32"
    return ([sudo] if needs else []) + step.argv


def check_safe(step: Step) -> None:
    argv = step.argv
    if Path(argv[0]).name != "pacman":
        return
    short = "".join(a[1:] for a in argv[1:] if a.startswith("-") and not a.startswith("--"))
    positional = [a for a in argv[1:] if not a.startswith("-")]
    if "S" in short and "y" in short and "u" not in short and positional:
        raise UnsafeCommand(
            "refusing 'pacman -Sy <package>': refreshing without a full upgrade causes "
            "partial upgrades. Use -Syu, or -S for installs."
        )


def snapper_enabled(cfg: dict) -> bool:
    return bool(cfg["safety"]["snapper"]) and shutil.which("snapper") is not None


def snapshot_argv(kind: str, desc: str, pre: str | None = None) -> list[str]:
    args = ["snapper", "create", "--type", kind, "--description", desc]
    if kind == "pre":
        return args + ["--print-number"]
    return args + ["--pre-number", pre or "<pre>"]


def _with_sudo(argv: list[str], root: bool, sudo: str) -> list[str]:
    return ([sudo] if root and not is_root() and sys.platform != "win32" else []) + argv


def _attempts(step: Step) -> list[Step]:
    """The step, then its fallbacks, in the order they should be tried."""
    return [step, *step.fallback][:MAX_ATTEMPTS]


def provider_of(step: Step):
    return step.provider or tuple(step.argv)


def confirm_risk(warning: str, echo=print) -> bool:
    """An explicit "yes" from a person at a terminal; anything else is a no."""
    echo("WARNING: " + warning)
    if not sys.stdin.isatty():
        echo("Only a person in a terminal can answer this: run the same command in a terminal.")
        return False
    try:
        return input("Type yes to do this: ").strip().lower() == "yes"
    except (EOFError, KeyboardInterrupt):
        return False


def _watched(argv: list[str]) -> tuple[int, str]:
    """Run while showing the output and keeping it, to see why a command with fallbacks failed."""
    seen = []
    with subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT) as proc:
        for raw in proc.stdout:
            text = raw.decode(errors="replace")
            seen.append(text)
            print(text, end="", flush=True)
    return proc.returncode, "".join(seen[-200:])


def execute(steps: list[Step], cfg: dict, dry_run: bool, label: str, echo=print, run: Run | bool | None = None,
            ask=confirm_risk, watch: bool = False) -> int:
    """Plain runner: run (or with dry_run, print) the steps. Returns the first failing exit code.

    `run` collects the checks and the undo script; pass one to share it between calls (the caller
    then prints its summary), or False for commands that change nothing. `watch` keeps the output to look
    for a bad signature or checksum; on its own only a step with fallbacks does that."""
    for step in steps:
        check_safe(step)

    sudo = cfg["general"]["sudo"]
    use_snapper = snapper_enabled(cfg)
    desc = f"uni: {label}"

    if dry_run:
        if use_snapper:
            echo("$ " + " ".join(_with_sudo(snapshot_argv("pre", desc), True, sudo)))
        for step in steps:
            echo("$ " + " ".join(_with_sudo(step.argv, step.root, sudo)))
            for fb in step.fallback:
                echo("  or, if that fails: $ " + " ".join(_with_sudo(fb.argv, fb.root, sudo)))
        if use_snapper:
            echo("$ " + " ".join(_with_sudo(snapshot_argv("post", desc, "<pre>"), True, sudo)))
        return 0

    pre_num: str | None = None
    if use_snapper:
        proc = subprocess.run(_with_sudo(snapshot_argv("pre", desc), True, sudo),
                              capture_output=True, text=True, check=False)
        if proc.returncode != 0 or not proc.stdout.strip().isdigit():
            echo(f"error: snapper pre-snapshot failed; not running the transaction: {proc.stderr.strip()}")
            return 1
        pre_num = proc.stdout.strip()

    own = run is None
    run = Run() if own else (run or None)
    rc = 0
    for step in steps:
        attempts = _attempts(step)
        for position, attempt in enumerate(attempts):
            name = attempt.label or " ".join(attempt.argv)
            if run is not None and provider_of(attempt) in run.broken_providers:
                echo(f"not tried again, it failed earlier in this run: {name}")
                rc = rc or CHECK_FAILED
                continue
            if attempt.opt_in and (ask is None or not ask(attempt.opt_in)):
                echo(f"skipped: {name}")
                if run is not None:
                    run.skipped.append(name)
                rc = 0 if attempt.optional else SKIPPED
                break
            ticket = None
            if run is not None:
                ticket = run.before(attempt.effective or attempt.argv, attempt.root, attempt.expect, name)
            output = ""
            argv = resolve_argv(_with_sudo(attempt.argv, attempt.root, sudo))
            try:
                if run is not None and (watch or len(attempts) > 1) and not attempt.interactive:
                    code, output = _watched(argv)
                else:
                    code = subprocess.run(argv, check=False).returncode
                rc = attempt.result(code)
            except OSError as exc:
                echo(f"error: cannot start {attempt.argv[0]}: {exc}")
                rc = 127
            if rc == 0 and ticket is not None:
                problem = run.after(ticket)
                if problem:
                    echo("error: " + problem)
                    rc = CHECK_FAILED
            if rc == 0:
                break
            if run is not None:
                if ticket is not None:
                    run.unchanged(ticket)
                run.broken_providers.add(provider_of(attempt))
                if rc in INTEGRITY_CODES or INTEGRITY_TEXT.search(output):
                    run.integrity = True
                    if position + 1 < len(attempts):
                        echo("error: a signature or checksum check failed; no other way is tried")
                    break
        if rc and step.optional:
            if run is not None:
                run.skipped.append(step.label or " ".join(step.argv))
            rc = 0
        if rc:
            break

    if pre_num is not None:
        subprocess.run(_with_sudo(snapshot_argv("post", desc, pre_num), True, sudo), check=False)
    if own:
        for line in run.summary(rc):
            echo(line)
    return rc


async def _capture(argv: list[str]) -> tuple[int, str]:
    proc = await asyncio.create_subprocess_exec(
        *argv, stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    out, _ = await proc.communicate()
    return proc.returncode or 0, out.decode(errors="replace")


async def _stream(argv: list[str], emit: Callable[[str], None]) -> int:
    proc = await asyncio.create_subprocess_exec(
        *resolve_argv(argv), stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
    )
    assert proc.stdout is not None
    async for raw in proc.stdout:
        for piece in raw.decode(errors="replace").replace("\r", "\n").split("\n"):
            if piece.strip():
                emit(piece.rstrip())
    return await proc.wait()


async def arun(steps: list[Step], cfg: dict, label: str, emit: Callable[[str], None],
               suspend: Callable[[list[str]], int]) -> int:
    """Capturing runner. `suspend(argv)` runs a command with the terminal handed over and returns its code."""
    for step in steps:
        check_safe(step)
    sudo = cfg["general"]["sudo"]
    desc = f"uni: {label}"

    # The snapshot runs under sudo too, so prime whenever either needs root.
    needs_root = (any(s.root for s in steps) or snapper_enabled(cfg)) and not is_root() and sys.platform != "win32"
    if needs_root:
        # sudo reads its password from the terminal, so cache credentials before the log view takes over.
        emit(f"$ {sudo} -v   (authenticate once for this transaction)")
        if suspend([sudo, "-v"]) != 0:
            emit("error: sudo authentication failed; nothing was changed")
            return 1

    pre_num: str | None = None
    if snapper_enabled(cfg):
        rc, out = await _capture(_with_sudo(snapshot_argv("pre", desc), True, sudo))
        if rc or not out.strip().isdigit():
            emit("error: snapper pre-snapshot failed; not running the transaction")
            return 1
        pre_num = out.strip()
        emit(f"snapshot {pre_num} taken before the transaction")

    run = Run()
    rc = 0
    for step in steps:
        attempts = _attempts(step)
        for attempt in attempts:
            name = attempt.label or " ".join(attempt.argv)
            if provider_of(attempt) in run.broken_providers:
                rc = rc or CHECK_FAILED
                continue
            if attempt.opt_in:              # nobody can be asked here: it is left out
                emit(f"skipped: {name}. {attempt.opt_in}")
                run.skipped.append(name)
                rc = 0 if attempt.optional else SKIPPED
                break
            argv = _with_sudo(attempt.argv, attempt.root, sudo)
            ticket = run.before(attempt.effective or attempt.argv, attempt.root, attempt.expect, name)
            emit("$ " + " ".join(argv) + ("   (interactive)" if attempt.interactive else ""))
            output: list[str] = []

            def keep(line, output=output):
                output.append(line)
                emit(line)

            rc = attempt.result(suspend(argv) if attempt.interactive else await _stream(argv, keep))
            if rc == 0:
                problem = run.after(ticket)
                if not problem:
                    break
                emit("error: " + problem)
                rc = CHECK_FAILED
            else:
                emit(f"command exited with status {rc}")
            run.unchanged(ticket)
            run.broken_providers.add(provider_of(attempt))
            if rc in INTEGRITY_CODES or INTEGRITY_TEXT.search("\n".join(output)):
                emit("error: a signature or checksum check failed; no other way is tried")
                break
        if rc and step.optional:
            run.skipped.append(step.label or " ".join(step.argv))
            rc = 0
        if rc:
            break
    for line in run.summary(rc):
        emit(line)

    if pre_num is not None:
        post_rc, _ = await _capture(_with_sudo(snapshot_argv("post", desc, pre_num), True, sudo))
        if not post_rc:
            emit(f"snapshot {pre_num} closed")
    return rc
