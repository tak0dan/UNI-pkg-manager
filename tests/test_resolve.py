"""Translation between ecosystems: every direction, every decoration, impostors, offline, ambiguity."""

from __future__ import annotations

import contextlib
import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from uni import appstream, backends, cli, config, frontends, names, planner, repology, resolver
from uni.model import Candidate, Intent, Invalid, Passthrough

from .fakeworld import SHIPPED, catalogue, run, world

EVERY = ("pacman", "apt", "dnf", "zypper", "aur", "flatpak", "snap", "nix", "brew", "winget", "scoop",
         "choco", "msstore", "appimage")
# The command syntax a user of that ecosystem types; ecosystems without one are typed as `uni`.
SYNTAX_OF = {"pacman": "pacman -S", "aur": "pacman -S", "apt": "apt install", "dnf": "dnf install",
             "zypper": "zypper install", "flatpak": "flatpak install", "winget": "winget install",
             "scoop": "scoop install", "choco": "choco install", "brew": "brew install",
             "snap": "uni install", "nix": "uni install", "msstore": "uni install", "appimage": "uni install"}
SYSTEM = ("pacman", "apt", "dnf", "zypper")
PROGRAMS = ("firefox", "vlc", "gimp", "discord", "telegram", "obs-studio", "vscode", "steam", "neovim",
            "spotify", "ripgrep", "fd", "nodejs", "7zip", "obsidian")


def host_for(target: str) -> str:
    return target if target in SYSTEM else ("winget" if target in ("winget", "msstore") else "pacman")


def target_world(target: str, **kw):
    native = host_for(target)
    order = [target] if target == native else [target, native]
    return world(native, order, {sid: catalogue(sid) for sid in order}, **kw)


def chosen(plan):
    return [(c.source, c.ref) for _, c in plan.items]


class DirectionTests(unittest.TestCase):
    """For every program: type each ecosystem's name in that ecosystem's syntax, with each other
    source ranked first, and expect that source's own name."""

    def test_every_direction(self):
        checked, per_pair = 0, set()
        for program in PROGRAMS:
            for source in EVERY:
                typed = SHIPPED.names_in(program, source) or (
                    SHIPPED.names_in(program, "cask") if source == "brew" else [])
                if not typed:
                    continue
                for target in EVERY:
                    wanted = SHIPPED.names_in(program, target)
                    casks = SHIPPED.names_in(program, "cask") if target == "brew" else []
                    if target == source or not (wanted or casks):
                        continue
                    verb = SYNTAX_OF[source]
                    ctx = target_world(target)
                    # A system manager's own spelling beats the table on its own host only.
                    intent, draft, plan = run(ctx, f"{verb} {typed[0]}")
                    meant = draft.resolutions[0].identity
                    if meant.how == "ambiguous":
                        self.assertIsNone(plan, f"{verb} {typed[0]}")
                        continue
                    if plan is None:
                        # Only allowed when the typed spelling means another program in that namespace.
                        self.assertNotEqual(meant.program, program, f"{verb} {typed[0]} -> {target}: "
                                                                    f"{draft.failures}")
                        continue
                    if meant.program != program:
                        continue  # the same spelling is another program in this namespace (checked elsewhere)
                    source_id, ref = chosen(plan)[0]
                    self.assertEqual(source_id, target, f"{verb} {typed[0]} -> {target}")
                    self.assertIn(ref, wanted + casks, f"{verb} {typed[0]} -> {target}")
                    checked += 1
                    per_pair.add((source, target))
        self.assertGreater(checked, 900)
        self.assertGreater(len(per_pair), 120)

    def test_owner_examples(self):
        ctx = world("apt", ["apt", "flatpak"], {"apt": ["firefox"], "flatpak": ["org.mozilla.firefox"]})
        _, _, plan = run(ctx, "flatpak install org.mozilla.firefox")
        self.assertEqual(plan.commands(), [["apt", "install", "firefox"]])
        _, _, plan = run(ctx, "winget install Mozilla.Firefox")
        self.assertEqual(plan.commands(), [["apt", "install", "firefox"]])
        ctx = world("apt", ["flatpak", "apt"], {"apt": ["firefox"], "flatpak": ["org.mozilla.firefox"]})
        _, _, plan = run(ctx, "apt install firefox")
        self.assertEqual(plan.commands(), [["flatpak", "install", "flathub", "org.mozilla.firefox"]])

    def test_falls_to_the_next_source_and_says_why(self):
        ctx = world("pacman", ["flatpak", "pacman"], {"pacman": ["ripgrep"]})
        _, _, plan = run(ctx, "apt install ripgrep")
        self.assertEqual(plan.commands(), [["pacman", "-S", "ripgrep"]])
        text = "\n".join(plan.render())
        for part in ("Understood as: install ripgrep -> pacman ripgrep", "'ripgrep' in apt syntax",
                     "evidence: uni's curated table", "your list", "priorities: flatpak 1, pacman 2",
                     "skipped:  flatpak:"):
            self.assertIn(part, text)
        self.assertEqual(plan.to_dict()["resolution"][0]["skipped_sources"][0]["source"], "flatpak")

    def test_remove_is_translated_to_what_is_installed(self):
        ctx = world("pacman", ["pacman", "flatpak"], {"pacman": ["firefox"], "flatpak": ["org.mozilla.firefox"]},
                    installed={"flatpak": {"org.mozilla.firefox"}})
        _, _, plan = run(ctx, "apt remove firefox")
        self.assertEqual(plan.commands(), [["flatpak", "uninstall", "org.mozilla.firefox"]])

    def test_pin_by_program_name(self):
        ctx = world("pacman", ["pacman", "flatpak"], {"pacman": ["firefox"], "flatpak": ["org.mozilla.firefox"]},
                    pins={"firefox": "flatpak"})
        _, _, plan = run(ctx, "winget install Mozilla.Firefox")
        self.assertEqual(chosen(plan), [("flatpak", "org.mozilla.firefox")])


