"""What was run, by whom and how it ended: one JSON object per line, shared by the command line
and the store. Secrets in addresses and options are masked before anything is written."""

from __future__ import annotations

import json
import re
import time

from .. import config
from . import files

MAX_ENTRIES = 500
KEEP_LINES = 100  # of the output, at each end
LINE_LIMIT = 500

_SECRETS = (
    (re.compile(r"(\w+://)[^/\s@]+@"), r"\1***@"),
    (re.compile(r"(?i)(--?[\w-]*(?:token|password|passwd|secret|api-?key)[\w-]*(?:=|\s+))\S+"), r"\1***"),
    (re.compile(r"(?i)([?&](?:access_token|token|key|password|signature|sig|auth)=)[^&\s]+"), r"\1***"),
)


def mask(text: str) -> str:
    for pattern, put in _SECRETS:
        text = pattern.sub(put, text)
    return text


def clip(output: list[str]) -> list[str]:
    lines = [mask(line)[:LINE_LIMIT] for line in output]
    if len(lines) > 2 * KEEP_LINES:
        lines = [*lines[:KEEP_LINES], f"[{len(lines) - 2 * KEEP_LINES} lines left out]", *lines[-KEEP_LINES:]]
    return lines


def path():
    return config.state_dir() / "history.jsonl"


def entries() -> list[dict]:
    """Oldest first. A damaged line is passed over."""
    try:
        lines = path().read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    found = []
    for line in lines:
        try:
            entry = json.loads(line)
            if isinstance(entry, dict) and "id" in entry:
                found.append(entry)
        except ValueError:
            continue
    return found


def record(op: str, packages: list[dict], commands: list[list[str]], rc: int, started: float,
           origin: str = "cli", output: list[str] = (), snapshot: str | None = None, reason: str = "") -> str:
    """Add one entry and return its id ("" when it could not be written: history never fails a run).

    `packages`: {"source", "name", and when known "before": was it installed, "version"}."""
    entry = {"id": f"{time.time_ns():x}", "time": started, "seconds": round(time.time() - started, 1),
             "origin": origin, "op": op, "packages": packages, "commands": [mask(" ".join(c)) for c in commands],
             "rc": rc, "reason": mask(reason) or ("ok" if rc == 0 else "cancelled" if rc == 130 else "failed"),
             "snapshot": snapshot, "output": clip(list(output))}
    try:
        file = path()
        with files.lock(file):
            with open(file, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(entry) + "\n")
            lines = file.read_text(encoding="utf-8", errors="replace").splitlines()
            if len(lines) > MAX_ENTRIES * 1.2:
                files.write_text(file, "\n".join(lines[-MAX_ENTRIES:]) + "\n")
    except OSError:
        return ""
    return entry["id"]


def find(ident: str) -> dict:
    """By id or the start of one, when that names a single entry."""
    found = [e for e in entries() if ident and str(e["id"]).startswith(ident)]
    if len(found) != 1:
        raise ValueError(f"no history entry '{ident}'" if not found else f"'{ident}' names several entries")
    return found[0]


def search(status: str | None = None, op: str | None = None, source: str | None = None) -> list[dict]:
    return [e for e in entries()
            if (status is None or (e.get("rc") == 0) == (status == "ok"))
            and (op is None or e.get("op") == op)
            and (source is None or any(p.get("source") == source for p in e.get("packages", [])))]


def clear() -> None:
    with files.lock(path()):
        path().unlink(missing_ok=True)


def again(entry: dict) -> list[tuple[str, str, str]]:
    """(op, source, name) to queue to run an entry once more."""
    if entry.get("op") not in ("install", "remove") or not entry.get("packages"):
        raise ValueError(f"a '{entry.get('op')}' entry cannot be run again from history")
    return [(entry["op"], p["source"], p["name"]) for p in entry["packages"]]


def revert(entry: dict) -> list[tuple[str, str, str]]:
    """(op, source, name) that undo an entry. Only what it actually changed is undone: a package
    that was already in the wanted state before is left alone."""
    op = entry.get("op")
    if op not in ("install", "remove"):
        raise ValueError(f"a '{op}' entry cannot be reverted (an update needs `uni downgrade`)")
    if entry.get("rc") != 0:
        raise ValueError("this operation did not succeed; check what is installed instead of reverting")
    before = op == "remove"
    changed = [p for p in entry.get("packages", []) if p.get("before") is before]
    if not changed:
        raise ValueError("nothing to revert: it is not known to have changed any package")
    return [("remove" if op == "install" else "install", p["source"], p["name"]) for p in changed]
