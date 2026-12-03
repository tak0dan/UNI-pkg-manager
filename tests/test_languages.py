"""npm, pnpm and pip as package sources: parsing, the commands, and what they refuse."""
import io
import json
import os
import tempfile
import unittest
import urllib.error
from contextlib import redirect_stderr
from unittest import mock

from uni import backends, detect, planner, resolver, sources_setup, update
from uni.backends import BackendError, NpmBackend, PipBackend, PnpmBackend
from uni.engine import actions, prefs, system
from uni.model import Candidate, Intent

from tests.fakeworld import world

HOSTILE = ("-g", "--prefix=/", "a b", "a;rm -rf /", "$(id)", "../x", "./x", "/etc/passwd", "file:x", "git+ssh://x",
           "https://x/y", "x.tgz", "x.tar.gz", "x.whl", "", "a\nb", "@scope", "a/b/c", "npm:other", "x" * 300)


class OldFrontEnd(unittest.TestCase):
    def test_a_front_end_that_did_not_ask_never_sees_language_sources(self):
        with mock.patch.dict("os.environ", {"UNI_FRONT_END_LANGUAGES": ""}):
            found = system.linux_sources({"ID": "debian"}, lambda tool: True)
        self.assertFalse(set(found) & set(detect.LANGUAGE_SOURCES))


class Machine(unittest.TestCase):
    """A made-up machine: `answers` maps a command prefix to (exit code, output)."""

    def setUp(self):
        self.home = tempfile.mkdtemp(prefix="uni-lang-")
        self.answers: dict = {}
        self.asked: list = []
        self.tools = {"npm", "pnpm", "pip", "pip3", "python3"}
        env = {"HOME": self.home, "XDG_DATA_HOME": os.path.join(self.home, "data")}
        for patch in (mock.patch.dict(os.environ, env), mock.patch.object(os, "geteuid", return_value=1000, create=True),
                      mock.patch.object(backends, "run", self.run_),
                      mock.patch.object(backends.shutil, "which", lambda t, *a, **k: f"/usr/bin/{t}" if t in self.tools else None)):
            patch.start()
            self.addCleanup(patch.stop)

    def run_(self, argv, timeout=60, cwd=None):
        self.asked.append(argv)
        line = " ".join(argv)
        for prefix, answer in sorted(self.answers.items(), key=lambda a: -len(a[0])):
            if prefix in line:
                return answer
        return 127, ""


class Names(Machine):
    def test_hostile_names_and_versions_never_reach_a_command(self):
        self.answers["prefix"] = (0, self.home + "\n")
        for backend in (NpmBackend(), PnpmBackend(), PipBackend()):
            for bad in HOSTILE:
                for cand in (Candidate(backend.id, bad), Candidate(backend.id, "ok", pin=bad or " ")):
                    for verb in (backend.install, backend.remove):
                        with self.assertRaises(BackendError, msg=(backend.id, cand)):
                            verb([cand], True)
                self.assertEqual(backend.query(bad), [], bad)

    def test_saved_files_accept_only_package_names(self):
        for source, good in (("npm", "@angular/cli"), ("pnpm", "typescript"), ("pip", "Django"), ("pip", "ruamel.yaml")):
            self.assertIsNotNone(prefs.check_app({"source": source, "ref": good}), good)
            for bad in HOSTILE:
                self.assertIsNone(prefs.check_app({"source": source, "ref": bad}), (source, bad))
        script = prefs.install_script([{"source": "npm", "ref": "typescript"}, {"source": "pip", "ref": "x;reboot"}], False)
        self.assertIn("uni install --from npm typescript", script)
        self.assertNotIn("reboot", script)

    def test_never_as_root(self):
        os.geteuid.return_value = 0
        for backend in (NpmBackend(), PnpmBackend(), PipBackend()):
            with self.assertRaisesRegex(BackendError, "never runs as root"):
                backend.install([Candidate(backend.id, "x")], True)


