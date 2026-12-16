"""The Store probe, the double check after each step and the undo script, in pretend machines.
Nothing on this machine is asked or changed."""
import asyncio
import copy
import json
import shlex
import shutil
import subprocess
import unittest
from pathlib import Path
from unittest import mock

from uni import backends, bootstrap, checked, config, menu, msstore, sources_setup, transaction
from uni.backends import Step

CFG = copy.deepcopy(config.DEFAULTS)
CFG["safety"]["snapper"] = False


class Machine:
    """Answers the questions checked.py asks and obeys the commands the steps run."""

    def __init__(self, installed=(), liars=(), registry=None, services=()):
        self.installed, self.liars = set(installed), set(liars)
        self.registry, self.services = dict(registry or {}), set(services)
        self.remotes, self.ran = set(), []

    def query(self, argv, timeout=60):
        if argv[0] == "pacman":
            op, name = argv[1], argv[2]
            if op == "-Q":
                return (0 if name in self.installed else 1), ""
            return (0 if op == "-Si" else 1), ""
        if argv[:2] == ["flatpak", "remotes"]:
            return 0, "".join(r + "\n" for r in self.remotes)
        if argv[0] == "systemctl":
            return (0 if argv[-1] in self.services else 1), ""
        if argv[:2] == ["reg", "query"]:
            value = self.registry.get((argv[2], argv[4]))
            return (1, "") if value is None else (0, f"    {argv[4]}    {value[0]}    {value[1]}\n")
        return 127, ""

    def run(self, argv, **kw):
        argv = [a for a in argv if a != "sudo"]
        self.ran.append(argv)
        names = [a for a in argv[2:] if not a.startswith("-")]
        code = 0
        if argv[0] == "pacman" and argv[1] == "-S":
            self.installed.update(n for n in names if n not in self.liars)     # a liar "succeeds" and is not there
        elif argv[0] == "pacman" and argv[1].startswith("-R"):
            code = 0 if set(names) <= self.installed else 1
            self.installed -= set(names)
        elif argv[:2] == ["flatpak", "remote-add"]:
            self.remotes.add(argv[-2])
        elif argv[:2] == ["flatpak", "remote-delete"]:
            self.remotes.discard(argv[-1])
        elif argv[0] == "systemctl":
            if argv[1] == "enable":
                self.services.add(argv[-1])
            else:
                self.services.discard(argv[-1])
        return subprocess.CompletedProcess(argv, code)


class Case(unittest.TestCase):
    def setUp(self):
        patches = [mock.patch("sys.platform", "linux"), mock.patch.object(checked, "windows", return_value=False),
                   mock.patch.object(transaction, "is_root", return_value=False)]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def machine(self, **kw):
        m = Machine(**kw)
        for p in (mock.patch.object(checked, "query", m.query), mock.patch.object(transaction.subprocess, "run", m.run)):
            p.start()
            self.addCleanup(p.stop)
        return m

    def go(self, steps, **kw):
        said = []
        run = checked.Run()
        rc = transaction.execute(steps, CFG, False, "test", echo=said.append, run=run, **kw)
        return rc, run, said + run.summary(rc)

    def undo(self, machine, run):
        for line in run.path.read_text().splitlines():
            if line and not line.startswith(("#", ":")):
                machine.run(shlex.split(line))


