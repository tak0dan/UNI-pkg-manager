"""Backends: one per native package manager or extra source.

A backend answers questions (query, search, installed) and turns resolved
candidates into native commands (install, remove). It never runs a transaction
itself; that is transaction.py's job. Whether a native flag can be expressed by
a backend is decided by capabilities.py, which the planner consults.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field

from . import detect
from .model import Candidate

AUR_RPC = "https://aur.archlinux.org/rpc/v5"


class BackendError(Exception):
    """A backend could not do what was asked. Always names the backend."""

    def __init__(self, backend: str, message: str):
        super().__init__(f"{backend}: {message}")
        self.backend = backend
        self.message = message


@dataclass
class Step:
    """One native command to run.

    root: needs privilege escalation.
    interactive: the helper prompts or reviews on its own, so it runs with the
    terminal handed over rather than inside uni's log view.
    """

    argv: list[str]
    root: bool = False
    label: str = ""
    interactive: bool = False
    # Tried in order if this step fails (for example: install a manager via another manager,
    # and fall back to its official source installer).
    fallback: list["Step"] = field(default_factory=list)
    # Non-zero exit codes that still mean the step's goal is met.
    ok_codes: tuple[int, ...] = ()

    def result(self, rc: int) -> int:
        return 0 if rc in self.ok_codes else rc


# Set by the CLI so every query is traced (argv, exit code, duration).
TRACE: Callable[[list[str], int, float], None] | None = None


def resolve_argv(argv: list[str]) -> list[str]:
    """Windows cannot start `.cmd` shims (scoop, some choco installs) by bare name: use the full path."""
    if sys.platform != "win32" or not argv:
        return argv
    found = shutil.which(argv[0])
    return [found, *argv[1:]] if found else argv


def _no_window() -> dict:
    """Under a windowed program (Sunshine Store) each query would otherwise flash a console."""
    return {"creationflags": 0x08000000} if sys.platform == "win32" else {}


def run(argv: list[str], timeout: int = 60, cwd: str | None = None) -> tuple[int, str]:
    """Run a query command with C locale so parsing is predictable."""
    # WSL_UTF8 makes wsl.exe print UTF-8 instead of UTF-16.
    env = {**os.environ, "LC_ALL": "C", "LANG": "C", "WSL_UTF8": "1",
           "HOMEBREW_NO_AUTO_UPDATE": "1", "HOMEBREW_NO_ANALYTICS": "1",  # a query changes nothing
           "npm_config_update_notifier": "false", "COREPACK_ENABLE_DOWNLOAD_PROMPT": "0"}
    started = time.monotonic()
    try:
        proc = subprocess.run(
            resolve_argv(argv), capture_output=True, text=True, encoding="utf-8", errors="replace",
            stdin=subprocess.DEVNULL, timeout=timeout, env=env, check=False, cwd=cwd, **_no_window()
        )
        rc, out = proc.returncode, proc.stdout
    except (OSError, subprocess.TimeoutExpired):
        rc, out = 127, ""
    if TRACE is not None:
        TRACE(argv, rc, time.monotonic() - started)
    return rc, out


def _fields(text: str) -> dict[str, str]:
    """Parse 'Key : value' blocks (pacman, apt, zypper info)."""
    out: dict[str, str] = {}
    for line in text.splitlines():
        if ":" in line and not line[:1].isspace():
            key, _, value = line.partition(":")
            out.setdefault(key.strip(), value.strip())
    return out


def _yes(flag: str, enabled: bool) -> list[str]:
    return [flag] if enabled else []


class Backend:
    id = ""
    binary = ""
    native = False  # True for the distro's own manager
    needs_root = False
    platforms: tuple[str, ...] = ("linux",)  # sys.platform values this backend runs on
    # Native remove flags this backend can express (canonical names, see capabilities.py).
    remove_flags: frozenset[str] = frozenset()

    def __init__(self, options: dict | None = None):
        self.options = options or {}

    def available(self) -> bool:
        if detect.os_platform() not in self.platforms:
            return False
        # a system manager needs all its tools, not just a command of its name
        if self.id in detect.MANAGERS and not detect.tools_present(self.id):
            return False
        return shutil.which(self.binary) is not None

    def query(self, name: str) -> list[Candidate]:
        """Exact-name lookup. Used for live verification of resolved names."""
        raise NotImplementedError

    def search(self, term: str) -> list[Candidate]:
        raise NotImplementedError

    def installed(self, ref: str) -> bool:
        raise NotImplementedError

    def install(self, cands: list[Candidate], yes: bool) -> list[Step]:
        raise NotImplementedError

    def remove(self, cands: list[Candidate], yes: bool, flags: frozenset[str] = frozenset()) -> list[Step]:
        raise NotImplementedError


class PacmanBackend(Backend):
    id = "pacman"
    binary = "pacman"
    native = True
    needs_root = True
    remove_flags = frozenset({"cascade", "nosave", "nodeps", "nocheck"})

    def query(self, name):
        rc, out = run(["pacman", "-Si", name])
        if rc:
            return []
        info = _fields(out)
        if info.get("Name") != name:
            return []
        return [Candidate(self.id, name, info.get("Version", ""), info.get("Description", ""),
                          url=info.get("URL", ""))]

    def search(self, term):
        _, out = run(["pacman", "-Ss", term])
        lines = out.splitlines()
        results = []
        for i, line in enumerate(lines):
            if not line or line[0].isspace() or "/" not in line:
                continue
            head = line.split()
            name = head[0].split("/", 1)[1]
            version = head[1] if len(head) > 1 else ""
            desc = lines[i + 1].strip() if i + 1 < len(lines) and lines[i + 1][:1].isspace() else ""
            results.append(Candidate(self.id, name, version, desc))
        return results

    def installed(self, ref):
        return run(["pacman", "-Q", ref])[0] == 0

    def install(self, cands, yes):
        # No --needed: an explicit install reinstalls, as the user asked.
        refs = [c.arg for c in cands]
        return [Step(["pacman", "-S", *_yes("--noconfirm", yes), *refs], True)]

    def remove(self, cands, yes, flags=frozenset()):
        refs = [c.arg for c in cands]
        letters = ("n" if "nosave" in flags else "") + ("s" if "cascade" in flags else "")
        if "nocheck" in flags:
            letters += "dd"
        elif "nodeps" in flags:
            letters += "d"
        op = "-R" + letters
        return [Step(["pacman", op, *_yes("--noconfirm", yes), *refs], True)]


class AurBackend(Backend):
    """AUR: queried over the RPC JSON API, installed through a helper (paru or yay).

    `aur` uses whichever helper is configured or installed; `paru` and `yay` pin one.
    All three are pacman-based once installed, so removal goes through pacman.
    """

    id = "aur"
    needs_root = False
    remove_flags = PacmanBackend.remove_flags

    def __init__(self, options=None, source_id: str = "aur", helper: str | None = None):
        super().__init__(options)
        self.id = source_id
        self.binary = helper or self.options.get("helper", "paru")

    def _rpc(self, endpoint: str, params: list[tuple[str, str]]) -> list[dict]:
        url = f"{AUR_RPC}/{endpoint}?{urllib.parse.urlencode(params)}"
        try:
            with urllib.request.urlopen(url, timeout=15) as resp:
                return json.load(resp).get("results", [])
        except (OSError, ValueError) as exc:
            # "Could not ask" must not read as "there is no such package".
            raise BackendError(self.id, f"the AUR could not be reached ({exc})") from exc

    def _to_cand(self, r: dict) -> Candidate:
        return Candidate(self.id, r["Name"], r.get("Version", ""), r.get("Description") or "",
                         url=r.get("URL") or "")

    def query(self, name):
        rows = self._rpc("info", [("arg[]", name)])
        return [self._to_cand(r) for r in rows if r.get("Name") == name]

    def search(self, term):
        rows = self._rpc(f"search/{urllib.parse.quote(term)}", [("by", "name-desc")])
        return [self._to_cand(r) for r in rows]

    def installed(self, ref):
        return run(["pacman", "-Q", ref])[0] == 0

    def install(self, cands, yes):
        # The helper reviews PKGBUILDs and asks questions, so it always runs interactively.
        return [Step([self.binary, "-S", *[c.arg for c in cands]], interactive=True)]

    def remove(self, cands, yes, flags=frozenset()):
        return PacmanBackend().remove(cands, yes, flags)


class ParuBackend(AurBackend):
    id = "paru"  # the registry is keyed by class id, so each helper declares its own
    binary = "paru"

    def __init__(self, options=None):
        super().__init__(options, source_id="paru", helper="paru")


class YayBackend(AurBackend):
    id = "yay"
    binary = "yay"

    def __init__(self, options=None):
        super().__init__(options, source_id="yay", helper="yay")


class AptBackend(Backend):
    id = "apt"
    binary = "apt"
    native = True
    needs_root = True
    remove_flags = frozenset({"purge"})

    def available(self):
        return not detect.is_termux() and super().available()  # in Termux the `pkg` backend is apt

    def query(self, name):
        rc, out = run(["apt-cache", "show", "--no-all-versions", name])
        if rc:
            return []
        info = _fields(out)
        if info.get("Package") != name:
            return []
        return [Candidate(self.id, name, info.get("Version", ""),
                          info.get("Description", "") or info.get("Description-en", ""),
                          url=info.get("Homepage", ""))]

    def search(self, term):
        _, out = run(["apt-cache", "search", term])
        results = []
        for line in out.splitlines():
            name, sep, desc = line.partition(" - ")
            if sep:
                results.append(Candidate(self.id, name.strip(), "", desc.strip()))
        return results

    def installed(self, ref):
        rc, out = run(["dpkg-query", "-W", "-f=${Status}", ref])
        return rc == 0 and "install ok installed" in out

    def install(self, cands, yes):
        return [Step(["apt", "install", *_yes("-y", yes), *[c.arg for c in cands]], True)]

    def remove(self, cands, yes, flags=frozenset()):
        verb = "purge" if "purge" in flags else "remove"
        return [Step(["apt", verb, *_yes("-y", yes), *[c.arg for c in cands]], True)]


# A `dnf search` hit: dnf 4 writes "name.arch : text", dnf 5 indents it and separates with ":" or a tab.
_DNF_HIT = re.compile(r"^\s*([A-Za-z0-9][\w.+-]*)\.(?:noarch|x86_64|aarch64|i686|armv7hl|ppc64le|s390x|riscv64|src)"
                      r"(?:\s*:\s*|\s+)(.*)$")


class DnfBackend(Backend):
    id = "dnf"
    binary = "dnf"
    native = True
    needs_root = True

    def query(self, name):
        rc, out = run(["dnf", "-q", "repoquery", "--latest-limit", "1", "--qf",
                       "%{name}\t%{version}-%{release}\t%{summary}\t%{url}\n", name])
        if rc:
            return []
        for line in out.splitlines():
            parts = line.split("\t")
            if len(parts) >= 3 and parts[0] == name:
                return [Candidate(self.id, name, parts[1], parts[2], url=parts[3] if len(parts) > 3 else "")]
        return []

    def search(self, term):
        _, out = run(["dnf", "-q", "search", term])
        results = []
        for line in out.splitlines():
            found = _DNF_HIT.match(line)
            if found:
                results.append(Candidate(self.id, found[1], "", found[2].strip()))
        return results

    def installed(self, ref):
        return run(["rpm", "-q", ref])[0] == 0

    def install(self, cands, yes):
        return [Step(["dnf", "install", *_yes("-y", yes), *[c.arg for c in cands]], True)]

    def remove(self, cands, yes, flags=frozenset()):
        return [Step(["dnf", "remove", *_yes("-y", yes), *[c.arg for c in cands]], True)]


class ZypperBackend(Backend):
    id = "zypper"
    binary = "zypper"
    native = True
    needs_root = True

    def query(self, name):
        rc, out = run(["zypper", "--non-interactive", "info", name])
        if rc:
            return []
        info = _fields(out)
        if info.get("Name") != name:
            return []
        return [Candidate(self.id, name, info.get("Version", ""), info.get("Summary", ""),
                          url=info.get("Upstream URL", ""))]

    def search(self, term):
        _, out = run(["zypper", "--non-interactive", "search", term])
        results = []
        for line in out.splitlines():
            parts = [p.strip() for p in line.split("|")]
            # Columns: S | Name | Summary | Type
            if len(parts) >= 4 and parts[1] not in ("", "Name") and parts[3] == "package":
                results.append(Candidate(self.id, parts[1], "", parts[2]))
        return results

    def installed(self, ref):
        return run(["rpm", "-q", ref])[0] == 0

    def install(self, cands, yes):
        flags = ["--non-interactive"] if yes else []
        return [Step(["zypper", *flags, "install", *[c.arg for c in cands]], True)]

    def remove(self, cands, yes, flags=frozenset()):
        flags_ = ["--non-interactive"] if yes else []
        return [Step(["zypper", *flags_, "remove", *[c.arg for c in cands]], True)]


class PkgBackend(AptBackend):
    """Termux on Android: apt's databases, driven through `pkg`, and never as root."""

    id = "pkg"
    binary = "pkg"
    needs_root = False

    def available(self):
        return detect.is_termux() and Backend.available(self)

    def install(self, cands, yes):
        return [Step(["pkg", "install", *_yes("-y", yes), *[c.arg for c in cands]])]

    def remove(self, cands, yes, flags=frozenset()):
        argv = ["apt", "purge"] if "purge" in flags else ["pkg", "uninstall"]
        return [Step([*argv, *_yes("-y", yes), *[c.arg for c in cands]])]


