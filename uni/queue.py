"""The action queue: collect installs and removals, then run them as few commands as possible.

`compose` turns actions into commands; the Queue class is the persistent queue that the command
line and Sunshine Store share, with per-item state and history.
"""

from __future__ import annotations

import json
import time
from dataclasses import asdict, dataclass
from pathlib import Path

from . import config, detect
from .backends import Backend, BackendError, Step
from .engine import files, history
from .model import Candidate
from .names import foreign_manager

OPS = ("remove", "install")  # removals run first, so a swap does not hit a package conflict
@dataclass(frozen=True)
class Action:
    op: str  # "install" | "remove"
    source: str
    ref: str
    remote: str | None = None


def merge(actions: list[Action]) -> list[Action]:
    """One action per package. A later action for the same package replaces the earlier one."""
    latest: dict[tuple[str, str], Action] = {}
    for action in actions:
        if action.op not in OPS:
            raise ValueError(f"unknown queue operation '{action.op}'")
        latest.pop((action.source, action.ref), None)
        latest[(action.source, action.ref)] = action
    return list(latest.values())


def compose(actions: list[Action], available: dict[str, Backend], yes: bool = True) -> list[Step]:
    """The commands for a whole queue: one per source and operation where the manager allows it."""
    actions = merge(actions)
    missing = sorted({a.source for a in actions if a.source not in available})
    if missing:
        raise ValueError("not available on this system: " + ", ".join(missing))
    # Native system packages first: later sources may depend on them.
    rank = {s: i for i, s in enumerate(detect.ORDER)}
    steps: list[Step] = []
    for op in OPS:
        sources = sorted({a.source for a in actions if a.op == op}, key=lambda s: rank.get(s, 99))
        for source in sources:
            cands = [Candidate(source, a.ref, remote=a.remote)
                     for a in actions if a.op == op and a.source == source]
            backend = available[source]
            if op == "install":
                steps += backend.install(cands, yes)
            else:
                steps += backend.remove(cands, yes, frozenset())
    return steps


class QueueBusy(Exception):
    pass


PENDING = ("waiting", "failed")
FINISHED = ("succeeded", "failed", "cancelled", "skipped", "interrupted")
MOVES = ("next", "last", "up", "down")


@dataclass
class Entry:
    id: int
    op: str
    source: str
    ref: str
    remote: str | None = None
    state: str = "waiting"  # waiting, running, succeeded, failed, cancelled, skipped, interrupted
    reason: str = ""
    origin: str = "cli"

    @property
    def action(self) -> Action:
        return Action(self.op, self.source, self.ref, self.remote)


def _check(action: Action) -> Action:
    if action.op not in OPS:
        raise ValueError(f"unknown queue operation '{action.op}'")
    for part in (action.source, action.ref, action.remote or "x"):
        if (not isinstance(part, str) or not part or part.startswith("-")
                or any(c.isspace() or not c.isprintable() for c in part)):
            raise ValueError(f"refusing to queue {part!r}: it could be read as an option")
    return action


