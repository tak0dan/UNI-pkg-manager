"""Turn a package source on: install what it needs, then enable it in the config.

Every recipe is a list of ordinary commands that are shown before they run. Where a source
cannot be set up unattended, the recipe says what to do by hand and changes nothing.
"""

from __future__ import annotations

import shutil
import sys
from dataclasses import dataclass, field

from . import backends, bootstrap, detect
from .engine import system
from .backends import Step

TOGGLES_LINUX = ("flatpak", "snap", "aur", "nix", "appimage", "brew", *detect.LANGUAGE_SOURCES)
TOGGLES_WINDOWS = ("winget", "msstore", "choco", "scoop", "flatpak", "snap")

FLATHUB_REPO = "https://dl.flathub.org/repo/flathub.flatpakrepo"
NIX_INSTALLER = "https://nixos.org/nix/install"

# How each native manager installs a tool.
INSTALLERS = {
    "pacman": ["pacman", "-S", "--needed"],
    "apt": ["apt-get", "install", "-y"],
    "dnf": ["dnf", "install", "-y"],
    "zypper": ["zypper", "install"],
    "xbps": ["xbps-install", "-S"],
    "pkg": ["pkg", "install", "-y"],
}
# What each native manager calls the tools behind the language sources.
LANGUAGE_PACKAGES = {
    "npm": {"pacman": ["npm"], "apt": ["npm"], "dnf": ["npm"], "zypper": ["npm"], "xbps": ["nodejs"], "pkg": ["npm"]},
    "pip": {"pacman": ["python-pip", "python-pipx"], "apt": ["python3-pip", "python3-venv"], "dnf": ["python3-pip"],
            "zypper": ["python3-pip"], "xbps": ["python3-pip"], "pkg": ["python-pip"]},
    "pnpm": {"pacman": ["pnpm"]},
}

# Managers uni has no backend for, usable on a system it does not know.
OTHER_INSTALLERS = {"apk": ["apk", "add"], "eopkg": ["eopkg", "install"], "emerge": ["emerge", "--ask"]}


@dataclass
class Setup:
    source: str
    steps: list[Step] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    manual: bool = False  # True: cannot be done by uni; the notes say how


def toggles() -> tuple[str, ...]:
    if detect.is_termux():
        return ()  # none of the extra sources runs on Android's libc
    return TOGGLES_WINDOWS if sys.platform == "win32" else TOGGLES_LINUX


def _native(which) -> str:
    """This system's own manager. Another distribution's, however installed, never stands in."""
    return system.native(None, which)


def _installer(which) -> list[str] | None:
    native = _native(which)
    if native:
        return INSTALLERS[native]
    return next((cmd for binary, cmd in OTHER_INSTALLERS.items() if which(binary)), None)


def installed(source: str, which=shutil.which) -> bool:
    """Whether the tool behind a source is already on the machine."""
    if source == "appimage":
        return sys.platform != "win32"
    if source == "msstore":
        return sys.platform == "win32" and which("winget") is not None
    if source in detect.LANGUAGE_SOURCES:
        return any(which(t) for t in detect.LANGUAGE_TOOLS[source])
    if sys.platform == "win32" and source in ("flatpak", "snap"):
        return which("wsl") is not None and backends.run(["wsl", "-e", "which", source], timeout=20)[0] == 0
    if source == "aur":
        return _native(which) == "pacman" and any(which(h) for h in ("paru", "yay"))
    return which(source) is not None


def _wsl_has_distro() -> bool:
    rc, out = backends.run(["wsl", "-e", "sh", "-c", "command -v apt-get"], timeout=40)
    return rc == 0 and "apt-get" in out


def _wsl_recipe(source: str, which) -> Setup:
    why = f"{source} is a Linux technology. On Windows it runs inside WSL (Windows Subsystem for Linux)."
    if which("wsl") is None or not _wsl_has_distro():
        return Setup(source, notes=[
            why,
            "No WSL distribution with apt was found. In an administrator terminal run:",
            "    wsl --install -d Ubuntu",
            f"Restart Windows, finish the Ubuntu setup, then enable {source} again.",
        ], manual=True)
    root = ["wsl", "-u", "root", "-e"]
    steps = [Step([*root, "apt-get", "update"]),
             Step([*root, "apt-get", "install", "-y", "flatpak" if source == "flatpak" else "snapd"])]
    notes = [why]
    if source == "flatpak":
        steps.append(Step([*root, "flatpak", "remote-add", "--if-not-exists", "flathub", FLATHUB_REPO]))
        notes.append("Graphical Flatpak apps open as Windows windows through WSLg.")
    else:
        # snapd needs systemd, which WSL starts only when asked to.
        script = ("grep -qs '^systemd=true' /etc/wsl.conf || "
                  "printf '\\n[boot]\\nsystemd=true\\n' >> /etc/wsl.conf")
        steps.insert(0, Step([*root, "sh", "-c", script]))
        steps.insert(1, Step(["wsl", "--shutdown"]))
        notes.append("This turns on systemd in WSL and restarts WSL.")
    return Setup(source, steps, notes)


