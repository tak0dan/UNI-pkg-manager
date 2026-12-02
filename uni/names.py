"""How a typed name is read: ecosystems, namespaces, and the decorations around a name.

An *ecosystem* is one namespace of package names (pacman, apt, flatpak, winget, ...). The command
syntax and the spelling of a name only say in which namespace the name was written, so that uni can
work out which program is meant. They never choose the source.

Decorations are the parts around a name: `extra/x`, `x=1.2`, `x:amd64`, `x/trixie-backports`,
`x.x86_64`, `app/ID/arch/branch`, `nixpkgs#x`, `user/tap/x`, `bucket/x`, `x@1.2`. They are split
off here, and `honour()` later either expresses each one in the chosen source's own command or says
why that source cannot. A decoration is never dropped silently.
"""

from __future__ import annotations

import dataclasses
import platform
import re
from collections.abc import Callable
from dataclasses import dataclass, field

from .detect import SYSTEM_SOURCES, is_foreign
from .model import Candidate

# paru and yay are two programs that read the same namespace as `aur`.
ALIASES = {"paru": "aur", "yay": "aur"}
ARCH_NAMESPACE = frozenset({"pacman", "aur"})  # pacman helpers type AUR names in pacman syntax

# Managers that own the operating system they were made for. Running one anywhere else
# would lay another distribution's packages over this one.
SYSTEM_MANAGERS = SYSTEM_SOURCES

PACMAN_REPOS = frozenset({"core", "extra", "multilib"})  # the stable official repositories
PACMAN_OTHER_REPOS = frozenset({"core-testing", "extra-testing", "multilib-testing", "testing", "community",
                                "kde-unstable", "gnome-unstable", "chaotic-aur", "cachyos", "cachyos-v3",
                                "cachyos-v4", "cachyos-extra-v3", "cachyos-core-v3", "garuda", "endeavouros"})
SCOOP_BUCKETS = frozenset({"main", "extras", "versions", "java", "games", "nonportable", "nerd-fonts",
                           "sysinternals", "php"})
DEFAULT_REMOTES = frozenset({"flathub"})
KNOWN_REMOTES = frozenset({"flathub", "flathub-beta", "fedora", "fedora-testing", "gnome-nightly", "appcenter",
                           "kdeapps", "elementary"})

ARCHES = {"x86_64": "x86_64", "amd64": "x86_64", "x64": "x86_64", "aarch64": "aarch64", "arm64": "aarch64",
          "i386": "i386", "i486": "i386", "i586": "i386", "i686": "i386", "x86": "i386", "armhf": "armv7",
          "armv7hl": "armv7", "armv7h": "armv7", "arm": "armv7", "armel": "armel", "ppc64le": "ppc64le",
          "ppc64el": "ppc64le", "s390x": "s390x", "riscv64": "riscv64"}
NEUTRAL_ARCHES = frozenset({"noarch", "all", "any"})

_TLDS = frozenset("""com org net io de fr us uk eu app dev md im me sh it nl be ch at se no fi dk pl cz ru ua es pt
    br ca au nz jp cn in kr tw so co ai gg tv xyz page best fm re cc to ee lt lv is ie hu ro gr tr il ar cl mx za
    id vn th sg hk info biz edu gov one site online tech studio rocks cool zone live life link""".split())
_APP_ID = re.compile(r"^[A-Za-z][A-Za-z0-9_-]*(\.[A-Za-z0-9_][A-Za-z0-9_-]*){2,}$")
_WINGET_ID = re.compile(r"^[A-Z0-9][A-Za-z0-9_-]*(\.[A-Za-z0-9+][A-Za-z0-9+_-]*)+$")
# A package name or reference that may be put on a command line, possibly under sudo.
_SAFE_REF = re.compile(r"^[A-Za-z0-9_@.+][A-Za-z0-9_@.+:~/#=-]*$")


def ecosystem(source: str) -> str:
    return ALIASES.get(source, source)


def host_arch() -> str:
    return ARCHES.get(platform.machine().lower(), platform.machine().lower())


def namespace(syntax: str, native: str | None) -> frozenset[str]:
    """The ecosystems whose names a command in `syntax` is written in."""
    if syntax == "uni":
        syntax = native or ""  # plain uni names are read as the host's own names
    if syntax == "pacman":
        return ARCH_NAMESPACE
    if syntax == "apt" and native == "pkg":  # Termux takes apt's commands; its package names are its own
        return frozenset({"apt", "pkg"})
    return frozenset({ecosystem(syntax)}) if syntax else frozenset()