def split_pkgver(pkgver: str) -> tuple[str, str]:
    """"gtk+3-3.24.1_2" -> ("gtk+3", "3.24.1_2")."""
    name, _, version = pkgver.rpartition("-")
    return (name, version) if name else (pkgver, "")


def parse_xbps_search(out: str) -> list[tuple[bool, str, str, str]]:
    """(installed, name, version, description) from `xbps-query -Rs` lines: "[*] name-1.0_1  text"."""
    rows = []
    for line in out.splitlines():
        parts = line.split(None, 2)
        if len(parts) >= 2 and parts[0] in ("[*]", "[-]"):
            rows.append((parts[0] == "[*]", *split_pkgver(parts[1]), parts[2].strip() if len(parts) > 2 else ""))
    return rows


class XbpsBackend(Backend):
    """Void Linux."""

    id = "xbps"
    binary = "xbps-install"
    native = True
    needs_root = True
    remove_flags = frozenset({"cascade"})

    def query(self, name):
        rc, out = run(["xbps-query", "-R", name])
        if rc:
            return []
        info = _fields(out)
        if info.get("pkgname") != name:
            return []
        return [Candidate(self.id, name, split_pkgver(info.get("pkgver", ""))[1], info.get("short_desc", ""),
                          url=info.get("homepage", ""))]

    def search(self, term):
        _, out = run(["xbps-query", "-R", "-s", term])
        return [Candidate(self.id, name, version, desc) for _, name, version, desc in parse_xbps_search(out)]

    def installed(self, ref):
        return run(["xbps-query", ref])[0] == 0

    def install(self, cands, yes):
        # 17 (EEXIST): the package is already installed
        return [Step(["xbps-install", "-S", *_yes("-y", yes), *[c.arg for c in cands]], True, ok_codes=(17,))]

    def remove(self, cands, yes, flags=frozenset()):
        return [Step(["xbps-remove", *_yes("-R", "cascade" in flags), *_yes("-y", yes), *[c.arg for c in cands]],
                     True)]


