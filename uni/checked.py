"""Double-check every step, and write the undo script while running.

Before a step runs, the real system is asked what is there now, and the inverse of the step is
written to an undo script from that answer. After the step, the system is asked again: the exit
code alone is not trusted. A question that cannot be answered is reported, never guessed, and
nothing that existed before the run is ever removed by the script.

`python -m uni.checked --undo FILE -- COMMAND...` does the same around one command, for front ends
that start commands themselves (Sunshine Store).
"""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

from . import backends, config
from .bootstrap import _ps_quote

CHECK_FAILED = 1
SKIPPED = 4
MARK = "# -- step"
WINGET_ABSENT = (0x8A150014, 0x8A150014 - (1 << 32))
ROOT_WRAPPERS = ("sudo", "doas", "pkexec", "run0")


def windows() -> bool:
    return sys.platform == "win32"


def query(argv: list[str], timeout: int = 60) -> tuple[int, str]:
    return backends.run(argv, timeout=timeout)


# ------------------------------------------------------------------------------------ what is there now

def _flag(rc: int) -> bool | None:
    return True if rc == 0 else False if rc == 1 else None


def pacman_has(name, pre):
    rc = query([*pre, "pacman", "-Q", name])[0]
    if rc != 1:
        return _flag(rc)
    if query([*pre, "pacman", "-Si", name])[0] == 0:
        return False
    if query([*pre, "pacman", "-T", name])[0] == 0:      # a virtual name some installed package provides
        return True
    return None if query([*pre, "pacman", "-Sg", name])[0] == 0 else False     # a group cannot be checked


def apt_has(name, pre):
    rc, out = query([*pre, "dpkg-query", "-W", "-f=${Status}", name])
    if rc == 0:
        return out.split()[-1:] == ["installed"]      # "install ok", "hold ok", ...
    if rc != 1:
        return None
    return False if query([*pre, "apt-cache", "show", name])[0] == 0 else None      # a virtual name


def rpm_has(name, pre):
    if name.startswith("@"):
        return None
    rc = query([*pre, "rpm", "-q", name])[0]
    if rc == 1 and query([*pre, "rpm", "-q", "--whatprovides", name])[0] == 0:
        return True
    return _flag(rc)


def winget_has(name, pre):
    rc, out = query([*pre, "winget", "list", "--id", name, "--exact", "--accept-source-agreements",
                     "--disable-interactivity"])
    if rc == 0:
        return name.lower() in out.lower()
    return False if rc in WINGET_ABSENT else None


def choco_has(name, pre):
    argv = [*pre, "choco", "list", "--exact", "--limit-output", name]
    rc, out = query([*argv, "--local-only"])
    if rc != 0:                      # Chocolatey 2 refuses the option: its list is always local
        rc, out = query(argv)
    if rc != 0:
        return None
    return any(line.lower().startswith(name.lower() + "|") for line in out.splitlines())


def _simple(*argv):
    return lambda name, pre: _flag(query([*pre, *argv, name])[0])


HAS = {
    "pacman": pacman_has, "apt": apt_has, "dnf": rpm_has, "zypper": rpm_has, "winget": winget_has,
    "choco": choco_has, "xbps": lambda n, pre: {0: True, 2: False}.get(query([*pre, "xbps-query", n])[0]),
    "flatpak": _simple("flatpak", "info"), "snap": _simple("snap", "list"),
    "brew": _simple("brew", "list", "--versions"), "scoop": _simple("scoop", "prefix"),
}


def executable_present(name: str) -> bool:
    if name == "winget":
        from . import msstore

        msstore.forget()
        return msstore.winget_path() is not None
    if shutil.which(name):
        return True
    # a new program is often not on the PATH of the process that installed it
    places = {
        "choco": [os.path.expandvars(r"%ProgramData%\chocolatey\bin\choco.exe")],
        "scoop": [os.path.expanduser("~/scoop/shims/scoop.cmd")],
        "brew": [os.path.expanduser(p) for p in ("/home/linuxbrew/.linuxbrew/bin/brew", "~/.linuxbrew/bin/brew",
                                                 "/opt/homebrew/bin/brew")],
        "nix": ["/nix/var/nix/profiles/default/bin/nix"],
    }.get(name, [])
    return any(os.path.exists(p) for p in places)


