"""The one hierarchy of package managers, platform detection and the Void and Termux backends. Nothing is installed."""
import unittest
from unittest import mock

from uni import backends, config, detect, update
from uni.engine import actions, backend, helper, native, prefs, system
from uni.model import Candidate
from tests.fakeworld import run, world

TERMUX_ENV = {"PREFIX": "/data/data/com.termux/files/usr", "ANDROID_ROOT": "/system", "ANDROID_DATA": "/data"}


def has(*tools):
    return lambda name: "/usr/bin/" + name if name in tools else None


ALL = tuple(t for _, tools in detect.MANAGERS.values() for t in tools if t != "pkg")


class Native(unittest.TestCase):
    def test_decoys_never_become_native(self):
        for ident, own in (("fedora", "dnf"), ("debian", "apt"), ("ubuntu", "apt"), ("arch", "pacman"),
                           ("opensuse-tumbleweed", "zypper"), ("void", "xbps")):
            self.assertEqual(system.native({"ID": ident}, has(*ALL)), own, ident)

    def test_a_known_system_without_its_manager_gets_no_stand_in(self):
        self.assertEqual(system.native({"ID": "fedora"}, has("apt-get", "apt-cache", "dpkg-query")), "")
        self.assertIsNone(detect.native_backend({"ID": "fedora"}, {"apt"}))

    def test_the_pacman_game_is_not_pacman(self):
        with mock.patch("shutil.which", has("pacman", "apt", "apt-get", "apt-cache", "dpkg-query")):
            made = backends.make_backends(config.DEFAULTS)
        self.assertNotIn("pacman", made)
        self.assertIn("apt", made)

    def test_termux(self):
        with mock.patch.dict("os.environ", TERMUX_ENV):
            self.assertTrue(detect.is_termux({}))
            self.assertFalse(detect.is_termux({"ID": "debian"}))  # a distribution inside Termux
            tools = has("pkg", "apt", "apt-get", "apt-cache", "dpkg-query")
            self.assertEqual(system.native({"ID": "android"}, tools), "pkg")
            self.assertEqual(system.linux_sources({"ID": "android"}, tools), ("pkg",))
            with mock.patch("shutil.which", tools), mock.patch.object(detect, "read_os_release", return_value={}):
                made = backends.make_backends(config.DEFAULTS)
            self.assertEqual(sorted(k for k in made if k in detect.MANAGERS), ["pkg"])

    def test_android_is_told_apart_from_linux(self):
        self.assertTrue(detect.is_android(TERMUX_ENV))
        self.assertFalse(detect.is_android({"PREFIX": "/usr"}))

    def test_helper_and_detection_agree(self):  # the root helper is installed alone, so it keeps its own table
        for manager, families in helper.BASES:
            self.assertEqual(families, detect.MANAGERS[manager][0])
        self.assertEqual({m for m, _ in helper.BASES}, set(detect.MANAGERS) - {"pkg"})