class HomonymTests(unittest.TestCase):
    """One spelling, different programs."""

    def ctx(self, native="pacman", order=("pacman",)):
        return world(native, list(order), {sid: catalogue(sid) for sid in order})

    def test_yq_depends_on_who_is_asking(self):
        for line, ref in (("pacman -S yq", "yq"), ("apt install yq", "yq"),
                          ("brew install yq", "go-yq"), ("scoop install yq", "go-yq"),
                          ("choco install yq", "go-yq"), ("winget install MikeFarah.yq", "go-yq"),
                          ("brew install python-yq", "yq")):
            _, draft, plan = run(self.ctx(), line)
            self.assertEqual(chosen(plan), [("pacman", ref)], line)

    def test_ambiguous_spelling_installs_nothing(self):
        ctx = self.ctx()
        _, draft, plan = run(ctx, "winget install yq")
        self.assertIsNone(plan)
        res = draft.resolutions[0]
        self.assertEqual((res.identity.how, res.ranked), ("ambiguous", []))
        self.assertEqual({s.cand.ref for s in res.suggestions}, {"yq", "go-yq"})
        self.assertIn("names different programs", res.error)

    def test_code_is_the_open_build_on_arch_and_microsofts_in_apt(self):
        pk = {"pacman": ["code"], "flatpak": ["com.visualstudio.code", "com.visualstudio.code-oss"]}
        ctx = world("pacman", ["pacman", "flatpak"], pk)
        _, _, plan = run(ctx, "pacman -S code")
        self.assertEqual(chosen(plan), [("pacman", "code")])
        _, _, plan = run(ctx, "apt install code")
        self.assertEqual(chosen(plan), [("flatpak", "com.visualstudio.code")])
        _, _, plan = run(ctx, "winget install Microsoft.VisualStudioCode")
        self.assertEqual(chosen(plan), [("flatpak", "com.visualstudio.code")])

    def test_a_listed_collision_is_never_crossed(self):
        # In Debian trixie, `slack` is a configuration management tool, not the chat client.
        ctx = world("pacman", ["flatpak"], {"flatpak": ["com.slack.Slack"]})
        _, draft, plan = run(ctx, "apt install slack")
        self.assertIsNone(plan)
        self.assertEqual(draft.resolutions[0].identity.how, "collision")

    def test_explicit_source_clash_asks(self):
        # brew's yq is mikefarah's; pacman's package of the same spelling is another program.
        ctx = self.ctx()
        _, draft, plan = run(ctx, "brew install yq --pacman")
        self.assertIsNone(plan)
        self.assertEqual(sorted(c.ref for c in draft.resolutions[0].ranked), ["go-yq", "yq"])
        self.assertTrue(draft.resolutions[0].tie)


class ImpostorTests(unittest.TestCase):
    # (A different letter case of a real id is not in this list: it is the same owner's reverse domain,
    # and Flathub and distros really do disagree on case, as in org.videolan.VLC / org.videolan.vlc.)
    IMPOSTORS = ("org.evil.firefox", "com.example.vlc", "io.github.attacker.discord", "org.mozi11a.firefox",
                 "org.mozilla.firefox.evil", "Evil.Firefox", "evilcorp/tap/firefox", "firefox-free",
                 "firefoxx", "python-firefox")

    def stream(self):
        return appstream.AppStream(
            distro=[("org.mozilla.firefox", "firefox", "https://www.mozilla.org/firefox/")],
            flathub=[("org.mozilla.firefox", "", "https://www.mozilla.org/firefox/"),
                     ("org.evil.firefox", "", "https://www.mozilla.org/firefox/")])

    def test_no_impostor_becomes_the_real_program(self):
        for source in ("pacman", "apt", "flatpak"):
            for name in self.IMPOSTORS:
                for yes in ("", " -y"):
                    native = "apt" if source == "apt" else "pacman"
                    order = [source] if source == native else [source, native]
                    ctx = world(native, order, {sid: catalogue(sid) for sid in order}, stream=self.stream())
                    _, draft, plan = run(ctx, f"uni install {name}{yes}")
                    self.assertIsNone(plan, f"{name} on {source}: {plan and plan.commands()}")
                    self.assertEqual(draft.resolutions[0].ranked, [], name)

    def test_the_look_alike_is_only_suggested_with_the_command_to_accept_it(self):
        ctx = world("pacman", ["pacman"], {"pacman": ["firefox"]})
        _, draft, plan = run(ctx, "flatpak install org.evil.firefox -y")
        self.assertIsNone(plan)
        self.assertEqual(draft.failures[0][0], resolver.EXIT_NOT_FOUND)
        self.assertIn("never installs these by itself", draft.failures[0][1])
        self.assertIn("only the last part", draft.failures[0][1])
        self.assertIn("uni install firefox --from pacman", draft.failures[0][1])

    def test_accepting_a_suggestion_by_naming_the_source(self):
        ctx = world("pacman", ["pacman"], {"pacman": ["firefox"]})
        _, _, plan = run(ctx, "uni install firefox --from pacman")
        self.assertEqual(plan.commands(), [["pacman", "-S", "firefox"]])

    def test_impostor_typed_with_flatpak_first_installs_only_itself(self):
        ctx = world("pacman", ["flatpak", "pacman"],
                    {"pacman": ["firefox"], "flatpak": ["org.evil.firefox", "org.mozilla.firefox"]})
        _, _, plan = run(ctx, "flatpak install org.evil.firefox")
        self.assertEqual(chosen(plan), [("flatpak", "org.evil.firefox")])

    def test_same_spelling_in_an_open_repository_is_not_enough(self):
        for source in ("snap", "choco", "scoop", "nix", "appimage", "brew"):
            ctx = world("pacman", [source], {source: ["sometool"]})
            _, draft, plan = run(ctx, "apt install sometool -y")
            self.assertIsNone(plan, source)
            self.assertEqual([s.cand.ref for s in draft.resolutions[0].suggestions], ["sometool"], source)

    def test_winget_display_name_is_not_identity(self):
        impostor = Candidate("winget", "Evil.Firefox", "1", "firefox")
        ctx = world("winget", ["winget"], {})
        ctx.backends["winget"].query = lambda name: [impostor] if name.lower() == "firefox" else []
        _, draft, plan = run(ctx, "uni install firefox -y")
        self.assertIsNone(plan)

    def test_names_from_outside_cannot_become_options(self):
        self.assertFalse(names.safe_ref("--force"))
        self.assertFalse(names.safe_ref("a b"))
        for good in ("g++", "org.mozilla.firefox", "node@22", "gtk+-3.0"):
            self.assertTrue(names.safe_ref(good), good)
        ctx = world("pacman", ["pacman"], {"pacman": [Candidate("pacman", "--overwrite=*")]},
                    db=resolver.PackageDB(aliases={"x": {"pacman": ["--overwrite=*"]}}))
        _, _, plan = run(ctx, "uni install x")
        self.assertIsNone(plan)


