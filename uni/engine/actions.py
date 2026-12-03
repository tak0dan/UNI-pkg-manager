"""What the store runs. One action or a whole queue becomes the fewest commands possible.

Command composition comes from UNI (uni.queue), the engine this store is built on. Everything
that needs root from pacman and snap is then folded into one call of the privileged helper, so
a queue asks for the password once. AUR builds run as you; the helper they use (paru or yay)
asks for authorisation itself when it installs what it built.

Every command is started directly by the store, never through a shell script: polkit keeps an
authorisation for the process that asked, so only direct children can reuse it.
"""
from __future__ import annotations

import json
import os
import shutil
import sys
from dataclasses import dataclass, field

from .. import backends as unib  # noqa: E402
from .. import queue as uniq     # noqa: E402
from .. import detect            # noqa: E402

from .. import update as uniu   # noqa: E402
from . import helper as rootside, system, updates as uniu_guard, rules as unirules   # noqa: E402

WINDOWS = sys.platform == "win32"
# Installed by the uni-pkg package, together with its polkit policy.
HELPER = os.environ.get("UNI_HELPER") or "/usr/lib/uni/sunstore-helper"
POLICY = "/usr/share/polkit-1/actions/io.github.tak0dan.uni.packages.policy"


def module(name: str) -> list:
    """The command that runs an engine tool as its own process."""
    return [python(), "-m", f"uni.engine.{name}"]


UNI_SOURCES = (*system.NATIVE_SOURCES, "aur", "flatpak", "snap", *detect.LANGUAGE_SOURCES)
# Changes that go through the root helper. Termux's `pkg` runs as the user.
ROOT_SOURCES = tuple(s for s in system.NATIVE_SOURCES if s != "pkg")


@dataclass(frozen=True)
class Change:
    """One queued change. `ref` is the package name, Flatpak id or AppImage repository."""
    source: str
    ref: str
    label: str
    remove: bool = False
    icon: str = ""

    @property
    def key(self) -> tuple:
        return (self.source, self.ref)

    @property
    def verb(self) -> str:
        return "Remove" if self.remove else "Install"


def python() -> str:
    """The console interpreter: pythonw.exe (which starts the Windows app) has no output to show."""
    if sys.executable.lower().endswith("pythonw.exe"):
        return os.path.join(os.path.dirname(sys.executable), "python.exe")
    return sys.executable


def addon_change(addon, file_number: int = 0, remove: bool = False) -> Change:
    """An add-on from the KDE Store. The reference is kind:content id:file number."""
    return Change("addon", f"{addon.kind}:{addon.id}:{file_number}", addon.name, remove)


def change_for(pkg, remove: bool = False) -> Change:
    ref = pkg.app_id if pkg.source in ("flatpak", "appimage", "wine") else pkg.name
    return Change(pkg.source, ref, pkg.label, remove, pkg.icon)


@dataclass
class Step:
    title: str
    argv: list
    changes: list = field(default_factory=list)  # what is done when this step succeeds
    ok_codes: tuple = ()                         # other exit codes that mean there was nothing left to do


def aur_helper() -> str:
    if not system.is_arch():                          # the AUR only exists on an Arch base
        return ""
    return next((h for h in ("paru", "yay") if shutil.which(h)), "")


def helper_ready() -> bool:
    """The helper only gets the remembered authorisation when installed with its polkit policy."""
    return os.access(HELPER, os.X_OK) and os.path.exists(POLICY)


def privileged(request: dict, remember: bool) -> list:
    """Commands (argv lists) for the root part of a plan."""
    request = {k: v for k, v in request.items() if v}
    if remember and helper_ready():
        return [["pkexec", HELPER, json.dumps(request)]]
    # Without the helper every command is plain pkexec, which asks each time.
    out = []
    if request.get("remove") or request.get("upgrade") or request.get("install"):
        base = rootside.system()
        for argv in rootside.native_commands(base, request.get("remove", []), request.get("upgrade", False),
                                             request.get("install", []), request.get("hold", [])):
            # pkexec cleans the environment, so apt is told here not to ask questions
            quiet = ["env", "DEBIAN_FRONTEND=noninteractive"] if base[0] == "apt" else []
            out.append(["pkexec", *quiet, os.path.basename(argv[0]), *argv[1:]])
    if request.get("snap_remove"):
        out.append(["pkexec", "snap", "remove", *request["snap_remove"]])
    out += [["pkexec", "snap", "install", name] for name in request.get("snap_install", [])]
    return out