class WslCapable(Backend):
    """A Linux-only source that Windows reaches through WSL: commands are prefixed with `wsl -e`."""

    platforms = ("linux", "win32")

    @staticmethod
    def windows() -> bool:
        return sys.platform == "win32"

    def cmd(self, argv: list[str], root: bool = False) -> list[str]:
        if not self.windows():
            return argv
        return ["wsl", *(["-u", "root"] if root else []), "-e", *argv]

    def step(self, argv: list[str], root: bool = False, **kw) -> Step:
        # Inside WSL, root is chosen with `wsl -u root`; Windows itself needs no elevation for it.
        if self.windows():
            return Step(self.cmd(argv, root), False, **kw)
        return Step(argv, root, **kw)

    def available(self) -> bool:
        if not self.windows():
            return super().available()
        return shutil.which("wsl") is not None and run(["wsl", "-e", "which", self.binary], timeout=20)[0] == 0


class FlatpakBackend(WslCapable):
    id = "flatpak"
    binary = "flatpak"
    native = False
    needs_root = False

    def _rows(self, term: str) -> list[Candidate]:
        _, out = run(self.cmd(["flatpak", "search", "--columns=application,version,description,remotes", term]))
        results = []
        for line in out.splitlines():
            parts = line.split("\t")
            if len(parts) < 4 or parts[0].strip() in ("", "Application ID"):
                continue
            remotes = [r.strip() for r in parts[3].split(",")]
            remote = ("flathub" if "flathub" in remotes else remotes[0]) or None
            results.append(Candidate(self.id, parts[0].strip(), parts[1].strip(), parts[2].strip(), remote))
        return results

    def query(self, name):
        return [c for c in self._rows(name) if c.ref == name]

    def search(self, term):
        return self._rows(term)

    def installed(self, ref):
        return run(self.cmd(["flatpak", "info", ref]))[0] == 0

    def install(self, cands, yes):
        # One command per remote, because `flatpak install <remote> <ref>` takes one remote.
        by_remote: dict[str | None, list[str]] = {}
        for c in cands:
            by_remote.setdefault(c.remote, []).append(c.arg)
        steps = []
        for remote, refs in by_remote.items():
            remote_arg = [remote] if remote else []
            steps.append(self.step(["flatpak", "install", *_yes("-y", yes), *remote_arg, *refs], self.windows()))
        return steps

    def remove(self, cands, yes, flags=frozenset()):
        return [self.step(["flatpak", "uninstall", *_yes("-y", yes), *[c.arg for c in cands]], self.windows())]


