"""Update rules: hold a package, skip one version, pause until a date, or allow only small steps.

`apply` is pure. A rule that cannot be judged hides the update (fails closed), and a rules file
that cannot be read stops updating altogether rather than updating something that was held.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from datetime import date
from pathlib import Path

from .. import config
from . import files

KINDS = ("hold", "skip", "pause", "level")
LEVELS = ("patch", "minor")
# Also safe inside a comma separated exclude list: no commas, spaces, globs or leading dash.
NAME = re.compile(r"[A-Za-z0-9@_+][A-Za-z0-9@._+:/~-]{0,200}")
VERSION = re.compile(r"[0-9A-Za-z][0-9A-Za-z.+_:~!-]{0,100}")


class RulesError(Exception):
    pass


def source_id(source: str) -> str:
    return "aur" if source in ("paru", "yay") else source


@dataclass(frozen=True)
class Rule:
    source: str
    name: str
    kind: str
    value: str = ""  # skip: the version; pause: the first day it is offered again; level: patch or minor
    note: str = ""

    def check(self) -> "Rule":
        if self.kind not in KINDS:
            raise RulesError(f"unknown rule '{self.kind}'")
        if not NAME.fullmatch(self.name) or not re.fullmatch(r"[a-z]+", self.source):
            raise RulesError(f"not a package name: {self.source!r} {self.name!r}")
        if self.kind == "skip" and not VERSION.fullmatch(self.value):
            raise RulesError("skip needs the version to skip")
        if self.kind == "level" and self.value not in LEVELS:
            raise RulesError("level must be patch or minor")
        if self.kind == "pause":
            try:
                date.fromisoformat(self.value)
            except ValueError:
                raise RulesError("pause needs a date, YYYY-MM-DD") from None
        return self

    def expired(self, today: date) -> bool:
        return self.kind == "pause" and today >= date.fromisoformat(self.value)

    def describe(self) -> str:
        text = {"hold": "held", "skip": f"version {self.value} skipped", "pause": f"paused until {self.value}",
                "level": f"only {self.value} updates"}[self.kind]
        return text + (f" ({self.note})" if self.note else "")


def path() -> Path:
    return config.config_dir() / "rules.json"


def load(file: Path | None = None) -> list[Rule]:
    try:
        data = files.load(file or path(), "rules")
        return [Rule(**r).check() for r in data["rules"]] if data else []
    except (files.FileError, KeyError, TypeError) as exc:
        raise RulesError(f"cannot use the update rules: {exc}") from exc


def _change(edit, file: Path | None) -> list[Rule]:
    file = file or path()
    with files.lock(file):
        rules = edit([r for r in load(file) if not r.expired(date.today())])
        files.save(file, "rules", {"rules": [asdict(r) for r in rules]})
    return rules


def add(rule: Rule, file: Path | None = None) -> list[Rule]:
    """One rule of each kind per package; a new one replaces the old."""
    rule = Rule(source_id(rule.source), rule.name, rule.kind, rule.value, rule.note).check()
    key = (rule.source, rule.name, rule.kind)
    return _change(lambda old: [r for r in old if (r.source, r.name, r.kind) != key] + [rule], file)


def remove(source: str, name: str, kind: str | None = None, file: Path | None = None) -> int:
    source = source_id(source)
    dropped = []

    def edit(old):
        keep = [r for r in old if not (r.source == source and r.name == name and kind in (None, r.kind))]
        dropped.append(len(old) - len(keep))
        return keep

    _change(edit, file)
    return dropped[0]


def _parts(version: str) -> tuple[int, int, int, int] | None:
    """(epoch, major, minor, patch) of the upstream version, or None when it does not look like one."""
    m = re.match(r"(?:(\d+):)?v?(\d+)(?:\.(\d+))?(?:\.(\d+))?(?![0-9A-Za-z])", version)
    return tuple(int(g or 0) for g in m.groups()) if m else None


def _hides(rule: Rule, old: str, new: str) -> str:
    if rule.kind in ("hold", "pause"):
        return rule.describe()
    if rule.kind == "skip":
        if not new:
            return "cannot compare: no version offered, and one is skipped"
        return rule.describe() if new == rule.value else ""
    before, after = _parts(old), _parts(new)
    if before is None or after is None:
        return f"cannot compare '{old}' with '{new}' ({rule.describe()})"
    same = 3 if rule.value == "patch" else 2
    return rule.describe() if before[:same] != after[:same] else ""


def apply(items, rules: list[Rule], today: date, once: frozenset = frozenset()):
    """(offered, [(item, reason)]). `once`: (source, name) pairs updated this time despite their rules."""
    offered, hidden = [], []
    for item in items:
        key = (source_id(item.source), item.name)
        reason = ""
        if key not in once:
            if "native-hold" in item.flags:
                reason = f"held by {item.source} itself"
            for rule in rules:
                if not reason and (rule.source, rule.name) == key and not rule.expired(today):
                    reason = _hides(rule, item.old, item.new)
        if reason:
            hidden.append((item, reason))
        else:
            offered.append(item)
    return offered, hidden
