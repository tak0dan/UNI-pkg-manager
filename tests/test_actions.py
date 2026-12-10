"""The root helper's refusals, command planning, and the icon finder."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from uni.engine import actions                 # noqa: E402
from uni.engine import icons                   # noqa: E402
from uni.engine import helper as H    # noqa: E402

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 64
C = actions.Change


def req(**kw):
    return json.dumps(kw)


class Helper(unittest.TestCase):
    def test_batch_in_order_with_absolute_tools(self):
        out = H.commands(req(install=["a"], remove=["z"], upgrade=True, snap_install=["s", "t"]))
        self.assertEqual([c[:2] for c in out], [["/usr/bin/pacman", "-Rns"], ["/usr/bin/pacman", "-Syu"],
                                                ["/usr/bin/pacman", "-S"], ["/usr/bin/snap", "install"],
                                                ["/usr/bin/snap", "install"]])
        self.assertEqual(out[2][-2:], ["--", "a"])

    def test_refuses_anything_that_is_not_a_package_name(self):
        for bad in ("-U", "--root=/tmp", "/tmp/evil.pkg.tar.zst", "./evil", "http://x/y.pkg.tar.zst", "a b", "a;b",
                    "", "a\n", "x" * 200, "$(id)", "repo/name", "file:evil", 5, None):
            for key in H.LISTS:
                with self.assertRaises(ValueError, msg=(key, bad)):
                    H.commands(req(**{key: ["good", bad]}))

    def test_refuses_unknown_shapes(self):
        for text in ("[]", "{}", "not json", req(run=["id"]), req(upgrade="yes"), req(install="abc"),
                     req(install=["a"] * 301)):
            with self.assertRaises(ValueError, msg=text):
                H.commands(text)

    def test_nothing_runs_when_one_name_is_bad(self):
        with mock.patch.object(H.subprocess, "run") as run, mock.patch("sys.stderr"):
            self.assertEqual(H.main([req(remove=["fine"], install=["-bad"])]), 2)
        run.assert_not_called()

    def test_stops_at_the_first_failure(self):
        with mock.patch.object(H.subprocess, "run", return_value=mock.Mock(returncode=1)) as run, mock.patch("builtins.print"):
            self.assertEqual(H.main([req(remove=["a"], install=["b"])]), 1)
        self.assertEqual(run.call_count, 1)


class Planning(unittest.TestCase):
    CHANGES = [C("pacman", "htop", "htop"), C("pacman", "nano", "nano", True), C("aur", "netflix", "Netflix"),
               C("aur", "gone", "gone", True), C("flatpak", "com.spotify.Client", "Spotify"), C("snap", "hello", "hello")]

    def test_one_privileged_call_for_everything_that_needs_root(self):
        with mock.patch.object(actions, "helper_ready", return_value=True):
            steps = actions.plan(self.CHANGES, remember=True, helper="paru")
        root = [s for s in steps if s.argv[:2] == ["pkexec", actions.HELPER]]
        self.assertEqual(len(root), 1)
        sent = json.loads(root[0].argv[2])
        self.assertEqual(sent, {"remove": ["nano", "gone"], "install": ["htop"], "snap_install": ["hello"]})
        self.assertEqual(len(H.commands(root[0].argv[2])), 3, "the helper accepts what the planner sends")
        self.assertEqual([s.argv[0] for s in steps], ["pkexec", actions.python(), "flatpak"])

    def test_every_change_is_accounted_for_exactly_once(self):
        for remember in (True, False):
            with mock.patch.object(actions, "helper_ready", return_value=remember):
                done = [c for s in actions.plan(self.CHANGES, remember, "yay") for c in s.changes]
            self.assertEqual(sorted(c.key for c in done), sorted(c.key for c in self.CHANGES))

    def test_commands_are_started_directly_not_through_a_shell(self):
        for s in actions.plan(self.CHANGES, False, "paru") + actions.update_plan(False, "paru"):
            self.assertNotIn(s.argv[0], ("bash", "sh"))

    def test_aur_without_helper_is_refused(self):
        with self.assertRaises(ValueError):
            actions.plan([C("aur", "x", "x")], helper="")

    def test_later_change_wins(self):
        steps = actions.plan([C("pacman", "a", "a"), C("pacman", "a", "a", True)], False, "paru")
        self.assertEqual(len(steps), 1)
        self.assertIn("-Rns", steps[0].argv)

    def test_update_without_remembering_uses_plain_pkexec(self):
        self.assertEqual(actions.update_plan(False, "")[0].argv, ["pkexec", "pacman", "-Syu", "--noconfirm"])

    def test_aur_install_requires_visible_review_without_auto_answers(self):
        step = next(s for s in actions.plan([C("aur", "fake-safe", "fake-safe")], helper="paru")
                    if "uni.aur_review" in s.argv)
        self.assertIn("uni.aur_review", step.argv)
        self.assertNotIn("--noconfirm", step.argv)
        self.assertNotIn("--skipreview", step.argv)

    def test_aur_updates_require_visible_review_without_auto_answers(self):
        with mock.patch("shutil.which", return_value=None):
            steps = actions.update_plan(False, "paru")
        step = next(s for s in steps if "uni.aur_review" in s.argv)
        self.assertIn("uni.aur_review", step.argv)
        self.assertNotIn("--noconfirm", step.argv)


class Icons(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.dir = d.name
        patch = mock.patch.multiple(icons, CACHE=os.path.join(d.name, "c"), MISSES=os.path.join(d.name, "c", "m.json"))
        patch.start()
        self.addCleanup(patch.stop)

    def test_picks_the_applications_icon(self):
        members = ["usr/share/icons/hicolor/48x48/apps/foo.png", "usr/share/icons/hicolor/128x128/apps/foo.png",
                   "usr/share/icons/hicolor/128x128/actions/open.png", "opt/foo/screenshot.png", "opt/foo/foo-banner.png"]
        self.assertEqual(icons.pick_member(members, ["foo"]), members[1])
        self.assertEqual(icons.pick_member(["a/b/c/icon.png", "a/icon.png", "a/readme.md"], ["foo"]), "a/icon.png")
        self.assertEqual(icons.pick_member(["x/random.png"], ["foo"]), "")

    def test_package_cache_does_not_confuse_similar_names(self):
        for name in ("discord-1.0-1-x86_64.pkg.tar.zst", "discord-ptb-2.0-1-x86_64.pkg.tar.zst", "discord-1.0-1-x86_64.pkg.tar.zst.sig"):
            open(os.path.join(self.dir, name), "w").close()
        with mock.patch.object(icons, "PACKAGE_CACHES", [self.dir]):
            self.assertTrue(icons.cached_package("discord").endswith("/discord-1.0-1-x86_64.pkg.tar.zst"))

    def test_only_real_images_are_kept(self):
        self.assertEqual(icons.sniff(PNG), "png")
        self.assertEqual(icons.sniff(b'<?xml version="1.0"?><svg/>'), "svg")
        self.assertEqual(icons._store("k", b"#!/bin/sh\necho hi\n"), "")

    def test_srcinfo_sources(self):
        info = "\tsource = foo.png::https://x/y.png?v=2\n\tsource = app.desktop\n\tsource_x86_64 = https://x/a-1.tar.gz\n"
        self.assertEqual(icons.parse_sources(info), [("foo.png", "https://x/y.png?v=2"), ("app.desktop", ""),
                                                     ("a-1.tar.gz", "https://x/a-1.tar.gz")])

    def test_bad_names_and_other_sources_are_ignored(self):
        for source, name in (("pacman", "-Syu"), ("aur", "../x"), ("flatpak", "x")):
            self.assertEqual(icons.resolve(source, name), "")

    @unittest.skipUnless(shutil.which("bsdtar"), "needs bsdtar")
    def test_reads_one_member_from_an_archive_with_odd_names(self):
        tree = os.path.join(self.dir, "pkg", "usr", "share", "pixmaps")
        os.makedirs(tree)
        with open(os.path.join(tree, "we[i]rd.png"), "wb") as f:
            f.write(PNG)
        archive = os.path.join(self.dir, "a.tar.gz")
        subprocess.run(["bsdtar", "-czf", archive, "-C", os.path.join(self.dir, "pkg"), "usr"], check=True)
        path = icons.from_archive(archive, ["we[i]rd"], "key")
        with open(path, "rb") as f:
            self.assertEqual(f.read(), PNG)


if __name__ == "__main__":
    unittest.main()