class DecorationParsingTests(unittest.TestCase):
    def spec(self, syntax, term, **hints):
        return names.parse_name(term, syntax, "pacman", hints, SHIPPED.known)

    def test_every_form(self):
        cases = [
            ("flatpak", "app/org.mozilla.firefox/x86_64/stable",
             {"name": "org.mozilla.firefox", "arch": "x86_64", "branch": "stable"}),
            ("flatpak", "org.mozilla.firefox//beta", {"name": "org.mozilla.firefox", "branch": "beta", "arch": ""}),
            ("pacman", "extra/firefox", {"name": "firefox", "repo": "extra"}),
            ("pacman", "aur/yay-bin", {"name": "yay-bin", "repo": "aur"}),
            ("pacman", "bash>=5.2", {"name": "bash", "op": ">=", "version": "5.2"}),
            ("apt", "firefox=128.0-1", {"name": "firefox", "version": "128.0-1"}),
            ("apt", "firefox/trixie-backports", {"name": "firefox", "release": "trixie-backports"}),
            ("apt", "libc6:i386", {"name": "libc6", "arch": "i386"}),
            ("apt", "wine:amd64=10.0-1", {"name": "wine", "arch": "amd64", "version": "10.0-1"}),
            ("dnf", "firefox.x86_64", {"name": "firefox", "arch": "x86_64"}),
            ("dnf", "vim-enhanced-9.1.1-1.fc43.x86_64",
             {"name": "vim-enhanced", "version": "9.1.1-1.fc43", "arch": "x86_64"}),
            ("dnf", "ripgrep-14.1.1", {"name": "ripgrep", "version": "14.1.1"}),
            ("dnf", "java-21-openjdk", {"name": "java-21-openjdk", "version": ""}),
            ("dnf", "python3.13", {"name": "python3.13", "arch": ""}),
            ("zypper", "repo-oss:vlc", {"name": "vlc", "repo": "repo-oss"}),
            ("uni", "nixpkgs#firefox", {"name": "firefox", "flake": "", "origin": "nix"}),
            ("uni", "nixpkgs/nixos-25.05#firefox", {"name": "firefox", "flake": "nixpkgs/nixos-25.05"}),
            ("brew", "homebrew/cask/firefox", {"name": "firefox", "cask": True, "repo": ""}),
            ("brew", "homebrew/core/ripgrep", {"name": "ripgrep", "cask": False}),
            ("brew", "someone/tap/ripgrep", {"name": "ripgrep", "repo": "someone/tap"}),
            ("brew", "node@22", {"name": "node", "version": "22", "at": True}),
            ("scoop", "extras/firefox", {"name": "firefox", "repo": "extras"}),
            ("scoop", "ripgrep@14.1.1", {"name": "ripgrep", "version": "14.1.1"}),
            ("uni", "libc6:i386", {"name": "libc6", "arch": "i386"}),
        ]
        for syntax, term, expected in cases:
            spec = self.spec(syntax, term)
            for key, value in expected.items():
                self.assertEqual(getattr(spec, key), value, f"{syntax} {term}: {key}")

    def parse(self, syntax, *args, remotes=()):
        ctx = frontends.ParseCtx(known_sources=frozenset({"pacman", "apt", "flatpak", "brew"}),
                                 remotes=lambda: set(remotes))
        return frontends.parse(syntax, list(args), ctx)

    def test_syntax_options(self):
        p = self.parse("winget", "install", "-e", "--id", "Mozilla.Firefox")
        self.assertEqual((p.terms, p.hints_for("Mozilla.Firefox")), (["Mozilla.Firefox"], {"eco": "winget"}))
        p = self.parse("winget", "install", "--id=Mozilla.Firefox", "-v", "128.0", "--source", "winget")
        self.assertEqual((p.terms, p.hints), (["Mozilla.Firefox"], {"version": "128.0"}))
        p = self.parse("winget", "install", "--source", "msstore", "9NCBCSZSJRSB")
        self.assertEqual(p.hints, {"eco": "msstore"})
        p = self.parse("choco", "install", "firefox", "--version=128.0", "-y")
        self.assertEqual((p.terms, p.hints, p.yes), (["firefox"], {"version": "128.0"}, True))
        p = self.parse("brew", "install", "--cask", "firefox")
        self.assertEqual((p.terms, p.hints), (["firefox"], {"cask": True}))
        p = self.parse("flatpak", "install", "flathub", "org.mozilla.firefox")  # without flatpak installed
        self.assertEqual((p.terms, p.hints), (["org.mozilla.firefox"], {"remote": "flathub"}))

    def test_unknown_options_and_manager_only_operations_pass_through(self):
        for syntax, args in (("apt", ["install", "foo-"]), ("apt", ["install", "./x.deb"]),
                             ("apt", ["install", "-t", "trixie", "x"]), ("dnf", ["install", "@development-tools"]),
                             ("winget", ["install", "--id", "A.B", "--scope", "machine"]),
                             ("winget", ["--version"]), ("winget", ["install", "--source", "mycorp", "x"]),
                             ("choco", ["install", "x", "--pre"]), ("brew", ["upgrade"]),
                             ("brew", ["install", "--HEAD", "x"]), ("scoop", ["install", "-g", "git"]),
                             ("pacman", ["-U", "x.pkg.tar.zst"]), ("pacman", ["-S", "/tmp/x.pkg.tar.zst"]),
                             ("zypper", ["install", "pattern:devel"]),
                             ("flatpak", ["install", "https://example.org/x.flatpakref"])):
            result = self.parse(syntax, *args)
            self.assertIsInstance(result, Passthrough, f"{syntax} {args}")
            self.assertEqual(result.argv, [syntax, *args])

    def test_version_with_two_packages_is_refused(self):
        self.assertIsInstance(self.parse("choco", "install", "a", "b", "--version", "1"), Invalid)