class DoubleCheck(Case):
    def test_a_step_that_only_claims_success_stops_the_run_and_can_be_undone(self):
        m = self.machine(installed={"old"}, liars={"ghost"})
        steps = [Step(["pacman", "-S", "new", "old"], True), Step(["pacman", "-S", "ghost"], True),
                 Step(["pacman", "-S", "never"], True)]
        rc, run, said = self.go(steps)
        self.assertEqual(rc, 1)
        self.assertNotIn("never", " ".join(sum(m.ran, [])))
        self.assertIn("expected that pacman package ghost is installed", "\n".join(said))
        self.assertFalse(any(line.startswith("complete") for line in said))
        script = run.path.read_text()
        self.assertIn("sudo pacman -R --noconfirm new", script)          # observed absent before
        self.assertNotIn("noconfirm old", script)                        # was there before
        self.assertLess(script.index("ghost"), script.index("noconfirm new"))     # newest first
        self.undo(m, run)
        self.assertEqual(m.installed, {"old"})

    def test_complete_only_when_checked(self):
        m = self.machine()
        rc, run, said = self.go([Step(["flatpak", "remote-add", "--if-not-exists", "flathub", "u"], True),
                                 Step(["systemctl", "enable", "--now", "x.socket"], True)])
        self.assertEqual((rc, said[0]), (0, "complete: every step was checked"))
        self.undo(m, run)
        self.assertEqual((m.remotes, m.services), (set(), set()))
        rc, run, said = self.go([Step(["make", "install"])])
        self.assertIn("not verified: make install", said[0])
        self.assertIn("# no automatic undo", run.path.read_text())

    def test_removal_is_undone_by_installing_again(self):
        m = self.machine(installed={"a"})
        rc, run, _ = self.go([Step(["pacman", "-R", "a"], True)])
        self.assertEqual((rc, m.installed), (0, set()))
        self.undo(m, run)
        self.assertEqual(m.installed, {"a"})

    def test_unanswerable_question_never_removes(self):
        self.machine()
        with mock.patch.object(checked, "query", return_value=(127, "")):
            rc, run, said = self.go([Step(["pacman", "-S", "a"], True)])
        self.assertEqual(rc, 0)
        self.assertNotIn("pacman -R", run.path.read_text())
        self.assertIn("not verified", said[0])

    def test_optional_and_required_skips(self):
        self.machine(liars={"extra"})
        rc, _, said = self.go([Step(["pacman", "-S", "extra"], True, label="extra", optional=True),
                               Step(["pacman", "-S", "a"], True)])
        self.assertEqual(rc, 0)
        self.assertIn("partial: extra skipped", said)

    def test_opt_in_is_never_implied(self):
        m = self.machine()
        risky = Step(["pacman", "-S", "a"], True, label="risky", opt_in="weakens things")
        rc, _, said = self.go([risky, Step(["pacman", "-S", "b"], True)], ask=lambda warning: False)
        self.assertEqual((rc, m.ran), (checked.SKIPPED, []))
        self.assertIn("partial: risky skipped", said)
        with mock.patch("sys.stdin.isatty", return_value=False):
            self.assertFalse(transaction.confirm_risk("x", echo=lambda _: None))
        rc, _, _ = self.go([risky], ask=lambda warning: True)
        self.assertEqual((rc, m.installed), (0, {"a"}))

    def test_front_end_runner_checks_too(self):
        self.machine(liars={"ghost"})
        said = []

        async def stream(argv, emit):
            return 0
        with mock.patch.object(transaction, "_stream", stream):
            rc = asyncio.run(transaction.arun([Step(["pacman", "-S", "ghost"])], CFG, "x", said.append, lambda a: 0))
        self.assertEqual(rc, 1)
        self.assertIn("check failed", "\n".join(said))

    def test_wrapper_command_for_the_window(self):
        m = self.machine(liars={"ghost"})
        script = Path(config.state_dir()) / "undo-window.sh"
        with mock.patch("builtins.print"):
            self.assertEqual(checked.main(["--undo", str(script), "--", "pacman", "-S", "a"]), 0)
            self.assertEqual(checked.main(["--undo", str(script), "--", "pacman", "-S", "ghost"]), 1)
        text = script.read_text()
        self.assertIn("pacman -R --noconfirm a", text)
        self.assertEqual(text.count(checked.MARK), 2)
        self.assertEqual(m.installed, {"a"})
        if shutil.which("sh"):
            self.assertEqual(subprocess.Popen(["sh", "-n", str(script)]).wait(), 0)


class Fallback(Case):
    def setUp(self):
        super().setUp()
        self.machine()
        self.tried = []

    def chain(self, outputs):
        def watched(argv):
            self.tried.append(argv[0])
            return outputs.get(argv[0], (1, ""))
        names = ("a", "b", "c", "d", "e", "f")
        step = Step(["a"], fallback=[Step([n]) for n in names[1:]])
        with mock.patch.object(transaction, "_watched", watched):
            return self.go([step, step])

    def test_bounded_and_failed_providers_are_not_tried_again(self):
        rc, _, _ = self.chain({})
        self.assertNotEqual(rc, 0)
        self.assertEqual(self.tried, ["a", "b", "c", "d"])

    def test_nothing_after_an_integrity_failure(self):
        _, run, said = self.chain({"a": (1, "error: installer hash does not match")})
        self.assertEqual(self.tried, ["a"])
        self.assertTrue(run.integrity)