class SnapBackend(WslCapable):
    id = "snap"
    binary = "snap"
    native = False
    needs_root = True

    def query(self, name):
        rc, out = run(self.cmd(["snap", "info", name]))
        if rc:
            return []
        info = _fields(out)
        version = ""
        for line in out.splitlines():
            if line.strip().startswith("latest/stable:"):
                parts = line.split()
                version = parts[1] if len(parts) > 1 else ""
                break
        return [Candidate(self.id, name, version, info.get("summary", ""))]

    def search(self, term):
        _, out = run(self.cmd(["snap", "find", term]))
        results = []
        for line in out.splitlines()[1:]:
            parts = line.split(None, 4)
            if len(parts) >= 2:
                desc = parts[4] if len(parts) > 4 else ""
                results.append(Candidate(self.id, parts[0], parts[1], desc))
        return results

    def installed(self, ref):
        return run(self.cmd(["snap", "list", ref]))[0] == 0

    def install(self, cands, yes):
        return [self.step(["snap", "install", *[c.ref for c in cands]], True)]

    def remove(self, cands, yes, flags=frozenset()):
        return [self.step(["snap", "remove", *[c.ref for c in cands]], True)]


NIX_FLAGS = ["--extra-experimental-features", "nix-command flakes"]


class NixBackend(Backend):
    """Nix: imperative profile operations through `nix profile`.

    Packages are addressed as nixpkgs#<attribute>. Lookups use the channel's published
    metadata (see nixindex.py) rather than `nix search`, which needs the daemon and a full
    evaluation and fails silently when either is missing. Unfree packages are installed
    with NIXPKGS_ALLOW_UNFREE=1 --impure, as `nix profile` refuses them otherwise.
    """

    id = "nix"
    binary = "nix"
    native = False
    needs_root = False

    def __init__(self, options=None, index=None):
        super().__init__(options)
        self._index = index

    @property
    def index(self):
        if self._index is None:
            from .config import cache_dir
            from .nixindex import DEFAULT_CHANNEL, NixIndex

            self._index = NixIndex(cache_dir() / "nix", self.options.get("channel", DEFAULT_CHANNEL),
                                   self.options.get("cache_hours", 24))
        return self._index

    def _cands(self, rows) -> list[Candidate]:
        return [Candidate(self.id, attr, version, desc + (" [unfree]" if unfree else ""))
                for attr, _pname, version, desc, unfree in rows]

    def _lookup(self, fn, arg):
        from .nixindex import NixIndexError

        try:
            return fn(arg)
        except NixIndexError as exc:
            raise BackendError(self.id, str(exc)) from exc

    def query(self, name):
        row = self._lookup(self.index.get, name)
        return self._cands([row]) if row else []

    def search(self, term):
        return self._cands(self._lookup(self.index.search, term))

    def installed(self, ref):
        rc, out = run(["nix", *NIX_FLAGS, "profile", "list"])
        return rc == 0 and any(ref in line.split() for line in out.splitlines())

    def install(self, cands, yes):
        steps = []
        for c in cands:
            installable = c.arg if "#" in c.arg else f"nixpkgs#{c.ref}"
            argv = ["nix", *NIX_FLAGS, "profile", "install", installable]
            row = self._lookup(self.index.get, c.ref)
            if row and row[4]:  # unfree
                argv = ["env", "NIXPKGS_ALLOW_UNFREE=1", *argv, "--impure"]
            steps.append(Step(argv))
        return steps

    def remove(self, cands, yes, flags=frozenset()):
        return [Step(["nix", *NIX_FLAGS, "profile", "remove", c.ref]) for c in cands]


def _parse_winget_table(out: str) -> list[dict]:
    """winget prints a fixed-width table. Columns are located from the header line.

    The header is the line above the dashes. English headers are matched by name; a translated
    winget is read by position (Name, Id, Version first, Source last when there is a fourth).
    """
    # A progress spinner is redrawn with carriage returns in front of the header.
    lines = [line.split("\r")[-1] for line in out.split("\n")]
    lines = [line.rstrip() for line in lines if line.strip()]
    dashes = next((i for i, line in enumerate(lines)
                   if i and len(line.strip()) > 10 and set(line.strip()) == {"-"}), None)
    if dashes is None:
        return []
    header = lines[dashes - 1]
    starts = [m.start() for m in re.finditer(r"\S+", header)]
    words = header.split()
    if "Id" not in words:
        if len(starts) < 3:
            return []
        names = ["Name", "Id", "Version", "Available", "Source"][: len(starts)]
        if len(starts) == 4:
            names[3] = "Source"
        words = names
    present = [(pos, name) for pos, name in zip(starts, words)]
    rows = []
    for line in lines[dashes + 1:]:
        row = {}
        for idx, (pos, name) in enumerate(present):
            end = present[idx + 1][0] if idx + 1 < len(present) else len(line)
            row[name] = line[pos:end].strip()
        # Footers ("2 upgrades available.") run across the columns: an Id never contains a space.
        if row.get("Id") and (" " not in row["Id"] or row["Id"].startswith(("ARP\\", "MSIX\\"))):
            rows.append(row)
    return rows


def _hresult(code: int) -> tuple[int, int]:
    """Windows reports the same 32-bit exit code as unsigned or signed, depending on who asks."""
    return code, code - (1 << 32)


# "no applicable update" and "already installed": there is nothing left to do.
WINGET_NOTHING_TO_DO = (*_hresult(0x8A15002B), *_hresult(0x8A150061))