class DecorationHonourTests(unittest.TestCase):
    """A decoration that means something is honoured in the target's command, or refused aloud."""

    def plan(self, line, native, order, packages):
        return run(world(native, order, packages), line)

    def commands(self, line, native, order, packages=None):
        packages = packages or {sid: catalogue(sid) for sid in order}
        _, draft, plan = self.plan(line, native, order, packages)
        self.assertIsNotNone(plan, f"{line}: {draft.failures}")
        return plan

    def refused(self, line, native, order, packages=None, *needles):
        packages = packages or {sid: catalogue(sid) for sid in order}
        _, draft, plan = self.plan(line, native, order, packages)
        self.assertIsNone(plan, f"{line}: {plan and plan.commands()}")
        self.assertEqual(draft.failures[0][0], resolver.EXIT_REFUSED, draft.failures)
        for needle in needles:
            self.assertIn(needle, draft.failures[0][1])

    def test_same_ecosystem_passes_natively(self):
        for line, native, expected in (
                ("apt install firefox=128.0-1", "apt", ["apt", "install", "firefox=128.0-1"]),
                ("apt install firefox/trixie-backports", "apt", ["apt", "install", "firefox/trixie-backports"]),
                ("apt install firefox:i386", "apt", ["apt", "install", "firefox:i386"]),
                ("dnf install firefox.i686", "dnf", ["dnf", "install", "firefox.i686"]),
                ("dnf install ripgrep-14.1.1-1.fc43.x86_64", "dnf",
                 ["dnf", "install", "ripgrep-14.1.1-1.fc43.x86_64"]),
                ("pacman -S extra/firefox", "pacman", ["pacman", "-S", "extra/firefox"]),
                ("pacman -S bash>=5.2", "pacman", ["pacman", "-S", "bash>=5.2"]),
                ("zypper install ripgrep=14.1.1-1.1", "zypper", ["zypper", "install", "ripgrep=14.1.1-1.1"])):
            packages = {native: catalogue(native) + ["bash"]}
            self.assertEqual(self.commands(line, native, [native], packages).commands()[0], expected, line)

    def test_apt_architecture_and_version_together(self):
        """apt writes it name:arch=version."""
        plan = self.commands("apt install firefox:i386=128.0-1", "apt", ["apt"])
        self.assertEqual(plan.commands()[0], ["apt", "install", "firefox:i386=128.0-1"])

    def test_cross_ecosystem_version_needs_the_same_upstream_version(self):
        packages = {"apt": [Candidate("apt", "ripgrep", "14.1.1-1+b4")]}
        plan = self.commands("winget install BurntSushi.ripgrep.MSVC --version 14.1.1", "apt", ["apt"], packages)
        self.assertEqual(plan.commands(), [["apt", "install", "ripgrep=14.1.1-1+b4"]])
        self.assertIn("matches apt's 14.1.1-1+b4", "\n".join(plan.render()))
        self.refused("choco install ripgrep --version 13.0.0", "apt", ["apt"], packages,
                     "version '13.0.0'", "offers 14.1.1-1+b4")

    def test_version_that_no_source_can_take_is_refused_not_dropped(self):
        for line in ("apt install firefox=1.2.3", "choco install firefox --version 1.2.3", "dnf install firefox-1.2.3"):
            self.refused(line, "pacman", ["flatpak"], {"flatpak": ["org.mozilla.firefox"]},
                         "flatpak cannot install a chosen version")

    def test_a_lower_source_that_can_honour_is_used(self):
        packages = {"flatpak": ["org.mozilla.firefox"], "apt": [Candidate("apt", "firefox", "128.0-1")]}
        plan = self.commands("winget install Mozilla.Firefox --version 128.0", "apt", ["flatpak", "apt"], packages)
        self.assertEqual(plan.commands(), [["apt", "install", "firefox=128.0-1"]])
        self.assertIn("flatpak: has org.mozilla.firefox, but cannot honour", "\n".join(plan.render()))

    def test_winget_and_choco_version_options(self):
        for target, expected in (("winget", ["--version", "128.0"]), ("choco", ["--version", "128.0"])):
            line = {"winget": "winget install --id Mozilla.Firefox --version 128.0",
                    "choco": "choco install firefox --version 128.0"}[target]
            argv = self.commands(line, "winget", [target]).commands()[0]
            self.assertIn(expected[0], argv)
            self.assertEqual(argv[argv.index("--version") + 1], "128.0")

    def test_branch(self):
        plan = self.commands("flatpak install flathub-beta org.mozilla.firefox//beta", "apt", ["flatpak"])
        self.assertEqual(plan.commands(), [["flatpak", "install", "flathub-beta", "org.mozilla.firefox//beta"]])
        self.refused("flatpak install org.mozilla.firefox//beta", "apt", ["apt"], None, "branch 'beta'")
        self.refused("flatpak install flathub-beta org.mozilla.firefox", "apt", ["apt"], None,
                     "remote 'flathub-beta'")
        plan = self.commands("flatpak install flathub app/org.mozilla.firefox/x86_64/stable", "apt", ["apt"])
        self.assertEqual(plan.commands(), [["apt", "install", "firefox"]])
        self.assertIn("usual remote", "\n".join(plan.render()))

    def test_architecture(self):
        with mock.patch.object(names, "host_arch", return_value="x86_64"):
            plan = self.commands("apt install firefox:amd64", "pacman", ["pacman"])
            self.assertEqual(plan.commands(), [["pacman", "-S", "firefox"]])
            self.assertIn("this machine's own", "\n".join(plan.render()))
            self.refused("apt install firefox:arm64", "pacman", ["pacman"], None, "architecture 'arm64'")
            self.refused("dnf install firefox.i686", "pacman", ["pacman"], None, "architecture 'i686'")

    def test_release_repository_tap_bucket_and_flake_cannot_cross(self):
        self.refused("apt install firefox/trixie-backports", "pacman", ["pacman"], None, "release")
        self.refused("pacman -S extra-testing/firefox", "apt", ["apt"], None, "repository 'extra-testing'")
        self.refused("pacman -S chaotic-aur/firefox", "apt", ["apt"], None, "chaotic-aur")
        self.refused("brew install someone/tap/ripgrep", "pacman", ["pacman"], None, "tap 'someone/tap'")
        self.refused("uni install nixpkgs/nixos-25.05#firefox", "pacman", ["pacman"], None, "flake")

    def test_third_party_scoop_bucket(self):
        _, draft, plan = self.plan("scoop install mybucket/ripgrep", "pacman", ["pacman"], {"pacman": ["ripgrep"]})
        self.assertIsNone(plan)
        self.assertIn("third-party bucket", draft.failures[0][1])

    def test_default_prefixes_only_identify(self):
        for line in ("pacman -S extra/firefox", "scoop install extras/firefox", "brew install --cask firefox",
                     "brew install homebrew/cask/firefox", "uni install nixpkgs#firefox", "pacman -S aur/firefox"):
            plan = self.commands(line, "apt", ["apt"])
            self.assertEqual(plan.commands(), [["apt", "install", "firefox"]], line)

    def test_nix_flake_stays_nix(self):
        plan = self.commands("uni install nixpkgs/nixos-25.05#firefox", "pacman", ["nix"])
        self.assertIn("nixpkgs/nixos-25.05#firefox", plan.commands()[0])

    def test_brew_versioned_formula(self):
        plan = self.commands("brew install node@22", "pacman", ["brew"], {"brew": ["node@22", "node"]})
        self.assertEqual(plan.commands(), [["brew", "install", "--formula", "node@22"]])
        self.refused("brew install node@22", "pacman", ["pacman"],
                     {"pacman": [Candidate("pacman", "nodejs", "25.1.0-1")]}, "version '22'")

    def test_variants_are_different_packages(self):
        ctx = world("apt", ["apt"], {"apt": ["firefox-esr"]})
        _, draft, plan = run(ctx, "flatpak install org.mozilla.firefox -y")
        self.assertIsNone(plan)
        self.assertIn("variant", draft.failures[0][1])
        ctx = world("apt", ["apt"], {"apt": ["neovim"]})
        _, _, plan = run(ctx, "pacman -S neovim-git")
        self.assertIsNone(plan)

    def test_needed_does_not_swallow_a_version(self):
        ctx = world("apt", ["apt"], {"apt": [Candidate("apt", "firefox", "128.0-1")]}, installed={"apt": {"firefox"}})
        _, _, plan = run(ctx, "uni install firefox=129.0 --needed")
        self.assertEqual(plan.commands(), [["apt", "install", "firefox=129.0"]])