class Observed(Case):
    def test_registry_undo_comes_from_the_value_read(self):
        key, name = r"HKLM\X", "V"
        add = ["reg", "add", key, "/v", name, "/t", "REG_DWORD", "/d", "1", "/f"]
        for before, want in ((None, "reg delete"), (("REG_DWORD", "0x0"), "/d 0x0 /f")):
            m = self.machine(registry={} if before is None else {(key, name): before})
            run = checked.Run()
            ticket = run.before(add)
            self.assertIn(want, run.path.read_text())
            self.assertIn("expected that registry value", run.after(ticket))
            m.registry[(key, name)] = ("REG_DWORD", "0x1")
            self.assertEqual(run.after(ticket), "")

    def test_migration_over_an_existing_program_is_never_removed(self):
        self.machine()
        effect = checked.effects(["winget", "install", "--id", "A.B", "--force"])[0]
        self.assertIsInstance(effect.inverse(False), str)

    def test_commands_are_understood_through_their_wrappers(self):
        for argv, expected in (
                (["pkexec", "apt-get", "install", "-y", "x=1"], ["apt package x is installed"]),
                (["wsl", "-u", "root", "-e", "flatpak", "install", "-y", "flathub", "o.A"], ["flatpak package o.A is installed"]),
                (["winget", "uninstall", "--id", "A.B", "--exact"], ["winget package A.B is removed"]),
                (["python3", "-m", "uni.aur_review", "install", "p"], ["pacman package p is installed"]),
                (["npm", "install", "--global", "--prefix", "/p", "n"], ["npm package n is installed"]),
                (["pnpm", "remove", "--global", "--global-dir", "/g", "n"], ["pnpm package n is removed"]),
                (["python3", "-m", "uni.langpkg", "install", "p"], ["pip package p is installed"]),
                (["pacman", "-Syu"], []), (["pacman", "-Sw", "x"], []), (["apt", "install", "./x.deb"], []),
                (["pacman", "-S", "--overwrite", "/usr/*", "x"], ["pacman package x is installed"]),
                (["dnf", "install", "--downloadonly", "x"], []), (["pacman", "-Ss", "x"], [])):
            self.assertEqual([e.expected for e in checked.effects(argv)], expected, argv)
        with mock.patch("uni.engine.helper.system", return_value=("pacman", False)):
            payload = json.dumps({"install": ["a"], "remove": ["b"]})
            self.assertEqual(len(checked.effects(["pkexec", "/usr/lib/uni/sunstore-helper", payload])), 2)


class Winget:
    def __init__(self, on_path=True, store="Microsoft.WindowsStore", sources="winget\nmsstore\n", search=(0, "found")):
        self.on_path, self.store, self.sources, self.search = on_path, store, sources, search

    def which(self, name):
        return r"C:\winget.exe" if self.on_path and name == "winget" else None

    def run(self, argv, timeout=60):
        if argv[0] == "powershell":
            return 0, self.store if "WindowsStore" in argv[-1] else ""
        if argv[1:3] == ["source", "list"]:
            return 0, self.sources
        return self.search


