"""Desktop widgets, on whatever desktop this is.

Each desktop has its own widget system, so each has its own backend here. A backend lists the
widgets that are installed, says which are on, turns one on or off the way that desktop
supports, and names where to get more. Nothing is guessed: where a desktop offers no safe way
to do something from outside, the widget is listed with instructions instead.

  KDE Plasma   widgets (plasmoids) are added to and removed from the desktop through plasmashell
  XFCE         panel plugins are added to the panel with xfce4-panel; more come from the repositories
  GNOME        shell extensions are enabled and disabled with gnome-extensions
  Windows      widget programs from winget; turning one on starts it with Windows
  any Linux    programs that draw widgets on any desktop (Conky, Windfall), started with the session
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass

from . import system

HOME = os.path.expanduser("~")
_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._@+-]{0,127}$")


class WidgetError(Exception):
    pass


@dataclass
class Widget:
    id: str
    name: str
    about: str = ""
    installed: bool = True
    enabled: bool | None = None          # None: the desktop does not say
    package: tuple | None = None         # (source, ref) to install it through UNI
    can_enable: bool = True
    can_disable: bool = True
    note: str = ""
    launch: str = ""                     # the program an autostart entry runs


def run(argv: list, timeout: int = 25) -> tuple:
    try:
        extra = {"creationflags": 0x08000000} if sys.platform == "win32" else {}
        proc = subprocess.run(argv, capture_output=True, text=True, errors="replace", timeout=timeout, check=False, **extra)
        return proc.returncode, proc.stdout
    except (OSError, subprocess.SubprocessError):
        return 127, ""


def check_id(widget_id: str) -> str:
    """Ids end up in command lines and in a script plasmashell runs: only plain ids pass."""
    if not _ID.match(widget_id or ""):
        raise WidgetError(f"not a widget id: {widget_id!r}")
    return widget_id


def detect(env: dict | None = None) -> str:
    if sys.platform == "win32":
        return "windows"
    env = os.environ if env is None else env
    names = (env.get("XDG_CURRENT_DESKTOP", "") + ":" + env.get("DESKTOP_SESSION", "")).lower()
    for key, desktop in (("kde", "plasma"), ("plasma", "plasma"), ("xfce", "xfce"), ("cinnamon", "cinnamon"), ("gnome", "gnome"),
                         ("mate", "mate"), ("lxqt", "lxqt"), ("hyprland", "hyprland"), ("sway", "sway"), ("niri", "niri")):
        if key in names:
            return desktop
    return "hyprland" if env.get("HYPRLAND_INSTANCE_SIGNATURE") else "other"


LABELS = {"plasma": "KDE Plasma", "xfce": "Xfce", "gnome": "GNOME", "cinnamon": "Cinnamon", "mate": "MATE", "lxqt": "LXQt",
          "hyprland": "Hyprland", "sway": "Sway", "niri": "niri", "windows": "Windows", "other": "this desktop"}


class Backend:
    id = ""
    label = ""
    about = ""
    addon_kind = ""                      # KDE Store add-on kind that brings more widgets

    def __init__(self, runner=run, which=shutil.which):
        self.run, self.which = runner, which

    def widgets(self) -> list:
        raise NotImplementedError

    def enable(self, widget_id: str) -> str:
        raise NotImplementedError

    def disable(self, widget_id: str) -> str:
        raise NotImplementedError

    def find(self, widget_id: str) -> Widget:
        check_id(widget_id)
        found = next((w for w in self.widgets() if w.id == widget_id), None)
        if found is None:
            raise WidgetError(f"no widget called {widget_id}")
        return found


class Plasma(Backend):
    id, label = "plasma", "Plasma widgets"
    about = "Turning one on puts it on your desktop; turning it off removes every copy of it from the desktop and panels."
    addon_kind = "widgets"

    def folders(self) -> list:
        data = os.environ.get("XDG_DATA_HOME") or os.path.join(HOME, ".local/share")
        return [os.path.join(data, "plasma/plasmoids"), "/usr/share/plasma/plasmoids"]

    def _script(self, script: str) -> str:
        tool = next((t for t in ("qdbus6", "qdbus", "qdbus-qt5") if self.which(t)), None)
        if tool is None:
            raise WidgetError("qdbus is needed to talk to Plasma (package qt6-tools).")
        code, out = self.run([tool, "org.kde.plasmashell", "/PlasmaShell", "org.kde.PlasmaShell.evaluateScript", script])
        if code:
            raise WidgetError("Plasma did not answer. Is a Plasma session running?")
        return out

    def active(self) -> set:
        script = ('var all=desktops().concat(panels());for(var i=0;i<all.length;i++){var w=all[i].widgets();'
                  'for(var j=0;j<w.length;j++)print(w[j].type+"\\n")}')
        try:
            return {line.strip() for line in self._script(script).splitlines() if line.strip()}
        except WidgetError:
            return set()

    def widgets(self) -> list:
        found: dict = {}
        on = self.active()
        for folder in self.folders():
            try:
                names = sorted(os.listdir(folder))
            except OSError:
                continue
            for name in names:
                try:
                    with open(os.path.join(folder, name, "metadata.json"), encoding="utf-8") as fh:
                        data = json.load(fh)
                    if "X-Plasma-ContainmentType" in data or data.get("KPackageStructure") not in (None, "Plasma/Applet"):
                        continue                      # the desktop and panels themselves are not widgets
                    meta = data["KPlugin"]
                    widget_id = meta.get("Id") or name
                    if widget_id in found or not _ID.match(widget_id):
                        continue
                    found[widget_id] = Widget(widget_id, str(meta.get("Name") or widget_id), str(meta.get("Description") or ""),
                                              enabled=widget_id in on)
                except (OSError, ValueError, KeyError, TypeError, AttributeError):
                    continue
        return sorted(found.values(), key=lambda w: (not w.enabled, w.name.lower()))

    def enable(self, widget_id):
        name = self.find(widget_id).name
        self._script(f'var d=desktops();if(d.length)d[0].addWidget("{check_id(widget_id)}");')
        return f"{name} is on your desktop."

    def disable(self, widget_id):
        name = self.find(widget_id).name
        self._script('var all=desktops().concat(panels());for(var i=0;i<all.length;i++){var w=all[i].widgets();'
                     f'for(var j=0;j<w.length;j++)if(w[j].type=="{check_id(widget_id)}")w[j].remove()}}')
        return f"{name} was removed from the desktop and panels."


XFCE_PACKAGES = ("xfce4-battery-plugin", "xfce4-clipman-plugin", "xfce4-cpufreq-plugin", "xfce4-cpugraph-plugin",
                 "xfce4-diskperf-plugin", "xfce4-fsguard-plugin", "xfce4-genmon-plugin", "xfce4-mailwatch-plugin",
                 "xfce4-mount-plugin", "xfce4-mpc-plugin", "xfce4-netload-plugin", "xfce4-notes-plugin",
                 "xfce4-places-plugin", "xfce4-pulseaudio-plugin", "xfce4-sensors-plugin", "xfce4-smartbookmark-plugin",
                 "xfce4-systemload-plugin", "xfce4-time-out-plugin", "xfce4-timer-plugin", "xfce4-verve-plugin",
                 "xfce4-wavelan-plugin", "xfce4-weather-plugin", "xfce4-whiskermenu-plugin", "xfce4-xkb-plugin",
                 "xfce4-dict")


class Xfce(Backend):
    id, label = "xfce", "Xfce panel widgets"
    about = "Turning one on adds it to your panel. Remove it again by right-clicking it on the panel."
    folders = ("/usr/share/xfce4/panel/plugins", os.path.join(HOME, ".local/share/xfce4/panel/plugins"))

    def widgets(self) -> list:
        found: dict = {}
        for folder in self.folders:
            try:
                files = sorted(f for f in os.listdir(folder) if f.endswith(".desktop"))
            except OSError:
                continue
            for file in files:
                widget_id = file[: -len(".desktop")]
                try:
                    with open(os.path.join(folder, file), encoding="utf-8", errors="replace") as fh:
                        text = fh.read()
                except OSError:
                    continue
                name = re.search(r"^Name=(.+)$", text, re.M)
                comment = re.search(r"^Comment=(.+)$", text, re.M)
                if _ID.match(widget_id):
                    found[widget_id] = Widget(widget_id, name.group(1) if name else widget_id,
                                              comment.group(1) if comment else "", can_disable=False)
        have = {w.id for w in found.values()}
        for package in XFCE_PACKAGES:
            short = package.removeprefix("xfce4-").removesuffix("-plugin")
            arch = system.is_arch() and self.which("pacman")  # these are Arch's package names
            installed = short in have or bool(arch) and self.run(["pacman", "-Qq", package])[0] == 0
            if not installed and arch:
                found[package] = Widget(package, short.replace("-", " ").title(), "Panel plugin from the repositories",
                                        installed=False, package=("pacman", package), can_enable=False, can_disable=False)
        return sorted(found.values(), key=lambda w: (not w.installed, w.name.lower()))

    def enable(self, widget_id):
        widget = self.find(widget_id)
        if not widget.installed:
            raise WidgetError(f"Install {widget.package[1]} first.")
        if self.run(["xfce4-panel", f"--add={check_id(widget_id)}"])[0]:
            raise WidgetError("xfce4-panel could not add it. Is an Xfce session running?")
        return f"{widget.name} was added to the panel."

    def disable(self, widget_id):
        raise WidgetError("Right-click the widget on the panel and choose Remove.")


class Gnome(Backend):
    id, label = "gnome", "GNOME Shell extensions"
    about = "Extensions are GNOME's widgets. Get more at extensions.gnome.org or from the repositories."

    def widgets(self) -> list:
        code, every = self.run(["gnome-extensions", "list"])
        if code:
            raise WidgetError("gnome-extensions did not answer. Is a GNOME session running?")
        on = set(self.run(["gnome-extensions", "list", "--enabled"])[1].split())
        return [Widget(x, x.split("@")[0].replace("-", " ").title(), x, enabled=x in on)
                for x in every.split() if _ID.match(x)]

    def _toggle(self, verb, widget_id):
        name = self.find(widget_id).name
        if self.run(["gnome-extensions", verb, check_id(widget_id)])[0]:
            raise WidgetError(f"gnome-extensions could not {verb} {name}.")
        return f"{name} was {verb}d."

    def enable(self, widget_id):
        return self._toggle("enable", widget_id)

    def disable(self, widget_id):
        return self._toggle("disable", widget_id)


# (id, name, about, command, linux package, winget id)
PROGRAMS = (
    ("windfall", "Windfall", "Snow, leaves, petals, rain and gardens over your desktop", "windfall", ("aur", "windfall"), None),
    ("conky", "Conky", "System monitor drawn on the desktop", "conky", ("pacman", "conky"), None),
)


class Programs(Backend):
    """Widget programs that work on any Linux desktop. "On" means: starts with your session."""

    id, label = "programs", "Widgets for any desktop"
    about = "These draw their own widgets. Turning one on starts it now and with every login."

    def autostart(self, widget_id: str) -> str:
        config = os.environ.get("XDG_CONFIG_HOME") or os.path.join(HOME, ".config")
        return os.path.join(config, "autostart", f"uni-widget-{widget_id}.desktop")

    def widgets(self) -> list:
        out = []
        for widget_id, name, about, command, package, _winget in PROGRAMS:
            installed = self.which(command) is not None
            if package[0] in ("pacman", "aur") and not system.is_arch():
                # the same name in this system's own repositories; the AUR has no equivalent elsewhere
                base = system.native()
                package = (base, package[1]) if base and package[0] == "pacman" else None
            out.append(Widget(widget_id, name, about, installed, os.path.exists(self.autostart(widget_id)) if installed else None,
                              None if installed else package, installed, installed, launch=command))
        return out

    def enable(self, widget_id):
        widget = self.find(widget_id)
        if not widget.installed:
            raise WidgetError(f"Install {widget.package[1] if widget.package else widget.name} first.")
        path = self.autostart(widget.id)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(f"[Desktop Entry]\nType=Application\nName={widget.name}\nExec={widget.launch}\n"
                     "Comment=Started because the widget was turned on in UNI\nTerminal=false\n")
        try:
            subprocess.Popen([widget.launch], start_new_session=True, stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError:
            return f"{widget.name} will start at your next login."
        return f"{widget.name} is running and will start with your session."

    def disable(self, widget_id):
        widget = self.find(widget_id)
        try:
            os.remove(self.autostart(widget.id))
        except FileNotFoundError:
            pass
        return f"{widget.name} no longer starts with your session. Quit the running copy from its own menu."


# (winget id, name, about)
WINDOWS_WIDGETS = (
    ("Rainmeter.Rainmeter", "Rainmeter", "Desktop widgets and skins: clocks, meters, players"),
    ("zhongyang219.TrafficMonitor.Full", "TrafficMonitor", "Network and hardware readings in the taskbar"),
    ("Microsoft.PowerToys", "PowerToys", "Windows utilities, with a quick launcher and always-on-top"),
    ("ModernFlyouts.ModernFlyouts", "ModernFlyouts", "Modern volume and media pop-ups"),
)


class Windows(Backend):
    id, label = "windows", "Widgets for Windows"
    about = ("Widget programs. Turning one on adds it to your Startup folder. The Windows Widgets board (Win+W) only accepts "
             "widgets from Microsoft Store apps, so it is not managed here.")

    def start_menu(self) -> str:
        return os.path.join(os.environ.get("APPDATA", HOME), "Microsoft", "Windows", "Start Menu", "Programs")

    def startup(self, widget_id: str) -> str:
        return os.path.join(self.start_menu(), "Startup", f"uni-widget-{widget_id}.cmd")

    def shortcut(self, name: str) -> str:
        """The Start menu shortcut a program installed, which is how it can be started."""
        wanted = f"{name.lower()}.lnk"
        for base in (self.start_menu(), os.path.join(os.environ.get("ProgramData", r"C:\ProgramData"),
                                                     "Microsoft", "Windows", "Start Menu", "Programs")):
            for folder, _dirs, files in os.walk(base):
                hit = next((f for f in files if f.lower() == wanted), None)
                if hit:
                    return os.path.join(folder, hit)
        return ""

    def widgets(self) -> list:
        out = []
        for ref, name, about in WINDOWS_WIDGETS:
            link = self.shortcut(name)
            out.append(Widget(ref, name, about, bool(link), os.path.exists(self.startup(ref)) if link else None,
                              None if link else ("winget", ref), bool(link), bool(link), launch=link))
        link = self.shortcut("Windfall")
        out.append(Widget("windfall", "Windfall", "Snow, leaves, petals, rain and gardens over your desktop", bool(link),
                          os.path.exists(self.startup("windfall")) if link else None, None, bool(link), bool(link),
                          "" if link else "Get the installer: github.com/tak0dan/windfall/releases/latest", link))
        return out

    def enable(self, widget_id):
        widget = self.find(widget_id)
        if not widget.installed:
            raise WidgetError(widget.note or f"Install {widget.name} first.")
        os.makedirs(os.path.dirname(self.startup(widget.id)), exist_ok=True)
        with open(self.startup(widget.id), "w", encoding="utf-8") as fh:
            fh.write(f'@echo off\r\nstart "" "{widget.launch}"\r\n')
        if hasattr(os, "startfile"):
            os.startfile(widget.launch)
        return f"{widget.name} is running and will start with Windows."

    def disable(self, widget_id):
        widget = self.find(widget_id)
        try:
            os.remove(self.startup(widget.id))
        except FileNotFoundError:
            pass
        return f"{widget.name} no longer starts with Windows. Quit the running copy from its tray icon."


def backends(desktop: str | None = None, **kw) -> list:
    """The widget systems of this machine: the desktop's own first, then the ones that work anywhere."""
    desktop = desktop or detect()
    if desktop == "windows":
        return [Windows(**kw)]
    own = {"plasma": Plasma, "xfce": Xfce, "gnome": Gnome}.get(desktop)
    return ([own(**kw)] if own else []) + [Programs(**kw)]


def backend(backend_id: str, desktop: str | None = None) -> Backend:
    found = next((b for b in backends(desktop) if b.id == backend_id), None)
    if found is None:
        raise WidgetError(f"no widget system called {backend_id} here")
    return found


def listing(desktop: str | None = None) -> list:
    """[(backend, widgets, error)] for every widget system here. One failing never hides the others."""
    out = []
    for b in backends(desktop):
        try:
            out.append((b, b.widgets(), ""))
        except WidgetError as exc:
            out.append((b, [], str(exc)))
    return out