def npm_has(name, pre):
    """`pre` is the manager and where its packages are."""
    if pre[0] == "npm":
        return _flag(query(["npm", "ls", "--global", "--depth=0", "--prefix", pre[1], name])[0])
    rc, out = query(["pnpm", "ls", "--global", "--depth=0", "--json", "--global-dir", pre[1]])
    try:
        rows = json.loads(out or "[]")
        return None if rc else any(name in (row.get("dependencies") or {}) for row in rows)
    except (ValueError, AttributeError):
        return None


# ------------------------------------------------------------------------------------ what a command changes

@dataclass
class Effect:
    expected: str                        # what must be true afterwards, in words
    observe: object                      # () -> value, or None when it cannot be told
    done: object                         # value -> bool
    inverse: object                      # value before -> list of argv (to run) or str (a comment)
    root: bool = False


def _package(manager: str, name: str, remove: bool, undo: list[str], pre=(), root=False) -> Effect:
    def inverse(before):
        if before is None:
            return f"{manager}: could not tell whether {name} was installed before; left alone"
        if before == (not remove):
            return f"{manager}: {name} was {'installed' if before else 'not installed'} before; left alone"
        return [[*pre, *undo, name]]
    return Effect(f"{manager} package {name} is {'removed' if remove else 'installed'}",
                  lambda: HAS[manager](name, list(pre)), lambda now: now is (not remove), inverse, root)


INSTALL_UNDO = {
    "pacman": ["pacman", "-R", "--noconfirm"], "apt": ["apt-get", "remove", "-y"], "dnf": ["dnf", "remove", "-y"],
    "zypper": ["zypper", "--non-interactive", "remove"], "xbps": ["xbps-remove", "-y"],
    "winget": ["winget", "uninstall", "--exact", "--silent", "--id"], "choco": ["choco", "uninstall", "-y"],
    "flatpak": ["flatpak", "uninstall", "-y"], "snap": ["snap", "remove"], "brew": ["brew", "uninstall"],
    "scoop": ["scoop", "uninstall"],
}
REMOVE_UNDO = {
    "pacman": ["pacman", "-S", "--noconfirm"], "apt": ["apt-get", "install", "-y"], "dnf": ["dnf", "install", "-y"],
    "zypper": ["zypper", "--non-interactive", "install"], "xbps": ["xbps-install", "-S", "-y"],
    "winget": ["winget", "install", "--exact", "--silent", "--id"], "choco": ["choco", "install", "-y"],
    "flatpak": ["flatpak", "install", "-y", "flathub"], "snap": ["snap", "install"], "brew": ["brew", "install"],
    "scoop": ["scoop", "install"],
}


def packages(manager, names, remove, pre=(), root=False) -> list[Effect]:
    undo = (REMOVE_UNDO if remove else INSTALL_UNDO)[manager]
    return [_package(manager, n, remove, undo, pre, root) for n in names]


def _flatpak_removal(ref: str, scope: list[str], pre, root: bool) -> Effect:
    """Undone from the remote and into the scope it came from, so both are read before."""
    def observe():
        rc, out = query([*pre, "flatpak", "info", *scope, "--show-origin", ref])
        return (out.strip() or None) if rc == 0 else False if rc == 1 else None

    def inverse(before):
        if before is None:
            return f"flatpak: could not tell where {ref} came from; left alone"
        if before is False:
            return f"flatpak: {ref} was not installed before; left alone"
        return [[*pre, "flatpak", "install", *scope, "-y", before, ref]]
    return Effect(f"flatpak package {ref} is removed", observe, lambda now: now is False, inverse, root)


VALUE_OPTIONS = ("--overwrite", "--ignore", "--ignoregroup", "--config", "--cachedir", "--assume-installed", "--arch",
                 "--repo", "--releasever", "--setopt", "--from", "--version", "--channel", "-t", "-o", "-c", "-x", "-r")
# downloads only, pretends, or works on another root: the running system says nothing about these
ELSEWHERE = ("--downloadonly", "--download-only", "--simulate", "--dry-run", "--assumeno", "--print", "--root",
             "--sysroot", "--installroot", "--dbpath")


