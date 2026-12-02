"""Planning: from an intent to a plan you can inspect, before anything executes.

Two stages, with no system changes in either:

- draft():    resolve every requested name to candidates (queries only). The draft
              may still need choices: ties to pick, forks to confirm.
- finalize(): take the chosen candidates, check that every requested native flag
              has an equivalent in the chosen backend, and build the native steps.
              A flag without an equivalent refuses the whole plan, with the reason.

A Plan is data: its commands, the packages, the notices, and whether a snapshot is
taken. Executing it is a separate step (transaction.py).
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field

from . import capabilities, frontends, resolver
from .backends import BackendError, Step
from .model import Candidate, Intent
from .names import SYSTEM_MANAGERS, foreign_manager
from .resolver import Resolution
from .transaction import elevate, snapper_enabled

EXIT_REFUSED = 4


class PlanError(Exception):
    """The plan cannot be built. `code` is the exit status uni should return."""

    def __init__(self, message: str, code: int = EXIT_REFUSED):
        super().__init__(message)
        self.message = message
        self.code = code


@dataclass
class Draft:
    intent: Intent
    resolutions: list[Resolution]
    failures: list[tuple[int, str]] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.failures

    def ties(self) -> list[int]:
        return [i for i, r in enumerate(self.resolutions) if r.tie and r.skipped is None]

    def forks(self) -> list[int]:
        """Replacements (fork relations) the user has not accepted yet."""
        if self.intent.accept_replacement:
            return []
        return [i for i, r in enumerate(self.resolutions) if r.replacement and r.skipped is None]


@dataclass
class Plan:
    op: str
    syntax: str
    items: list[tuple[str, Candidate]]  # requested term -> chosen candidate
    steps: list[Step]
    flags: frozenset[str]
    notices: list[str]
    snapshot: bool
    skipped: list[tuple[str, Candidate]] = field(default_factory=list)  # --needed: already installed
    # Sources in this plan that are another distribution's package manager. Running them needs
    # a confirmation of its own, which -y does not give.
    foreign: list[str] = field(default_factory=list)
    resolution: list[dict] = field(default_factory=list)  # what was understood, and why

    @property
    def label(self) -> str:
        return f"{self.op} " + " ".join(c.ref for _, c in self.items)

    def commands(self) -> list[list[str]]:
        return [s.argv for s in self.steps]

    def render(self, sudo: str = "sudo") -> list[str]:
        """Human-readable plan, as the interface and plain mode show it."""
        lines = ["Plan"]
        lines += [f"  {c.source:<8} {c.arg} {c.pin or c.version}".rstrip() for _, c in self.items]
        for term, cand in self.skipped:
            lines.append(f"  already installed, skipped: {cand.source} {cand.ref} ({term})")
        if self.flags:
            names = ", ".join(sorted(self.flags))
            lines.append(f"  native flags: {names}")
        if self.steps:
            lines += ["", "Commands"]
            if self.snapshot:
                lines.append("  snapshot before and after (snapper)")
            for step in self.steps:
                lines.append("  $ " + " ".join(elevate(step, sudo)))
        if self.notices:
            lines += [""] + self.notices
        return lines

    def to_dict(self) -> dict:
        return {
            "op": self.op,
            "syntax": self.syntax,
            "items": [{"term": t, **asdict(c)} for t, c in self.items],
            "flags": sorted(self.flags),
            "commands": self.commands(),
            "snapshot": self.snapshot,
            "skipped": [{"term": t, **asdict(c)} for t, c in self.skipped],
            "foreign_managers": self.foreign,
            "resolution": self.resolution,
        }


def draft(intent: Intent, ctx: resolver.Context) -> Draft:
    """Resolve every term. Queries only; nothing is changed."""
    remove = intent.op == "remove"
    # With an explicit source, the flags can be checked before anything is looked up.
    if remove and intent.flags and intent.source in ctx.backends:
        problems = capabilities.unsupported(ctx.backends[intent.source], intent.flags)
        if problems:
            message = "cannot build this plan:\n  " + "\n  ".join(problems)
            return Draft(intent, [], [(EXIT_REFUSED, message)])
    resolutions: list[Resolution] = []
    failures: list[tuple[int, str]] = []
    for term in intent.terms:
        res = resolver.resolve(term, ctx, intent.source, installed_only=remove, syntax=intent.syntax,
                               hints=intent.hints_for(term))
        decorated = res.spec is not None and bool(res.spec.version or res.spec.branch or res.spec.arch)
        if res.error is None and intent.op == "install" and intent.needed and not decorated:
            # --needed: a term whose candidate is already installed needs no action.
            for cand in res.ranked:
                if ctx.backends[cand.source].installed(cand.ref):
                    res.skipped = cand
                    break
        resolutions.append(res)
        if res.error:
            failures.append((res.code or 1, res.error))
    return Draft(intent, resolutions, failures)


def default_choice(res: Resolution) -> Candidate:
    """What a term resolves to without asking: the installed match with --needed, else the best."""
    return res.skipped if res.skipped is not None else res.best


def _translated(intent: Intent, res: Resolution, cand: Candidate) -> bool:
    """Whether the plan does something other than what the typed words literally say."""
    typed = res.spec.typed if res.spec else res.term
    implied = frontends.FRONTENDS[intent.syntax].backend
    if cand.arg != typed:
        return True
    return intent.source is None and implied is not None and cand.source != implied


def _understood_as(ctx: resolver.Context, intent: Intent, res: Resolution, cand: Candidate) -> list[str]:
    """What was typed, what it was taken to mean, the evidence, and why this source."""
    typed = res.spec.typed if res.spec else res.term
    implied = frontends.FRONTENDS[intent.syntax].backend
    order = ctx.enabled_ids()
    ranking = ", ".join(f"{s} {ctx.priority(s)}" for s in order)
    lines = [f"Understood as: {intent.op} {typed} -> {cand.source} {cand.arg}"]
    options = " ".join(f"{k}={v}" for k, v in intent.hints_for(res.term).items())
    lines.append(f"  typed:    '{typed}' in {intent.syntax} syntax" + (f" ({options})" if options else ""))
    if res.spec and res.identity:
        lines.append(f"  meaning:  {res.identity.describe(res.spec)}")
    if res.why(cand):
        lines.append(f"  evidence: {res.why(cand)}")
    if intent.source is not None:
        lines.append(f"  chosen:   {cand.source}, because it was named (--from or the route setting)")
    else:
        pinned = [p for p in ctx.cfg["pins"].values() if ctx.concrete(p) == cand.source]
        how = "pinned, or " if pinned else ""
        lines.append(f"  chosen:   {cand.source}, {how}the first source in your list with a verified match "
                     f"(priorities: {ranking})")
        lines += [f"  skipped:  {sid}: {why}" for sid, why in res.skipped_before(cand, order)]
    if implied is not None and intent.source is None:
        lines.append(f"  ({intent.syntax} commands normally use {implied}. Change priorities in the config, "
                     "or set [syntax] notice = false to hide this.)")
    return lines


def finalize(d: Draft, chosen: list[Candidate], ctx: resolver.Context, cfg: dict,
             assume_yes: bool = False) -> Plan:
    """Build the plan for the chosen candidates. Raises PlanError if it cannot be valid."""
    intent = d.intent
    remove = intent.op == "remove"
    if len(chosen) != len(intent.terms):
        raise PlanError("internal: one candidate is needed per requested name", code=1)

    skipped = [(res.term, cand) for res, cand in zip(d.resolutions, chosen) if res.skipped is not None]
    items = [(term, cand) for term, cand, res in zip(intent.terms, chosen, d.resolutions) if res.skipped is None]

    unique: dict[tuple[str, str, str], Candidate] = {}
    for _, cand in items:
        unique.setdefault((cand.source, cand.arg, cand.pin), cand)
    cands = list(unique.values())
    for cand in cands:
        if any(part.startswith("-") or any(ch.isspace() for ch in part)
               for part in (cand.arg, cand.pin or "0", cand.remote or "0")):
            raise PlanError(f"refusing to pass '{cand.arg}' to {cand.source}: it could be read as an option")

    # Every native flag must have an equivalent in every backend that receives a package.
    if remove and intent.flags:
        problems: list[str] = []
        for cand in cands:
            problems += capabilities.unsupported(ctx.backends[cand.source], intent.flags)
        if problems:
            raise PlanError("cannot build this plan:\n  " + "\n  ".join(problems)
                            + "\nRemove the flag, or name a source that supports it.")

    by_backend: dict[str, list[Candidate]] = {}
    for cand in cands:
        by_backend.setdefault(cand.source, []).append(cand)
    steps: list[Step] = []
    for sid, group in by_backend.items():
        backend = ctx.backends[sid]
        try:
            if remove:
                steps += backend.remove(group, assume_yes or intent.yes, intent.flags)
            else:
                steps += backend.install(group, assume_yes or intent.yes)
        except BackendError as exc:
            raise PlanError(str(exc)) from exc

    notices: list[str] = []
    if not remove:
        for sid, group in by_backend.items():
            notices += getattr(ctx.backends[sid], "notices", lambda _: [])(group)
    resolution: list[dict] = []
    for term, cand, res in zip(intent.terms, chosen, d.resolutions):
        if res.skipped is not None:
            continue
        if cfg["syntax"]["notice"] and res.spec is not None and (
                _translated(intent, res, cand)
                or (intent.source is None and res.skipped_before(cand, ctx.enabled_ids()))):
            notices += _understood_as(ctx, intent, res, cand)
        # What happened to a decoration is always said, whatever the notice setting.
        notices += [f"note ({term}): {note}" for note in res.decoration_notes.get(cand.source, [])]
        if res.suggestions:
            notices.append(f"Not installed, only unverified suggestions for '{term}' in higher-ranked sources:")
            notices += [f"  {s.cand.source} {s.cand.ref}: {s.why}\n    to accept: {s.command(intent.op)}"
                        for s in res.suggestions]
        resolution.append({
            "term": term, "meaning": res.identity.describe(res.spec) if res.identity and res.spec else "",
            "source": cand.source, "name": cand.ref, "evidence": res.why(cand),
            "skipped_sources": [{"source": s, "why": w} for s, w in
                                res.skipped_before(cand, ctx.enabled_ids())] if intent.source is None else [],
            "suggestions": [{"source": s.cand.source, "name": s.cand.ref, "why": s.why} for s in res.suggestions],
        })

    foreign = sorted({c.source for c in cands if foreign_manager(c.source, ctx.native)}) if steps else []
    for sid in foreign:
        notices.append(
            f"WARNING: {sid} is not this system's package manager ({ctx.native or 'none detected'}). It would "
            f"put {SYSTEM_MANAGERS[sid]} packages over this system, which can break it. This needs its own "
            "confirmation; -y does not give it.")

    return Plan(
        op=intent.op,
        syntax=intent.syntax,
        items=items,
        steps=steps,
        flags=intent.flags,
        notices=notices,
        snapshot=snapper_enabled(cfg) and bool(steps),
        skipped=skipped,
        foreign=foreign,
        resolution=resolution,
    )


def preview(d: Draft, cand: Candidate, ctx: resolver.Context) -> str:
    """The command one candidate would run, for the picker."""
    remove = d.intent.op == "remove"
    backend = ctx.backends[cand.source]
    try:
        if remove:
            steps = backend.remove([cand], True, d.intent.flags)
        else:
            steps = backend.install([cand], True)
    except BackendError as exc:
        return str(exc)
    return " ; ".join(" ".join(s.argv) for s in steps)