class WingetBackend(Backend):
    """Windows Package Manager. Packages are addressed by their Id, e.g. Discord.Discord."""

    id = "winget"
    binary = "winget"
    native = True
    needs_root = False
    platforms = ("win32",)

    source_name = "winget"  # winget's own repository; "msstore" is the Microsoft Store

    def _rows(self, term: str) -> list[dict]:
        _, out = run(["winget", "search", term, "--source", self.source_name, "--accept-source-agreements"])
        return _parse_winget_table(out)

    def query(self, name):
        found = []
        for row in self._rows(name):
            if name.lower() in (row.get("Id", "").lower(), row.get("Name", "").lower()):
                found.append(Candidate(self.id, row["Id"], row.get("Version", ""), row.get("Name", "")))
        return found

    def search(self, term):
        return [Candidate(self.id, r["Id"], r.get("Version", ""), r.get("Name", "")) for r in self._rows(term)]

    def installed(self, ref):
        rc, out = run(["winget", "list", "--id", ref, "--exact", "--accept-source-agreements"])
        return rc == 0 and ref.lower() in out.lower()

    def install(self, cands, yes):
        steps = []
        for c in cands:
            version = ["--version", c.pin] if c.pin else []
            steps.append(Step(["winget", "install", "--id", c.ref, "--exact", *version, "--source", self.source_name,
                               "--silent", "--accept-package-agreements", "--accept-source-agreements"],
                              ok_codes=WINGET_NOTHING_TO_DO))
        return steps

    def remove(self, cands, yes, flags=frozenset()):
        return [Step(["winget", "uninstall", "--id", c.ref, "--exact",
                      *(["--version", c.pin] if c.pin else []), "--silent"]) for c in cands]


class MsStoreBackend(WingetBackend):
    """The Microsoft Store, reached through winget's `msstore` source. Ids look like 9NKSQGP7F2NH."""

    id = "msstore"
    native = False
    source_name = "msstore"


def _parse_choco_limit_output(out: str) -> list[tuple[str, str]]:
    """`choco ... --limit-output` prints name|version lines."""
    rows = []
    for line in out.splitlines():
        name, sep, version = line.partition("|")
        if sep and name.strip():
            rows.append((name.strip(), version.strip()))
    return rows


class ChocoBackend(Backend):
    id = "choco"
    binary = "choco"
    native = True
    needs_root = False
    platforms = ("win32",)

    def query(self, name):
        _, out = run(["choco", "search", name, "--exact", "--limit-output"])
        return [Candidate(self.id, n, v) for n, v in _parse_choco_limit_output(out) if n.lower() == name.lower()]

    def search(self, term):
        _, out = run(["choco", "search", term, "--limit-output"])
        return [Candidate(self.id, n, v) for n, v in _parse_choco_limit_output(out)]

    def installed(self, ref):
        _, out = run(["choco", "list", "--local-only", "--exact", "--limit-output", ref])
        return any(n.lower() == ref.lower() for n, _ in _parse_choco_limit_output(out))

    def install(self, cands, yes):
        return [Step(["choco", "install", c.ref, *(["--version", c.pin] if c.pin else []), "-y"]) for c in cands]

    def remove(self, cands, yes, flags=frozenset()):
        return [Step(["choco", "uninstall", c.ref, *(["--version", c.pin] if c.pin else []), "-y"])
                for c in cands]


class ScoopBackend(Backend):
    id = "scoop"
    binary = "scoop"
    native = False
    needs_root = False
    platforms = ("win32",)

    def _rows(self, term: str) -> list[Candidate]:
        _, out = run(["scoop", "search", term])
        results = []
        header_seen = False
        for line in out.splitlines():
            parts = line.split()
            if not parts:
                continue
            if not header_seen:
                header_seen = parts[0] == "Name"
                continue
            if set(parts[0]) <= {"-"}:
                continue
            results.append(Candidate(self.id, parts[0], parts[1] if len(parts) > 1 else ""))
        return results

    def query(self, name):
        return [c for c in self._rows(name) if c.ref.lower() == name.lower()]

    def search(self, term):
        return self._rows(term)

    def installed(self, ref):
        rc, out = run(["scoop", "list", ref])
        return rc == 0 and any(line.split()[:1] == [ref] for line in out.splitlines())

    def install(self, cands, yes):
        return [Step(["scoop", "install", c.arg]) for c in cands]

    def remove(self, cands, yes, flags=frozenset()):
        return [Step(["scoop", "uninstall", c.arg]) for c in cands]


class BrewBackend(Backend):
    """Homebrew, on macOS and Linux. Formulae and casks are separate namespaces; a cask candidate
    carries remote="cask". On Linux a cask is offered only when its own metadata allows Linux.
    """

    id = "brew"
    binary = "brew"
    needs_root = False
    platforms = ("linux", "darwin")

    def _info(self, name: str, kind: str) -> list[dict]:
        rc, out = run(["brew", "info", "--json=v2", f"--{kind}", name])
        if rc == 127:
            raise BackendError(self.id, "brew could not be run")
        if rc:
            return []  # brew exits non-zero for a name it does not have
        try:
            return json.loads(out).get("formulae" if kind == "formula" else "casks", [])
        except (ValueError, AttributeError) as exc:
            raise BackendError(self.id, f"unreadable answer from brew info ({exc})") from exc

    @staticmethod
    def _cask_runs_here(row: dict) -> bool:
        if sys.platform == "darwin":
            return True
        # Most casks are macOS applications. Linux ones say so through a Linux variation or artifact.
        needs = row.get("depends_on") or {}
        if "macos" in needs:
            return False
        kinds = {key for artifact in row.get("artifacts") or [] for key in artifact}
        return bool(kinds) and not kinds & {"app", "pkg", "suite", "prefpane", "installer"}

    def query(self, name):
        if name.count("/") == 2:  # a tap formula: user/tap/name
            short = name.rsplit("/", 1)[1]
        else:
            short = name
        found = []
        for row in self._info(name, "formula"):
            if short in (row.get("name"), *(row.get("aliases") or []), *(row.get("oldnames") or [])) and not row.get("disabled"):
                found.append(Candidate(self.id, row["name"], (row.get("versions") or {}).get("stable") or "",
                                       row.get("desc") or "", url=row.get("homepage") or ""))
        for row in self._info(name, "cask"):
            if short == row.get("token") and not row.get("disabled") and self._cask_runs_here(row):
                found.append(Candidate(self.id, row["token"], row.get("version") or "", row.get("desc") or "",
                                       "cask", url=row.get("homepage") or ""))
        return found

    def search(self, term):
        results, kind = [], None
        _, out = run(["brew", "search", term])
        for line in out.splitlines():
            line = line.strip()
            if line.startswith("==>"):
                kind = "cask" if "Cask" in line else None
            elif line and " " not in line:
                results.append(Candidate(self.id, line, remote=kind))
        return results

    def installed(self, ref):
        return any(run(["brew", "list", f"--{kind}", "--versions", ref])[0] == 0 for kind in ("formula", "cask"))

    def _steps(self, verb: str, cands) -> list[Step]:
        steps = []
        for kind, cask in (("--formula", False), ("--cask", True)):
            refs = [c.arg for c in cands if (c.remote == "cask") == cask]
            if refs:
                steps.append(Step(["brew", verb, kind, *refs]))
        return steps

    def install(self, cands, yes):
        return self._steps("install", cands)

    def remove(self, cands, yes, flags=frozenset()):
        return self._steps("uninstall", cands)