class BrewTests(unittest.TestCase):
    def test_brew_is_a_source_and_a_syntax(self):
        self.assertIn("brew", frontends.FRONTENDS)
        self.assertEqual(cli._guess_syntax(["brew", "install", "x"]), ("brew", ["install", "x"]))
        self.assertFalse(config.DEFAULTS["sources"]["brew"]["enabled"])
        b = backends.BrewBackend()
        steps = b.install([Candidate("brew", "ripgrep"), Candidate("brew", "firefox", remote="cask")], True)
        self.assertEqual([s.argv for s in steps], [["brew", "install", "--formula", "ripgrep"],
                                                   ["brew", "install", "--cask", "firefox"]])
        self.assertFalse(any(s.root for s in steps))

    def test_query_reads_formulae_and_casks_and_drops_mac_casks_on_linux(self):
        answers = {
            "--formula": '{"formulae":[{"name":"x","versions":{"stable":"2"},"homepage":"h","aliases":[]}],"casks":[]}',
            "--cask": '{"formulae":[],"casks":[{"token":"x","version":"3","artifacts":[{"app":["X.app"]}],"depends_on":{}}]}',
        }
        with mock.patch.object(backends, "run", side_effect=lambda argv, **kw: (0, answers[argv[3]])), \
                mock.patch.object(backends.sys, "platform", "linux"):
            self.assertEqual([(c.ref, c.remote, c.url) for c in backends.BrewBackend().query("x")], [("x", None, "h")])
        with mock.patch.object(backends, "run", side_effect=lambda argv, **kw: (0, answers[argv[3]])), \
                mock.patch.object(backends.sys, "platform", "darwin"):
            self.assertEqual([c.remote for c in backends.BrewBackend().query("x")], [None, "cask"])

    def test_cask_flag_picks_the_cask(self):
        ctx = world("brew", ["brew"], {"brew": ["cask:docker-desktop", "docker"]},
                    db=resolver.PackageDB(aliases={"docker": {"brew": ["docker"], "cask": ["docker-desktop"]}}))
        _, _, plan = run(ctx, "brew install --cask docker-desktop")
        self.assertEqual(plan.commands(), [["brew", "install", "--cask", "docker-desktop"]])