def _backends(helper: str) -> dict:
    return {"pacman": unib.PacmanBackend(), "flatpak": unib.FlatpakBackend(), "snap": unib.SnapBackend(),
            "aur": unib.AurBackend({"helper": helper or "paru"})}


def _title(changes: list) -> str:
    verbs = {c.remove for c in changes}
    verb = "Updating" if len(verbs) > 1 else ("Removing" if True in verbs else "Installing")
    if len(changes) == 1:
        return f"{verb} {changes[0].label}"
    return f"{'Applying' if len(verbs) > 1 else verb} {len(changes)} changes" if len(verbs) > 1 else f"{verb} {len(changes)} apps"


def plan(changes: list, remember: bool = True, helper: str | None = None) -> list:
    """The steps for these changes, in order: system packages, AUR, Flatpak, then the rest."""
    helper = aur_helper() if helper is None else helper
    latest = {}
    for change in changes:
        latest.pop(change.key, None)
        latest[change.key] = change
    changes = list(latest.values())
    # The helper runs this system's manager whatever a change says, so a foreign one must not reach it.
    base = system.family() or system.native()
    foreign = sorted({c.source for c in changes if detect.is_foreign(c.source, base)})
    if foreign:
        raise ValueError(f"{', '.join(foreign)} is not this system's package manager; use "
                         "`uni install --from SOURCE` in a terminal, which asks first.")

    # AUR packages are removed by pacman, so their removal joins the system step.
    root = [c for c in changes if c.source in (*ROOT_SOURCES, "snap") or (c.source == "aur" and c.remove)]
    request = {
        "remove": [c.ref for c in root if c.remove and c.source != "snap"],
        "install": [c.ref for c in root if not c.remove and c.source in ROOT_SOURCES],
        "snap_remove": [c.ref for c in root if c.remove and c.source == "snap"],
        "snap_install": [c.ref for c in root if not c.remove and c.source == "snap"],
    }
    steps = []
    # winget before the Microsoft Store, as in the source hierarchy
    for c in sorted((c for c in changes if c.source in ("winget", "msstore")), key=lambda c: c.source != "winget"):
        backend = (unib.WingetBackend if c.source == "winget" else unib.MsStoreBackend)()
        cands = [unib.Candidate(c.source, c.ref)]
        made = backend.remove(cands, True) if c.remove else backend.install(cands, True)
        steps.append(Step(_title([c]), made[0].argv, [c], made[0].ok_codes))
    pkg = [c for c in changes if c.source == "pkg"]
    for removing in (True, False):
        group = [c for c in pkg if c.remove == removing]
        if group:
            backend = unib.PkgBackend()
            cands = [unib.Candidate("pkg", c.ref) for c in group]
            made = backend.remove(cands, True) if removing else backend.install(cands, True)
            steps.append(Step(_title(group), made[0].argv, group))
    if root:
        commands = privileged(request, remember)
        for number, argv in enumerate(commands):
            # With several plain commands, the changes count as done when the last one succeeds.
            steps.append(Step(_title(root), argv, root if number == len(commands) - 1 else []))

    aur = [c for c in changes if c.source == "aur" and not c.remove]
    if aur:
        if not helper:
            raise ValueError("Installing from the AUR needs paru or yay.")
        argv = [helper, "-S", "--needed", "--noconfirm", "--sudo", "pkexec", *[c.ref for c in aur]]
        steps.append(Step(_title(aur) + " from the AUR", argv, aur))

    flatpak = [c for c in changes if c.source == "flatpak"]
    if flatpak:
        queued = [uniq.Action("remove" if c.remove else "install", "flatpak", c.ref,
                              None if c.remove else "flathub") for c in flatpak]
        composed = uniq.compose(queued, _backends(helper), yes=True)
        for step in composed:
            removing = "uninstall" in step.argv
            done = [c for c in flatpak if c.remove == removing]
            # after the verb, which on Windows follows the "wsl -e" prefix
            at = step.argv.index("uninstall" if removing else "install") + 1
            argv = [*step.argv[:at], "--noninteractive", *step.argv[at:]]
            steps.append(Step(_title(done) + " (Flatpak)", argv, done))

    for source in detect.LANGUAGE_SOURCES:
        for removing in (True, False):
            group = [c for c in changes if c.source == source and c.remove == removing]
            if group:
                steps += _language_steps(source, removing, group)

    for c in changes:
        if c.source == "appimage":
            argv = [*module("appimage"), "remove" if c.remove else "install", c.ref]
            if not c.remove:
                argv += [c.label, c.icon]
            steps.append(Step(_title([c]), argv, [c]))
        elif c.source == "wine" and c.remove:
            steps.append(Step(_title([c]), [*module("windows"), "remove", c.ref], [c]))
        elif c.source == "addon":
            kind, content, number = c.ref.split(":")
            argv = [*module("addons"), *(["remove", content] if c.remove else ["install", kind, content, number])]
            steps.append(Step(_title([c]), argv, [c]))
    return steps


