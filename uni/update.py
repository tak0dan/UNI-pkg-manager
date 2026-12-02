"""Update everything: one command for every package manager on the machine.

Each manager is its own section. A section that fails does not stop the others, and the
result of each is reported at the end.
"""

from __future__ import annotations

import shutil

from .backends import NIX_FLAGS, WINGET_NOTHING_TO_DO, Backend, Step

ORDER = ("pacman", "apt", "dnf", "zypper", "aur", "winget", "msstore", "choco", "scoop", "flatpak", "snap", "nix",
         "brew")
WINGET_AGREE = ["--accept-package-agreements", "--accept-source-agreements"]


def sections(available: dict[str, Backend], yes: bool = False, only: list[str] | None = None
             ) -> list[tuple[str, list[Step]]]:
    """(source, steps) for every available manager, system packages first."""
    y = lambda flag: [flag] if yes else []  # noqa: E731
    found: list[tuple[str, list[Step]]] = []
    for sid in ORDER:
        if sid not in available or (only and sid not in only):
            continue
        backend = available[sid]
        if sid == "pacman":
            steps = [Step(["pacman", "-Syu", *y("--noconfirm")], True, interactive=True)]
        elif sid == "aur":
            steps = [Step([backend.binary, "-Sua"], interactive=True)]
        elif sid == "apt":
            steps = [Step(["apt", "update"], True),
                     Step(["apt", "upgrade", *y("-y")], True, interactive=not yes)]
        elif sid == "dnf":
            steps = [Step(["dnf", "upgrade", "--refresh", *y("-y")], True, interactive=not yes)]
        elif sid == "zypper":
            flags = y("--non-interactive")
            steps = [Step(["zypper", *flags, "refresh"], True),
                     Step(["zypper", *flags, "update"], True, interactive=not yes)]
        elif sid == "flatpak":
            windows = backend.windows()
            steps = [backend.step(["flatpak", "update", *y("-y")], windows, interactive=not yes)]
        elif sid == "snap":
            steps = [backend.step(["snap", "refresh"], True)]
        elif sid in ("winget", "msstore"):
            # One run per winget source, so Microsoft Store apps are updated and reported on their own.
            steps = [Step(["winget", "upgrade", "--all", "--source", sid, *y("--silent"), *WINGET_AGREE],
                          ok_codes=WINGET_NOTHING_TO_DO)]
        elif sid == "choco":
            steps = [Step(["choco", "upgrade", "all", *y("-y")], interactive=not yes)]
        elif sid == "scoop":
            steps = [Step(["scoop", "update"]), Step(["scoop", "update", "*"])]
        elif sid == "brew":
            steps = [Step(["brew", "update"]), Step(["brew", "upgrade"])]
        else:
            steps = [Step(["nix", *NIX_FLAGS, "profile", "upgrade", "--all"])]
        found.append((sid, steps))
    # An AUR helper without its own backend entry still has packages to update.
    if "aur" not in available and "pacman" in available and (not only or "aur" in only):
        helper = next((h for h in ("paru", "yay") if shutil.which(h)), None)
        if helper:
            at = next(i for i, (s, _) in enumerate(found) if s == "pacman") + 1 if found else 0
            found.insert(at, ("aur", [Step([helper, "-Sua"], interactive=True)]))
    return found
