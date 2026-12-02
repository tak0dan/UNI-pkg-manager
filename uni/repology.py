"""Repology: maps an upstream project to its per-repository package names.

`link()` is the evidence used for translation. It asks Repology which project a package of a given
repository belongs to (its reverse lookup, so Repology's own splitting of same-named programs such
as yq-kislyuk and yq-mikefarah applies), then takes only that project's *main* package in each
other repository. Repology covers distro repositories, the AUR, nix, Homebrew, scoop and
Chocolatey. It does not cover Flathub, Snap, winget, the Microsoft Store or AppImage.
The AUR is never offered as a verified target here, because anyone can upload there.

Used as a data backbone for name resolution. Results are cached on disk so a
search does not hit the network every time. Any network failure degrades to
"no extra names" and records a warning; resolution then falls back to the
local alias table and the literal name.
"""

from __future__ import annotations

import http.client
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

API = "https://repology.org/api/v1/project/"
LOOKUP = "https://repology.org/tools/project-by"
MIN_INTERVAL = 1.0  # Repology asks clients for at most one request per second

# ecosystem -> the repositories that describe it (newest first)
REPOS = {
    "pacman": ("arch",), "apt": ("debian_13", "ubuntu_24_04"), "dnf": ("fedora_43", "fedora_42"),
    "zypper": ("opensuse_tumbleweed",), "xbps": ("void_x86_64",), "pkg": ("termux",), "brew": ("homebrew",), "cask": ("homebrew_casks",),
    "scoop": ("scoop",), "choco": ("chocolatey",), "nix": ("nix_unstable",),
}
BY_SRCNAME = frozenset({"homebrew", "homebrew_casks", "nix_unstable"})

_SUBPACKAGE = re.compile(r"(-(doc|docs|dev|devel|dbg|dbgsym|debug|debuginfo|debugsource|data|common|libs?|"
                         r"locale|l10n|i18n|langpacks?|translations|help|examples|tests?|bash-completion|"
                         r"zsh-completion|fish-completion|completions?)(-[\w@.-]+)?)$|^lib.+\d$", re.I)
_VARIANT = re.compile(r"([-_@](esr|beta|dev|devel|nightly|git|bin|lts|canary|ptb|insiders|preview|unstable|rc|"
                      r"snapshot|latest|stable|portable|install|appimage|fhs|unwrapped|slim|mini|full|"
                      r"developer|edge|alpha)([-_@.].*)?$)|([-_@]v?\d+(\.\d+)*$)", re.I)


def _entry_names(entry: dict) -> list[str]:
    """The installable names one Repology entry stands for."""
    if entry.get("repo") in BY_SRCNAME:
        names = [entry.get("srcname") or entry.get("visiblename")]
    else:
        names = entry.get("binnames") or [entry.get("binname") or entry.get("srcname")]
    return [n for n in names if n and not _SUBPACKAGE.search(n)]


def main_name(ecosystem: str, payload: list[dict], project: str, anchor: str | None = None) -> str | None:
    """The one package of `ecosystem` that *is* this project, or None when that is not clear.

    In order: the package named like the project; the package spelled like the one we came from;
    the only package left once variants and extensions of the project are set aside.
    """
    names: dict[str, str] = {}
    for entry in payload:
        if entry.get("repo") in REPOS.get(ecosystem, ()):
            for name in _entry_names(entry):
                names.setdefault(name.casefold(), name)
    base = project.split(":")[-1].casefold()
    if base in names:
        return names[base]
    if anchor and anchor.casefold() in names:
        return names[anchor.casefold()]
    left = [n for key, n in names.items()
            if not _VARIANT.search(key) and not key.startswith((base + "-", base + ".", base + "_"))
            and not key.endswith("-" + base) and "." not in key]
    return left[0] if len(left) == 1 else None
USER_AGENT = "uni-pkg-manager/0.1 (+https://github.com/tak0dan/UNI-pkg-manager)"


def repo_to_backend(repo: str) -> str | None:
    """Map a Repology repository name to a uni backend id."""
    if repo == "arch":
        return "pacman"
    if repo == "aur":
        return "aur"
    if repo.startswith(("debian_", "ubuntu_")):
        return "apt"
    if repo.startswith("fedora"):
        return "dnf"
    if repo.startswith("opensuse"):
        return "zypper"
    if repo == "flathub":
        return "flatpak"
    if repo == "snap":
        return "snap"
    if repo == "winget":
        return "winget"
    if repo == "chocolatey":
        return "choco"
    return None


def _entries_from_api(payload: list[dict]) -> list[list[str]]:
    """Flatten Repology packages to (backend, binary name) pairs, one per binary."""
    seen: set[tuple[str, str]] = set()
    out: list[list[str]] = []
    for pkg in payload:
        backend = repo_to_backend(pkg.get("repo", ""))
        names = pkg.get("binnames") or [pkg.get("visiblename") or pkg.get("srcname")]
        for name in names:
            if backend and name and (backend, name) not in seen:
                seen.add((backend, name))
                out.append([backend, name])
    return out


