"""The widget engine: each desktop's way of listing and switching widgets, with fake system tools."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from uni.engine import widgets


class Tools:
    """Records commands and answers them from a table keyed by the program's name."""

    def __init__(self, **answers):
        self.answers, self.calls = answers, []

    def run(self, argv, timeout=25):
        self.calls.append(argv)
        answer = self.answers.get(argv[0].replace("-", "_"), (1, ""))
        return answer(argv) if callable(answer) else answer


class Tmp(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.dir = Path(d.name)


class Detection(unittest.TestCase):
    def test_desktops(self):
        for env, want in (({"XDG_CURRENT_DESKTOP": "KDE"}, "plasma"), ({"XDG_CURRENT_DESKTOP": "XFCE"}, "xfce"),
                          ({"XDG_CURRENT_DESKTOP": "ubuntu:GNOME"}, "gnome"), ({"XDG_CURRENT_DESKTOP": "X-Cinnamon"}, "cinnamon"),
                          ({"DESKTOP_SESSION": "plasmax11"}, "plasma"), ({"HYPRLAND_INSTANCE_SIGNATURE": "x"}, "hyprland"), ({}, "other")):
            with mock.patch("sys.platform", "linux"):
                self.assertEqual(widgets.detect(env), want, env)

    def test_every_desktop_gets_the_cross_desktop_widgets_after_its_own(self):
        self.assertEqual([b.id for b in widgets.backends("xfce")], ["xfce", "programs"])
        self.assertEqual([b.id for b in widgets.backends("sway")], ["programs"])
        self.assertEqual([b.id for b in widgets.backends("windows")], ["windows"])


class PlasmaTests(Tmp):
    def make(self, name, meta):
        folder = self.dir / name
        folder.mkdir()
        (folder / "metadata.json").write_text(json.dumps(meta))

    def backend(self, active=""):
        self.make("org.kde.clock", {"KPlugin": {"Id": "org.kde.clock", "Name": "Clock"}, "KPackageStructure": "Plasma/Applet"})
        self.make("org.kde.desktopcontainment", {"KPlugin": {"Id": "org.kde.desktopcontainment", "Name": "Desktop"},
                                                 "X-Plasma-ContainmentType": "Desktop"})
        self.make("evil", {"KPlugin": {"Id": 'x");d.remove();("', "Name": "Evil"}})
        self.tools = Tools(qdbus6=lambda argv: (0, active))
        b = widgets.Plasma(runner=self.tools.run, which=lambda n: n == "qdbus6")
        b.folders = lambda: [str(self.dir)]
        return b

    def test_lists_widgets_only_and_marks_the_active_ones(self):
        found = self.backend("org.kde.clock\n").widgets()
        self.assertEqual([(w.id, w.enabled) for w in found], [("org.kde.clock", True)])

    def test_enable_and_disable_send_a_script(self):
        b = self.backend()
        b.enable("org.kde.clock")
        self.assertIn('addWidget("org.kde.clock")', self.tools.calls[-1][-1])
        b.disable("org.kde.clock")
        self.assertIn('=="org.kde.clock")w[j].remove()', self.tools.calls[-1][-1])

    def test_ids_cannot_inject_script(self):
        b = self.backend()
        for bad in ('x");evil();("', "a b", "$(id)", "", "-x", "a;b"):
            with self.assertRaises(widgets.WidgetError, msg=bad):
                b.enable(bad)

    def test_no_session_is_reported(self):
        b = self.backend()
        b.run = Tools().run
        with self.assertRaises(widgets.WidgetError):
            b.enable("org.kde.clock")


class XfceTests(Tmp):
    def test_installed_plugins_and_installable_packages(self):
        (self.dir / "clock.desktop").write_text("[Xfce Panel]\nName=Clock\nComment=Time\n")
        tools = Tools(pacman=(1, ""), xfce4_panel=(0, ""))
        b = widgets.Xfce(runner=tools.run, which=lambda n: n == "pacman")
        b.folders = (str(self.dir),)
        found = {w.id: w for w in b.widgets()}
        self.assertTrue(found["clock"].installed)
        self.assertEqual(found["xfce4-weather-plugin"].package, ("pacman", "xfce4-weather-plugin"))
        b.enable("clock")
        self.assertEqual(tools.calls[-1], ["xfce4-panel", "--add=clock"])
        with self.assertRaises(widgets.WidgetError):
            b.enable("xfce4-weather-plugin")
        with self.assertRaises(widgets.WidgetError):
            b.disable("clock")


class GnomeTests(unittest.TestCase):
    def test_list_and_toggle(self):
        tools = Tools(gnome_extensions=lambda a: (0, "a@x\n" if "--enabled" in a else "a@x\nb@y\n"))
        b = widgets.Gnome(runner=tools.run)
        self.assertEqual([(w.id, w.enabled) for w in b.widgets()], [("a@x", True), ("b@y", False)])
        b.enable("b@y")
        self.assertEqual(tools.calls[-1], ["gnome-extensions", "enable", "b@y"])


class ProgramTests(Tmp):
    def test_on_means_autostart_and_off_removes_it(self):
        with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": str(self.dir)}), mock.patch("subprocess.Popen") as popen:
            b = widgets.Programs(which=lambda n: "/usr/bin/windfall" if n == "windfall" else None)
            b.enable("windfall")
            entry = Path(b.autostart("windfall")).read_text()
            self.assertIn("Exec=windfall\n", entry)
            popen.assert_called_once()
            self.assertTrue(b.find("windfall").enabled)
            b.disable("windfall")
            self.assertFalse(b.find("windfall").enabled)
            self.assertFalse(b.find("conky").installed)
            with self.assertRaises(widgets.WidgetError):
                b.enable("conky")


class WindowsTests(Tmp):
    def test_startup_entry(self):
        menu = self.dir / "Microsoft" / "Windows" / "Start Menu" / "Programs"
        menu.mkdir(parents=True)
        (menu / "Rainmeter.lnk").write_text("x")
        with mock.patch.dict(os.environ, {"APPDATA": str(self.dir), "ProgramData": str(self.dir / "none")}):
            b = widgets.Windows()
            found = {w.name: w for w in b.widgets()}
            self.assertTrue(found["Rainmeter"].installed)
            self.assertEqual(found["PowerToys"].package, ("winget", "Microsoft.PowerToys"))
            b.enable(found["Rainmeter"].id)
            self.assertIn("Rainmeter.lnk", Path(b.startup(found["Rainmeter"].id)).read_text())
            b.disable(found["Rainmeter"].id)
            self.assertFalse(os.path.exists(b.startup(found["Rainmeter"].id)))

    def test_one_failing_system_does_not_hide_the_rest(self):
        with mock.patch.object(widgets.Gnome, "widgets", side_effect=widgets.WidgetError("no session")):
            result = widgets.listing("gnome")
        self.assertEqual([(b.id, bool(e)) for b, _w, e in result], [("gnome", True), ("programs", False)])


if __name__ == "__main__":
    unittest.main()