def _names(args: list[str]) -> list[str]:
    names, skip = [], False
    for a in args:
        if not skip and not a.startswith("-"):
            names.append(a)
        skip = a in VALUE_OPTIONS
    return names


def _elsewhere(args: list[str]) -> bool:
    return any(a.split("=")[0] in ELSEWHERE for a in args)


def _plain(name: str) -> bool:
    """A package name that can be asked about: not a file, address, pattern or version condition."""
    return not (any(c in name for c in "/*?<>=") or name.endswith((".deb", ".rpm", "-", "+")) and name != "g++")


def _service(unit: str, scope: list[str], now_too: bool) -> Effect:
    def observe():
        enabled, active = (_flag_or_off(query(["systemctl", *scope, q, unit])[0]) for q in ("is-enabled", "is-active"))
        return None if enabled is None or active is None else (enabled, active)

    def inverse(before):
        if before is None:
            return f"could not read the state of {unit}; left alone"
        out = [["systemctl", *scope, verb, unit] for verb, was in (("disable", before[0]), ("stop", before[1]))
               if not was and (now_too or verb == "disable")]
        return out or f"{unit} was {state} before; left alone"
    state = "enabled and running" if now_too else "enabled"
    return Effect(f"{unit} is {state}", observe, lambda now: bool(now) and now[0] and (now[1] or not now_too),
                  inverse, not scope)


def _flag_or_off(rc: int) -> bool | None:
    return None if rc == 127 else rc == 0


def _registry(argv: list[str]) -> Effect | None:
    try:
        key = argv[2]
        name, kind, data = (argv[argv.index(f) + 1] for f in ("/v", "/t", "/d"))
    except (ValueError, IndexError):
        return None

    def number(text):
        try:
            return int(text, 0)
        except ValueError:
            return text

    def observe():
        rc, out = query(["reg", "query", key, "/v", name])
        if rc == 1:
            return False
        found = re.search(rf"^\s*{re.escape(name)}\s+(REG_\w+)\s+(.*?)\s*$", out, re.M) if rc == 0 else None
        return (found[1], found[2]) if found else None

    def inverse(before):
        if before is None:
            return f"could not read {key}\\{name} before; left alone"
        if before is False:
            return [["reg", "delete", key, "/v", name, "/f"]]
        return [["reg", "add", key, "/v", name, "/t", before[0], "/d", before[1], "/f"]]
    return Effect(f"registry value {name} is {data}", observe,
                  lambda now: bool(now) and number(now[1]) == number(data), inverse, True)


def _listed(expected, list_argv, name, add_undo, pre=(), root=False) -> Effect:
    def observe():
        rc, out = query([*pre, *list_argv])
        return None if rc else any(name in line.split() for line in out.splitlines())

    def inverse(before):
        if before is None:
            return f"could not list {name} before; left alone"
        return f"{name} was there before; left alone" if before or add_undo is None else [[*pre, *add_undo]]
    return Effect(expected, observe, lambda now: now is True, inverse, root)


def _helper(payload: str) -> list[Effect]:
    """The store's privileged helper: package operations as JSON."""
    from .engine import helper

    data = json.loads(payload)
    native = helper.system()[0]
    out = packages(native, data.get("remove", []), True, root=True)
    out += packages("snap", data.get("snap_remove", []), True, root=True)
    out += packages(native, data.get("install", []), False, root=True)
    return out + packages("snap", data.get("snap_install", []), False, root=True)


def _language(manager: str, args: list[str]) -> list[Effect]:
    flag = "--prefix" if manager == "npm" else "--global-dir"
    verbs = ("install", "uninstall") if manager == "npm" else ("add", "remove")
    if not args or args[0] not in verbs or flag not in args:
        return []
    root, name, remove = args[args.index(flag) + 1], args[-1], args[0] == verbs[1]
    base = [manager, verbs[0] if remove else verbs[1], "--global", flag, root]

    def inverse(before):
        if before is None or before == (not remove):
            return f"{manager}: {name} was {'not known' if before is None else 'already so'} before; left alone"
        return [[*base, name]]
    return [Effect(f"{manager} package {name} is {'removed' if remove else 'installed'}",
                   lambda: npm_has(name, (manager, root)), lambda now: now is (not remove), inverse)]