def _language_steps(source: str, removing: bool, group: list) -> list:
    """UNI's own commands for npm, pnpm and pip; they run as the user. A refusal is a ValueError."""
    from . import backend as store

    backend = store.language_backend(source)
    cands = [unib.Candidate(source, c.ref) for c in group]
    try:
        made = backend.remove(cands, True) if removing else backend.install(cands, True)
    except unib.BackendError as exc:
        raise ValueError(str(exc)) from exc
    # the changes count as done when the last command succeeds
    return [Step(f"{_title(group)} ({source})", s.argv, group if n == len(made) - 1 else [], s.ok_codes)
            for n, s in enumerate(made)]


def _language_updates() -> list:
    from . import backend as store

    steps = []
    for source in store.enabled_languages():
        try:
            made = store.language_backend(source).update(True)
        except unib.BackendError as exc:
            print(exc, file=sys.stderr)
            continue
        steps += [Step(f"Updating {source} packages", s.argv, [], s.ok_codes) for s in made]
    return steps


def update_plan(remember: bool = True, helper: str | None = None) -> list:
    """Update everything: system packages, then the AUR, then Flatpak and Snap. The update rules
    apply; a ValueError says which part cannot be updated without breaking one."""
    if WINDOWS:
        backends = {"winget": unib.WingetBackend(), "msstore": unib.MsStoreBackend()}
        if unib.FlatpakBackend().available():
            backends["flatpak"] = unib.FlatpakBackend()
        found = _guarded(uniu.sections(backends, yes=True), backends)
        return [Step(f"Updating with {source}", s.argv, [], s.ok_codes) for source, steps_ in found for s in steps_]
    if detect.is_termux():
        backends = {"pkg": unib.PkgBackend()}
        found = _guarded(uniu.sections(backends, yes=True, native="pkg"), backends)
        return [Step("Updating system packages", s.argv) for _, steps_ in found for s in steps_] + _language_updates()
    helper = aur_helper() if helper is None else helper
    steps = [Step("Updating system packages", argv)
             for argv in privileged({"upgrade": True, "hold": _held_system()}, remember)]
    if helper:
        backends = {"aur": unib.AurBackend({"helper": helper})}
        aur = unib.Step([helper, "-Sua", "--noconfirm", "--sudo", "pkexec"])
        steps += [Step("Updating AUR packages", s.argv) for _, made in _guarded([("aur", [aur])], backends)
                  for s in made]
    if shutil.which("flatpak"):
        backends = {"flatpak": unib.FlatpakBackend()}
        flatpak = unib.Step(["flatpak", "update", "-y", "--noninteractive"])
        steps += [Step("Updating Flatpak apps",
                       s.argv if "--noninteractive" in s.argv else [*s.argv, "--noninteractive"])
                  for _, made in _guarded([("flatpak", [flatpak])], backends) for s in made]
    return steps + _language_updates()


def _guarded(found: list, backends: dict) -> list:
    found, notes, ok = uniu_guard.guard(found, backends, True)
    if not ok:
        raise ValueError("; ".join(notes))
    return found


def _held_system() -> list:
    """The system packages the rules keep out of this upgrade."""
    try:
        rules = unirules.load()
        if not rules:
            return []
        manager = rootside.system()[0]
        if not any(r.source == manager for r in rules):
            return []
        held = uniu_guard.hidden_names(unib.REGISTRY[manager](), rules)
    except (unirules.RulesError, unib.BackendError) as exc:
        raise ValueError(str(exc)) from exc
    if held and manager not in rootside.HOLDABLE:
        raise ValueError(f"update rules hold {manager} packages; update in a terminal with `uni update`")
    return held[1] if held else []