class AppImageBackend(Backend):
    """AppImages: catalogue from AppImageHub, files in ~/Applications (see appimage.py)."""

    id = "appimage"
    binary = "python3"
    native = False
    needs_root = False

    def _items(self):
        from .appimage import AppImageError, feed
        from .config import cache_dir

        try:
            return feed(cache_dir(), self.options.get("cache_hours", 24))
        except AppImageError as exc:
            raise BackendError(self.id, str(exc)) from exc

    def _cands(self, rows) -> list[Candidate]:
        return [Candidate(self.id, r["name"], "", r["description"]) for r in rows]

    def query(self, name):
        return self._cands([r for r in self._items() if r["name"].lower() == name.lower() and r["github"]])

    def search(self, term):
        from .appimage import search

        return self._cands(search(self._items(), term))

    def installed(self, ref):
        from .appimage import installed_path

        return installed_path(ref).exists()

    def install(self, cands, yes):
        return [Step([sys.executable, "-m", "uni.appimage", "install", c.ref]) for c in cands]

    def remove(self, cands, yes, flags=frozenset()):
        return [Step([sys.executable, "-m", "uni.appimage", "remove", c.ref]) for c in cands]


# ------------------------------------------------------------------------------------------ language sources
#
# npm, pnpm and pip install tools of one programming language, on any system. They are off until
# switched on, a plain name never resolves to them, and they run as the user only.

# Names and versions come from outside (typed, searched, saved files). Nothing that npm or pip could
# read as an option, a path, a URL or an archive file gets through.
_NPM_NAME = re.compile(r"(?:@[a-z0-9][a-z0-9._~-]*/)?[A-Za-z0-9][A-Za-z0-9._~-]*")
_PIP_NAME = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?")
_VERSION = re.compile(r"[0-9A-Za-z][0-9A-Za-z.+_!-]*")
_ARCHIVES = (".tgz", ".tar", ".tar.gz", ".tar.bz2", ".tar.xz", ".zip", ".whl", ".egg")
PYPI = "https://pypi.org/pypi"


class Refused(BackendError, ValueError):
    """Something a language source will not do, said in plain words."""


def _writable(path: str) -> bool:
    """Whether the user can create files in `path`, or can create `path` itself."""
    while not os.path.exists(path):
        parent = os.path.dirname(path)
        if parent == path:
            return False
        path = parent
    return os.path.isdir(path) and os.access(path, os.W_OK | os.X_OK)


def _json(source: str, argv: list[str], ok: tuple = (0,), timeout: int = 60):
    # from the home folder: a project's .npmrc or package.json in the current one must not steer a query
    rc, out = run(argv, timeout, cwd=os.path.expanduser("~"))
    try:
        data = json.loads(out) if out.strip() else None
    except ValueError:
        data = None
    if rc not in ok or (data is None and out.strip()):
        raise BackendError(source, f"'{' '.join(argv[:3])}' failed (exit {rc})")
    return data


class LanguageBackend(Backend):
    needs_root = False
    name_pattern = _NPM_NAME
    search_note = ""

    def valid(self, name: str) -> bool:
        return (len(name) <= 214 and bool(self.name_pattern.fullmatch(name))
                and not name.lower().endswith(_ARCHIVES))

    def _check(self, cands) -> None:
        if hasattr(os, "geteuid") and os.geteuid() == 0:
            raise Refused(self.id, "this installs into your own folders and never runs as root; "
                                   "run uni as your normal user, without sudo")
        for c in cands:
            if not self.valid(c.ref) or (c.pin and (len(c.pin) > 100 or not _VERSION.fullmatch(c.pin)
                                                    or c.pin.lower().endswith(_ARCHIVES))):
                raise Refused(self.id, f"'{c.ref}{'@' + c.pin if c.pin else ''}' is not a package name and version")

    def listing(self) -> dict[str, str]:
        """{name: version} of what the user installed through this source."""
        raise NotImplementedError

    def outdated(self) -> list[tuple[str, str, str]]:
        """(name, installed version, newer version)."""
        raise NotImplementedError

    def update(self, yes: bool) -> list[Step]:
        raise NotImplementedError

    def notices(self, cands) -> list[str]:
        return []

    def installed(self, ref):
        try:
            return ref in self.listing()
        except BackendError:
            return False


