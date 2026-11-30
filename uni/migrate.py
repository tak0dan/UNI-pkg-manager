"""Windows package migration: put the programs on this PC under a package manager.

`scan` reads what is installed (`winget list`), and for every program that no package manager
tracks, looks for the same program in winget (then Chocolatey, then Scoop). Reinstalling that
package over the existing program hands it to the package manager, so updates work from then on.

Rules that keep this safe:
- Nothing is uninstalled.
- Only exact winget name matches are selected by default. Anything uncertain is listed, not
  touched; a Chocolatey or Scoop id match is offered in the menu but never ticked for you.
- Drivers, runtimes and other system components are skipped.
- A plan can be exported to a file, reviewed or edited, and applied later or on another PC.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path

from . import backends
from .backends import Step

AGREE = ["--accept-package-agreements", "--accept-source-agreements"]

# status values
MATCHED = "match"        # untracked program with exactly one exact-name package: selected by default
MANAGED = "managed"      # winget already tracks it: reinstalled only with --reinstall-managed
AMBIGUOUS = "ambiguous"  # several packages fit: the user must choose
UNMATCHED = "unmatched"  # no package found
SYSTEM = "system"        # driver, runtime or Windows component: left alone
REVIEW = "review"        # same package id in Chocolatey or Scoop: offered, never selected for you

_SYSTEM = re.compile(
    r"redistributable|\bruntime\b|\bdriver|\bupdate for\b|\bhotfix\b|\bkb\d{6,}|\.net\b|"
    r"windows (sdk|software development|kit)|\bwebview2\b|visual c\+\+|chipset|firmware|realtek|"
    r"nvidia (graphics|physx|hd audio|frameview)|amd (software|chipset)|intel\(r\)|"
    r"^iis\b|^vs_|^microsoft (windows|sql server|system clr)|visual studio (installer|tools for)|"
    r"sql server .*(management objects|localdb|clr types)|extensions for sql server|maintenance service", re.I)


@dataclass
class Item:
    name: str
    installed_id: str
    version: str
    status: str
    provider: str = ""
    package: str = ""
    options: str = ""  # ambiguous: the candidate ids

    @property
    def selected_by_default(self) -> bool:
        return self.status == MATCHED


def normalize(name: str) -> str:
    """'7-Zip 24.08 (x64 edition)' and '7-Zip' compare equal."""
    text = name.lower()
    text = re.sub(r"\((?:[^)]*(?:x64|x86|64-bit|32-bit|arm64|user|machine|[a-z]{2}-[a-z]{2})[^)]*)\)", " ", text)
    text = re.sub(r"\b(?:version|ver\.?)\s+", " ", text)
    text = re.sub(r"\bv?\d+(?:\.\d+)+[a-z]?\b", " ", text)
    text = re.sub(r"\b(?:x64|x86|64-bit|32-bit|arm64)\b", " ", text)
    return re.sub(r"[^a-z0-9+#]+", "", text)


def installed_programs(run=backends.run) -> list[dict]:
    rc, out = run(["winget", "list", "--accept-source-agreements"], timeout=180)
    rows = backends._parse_winget_table(out)
    if not rows:
        raise RuntimeError(f"`winget list` returned nothing usable (exit {rc})")
    return rows


def _winget_matches(name: str, run) -> list[str]:
    query = re.sub(r"\s*\(.*?\)|\s+v?\d+(\.\d+)+.*$", "", name).strip() or name
    _, out = run(["winget", "search", "--name", query, "--source", "winget", "--accept-source-agreements"],
                 timeout=60)
    want = normalize(name)
    return [r["Id"] for r in backends._parse_winget_table(out)
            if normalize(r.get("Name", "")) == want and "…" not in r["Id"]]


def _by_locale(name: str, ids: list[str]) -> list[str]:
    """Language editions share one display name: keep the base package or the installed language."""
    base = next((i for i in ids if all(o == i or o.startswith(i + ".") for o in ids)), None)
    if len(ids) < 2 or base is None:
        return ids
    found = re.search(r"\b([a-z]{2}-[A-Z]{2})\b", name)
    if found is None or found.group(1) == "en-US":
        return [base]
    localized = f"{base}.{found.group(1)}".lower()
    exact = [i for i in ids if i.lower() == localized]
    return exact or ids


def _fallback_matches(name: str, others: dict, run) -> tuple[str, str] | None:
    """An exact package id in Chocolatey or Scoop, for programs winget does not have."""
    slug = normalize(name)
    dashed = re.sub(r"[^a-z0-9]+", "-", re.sub(r"\s*\(.*?\)|\s+v?\d+(\.\d+)+.*$", "", name.lower())).strip("-")
    for provider in ("choco", "scoop"):
        backend = others.get(provider)
        if backend is None or not slug:
            continue
        for candidate in dict.fromkeys((dashed, slug)):
            if candidate and backend.query(candidate):
                return provider, candidate
    return None


def scan(run=backends.run, others: dict | None = None,
         progress: Callable[[str], None] = lambda _: None) -> list[Item]:
    rows = installed_programs(run)
    items: list[Item] = []
    seen: set[str] = set()
    for i, row in enumerate(rows, 1):
        name, ident, version = row.get("Name", ""), row["Id"], row.get("Version", "")
        source = row.get("Source", "").lower()
        if not name or ident in seen:
            continue
        seen.add(ident)
        if source == "msstore" or ident.startswith("MSIX\\") or _SYSTEM.search(name):
            items.append(Item(name, ident, version, SYSTEM))
        elif source == "winget" and "…" not in ident:
            items.append(Item(name, ident, version, MANAGED, "winget", ident))
        elif "…" in name:
            items.append(Item(name, ident, version, UNMATCHED))
        else:
            progress(f"[{i}/{len(rows)}] looking for {name}")
            found = _by_locale(name, _winget_matches(name, run))
            if len(found) == 1:
                items.append(Item(name, ident, version, MATCHED, "winget", found[0]))
            elif found:
                items.append(Item(name, ident, version, AMBIGUOUS, "winget", "", " ".join(found[:6])))
            else:
                other = _fallback_matches(name, others or {}, run)
                if other:
                    items.append(Item(name, ident, version, REVIEW, *other))
                else:
                    items.append(Item(name, ident, version, UNMATCHED))
    return items


def step_for(item: Item) -> Step:
    """Install the package over the program that is already there."""
    if item.provider == "winget":
        argv = ["winget", "install", "--id", item.package, "--exact", "--source", "winget",
                "--force", "--silent", *AGREE]
    elif item.provider == "choco":
        argv = ["choco", "install", item.package, "-y", "--force"]
    elif item.provider == "scoop":
        argv = ["scoop", "install", item.package]
    else:
        raise ValueError(f"unknown provider '{item.provider}'")
    return Step(argv, label=item.name)


def select(items: list[Item], reinstall_managed: bool = False) -> list[Item]:
    return [i for i in items if i.package and
            (i.selected_by_default or (reinstall_managed and i.status == MANAGED))]


_PACKAGE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]*$")


def export(items: list[Item], path: Path) -> None:
    path.write_text(json.dumps({"uni_migration": 1, "items": [asdict(i) for i in items]}, indent=2),
                    encoding="utf-8")


def load(path: Path) -> list[Item]:
    """Read an exported plan. The file may come from elsewhere, so every id is checked."""
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("uni_migration") != 1:
        raise ValueError(f"{path} is not a uni migration file")
    items = [Item(**entry) for entry in data["items"]]
    for item in items:
        if item.package and not (_PACKAGE_ID.match(item.package)
                                 and item.provider in ("winget", "choco", "scoop")):
            raise ValueError(f"{path}: refusing package '{item.package}' from '{item.provider}'")
    return items


def summary(items: list[Item]) -> list[str]:
    titles = [(MATCHED, "Ready to migrate"), (REVIEW, "Check by hand (same id elsewhere, not selected)"), (AMBIGUOUS, "Several packages fit (choose by hand)"),
              (UNMATCHED, "No package found"), (MANAGED, "Already tracked by winget"),
              (SYSTEM, "System components (left alone)")]
    lines: list[str] = []
    for status, title in titles:
        group = [i for i in items if i.status == status]
        if not group:
            continue
        lines.append(f"{title}: {len(group)}")
        if status in (MATCHED, REVIEW, AMBIGUOUS, UNMATCHED):
            for i in group:
                extra = f"  ->  {i.provider} {i.package}" if i.package else \
                    (f"  ->  {i.options}" if i.options else "")
                lines.append(f"  {i.name} {i.version}".rstrip() + extra)
    return lines