class Repology:
    def __init__(self, enabled: bool, cache: Path, ttl_hours: float, fetch=None, fetch_by=None):
        self._fetch_by = fetch_by or self._http_fetch_by
        self._last_request = 0.0
        self.offline = False  # set by the first network failure: do not wait for more timeouts
        self.enabled = enabled
        self.cache = cache
        self.ttl = ttl_hours * 3600
        self.warnings: list[str] = []
        self._fetch = fetch or self._http_fetch

    def _get(self, url: str):
        wait = self._last_request + MIN_INTERVAL - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        self._last_request = time.monotonic()
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        return urllib.request.urlopen(req, timeout=15)

    def _http_fetch(self, project: str) -> list[dict]:
        with self._get(API + urllib.parse.quote(project)) as resp:
            return json.load(resp)

    def _http_fetch_by(self, repo: str, name_type: str, name: str) -> tuple[str, list[dict]] | None:
        query = urllib.parse.urlencode({"repo": repo, "name_type": name_type, "name": name,
                                        "target_page": "api_v1_project"})
        try:
            with self._get(f"{LOOKUP}?{query}") as resp:
                url = resp.geturl()
                if "/api/v1/project/" not in url:
                    return None
                return urllib.parse.unquote(url.rsplit("/", 1)[1]), json.load(resp)
        except urllib.error.HTTPError as exc:
            if exc.code in (300, 404):  # unknown name, or several projects share it: no evidence
                return None
            raise

    def project_of(self, repo: str, name: str) -> tuple[str, list[dict]] | None:
        """(project, its entries) for the package `name` of repository `repo`, cached."""
        if not self.enabled:
            return None
        key = urllib.parse.quote(f"{repo}~{name}", safe="~@+.-_")
        path = self.cache / "by" / f"{key}.json"
        cached = None
        try:
            cached = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass

        def from_cache():
            if cached and cached.get("project"):
                return cached["project"], cached["payload"]
            return None

        if cached and time.time() - cached.get("fetched", 0) < self.ttl:
            return from_cache()
        if self.offline:
            return from_cache()
        name_type = "srcname" if repo in BY_SRCNAME else "binname"
        try:
            found = self._fetch_by(repo, name_type, name)
        except (OSError, ValueError, http.client.HTTPException) as exc:
            self.offline = True
            self.warnings.append(f"repology could not be reached ({exc}); using local evidence only")
            return from_cache()
        record = {"fetched": time.time(), "project": None, "payload": []}
        if found:
            project, payload = found
            keep = ("repo", "srcname", "binname", "binnames", "visiblename")
            wanted = {r for repos in REPOS.values() for r in repos} | {"aur"}
            record.update(project=project, payload=[{k: e[k] for k in keep if k in e}
                                                    for e in payload if e.get("repo") in wanted])
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(record), encoding="utf-8")
        except OSError:
            pass
        return (record["project"], record["payload"]) if found else None

    def link(self, ecosystem: str, name: str, targets: list[str]) -> tuple[str, dict[str, str]]:
        """From the package `name` of `ecosystem`: (project, {target ecosystem: its main package}).

        Nothing is returned when `name` is only a subpackage or variant of the project, or when
        Repology filed it under a "-unclassified" project, where unsorted namesakes are kept.
        """
        for repo in REPOS.get(ecosystem, ()):
            found = self.project_of(repo, name)
            if not found:
                continue
            project, payload = found
            if project.endswith("-unclassified"):
                return project, {}
            own = main_name(ecosystem, payload, project)
            if own is None or own.casefold() != name.casefold():
                return project, {}
            names = {t: main_name(t, payload, project, anchor=name) for t in targets}
            return project, {t: n for t, n in names.items() if n}
        return "", {}

    def names(self, project: str) -> list[tuple[str, str]]:
        """Return (backend, package name) pairs for an upstream project."""
        if not self.enabled:
            return []
        path = self.cache / f"{project}.json"
        cached = None
        if path.exists():
            try:
                cached = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                cached = None
        if cached and time.time() - cached.get("fetched", 0) < self.ttl:
            return [tuple(e) for e in cached["entries"]]
        try:
            entries = _entries_from_api(self._fetch(project))
        except (OSError, ValueError) as exc:
            self.warnings.append(f"repology lookup for '{project}' failed: {exc}")
            return [tuple(e) for e in cached["entries"]] if cached else []
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({"fetched": time.time(), "entries": entries}), encoding="utf-8")
        except OSError:
            pass  # caching is an optimisation only
        return [tuple(e) for e in entries]
