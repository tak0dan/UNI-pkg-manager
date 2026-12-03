"""Other system bases, the store's update check and what a bare `uni` does. Nothing is installed."""
import http.client
import io
import os
import sys
import tempfile
import subprocess
import unittest
from contextlib import redirect_stdout
from unittest import mock

from uni import cli
from uni.engine import actions, appupdate, helper, native, prefs, system

ARCH = {"ID": "garuda", "ID_LIKE": "arch"}
DEBIAN = {"ID": "ubuntu", "ID_LIKE": "debian"}
FEDORA = {"ID": "fedora"}
SUSE = {"ID": "opensuse-tumbleweed", "ID_LIKE": "opensuse suse"}


def has(*tools):
    return lambda name: "/usr/bin/" + name if name in tools else None


class Detection(unittest.TestCase):
    def test_each_base_gets_its_own_manager(self):
        self.assertEqual(system.native(ARCH, has("pacman", "pacman-conf")), "pacman")
        self.assertEqual(system.native(DEBIAN, has("apt-get", "apt-cache", "dpkg-query")), "apt")
        self.assertEqual(system.native(FEDORA, has("dnf", "rpm")), "dnf")
        self.assertEqual(system.native(SUSE, has("zypper", "rpm")), "zypper")

    def test_debians_pacman_game_is_not_a_package_manager(self):
        tools = has("pacman", "apt-get", "apt-cache", "dpkg-query", "flatpak")
        found = system.linux_sources(DEBIAN, tools)
        self.assertEqual(found, ("apt", "flatpak", "appimage", "wine"))

    def test_only_tools_that_are_there_are_offered(self):
        self.assertEqual(system.linux_sources(ARCH, has("pacman", "pacman-conf")), ("aur", "pacman", "appimage", "wine"))
        self.assertEqual(system.linux_sources(FEDORA, has("dnf", "rpm", "snap")), ("dnf", "appimage", "snap", "wine"))

    def test_detected_again_only_after_an_update(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "system.json")
            self.assertIsNotNone(system.rescan_after_update(path))
            self.assertIsNone(system.rescan_after_update(path))
            with mock.patch.object(system, "__version__", "99.0.0"):
                self.assertEqual(system.rescan_after_update(path)["version"], "99.0.0")

    def test_a_newly_installed_manager_joins_the_users_sources(self):
        cfg = {"sources": ["appimage"], "hierarchy": ["appimage"], "seen_sources": [s for s in prefs.ALL_SOURCES if s != "wine"]}
        self.assertEqual(prefs.adopt_new_sources(cfg), ["wine"])
        self.assertEqual(cfg["sources"], ["appimage", "wine"])


class NativeParsing(unittest.TestCase):
    def test_catalogues(self):
        apt = "Package: vlc\nVersion: 3.0\nSection: video\nDescription: player\n long text\n\nPackage: vlc\nVersion: 2.0\n"
        self.assertEqual([(p["name"], p["version"], p["desc"]) for p in native.parse_catalog("apt", apt)], [("vlc", "3.0", "player")])
        dnf = "vlc\t3.0-1\tfedora\thttps://x\tplayer\n\n"
        self.assertEqual(native.parse_catalog("dnf", dnf)[0]["desc"], "player")
        zy = '<stream><search-result><solvable-list><solvable name="vlc" kind="package" summary="player"/></solvable-list></search-result></stream>'
        self.assertEqual(native.parse_catalog("zypper", zy)[0]["name"], "vlc")
        self.assertEqual(native.parse_catalog("zypper", "not xml"), [])

    def test_installed_and_updates(self):
        self.assertEqual(native.parse_dpkg("vlc\tii \nold\trc \nlibc6:amd64\tii \n"), {"vlc", "libc6"})
        self.assertEqual(native.parse_updates("apt", "Listing...\nvlc/noble 3.1 amd64 [upgradable from: 3.0]\n"), ["vlc 3.0 -> 3.1"])
        self.assertEqual(native.parse_updates("dnf", "\nvlc.x86_64  3.1-1  updates\nObsoleting Packages\nx.noarch 1 r\n"), ["vlc -> 3.1-1"])
        self.assertEqual(native.parse_updates("zypper", "S | R | N | C | A | Arch\nv | repo | vlc | 3.0 | 3.1 | x86_64\n"), ["vlc 3.0 -> 3.1"])


