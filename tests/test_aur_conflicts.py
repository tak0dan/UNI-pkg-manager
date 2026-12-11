import io
import unittest
from unittest import mock

from uni import aur_review as r


class Conflicts(unittest.TestCase):
    def fake(self, owners):
        def command(argv, **kw):
            if argv[:2] == ["pacman", "-Qlpq"]:
                return r.CommandResult(0, b"usr/\nusr/share/x/file.fish\nusr/bin/tool\n")
            if argv[:2] == ["pacman", "-Qoq"]:
                who = owners.get(argv[-1])
                return r.CommandResult(0 if who else 1, (who or "").encode())
            return r.CommandResult(1, b"")
        return command

    def test_finds_file_owned_by_another_package(self):
        with mock.patch.object(r, "command", self.fake({"/usr/share/x/file.fish": "pnpm"})), \
             mock.patch.object(r.os.path, "lexists", lambda p: p.endswith("file.fish")), \
             mock.patch.object(r.os.path, "isdir", lambda p: False):
            found = r.find_conflicts(["a.pkg"], {"mine"})
        self.assertEqual(found, [{"path": "/usr/share/x/file.fish", "owner": "pnpm"}])

    def test_own_package_is_not_a_conflict(self):
        with mock.patch.object(r, "command", self.fake({"/usr/share/x/file.fish": "mine"})), \
             mock.patch.object(r.os.path, "lexists", lambda p: True), mock.patch.object(r.os.path, "isdir", lambda p: False):
            self.assertEqual(r.find_conflicts(["a.pkg"], {"mine"}), [])

    def test_choices(self):
        c = [{"path": "/usr/x", "owner": "pnpm"}]
        with mock.patch("sys.stdout", io.StringIO()) as out:
            self.assertEqual(r.ask_conflict(c, io.StringIO("overwrite\n")), "overwrite")
            self.assertEqual(r.ask_conflict(c, io.StringIO("remove\n")), "remove")
            self.assertEqual(r.ask_conflict(c, io.StringIO("")), "")
            self.assertEqual(r.ask_conflict(c, io.StringIO("whatever\n")), "")
        self.assertIn(r.CONFLICT_MARK, out.getvalue())


if __name__ == "__main__":
    unittest.main()