class Npm(Machine):
    def test_own_prefix_when_writable_else_dot_local_never_root(self):
        self.answers["npm prefix"] = (0, os.path.join(self.home, "node") + "\n")
        (step,) = NpmBackend().install([Candidate("npm", "typescript")], True)
        self.assertEqual(step.argv, ["npm", "install", "--global", "--", "typescript@latest"])
        self.answers["npm prefix"] = (0, "/proc/nowhere\n")
        (step,) = NpmBackend().install([Candidate("npm", "@angular/cli", pin="17.0.1")], True)
        self.assertEqual(step.argv, ["npm", "install", "--global", f"--prefix={self.home}/.local", "--",
                                     "@angular/cli@17.0.1"])
        self.assertFalse(step.root)
        with mock.patch.object(backends, "_writable", return_value=False), self.assertRaisesRegex(BackendError, "sudo"):
            NpmBackend().remove([Candidate("npm", "typescript")], True)

    def test_search_info_list_outdated_update(self):
        self.answers.update({
            "npm prefix": (0, self.home),
            "npm search": (0, json.dumps([{"name": "typescript", "version": "5.0.0", "description": "TS"},
                                          {"name": "-evil", "version": "1"}])),
            "npm view --json -- typescript": (0, json.dumps({"name": "typescript", "version": "5.0.0",
                                                             "homepage": "https://x"})),
            "npm view --json -- nope": (1, json.dumps({"error": {"code": "E404"}})),
            "npm view --json -- offline": (1, json.dumps({"error": {"code": "ENOTFOUND"}})),
            "npm ls": (1, json.dumps({"dependencies": {"typescript": {"version": "4.0.0"}, "npm": {"version": "9"}}})),
            "npm outdated": (1, json.dumps({"typescript": {"current": "4.0.0", "latest": "5.0.0"},
                                            "npm": {"current": "9", "latest": "10"}})),
        })
        npm = NpmBackend()
        self.assertEqual([c.ref for c in npm.search("type")], ["typescript"])
        self.assertEqual(self.asked[-1][-2:], ["--", "type"])
        self.assertEqual(npm.query("typescript")[0].url, "https://x")
        self.assertEqual(npm.query("nope"), [])
        with self.assertRaises(BackendError):        # could not ask is not "no such package"
            npm.query("offline")
        self.assertEqual(npm.listing(), {"typescript": "4.0.0"})
        self.assertTrue(npm.installed("typescript"))
        self.assertEqual(npm.outdated(), [("typescript", "4.0.0", "5.0.0")])
        self.assertEqual(npm.update(True)[0].argv[-1], "typescript@latest")

    def test_a_broken_tool_is_an_error_not_an_empty_list(self):
        self.answers["npm prefix"] = (0, self.home)
        for verb in (NpmBackend().listing, NpmBackend().outdated, lambda: NpmBackend().search("x")):
            with self.assertRaises(BackendError):
                verb()
        self.assertFalse(NpmBackend().installed("x"))


class Pnpm(Machine):
    def test_needs_its_own_global_folder(self):
        self.answers["pnpm bin"] = (1, "")
        with self.assertRaisesRegex(BackendError, "pnpm setup"):
            PnpmBackend().install([Candidate("pnpm", "x")], True)
        self.answers.update({"pnpm bin": (0, self.home + "/bin"), "pnpm root": (0, "/proc/1")})
        with self.assertRaisesRegex(BackendError, "sudo"):
            PnpmBackend().install([Candidate("pnpm", "x")], True)

    def test_list_outdated_commands_and_search_through_npm(self):
        self.answers.update({
            "pnpm bin": (0, self.home), "pnpm root": (0, self.home),
            "pnpm ls": (0, json.dumps([{"dependencies": {"serve": {"version": "14.0.0"}}}])),
            "pnpm outdated": (1, json.dumps({"serve": {"current": "14.0.0", "latest": "14.2.0"}})),
            "npm search": (0, json.dumps([{"name": "serve", "version": "14.2.0"}])),
        })
        pnpm = PnpmBackend()
        self.assertEqual(pnpm.listing(), {"serve": "14.0.0"})
        self.assertEqual(pnpm.outdated(), [("serve", "14.0.0", "14.2.0")])
        self.assertEqual(pnpm.search("serve")[0].source, "pnpm")
        self.assertEqual(pnpm.install([Candidate("pnpm", "serve")], True)[0].argv,
                         ["pnpm", "add", "--global", "--", "serve@latest"])
        self.assertEqual(pnpm.remove([Candidate("pnpm", "serve")], True)[0].argv,
                         ["pnpm", "remove", "--global", "--", "serve"])
        self.tools.discard("npm")
        with self.assertRaisesRegex(BackendError, "needs npm"):
            pnpm.search("serve")