class RootHelper(unittest.TestCase):
    def test_each_base_has_fixed_commands(self):
        for base, tool in ((("apt", False), "/usr/bin/apt-get"), (("dnf", False), "/usr/bin/dnf"),
                           (("zypper", False), "/usr/bin/zypper"), (("pacman", False), "/usr/bin/pacman")):
            made = helper.commands('{"install": ["vlc"], "remove": ["g++"], "upgrade": true}', base)
            self.assertTrue(all(c[0] == tool for c in made), made)
            self.assertEqual(made[-1][-2:], ["--", "vlc"])
        self.assertIn("dist-upgrade", helper.commands('{"upgrade": true}', ("zypper", True))[-1])

    def test_names_that_mean_something_else_are_refused(self):
        for name in ("sudo-", "local.rpm", "local.deb", "-y", "a=1", "a/b"):
            with self.assertRaises(ValueError, msg=name):
                helper.commands('{"install": ["%s"]}' % name, ("apt", False))

    def test_without_the_helper_each_base_still_uses_pkexec(self):
        with mock.patch.object(helper, "system", return_value=("apt", False)):
            made = actions.privileged({"install": ["vlc"]}, False)
        self.assertEqual(made[0][:4], ["pkexec", "env", "DEBIAN_FRONTEND=noninteractive", "apt-get"])


class StoreUpdates(unittest.TestCase):
    def check(self, release, answer, current="0.8.0"):
        asked = []

        def fetch(url):
            asked.append(url)
            return answer
        with mock.patch.dict(os.environ, {"SUNSHINE_STORE_OFFLINE": ""}), mock.patch.object(sys, "platform", "linux"):
            return appupdate.check(current, release, fetch), asked

    def test_arch_asks_the_aur(self):
        found, asked = self.check(ARCH, {"results": [{"Name": "sunshine-store", "Version": "0.9.0-2"}]})
        self.assertEqual((found.version, found.channel), ("0.9.0", "aur"))
        self.assertEqual(asked, [appupdate.AUR_URL])

    def test_other_bases_take_the_newest_release_tag(self):
        for release in (DEBIAN, FEDORA, SUSE):
            found, asked = self.check(release, ["v0.9.0", "v0.10.0", "v0.9.9"])
            self.assertEqual((found.version, found.channel), ("0.10.0", "github"))
            self.assertEqual(asked, [appupdate.TAGS_URL])

    def test_git_listing_gives_whole_version_tags_only(self):
        listing = (b"001e# service=git-upload-pack\n0000015faaaa HEAD\x00multi_ack\n003dbbbb refs/tags/v0.5.0\n"
                   b"0040bbbb refs/tags/v0.5.0^{}\n003dcccc refs/tags/v0.10.1\n0041eeee refs/tags/v0.11.0-rc1\n"
                   b"003bffff refs/tags/v7\n003bffff refs/tags/nightly\n0000")
        self.assertEqual(appupdate.release_tags(listing), ["v0.5.0", "v0.5.0", "v0.10.1"])
        self.assertEqual(appupdate.release_tags(b"<html>rate limited</html>"), [])

    def test_a_broken_download_is_no_update_and_never_runs(self):
        def cut(url):
            raise http.client.IncompleteRead(b"")
        self.assertIsNone(appupdate.check("0.8.0", DEBIAN, cut))

        class Reply(io.BytesIO):
            url = "https://example.invalid/install.sh"

            def geturl(self):
                return self.url

        for body, url in ((b"#!/bin/sh\nmain() {\n", Reply.url), (b"", Reply.url), (b"<html>sign in</html>", Reply.url),
                          (b'#!/bin/sh\nmain "$@"\n', "http://example.invalid/install.sh")):
            reply = Reply(body)
            reply.url = url
            with mock.patch("urllib.request.urlopen", return_value=reply), mock.patch("subprocess.call") as call:
                self.assertEqual(appupdate.run_installer("v9.0.0"), 1, body)
                call.assert_not_called()
        with mock.patch("urllib.request.urlopen", return_value=Reply(b'#!/bin/sh\nmain "$@"\n')), \
                mock.patch("subprocess.call", return_value=0) as call:
            self.assertEqual(appupdate.run_installer("v9.0.0"), 0)
            call.assert_called_once()

    def test_nothing_to_offer(self):
        for answer in (["v0.8.0"], ["v0.8"], ["v0.7.9"], ["v9.0;rm -rf /"], ["v9.0.0-rc1"], [], None):
            self.assertIsNone(self.check(DEBIAN, answer)[0], answer)

    def test_commands(self):
        aur = appupdate.Update("0.9.0", "aur", "")
        self.assertEqual(appupdate.command(aur, has("yay")), ["yay", "-S", "sunshine-store"])
        self.assertEqual(appupdate.command(aur, has()), [])
        self.assertEqual(appupdate.command(appupdate.Update("1;id", "github", ""), has()), [])