class NpmBackend(LanguageBackend):
    """Global npm packages, always in a prefix the user can write."""

    id = "npm"
    binary = "npm"

    def _where(self) -> list[str]:
        """The option that points npm at a folder of the user's. npm's own prefix when that is one;
        otherwise (a distribution's npm says /usr) ~/.local, whose bin folder is usually on PATH."""
        rc, out = run(["npm", "prefix", "--global"], cwd=os.path.expanduser("~"))
        own = out.strip()
        if rc or not own:
            raise Refused(self.id, "npm did not say where it installs global packages")
        fits = lambda p: all(_writable(os.path.join(p, *d)) for d in (("lib", "node_modules"), ("bin",)))  # noqa: E731
        if fits(own):
            return []
        local = os.path.join(os.path.expanduser("~"), ".local")
        if fits(local):
            return [f"--prefix={local}"]
        raise Refused(self.id, f"neither npm's folder {own} nor {local} is writable by you, and uni never runs "
                               "npm with sudo. Set a folder of your own: npm config set prefix <folder>")

    def _cand(self, row: dict) -> Candidate:
        return Candidate(self.id, str(row.get("name", "")), str(row.get("version", "")),
                         str(row.get("description") or ""),
                         url=str(row.get("homepage") or (row.get("links") or {}).get("homepage") or ""))

    def query(self, name):
        if not self.valid(name):
            return []
        rc, out = run(["npm", "view", "--json", "--", name], cwd=os.path.expanduser("~"))
        try:
            data = json.loads(out)
        except ValueError:
            data = None
        if isinstance(data, dict) and (data.get("error") or {}).get("code") == "E404":
            return []
        if rc or not isinstance(data, dict) or "name" not in data:
            raise BackendError(self.id, "the npm registry could not be asked")
        return [self._cand(data)]

    def search(self, term):
        rows = _json(self.id, ["npm", "search", "--json", "--searchlimit=30", "--", term]) or []
        return [c for c in (self._cand(r) for r in rows if isinstance(r, dict)) if self.valid(c.ref)]

    def listing(self):
        # npm exits 1 for a tree with problems and still prints it
        data = _json(self.id, ["npm", "ls", "--global", "--depth=0", "--json", *self._where()], ok=(0, 1)) or {}
        return {n: str(v.get("version", "")) for n, v in (data.get("dependencies") or {}).items() if n != "npm"}

    def outdated(self):
        data = _json(self.id, ["npm", "outdated", "--global", "--json", *self._where()], ok=(0, 1), timeout=120) or {}
        if "error" in data and "current" not in data["error"]:
            raise BackendError(self.id, "npm could not look for newer versions")
        return [(n, str(v.get("current", "")), str(v.get("latest", ""))) for n, v in data.items()
                if n != "npm" and isinstance(v, dict) and v.get("current") != v.get("latest")]

    def install(self, cands, yes):
        self._check(cands)
        # "@latest" also makes sure npm reads a name as a registry package, never as a file
        return [Step(["npm", "install", "--global", *self._where(), "--",
                      *[f"{c.ref}@{c.pin or 'latest'}" for c in cands]])]

    def remove(self, cands, yes, flags=frozenset()):
        self._check(cands)
        return [Step(["npm", "uninstall", "--global", *self._where(), "--", *[c.ref for c in cands]])]

    def update(self, yes):
        self._check([])
        names = [n for n, _, _ in self.outdated() if self.valid(n)]
        # npm itself stays as the system installed it
        return [Step(["npm", "install", "--global", *self._where(), "--", *[f"{n}@latest" for n in names]])] if names else []


class PnpmBackend(NpmBackend):
    """Global pnpm packages. The registry is npm's; searching and looking up use npm when it is there."""

    id = "pnpm"
    binary = "pnpm"

    def _where(self) -> list[str]:
        for what in ("bin", "root"):
            rc, out = run(["pnpm", what, "--global"], cwd=os.path.expanduser("~"))
            folder = out.strip()
            if rc or not os.path.isabs(folder):
                raise Refused(self.id, "pnpm has no folder for global packages yet; run `pnpm setup`, "
                                       "open a new terminal and try again")
            if not _writable(folder):
                raise Refused(self.id, f"pnpm's global folder {folder} is not writable by you, and uni never runs "
                                       "pnpm with sudo; run `pnpm setup` to get a folder of your own")
        return []

    def listing(self):
        self._where()
        data = _json(self.id, ["pnpm", "ls", "--global", "--depth=0", "--json"]) or []
        found: dict[str, str] = {}
        for project in data:
            found.update({n: str(v.get("version", "")) for n, v in (project.get("dependencies") or {}).items()})
        return found

    def outdated(self):
        self._where()
        data = _json(self.id, ["pnpm", "outdated", "--global", "--format", "json"], ok=(0, 1), timeout=120) or {}
        return [(n, str(v.get("current", "")), str(v.get("latest", ""))) for n, v in data.items()
                if isinstance(v, dict) and v.get("current") != v.get("latest")]

    def query(self, name):
        return self._registry().query(name)

    def search(self, term):
        return self._registry().search(term)

    def _registry(self) -> NpmBackend:
        if not shutil.which("npm"):
            raise BackendError(self.id, "searching the registry needs npm, which is not installed")
        outer = self

        class _AsPnpm(NpmBackend):
            id = outer.id

        return _AsPnpm(self.options)

    def install(self, cands, yes):
        self._check(cands)
        self._where()
        return [Step(["pnpm", "add", "--global", "--", *[f"{c.ref}@{c.pin or 'latest'}" for c in cands]])]

    def remove(self, cands, yes, flags=frozenset()):
        self._check(cands)
        self._where()
        return [Step(["pnpm", "remove", "--global", "--", *[c.ref for c in cands]])]

    def update(self, yes):
        self._check([])
        names = [n for n, _, _ in self.outdated() if self.valid(n)]
        return [Step(["pnpm", "add", "--global", "--", *[f"{n}@latest" for n in names]])] if names else []


def pip_env_dir() -> str:
    """The virtual environment uni owns for pip packages (not the one uni itself may live in)."""
    data = os.environ.get("XDG_DATA_HOME") or os.path.join(os.path.expanduser("~"), ".local", "share")
    return os.path.join(data, "uni", "pip-env")


def _release(version: str) -> list[int]:
    found = re.match(r"[0-9]+(?:\.[0-9]+)*", version)
    numbers = [int(x) for x in found[0].split(".")] if found else []
    while numbers and not numbers[-1]:
        numbers.pop()
    return numbers