class EvidenceTests(unittest.TestCase):
    """What uni can establish without the curated table."""
    EMPTY = resolver.PackageDB()

    def stream(self, *extra, flathub=()):
        distro = [("io.github.thing.App", "thing", "https://thing.example/"), *extra]
        return appstream.AppStream(distro=distro, flathub=[("io.github.thing.App", "", "https://thing.example/"),
                                                           *flathub])

    def test_appstream_both_ways(self):
        pk = {"pacman": ["thing"], "flatpak": ["io.github.thing.App"]}
        ctx = world("pacman", ["pacman"], pk, db=self.EMPTY, stream=self.stream())
        _, _, plan = run(ctx, "flatpak install io.github.thing.App")
        self.assertEqual(chosen(plan), [("pacman", "thing")])
        self.assertIn("AppStream", plan.resolution[0]["evidence"])
        ctx = world("pacman", ["flatpak", "pacman"], pk, db=self.EMPTY, stream=self.stream())
        _, _, plan = run(ctx, "pacman -S thing")
        self.assertEqual(chosen(plan), [("flatpak", "io.github.thing.App")])

    def test_appstream_id_case_and_desktop_suffix(self):
        s = appstream.AppStream(distro=[("org.videolan.vlc", "vlc", ""), ("org.kde.kate.desktop", "kate", ""),
                                        ("firefox.desktop", "firefox", "")],
                                flathub=[("org.videolan.VLC", "", ""), ("org.kde.kate", "", ""), ("firefox", "", "")])
        self.assertEqual(s.apps_for("vlc"), ["org.videolan.VLC"])
        self.assertEqual(s.packages_for("org.kde.kate"), ["kate"])
        self.assertEqual(s.apps_for("firefox"), [])  # a legacy short id identifies nothing

    def test_appstream_variant_or_several_owners_is_not_verified(self):
        for packages in ([("org.x.App", "app-esr")], [("org.x.Tool", "tool-a"), ("org.x.Tool", "tool-b")]):
            ident = packages[0][0]
            stream = appstream.AppStream(distro=[(i, p, "") for i, p in packages], flathub=[(ident, "", "")])
            ctx = world("apt", ["apt"], {"apt": [p for _, p in packages]}, db=self.EMPTY, stream=stream)
            _, draft, plan = run(ctx, f"flatpak install {ident} -y")
            self.assertIsNone(plan)
            self.assertEqual({s.cand.ref for s in draft.resolutions[0].suggestions}, {p for _, p in packages})

    def test_same_homepage_in_flathub_is_only_a_suggestion(self):
        stream = self.stream(("thing.desktop", "other", "https://other.example/app"),
                             flathub=[("com.example.Other", "", "https://other.example/app")])
        ctx = world("pacman", ["flatpak"], {"flatpak": ["com.example.Other"], "pacman": ["other"]},
                    db=self.EMPTY, stream=stream)
        _, draft, plan = run(ctx, "uni install other -y")
        self.assertIsNone(plan)
        self.assertIn("same homepage", draft.resolutions[0].suggestions[0].why)

    def reviewed(self, apt_url, brew_url, brew_name="tool"):
        ctx = world("apt", ["brew"], {"apt": [Candidate("apt", "tool", "1", url=apt_url)],
                                      "brew": [Candidate("brew", brew_name, "1", url=brew_url)]}, db=self.EMPTY)
        return run(ctx, "apt install tool -y")

    def test_homepage_agreement_between_reviewed_repositories(self):
        _, _, plan = self.reviewed("https://github.com/a/tool", "http://www.github.com/a/tool/")
        self.assertEqual(chosen(plan), [("brew", "tool")])
        self.assertIn("homepage", plan.resolution[0]["evidence"])
        for a, b in (("https://github.com/a/tool", "https://github.com/b/tool"),
                     ("https://github.com/", "https://github.com/"),
                     ("https://www.gnu.org/", "https://gnu.org"), ("", "")):
            _, _, plan = self.reviewed(a, b)
            self.assertIsNone(plan, (a, b))

    def repo(self, projects):
        """projects: {(repository, name): (project, entries)}"""
        return repology.Repology(True, Path(tempfile.mkdtemp()), 1,
                                 fetch_by=lambda repo, kind, name: projects.get((repo, name)))

    YQ = [{"repo": "arch", "binname": "go-yq"}, {"repo": "homebrew", "srcname": "yq"},
          {"repo": "fedora_43", "binname": "yq"}, {"repo": "aur", "binname": "go-yq-git"}]

    def test_repology_links_the_main_packages(self):
        repo = self.repo({("homebrew", "yq"): ("yq-mikefarah", self.YQ)})
        ctx = world("pacman", ["pacman"], {"pacman": ["go-yq", "yq"]}, db=self.EMPTY, repo=repo)
        _, _, plan = run(ctx, "brew install yq")
        self.assertEqual(chosen(plan), [("pacman", "go-yq")])
        self.assertIn("project 'yq-mikefarah'", plan.resolution[0]["evidence"])

    def test_repology_never_verifies_aur_or_unclassified_or_subpackages(self):
        cases = [
            ("pacman", ["aur"], {"aur": ["go-yq-git"]}, ("homebrew", "yq"), ("yq-mikefarah", self.YQ), "brew install yq"),
            ("pacman", ["pacman"], {"pacman": ["go-yq"]}, ("homebrew", "yq"),
             ("yq-unclassified", self.YQ), "brew install yq"),
            ("apt", ["apt"], {"apt": ["steam"]}, ("arch", "steam-devices"),
             ("steam", [{"repo": "arch", "binname": "steam"}, {"repo": "arch", "binname": "steam-devices"},
                        {"repo": "debian_13", "binnames": ["steam"]}]), "pacman -S steam-devices"),
        ]
        for native, order, packages, key, answer, line in cases:
            ctx = world(native, order, packages, db=self.EMPTY, repo=self.repo({key: answer}))
            _, _, plan = run(ctx, line + (" -y" if line.startswith("apt") else ""))
            self.assertIsNone(plan, f"{line} {answer[0]}")

    def test_repology_main_name(self):
        pick = repology.main_name
        entries = [{"repo": "arch", "binname": n} for n in ("code", "vscode-css-languageserver")]
        self.assertEqual(pick("pacman", entries, "vscode"), "code")
        nix = [{"repo": "nix_unstable", "srcname": n} for n in ("code", "vscode", "vscode-fhs")]
        self.assertEqual(pick("nix", nix, "vscode", anchor="code"), "vscode")
        self.assertIsNone(pick("apt", [{"repo": "debian_13", "binnames": ["firefox-esr", "firefox-esr-l10n-de"]}],
                               "firefox"))
        self.assertEqual(pick("apt", [{"repo": "debian_13", "srcname": "rust-fd-find", "binnames": ["fd-find"]}],
                              "fd-find"), "fd-find")
        two = [{"repo": "arch", "binname": n} for n in ("alpha", "beta-tool")]
        self.assertIsNone(pick("pacman", two, "something"))

    def test_repology_is_not_used_for_a_curated_only_program(self):
        repo = mock.Mock(wraps=self.repo({}))
        repo.warnings = []
        ctx = world("pacman", ["choco"], {"choco": ["vscode"]}, repo=repo)
        _, _, plan = run(ctx, "pacman -S code --noconfirm")
        self.assertIsNone(plan)
        repo.link.assert_not_called()


