"""Files that two packages both want: find them, describe the ways out, apply the chosen one.

pacman only reports "exists in filesystem" after it has failed. This module looks first (a built archive against what is
installed) or reads pacman's own failure text, and turns either into the same structured list. Every front end uses it:
`uni resolve` on a console, a window in Sunshine Store. Nothing here changes the system by itself: `plan()` returns the
commands, the caller runs them.

    python -m uni.conflicts parse < pacman-output     -> JSON list of conflicts
    python -m uni.conflicts options < json-list       -> JSON list of ways out
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys

MARK = "UNI-CONFLICT "      # a line a running build prints so a front end can open its window; the answer is read from stdin

_FAIL = re.compile(r"^(?P<pkg>\S+): (?P<path>/\S.*?) exists in filesystem(?: \(owned by (?P<owner>[^)]+)\))?\s*$")


def parse_pacman_output(text: str) -> list[dict]:
    """The conflicts named in pacman's "conflicting files" failure."""
    found = []
    for line in text.splitlines():
        m = _FAIL.match(line.strip())
        if m:
            found.append({"path": m["path"], "owner": (m["owner"] or "").strip(), "package": m["pkg"]})
    return found


def _run(argv, **_):
    p = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, check=False)

    class R:
        returncode, stdout = p.returncode, p.stdout
    return R


def find_conflicts(archives, names, command=_run) -> list[dict]:
    """Files a built package would put where another installed package already has its file."""
    found = []
    for archive in archives:
        listing = command(["pacman", "-Qlpq", "--", archive], quiet=True)
        for line in listing.stdout.decode("utf-8", "replace").splitlines():
            if not line or line.endswith("/"):
                continue
            path = "/" + line.lstrip("/")
            if not os.path.lexists(path) or (os.path.isdir(path) and not os.path.islink(path)):
                continue
            owner = command(["pacman", "-Qoq", "--", path], quiet=True)
            who = owner.stdout.decode("utf-8", "replace").strip()
            if owner.returncode == 0 and who and who not in names:
                found.append({"path": path, "owner": who})
    return found


def owners(conflicts) -> list[str]:
    return sorted({c["owner"] for c in conflicts if c.get("owner")})


def options(conflicts) -> list[dict]:
    """The ways out, for any front end to show. Always ends with a way to change nothing."""
    who = ", ".join(owners(conflicts)) or "the other package"
    return [
        {"id": "overwrite", "label": "Overwrite those files",
         "detail": f"Replaces only these files. {who} stays installed, but they then belong to the new package."},
        {"id": "remove", "label": f"Remove {who} first",
         "detail": "Uninstalls the other package, then installs the new one. It can break what depends on it."},
        {"id": "", "label": "Cancel", "detail": "Changes nothing."},
    ]


def plan(conflicts, choice: str) -> dict:
    """What to run for a choice: commands to run `before` the install, and the extra pacman arguments."""
    if choice == "remove":
        names = owners(conflicts)
        return {"before": [["pkexec", "pacman", "-R", "--noconfirm", "--", *names]] if names else [], "pacman_args": []}
    if choice == "overwrite":
        return {"before": [], "pacman_args": [a for c in conflicts for a in ("--overwrite", c["path"])]}
    return {"before": [], "pacman_args": []}


def retry_commands(argv: list, conflicts, choice: str, helper: str = "/usr/lib/uni/sunstore-helper") -> list[list]:
    """The commands that redo a failed root step after a choice: a list of argv lists to run in order, or [] for cancel.
    Understands the two shapes the store uses: pkexec on the helper with a JSON request, and plain pkexec pacman."""
    if choice not in ("overwrite", "remove") or not conflicts:
        return []
    names, paths = owners(conflicts), [c["path"] for c in conflicts]
    if len(argv) == 3 and argv[0] == "pkexec" and argv[1] == helper:
        request = json.loads(argv[2])
        if choice == "overwrite":
            return [["pkexec", helper, json.dumps({**request, "overwrite": paths})]]
        return [["pkexec", helper, json.dumps({"remove": names})], argv] if names else []
    if choice == "overwrite" and "pacman" in argv:
        at = argv.index("pacman") + 2          # after the operation (-S, -Syu, -U …)
        return [[*argv[:at], *[a for p in paths for a in ("--overwrite", p)], *argv[at:]]]
    if choice == "remove" and names:
        return [["pkexec", "pacman", "-R", "--noconfirm", "--", *names], argv]
    return []


def ask(conflicts, stdin=None) -> str:
    """Show the conflicts and read the choice (a front end's window answers through the terminal's input).
    Returns 'overwrite', 'remove' or '' (cancel); end of input cancels."""
    stdin = stdin or sys.stdin
    print("\nThe new package would replace files that belong to another installed package:")
    for c in conflicts[:30]:
        print(f"  {c['path']}  (owned by {c.get('owner') or 'unknown'})")
    if len(conflicts) > 30:
        print(f"  … and {len(conflicts) - 30} more")
    print(MARK + json.dumps({"conflicts": conflicts, "owners": owners(conflicts), "options": options(conflicts)}), flush=True)
    print("Choose: overwrite (replace those files), remove (uninstall " + (", ".join(owners(conflicts)) or "the owner") +
          " first), or cancel [cancel]: ", end="", flush=True)
    answer = stdin.readline().strip().lower()
    print()
    return answer if answer in ("overwrite", "remove") else ""


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if not argv or argv[0] not in ("parse", "options"):
        print(__doc__)
        return 2
    data = sys.stdin.read()
    out = parse_pacman_output(data) if argv[0] == "parse" else options(json.loads(data))
    print(json.dumps(out, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