class BareCommand(unittest.TestCase):
    def run_cli(self, argv, prog="uni"):
        out = io.StringIO()
        with redirect_stdout(out), mock.patch("builtins.input", lambda p: self.fail("asked: " + p)), \
                mock.patch.object(system, "rescan_after_update", lambda: None):
            code = cli.main(argv, prog)
        return code, out.getvalue()

    def test_every_bare_spelling_is_a_welcome_and_exit_0(self):
        for prog, argv in (("uni", []), ("sunstore", []), ("uni", ["cli"]), ("sunstore", ["cli"]),
                           ("uni-cli", []), ("uni-cli.exe", [])):
            code, text = self.run_cli(argv, prog)
            self.assertEqual(code, 0, (prog, argv))
            self.assertIn("usage:", text)
            self.assertIn("Sunshine Store", text)

    def test_enter_opens_the_terminal_store_only_on_a_terminal_that_has_it(self):
        from uni.engine import browser

        def run(tty, launcher, env=None, answer=""):
            asked, opened = [], []

            def ask(prompt):
                asked.append(prompt)
                if answer is None:
                    raise KeyboardInterrupt
                return answer

            class Out(io.StringIO):
                def isatty(self):
                    return tty

            with redirect_stdout(Out()), mock.patch.object(cli.sys, "stdin", mock.Mock(isatty=lambda: tty)), \
                    mock.patch("builtins.input", ask), mock.patch.dict(os.environ, env or {}), \
                    mock.patch.object(system, "rescan_after_update", lambda: None), \
                    mock.patch.object(browser, "find_launcher", lambda: launcher), \
                    mock.patch.object(browser, "main", lambda argv: opened.append(argv) or 7):
                os.environ.pop(browser._LOOP, None) if not env else None
                code = cli.main([], "uni")
            return code, len(asked), len(opened)

        self.assertEqual(run(True, "/x/sunshine-store-tui"), (7, 1, 1))
        self.assertEqual(run(True, "/x/sunshine-store-tui", answer=None), (0, 1, 0))
        self.assertEqual(run(False, "/x/sunshine-store-tui"), (0, 0, 0))
        self.assertEqual(run(True, None), (0, 0, 0))
        self.assertEqual(run(True, "/x/sunshine-store-tui", {browser._LOOP: "1"}), (0, 0, 0))

    def test_cli_prefix_reaches_the_same_commands(self):
        for prog, argv in (("uni", ["cli", "--version"]), ("uni-cli", ["--version"]), ("sunstore", ["cli", "-V"])):
            self.assertEqual(self.run_cli(argv, prog), (0, f"uni {cli.__version__}\n"), (prog, argv))
        for prog, argv in (("uni", ["cli", "catalog", "--help"]), ("uni-cli", ["catalog", "--help"])):
            with mock.patch.object(cli, "build_context", lambda cfg: (mock.Mock(backends={}), None)), \
                    mock.patch.object(cli.config, "ensure_user_config", lambda: None), \
                    mock.patch.object(cli.config, "load", lambda p: {"general": {"log": False}}):
                code, text = self.run_cli(argv, prog)
            self.assertEqual(code, 0)
            self.assertIn("refresh", text)

    def test_the_library_and_cli_import_without_textual(self):
        code = ("import sys\nsys.modules['textual'] = None\nimport uni.cli, uni.interactive, uni.engine.cli, uni.engine.browser\n"
                "import pkgutil, importlib, uni\n"
                "[importlib.import_module(m.name) for m in pkgutil.walk_packages(uni.__path__, 'uni.') if not m.name.endswith('__main__')]")
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        done = subprocess.run([sys.executable, "-c", code], cwd=root, capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)


@unittest.skipIf(sys.platform == "win32", "shell launchers")
class TerminalStoreLauncher(unittest.TestCase):
    """`uni store` with no store, with this release's launcher, and with an old one that calls back."""

    def run_store(self, launcher=None):
        with tempfile.TemporaryDirectory() as home:
            root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            if launcher:
                path = os.path.join(home, "sunshine-store-tui")
                with open(path, "w") as f:
                    f.write("#!/bin/sh\n" + launcher.replace("UNI", f'"{sys.executable}" -m uni') + "\n")
                os.chmod(path, 0o755)
            env = dict(os.environ, PATH=home, HOME=home, PYTHONPATH=root)
            env.pop("UNI_STORE_LAUNCH", None)
            return subprocess.run([sys.executable, "-c", "import sys; from uni.engine import cli; sys.exit(cli.main(sys.argv[1:]))",
                                   "store", "--help"], env=env, capture_output=True, text=True, timeout=60)

    def test_not_installed_says_how_to_get_it(self):
        done = self.run_store()
        self.assertEqual(done.returncode, 1)
        self.assertIn("not installed", done.stderr)
        self.assertIn("To install it:", done.stderr)

    def test_installed_launcher_gets_the_arguments_and_exit_code(self):
        done = self.run_store('echo "store $*"; exit 7')
        self.assertEqual((done.returncode, done.stdout), (7, "store --help\n"))

    def test_old_launcher_does_not_loop(self):
        done = self.run_store('exec UNI store "$@"')
        self.assertEqual(done.returncode, 1)
        self.assertIn("older than this UNI", done.stderr)
        self.assertIn("To update it:", done.stderr)


if __name__ == "__main__":
    unittest.main()
