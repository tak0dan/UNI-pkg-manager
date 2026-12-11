import sys
import unittest
from unittest import mock

from uni import sources_setup as ss


class BrewSetup(unittest.TestCase):
    def test_linux_recipe_runs_official_installer(self):
        with mock.patch.object(sys, "platform", "linux"):
            with mock.patch("os.access", return_value=False):
                r = ss.recipe("brew", which=lambda n: None if n == "brew" else "/usr/bin/" + n)
        self.assertFalse(r.manual)
        self.assertIn("sudo -v &&", str(r.steps[0]))
        self.assertIn(ss.BREW_INSTALLER, r.steps[0].argv[-1] if hasattr(r.steps[0], "argv") else str(r.steps[0]))

    def test_missing_curl_is_manual(self):
        with mock.patch.object(sys, "platform", "linux"):
            with mock.patch("os.access", return_value=False):
                r = ss.recipe("brew", which=lambda n: None)
        self.assertTrue(r.manual)

    def test_installed_finds_brew_off_path(self):
        with mock.patch.object(sys, "platform", "linux"), mock.patch("os.access", return_value=True):
            self.assertTrue(ss.installed("brew", which=lambda n: None))


if __name__ == "__main__":
    unittest.main()


class ForeignManagers(unittest.TestCase):
    def test_pacman_system_offers_apt_dnf_zypper_with_install_recipe(self):
        with mock.patch.object(sys, "platform", "linux"), mock.patch.object(ss, "_native", return_value="pacman"):
            self.assertTrue({"apt", "dnf", "zypper"} <= set(ss.toggles()))
            r = ss.recipe("dnf", which=lambda n: None)
        self.assertFalse(r.manual)
        self.assertEqual(r.steps[0].argv[-1] if hasattr(r.steps[0], "argv") else r.steps[0].cmd[-1], "dnf")

    def test_debian_system_does_not_offer_them(self):
        with mock.patch.object(sys, "platform", "linux"), mock.patch.object(ss, "_native", return_value="apt"):
            self.assertNotIn("dnf", ss.toggles())
