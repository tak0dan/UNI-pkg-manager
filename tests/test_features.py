"""Categories, the winget index, themes and profiles from files, add-on archives, source order."""
import io
import json
import os
import sqlite3
import sys
import tarfile
import tempfile
import unittest
import zipfile
from unittest import mock

from uni.engine import actions      # noqa: E402
from uni.engine import addons       # noqa: E402
from uni.engine import backend as bk  # noqa: E402
from uni.engine import categories   # noqa: E402
from uni.engine import prefs        # noqa: E402
from uni.engine import sources      # noqa: E402
from uni.engine import themes       # noqa: E402
from uni.engine import themes_extra  # noqa: E402

THEME = {"sunshine_theme": 1, "label": "My Theme", "bg": "#101010", "surface": "#202020", "primary": "#ffcc00",
         "secondary": "#eeeeee", "accent": "#aa5500", "opacity": 90}


class Tmp(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.dir = d.name

    def file(self, name, data):
        path = os.path.join(self.dir, name)
        with open(path, "w", encoding="utf-8") as f:
            f.write(data if isinstance(data, str) else json.dumps(data))
        return path


class Categories(unittest.TestCase):
    def test_ids_are_unique_and_every_category_can_find_something(self):
        ids = [c.id for c in categories.CATEGORIES]
        self.assertEqual(len(ids), len(set(ids)))
        for c in categories.CATEGORIES:
            self.assertEqual(len([s.id for s in c.subs]), len({s.id for s in c.subs}), c.id)
            for node in c.subs:
                self.assertTrue(node.cats or node.prefixes or node.tags, (c.id, node.id))
        self.assertGreaterEqual(len(ids), 12)
        self.assertGreaterEqual(sum(len(c.subs) for c in categories.CATEGORIES), 60)

    def test_old_interest_ids_still_work(self):
        for old, new in bk.OLD_INTERESTS.items():
            self.assertIn(new, categories.BY_ID, old)

    def test_winget_tags_become_categories(self):
        found = sources.categories_for_tags({"browser", "web-browser", "rust"}).split(",")
        self.assertIn("Network", found)
        self.assertIn("WebBrowser", found)
        self.assertEqual(sources.categories_for_tags({"zzz-nothing"}), "")


class WingetIndex(Tmp):
    def test_parses_the_published_schema_and_drops_odd_ids(self):
        path = os.path.join(self.dir, "index.db")
        db = sqlite3.connect(path)
        db.executescript("""CREATE TABLE packages(rowid INTEGER PRIMARY KEY, id TEXT, name TEXT, moniker TEXT, latest_version TEXT);
            CREATE TABLE tags2(rowid INTEGER PRIMARY KEY, tag TEXT); CREATE TABLE tags2_map(tag INT, package INT);
            INSERT INTO packages VALUES (1,'Mozilla.Firefox','Mozilla Firefox','firefox','160.0'), (2,'bad id; calc','Bad',NULL,'1');
            INSERT INTO tags2 VALUES (1,'web-browser'), (2,'浏览器'); INSERT INTO tags2_map VALUES (1,1), (2,1);""")
        db.commit()
        db.close()
        rows = sources.parse_winget_index(path, {"mozilla-firefox": "https://x/icon.png"})
        self.assertEqual(len(rows), 1)
        row = dict(zip(__import__("uni.engine.catalogue").engine.catalogue.COLS, rows[0]))
        self.assertEqual((row["source"], row["name"], row["title"], row["version"]), ("winget", "Mozilla.Firefox", "Mozilla Firefox", "160.0"))
        self.assertIn("WebBrowser", row["cats"])
        self.assertTrue(row["desc"].isascii() or "by Mozilla" in row["desc"])


class WingetRanking(Tmp):
    def test_moniker_wins_over_a_publisher_prefix_and_translations_step_back(self):
        path = os.path.join(self.dir, "index.db")
        db = sqlite3.connect(path)
        db.executescript("""CREATE TABLE packages(rowid INTEGER PRIMARY KEY, id TEXT, name TEXT, moniker TEXT, latest_version TEXT);
            CREATE TABLE tags2(rowid INTEGER PRIMARY KEY, tag TEXT); CREATE TABLE tags2_map(tag INT, package INT);
            INSERT INTO packages VALUES (1,'Mozilla.Firefox.af','Mozilla Firefox (af)','firefox','1'),
              (2,'Mozilla.Firefox','Mozilla Firefox (en-US)','firefox','1'),
              (3,'Firefox2000000.Moonscraper','Moonscraper Chart Editor',NULL,'1');
            INSERT INTO tags2 VALUES (1,'web-browser'); INSERT INTO tags2_map VALUES (1,1), (1,2);""")
        db.commit()
        db.close()
        rows = {r[1]: dict(zip(__import__("uni.engine.catalogue").engine.catalogue.COLS, r)) for r in sources.parse_winget_index(path, {})}
        self.assertEqual(rows["Mozilla.Firefox"]["key"], "firefox")
        self.assertEqual((rows["Mozilla.Firefox.af"]["is_app"], rows["Mozilla.Firefox.af"]["cats"]), (0, ""))
        self.assertNotEqual(rows["Mozilla.Firefox.af"]["key"], "firefox")


class Settings(unittest.TestCase):
    def test_bad_values_fall_back_to_defaults(self):
        cfg = {"radius": 999, "auto_terminal": "yes", "start_page": "rm", "theme": "../x", "hierarchy": "aur"}
        self.assertEqual(prefs.get(cfg, "radius"), -1)
        self.assertIs(prefs.get(cfg, "auto_terminal"), True)
        self.assertEqual(prefs.clean_settings(cfg), {})

    def test_hierarchy_keeps_the_users_order_and_never_loses_a_source(self):
        order = prefs.hierarchy({"hierarchy": ["flatpak", "nonsense", "pacman", "flatpak"]})
        self.assertEqual(order[:2], ("flatpak", "pacman"))
        self.assertEqual(sorted(order), sorted(prefs.ALL_SOURCES))

    def test_old_fixed_order_is_honoured(self):
        self.assertEqual(bk.source_order({"order": "arch-first"}), bk.ORDERS["arch-first"])
        self.assertEqual(bk.source_order({"order": "arch-first", "hierarchy": ["snap"]})[0], "snap")

    def test_reset_keeps_the_users_things(self):
        cfg = {"radius": 3, "queue": [1], "themes": [2], "order": "x"}
        prefs.reset(cfg)
        self.assertEqual(cfg, {"queue": [1], "themes": [2]})


class Themes(Tmp):
    def test_every_builtin_theme_is_complete(self):
        every = themes_extra.WORLDS + themes_extra.THEMES + themes.THEMES
        self.assertEqual(len({t["id"] for t in every}), len(every))
        for t in themes_extra.THEMES:
            prefs.check_theme(t)
        for wanted in ("midnight", "rose-pine", "gruvbox-dark", "site-sunrise", "site-noon", "site-ember", "site-dusk"):
            self.assertIn(wanted, {t["id"] for t in themes_extra.THEMES})
        self.assertLess(next(t for t in themes_extra.THEMES if t["id"] == "midnight")["opacity"], 100)

    def test_every_world(self):
        self.assertEqual({w["skin"] for w in themes_extra.WORLDS},
                         {"cyberpunk", "witcher", "hob", "new-world", "it-takes-two", "plast", "linkin-park", "arch", "sunshine-os",
                          "endeavouros", "minecraft", "valheim", "outward", "abstract-flower", "space-nebula", "desert",
                          "desert-duality", "lofi-kohana"})
        for world in themes_extra.WORLDS:
            checked = prefs.check_theme(world)
            self.assertEqual((checked["skin"], checked["radius"]), (world["skin"], world["radius"]))

    def test_a_theme_file_cannot_name_an_unknown_skin_or_bad_radius(self):
        for extra in ({"skin": "../evil"}, {"skin": 5}, {"radius": 99}, {"radius": "2"}):
            with self.assertRaises(prefs.PrefsError, msg=extra):
                prefs.import_theme(self.file("t.json", {**THEME, **extra}))

    def test_round_trip(self):
        theme = prefs.import_theme(self.file("t.json", THEME))
        out = os.path.join(self.dir, "o.json")
        prefs.export_theme(theme, out)
        self.assertEqual(prefs.import_theme(out), theme)
        self.assertEqual(theme["id"], "user-my-theme")

    def test_style_sheet_injection_is_refused(self):
        for key, value in (("bg", "#000000; } * { image: url(/etc/passwd)"), ("accent", "red"), ("primary", "#fff"),
                           ("surface", None), ("opacity", 5), ("opacity", "90"), ("label", "")):
            with self.assertRaises(prefs.PrefsError, msg=(key, value)):
                prefs.import_theme(self.file("t.json", {**THEME, key: value}))
        with self.assertRaises(prefs.PrefsError):
            prefs.import_theme(self.file("t.json", "not json"))

    def test_damaged_saved_themes_are_skipped(self):
        self.assertEqual(len(prefs.user_themes({"themes": [THEME, {"label": "x"}, 5]})), 1)


class Profiles(Tmp):
    APPS = [{"source": "pacman", "ref": "htop", "label": "htop"}, {"source": "aur", "ref": "netflix", "label": "Netflix"},
            {"source": "flatpak", "ref": "com.spotify.Client", "label": "Spotify"}]

    def test_round_trip_carries_settings_themes_and_apps(self):
        cfg = {"radius": 4, "theme": "rose-pine", "themes": [prefs.check_theme(THEME)], "queue": ["x"]}
        path = prefs.save_profile(prefs.make_profile("Laptop", cfg, self.APPS), self.dir)
        loaded = prefs.import_profile(path)
        self.assertEqual((loaded["settings"]["radius"], loaded["settings"]["theme"], len(loaded["apps"])), (4, "rose-pine", 3))
        target = {"queue": ["keep"], "radius": 20}
        prefs.apply_profile(target, loaded)
        self.assertEqual((target["radius"], target["queue"]), (4, ["keep"]))
        self.assertEqual(prefs.user_themes(target)[0]["label"], "My Theme")
        self.assertEqual([p["name"] for _, p in prefs.list_profiles(self.dir)], ["Laptop"])

    def test_hostile_entries_are_left_out(self):
        bad = [{"source": "pacman", "ref": "-U"}, {"source": "pacman", "ref": "/tmp/x.pkg.tar.zst"},
               {"source": "winget", "ref": "a & calc"}, {"source": "aur", "ref": "$(id)"}, {"source": "wine", "ref": "x"},
               {"source": "addon", "ref": "icons:1:1"}, {"source": "flatpak", "ref": "--system"}, "text"]
        data = {"sunshine_profile": 1, "name": "x", "settings": {"radius": 500, "evil": "rm -rf"}, "apps": bad + self.APPS}
        loaded = prefs.import_profile(self.file("p.json", data))
        self.assertEqual((len(loaded["apps"]), loaded["skipped"], loaded["settings"]), (3, len(bad), {}))

    def test_not_a_profile(self):
        for data in ({}, {"sunshine_profile": 1}, {"sunshine_profile": 1, "name": "x", "settings": [], "apps": []}, []):
            with self.assertRaises(prefs.PrefsError):
                prefs.import_profile(self.file("p.json", data))

    def test_only_missing_apps_are_offered(self):
        profile = prefs.make_profile("p", {}, self.APPS + [{"source": "winget", "ref": "Git.Git"}])
        missing, foreign = prefs.missing_apps(profile, {("pacman", "htop")})
        self.assertEqual(sorted(a["ref"] for a in missing), ["com.spotify.Client", "netflix"])
        self.assertEqual([a["ref"] for a in foreign], ["Git.Git"])


class WindowsPlanning(unittest.TestCase):
    def test_winget_runs_before_the_microsoft_store_and_tolerates_nothing_to_do(self):
        steps = actions.plan([actions.Change("msstore", "9NKSQGP7F2NH", "WhatsApp"), actions.Change("winget", "Git.Git", "Git")],
                             helper="")
        self.assertEqual([s.argv[s.argv.index("--source") + 1] for s in steps], ["winget", "msstore"])
        self.assertTrue(all(s.ok_codes for s in steps))

    def test_default_windows_hierarchy_is_winget_msstore_flatpak(self):
        with mock.patch("sys.platform", "win32"):
            import importlib
            spec = importlib.util.spec_from_file_location("uni.engine.prefs_win", prefs.__file__)
            win = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(win)
        self.assertEqual(win.ALL_SOURCES, ("winget", "msstore", "flatpak"))


@unittest.skipUnless(hasattr(tarfile, "data_filter"), "needs a Python with safe tar extraction")
class AddonArchives(Tmp):
    def setUp(self):
        super().setUp()
        patch = mock.patch.object(addons, "DATA", os.path.join(self.dir, "data"))
        patch.start()
        self.addCleanup(patch.stop)

    def tar(self, members, links=()):
        path = os.path.join(self.dir, "a.tar.gz")
        with tarfile.open(path, "w:gz") as t:
            for name, text in members:
                info = tarfile.TarInfo(name)
                info.size = len(text)
                t.addfile(info, io.BytesIO(text.encode()))
            for name, target in links:
                info = tarfile.TarInfo(name)
                info.type, info.linkname = tarfile.SYMTYPE, target
                t.addfile(info)
        return path

    def place(self, archive, kind="icons", name="a.tar.gz", owned=()):
        return addons.place(archive, name, addons.BY_ID[kind], "Title", set(owned))

    def test_installs_only_the_theme_folder(self):
        placed = self.place(self.tar([("pack/Nice/index.theme", "x"), ("pack/Nice/apps/a.svg", "<svg/>"), ("pack/install.sh", "rm")]))
        self.assertEqual([os.path.basename(p) for p in placed], ["Nice"])
        self.assertEqual(os.listdir(os.path.dirname(placed[0])), ["Nice"], "nothing else, and no staging folder left behind")

    def test_paths_that_leave_the_folder_are_refused(self):
        with self.assertRaises(addons.AddonError):
            self.place(self.tar([("Nice/index.theme", "x"), ("../../evil.txt", "x")]))
        self.assertFalse(os.path.exists(os.path.join(self.dir, "evil.txt")))

    def test_an_absolute_path_stays_inside_the_staging_folder(self):
        target = os.path.join(self.dir, "evil.txt")                 # a real absolute path we can check
        placed = self.place(self.tar([("Nice/index.theme", "x"), (target, "x")]))
        self.assertFalse(os.path.exists(target))
        self.assertEqual(os.listdir(os.path.dirname(placed[0])), ["Nice"])

    def test_zip_traversal_is_refused(self):
        path = os.path.join(self.dir, "a.zip")
        with zipfile.ZipFile(path, "w") as z:
            z.writestr("Nice/index.theme", "x")
            z.writestr("../evil.txt", "x")
        with self.assertRaises(addons.AddonError):
            self.place(path, name="a.zip")

    @unittest.skipIf(sys.platform == "win32", "symlinks need privileges on Windows")
    def test_links_that_would_escape_after_the_move_are_dropped(self):
        # inside the staging folder, but outside the theme: after the move it would point elsewhere
        placed = self.place(self.tar([("deep/er/Nice/index.theme", "x"), ("deep/er/Nice/a.svg", "<svg/>"), ("other.txt", "x")],
                                     links=[("deep/er/Nice/escape", "../../../other.txt"), ("deep/er/Nice/fine", "a.svg"),
                                            ("deep/er/Nice/abs", "/etc/passwd")]))
        names = sorted(os.listdir(placed[0]))
        self.assertEqual(names, ["a.svg", "fine", "index.theme"])

    def test_a_folder_the_store_did_not_make_is_not_overwritten(self):
        mine = os.path.join(addons.base_dir(addons.BY_ID["icons"]), "Nice")
        os.makedirs(mine)
        open(os.path.join(mine, "precious"), "w").close()
        with self.assertRaises(addons.AddonError):
            self.place(self.tar([("Nice/index.theme", "x")]))
        self.assertTrue(os.path.exists(os.path.join(mine, "precious")))
        self.assertTrue(self.place(self.tar([("Nice/index.theme", "x")]), owned=[mine]))

    def test_remove_never_deletes_outside_the_addon_folder(self):
        keep = self.file("keep.txt", "x")
        addons._save({"5": {"kind": "icons", "name": "x", "paths": [keep, os.path.join(addons.base_dir(addons.BY_ID["icons"]), "..")]}})
        with mock.patch("builtins.print"):
            addons.remove("5")
        self.assertTrue(os.path.exists(keep))
        self.assertTrue(os.path.isdir(addons.DATA))

    def test_kde_packages_are_named_after_their_id(self):
        meta = json.dumps({"KPlugin": {"Id": "org.kde.nice"}})
        placed = self.place(self.tar([("package/metadata.json", meta)]), kind="effects")
        self.assertEqual(os.path.basename(placed[0]), "org.kde.nice")
        evil = json.dumps({"KPlugin": {"Id": "../../escape"}})
        placed = self.place(self.tar([("other/metadata.json", evil)]), kind="effects")
        self.assertEqual(os.path.basename(placed[0]), "other")

    def test_wrong_kind_and_checksum(self):
        with self.assertRaises(addons.AddonError):
            self.place(self.tar([("readme.txt", "x")]))
        with self.assertRaises(addons.AddonError):
            addons._download("http://example.org/x", os.path.join(self.dir, "d"), "")

    def test_api_entry_parsing_skips_non_https_links(self):
        a = addons.parse({"id": 7, "name": "N", "downloadname1": "a.zip", "downloadlink1": "http://x/a.zip",
                          "downloadname2": "b.zip", "downloadlink2": "https://x/b.zip", "description": "<p>a<br>b</p>"}, "icons")
        self.assertEqual(([f.name for f in a.files], a.description), (["b.zip"], "a\nb"))


if __name__ == "__main__":
    unittest.main()