def foreign_manager(source: str, native: str | None) -> bool:
    """True for a distribution's package manager running on a different kind of system."""
    return is_foreign(source, native)


def is_app_id(name: str) -> bool:
    return bool(_APP_ID.match(name)) and name.split(".")[0].lower() in _TLDS


def is_winget_id(name: str) -> bool:
    return bool(_WINGET_ID.match(name)) and not is_app_id(name) and not re.search(r"\d\.\d", name)


def safe_ref(ref: str) -> bool:
    """Names come from outside data too. One starting with '-' would be read as an option."""
    return bool(_SAFE_REF.match(ref))


@dataclass(frozen=True)
class NameSpec:
    typed: str  # exactly what the user typed for this package
    name: str  # the name without its decorations
    syntax: str
    ecos: frozenset[str]  # namespaces the spelling belongs to
    origin: str = ""  # the ecosystem that gave the decorations their meaning
    repo: str = ""  # pacman repo, zypper repo, scoop bucket, brew tap, flatpak remote
    version: str = ""
    op: str = "="  # version comparison: = >= <= > <
    arch: str = ""
    branch: str = ""  # flatpak branch
    release: str = ""  # apt target release
    flake: str = ""  # a nix flake reference other than plain nixpkgs
    cask: bool | None = None  # brew: True --cask, False --formula
    at: bool = False  # version written as name@version
    spelled: str = ""  # "app-id", "winget-id", ... when the spelling itself says its ecosystem

    def decorated(self) -> bool:
        return bool(self.repo or self.version or self.arch or self.branch or self.release or self.flake)


def parse_name(term: str, syntax: str, native: str | None, hints: dict | None = None,
               known: Callable[[str], bool] = lambda name: False) -> NameSpec:
    """Split `term` as typed in `syntax`. `known(name)` stops a real package name from being split."""
    hints = hints or {}
    ecos = namespace(syntax, native)
    origin = ecosystem(native or "") if syntax == "uni" else ecosystem(syntax)
    d: dict = {"typed": term, "name": term, "syntax": syntax}
    if hints.get("cask") is not None:
        d["cask"] = hints["cask"]
    if hints.get("version"):
        d["version"] = hints["version"]
    if hints.get("remote"):
        d["repo"] = hints["remote"]
        origin = "flatpak"
    if hints.get("eco"):
        ecos = frozenset({hints["eco"]})
        origin = hints["eco"]

    def done() -> NameSpec:
        spec = NameSpec(ecos=ecos, origin=origin, **d)
        if not spec.spelled and not hints.get("eco"):
            if is_app_id(spec.name):
                spec = dataclasses.replace(spec, ecos=frozenset({"flatpak"}), spelled="app-id")
            elif syntax == "uni" and is_winget_id(spec.name) and not known(spec.name):
                spec = dataclasses.replace(spec, ecos=frozenset({"winget"}), spelled="winget-id")
        return spec

    if known(term):
        return done()

    # nix flake form: nixpkgs#firefox, nixpkgs/nixos-25.05#firefox, github:owner/repo#thing
    ref, sep, attr = term.partition("#")
    if sep and attr and (ref == "nixpkgs" or ref.startswith(("nixpkgs/", "github:", "gitlab:", "path:", "git+"))):
        d["name"] = attr
        if ref != "nixpkgs":
            d["flake"] = ref
        ecos = frozenset({"nix"})
        origin = "nix"
        return done()

    # flatpak ref: [app/]ID[/arch[/branch]]
    parts = term.split("/")
    is_ref = len(parts) > 1 and ((parts[0] == "app" and is_app_id(parts[1])) or is_app_id(parts[0]))
    if is_ref:
        if parts[0] == "app":
            parts = parts[1:]
        if len(parts) <= 3:
            d["name"] = parts[0]
            if len(parts) > 1 and parts[1]:
                d["arch"] = parts[1]
            if len(parts) > 2 and parts[2]:
                d["branch"] = parts[2]
            ecos = frozenset({"flatpak"})
            origin = "flatpak"
            return done()

    name = term
    if syntax in ("pacman", "uni", "zypper", "apt"):
        match = re.match(r"^([^<>=]+)(>=|<=|=|>|<)([^<>=]+)$", name)
        if match:
            name, d["op"], d["version"] = match.group(1), match.group(2), match.group(3)
    if syntax == "apt":
        if "/" in name:
            name, _, d["release"] = name.partition("/")
        if ":" in name:
            name, _, d["arch"] = name.partition(":")
    elif syntax == "zypper" and ":" in name:
        repo, _, name = name.rpartition(":")
        d["repo"] = repo
    elif syntax == "uni" and ":" in name and name.rpartition(":")[2] in ARCHES:
        name, _, d["arch"] = name.rpartition(":")

    if syntax in ("dnf", "zypper"):
        head, dot, tail = name.rpartition(".")
        if dot and (tail in ARCHES or tail == "noarch"):
            name, d["arch"] = head, tail
    if syntax == "dnf" and not known(name):
        match = (re.match(r"^(.+?)-((?:\d+:)?\d[\w.+~^]*-\d[\w.+~^]*?(?:fc|el)\d+[\w.]*)$", name)
                 or re.match(r"^(.+?)-((?:\d+:)?\d+(?:\.\d+)+(?:-[\w.+~^]+)?)$", name))
        if match:
            name, d["version"] = match.group(1), match.group(2)

    # prefix/name
    if "/" in name and syntax in ("pacman", "brew", "scoop", "uni"):
        pieces = name.split("/")
        head, leaf = pieces[0], pieces[-1]
        if len(pieces) == 3 and syntax in ("brew", "uni"):
            tap = "/".join(pieces[:2])
            name = leaf
            if tap == "homebrew/core":
                d["cask"] = False
            elif tap == "homebrew/cask":
                d["cask"] = True
            else:
                d["repo"] = tap
            ecos, origin = frozenset({"brew"}), "brew"
        elif len(pieces) == 2 and syntax in ("pacman", "uni") and (
                head == "aur" or head in PACMAN_REPOS or head in PACMAN_OTHER_REPOS or syntax == "pacman"):
            name, d["repo"] = leaf, head
            ecos, origin = (frozenset({"aur"}) if head == "aur" else ARCH_NAMESPACE), "pacman"
        elif len(pieces) == 2 and (syntax == "scoop" or (syntax == "uni" and head in SCOOP_BUCKETS)):
            name, d["repo"] = leaf, head
            ecos, origin = frozenset({"scoop"}), "scoop"

    # name@version (brew versioned formulae and casks, scoop)
    if syntax in ("brew", "scoop", "uni") and "@" in name[1:]:
        base, _, version = name.rpartition("@")
        if base and version:
            name, d["version"], d["at"] = base, version, True
            if syntax == "uni" and origin not in ("brew", "scoop"):
                origin = "brew"

    d["name"] = name
    return done()