def _canonical(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


class PipBackend(LanguageBackend):
    """Python packages, only into places the user manages: pipx when it is there, else a virtual
    environment of uni's own. The system's Python is never installed into."""

    id = "pip"
    binary = "pip"
    name_pattern = _PIP_NAME
    search_note = "PyPI has no search service: pip results are only a package of exactly the typed name"

    def available(self):
        return detect.os_platform() in self.platforms and any(shutil.which(t) for t in detect.LANGUAGE_TOOLS["pip"])

    # ---- the two places
    def _env_python(self) -> str:
        return os.path.join(pip_env_dir(), "bin", "python")

    def _pip(self, *args: str) -> list[str]:
        # -I: no PYTHONPATH or user site; --require-virtualenv: never anything but a virtual environment
        return [self._env_python(), "-I", "-m", "pip", "--require-virtualenv", "--disable-pip-version-check", *args]

    def _env_listing(self) -> dict[str, str]:
        if not os.path.exists(self._env_python()):
            return {}
        rows = _json(self.id, self._pip("list", "--not-required", "--format=json")) or []
        return {r["name"]: r["version"] for r in rows if _canonical(r["name"]) not in ("pip", "setuptools", "wheel")}

    def _pipx_listing(self) -> dict[str, str]:
        if not shutil.which("pipx"):
            return {}
        data = _json(self.id, ["pipx", "list", "--json"], ok=(0, 1)) or {}
        found = {}
        for name, venv in (data.get("venvs") or {}).items():
            main = ((venv.get("metadata") or {}).get("main_package") or {})
            found[name] = str(main.get("package_version", ""))
        return found

    def listing(self):
        return {**self._env_listing(), **self._pipx_listing()}

    def installed(self, ref):
        try:
            return _canonical(ref) in map(_canonical, self.listing())
        except BackendError:
            return False

    def _make_env(self) -> list[Step]:
        env = pip_env_dir()
        if os.path.exists(os.path.join(env, "pyvenv.cfg")) and os.path.exists(self._env_python()):
            return []
        if os.path.isdir(env) and os.listdir(env) and not os.path.exists(os.path.join(env, "pyvenv.cfg")):
            raise Refused(self.id, f"{env} exists but is not a virtual environment; move it away and try again")
        python = self.options.get("python") or shutil.which("python3")
        if not python or run([python, "-I", "-c", "import venv, ensurepip"])[0]:
            raise Refused(self.id, "this system's Python is managed by its package manager (or lacks venv), and uni "
                                   "never installs into it. Install pipx, or the venv module (python3-venv on "
                                   "Debian and Ubuntu), and try again")
        return [Step([python, "-m", "venv", env], label="create uni's pip environment")]

    # ---- the registry
    def query(self, name):
        if not self.valid(name):
            return []
        try:
            with urllib.request.urlopen(f"{PYPI}/{urllib.parse.quote(name, safe='')}/json", timeout=15) as resp:
                info = json.load(resp)["info"]
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return []
            raise BackendError(self.id, f"PyPI answered with an error ({exc.code})") from exc
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise BackendError(self.id, f"PyPI could not be reached ({exc})") from exc
        if _canonical(str(info.get("name", ""))) != _canonical(name):
            return []
        home = info.get("home_page") or (info.get("project_urls") or {}).get("Homepage") or ""
        return [Candidate(self.id, name, str(info.get("version", "")), str(info.get("summary") or ""), url=home)]

    def search(self, term):
        return self.query(term.strip())

    def outdated(self):
        found = []
        if os.path.exists(self._env_python()):
            rows = _json(self.id, self._pip("list", "--outdated", "--not-required", "--format=json"), timeout=180) or []
            found = [(r["name"], r["version"], r["latest_version"]) for r in rows
                     if _canonical(r["name"]) not in ("pip", "setuptools", "wheel")]
        # pipx has no "outdated" of its own: each application is compared with PyPI
        for name, have in self._pipx_listing().items():
            latest = next((c.version for c in self.query(name)), "")
            if _release(latest) > _release(have):
                found.append((name, have, latest))
        return found

    # ---- changes
    @staticmethod
    def _spec(c) -> str:
        return f"{c.ref}=={c.pin}" if c.pin else c.ref

    def install(self, cands, yes):
        self._check(cands)
        if shutil.which("pipx"):
            # one run per application, as every pipx version allows; --force is what changes a version
            return [Step(["pipx", "install", *(["--force"] if c.pin else []), self._spec(c)]) for c in cands]
        return [*self._make_env(), Step(self._pip("install", "--", *[self._spec(c) for c in cands]))]

    def remove(self, cands, yes, flags=frozenset()):
        self._check(cands)
        apps = {_canonical(n): n for n in self._pipx_listing()}
        env = {_canonical(n) for n in self._env_listing()}
        steps, from_env = [], []
        for c in cands:
            key = _canonical(c.ref)
            if key in apps:
                steps.append(Step(["pipx", "uninstall", apps[key]]))
            elif key in env:
                from_env.append(c.ref)
            else:
                raise Refused(self.id, f"'{c.ref}' is not installed through pipx or uni's pip environment")
        if from_env:
            steps.append(Step(self._pip("uninstall", *_yes("-y", yes), "--", *from_env), interactive=not yes))
        return steps

    def update(self, yes):
        self._check([])
        steps = [Step(["pipx", "upgrade-all"])] if self._pipx_listing() else []
        if self._env_listing():
            names = [r for r in self._env_listing() if self.valid(r)]
            steps.append(Step(self._pip("install", "--upgrade", "--", *names)))
        return steps

    def notices(self, cands):
        if shutil.which("pipx"):
            return []
        return [f"pipx is not installed, so pip packages go into uni's own environment: their commands are in "
                f"{os.path.join(pip_env_dir(), 'bin')}"]


REGISTRY: dict[str, type[Backend]] = {
    cls.id: cls
    for cls in (PacmanBackend, AptBackend, DnfBackend, ZypperBackend, XbpsBackend, PkgBackend, FlatpakBackend, SnapBackend,
                NixBackend, AppImageBackend, AurBackend, ParuBackend, YayBackend, WingetBackend, MsStoreBackend, ChocoBackend, ScoopBackend,
                BrewBackend, NpmBackend, PnpmBackend, PipBackend)
}


def make_backends(cfg: dict) -> dict[str, Backend]:
    """Instantiate every backend whose binary exists on this host.

    `aur` runs through the helper named in its config, falling back to the first helper found.
    """
    found: dict[str, Backend] = {}
    for bid, cls in REGISTRY.items():
        options = cfg["sources"].get(bid, {})
        if bid == "aur":
            helper = options.get("helper") or next(
                (h for h in ("paru", "yay") if shutil.which(h)), None)
            if helper is None:
                continue  # no AUR helper: the aur source is unavailable
            backend = AurBackend(options, source_id="aur", helper=helper)
        else:
            backend = cls(options)
        if backend.available():
            found[bid] = backend
    return found
