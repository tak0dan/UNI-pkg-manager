"""Tests for the maintenance commands: config editing, scan, setup, update, queue, migration, menu."""

from __future__ import annotations

import copy
import json
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest import mock

from uni import backends, config, configfile, menu, migrate, queue, resolver, scan, sources_setup, term, update
from uni import detect
from uni.engine import system
from uni.backends import Step
from uni.model import Candidate


class Tmp(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.dir = Path(d.name)
        self.cfg_path = self.dir / "config.toml"
        self.cfg_path.write_text(config.TEMPLATE.read_text(encoding="utf-8"), encoding="utf-8")


class ConfigFileTests(Tmp):
    def test_toggle_keeps_comments_and_other_keys(self):
        configfile.set_source("flatpak", enabled=False, path=self.cfg_path)
        text = self.cfg_path.read_text()
        self.assertIn("# Lower priority number = preferred", text)
        self.assertIn('# helper: "paru" or "yay"', text)
        self.assertFalse(config.load(self.cfg_path)["sources"]["flatpak"]["enabled"])
        self.assertEqual(config.load(self.cfg_path)["sources"]["flatpak"]["priority"], 3)

    def test_new_entry_can_go_on_top(self):
        configfile.set_source("winget", enabled=True, priority=1, path=self.cfg_path, top=True)
        lines = self.cfg_path.read_text().split("\n")
        self.assertTrue(lines[lines.index("[sources]") + 1].startswith("winget"))

    def test_creates_a_missing_file(self):
        path = self.dir / "new" / "config.toml"
        configfile.set_source("snap", enabled=True, path=path)
        self.assertTrue(config.load(path)["sources"]["snap"]["enabled"])

    def test_set_value(self):
        configfile.set_value("safety", "snapper", False, path=self.cfg_path)
        self.assertFalse(config.load(self.cfg_path)["safety"]["snapper"])


class MsStoreTests(unittest.TestCase):
    def test_ranked_after_winget_and_before_flatpak(self):
        cfg = copy.deepcopy(config.DEFAULTS)
        ctx = resolver.Context(cfg, {}, "winget", resolver.PackageDB(), None)
        self.assertLess(ctx.priority("winget"), ctx.priority("msstore"))
        self.assertLess(ctx.priority("msstore"), ctx.priority("flatpak"))

    def test_each_backend_stays_in_its_own_winget_source(self):
        for cls, name in ((backends.WingetBackend, "winget"), (backends.MsStoreBackend, "msstore")):
            argv = cls().install([Candidate(cls.id, "X.Y")], True)[0].argv
            self.assertEqual(argv[argv.index("--source") + 1], name)


class WindowsScanTests(Tmp):
    def test_windows_scan_puts_winget_first(self):
        result = scan.Scan(True, "Windows 11", "winget", ["winget", "scoop"])
        scan.apply(result, self.cfg_path)
        sources = tomllib.loads(self.cfg_path.read_text())["sources"]
        self.assertEqual(list(sources)[0], "winget")
        self.assertEqual(sources["winget"], {"enabled": True, "priority": 1})
        self.assertEqual((sources["scoop"]["enabled"], sources["scoop"]["priority"]), (True, 2))
        # the order the scan writes: winget, msstore, then the rest
        self.assertEqual(scan.WINDOWS_PROVIDERS[:2], ("winget", "msstore"))

    def test_winget_leads_even_when_missing(self):
        scan.apply(scan.Scan(True, "Windows 10", "choco", ["choco"]), self.cfg_path)
        cfg = config.load(self.cfg_path)
        self.assertEqual(cfg["sources"]["winget"], {"enabled": False, "priority": 1})
        self.assertEqual(cfg["sources"]["choco"]["priority"], 2)

    def test_explicit_winget_entry_outranks_native(self):
        cfg = copy.deepcopy(config.DEFAULTS)
        cfg["sources"]["winget"] = {"enabled": True, "priority": 0}
        ctx = resolver.Context(cfg, {}, "winget", resolver.PackageDB(), None)
        self.assertEqual(ctx.priority("winget"), 0)

    def test_choco_as_native_still_uses_native(self):
        ctx = resolver.Context(copy.deepcopy(config.DEFAULTS), {}, "choco", resolver.PackageDB(), None)
        self.assertEqual(ctx.priority("choco"), 1)

    def test_linux_scan_changes_nothing(self):
        before = self.cfg_path.read_text()
        self.assertEqual(scan.apply(scan.Scan(False, "Arch", "pacman", ["pacman"]), self.cfg_path), [])
        self.assertEqual(before, self.cfg_path.read_text())


def only(*present):
    return lambda name: f"/usr/bin/{name}" if name in present else None


class SetupTests(unittest.TestCase):
    def test_flatpak_on_each_imperative_system(self):
        for manager, install in sources_setup.INSTALLERS.items():
            release = {"ID": "android" if manager == "pkg" else detect.MANAGERS[manager][0][0]}
            with mock.patch("sys.platform", "linux"), mock.patch.object(detect, "read_os_release", return_value=release), \
                    mock.patch.object(system, "native", lambda _r, which, m=manager: m):
                setup = sources_setup.recipe("flatpak", only())
            self.assertFalse(setup.manual, manager)
            self.assertEqual(setup.steps[0].argv[0], install[0])
            self.assertIn("remote-add", setup.steps[-1].argv)

    def test_flatpak_on_windows_goes_through_wsl(self):
        with mock.patch("sys.platform", "win32"), mock.patch.object(sources_setup, "_wsl_has_distro", return_value=True), \
                mock.patch.object(backends, "run", return_value=(1, "")):
            setup = sources_setup.recipe("flatpak", only("wsl"))
        self.assertTrue(all(s.argv[0] == "wsl" for s in setup.steps))
        self.assertFalse(any(s.root for s in setup.steps))

    def test_windows_without_wsl_installs_it_first(self):
        with mock.patch("sys.platform", "win32"):
            setup = sources_setup.recipe("flatpak", only())
        self.assertFalse(setup.manual)
        first = " ".join(setup.steps[0].argv)
        self.assertIn("-Verb RunAs", first)                       # Windows asks for administrator permission
        self.assertIn("-FilePath 'wsl' -ArgumentList '--install','-d','Ubuntu'", first)
        self.assertEqual(setup.steps[-1].argv[-3:], ["--if-not-exists", "flathub", sources_setup.FLATHUB_REPO])

    def test_msstore_setup_follows_what_is_wrong(self):
        with mock.patch("sys.platform", "win32"):
            with mock.patch.object(sources_setup, "msstore_problem", return_value="no-winget"):
                setup = sources_setup.recipe("msstore", only())
            self.assertIn("-RegisterByFamilyName", " ".join(setup.steps[0].argv))     # the supported repair first
            self.assertIn("Repair-WinGetPackageManager", " ".join(setup.steps[0].fallback[0].argv))
            self.assertEqual(len(setup.steps[0].fallback), 2)          # then the bare bundle, when the gallery fails
            with mock.patch.object(sources_setup, "msstore_problem", return_value="pinning"):
                setup = sources_setup.recipe("msstore", only("winget"))
            self.assertIn("EnableBypassCertificatePinningForMicrosoftStore", " ".join(setup.steps[0].argv))
            self.assertIn("-Verb RunAs", " ".join(setup.steps[0].argv))
            with mock.patch.object(sources_setup, "msstore_problem", return_value=""):
                self.assertEqual(sources_setup.recipe("msstore", only("winget")).steps, [])

    def test_msstore_problem_reads_winget(self):
        pinned = "Failed when searching source: msstore\n0x8a15005e : The server certificate did not match any of the expected values."
        with mock.patch("sys.platform", "win32"):
            with mock.patch.object(backends, "run", return_value=(0x8A15005E, pinned)):
                self.assertEqual(sources_setup.msstore_problem(only("winget")), "pinning")
            with mock.patch.object(backends, "run", return_value=(0x8A150014, "No package found matching input criteria.")):
                self.assertEqual(sources_setup.msstore_problem(only("winget")), "")
            with mock.patch.object(backends, "run", return_value=(127, "")):
                self.assertEqual(sources_setup.msstore_problem(only()), "no-winget")

    def test_snap_on_arch_needs_an_aur_helper(self):
        with mock.patch("sys.platform", "linux"):
            self.assertTrue(sources_setup.recipe("snap", only("pacman", "pacman-conf")).manual)
            self.assertFalse(sources_setup.recipe("snap", only("pacman", "pacman-conf", "paru")).manual)

    def test_wsl_backends_prefix_commands_on_windows(self):
        with mock.patch("sys.platform", "win32"):
            step = backends.FlatpakBackend().install([Candidate("flatpak", "org.x.Y", remote="flathub")], True)[0]
        self.assertEqual(step.argv[:5], ["wsl", "-u", "root", "-e", "flatpak"])
        with mock.patch("sys.platform", "linux"):
            step = backends.SnapBackend().install([Candidate("snap", "x")], True)[0]
        self.assertEqual((step.argv[0], step.root), ("snap", True))


class UpdateTests(unittest.TestCase):
    def test_system_first_and_one_section_per_manager(self):
        available = {"flatpak": backends.FlatpakBackend(), "pacman": backends.PacmanBackend(),
                     "aur": backends.AurBackend({"helper": "paru"})}
        with mock.patch("sys.platform", "linux"):
            found = update.sections(available, yes=True)
        self.assertEqual([s for s, _ in found], ["pacman", "aur", "flatpak"])
        self.assertEqual(found[0][1][0].argv, ["pacman", "-Syu", "--noconfirm"])
        aur_argv = found[1][1][0].argv
        self.assertIn("uni.aur_review", aur_argv)
        self.assertNotIn("--noconfirm", aur_argv)

    def test_windows_managers(self):
        available = {"winget": backends.WingetBackend(), "msstore": backends.MsStoreBackend(),
                     "scoop": backends.ScoopBackend()}
        with mock.patch("shutil.which", return_value=None):
            found = update.sections(available, yes=True)
        self.assertEqual([s for s, _ in found], ["winget", "msstore", "scoop"])
        self.assertEqual(found[1][1][0].argv[:5], ["winget", "upgrade", "--all", "--source", "msstore"])
        self.assertIn("--all", found[0][1][0].argv)

    def test_one_failure_does_not_stop_the_rest(self):
        cfg = copy.deepcopy(config.DEFAULTS)
        cfg["safety"]["snapper"] = False
        ran = []
        with mock.patch.object(menu, "execute", side_effect=lambda steps, *a, **k: ran.append(steps) or len(ran) == 1), \
                mock.patch.object(menu, "record"), mock.patch("builtins.print"):
            rc = menu.run_update([("a", [Step(["x"])]), ("b", [Step(["y"])])], cfg)
        self.assertEqual((len(ran), rc), (2, 1))


class ExitCodeTests(unittest.TestCase):
    def test_winget_nothing_to_do_is_success(self):
        step = backends.WingetBackend().install([Candidate("winget", "7zip.7zip")], True)[0]
        self.assertEqual(step.result(0x8A15002B), 0)
        self.assertEqual(step.result(0x8A15002B - (1 << 32)), 0)
        self.assertEqual(step.result(1), 1)


class QueueTests(Tmp):
    def test_compose_merges_into_one_command_removals_first(self):
        actions = [queue.Action("install", "pacman", "a"), queue.Action("remove", "pacman", "z"),
                   queue.Action("install", "pacman", "b")]
        steps = queue.compose(actions, {"pacman": backends.PacmanBackend()})
        self.assertEqual([s.argv for s in steps],
                         [["pacman", "-R", "--noconfirm", "z"], ["pacman", "-S", "--noconfirm", "a", "b"]])

    def test_later_action_replaces_earlier(self):
        merged = queue.merge([queue.Action("install", "pacman", "a"), queue.Action("remove", "pacman", "a")])
        self.assertEqual([a.op for a in merged], ["remove"])

    def test_unavailable_source_is_refused(self):
        with self.assertRaises(ValueError):
            queue.compose([queue.Action("install", "snap", "a")], {})

    def test_round_trip(self):
        q = queue.Queue(self.dir / "q.json")
        q.add(queue.Action("install", "flatpak", "org.a.B", "flathub"))
        self.assertEqual(q.load()[0].remote, "flathub")
        q.clear()
        self.assertEqual(q.load(), [])


def table(header, widths, rows):
    def line(cells):
        return "".join(c.ljust(w) for c, w in zip(cells, widths)).rstrip()

    return "\n".join([line(header), "-" * sum(widths), *map(line, rows)]) + "\n"


LIST = table(["Name", "Id", "Version", "Available", "Source"], [34, 42, 12, 12, 8], [
    ["7-Zip 24.08 (x64)", "ARP\\Machine\\X64\\7-Zip", "24.08", "", ""],
    ["Git", "Git.Git", "2.47.0", "2.48.0", "winget"],
    ["Microsoft Visual C++ 2015 Redist", "ARP\\Machine\\X86\\{abc}", "14.0", "", ""],
    ["Foo Editor", "ARP\\User\\X64\\Foo", "1.0", "", ""],
    ["Nothing Like It", "ARP\\User\\X64\\Nothing", "1.0", "", ""],
]) + "1 upgrades available.\n"
SEARCH = {
    "7-Zip": [["7-Zip", "7zip.7zip", "24.09"], ["7-Zip ZS", "mcmilk.7zip-zstd", "24.0"]],
    "Foo Editor": [["Foo Editor", "A.Foo", "1"], ["Foo Editor", "B.Foo", "1"]],
}


def fake_run(argv, timeout=60):
    if argv[1] == "list":
        return 0, "   - \r   \\ \r" + LIST
    rows = SEARCH.get(argv[argv.index("--name") + 1])
    return (0, table(["Name", "Id", "Version"], [20, 24, 8], rows)) if rows else (1, "No package found\n")


class MigrationTests(Tmp):
    def test_available_column_is_not_part_of_the_version(self):
        rows = {r["Id"]: r for r in backends._parse_winget_table(LIST)}
        self.assertEqual((rows["Git.Git"]["Version"], rows["Git.Git"]["Source"]), ("2.47.0", "winget"))
        self.assertEqual(len(rows), 5)

    def test_translated_headers_are_read_by_position(self):
        text = table(["Nombre", "Id", "Versión", "Origen"], [20, 20, 10, 8], [["Git", "Git.Git", "2.4", "winget"]])
        text = text.replace("Id ", "ID ")
        self.assertEqual(backends._parse_winget_table(text)[0]["Source"], "winget")

    def test_classification(self):
        items = {i.name: i for i in migrate.scan(run=fake_run)}
        self.assertEqual((items["7-Zip 24.08 (x64)"].status, items["7-Zip 24.08 (x64)"].package),
                         ("match", "7zip.7zip"))
        self.assertEqual(items["Git"].status, "managed")
        self.assertEqual(items["Microsoft Visual C++ 2015 Redist"].status, "system")
        self.assertEqual(items["Foo Editor"].status, "ambiguous")
        self.assertEqual(items["Nothing Like It"].status, "unmatched")

    def test_fallback_matches_are_never_preselected(self):
        class Choco:
            def query(self, name):
                return [name] if name == "nothing-like-it" else []

        items = {i.name: i for i in migrate.scan(run=fake_run, others={"choco": Choco()})}
        self.assertEqual((items["Nothing Like It"].status, items["Nothing Like It"].provider), ("review", "choco"))
        self.assertNotIn("nothing-like-it", [i.package for i in migrate.select(list(items.values()), True)])

    def test_windows_components_are_system(self):
        for name in ("IIS 10.0 Express", "vs_CoreEditorFonts", "Microsoft SQL Server 2025 LocalDB",
                     "Microsoft Visual Studio Installer", "Mozilla Maintenance Service"):
            self.assertTrue(migrate._SYSTEM.search(name), name)
        for name in ("Microsoft Visual Studio Code", "Mozilla Firefox (x64 en-US)", "VS Code"):
            self.assertFalse(migrate._SYSTEM.search(name), name)

    def test_language_editions(self):
        ids = ["Mozilla.Firefox", "Mozilla.Firefox.de", "Mozilla.Firefox.en-GB"]
        self.assertEqual(migrate._by_locale("Mozilla Firefox (x64 en-US)", ids), ["Mozilla.Firefox"])
        self.assertEqual(migrate._by_locale("Mozilla Firefox (x64 en-GB)", ids), ["Mozilla.Firefox.en-GB"])
        self.assertEqual(migrate._by_locale("Foo", ["A.Foo", "B.Foo"]), ["A.Foo", "B.Foo"])

    def test_only_exact_matches_are_selected(self):
        items = migrate.scan(run=fake_run)
        self.assertEqual([i.package for i in migrate.select(items)], ["7zip.7zip"])
        self.assertEqual(len(migrate.select(items, reinstall_managed=True)), 2)

    def test_nothing_is_uninstalled(self):
        for item in migrate.select(migrate.scan(run=fake_run), True):
            self.assertIn("install", migrate.step_for(item).argv)
            self.assertNotIn("uninstall", migrate.step_for(item).argv)

    def test_export_import_and_hostile_ids(self):
        path = self.dir / "plan.json"
        migrate.export(migrate.scan(run=fake_run), path)
        self.assertEqual(len(migrate.load(path)), 5)
        data = json.loads(path.read_text())
        data["items"][0].update(package="x & calc.exe", provider="scoop")
        path.write_text(json.dumps(data))
        with self.assertRaises(ValueError):
            migrate.load(path)


class Keys:
    def __init__(self, *keys):
        self.keys, self.frames = list(keys), []

    def draw(self, d):
        self.frames.append(term.render(d, 100, 30))

    def key(self):
        return self.keys.pop(0)

    def suspend(self):
        pass

    def resume(self):
        pass


class MenuTests(Tmp):
    def test_render_fills_the_screen_exactly(self):
        d = term.Dialog("T", [term.Item(str(n), "x" * 200, n % 2 == 0) for n in range(50)], ["words " * 80])
        for cols, rows in ((40, 12), (80, 24), (200, 60)):
            d.cursor = 49
            screen = term.render(d, cols, rows)
            self.assertEqual(len(screen), rows)
            self.assertTrue(all(len(term.ANSI.sub("", line)) == cols for line in screen), (cols, rows))
            self.assertIn("[ ]", term.ANSI.sub("", "".join(screen)))  # the cursor row is visible

    def test_keys(self):
        d = term.Dialog("T", [term.Item("a", "A", False), term.Item("b", "B")])
        self.assertEqual(term.handle(d, "space"), ("toggle", "a"))
        term.handle(d, "down")
        self.assertEqual(term.handle(d, "enter"), ("select", "b"))
        term.handle(d, "tab")
        term.handle(d, "tab")
        self.assertEqual(term.handle(d, "enter"), ("back", "b"))

    def test_unticking_a_source_writes_the_config(self):
        screen = Keys("space", "esc")
        with mock.patch.object(sources_setup, "installed", return_value=True), \
                mock.patch.object(sources_setup, "toggles", return_value=("flatpak",)):
            menu.Menu(screen, self.cfg_path).page_sources()
        self.assertFalse(config.load(self.cfg_path)["sources"]["flatpak"]["enabled"])

    def test_priority_moves_up(self):
        screen = Keys("down", "enter", "esc")
        menu.Menu(screen, self.cfg_path).page_priority()
        sources = config.load(self.cfg_path)["sources"]
        self.assertEqual((sources["msstore"]["priority"], sources["native"]["priority"]), (1, 2))

    def test_declining_enable_changes_nothing(self):
        before = self.cfg_path.read_text()
        setup = sources_setup.Setup("snap", [Step(["true"])])
        with mock.patch.object(sources_setup, "recipe", return_value=setup):
            menu.Menu(Keys("enter"), self.cfg_path).enable("snap")  # "No" is focused by default
        self.assertEqual(before, self.cfg_path.read_text())


if __name__ == "__main__":
    unittest.main()
