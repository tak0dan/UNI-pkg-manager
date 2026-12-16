"""Turn a package source on: install what it needs, then enable it in the config.

Every recipe is a list of ordinary commands that are shown before they run. Where a source
cannot be set up unattended, the recipe says what to do by hand and changes nothing.
"""

from __future__ import annotations

import shutil
import sys
from dataclasses import dataclass, field

from . import backends, bootstrap, detect, msstore
from .engine import system
from .backends import Step

TOGGLES_LINUX = ("flatpak", "snap", "aur", "nix", "appimage", "brew", "npm", "pnpm", "pip")
FOREIGN_MANAGERS = ("apt", "dnf", "zypper")   # other distributions' managers that pacman can install
TOGGLES_WINDOWS = ("winget", "msstore", "choco", "scoop", "flatpak", "snap", "npm", "pnpm", "pip")

FLATHUB_REPO = "https://dl.flathub.org/repo/flathub.flatpakrepo"

MSSTORE_PINNING = msstore.PINNING
PINNING_WARNING = ("this weakens security: winget will accept a certificate for the Microsoft Store that does not match "
                   "Microsoft's own, such as the one an inspecting network or antivirus presents. It applies to the "
                   "whole computer until the policy value is removed (the undo script does that).")
APPINSTALLER_POLICY = r"HKLM\SOFTWARE\Policies\Microsoft\Windows\AppInstaller"
NIX_INSTALLER = "https://nixos.org/nix/install"
BREW_INSTALLER = "https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh"
BREW_PATHS = ("/home/linuxbrew/.linuxbrew/bin/brew", "~/.linuxbrew/bin/brew")   # Homebrew on Linux is not on PATH until the shell is set up

# How each native manager installs a tool.
INSTALLERS = {
    "pacman": ["pacman", "-S", "--needed"],
    "apt": ["apt-get", "install", "-y"],
    "dnf": ["dnf", "install", "-y"],
    "zypper": ["zypper", "install"],
    "xbps": ["xbps-install", "-S"],
    "pkg": ["pkg", "install", "-y"],
}
# Managers uni has no backend for, usable on a system it does not know.
OTHER_INSTALLERS = {"apk": ["apk", "add"], "eopkg": ["eopkg", "install"], "emerge": ["emerge", "--ask"]}
LANGUAGE_PACKAGES = {
    "pacman": {"npm": "npm", "pnpm": "pnpm", "pip": "python-pip"},
    "apt": {"npm": "npm", "pnpm": "pnpm", "pip": "python3-pip"},
    "dnf": {"npm": "npm", "pnpm": "pnpm", "pip": "python3-pip"},
    "zypper": {"npm": "npm", "pnpm": "pnpm", "pip": "python3-pip"},
    "xbps": {"npm": "npm", "pnpm": "pnpm", "pip": "python3-pip"},
    "pkg": {"npm": "nodejs-lts", "pnpm": "nodejs-lts", "pip": "python-pip"},
}


@dataclass
class Setup:
    source: str
    steps: list[Step] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    manual: bool = False  # True: cannot be done by uni; the notes say how


def toggles() -> tuple[str, ...]:
    if detect.is_termux():
        return ()  # none of the extra sources runs on Android's libc
    if sys.platform == "win32":
        return TOGGLES_WINDOWS
    if sys.platform.startswith("linux") and _native(shutil.which) == "pacman":
        return (*TOGGLES_LINUX, *FOREIGN_MANAGERS)    # Arch's repositories carry apt, dnf and zypper
    return TOGGLES_LINUX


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
        real = None if which is shutil.which else which
        return msstore.detect_msstore(real).ok
    if source == "winget" and sys.platform == "win32" and which is shutil.which:
        return msstore.winget_path() is not None
    if sys.platform == "win32" and source in ("flatpak", "snap"):
        return which("wsl") is not None and backends.run(["wsl", "-e", "which", source], timeout=20)[0] == 0
    if source == "aur":
        return _native(which) == "pacman" and any(which(h) for h in ("paru", "yay"))
    if source == "pip":
        import importlib.util
        return which("pip") is not None or importlib.util.find_spec("pip") is not None
    if source == "brew" and which("brew") is None:
        import os
        return any(os.access(os.path.expanduser(p), os.X_OK) for p in BREW_PATHS)
    return which(source) is not None


def describe(source: str, cfg: dict) -> list[str]:
    """One source for the sources pages: on or off, whether it works, and why not."""
    on = "on " if cfg["sources"].get(source, {}).get("enabled") else "off"
    if source == "msstore" and sys.platform == "win32":
        status = msstore.detect_msstore(fresh=True)
        lines = [f"  {source:<8} {on}  {status.reason}"]
        return lines if status.ok else [*lines, f"               fix: {status.fix}"]
    return [f"  {source:<8} {on}  {'installed' if installed(source) else 'not installed'}"]