def _pip_package(args: list[str], python: str) -> list[Effect]:
    if len(args) != 2 or args[0] not in ("install", "remove"):
        return []
    from . import langpkg

    name, remove = args[1], args[0] == "remove"
    marker = langpkg.pip_env(name) / ".uni-installed"
    undo = [python, "-m", "uni.langpkg", "install" if remove else "remove", name]
    return [Effect(f"pip package {name} is {'removed' if remove else 'installed'}", marker.is_file,
                   lambda now: now is (not remove),
                   lambda before: [undo] if before == remove else f"pip: {name} was already so before; left alone")]


def _over(found: list[Effect], args: list[str]) -> list[Effect]:
    """--force installs over a program that may be there without the manager knowing it (migration)."""
    if "--force" in args:
        for effect in found:
            effect.inverse = lambda before: "installed over what was there (--force); not removed"
    return found


def effects(argv: list[str], root: bool = False) -> list[Effect]:
    """What this command is meant to change; empty when that is not known."""
    argv = list(argv)
    pre: list[str] = []
    while argv:
        head = os.path.basename(argv[0])
        if head in ROOT_WRAPPERS:
            root, argv = True, argv[1:]
        elif head == "env":
            argv = argv[1:]
            while argv and "=" in argv[0]:
                argv = argv[1:]
        elif head == "wsl" and "-e" in argv:
            at = argv.index("-e") + 1
            pre, argv = argv[:at], argv[at:]
        else:
            break
    if not argv:
        return []
    prog = re.sub(r"\.(exe|cmd)$", "", os.path.basename(argv[0]).lower())
    args = argv[1:]
    if _elsewhere(args) and prog not in ("npm", "pnpm"):
        return []
    if prog == "sunstore-helper" and args:
        return _helper(args[0])
    if "-m" in args and prog.startswith("python"):
        rest = args[args.index("-m") + 1:]
        if rest[:2] == ["uni.aur_review", "install"]:
            return packages("pacman", _names(rest[2:]), False, root=True)
        if rest[:1] == ["uni.langpkg"]:
            return _pip_package(rest[1:], argv[0])
        return []
    if prog in ("npm", "pnpm"):
        return _language(prog, args)
    if prog in ("pacman", "paru", "yay"):
        short = "".join(a[1:] for a in args if a.startswith("-") and not a.startswith("--"))
        op = next((a for a in args if a.startswith("-") and not a.startswith("--")), "")
        if op.startswith("-S") and not set("yuscilgqwp") & set(short[1:]):
            names = [n.split("/")[-1] for n in _names(args)]
            return packages("pacman", names, False, pre, True) if all(map(_plain, names)) else []
        if op.startswith("-R") and not set("p") & set(short[1:]) and all(map(_plain, _names(args))):
            return packages("pacman", _names(args), True, pre, True)
        return []
    verbs = {
        "apt": ("apt", "install", "remove", "purge"), "apt-get": ("apt", "install", "remove", "purge"),
        "dnf": ("dnf", "install", "remove"), "zypper": ("zypper", "install", "remove"),
        "pkg": ("apt", "install", "uninstall"), "snap": ("snap", "install", "remove"),
        "brew": ("brew", "install", "uninstall"), "scoop": ("scoop", "install", "uninstall"),
        "choco": ("choco", "install", "uninstall"), "flatpak": ("flatpak", "install", "uninstall"),
    }
    if prog == "flatpak" and args[:1] == ["remote-add"] and len(_names(args[1:])) >= 2:
        name = _names(args[1:])[0]
        return [_listed(f"Flatpak remote {name} is listed", ["flatpak", "remotes", "--columns=name"], name,
                        ["flatpak", "remote-delete", name], pre, root)]
    if prog in verbs:
        manager, install, *removes = verbs[prog]
        at = next((i for i, a in enumerate(args) if a == install or a in removes), None)
        if at is None:
            return []
        if "-s" in args and manager == "apt" or "-d" in args and manager == "apt":
            return []
        if manager == "dnf" and {"group", "module", "environment"} & set(args) or \
                manager == "zypper" and any(a == "-t" or a.startswith("--type") for a in args):
            return []
        names = _names(args[at + 1:])
        if manager == "flatpak" and args[at] == install:
            names = names[1:] if len(names) > 1 else names          # the first one is the remote
        if manager in ("apt",):
            names = [n.split("=")[0] for n in names]
        if manager in ("apt", "dnf", "zypper") and not all(map(_plain, names)):
            return []
        if manager == "flatpak" and any("://" in n or n.endswith((".flatpak", ".flatpakref")) for n in names):
            return []                   # a file or address (refs with "/" are fine)
        if manager in ("snap", "brew", "scoop") and any("/" in n or "\\" in n for n in names):
            return []
        if manager == "flatpak" and args[at] in removes:
            return [_flatpak_removal(n, [a for a in args if a in ("--user", "--system")], pre, root) for n in names]
        found = packages(manager, names, args[at] in removes, pre, root)
        return _over(found, args)
    if prog in ("xbps-install", "xbps-remove"):
        names = _names(args)
        return packages("xbps", names, prog == "xbps-remove", pre, True) if all(map(_plain, names)) else []
    if prog == "winget" and args:
        if args[0] in ("install", "uninstall") and "--id" in args:
            return _over(packages("winget", [args[args.index("--id") + 1]], args[0] == "uninstall", pre), args)
        if args[:2] in (["source", "reset"], ["source", "update"]):
            return [_listed("winget lists the msstore source", ["winget", "source", "list"], "msstore", None)]
    if prog == "reg" and args[:1] == ["add"]:
        found = _registry(argv)
        return [found] if found else []
    if prog == "systemctl" and "enable" in args:
        scope = ["--user"] if "--user" in args else []
        return [_service(u, scope, "--now" in args) for u in _names(args[args.index("enable") + 1:])]
    if prog == "ln" and len(_names(args)) == 2:
        link = _names(args)[1]
        return [Effect(f"{link} exists", lambda: os.path.lexists(link), bool,
                       lambda before: f"{link} was there before; left alone" if before else [["rm", link]], True)]
    return []


