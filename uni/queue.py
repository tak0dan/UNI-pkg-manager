"""The action queue: collect installs and removals, then run them as few commands as possible.

`compose` is the engine (Sunshine Store uses it too); the Queue class keeps `uni queue`'s
list on disk between commands.
"""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass
from pathlib import Path

from . import config
from .backends import Backend, Step
from .model import Candidate

OPS = ("remove", "install")  # removals run first, so a swap does not hit a package conflict
# Native system packages first: later sources may depend on them.
SOURCE_ORDER = ("pacman", "apt", "dnf", "zypper", "winget", "msstore", "choco", "scoop", "aur", "paru", "yay",
                "flatpak", "snap", "nix", "brew", "appimage")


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
    rank = {s: i for i, s in enumerate(SOURCE_ORDER)}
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


class Queue:
    def __init__(self, path: Path | None = None):
        self.path = path or config.state_dir() / "queue.json"

    def load(self) -> list[Action]:
        try:
            return [Action(**item) for item in json.loads(self.path.read_text(encoding="utf-8"))]
        except FileNotFoundError:
            return []
        except (OSError, ValueError, TypeError) as exc:
            raise config.ConfigError(f"cannot read the queue {self.path}: {exc}") from exc

    def save(self, actions: list[Action]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + ".tmp")
        tmp.write_text(json.dumps([asdict(a) for a in actions], indent=1), encoding="utf-8")
        os.replace(tmp, self.path)

    def add(self, *new: Action) -> list[Action]:
        actions = merge(self.load() + list(new))
        self.save(actions)
        return actions

    def clear(self) -> None:
        self.save([])