def msstore_problem(which=shutil.which) -> str:
    """Why the Microsoft Store cannot be reached through winget: "" when it can, "no-winget",
    "pinning" (see MSSTORE_PINNING), another status of msstore.py or the line winget printed."""
    if sys.platform != "win32":
        return "not-windows"
    status = msstore.detect_msstore(None if which is shutil.which else which, fresh=True)
    if status.ok:
        return ""
    return status.evidence if status.code == "error" else status.code


def _msstore_recipe(which) -> Setup:
    problem = msstore_problem(which)
    if problem == "no-winget":
        plan = bootstrap.recipe("winget", {m for m in bootstrap.WINDOWS_TARGETS if which(m)})
        return Setup("msstore", plan.steps, ["The Microsoft Store is reached through winget, which is missing here.",
                                             *plan.description], plan.manual)
    if problem == "app-missing":
        return Setup("msstore", [], [*msstore.WHY["app-missing"]], manual=True)
    if problem == "network":
        return Setup("msstore", [], [*msstore.WHY["network"]], manual=True)     # nothing here to repair
    winget = msstore.winget_path(None if which is shutil.which else which) or "winget"          # elevated PowerShell may not have it on PATH
    update = Step([winget, "source", "update", "--name", "msstore", "--disable-interactivity"],
                  label="winget source update")
    if problem == "pinning":
        allow = bootstrap.elevated(["reg", "add", APPINSTALLER_POLICY, "/v",
                                    "EnableBypassCertificatePinningForMicrosoftStore",
                                    "/t", "REG_DWORD", "/d", "1", "/f"], "Let winget reach the Microsoft Store on this network")
        allow.opt_in = PINNING_WARNING
        return Setup("msstore", [allow, update], [
            "The Microsoft Store app is installed, but winget cannot reach the store: the network replaces the store's "
            f"security certificate (error {MSSTORE_PINNING}), as networks that inspect encrypted traffic do.",
            "Possible fix: Microsoft's policy EnableBypassCertificatePinningForMicrosoftStore. You are asked to type "
            "yes before it is set; --yes does not answer this. Windows then asks for administrator permission."])
    if problem in ("source-missing", "agreements"):
        return Setup("msstore", [bootstrap.elevated([winget, "source", "reset", "--force"], "winget source reset"),
                                 update], [msstore.WHY[problem][0] + ".", msstore.WHY[problem][1],
                                           "The reset removes winget sources that you added yourself."])
    if problem:
        return Setup("msstore", [update], [f"winget cannot reach the Microsoft Store: {problem}",
                                           msstore.WHY["error"][1]])
    return Setup("msstore", [], ["The Microsoft Store already works through winget."])


def _wsl_has_distro() -> bool:
    rc, out = backends.run(["wsl", "-e", "sh", "-c", "command -v apt-get"], timeout=40)
    return rc == 0 and "apt-get" in out


def _wsl_recipe(source: str, which) -> Setup:
    why = f"{source} is a Linux technology. On Windows it runs inside WSL (Windows Subsystem for Linux)."
    root = ["wsl", "-u", "root", "-e"]
    steps, notes = [], [why]
    if which("wsl") is None or not _wsl_has_distro():
        # Windows asks for permission, may need a restart, and Ubuntu opens once to create a Linux user.
        steps.append(bootstrap.elevated(["wsl", "--install", "-d", "Ubuntu"], "Install WSL with Ubuntu"))
        notes += ["WSL with Ubuntu is installed first. Windows asks for administrator permission.",
                  "When Ubuntu opens, choose a Linux user name and password, then type exit.",
                  f"If Windows asks to restart, restart, then set up {source} again: the rest is done then."]
    steps += [Step([*root, "apt-get", "update"]),
             Step([*root, "apt-get", "install", "-y", "flatpak" if source == "flatpak" else "snapd"])]
    if source == "flatpak":
        steps.append(Step([*root, "flatpak", "remote-add", "--if-not-exists", "flathub", FLATHUB_REPO]))
        notes.append("Graphical Flatpak apps open as Windows windows through WSLg.")
    else:
        # snapd needs systemd, which WSL starts only when asked to.
        script = ("grep -qs '^systemd=true' /etc/wsl.conf || "
                  "printf '\\n[boot]\\nsystemd=true\\n' >> /etc/wsl.conf")
        at = len(steps) - 2                       # after WSL itself, before apt
        steps[at:at] = [Step([*root, "sh", "-c", script]), Step(["wsl", "--shutdown"])]
        notes.append("This turns on systemd in WSL and restarts WSL.")
    return Setup(source, steps, notes)