def expected(expect: tuple) -> Effect:
    """What a step says about itself: ("executable", name) or ("package", manager, name)."""
    if expect[0] == "package":
        return packages(expect[1], [expect[2]], False, root=True)[0]
    name = expect[1]
    return Effect(f"{name} is present", lambda: executable_present(name), bool,
                  lambda before: f"{name} was there before; left alone" if before
                  else f"cannot be undone automatically: {name} was installed by its own installer")


# ------------------------------------------------------------------------------------ one run

def _render(argv: list[str], root: bool) -> str:
    if not windows():
        return shlex.join((["sudo"] if root else []) + argv)
    if root:
        # Start-Process joins the list without quoting: each element carries its own quotes
        args = ",".join(_ps_quote(subprocess.list2cmdline([a])) for a in argv[1:]) or "@()"
        return f"Start-Process -FilePath {_ps_quote(argv[0])} -ArgumentList {args} -Verb RunAs -Wait"
    return "& " + " ".join(_ps_quote(a) for a in argv)


@dataclass
class Ticket:
    label: str
    effects: list[Effect]
    states: list = field(default_factory=list)      # what was there before
    block: str = ""                                 # this step's part of the undo script


@dataclass
class Run:
    """One run of steps: its undo script and what could be confirmed."""

    path: Path | None = None
    skipped: list[str] = field(default_factory=list)
    unverified: list[str] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)
    broken_providers: set = field(default_factory=set)
    integrity: bool = False          # a signature or checksum failed: nothing else is tried
    unwritable: str = ""             # why there is no (complete) undo script

    def before(self, argv: list[str], root: bool = False, expect: tuple = (), label: str = "") -> Ticket:
        """Looks at the system and writes the step's inverse, before the step runs."""
        label = label or shlex.join(argv)
        lines, found, states = [], [], []
        try:
            found = [expected(expect)] if expect else effects(argv, root)
        except (ValueError, KeyError, TypeError):
            found = []
        for effect in found:
            state = effect.observe()
            states.append(state)
            back = effect.inverse(state)
            if isinstance(back, str):
                lines.append("# " + " ".join(back.split()))
            else:
                lines += [_render(a, effect.root) for a in back]
        if not found:
            lines = ["# no automatic undo for this step"]
        block = f": {' '.join(label.split())[:200]}\n" + "\n".join(lines) + "\n"
        try:
            self._write(block)
        except OSError as exc:       # a full or read-only disk must not stop the run, only be said
            self.unwritable = str(exc)
        return Ticket(label, found, states, block)

    def unchanged(self, ticket: Ticket) -> None:
        """After a step failed: if nothing changed, its undo must not stay live."""
        if not ticket.effects or any(s is None or e.observe() != s for e, s in zip(ticket.effects, ticket.states)):
            return
        note = ticket.block.split("\n", 1)[0] + "\n# the step failed and changed nothing; nothing to undo\n"
        try:
            text = self.path.read_text(encoding="utf-8-sig")
            self._save(text.replace(ticket.block.rstrip("\n"), note.rstrip("\n"), 1))
        except (OSError, AttributeError) as exc:
            self.unwritable = str(exc)

    def after(self, ticket: Ticket) -> str:
        """"" when everything the step was meant to do is true; else what was expected."""
        if not ticket.effects:
            self.unverified.append(ticket.label)
            return ""
        for effect in ticket.effects:
            now = effect.observe()
            if now is None:
                self.unverified.append(f"{ticket.label} ({effect.expected})")
            elif not effect.done(now):
                return f"check failed after '{ticket.label}': expected that {effect.expected}"
        return ""

    def _write(self, block: str) -> None:
        ext = ".ps1" if windows() else ".sh"
        if self.path is None:
            folder = config.state_dir()
            stamp = time.strftime("%Y%m%d-%H%M%S")
            path, n = folder / f"undo-{stamp}{ext}", 1
            while path.exists():
                n += 1
                path = folder / f"undo-{stamp}-{n}{ext}"
        else:
            path = self.path
        head = ([] if windows() else ["#!/bin/sh"]) + [
            "# Written by uni while it ran. Newest step first; it removes only what that run added."]
        old = path.read_text(encoding="utf-8-sig").split("\n" + MARK)[1:] if path.exists() else []
        text = "\n".join(head) + "\n" + "".join("\n" + MARK + b.rstrip("\n") + "\n" for b in [block, *old])
        self._save(text, path)
        self.path = path             # only a script that exists is ever named

    def _save(self, text: str, path: Path | None = None) -> None:
        path = path or self.path
        path.parent.mkdir(parents=True, exist_ok=True)
        part = path.with_name(path.name + ".part")
        # Windows PowerShell reads a file without a byte order mark in the system code page
        part.write_text(text, encoding="utf-8-sig" if windows() else "utf-8")
        part.chmod(0o700)
        os.replace(part, path)

    def summary(self, rc: int) -> list[str]:
        out = []
        if self.skipped:
            out.append("partial: " + ", ".join(self.skipped) + " skipped")
        elif rc == 0 and self.unverified:
            out.append("finished, but not verified: " + "; ".join(self.unverified))
        elif rc == 0 and self.path:
            out.append("complete: every step was checked")
        if self.path:
            out.append(f"undo script: {self.path}")
        if self.unwritable:
            out.append(f"no undo script: {self.unwritable}" if not self.path else
                       f"the undo script is incomplete: {self.unwritable}")
        return out


def main(argv: list[str] | None = None) -> int:
    import argparse

    p = argparse.ArgumentParser(prog="python -m uni.checked")
    p.add_argument("--undo", type=Path, help="the undo script to add to")
    p.add_argument("--describe", help="JSON argv to check, when the command run is a wrapper of it")
    p.add_argument("--ok", type=int, action="append", default=[], help="another exit code that means success")
    p.add_argument("command", nargs=argparse.REMAINDER)
    args = p.parse_args(argv)
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not command:
        p.error("no command")
    run = Run(args.undo)
    ticket = run.before(json.loads(args.describe) if args.describe else command)
    try:
        rc = subprocess.run(backends.resolve_argv(command), check=False).returncode
    except OSError as exc:
        print(f"error: cannot start {command[0]}: {exc}")
        return 127
    ok = rc == 0 or rc in args.ok
    problem = run.after(ticket) if ok else ""
    if problem or not ok:
        run.unchanged(ticket)
    for line in ([problem] if problem else []) + run.summary(CHECK_FAILED if problem or not ok else 0):
        print(line, flush=True)
    return CHECK_FAILED if problem else rc


if __name__ == "__main__":
    sys.exit(main())
