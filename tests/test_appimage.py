import unittest
from uni import appimage
from uni.backends import AppImageBackend

ITEMS = [
    {"name": "Obsidian", "description": "Knowledge base", "github": "obsidianmd/obsidian-releases"},
    {"name": "WebObsidian", "description": "web", "github": "x/y"},
    {"name": "Kdenlive", "description": "Video editor", "github": ""},
    {"name": "Foo", "description": "uses obsidian files", "github": "a/b"},
]


class AppImageTests(unittest.TestCase):
    def test_search_order_and_skips_unhosted(self):
        names = [i["name"] for i in appimage.search(ITEMS, "obsidian")]
        self.assertEqual(names, ["Obsidian", "WebObsidian", "Foo"])
        self.assertEqual(appimage.search(ITEMS, "kdenlive"), [])

    def test_install_remove_steps(self):
        b = AppImageBackend()
        from uni.model import Candidate
        step = b.install([Candidate("appimage", "Obsidian")], True)[0]
        self.assertEqual(step.argv[-3:], ["uni.appimage", "install", "Obsidian"])
        self.assertEqual(b.remove([Candidate("appimage", "Obsidian")], True)[0].argv[-2:], ["remove", "Obsidian"])

    def test_clean_html(self):
        self.assertEqual(appimage._clean("<p>a  <b>b</b></p>\n"), "a b")


if __name__ == "__main__":
    unittest.main()


class HierarchyTests(unittest.TestCase):
    """AppImage in third place: used only when the sources above it have nothing, with no --from."""

    def ctx(self):
        from tests.test_uni import FakeBackend, make_ctx
        from uni import resolver
        from uni.model import Candidate
        sources = {"native": {"enabled": True, "priority": 1}, "flatpak": {"enabled": True, "priority": 2},
                   "appimage": {"enabled": True, "priority": 3}}
        mk = lambda sid, names: FakeBackend(sid, {n: [Candidate(sid, n)] for n in names})
        # Outside the host's own namespace an equal spelling is not evidence, so the table says
        # what these programs are called there.
        db = resolver.PackageDB(aliases={"gimp": {"flatpak": ["gimp"], "appimage": ["gimp"]},
                                         "obsidian": {"appimage": ["obsidian"]}})
        return make_ctx({"pacman": mk("pacman", ["vim"]), "flatpak": mk("flatpak", ["gimp"]),
                         "appimage": mk("appimage", ["vim", "gimp", "obsidian", "unlisted"])},
                        sources=sources, db=db)

    def test_equal_spelling_without_evidence_is_only_suggested(self):
        from uni import resolver
        r = resolver.resolve("unlisted", self.ctx())
        self.assertIsNone(r.best)
        self.assertEqual([s.cand.describe() for s in r.suggestions], ["appimage: unlisted"])

    def test_falls_through_in_order(self):
        from uni import resolver
        ctx = self.ctx()
        self.assertEqual(resolver.resolve("vim", ctx).best.source, "pacman")
        self.assertEqual(resolver.resolve("gimp", ctx).best.source, "flatpak")
        r = resolver.resolve("obsidian", ctx)
        self.assertEqual((r.best.source, r.tie), ("appimage", False))