def recipe(source: str, which=shutil.which) -> Setup:
    if source not in toggles():
        return Setup(source, notes=[f"'{source}' cannot be switched on here; choose one of "
                                    f"{', '.join(toggles())}"], manual=True)
    if sys.platform == "win32" and source == "msstore":      # winget alone is not enough: it must reach the store
        return _msstore_recipe(which)
    if installed(source, which):
        steps = []
        if source == "flatpak" and sys.platform != "win32":
            steps = [Step(["flatpak", "remote-add", "--if-not-exists", "flathub", FLATHUB_REPO], root=True)]
        return Setup(source, steps, [f"{source} is already installed."])

    if source in FOREIGN_MANAGERS:
        return Setup(source, [Step(["pacman", "-S", "--needed", source], root=True, interactive=True)],
                     [f"Installs {source} from the pacman repositories, to manage {source} packages next to pacman's."])

    if source in system.LANGUAGE_SOURCES:
        if source == "pnpm" and which("npm"):
            return Setup(source, [Step(["npm", "install", "--global", "pnpm"], interactive=True)],
                         ["Installs pnpm for your user through npm."])
        if sys.platform == "win32":
            if which("winget") is None:
                return Setup(source, notes=[f"Install winget before setting up {source}."], manual=True)
            package = "OpenJS.NodeJS.LTS" if source in ("npm", "pnpm") else "Python.Python.3.12"
            steps = [Step(["winget", "install", "--id", package, "--exact", "--accept-package-agreements",
                           "--accept-source-agreements"], interactive=True)]
            if source == "pnpm":
                steps.append(Step(["npm", "install", "--global", "pnpm"], interactive=True))
            return Setup(source, steps, [f"Installs {source} using winget."])
        if sys.platform == "darwin":
            if not which("brew"):
                return Setup(source, notes=[f"Install Homebrew before setting up {source}."], manual=True)
            package = "node" if source in ("npm", "pnpm") else "python"
            steps = [Step(["brew", "install", package], interactive=True)]
            if source == "pnpm":
                steps.append(Step(["npm", "install", "--global", "pnpm"], interactive=True))
            return Setup(source, steps, [f"Installs {source} through Homebrew."])
        native = _native(which)
        package = LANGUAGE_PACKAGES.get(native, {}).get(source)
        install = _installer(which)
        if package and install:
            steps = [Step([*install, package], root=True, interactive=True)]
            if source == "pnpm" and package == "nodejs-lts":
                steps.append(Step(["npm", "install", "--global", "pnpm"], interactive=True))
            return Setup(source, steps, [f"Installs {source} through this system's {native} manager."])
        return Setup(source, notes=[f"No supported installer was found for {source} on this system."], manual=True)

    if sys.platform == "win32":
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
            Step(["bash", "-c", script], interactive=True, expect=("package", "pacman", "paru-bin")),
        ], ["Installs the paru helper from the AUR. Its PKGBUILD is shown before it is built."])

    if source == "nix":
        if _native(which) == "pacman":
            return Setup(source, [Step(["pacman", "-S", "--needed", "nix"], root=True, interactive=True),
                                  Step(["systemctl", "enable", "--now", "nix-daemon"], root=True)],
                         ["Add yourself to the 'nix-users' group, then log in again."])
        script = f"curl -fsSL {NIX_INSTALLER} | sh -s -- --daemon"
        return Setup(source, [Step(["sh", "-c", script], interactive=True, expect=("executable", "nix"))],
                     [f"Runs the official Nix installer from {NIX_INSTALLER}."])

    if source == "brew" and sys.platform.startswith("linux"):
        missing = [t for t in ("curl", "git", "sudo") if which(t) is None]
        if missing:
            return Setup(source, notes=[f"Homebrew needs {', '.join(missing)} first; install {'it' if len(missing) == 1 else 'them'}, then enable it again."],
                         manual=True)
        # The installer refuses to start without sudo access it can use without asking (NONINTERACTIVE): so the password
        # is asked here, once, and sudo remembers it for the installer that runs right after.
        script = f'sudo -v && NONINTERACTIVE=1 /bin/bash -c "$(curl -fsSL {BREW_INSTALLER})"'
        return Setup(source, [Step(["sh", "-c", script], interactive=True, expect=("executable", "brew"))],
                     [f"Runs the official Homebrew installer from {BREW_INSTALLER}.",
                      "It asks for your password once. Afterwards add Homebrew to your shell as the installer says."])
    if source == "brew":
        return Setup(source, notes=["Install Homebrew with the steps on https://brew.sh, then enable it again."],
                     manual=True)

    return Setup(source, notes=[f"nothing to install for {source}"], manual=True)