# ------------------------------------------------------------------------------------------ honouring

def upstream_version(version: str) -> str:
    """'1:128.0-1ubuntu1' -> '128.0': the part that means the same in every ecosystem."""
    version = re.sub(r"^\d+:", "", version)
    return version.rsplit("-", 1)[0] if "-" in version else version


@dataclass
class Honoured:
    cand: Candidate | None  # None: this source cannot express the request
    notes: list[str] = field(default_factory=list)
    reason: str = ""


# Sources whose command can name an exact version.
CAN_PIN = frozenset({"pacman", "apt", "dnf", "zypper", "winget", "choco", "scoop", "npm", "pnpm", "pip"})


def honour(spec: NameSpec, cand: Candidate, remove: bool = False) -> Honoured:
    """Express every decoration of `spec` in `cand`'s source, or say which one cannot be."""
    target = ecosystem(cand.source)
    same = spec.origin == target
    notes: list[str] = []
    changes: dict = {}
    install_as = cand.ref

    def refuse(what: str) -> Honoured:
        return Honoured(None, reason=f"cannot honour {what}")

    if spec.flake:
        if target != "nix":
            return refuse(f"the flake '{spec.flake}' (only nix can use a flake reference)")
        if not spec.flake.startswith("nixpkgs/"):
            return refuse(f"the flake '{spec.flake}' (uni installs from nixpkgs only; use nix directly)")
        install_as = f"{spec.flake}#{cand.ref}"

    if spec.repo:
        repo = spec.repo
        if spec.origin == "flatpak":
            if target == "flatpak":
                changes["remote"] = repo
            elif repo in DEFAULT_REMOTES:
                notes.append(f"'{repo}' is Flatpak's usual remote; it has no meaning for {cand.source}")
            else:
                return refuse(f"the flatpak remote '{repo}' (a different build channel)")
        elif spec.origin == "pacman":
            if repo == "aur":
                if target != "aur":
                    notes.append(f"'aur/' says where the name is from; {cand.source} was chosen by your priorities")
            elif target == "pacman":
                install_as = f"{repo}/{cand.ref}"
            elif repo in PACMAN_REPOS:
                notes.append(f"'{repo}/' is an ordinary Arch repository; it has no meaning for {cand.source}")
            else:
                return refuse(f"the repository '{repo}' (its builds exist only there)")
        elif spec.origin == "scoop":
            if target == "scoop":
                install_as = f"{repo}/{cand.ref}"
            elif repo in SCOOP_BUCKETS:
                notes.append(f"'{repo}' is an official scoop bucket; it has no meaning for {cand.source}")
            else:
                return refuse(f"the scoop bucket '{repo}' (a third-party bucket)")
        elif spec.origin == "brew":
            if target != "brew":
                return refuse(f"the tap '{repo}' (a third-party Homebrew repository)")
            install_as = f"{repo}/{cand.ref}"
        elif same:
            install_as = f"{repo}:{cand.ref}" if target == "zypper" else install_as
        else:
            return refuse(f"the repository '{repo}'")

    if spec.branch:
        if target == "flatpak":
            changes["branch"] = spec.branch
        elif spec.branch == "stable":
            notes.append(f"branch 'stable' is the normal release, which is what {cand.source} installs")
        else:
            return refuse(f"the branch '{spec.branch}' (only flatpak has it)")

    arch_for_target = ""
    if spec.arch:
        wanted = ARCHES.get(spec.arch, spec.arch)
        if same and target in ("apt", "dnf", "zypper", "flatpak"):
            arch_for_target = spec.arch
        elif spec.arch in NEUTRAL_ARCHES or wanted == host_arch():
            notes.append(f"architecture '{spec.arch}' is this machine's own; {cand.source} installs it by default")
        elif target == "flatpak":
            arch_for_target = wanted
        else:
            return refuse(f"the architecture '{spec.arch}'")

    if spec.release:
        if target == "apt" and spec.origin == "apt":
            install_as = f"{install_as}/{spec.release}"
        else:
            return refuse(f"the release '{spec.release}' (an apt target release)")

    if arch_for_target and target == "apt":
        install_as = f"{install_as}:{arch_for_target}"

    if spec.version:
        what = f"the version '{spec.version if spec.op == '=' else spec.op + spec.version}'"
        if spec.at and target == "brew":
            pass  # a versioned formula or cask is a name of its own: it was looked up under that name
        elif target not in CAN_PIN:
            return refuse(f"{what} ({cand.source} cannot install a chosen version)")
        elif same:
            if spec.op != "=" and target not in ("pacman", "zypper"):
                return refuse(f"{what} ({cand.source} takes exact versions only)")
            install_as = _pinned(target, install_as, spec.version, spec.op, changes)
        else:
            # Version strings differ between ecosystems. Only an exact match of the upstream part counts.
            if remove:
                return refuse(f"{what} when removing through another manager")
            if spec.op != "=":
                return refuse(f"{what} (a range cannot be carried to another manager)")
            if not cand.version or upstream_version(cand.version) != upstream_version(spec.version):
                offered = cand.version or "an unknown version"
                return refuse(f"{what}: {cand.source} offers {offered}")
            install_as = _pinned(target, install_as, cand.version, "=", changes)
            notes.append(f"{what} matches {cand.source}'s {cand.version}, which is pinned")

    if arch_for_target and target in ("dnf", "zypper"):
        install_as = f"{install_as}.{arch_for_target}"
    if target == "flatpak" and (changes.get("branch") or arch_for_target):
        install_as = f"{cand.ref}/{arch_for_target}/{changes.get('branch', '')}"
    changes.pop("branch", None)

    if install_as != cand.ref:
        changes["install_as"] = install_as
    return Honoured(dataclasses.replace(cand, **changes) if changes else cand, notes)


def _pinned(target: str, base: str, version: str, op: str, changes: dict) -> str:
    if target in ("winget", "choco", "npm", "pnpm", "pip"):
        changes["pin"] = version  # passed as --version by the backend
        return base
    if target == "dnf":
        return f"{base}-{version}"
    if target == "scoop":
        return f"{base}@{version}"
    return f"{base}{op}{version}"