class Pip(Machine):
    def make_env(self):
        env = backends.pip_env_dir()
        os.makedirs(os.path.join(env, "bin"))
        for name in ("pyvenv.cfg", "bin/python"):
            open(os.path.join(env, name), "w").close()

    def test_pipx_first(self):
        self.tools.add("pipx")
        self.answers["pipx list"] = (0, json.dumps({"venvs": {"black": {"metadata": {"main_package":
                                     {"package": "black", "package_version": "24.0"}}}}}))
        pip = PipBackend()
        self.assertEqual(pip.install([Candidate("pip", "black", pin="24.1")], True)[0].argv,
                         ["pipx", "install", "--force", "black==24.1"])
        self.assertEqual(pip.remove([Candidate("pip", "Black")], True)[0].argv, ["pipx", "uninstall", "black"])
        self.assertEqual(pip.listing(), {"black": "24.0"})
        with mock.patch.object(pip, "query", return_value=[Candidate("pip", "black", "24.1")]):
            self.assertEqual(pip.outdated(), [("black", "24.0", "24.1")])
        with mock.patch.object(pip, "query", return_value=[Candidate("pip", "black", "24.0.0")]):
            self.assertEqual(pip.outdated(), [])

    def test_own_environment_without_pipx_and_never_the_system_python(self):
        self.answers["import venv, ensurepip"] = (0, "")
        pip = PipBackend()
        make, install = pip.install([Candidate("pip", "requests")], True)
        env = backends.pip_env_dir()
        self.assertEqual(make.argv, ["/usr/bin/python3", "-m", "venv", env])
        self.assertEqual(install.argv[0], os.path.join(env, "bin", "python"))
        self.assertIn("--require-virtualenv", install.argv)
        self.assertEqual(install.argv[-3:], ["install", "--", "requests"])
        for step in (make, install):
            self.assertFalse(step.root)
            self.assertNotIn("--break-system-packages", step.argv)
        self.assertIn("uni's own environment", pip.notices([])[0])

    def test_refuses_when_there_is_nowhere_of_the_users(self):
        self.answers["import venv, ensurepip"] = (1, "")
        with self.assertRaisesRegex(BackendError, "never installs into it"):
            PipBackend().install([Candidate("pip", "requests")], True)
        os.makedirs(backends.pip_env_dir())
        open(os.path.join(backends.pip_env_dir(), "precious"), "w").close()
        with self.assertRaisesRegex(BackendError, "not a virtual environment"):
            PipBackend().install([Candidate("pip", "requests")], True)

    def test_list_remove_update_in_own_environment(self):
        self.make_env()
        rows = [{"name": "requests", "version": "2.0"}, {"name": "pip", "version": "24"}]
        self.answers.update({
            "list --not-required": (0, json.dumps(rows)),
            "list --outdated": (0, json.dumps([{"name": "requests", "version": "2.0", "latest_version": "2.1"}])),
        })
        pip = PipBackend()
        self.assertEqual(pip.listing(), {"requests": "2.0"})
        self.assertEqual(pip.outdated(), [("requests", "2.0", "2.1")])
        (step,) = pip.remove([Candidate("pip", "requests")], False)
        self.assertEqual(step.argv[-3:], ["uninstall", "--", "requests"])
        self.assertTrue(step.interactive)       # pip asks
        self.assertEqual(pip.update(True)[0].argv[-4:], ["install", "--upgrade", "--", "requests"])
        for name in ("pip", "left-pad"):
            with self.assertRaisesRegex(BackendError, "not installed"):
                pip.remove([Candidate("pip", name)], True)

    def test_search_is_an_exact_lookup(self):
        class Answer(io.BytesIO):
            def __enter__(self):
                return self

        body = json.dumps({"info": {"name": "Django", "version": "5.0", "summary": "web"}}).encode()
        with mock.patch.object(backends.urllib.request, "urlopen", return_value=Answer(body)) as asked:
            self.assertEqual(PipBackend().search(" django ")[0].version, "5.0")
            self.assertTrue(asked.call_args[0][0].endswith("/django/json"))
        for code, empty in ((404, True), (503, False)):
            error = urllib.error.HTTPError("u", code, "x", None, None)
            with mock.patch.object(backends.urllib.request, "urlopen", side_effect=error):
                if empty:
                    self.assertEqual(PipBackend().query("nope"), [])
                else:
                    with self.assertRaises(BackendError):
                        PipBackend().query("nope")
        self.assertIn("no search service", PipBackend.search_note)