def recipe(source: str, which=shutil.which) -> Setup:
    if source not in toggles():
        return Setup(source, notes=[f"'{source}' cannot be switched on here; choose one of "
                                    f"{', '.join(toggles())}"], manual=True)
    if installed(source, which):
        steps = []
        if source == "flatpak" and sys.platform != "win32":
            steps = [Step(["flatpak", "remote-add", "--if-not-exists", "flathub", FLATHUB_REPO], root=True)]
        return Setup(source, steps, [f"{source} is already installed."])

    if sys.platform == "win32":
        if source == "msstore":
            return Setup(source, notes=["The Microsoft Store is reached through winget. Install winget first."], manual=True)
        if source in ("flatpak", "snap"):
            return _wsl_recipe(source, which)
        present = {m for m in bootstrap.WINDOWS_TARGETS if which(m)}
        plan = bootstrap.recipe(source, present)
        return Setup(source, plan.steps, plan.description, plan.manual)

    install = _installer(which)
    if source == "flatpak":
        if install is None:
            return Setup(source, notes=["No supported package manager found to install flatpak."], manual=True)
        return Setup(source, [
            Step([*install, "flatpak"], root=True, interactive=True),
            Step(["flatpak", "remote-add", "--if-not-exists", "flathub", FLATHUB_REPO], root=True),
        ], ["Log out and in again so installed apps show up in your menu."])

    if source == "snap":
        socket = Step(["systemctl", "enable", "--now", "snapd.socket"], root=True)
        native = _native(which)
        if native in ("apt", "dnf"):
            steps = [Step([*install, "snapd"], root=True, interactive=True), socket]
            if native == "dnf":
                steps.append(Step(["ln", "-sfn", "/var/lib/snapd/snap", "/snap"], root=True))
            return Setup(source, steps)
        if native == "pacman":
            helper = next((h for h in ("paru", "yay") if which(h)), None)
            if helper is None:
                return Setup(source, notes=["snapd comes from the AUR: enable 'aur' first."], manual=True)
            return Setup(source, [Step([helper, "-S", "--needed", "snapd"], interactive=True), socket])
        return Setup(source, notes=["Install snapd for this distribution by hand: "
                                    "https://snapcraft.io/docs/installing-snapd"], manual=True)

    if source == "aur":
        if _native(which) != "pacman":
            return Setup(source, notes=["The AUR only exists on Arch-based systems."], manual=True)
        script = ('set -e; d=$(mktemp -d); git clone https://aur.archlinux.org/paru-bin.git "$d/paru-bin"; '
                  'cd "$d/paru-bin"; ${PAGER:-less} PKGBUILD; makepkg -si')
        return Setup(source, [
            Step(["pacman", "-S", "--needed", "base-devel", "git"], root=True, interactive=True),
            Step(["bash", "-c", script], interactive=True),
        ], ["Installs the paru helper from the AUR. Its PKGBUILD is shown before it is built."])

    if source == "nix":
        if _native(which) == "pacman":
            return Setup(source, [Step(["pacman", "-S", "--needed", "nix"], root=True, interactive=True),
                                  Step(["systemctl", "enable", "--now", "nix-daemon"], root=True)],
                         ["Add yourself to the 'nix-users' group, then log in again."])
        script = f"curl -fsSL {NIX_INSTALLER} | sh -s -- --daemon"
        return Setup(source, [Step(["sh", "-c", script], interactive=True)],
                     [f"Runs the official Nix installer from {NIX_INSTALLER}."])

    if source in detect.LANGUAGE_SOURCES:
        native = _native(which)
        packages = LANGUAGE_PACKAGES[source].get(native)
        if packages:
            return Setup(source, [Step([*INSTALLERS[native], *packages], root=native != "pkg", interactive=True)])
        if source == "pnpm" and which("npm"):
            try:  # into a folder of the user's, like any other global npm package
                steps = backends.NpmBackend().install([backends.Candidate("npm", "pnpm")], True)
            except backends.BackendError as exc:
                return Setup(source, notes=[str(exc)], manual=True)
            return Setup(source, steps, ["Afterwards run `pnpm setup` once and open a new terminal."])
        return Setup(source, notes=[f"Install {source} with this system's package manager, then enable it again."],
                     manual=True)

    if source == "brew":
        return Setup(source, notes=["Install Homebrew with the steps on https://brew.sh, then enable it again."],
                     manual=True)

    return Setup(source, notes=[f"nothing to install for {source}"], manual=True)