class Probe(unittest.TestCase):
    def setUp(self):
        msstore.forget()
        p = mock.patch("sys.platform", "win32")
        p.start()
        self.addCleanup(p.stop)

    def test_each_cause(self):
        cases = {
            "ok": Winget(), "no-winget": Winget(on_path=False), "app-missing": Winget(store=""),
            "source-missing": Winget(sources="winget\n"),
            "pinning": Winget(search=(0x8A15005E, "0x8a15005e : The server certificate did not match")),
            "agreements": Winget(search=(1, "0x8a150046 : source agreements were not accepted")),
            "network": Winget(search=(1, "InternetOpenUrl() failed.\n0x80072ee7 : unknown error")),
            "error": Winget(search=(1, "something else")),
        }
        for code, fake in cases.items():
            status = msstore.detect_msstore(fake.which, fake.run)
            self.assertEqual(status.code, code, status)
            if code != "ok":
                self.assertTrue(status.reason and status.fix and status.evidence)

    def test_winget_found_through_app_installer_when_off_the_path(self):
        import os
        import tempfile
        folder = tempfile.mkdtemp()
        Path(folder, "winget.exe").touch()
        found = msstore.winget_path(lambda n: None, lambda argv, timeout=60: (0, folder + "\n"))
        self.assertEqual(found, os.path.join(folder, "winget.exe"))

    def test_availability_follows_the_probe(self):
        for code, want in (("ok", True), ("pinning", False)):
            with mock.patch.object(msstore, "detect_msstore", return_value=msstore.Status(code)), \
                    mock.patch.object(backends.detect, "os_platform", return_value="win32"):
                self.assertEqual(backends.MsStoreBackend().available(), want)

    def test_setup_pinning_is_opt_in_and_checked_on_the_registry(self):
        with mock.patch.object(sources_setup, "msstore_problem", return_value="pinning"):
            step = sources_setup.recipe("msstore", Winget().which).steps[0]
        self.assertTrue(step.opt_in)
        self.assertEqual(step.effective[:2], ["reg", "add"])
        with mock.patch.object(checked, "windows", return_value=True), \
                mock.patch.object(checked, "query", return_value=(1, "")):
            run = checked.Run()
            run.before(step.effective)
        self.assertEqual(run.path.suffix, ".ps1")
        self.assertIn("'delete'", run.path.read_text(encoding="utf-8-sig"))
        self.assertIn("-Verb RunAs", run.path.read_text(encoding="utf-8-sig"))

    def test_app_installer_is_registered_before_another_provider(self):
        step = bootstrap.recipe("winget", {"choco"}).steps[0]
        self.assertIn("RegisterByFamilyName", step.argv[-1])
        self.assertEqual(step.fallback[0].argv[0], "choco")
        self.assertEqual(step.expect, ("executable", "winget"))

class ReviewFindings(Case):
    """Ways the checks and the undo script were broken in review."""

    def test_a_held_apt_package_is_installed(self):
        with mock.patch.object(checked, "query", return_value=(0, "hold ok installed")):
            self.assertIs(checked.apt_has("x", []), True)
        with mock.patch.object(backends, "run", return_value=(0, "hold ok installed")):
            self.assertTrue(backends.AptBackend().installed("x"))
        with mock.patch.object(checked, "query", return_value=(0, "deinstall ok config-files")):
            self.assertIs(checked.apt_has("x", []), False)

    def test_an_undo_script_that_cannot_be_written_does_not_crash_the_run(self):
        m = self.machine()
        with mock.patch.object(checked.Run, "_write", side_effect=NotADirectoryError("state")):
            rc, run, said = self.go([Step(["pacman", "-S", "a"], True)])
        self.assertEqual((rc, m.installed), (0, {"a"}))
        self.assertIsNone(run.path)
        self.assertIn("no undo script: state", "\n".join(said))

    def test_what_cannot_be_asked_about_by_name_is_not_checked(self):
        for argv in (["dnf", "group", "install", "gnome"], ["dnf", "module", "install", "nodejs:18"],
                     ["zypper", "install", "-t", "pattern", "devel_basis"],
                     ["zypper", "install", "--type", "pattern", "devel_basis"],
                     ["flatpak", "install", "-y", "https://x/a.flatpakref"], ["snap", "install", "./x.snap"],
                     ["brew", "install", "./f.rb"], ["scoop", "install", "extras/vlc"]):
            self.assertEqual(checked.effects(argv), [], argv)
        self.assertTrue(checked.effects(["flatpak", "install", "flathub", "app/o.A/x86_64/stable"]))

    def test_enable_without_now_does_not_ask_for_a_running_unit(self):
        self.machine()
        with mock.patch.object(checked, "query", lambda argv, timeout=60: (0 if "is-enabled" in argv else 3, "")):
            effect = checked.effects(["systemctl", "enable", "foo"])[0]
            self.assertTrue(effect.done(effect.observe()))
        self.assertEqual(effect.inverse((False, False)), [["systemctl", "disable", "foo"]])

    def test_a_step_that_changed_nothing_leaves_no_live_undo(self):
        m = self.machine()
        with mock.patch.object(transaction.subprocess, "run", lambda argv, **kw: subprocess.CompletedProcess(argv, 1)):
            rc, run, _ = self.go([Step(["pacman", "-S", "a"], True)])
        self.assertEqual(rc, 1)
        self.assertNotIn("pacman -R", run.path.read_text())
        self.assertIn("changed nothing", run.path.read_text())

    def test_a_name_cannot_leave_its_comment(self):
        self.machine(installed={"x\ntouch PWNED"})
        run = checked.Run()
        run.before(["pacman", "-S", "x\ntouch PWNED"])
        self.assertFalse([l for l in run.path.read_text().splitlines() if l.startswith("touch")])

    def test_windows_quoting_of_the_undo_script(self):
        with mock.patch.object(checked, "windows", return_value=True):
            self.assertIn("O\u2019\u2019B", checked._render(["x", "O\u2019B"], False))
            line = checked._render(["reg", "add", "a b"], True)
        self.assertIn("'add','\"a b\"'", line)

    def test_flatpak_removal_is_undone_from_the_same_remote_and_scope(self):
        with mock.patch.object(checked, "query", return_value=(0, "fedora\n")):
            effect = checked.effects(["flatpak", "uninstall", "--user", "-y", "o.A"])[0]
            before = effect.observe()
        self.assertEqual(effect.inverse(before), [["flatpak", "install", "--user", "-y", "fedora", "o.A"]])
        self.assertIsInstance(effect.inverse(False), str)

    def test_chocolatey_2_has_no_local_only(self):
        def query(argv, timeout=60):
            return (1, "Invalid argument --local-only") if "--local-only" in argv else (0, "vlc|3.0\n")
        with mock.patch.object(checked, "query", query):
            self.assertIs(checked.choco_has("vlc", []), True)

    def test_a_bootstrap_step_run_alone_still_sees_a_bad_checksum(self):
        self.machine()
        run = checked.Run()
        with mock.patch.object(transaction, "_watched", return_value=(1, "checksum verification failed")):
            transaction.execute([Step(["a"])], CFG, False, "t", echo=lambda _: None, run=run, watch=True)
        self.assertTrue(run.integrity)


