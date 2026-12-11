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
