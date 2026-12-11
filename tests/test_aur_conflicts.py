import io
import unittest
from unittest import mock

from uni import conflicts as r


class Result:
    def __init__(self, code, out):
        self.returncode, self.stdout = code, out


def fake(owners):
    def command(argv, **kw):
        if argv[:2] == ["pacman", "-Qlpq"]:
            return Result(0, b"usr/\nusr/share/x/file.fish\nusr/bin/tool\n")
        if argv[:2] == ["pacman", "-Qoq"]:
            who = owners.get(argv[-1])
            return Result(0 if who else 1, (who or "").encode())
        return Result(1, b"")
    return command


class Conflicts(unittest.TestCase):
    def find(self, owners):
        with mock.patch.object(r.os.path, "lexists", lambda p: p.endswith("file.fish")), \
             mock.patch.object(r.os.path, "isdir", lambda p: False):
            return r.find_conflicts(["a.pkg"], {"mine"}, fake(owners))

    def test_finds_file_owned_by_another_package(self):
        self.assertEqual(self.find({"/usr/share/x/file.fish": "pnpm"}), [{"path": "/usr/share/x/file.fish", "owner": "pnpm"}])

    def test_own_package_is_not_a_conflict(self):
        self.assertEqual(self.find({"/usr/share/x/file.fish": "mine"}), [])

    def test_parse_pacman_failure(self):
        text = ("error: failed to commit transaction (conflicting files)\n"
                "pnpm-shell-completion: /usr/share/fish/vendor_completions.d/pnpm.fish exists in filesystem (owned by pnpm)\n")
        self.assertEqual(r.parse_pacman_output(text), [{"path": "/usr/share/fish/vendor_completions.d/pnpm.fish",
                                                        "owner": "pnpm", "package": "pnpm-shell-completion"}])

    def test_options_and_plan(self):
        c = [{"path": "/usr/x", "owner": "pnpm"}]
        self.assertEqual([o["id"] for o in r.options(c)], ["overwrite", "remove", ""])
        self.assertEqual(r.plan(c, "overwrite")["pacman_args"], ["--overwrite", "/usr/x"])
        self.assertEqual(r.plan(c, "remove")["before"][0][-1], "pnpm")
        self.assertEqual(r.plan(c, ""), {"before": [], "pacman_args": []})

    def test_choices(self):
        c = [{"path": "/usr/x", "owner": "pnpm"}]
        with mock.patch("sys.stdout", io.StringIO()) as out:
            self.assertEqual(r.ask(c, io.StringIO("overwrite\n")), "overwrite")
            self.assertEqual(r.ask(c, io.StringIO("remove\n")), "remove")
            self.assertEqual(r.ask(c, io.StringIO("")), "")
            self.assertEqual(r.ask(c, io.StringIO("whatever\n")), "")
        self.assertIn(r.MARK, out.getvalue())


if __name__ == "__main__":
    unittest.main()


class Retry(unittest.TestCase):
    helper = "/usr/lib/uni/sunstore-helper"
    c = [{"path": "/usr/share/fish/vendor_completions.d/pnpm.fish", "owner": "pnpm"}]

    def test_helper_request_gets_overwrite(self):
        import json
        argv = ["pkexec", self.helper, json.dumps({"install": ["a"]})]
        out = r.retry_commands(argv, self.c, "overwrite", self.helper)
        self.assertEqual(json.loads(out[0][2]), {"install": ["a"], "overwrite": [self.c[0]["path"]]})

    def test_helper_remove_then_original(self):
        import json
        argv = ["pkexec", self.helper, json.dumps({"install": ["a"]})]
        out = r.retry_commands(argv, self.c, "remove", self.helper)
        self.assertEqual(json.loads(out[0][2]), {"remove": ["pnpm"]})
        self.assertEqual(out[1], argv)

    def test_plain_pacman_gets_overwrite_after_operation(self):
        out = r.retry_commands(["pkexec", "pacman", "-S", "--needed", "--", "a"], self.c, "overwrite")
        self.assertEqual(out[0][:5], ["pkexec", "pacman", "-S", "--overwrite", self.c[0]["path"]])

    def test_cancel_runs_nothing(self):
        self.assertEqual(r.retry_commands(["pkexec", "pacman", "-S", "a"], self.c, ""), [])


class HelperOverwrite(unittest.TestCase):
    def test_overwrite_rules(self):
        import json
        from uni.engine import helper as h
        base = ("pacman", False)
        with mock.patch.object(h, "_owned", lambda p: p.startswith("/usr/")):
            ok = h.commands(json.dumps({"install": ["a"], "overwrite": ["/usr/share/x.fish"]}), base)
            self.assertIn("--overwrite", ok[0])
            for bad in ("/etc/shadow", "/usr/share/*", "relative", "/usr/../etc/x", "/usr/a\nb"):
                with self.assertRaises(ValueError):
                    h.commands(json.dumps({"install": ["a"], "overwrite": [bad]}), base)


class NewsArchive(unittest.TestCase):
    def test_parse_keeps_longer_summary_when_asked(self):
        from uni.engine import news
        atom = (b'<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>v1</title><link href="https://x.y/1"/>'
                b'<updated>2026-12-11T00:00:00Z</updated><content>' + b"word " * 200 + b'</content></entry></feed>')
        short = news.parse(atom, "P")[0]["summary"]
        long = news.parse(atom, "P", 6, 2500)[0]["summary"]
        self.assertLessEqual(len(short), 220)
        self.assertGreater(len(long), 900)

    def test_feeds_cover_the_projects(self):
        from uni.engine import news
        names = {label for label, _ in news.FEEDS}
        self.assertTrue({"Sunshine OS", "Windfall", "Sunshine Store", "UNI"} <= names)