class OfflineTests(unittest.TestCase):
    def test_table_and_appstream_work_with_no_network(self):
        calls = []

        def down(repo, kind, name):
            calls.append(name)
            raise OSError("network is unreachable")

        repo = repology.Repology(True, Path(tempfile.mkdtemp()), 1, fetch_by=down)
        ctx = world("pacman", ["aur", "pacman"], {"pacman": ["firefox", "htop"]}, repo=repo, offline=("aur",))
        _, draft, plan = run(ctx, "apt install firefox")
        self.assertEqual(chosen(plan), [("pacman", "firefox")])
        # A source that cannot be asked is said to have failed, not to lack the program.
        self.assertTrue(any("could not be reached" in note for note in draft.resolutions[0].notes))

    def test_one_network_failure_stops_further_attempts_and_installs_nothing_guessed(self):
        calls = []

        def down(repo, kind, name):
            calls.append(name)
            raise OSError("network is unreachable")

        repo = repology.Repology(True, Path(tempfile.mkdtemp()), 1, fetch_by=down)
        ctx = world("pacman", ["pacman"], {"pacman": ["onlyhere"]}, db=resolver.PackageDB(), repo=repo)
        _, draft, plan = run(ctx, "apt install onlyhere another -y")
        self.assertIsNone(plan)
        self.assertEqual(len(calls), 1)
        self.assertEqual([s.cand.ref for s in draft.resolutions[0].suggestions], ["onlyhere"])

    def test_cached_repology_answers_are_used_offline(self):
        cache = Path(tempfile.mkdtemp())
        entries = [{"repo": "arch", "binname": "go-yq"}, {"repo": "homebrew", "srcname": "yq"}]
        online = repology.Repology(True, cache, 1, fetch_by=lambda *a: ("yq-mikefarah", entries))
        self.assertEqual(online.link("brew", "yq", ["pacman"]), ("yq-mikefarah", {"pacman": "go-yq"}))
        offline = repology.Repology(True, cache, 0, fetch_by=mock.Mock(side_effect=OSError("offline")))
        self.assertEqual(offline.link("brew", "yq", ["pacman"]), ("yq-mikefarah", {"pacman": "go-yq"}))

    def test_aur_failure_is_an_error_not_an_empty_answer(self):
        with mock.patch("urllib.request.urlopen", side_effect=OSError("offline")):
            with self.assertRaises(backends.BackendError):
                backends.AurBackend({"helper": "paru"}).query("x")


class AppStreamFileTests(unittest.TestCase):
    XML = """<components version="1.0"><component type="desktop-application"><id>org.x.App</id><pkgname>app</pkgname>
<url type="homepage">https://x.example/</url></component>
<component type="addon"><id>org.x.App.Plugin</id><pkgname>app-plugin</pkgname></component></components>"""
    DEP11 = """---
File: DEP-11
---
Type: desktop-application
ID: org.y.App
Package: yapp
Name:
  C: Y
Url:
  homepage: https://y.example/
---
Type: addon
ID: org.y.Addon
Package: yaddon
"""

    def test_reads_xml_and_dep11_and_flathub_then_caches(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "usr/share/swcatalog/xml").mkdir(parents=True)
            (root / "usr/share/swcatalog/xml/a.xml").write_text(self.XML)
            (root / "var/lib/swcatalog/yaml").mkdir(parents=True)
            (root / "var/lib/swcatalog/yaml/b.yml").write_text(self.DEP11)
            flat = root / "var/lib/flatpak/appstream/flathub/x86_64/active"
            flat.mkdir(parents=True)
            (flat / "appstream.xml").write_text(self.XML)
            first = appstream.LazyAppStream(root / "cache", root, root / "home").load()
            self.assertEqual(first.packages_for("org.x.App"), ["app"])
            self.assertEqual(first.packages_for("org.y.App"), ["yapp"])
            self.assertEqual(first.packages_for("org.x.App.Plugin"), [])
            self.assertEqual(first.apps_for("app"), ["org.x.App"])
            with mock.patch.object(appstream, "read_catalogue", side_effect=AssertionError("not cached")):
                again = appstream.LazyAppStream(root / "cache", root, root / "home").load()
            self.assertEqual(again.packages_for("org.y.App"), ["yapp"])

    def test_broken_catalogue_means_less_evidence_not_a_crash(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "usr/share/swcatalog/xml").mkdir(parents=True)
            (root / "usr/share/swcatalog/xml/bad.xml.gz").write_bytes(b"not gzip")
            loaded = appstream.LazyAppStream(None, root, root).load()
            self.assertFalse(loaded)
            self.assertTrue(loaded.warnings)


