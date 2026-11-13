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