class Hierarchy(unittest.TestCase):
    def test_foreign_ranks_last_whatever_its_number(self):
        ctx = world("dnf", ["apt", "flatpak", "dnf"], {"apt": ["firefox"], "dnf": ["firefox"]})
        self.assertEqual(ctx.enabled_ids(), ["flatpak", "dnf", "apt"])
        _, _, plan = run(ctx, "uni install firefox -y")
        self.assertEqual(([c.source for _, c in plan.items], plan.foreign), (["dnf"], []))

    def test_foreign_only_match_is_flagged(self):
        _, _, plan = run(world("dnf", ["apt", "dnf"], {"apt": ["firefox"]}), "apt install -y firefox")
        self.assertEqual(plan.foreign, ["apt"])

    def test_order(self):
        self.assertEqual(detect.ordered(["flatpak", "apt", "aur", "dnf"], "dnf"), ["dnf", "flatpak", "apt", "aur"])

    def test_update_everything_leaves_foreign_managers_alone(self):
        available = {"apt": backends.AptBackend(), "dnf": backends.DnfBackend()}
        self.assertEqual([s for s, _ in update.sections(available, native="dnf")], ["dnf"])
        self.assertEqual([s for s, _ in update.sections(available, only=["apt"], native="dnf")], ["apt"])

    def test_appimage_has_no_update_section(self):
        self.assertEqual(update.sections({"appimage": backends.AppImageBackend()}, native="dnf"), [])

    def test_the_store_routes_a_foreign_change_through_its_own_manager(self):
        steps = actions.plan([actions.Change("apt", "htop", "htop")], helper="")
        self.assertEqual(len(steps), 1)
        self.assertEqual(steps[0].argv[0], "pkexec")
        self.assertIn("apt", steps[0].argv)

    def test_store_order_is_native_first(self):
        self.assertEqual(system.linux_sources({"ID": "arch"}, has("pacman", "pacman-conf"))[:2], ("aur", "pacman"))
        both = backend.App("x", {"aur": "from-aur", "pacman": "from-repo"})
        self.assertEqual(both.pick(("aur", "pacman")), "from-repo")
        self.assertEqual(backend.App("y", {"aur": "from-aur"}).pick(("aur", "pacman")), "from-aur")
        self.assertEqual(prefs.hierarchy({"hierarchy": ["apt", "flatpak"]})[:2], ("apt", "flatpak"))


class VoidAndTermux(unittest.TestCase):
    def test_xbps_queries(self):
        info = "pkgname: htop\npkgver: htop-3.5.3_1\nshort_desc: Viewer\nhomepage: https://htop.dev/\nrun_depends:\n\tglibc\n"
        with mock.patch.object(backends, "run", return_value=(0, info)):
            self.assertEqual(backends.XbpsBackend().query("htop"),
                             [Candidate("xbps", "htop", "3.5.3_1", "Viewer", url="https://htop.dev/")])
        found = "[-] gtk+3-3.24.1_2 The toolkit\n[*] htop-3.5.3_1 Viewer\n"
        with mock.patch.object(backends, "run", return_value=(0, found)):
            self.assertEqual([c.ref for c in backends.XbpsBackend().search("x")], ["gtk+3", "htop"])

    def test_xbps_catalogue(self):
        out = lambda argv, *a, **k: {"-l": "ii htop-3.5.3_1   Viewer\n", "-m": "htop-3.5.3_1\n",
                                     "-o": "htop-3.5.3_1: /usr/share/applications/htop.desktop (regular file)\n",
                                     "-M": "htop-3.6_1 update x86_64 https://r 1 2\nnew-1_1 install x86_64 r 1 2\n"}[argv[1]]
        self.assertEqual(native.installed("xbps", out), {"htop"})
        self.assertEqual(native.explicit("xbps", out), {"htop"})
        self.assertEqual(native.owners("xbps", ["/usr/share/applications/htop.desktop"], out),
                         {"htop": "/usr/share/applications/htop.desktop"})
        self.assertEqual(native.updates("xbps", out), ["htop -> 3.6_1"])

    def test_commands(self):
        c = [Candidate("pkg", "htop")]
        step = backends.PkgBackend().install(c, True)[0]
        self.assertEqual((step.argv, step.root), (["pkg", "install", "-y", "htop"], False))
        self.assertEqual(backends.XbpsBackend().remove(c, True, frozenset({"cascade"}))[0].argv,
                         ["xbps-remove", "-R", "-y", "htop"])
        argv = helper.commands('{"install": ["htop"], "upgrade": true}', ("xbps", False))
        self.assertEqual(argv[-1], ["/usr/bin/xbps-install", "-S", "-y", "--", "htop"])

    def test_termux_store_plan_never_asks_for_root(self):
        with mock.patch.object(system, "family", return_value="pkg"):
            steps = actions.plan([actions.Change("pkg", "htop", "htop")], helper="")
        self.assertEqual([s.argv for s in steps], [["pkg", "install", "-y", "htop"]])


if __name__ == "__main__":
    unittest.main()