class ForeignManagerTests(unittest.TestCase):
    def ctx(self):
        return world("pacman", ["apt", "pacman"], {"apt": ["firefox"], "pacman": ["firefox"]})

    def test_plan_warns(self):
        _, _, plan = run(self.ctx(), "uni install firefox -y")
        self.assertEqual(plan.foreign, ["apt"])
        self.assertIn("WARNING: apt is not this system's package manager", "\n".join(plan.render()))

    def test_native_and_flatpak_are_not_foreign(self):
        self.assertFalse(names.foreign_manager("flatpak", "pacman"))
        self.assertFalse(names.foreign_manager("paru", "pacman"))
        self.assertTrue(names.foreign_manager("aur", "apt"))
        self.assertTrue(names.foreign_manager("dnf", "apt"))
        self.assertFalse(names.foreign_manager("winget", "winget"))

    def drive(self, line, tty=False, answer=""):
        ctx = self.ctx()
        syntax, *args = line.split()
        intent = frontends.parse(syntax, args, frontends.ParseCtx(frozenset(ctx.backends), lambda: set()))
        stdin = mock.Mock(**{"isatty.return_value": tty})
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(cli, "execute", return_value=0) as ran, mock.patch.object(cli, "record"), \
                mock.patch("sys.stdin", stdin), mock.patch("builtins.input", return_value=answer), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = cli._run_transaction(intent, ctx, ctx.cfg)
        return rc, ran.called, out.getvalue() + err.getvalue()

    def test_yes_is_not_enough(self):
        for line in ("uni install firefox -y", "apt install -y firefox", "pacman -S firefox --noconfirm"):
            rc, ran, text = self.drive(line)
            self.assertEqual((rc, ran), (4, False), line)
            self.assertIn("--allow-foreign-manager", text)

    def test_yes_on_a_terminal_still_asks_for_the_name(self):
        for answer, expected in (("y", False), ("", False), ("apt", True)):
            rc, ran, _ = self.drive("uni install firefox -y", tty=True, answer=answer)
            self.assertEqual(ran, expected, repr(answer))

    def test_dedicated_option_confirms(self):
        rc, ran, _ = self.drive("uni install firefox -y --allow-foreign-manager")
        self.assertEqual((rc, ran), (0, True))

    def test_dry_run_needs_no_confirmation(self):
        rc, ran, text = self.drive("uni install firefox --dry-run")
        self.assertEqual(rc, 0)
        self.assertIn("WARNING", text)

    def test_unverified_is_not_run_even_with_yes(self):
        ctx = world("pacman", ["pacman"], {"pacman": ["firefox"]})
        intent = Intent("install", ["org.evil.firefox"], syntax="flatpak", yes=True)
        with mock.patch.object(cli, "execute") as ran, mock.patch.object(cli, "record"), \
                contextlib.redirect_stderr(io.StringIO()):
            rc = cli._run_transaction(intent, ctx, ctx.cfg)
        self.assertEqual(rc, 3)
        ran.assert_not_called()


class ExistingBehaviourTests(unittest.TestCase):
    def test_explicit_source_is_exclusive_and_translates(self):
        ctx = world("pacman", ["pacman", "flatpak"], {"pacman": ["firefox"], "flatpak": ["org.mozilla.firefox"]})
        _, _, plan = run(ctx, "apt install firefox --flatpak")
        self.assertEqual(chosen(plan), [("flatpak", "org.mozilla.firefox")])
        _, _, plan = run(ctx, "flatpak install org.mozilla.firefox --pacman")
        self.assertEqual(chosen(plan), [("pacman", "firefox")])
        ctx = world("pacman", ["pacman", "flatpak"], {"pacman": ["firefox"]})
        _, _, plan = run(ctx, "uni install firefox --from flatpak")
        self.assertIsNone(plan)

    def test_route_mode_keeps_the_syntax_in_its_source(self):
        ctx = world("pacman", ["pacman", "flatpak"], {"flatpak": ["org.mozilla.firefox"], "pacman": ["firefox"]})
        intent = Intent("install", ["firefox"], syntax="flatpak", source="flatpak")  # what route mode sets
        d = planner.draft(intent, ctx)
        self.assertEqual([c.ref for c in d.resolutions[0].ranked], ["org.mozilla.firefox"])

    def test_new_syntaxes_can_be_routed(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.toml"
            path.write_text('[syntax]\nroute = ["winget", "brew", "scoop", "choco"]\n')
            self.assertEqual(config.load(path)["syntax"]["route"], ["winget", "brew", "scoop", "choco"])

    def test_user_aliases_are_verified(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "packages.toml"
            path.write_text('[packages.mytool]\nflatpak = ["org.me.MyTool"]\npacman = ["mytool-pkg"]\n')
            db = resolver.PackageDB.load([resolver.DATA_PACKAGES, path])
        ctx = world("pacman", ["pacman"], {"pacman": ["mytool-pkg"]}, db=db)
        _, _, plan = run(ctx, "flatpak install org.me.MyTool")
        self.assertEqual(chosen(plan), [("pacman", "mytool-pkg")])
        self.assertIn("your packages.toml", plan.resolution[0]["evidence"])


class ShippedTableTests(unittest.TestCase):
    def test_a_name_means_one_program_in_each_ecosystem(self):
        seen: dict[tuple[str, str], str] = {}
        for program, per in SHIPPED.aliases.items():
            for eco, listed in per.items():
                for name in listed:
                    self.assertTrue(names.safe_ref(name), name)
                    other = seen.setdefault((eco, name.casefold()), program)
                    self.assertEqual(other, program, f"{eco} {name}")

    def test_every_key_is_known_and_variants_are_not_primary_names(self):
        known = set(EVERY) | {"cask"}
        for table in (SHIPPED.aliases, SHIPPED.variants, SHIPPED.spellings):
            for program, per in table.items():
                self.assertIn(program, SHIPPED.aliases)
                self.assertLessEqual(set(per), known, program)
        for program, per in SHIPPED.variants.items():
            for eco, listed in per.items():
                self.assertFalse(set(listed) & set(SHIPPED.aliases[program].get(eco, [])), program)


if __name__ == "__main__":
    unittest.main()
