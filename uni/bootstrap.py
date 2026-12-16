"""Bootstrap: install a missing native package manager.

Order of preference for each manager:

1. Through another manager that is already on the system (for example
   `choco install winget`). Only offered when that manager is present.
2. From the manager's official source installer, a fixed URL shown to the
   user before anything runs. This is the fallback when step 1 fails.

Bootstrapping downloads and runs installers, so it always asks first (or needs
--yes), and the plan shows exactly what will run.
"""

from __future__ import annotations

import re
import sys
from dataclasses import dataclass

from .backends import Step
from .detect import NATIVE_SOURCES

POWERSHELL = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command"]

WINGET_SOURCE_URL = "https://aka.ms/getwinget"
CHOCO_SOURCE_URL = "https://community.chocolatey.org/install.ps1"
SCOOP_SOURCE_URL = "https://get.scoop.sh"

# Windows managers that can be installed from a source installer.
WINDOWS_TARGETS = ("winget", "choco", "scoop")
# Linux native managers. Missing ones can only be restored by the distribution, so they are manual.
LINUX_TARGETS = NATIVE_SOURCES
TARGETS = WINDOWS_TARGETS + LINUX_TARGETS

LINUX_MANUAL = {
    "pacman": ("Arch-based system without pacman. pacman is part of the base system: restore it from an "
               "Arch Linux live ISO (pacstrap / arch-chroot) or your distribution's recovery media."),
    "apt": ("Debian-based system without apt. apt is part of the base system: restore it from the "
            "distribution's installer or recovery media."),
    "dnf": ("Fedora-based system without dnf. dnf is part of the base system: reinstall it from the "
            "distribution's recovery media."),
    "zypper": ("openSUSE system without zypper. zypper is part of the base system: restore it from the "
               "openSUSE installer or rescue system."),
    "xbps": ("Void-based system without xbps. xbps is part of the base system: restore it with the static "
             "xbps tarball from voidlinux.org, or from a Void live image."),
    "pkg": ("Termux without pkg. It is part of Termux itself: reinstall the Termux app or its bootstrap."),
}


@dataclass
class Recipe:
    target: str
    steps: list[Step]  # the first step, with its fallbacks; run with execute()
    description: list[str]  # what will happen, for the user to read before confirming
    manual: bool = False  # True: uni cannot do this unattended; the description is the instruction


def _powershell(script: str, label: str) -> Step:
    return Step([*POWERSHELL, script], root=False, label=label)


def _ps_quote(text: str) -> str:
    return "'" + re.sub("(['\u2018\u2019\u201a\u201b])", r"\1\1", text) + "'"      # PowerShell's quotes


def elevated(argv: list[str], label: str) -> Step:
    """A command run as administrator on Windows: Windows asks first (UAC). The step ends with the
    command's own exit code; 1223 means permission was not given."""
    args = ",".join(_ps_quote(a) for a in argv[1:]) or "@()"
    script = (f"try {{ $p = Start-Process -FilePath {_ps_quote(argv[0])} -ArgumentList {args} -Verb RunAs -Wait "
              "-PassThru -ErrorAction Stop } catch { Write-Host 'Administrator permission was not given.'; exit 1223 }; "
              "exit $p.ExitCode")
    return Step([*POWERSHELL, script], root=False, label=label + " (as administrator)", effective=list(argv))


# App Installer ships with Windows: often it is only unregistered for this user.
WINGET_REGISTER = ("$ErrorActionPreference = 'Stop'; "
                   "Add-AppxPackage -RegisterByFamilyName -MainPackage Microsoft.DesktopAppInstaller_8wekyb3d8bbwe")

# Microsoft's own way to install or repair winget for this user, with its dependencies
# (VCLibs, UI.Xaml), which a bare Add-AppxPackage of the bundle lacks on a fresh Windows 10.
WINGET_REPAIR = ("$ErrorActionPreference = 'Stop'; $ProgressPreference = 'SilentlyContinue'; "
                 "[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12; "
                 "Install-PackageProvider -Name NuGet -MinimumVersion 2.8.5.201 -Force -Scope CurrentUser | Out-Null; "
                 "Install-Module Microsoft.WinGet.Client -Force -Scope CurrentUser -Repository PSGallery -AllowClobber; "
                 "Import-Module Microsoft.WinGet.Client; Repair-WinGetPackageManager -Latest -Force")


def recipe(target: str, present: set[str]) -> Recipe | None:
    """How to install `target`, given the managers already present (backend ids)."""
    if target in LINUX_TARGETS:
        return Recipe(target, [], [f"{target} is missing.", LINUX_MANUAL[target]], manual=True)
    extra: list[Step] = []
    if target == "winget":
        source = _powershell(WINGET_REPAIR, "Repair-WinGetPackageManager (Microsoft.WinGet.Client, from the PowerShell Gallery)")
        extra = [_powershell(
            "$ProgressPreference = 'SilentlyContinue'; "
            "Invoke-WebRequest -Uri https://aka.ms/getwinget -OutFile $env:TEMP\\winget.msixbundle; "
            "Add-AppxPackage $env:TEMP\\winget.msixbundle",
            f"from source: {WINGET_SOURCE_URL}",
        )]
        via = ("choco", ["choco", "install", "winget", "-y"], "choco install winget")
    elif target == "choco":
        source = _powershell(
            "Set-ExecutionPolicy Bypass -Scope Process -Force; "
            "[System.Net.ServicePointManager]::SecurityProtocol = 3072; "
            f"iex ((New-Object System.Net.WebClient).DownloadString('{CHOCO_SOURCE_URL}'))",
            f"from source: {CHOCO_SOURCE_URL}",
        )
        via = ("winget", ["winget", "install", "--id", "Chocolatey.Chocolatey", "--exact", "--silent",
                          "--accept-package-agreements", "--accept-source-agreements"],
               "winget install Chocolatey.Chocolatey")
    elif target == "scoop":
        source = _powershell(
            f"Set-ExecutionPolicy RemoteSigned -Scope CurrentUser -Force; irm {SCOOP_SOURCE_URL} | iex",
            f"from source: {SCOOP_SOURCE_URL}",
        )
        via = ("choco", ["choco", "install", "scoop", "-y"], "choco install scoop")
    else:
        return None

    via_backend, via_argv, via_text = via
    description = [f"{target} is not installed."]
    attempts = [source, *extra]
    if via_backend in present:
        attempts.insert(0, Step(via_argv, root=False, label=via_text, provider=via_backend))
    if target == "winget":
        attempts.insert(0, _powershell(WINGET_REGISTER, "register the App Installer that Windows already has"))
    for step in attempts:
        step.expect = ("executable", target)
    first = attempts[0]
    first.fallback = attempts[1:]
    description.append(f"Install it: {first.label}.")
    description += [f"If that fails: {s.label}." for s in first.fallback]
    return Recipe(target, [first], description)


def describe_steps(steps: list[Step]) -> list[str]:
    lines = []
    for step in steps:
        lines.append("  $ " + " ".join(step.argv[:6]) + (" ..." if len(step.argv) > 6 else ""))
        for fb in step.fallback:
            lines.append("  or $ " + " ".join(fb.argv[:6]) + (" ..." if len(fb.argv) > 6 else ""))
    return lines


def default_target(family: str | None) -> str | None:
    """The manager to restore when none is present: winget on Windows, the distro's own elsewhere."""
    if sys.platform == "win32":
        return "winget"
    return family if family in LINUX_TARGETS else None
