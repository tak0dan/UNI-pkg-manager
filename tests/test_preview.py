import unittest
from unittest import mock

from uni import backends
from uni.engine import preview


def answers(table):
    """backends.run answered from memory; an unlisted command fails."""
    asked = []

    def run(argv, *a, **k):
        asked.append(argv)
        for prefix, reply in table:
            if argv[:len(prefix)] == prefix:
                return reply
        return 1, ""
    return mock.patch.object(backends, "run", run), asked


class PreviewTests(unittest.TestCase):
    def test_pacman_lists_dependencies_and_size(self):
        patch, asked = answers([(["pacman", "-S"], (0, "libx 2-1 100\nfoo 1.1-1 50\n")),
                                (["pacman", "-Q"], (1, "foo 1.0-1\n"))])
        with patch:
            s = preview.summarize("install", [("pacman", "foo")])
        self.assertEqual([(c.action, c.name) for c in s.changes], [("install", "libx"), ("upgrade", "foo")])
        self.assertEqual((s.download, s.incomplete), (150, []))
        self.assertIn("--print", asked[0])
        self.assertEqual(asked[0][-2:], ["--", "foo"])

    def test_pacman_remove_cascade(self):
        patch, asked = answers([(["pacman", "-Rs"], (0, "foo 1.0-1 0\ndep 3-1 0\n")), (["pacman", "-Q"], (0, ""))])
        with patch:
            s = preview.summarize("remove", [("pacman", "foo")], frozenset({"cascade"}))
        self.assertEqual([c.action for c in s.changes], ["remove", "remove"])
        self.assertEqual(s.download, 0)
        self.assertEqual(asked[0][1], "-Rs")

    def test_failed_query_is_marked_incomplete(self):
        patch, _ = answers([])
        with patch:
            s = preview.summarize("install", [("pacman", "foo")], versions={("pacman", "foo"): "2"})
        self.assertEqual((s.incomplete, s.download, s.changes[0].new), (["pacman"], None, "2"))
        self.assertTrue(any("could not ask" in line for line in s.render()))

    def test_unsupported_source_never_claims_completeness(self):
        s = preview.summarize("install", [("flatpak", "org.x.App")])
        self.assertEqual((s.incomplete, s.download), (["flatpak"], None))

    def test_apt_simulation_and_uris(self):
        sim = ("Inst libq (2.0 Debian:12 [amd64])\nInst foo [1.0] (1.1 Debian:12 [amd64])\n"
               "Remv old [0.1]\nConf foo (1.1 Debian:12 [amd64])\n")
        uris = "'http://x/libq_2.0_amd64.deb' libq_2.0_amd64.deb 10 SHA256:a\n" \
               "'http://x/foo_1.1_amd64.deb' foo_1.1_amd64.deb 32 SHA256:b\n"
        patch, asked = answers([(["apt-get", "-s"], (0, sim)), (["apt-get", "-qq"], (0, uris))])
        with patch:
            s = preview.summarize("install", [("apt", "foo")])
        self.assertEqual([(c.action, c.name, c.size) for c in s.changes],
                         [("install", "libq", 10), ("upgrade", "foo", 32), ("remove", "old", None)])
        self.assertEqual(s.download, 42)
        self.assertTrue(all(a[-2:] == ["--", "foo"] for a in asked))

    def test_xbps(self):
        out = "foo-1.1_1 update x86_64 repo 900 300\nbar-2_1 install x86_64 repo 100 50\n"
        patch, _ = answers([(["xbps-install", "-n"], (0, out))])
        with patch:
            s = preview.summarize("install", [("xbps", "foo")])
        self.assertEqual([(c.action, c.name, c.new) for c in s.changes],
                         [("upgrade", "foo", "1.1_1"), ("install", "bar", "2_1")])
        self.assertEqual(s.download, 350)

    def test_option_like_names_refused_before_any_query(self):
        patch, asked = answers([])
        with patch:
            for name in ("-Syu", "--root=/x", "a b", "a\x1b[2J", ""):
                with self.assertRaises(ValueError):
                    preview.summarize("install", [("pacman", name)])
        self.assertEqual(asked, [])

    def test_render_strips_control_characters(self):
        s = preview.summarize("install", [("snap", "x")], versions={("snap", "x"): "1\x1b[31m\n2"})
        self.assertNotIn("\x1b", "".join(s.render()))
        self.assertNotIn("\n", "".join(s.render()))
