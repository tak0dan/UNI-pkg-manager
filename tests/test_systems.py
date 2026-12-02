"""Other system bases, the store's update check and what a bare `uni` does. Nothing is installed."""
import http.client
import io
import os
import sys
import tempfile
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
        self.assertEqual(system.native(ARCH, has("pacman")), "pacman")
        self.assertEqual(system.native(DEBIAN, has("apt-get", "apt-cache", "dpkg-query")), "apt")
        self.assertEqual(system.native(FEDORA, has("dnf", "rpm")), "dnf")
        self.assertEqual(system.native(SUSE, has("zypper", "rpm")), "zypper")

    def test_debians_pacman_game_is_not_a_package_manager(self):
        tools = has("pacman", "apt-get", "apt-cache", "dpkg-query", "flatpak")
        found = system.linux_sources(DEBIAN, tools)
        self.assertEqual(found, ("apt", "flatpak", "appimage", "wine"))

    def test_only_tools_that_are_there_are_offered(self):
        self.assertEqual(system.linux_sources(ARCH, has("pacman")), ("aur", "pacman", "appimage", "wine"))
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
    def run_bare(self, tty, prog="uni", press=lambda prompt: ""):
        out, opened, asked = io.StringIO(), [], []

        def enter(prompt):
            asked.append(prompt)
            return press(prompt)
        with redirect_stdout(out), mock.patch("builtins.input", enter), \
                mock.patch("uni.engine.cli.main", lambda argv: opened.append(argv) or 0), \
                mock.patch.object(sys.stdin, "isatty", lambda: tty, create=True), \
                mock.patch.object(out, "isatty", lambda: tty, create=True), \
                mock.patch.object(system, "rescan_after_update", lambda: None):
            code = cli.main([], prog)
        return code, out.getvalue(), asked, opened

    def test_usage_then_enter_then_the_terminal_store(self):
        for prog in ("uni", "sunstore"):
            code, text, asked, opened = self.run_bare(True, prog)
            self.assertIn("usage:", text)
            self.assertIn("sunshine-store", text)
            self.assertEqual((code, len(asked), opened), (0, 1, [["store"]]), prog)
            self.assertIn("[ENTER]", asked[0])

    def test_ctrl_c_stays_in_the_shell(self):
        def stop(prompt):
            raise KeyboardInterrupt
        self.assertEqual(self.run_bare(True, press=stop)[3], [])

    def test_a_script_is_not_made_to_wait(self):
        code, text, asked, opened = self.run_bare(False)
        self.assertEqual((code, asked, opened), (0, [], []))


if __name__ == "__main__":
    unittest.main()