class Hierarchy(unittest.TestCase):
    def ctx(self, **packages):
        ctx = world("apt", ["npm", "apt"], packages)        # even ranked first by number
        return ctx

    def setUp(self):
        class Fake(NpmBackend):
            def query(self, name):
                return [Candidate("npm", name, "2.0")] if name in ("yq", "onlynpm") else []

            def search(self, term):
                return self.query(term)

            def _where(self):
                return []

        patch = mock.patch.object(os, "geteuid", return_value=1000, create=True)
        patch.start()
        self.addCleanup(patch.stop)
        self.context = world("apt", ["npm", "apt"], {"apt": ["jq"]})
        self.context.backends["npm"] = Fake({"enabled": True})

    def test_a_plain_name_never_resolves_to_a_language_source(self):
        for name in ("onlynpm", "yq"):
            res = resolver.resolve(name, self.context)
            self.assertEqual(res.ranked, [], name)
            self.assertNotIn("npm", [s.cand.source for s in res.suggestions])
        self.assertEqual(self.context.enabled_ids()[-1], "npm")

    def test_named_or_pinned_it_does(self):
        res = resolver.resolve("onlynpm@1.5", self.context, "npm")
        self.assertEqual((res.best.ref, res.best.pin), ("onlynpm", "1.5"))
        self.context.cfg["pins"] = {"onlynpm": "npm"}
        self.assertEqual(resolver.resolve("onlynpm", self.context).best.source, "npm")

    def test_scoped_names_and_pip_versions(self):
        self.assertEqual(resolver.language_name("@angular/cli", "npm").name, "@angular/cli")
        spec = resolver.language_name("@angular/cli@17", "npm")
        self.assertEqual((spec.name, spec.version), ("@angular/cli", "17"))
        spec = resolver.language_name("black==24.1", "pip")
        self.assertEqual((spec.name, spec.version), ("black", "24.1"))

    def test_a_refusal_is_a_plan_error(self):
        draft = planner.draft(Intent("install", ["onlynpm"], source="npm"), self.context)
        os.geteuid.return_value = 0
        with self.assertRaisesRegex(planner.PlanError, "root"):
            planner.finalize(draft, [draft.resolutions[0].best], self.context, self.context.cfg)

    def test_order_is_behind_native_and_apps_and_ahead_of_foreign(self):
        order = detect.ordered(["pip", "dnf", "apt", "flatpak", "npm"], "dnf")
        self.assertEqual(order, ["dnf", "flatpak", "npm", "pip", "apt"])
        self.assertEqual(detect.foreign_last(["npm", "apt", "dnf"], "dnf"), ["dnf", "npm", "apt"])

    def test_update_everything_takes_them_only_when_on(self):
        class Quiet(NpmBackend):
            def update(self, yes):
                return [backends.Step(["npm", "x"])]

        for options, only, there in (({}, None, False), ({"enabled": True}, None, True), ({}, ["npm"], True)):
            found = update.sections({"npm": Quiet(options)}, only=only, native="apt")
            self.assertEqual(bool(found), there)

        class Refuses(NpmBackend):
            def update(self, yes):
                raise backends.Refused("npm", "no")

        with redirect_stderr(io.StringIO()) as err:
            self.assertEqual(update.sections({"npm": Refuses({"enabled": True})}, native="apt"), [])
        self.assertIn("no", err.getvalue())


class Store(unittest.TestCase):
    def test_offered_but_off(self):
        sources = system.linux_sources({"ID": "debian"}, lambda t: True)
        self.assertEqual(sources[-3:], detect.LANGUAGE_SOURCES)
        with mock.patch.object(prefs, "ALL_SOURCES", ("apt", "flatpak", "npm")):
            cfg = {"sources": ["apt"], "hierarchy": ["apt"], "seen_sources": ["apt"]}
            prefs.adopt_new_sources(cfg)
            self.assertEqual(cfg["sources"], ["apt", "flatpak"])
            self.assertEqual(cfg["hierarchy"], ["apt", "flatpak", "npm"])

    def test_queue_runs_uni_commands_as_the_user(self):
        class Fake(NpmBackend):
            def _check(self, cands):
                pass

            def _where(self):
                return []

        from uni.engine import backend as store

        with mock.patch.object(store, "language_backend", lambda s: Fake()), \
                mock.patch.object(actions.system, "family", return_value="apt"):
            (step,) = actions.plan([actions.Change("npm", "serve", "serve")], helper="")
        self.assertEqual(step.argv, ["npm", "install", "--global", "--", "serve@latest"])
        self.assertEqual(len(step.changes), 1)

    def test_enable_recipes(self):
        which = lambda t: "/usr/bin/" + t if t.startswith(("apt", "dpkg")) else None  # noqa: E731
        with mock.patch.object(sources_setup, "_native", return_value="apt"), \
                mock.patch.object(sources_setup, "toggles", return_value=sources_setup.TOGGLES_LINUX):
            self.assertEqual(sources_setup.recipe("npm", which).steps[0].argv, ["apt-get", "install", "-y", "npm"])
            self.assertTrue(sources_setup.recipe("pnpm", which).manual)


if __name__ == "__main__":
    unittest.main()