class ReviewStore(Probe):
    def recipe(self, code, evidence="why"):
        with mock.patch.object(msstore, "detect_msstore", return_value=msstore.Status(code, evidence)):
            return sources_setup.recipe("msstore", Winget().which)

    def test_an_outage_never_resets_the_sources(self):
        self.assertFalse(self.recipe("network").steps)
        self.assertTrue(self.recipe("network").manual)
        self.assertNotIn("reset", " ".join(" ".join(s.argv) for s in self.recipe("error").steps))

    def test_the_elevated_reset_uses_winget_s_own_path(self):
        with mock.patch.object(msstore, "winget_path", return_value=r"C:\apps\winget.exe"):
            step = self.recipe("source-missing").steps[0]
        self.assertIn(r"C:\apps\winget.exe", " ".join(step.argv))

    def test_not_enabled_while_the_store_still_fails(self):
        setup = sources_setup.Setup("msstore", [], [])
        for code, want in (("network", 1), ("ok", 0)):
            with mock.patch.object(msstore, "detect_msstore", return_value=msstore.Status(code)), \
                    mock.patch.object(menu.configfile, "set_source") as enable, \
                    mock.patch.object(menu, "record"), mock.patch("builtins.print"):
                self.assertEqual(menu.enable_source("msstore", setup, CFG), want)
                self.assertEqual(enable.called, want == 0)

    def test_a_bad_answer_is_kept_for_a_short_while(self):
        fake = Winget(search=(1, "0x80072ee7"))
        with mock.patch.object(msstore.shutil, "which", fake.which), mock.patch.object(msstore, "_run", fake.run):
            msstore.detect_msstore()
            msstore._memory.clear()                     # the next program
            with mock.patch.object(msstore, "_probe", side_effect=AssertionError("asked again")):
                self.assertEqual(msstore.detect_msstore().code, "network")

    def test_the_pinning_question_says_where_it_can_be_answered(self):
        said = []
        with mock.patch("sys.stdin.isatty", return_value=False):
            self.assertFalse(transaction.confirm_risk("x", echo=said.append))
        self.assertIn("uni enable msstore", msstore.WHY["pinning"][1])
        self.assertIn("in a terminal", said[-1])


if __name__ == "__main__":
    unittest.main()
