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
