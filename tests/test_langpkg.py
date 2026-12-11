"""Registry parsing and user-local package command contracts (no live installs)."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from uni import langpkg
from uni.backends import Candidate, NpmBackend, PipBackend, PnpmBackend, resolve_argv


class Registry(unittest.TestCase):
    def test_npm_and_pnpm_use_npm_registry_search(self):
        calls = []
        def fetch(url):
            calls.append(url)
            return {"objects": [{"package": {"name": "chalk", "version": "5.4.0", "description": "terminal colors",
                                                "links": {"homepage": "https://example.test"}}}]}
        for source in ("npm", "pnpm"):
            found = langpkg.search(source, "chalk", fetch)
            self.assertEqual((found[0].source, found[0].ref, found[0].version), (source, "chalk", "5.4.0"))
        self.assertEqual(len(calls), 2)
        self.assertTrue(all("registry.npmjs.org/-/v1/search?" in url for url in calls))

    def test_pip_uses_exact_pypi_project_json_and_normalizes_name(self):
        calls = []
        def fetch(url):
            calls.append(url)
            return {"info": {"name": "some_pkg", "version": "2.1", "summary": "summary", "project_url": "https://pypi.org/project/some_pkg/"}}
        found = langpkg.search("pip", "some-pkg", fetch)
        self.assertEqual(found[0].ref, "some_pkg")
        self.assertIn("pypi.org/pypi/some-pkg/json", calls[0])
        self.assertEqual(langpkg.search("pip", "two words", fetch), [])

    def test_pypi_project_name_mismatch_is_rejected(self):
        self.assertEqual(langpkg.search("pip", "example", lambda _url: {"info": {"name": "other"}}), [])

    def test_pnpm_installed_json_accepts_the_documented_array_shape(self):
        output = json.dumps([{"name": "global", "dependencies": {"eslint": {"version": "9.0.0"}}}])
        with mock.patch.object(langpkg, "_data_dir", return_value=Path("/tmp/uni")), \
             mock.patch("uni.langpkg.shutil.which", return_value="/bin/pnpm"), \
             mock.patch("uni.langpkg.subprocess.run", return_value=mock.Mock(stdout=output)):
            self.assertEqual(langpkg.installed("pnpm"), {"eslint"})


class Commands(unittest.TestCase):
    def test_sources_build_user_local_commands(self):
        with mock.patch.object(langpkg, "_data_dir", return_value=Path("/user/data/uni/language-packages")):
            npm = langpkg.command("npm", "install", "chalk")
            pnpm = langpkg.command("pnpm", "remove", "chalk")
        self.assertIn("--prefix", npm)
        self.assertIn("/user/data/uni/language-packages/npm", npm)
        self.assertIn("--global-dir", pnpm)
        self.assertNotIn("--global-bin-dir", pnpm)
        self.assertEqual(langpkg.command("pip", "install", "requests")[-3:], ["uni.langpkg", "install", "requests"])

    def test_invalid_names_cannot_become_arguments(self):
        for name in ("--root", "../escape", "name;touch x", "two names"):
            with self.assertRaises(ValueError):
                langpkg.command("pip", "install", name)

    def test_pip_install_uses_venv_and_records_success_only(self):
        with tempfile.TemporaryDirectory() as td, \
             mock.patch.object(langpkg, "_data_dir", return_value=Path(td)), \
             mock.patch.object(langpkg, "_pip", wraps=langpkg._pip):
            env = Path(td) / "pip" / "requests"
            py = env / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
            calls = []
            def run(argv, **kwargs):
                calls.append(argv)
                if argv[1:3] == ["-m", "venv"]:
                    py.parent.mkdir(parents=True, exist_ok=True)
                    py.touch()
                return mock.Mock(returncode=0)
            with mock.patch.object(langpkg.subprocess, "run", side_effect=run):
                self.assertEqual(langpkg._pip("install", "requests"), 0)
            self.assertTrue((env / ".uni-installed").exists())
            self.assertEqual(calls[-1][1:3], ["-m", "pip"])

    def test_backend_classes_route_to_the_shared_package_engine(self):
        self.assertEqual(NpmBackend().binary, "npm")
        self.assertEqual(PnpmBackend().binary, "pnpm")
        self.assertEqual(PipBackend().binary, "pip")
        self.assertEqual(resolve_argv(["npm", "install"]), ["npm", "install"])

    def test_windows_cmd_shims_are_resolved(self):
        from uni import backends
        with mock.patch.object(backends.sys, "platform", "win32"), \
             mock.patch.object(backends.shutil, "which", return_value=r"C:\Tools\npm.cmd"):
            self.assertEqual(resolve_argv(["npm", "install", "chalk"]),
                             [r"C:\Tools\npm.cmd", "install", "chalk"])

    def test_scoped_npm_names_are_valid_but_not_accepted_for_pip(self):
        self.assertEqual(langpkg.command("npm", "install", "@types/node")[-1], "@types/node")
        with self.assertRaises(ValueError):
            langpkg.command("pip", "install", "@types/node")

    def test_pip_remove_and_install_are_isolated_commands(self):
        install = langpkg.command("pip", "install", "requests")
        remove = langpkg.command("pip", "remove", "requests")
        self.assertEqual(install[-3:], ["uni.langpkg", "install", "requests"])
        self.assertEqual(remove[-3:], ["uni.langpkg", "remove", "requests"])


if __name__ == "__main__":
    unittest.main()