class Queue:
    """The one persistent queue, shared by the command line and the store.

    Every change is made under a file lock. Items run in the order uni would choose (removals
    first, system packages first) until one is moved by hand; from then on in the order shown.
    An item that was running when its process died becomes "interrupted" and is never replayed
    unasked.
    """

    def __init__(self, path: Path | None = None):
        self.path = path or config.state_dir() / "queue.json"
        self._runner = self.path.with_name(self.path.name + ".run")

    # ---- the file
    def _read(self) -> dict:
        try:
            try:
                legacy = json.loads(self.path.read_bytes()[: files.LIMIT])
            except (FileNotFoundError, ValueError):
                legacy = None
            if isinstance(legacy, list):  # the list uni 0.6 and older kept
                data = {"manual": False, "items": [asdict(Entry(n, **item)) for n, item in enumerate(legacy, 1)]}
            else:
                data = files.load(self.path, "queue") or {"manual": False, "items": []}
            entries = [Entry(**item) for item in data["items"]]
            for e in entries:
                _check(e.action)
        except (OSError, files.FileError, ValueError, TypeError, KeyError) as exc:
            raise config.ConfigError(f"cannot read the queue {self.path}: {exc}") from exc
        return {"manual": bool(data.get("manual")), "items": entries}

    def _change(self, edit):
        with files.lock(self.path):
            data = self._read()
            if any(e.state == "running" for e in data["items"]):
                with files.lock(self._runner, wait=False) as free:
                    if free:  # whoever ran it is gone
                        for e in data["items"]:
                            if e.state == "running":
                                e.state, e.reason = "interrupted", "interrupted, check what is installed"
            result = edit(data)
            files.save(self.path, "queue", {"manual": data["manual"] and bool(data["items"]),
                                            "items": [asdict(e) for e in data["items"]]})
        return result

    # ---- reading and arranging
    def items(self) -> list[Entry]:
        """Every item, in the order it would run."""
        if not self.path.exists():
            return []
        return self._ordered(self._change(lambda data: data))

    @staticmethod
    def _ordered(data: dict) -> list[Entry]:
        if data["manual"]:
            return list(data["items"])
        rank = {s: i for i, s in enumerate(detect.ORDER)}
        return sorted(data["items"], key=lambda e: (OPS.index(e.op), rank.get(e.source, 99), e.source))

    def load(self) -> list[Action]:
        """What is still to be done."""
        return [e.action for e in self.items() if e.state in PENDING]

    def add(self, *new: Action, origin: str = "cli") -> list[Action]:
        new = merge([_check(a) for a in new])

        def edit(data):
            keys = {(a.source, a.ref) for a in new}
            data["items"] = [e for e in data["items"] if e.state == "running" or (e.source, e.ref) not in keys]
            last = max((e.id for e in data["items"]), default=0)
            data["items"] += [Entry(last + n, a.op, a.source, a.ref, a.remote, origin=origin)
                              for n, a in enumerate(new, 1)]

        self._change(edit)
        return self.load()

    def _find(self, data: dict, ident: int, states: tuple) -> Entry:
        entry = next((e for e in data["items"] if e.id == ident), None)
        if entry is None:
            raise ValueError(f"no queue item {ident}")
        if entry.state not in states:
            raise ValueError(f"queue item {ident} is {entry.state}")
        return entry

    def move(self, ident: int, where: str) -> None:
        if where not in MOVES:
            raise ValueError(f"move to one of {', '.join(MOVES)}")

        def edit(data):
            items = self._ordered(data)
            entry = self._find(data, ident, ("waiting",))
            at = items.index(entry)
            items.pop(at)
            first = next((i for i, e in enumerate(items) if e.state == "waiting"), len(items))
            to = {"next": first, "last": len(items), "up": max(at - 1, 0), "down": min(at + 1, len(items))}[where]
            items.insert(to, entry)
            data["items"], data["manual"] = items, True

        self._change(edit)

    def remove(self, ident: int) -> None:
        self._change(lambda d: d["items"].remove(self._find(d, ident, ("waiting", *FINISHED))))

    def cancel(self, ident: int | None = None) -> int:
        """Waiting items only: a command that is already changing the system is left to finish."""
        def edit(data):
            chosen = ([self._find(data, ident, ("waiting",))] if ident is not None
                      else [e for e in data["items"] if e.state == "waiting"])
            for e in chosen:
                e.state, e.reason = "cancelled", ""
            return len(chosen)

        return self._change(edit)

    def retry(self, ident: int | None = None) -> int:
        """One finished item, or every failed one."""
        def edit(data):
            chosen = ([self._find(data, ident, FINISHED)] if ident is not None
                      else [e for e in data["items"] if e.state == "failed"])
            for e in chosen:
                e.state, e.reason = "waiting", ""
            return len(chosen)

        return self._change(edit)

    def clear_finished(self) -> None:
        self._change(lambda d: d.update(items=[e for e in d["items"] if e.state not in FINISHED]))

    def clear(self) -> None:
        self._change(lambda d: d.update(items=[e for e in d["items"] if e.state == "running"]))

    # ---- running
    def run(self, available: dict[str, Backend], execute, native: str | None = None, yes: bool = False,
            allow_foreign: bool = False, origin: str = "cli", on_event=None) -> int:
        """Run what is pending now (items added while running wait for the next run).

        `execute(steps, label, info, emit)` runs the commands of one batch and returns the exit code;
        it puts a snapshot number in `info["snapshot"]` and passes captured output lines to `emit`.
        A failed batch does not stop other sources; further items of that source keep waiting.
        """
        emit_event = on_event or (lambda event: None)
        with files.lock(self._runner, wait=False) as got:
            if not got:
                raise QueueBusy("the queue is already running")
            taken = [e.id for e in self.items() if e.state in PENDING]
            if not taken:
                return 0
            self._change(lambda d: [setattr(e, "state", "waiting") for e in d["items"] if e.id in taken])
            result, broken = 0, set()
            while True:
                group = self._change(lambda d: self._claim(d, taken, broken, native, allow_foreign))
                if not group:
                    break
                rc = self._run_group(group, available, execute, yes, origin, emit_event)
                if rc:
                    result = result or rc
                    broken.add(group[0].source)
            states = {e.id: e.state for e in self.items() if e.id in taken}
            if any(s == "skipped" for s in states.values()):
                result = result or 4
            if all(s == "succeeded" for s in states.values()):
                self._change(lambda d: d.update(items=[e for e in d["items"] if e.id not in states]))
            emit_event({"type": "done", "code": result})
            return result

    def _claim(self, data, taken, broken, native, allow_foreign) -> list[Entry]:
        """Mark the next batch (one operation of one source) as running and return it."""
        waiting = [e for e in self._ordered(data) if e.id in taken and e.state == "waiting"]
        if not allow_foreign:
            for e in waiting:
                if foreign_manager(e.source, native):
                    e.state, e.reason = "skipped", "another distribution's package manager, not confirmed"
        waiting = [e for e in waiting if e.state == "waiting" and e.source not in broken]
        group = []
        for e in waiting:
            if (e.op, e.source) != (waiting[0].op, waiting[0].source):
                break
            e.state = "running"
            group.append(e)
        return group

    def _run_group(self, group, available, execute, yes, origin, emit_event) -> int:
        op, source = group[0].op, group[0].source
        for e in group:
            emit_event({"type": "started", "op": e.id, "action": op, "source": source, "name": e.ref})
        backend = available.get(source)

        def installed(ref):
            try:
                return None if backend is None else bool(backend.installed(ref))
            except (BackendError, OSError):
                return None

        started = time.time()
        before = {e.id: installed(e.ref) for e in group}
        steps, output, info, reason, rc = [], [], {}, "", 1
        interrupted = False

        def line(text):
            output.append(text)
            emit_event({"type": "line", "op": group[0].id, "text": text})

        try:
            steps = compose([e.action for e in group], available, yes=yes)
            rc = execute(steps, f"queue: {op} " + " ".join(e.ref for e in group), info, line)
        except KeyboardInterrupt:
            rc, interrupted, reason = 130, True, "interrupted, check what is installed"
        except Exception as exc:  # whatever went wrong, the item must not stay "running"
            rc, reason = 4, str(exc)
            line(reason)
        # after a failure, ask the manager which packages made it all the same
        done = {e.id: rc == 0 or (not interrupted and before[e.id] is (op == "remove")
                                  and installed(e.ref) is (op == "install")) for e in group}

        def edit(data):
            for e in data["items"]:
                if e.id in done:
                    e.state = "succeeded" if done[e.id] else "interrupted" if interrupted else "failed"
                    e.reason = "" if done[e.id] else reason or f"exit status {rc}"

        self._change(edit)
        history.record(op, [{"source": source, "name": e.ref, "before": before[e.id]} for e in group],
                       [s.argv for s in steps], rc, started, origin, output, info.get("snapshot"), reason)
        for e in group:
            emit_event({"type": "done", "op": e.id, "ok": done[e.id], "code": 0 if done[e.id] else rc,
                        "reason": "" if done[e.id] else reason or "failed"})
        if interrupted:
            raise KeyboardInterrupt
        return rc
