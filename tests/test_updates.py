import argparse
import contextlib
import io
import json
import os
import tempfile
import unittest
from datetime import date
from unittest import mock

from uni import backends, commands, config, control, menu, update
from uni.backends import BackendError, Step
from uni.engine import actions, helper, rules, updates, versions
from uni.engine.updates import Item
from tests.fakeworld import world
from tests.test_preview import answers

TODAY = date(2026, 6, 1)


class Home(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        env = {v: os.path.join(self.tmp.name, v) for v in ("XDG_CONFIG_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME")}
        patch = mock.patch.dict(os.environ, env)
        patch.start()
        self.addCleanup(patch.stop)


def offered(items, *ruleset, today=TODAY, once=frozenset()):
    kept, hidden = rules.apply(items, list(ruleset), today, once)
    return [i.name for i in kept], [why for _, why in hidden]


class RuleTests(Home):
    def test_hold_skip_pause_once(self):
        item = [Item("pacman", "foo", "1.0", "1.1")]
        self.assertEqual(offered(item, rules.Rule("pacman", "foo", "hold"))[0], [])
        self.assertEqual(offered(item, rules.Rule("pacman", "foo", "hold"), once={("pacman", "foo")})[0], ["foo"])
        self.assertEqual(offered(item, rules.Rule("apt", "foo", "hold"))[0], ["foo"])
        self.assertEqual(offered(item, rules.Rule("pacman", "foo", "skip", "1.1"))[0], [])
        self.assertEqual(offered(item, rules.Rule("pacman", "foo", "skip", "1.0.9"))[0], ["foo"])
        pause = rules.Rule("pacman", "foo", "pause", "2026-06-01")
        self.assertEqual(offered(item, pause, today=date(2026, 5, 31))[0], [])
        self.assertEqual(offered(item, pause)[0], ["foo"])

    def test_level_fails_closed(self):
        patch = rules.Rule("pacman", "foo", "level", "patch")
        for old, new, shown in [("1.2.3-1", "1.2.4-1", True), ("1.2.3", "1.3.0", False), ("1:1.2", "2:1.2", False),
                                ("r12.abc", "r13.def", False), ("1.2", "", False)]:
            self.assertEqual(bool(offered([Item("pacman", "foo", old, new)], patch)[0]), shown, (old, new))
        minor = rules.Rule("pacman", "foo", "level", "minor")
        self.assertTrue(offered([Item("pacman", "foo", "1.2", "1.9")], minor)[0])
        self.assertIn("cannot compare", offered([Item("pacman", "foo", "abc", "1")], minor)[1][0])

    def test_native_hold_is_hidden(self):
        self.assertIn("held by apt", offered([Item("apt", "x", "1", "2", ["native-hold"])])[1][0])

    def test_store_validate_and_corrupt(self):
        rules.add(rules.Rule("paru", "foo-git", "hold"))
        self.assertEqual(rules.load()[0].source, "aur")
        for bad in (rules.Rule("pacman", "-Syu", "hold"), rules.Rule("pacman", "a,b", "hold"),
                    rules.Rule("pacman", "a b", "hold"), rules.Rule("pacman", "a", "pause", "soon"),
                    rules.Rule("pacman", "a", "level", "major")):
            with self.assertRaises(rules.RulesError):
                rules.add(bad)
        self.assertEqual(rules.remove("aur", "foo-git"), 1)
        rules.path().write_text("{oops")
        with self.assertRaises(rules.RulesError):
            rules.load()
        with self.assertRaises(rules.RulesError):
            rules.add(rules.Rule("pacman", "foo", "hold"))
        self.assertEqual(rules.path().read_text(), "{oops")  # never overwritten
        found, notes, ok = updates.guard([("pacman", [Step(["pacman", "-Syu"], True)])], {})
        self.assertEqual((found, ok), ([], False))

    def test_newer_file_version_refused(self):
        rules.path().parent.mkdir(parents=True)
        rules.path().write_text(json.dumps({"format": "uni.rules", "version": 2, "rules": []}))
        with self.assertRaisesRegex(rules.RulesError, "newer"):
            rules.load()


class ListingTests(Home):
    def test_parsers(self):
        self.assertEqual([(i.name, i.old, i.new) for i in updates.parse_arrows("pacman", "foo 1:1-1 -> 1:2-1\n::x\n")],
                         [("foo", "1:1-1", "1:2-1")])
        self.assertIn("native-hold", updates.parse_arrows("pacman", "a 1 -> 2 [ignored]")[0].flags)
        self.assertIn("version-unknown", updates.parse_arrows("aur", "a-git 1 -> latest-commit")[0].flags)
        apt = "Listing...\nfoo/stable 2.0 amd64 [upgradable from: 1.0]\n"
        self.assertEqual([(i.name, i.old, i.new) for i in updates.parse_apt("apt", apt)], [("foo", "1.0", "2.0")])
        dnf = "\nbash.x86_64  5.2-3.fc40  updates\nObsoleting Packages\nx.noarch 1 repo\n"
        self.assertEqual(updates.parse_dnf(dnf), [("bash", "5.2-3.fc40")])
        zyp = "S | Repository | Name | Current Version | Available Version | Arch\n--+--\nv | oss | vim | 9.0 | 9.1 | x\n"
        self.assertEqual([(i.name, i.old, i.new) for i in updates.parse_zypper(zyp)], [("vim", "9.0", "9.1")])

    def test_failed_source_is_not_up_to_date_and_others_still_answer(self):
        ctx = world("pacman", ["pacman", "flatpak"])
        patch, _ = answers([(["pacman", "-Qu"], (1, "")),
                            (["flatpak", "remote-ls"], (1, ""))])
        with patch, mock.patch("shutil.which", return_value=None):
            reports = updates.check(ctx.backends, "pacman")
        self.assertEqual([(r.source, r.ok) for r in reports], [("pacman", True), ("flatpak", False)])
        self.assertIn("failed", reports[1].error)
        cached, when = updates.cached()
        self.assertEqual([r.ok for r in cached], [True, False])
        self.assertTrue(when)

    def test_updates_command(self):
        ctx = world("pacman", ["pacman"])
        rules.add(rules.Rule("pacman", "foo", "hold"))
        args = argparse.Namespace(command="updates", source=None, cached=False, json=True, events=False)
        out = io.StringIO()
        patch, _ = answers([(["pacman", "-Qu"], (0, "foo 1 -> 2\nbar 1 -> 2\n"))])
        with patch, mock.patch("shutil.which", return_value=None), contextlib.redirect_stdout(out):
            self.assertEqual(control.main(args, ctx.cfg, ctx), 0)
        data = json.loads(out.getvalue())
        self.assertEqual([i["name"] for i in data["offered"]], ["bar"])
        self.assertEqual(data["hidden"][0]["reason"], "held")


class GuardTests(Home):
    def guard(self, source, native_line, table=(), yes=True):
        ctx = world(source, [source])
        found = update.sections(ctx.backends, yes=yes, native=source)
        patch, _ = answers([*table])
        with patch, mock.patch("shutil.which", return_value=None):
            return updates.guard(found, ctx.backends, yes)

    def test_no_rules_changes_nothing_and_asks_nothing(self):
        found, notes, ok = self.guard("pacman", "")
        self.assertEqual((found[0][1][0].argv, notes, ok), (["pacman", "-Syu", "--noconfirm"], [], True))

    def test_pacman_and_dnf_exclude(self):
        rules.add(rules.Rule("pacman", "linux", "hold"))
        found, notes, ok = self.guard("pacman", "", [(["pacman", "-Qu"], (0, "linux 1 -> 2\n"))])
        self.assertEqual(found[0][1][0].argv[-2:], ["--ignore", "linux"])
        self.assertTrue(any("partial upgrade" in n for n in notes))
        rules.add(rules.Rule("dnf", "kernel", "hold"))
        found, _, _ = self.guard("dnf", "", [(["dnf", "-q", "check-update"], (0, ""))])
        self.assertIn("--exclude=kernel", found[0][1][0].argv)

    def test_apt_names_only_offered_and_never_none(self):
        rules.add(rules.Rule("apt", "held", "hold"))
        listing = "held/s 2 amd64 [upgradable from: 1]\nfree/s 3 amd64 [upgradable from: 2]\n"
        found, _, ok = self.guard("apt", "", [(["apt", "list"], (0, listing))])
        argv = found[0][1][-1].argv
        self.assertEqual(argv[:3], ["apt", "install", "--only-upgrade"])
        self.assertEqual(argv[argv.index("--") + 1:], ["free=3"])
        found, _, _ = self.guard("apt", "", [(["apt", "list"], (0, listing.splitlines()[0]))])
        self.assertEqual(found, [])

    def test_zypper_with_nothing_offered_runs_nothing(self):
        rules.add(rules.Rule("zypper", "vim", "hold"))
        found, _, ok = self.guard("zypper", "", [(["zypper"], (0, "v | o | vim | 1 | 2 | x\n"))])
        self.assertEqual((found, ok), ([], True))

    def test_cannot_ask_means_not_updated(self):
        rules.add(rules.Rule("apt", "held", "hold"))
        found, notes, ok = self.guard("apt", "", [])
        self.assertEqual((found, ok), ([], False))
        self.assertIn("rules hold", notes[0])

    def test_run_update_reports_failure_when_left_out(self):
        rules.add(rules.Rule("apt", "held", "hold"))
        ctx = world("apt", ["apt"])
        patch, _ = answers([])
        with patch, mock.patch.object(backends, "make_backends", return_value=ctx.backends), \
                mock.patch.object(menu, "execute") as run, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(menu.run_update(update.sections(ctx.backends, native="apt"), ctx.cfg), 1)
        run.assert_not_called()


class HelperHoldTests(unittest.TestCase):
    def test_hold_is_typed_and_limited(self):
        got = helper.commands('{"upgrade": true, "hold": ["linux", "nvidia"]}', ("pacman", False))
        self.assertEqual(got[0][-2:], ["--ignore", "linux,nvidia"])
        self.assertIn("--exclude=k", helper.commands('{"upgrade": true, "hold": ["k"]}', ("dnf", False))[0])
        for request, base in [('{"upgrade": true, "hold": ["--root=/"]}', "pacman"),
                              ('{"upgrade": true, "hold": ["a,b"]}', "pacman"),
                              ('{"upgrade": true, "hold": "a"}', "pacman"), ('{"hold": ["a"]}', "pacman"),
                              ('{"upgrade": true, "hold": ["a"]}', "apt")]:
            with self.assertRaises(ValueError):
                helper.commands(request, (base, False))


class VersionTests(unittest.TestCase):
    def setUp(self):
        self.ctx = world("pacman", ["pacman"], installed={"pacman": ["foo"]})

    def test_pacman_downgrade_from_cache_only(self):
        with tempfile.TemporaryDirectory() as folder:
            for name in ("foo-1.0-1-x86_64.pkg.tar.zst", "foo-1.0-1-x86_64.pkg.tar.zst.sig",
                         "foo-bar-9-1-any.pkg.tar.zst"):
                open(os.path.join(folder, name), "w").close()
            patch, _ = answers([(["pacman-conf"], (0, folder + "\n"))])
            pacman = backends.PacmanBackend()
            with patch:
                self.assertEqual(versions.available(pacman, "foo"), ["1.0-1"])
                argv = versions.install_version(pacman, "foo", "1.0-1")[0].argv
                self.assertTrue(argv[-1].endswith("foo-1.0-1-x86_64.pkg.tar.zst"))
                with self.assertRaisesRegex(BackendError, "not available"):
                    versions.install_version(pacman, "foo", "0.9-1")

    def test_refusals(self):
        with self.assertRaisesRegex(BackendError, "cannot install a chosen version"):
            versions.install_version(backends.XbpsBackend(), "foo", "1")
        for name, version in (("-Rns", "1"), ("foo", "--force"), ("foo", "1;rm")):
            with self.assertRaises(ValueError):
                versions.install_version(backends.AptBackend(), name, version)
        with self.assertRaisesRegex(BackendError, "not installed"):
            versions.reinstall(self.ctx.backends["pacman"], "absent")

    def test_reinstall_needs_a_yes(self):
        args = argparse.Namespace(command="reinstall", name="foo", source=None, yes=False, dry_run=False)
        with mock.patch("builtins.input", side_effect=EOFError), mock.patch.object(control, "execute") as run, \
                mock.patch.object(self.ctx.backends["pacman"], "installed", return_value=True), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(control.main(args, self.ctx.cfg, self.ctx), 4)
        run.assert_not_called()


class PendingSummaryTests(Home):
    def test_update_summary_lists_upgrades_and_failures(self):
        ctx = world("pacman", ["pacman", "flatpak"])
        rules.add(rules.Rule("pacman", "b", "hold"))
        patch, _ = answers([(["pacman", "-Qu"], (0, "a 1 -> 2\nb 1 -> 2\n"))])
        with patch, mock.patch("shutil.which", return_value=None):
            s = updates.pending(ctx.backends, ["pacman", "flatpak"])
        self.assertEqual([(c.action, c.name) for c in s.changes], [("upgrade", "a")])
        self.assertEqual((s.incomplete, s.download), (["pacman", "flatpak"], None))
        self.assertTrue(any("1 update(s) hidden" in n for n in s.notes))

    def test_apt_upgrade_summary_totals_the_download(self):
        ctx = world("apt", ["apt"])
        patch, _ = answers([(["apt", "list"], (0, "a/s 2 amd64 [upgradable from: 1]\n")),
                            (["apt-get", "-s"], (0, "Inst a [1] (2 x)\n")),
                            (["apt-get", "-qq"], (0, "'u' a_2_amd64.deb 5 SHA256:x\n"))])
        with patch:
            self.assertEqual(updates.pending(ctx.backends, ["apt"]).download, 5)
