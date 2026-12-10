"""AUR recipes cannot run until the exact displayed bytes have explicit approval."""
import asyncio
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

from uni.engine import actions


class ReviewRouting(unittest.TestCase):
    def test_streamed_store_install_cannot_invoke_a_helper_review(self):
        steps = actions.plan([actions.Change('aur', 'safe-local', 'Safe')], helper='paru')
        self.assertIn('uni.aur_review', steps[0].argv,
                      'closed stdin must reach an explicit deny-by-default review gate')

    def test_store_update_uses_same_gate(self):
        with mock.patch('shutil.which', return_value=None):
            steps = actions.update_plan(False, 'yay')
        self.assertTrue(any('uni.aur_review' in s.argv and 'upgrade' in s.argv for s in steps))

    def test_review_module_exists(self):
        self.assertIsNotNone(importlib.util.find_spec('uni.aur_review'))


class ReviewSession(unittest.TestCase):
    def setUp(self):
        from uni import aur_review as R
        self.R = R
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.repo = self.root / 'upstream'
        self.repo.mkdir()
        self.git('init', '-q')
        self.git('config', 'user.name', 'Local fixture')
        self.git('config', 'user.email', 'fixture@example.invalid')
        self.recipe = "pkgname=safe-local\npkgver=1\npkgrel=1\narch=(any)\npackage() { :; }\n"
        self.commit(self.recipe)
        self.maintainer = 'alice'
        self.state = self.root / 'state'
        self.patch = mock.patch.multiple(R, state_dir=lambda: self.state,
                                         metadata=self.metadata, repository=lambda base: str(self.repo))
        self.patch.start()
        self.addCleanup(self.patch.stop)
        self.cmd = mock.patch.object(R, 'command', side_effect=self.command)
        self.run_mock = self.cmd.start()
        self.addCleanup(self.cmd.stop)
        self.executed = []
        self.fail_install = False
        self.listed = ['safe-local']

    def git(self, *args):
        return subprocess.check_output(['git', '-C', str(self.repo), *args]).decode().strip()

    def commit(self, recipe):
        (self.repo / 'PKGBUILD').write_text(recipe)
        (self.repo / '.SRCINFO').write_text('pkgbase = safe-local\n\tpkgver = 1\n\tpkgrel = 1\n\tarch = any\npkgname = safe-local\n')
        self.git('add', '.')
        self.git('commit', '-qm', 'recipe')
        return self.git('rev-parse', 'HEAD')

    def metadata(self, names):
        return [{'Name': n, 'PackageBase': 'safe-local', 'Maintainer': self.maintainer,
                 'Version': '1-1', 'LastModified': 1} for n in names]

    def command(self, argv, **kwargs):
        if argv[0] == 'git':
            result = subprocess.run(argv, capture_output=True, check=False)
            return self.R.CommandResult(result.returncode, result.stdout)
        self.executed.append((argv, kwargs))
        if argv[:2] == ['pacman', '-T']:
            return self.R.CommandResult(0, b'')
        if argv[0] == 'makepkg':
            folder = Path(kwargs['cwd'])
            self.assertIn(self.recipe.encode(), (folder / 'PKGBUILD').read_bytes())
            if '--packagelist' in argv:
                paths = [str(folder / f'{n}-1-1-any.pkg.tar.zst') for n in self.listed]
                return self.R.CommandResult(0, '\n'.join(paths).encode()+b'\n')
            (folder / 'safe-local-1-1-any.pkg.tar.zst').write_bytes(b'local archive')
        return self.R.CommandResult(1 if self.fail_install and '-U' in argv else 0, b'')

    def prepare(self):
        session = self.R.prepare(['safe-local'])
        self.addCleanup(session.close)
        return session

    def test_fetch_and_display_never_source_recipe(self):
        s = self.prepare()
        self.assertIn(self.recipe, s.text)
        self.assertIn('alice', s.text)
        self.assertIn('No trusted maintainer baseline', s.text)
        self.assertFalse(any(a[0][0] == 'makepkg' for a in self.executed))

    def test_explicit_approval_builds_only_reviewed_bytes_despite_upstream_move(self):
        s = self.prepare()
        old = s.digest
        self.commit(self.recipe + '# unreviewed newer revision\n')
        self.assertEqual(self.R.build(s.path, old), 0)
        self.assertTrue(any('-U' in a[0] for a in self.executed))
        self.assertNotIn('unreviewed newer revision', s.text)

    def test_missing_or_changed_approval_never_builds(self):
        s = self.prepare()
        for approval in ('', 'yes', '0'*64):
            with self.assertRaises(self.R.ReviewError):
                self.R.build(s.path, approval)
        self.assertFalse(any(a[0][0] == 'makepkg' for a in self.executed))

    def test_manifest_tamper_cannot_reuse_approval(self):
        s = self.prepare()
        data = json.loads(s.path.read_text())
        data['packages'][0]['files']['PKGBUILD']['data'] += 'AA=='
        s.path.write_text(json.dumps(data))
        with self.assertRaises(self.R.ReviewError):
            self.R.build(s.path, s.digest)
        self.assertFalse(any(a[0][0] == 'makepkg' for a in self.executed))

    def test_successful_baseline_shows_diff_and_maintainer_transfer(self):
        s = self.prepare()
        self.R.build(s.path, s.digest)
        self.maintainer = 'bob'
        self.commit(self.recipe + '# suspicious change\n')
        nxt = self.prepare()
        self.assertIn('MAINTAINER CHANGED: alice -> bob', nxt.text)
        self.assertIn('+# suspicious change', nxt.text)

    def test_failed_install_does_not_establish_baseline(self):
        s = self.prepare()
        self.fail_install = True
        with self.assertRaises(self.R.ReviewError):
            self.R.build(s.path, s.digest)
        self.assertIn('No trusted maintainer baseline', self.prepare().text)

    def test_maintainer_transfer_after_review_requires_fresh_review(self):
        s = self.prepare()
        self.maintainer = 'bob'
        with self.assertRaises(self.R.ReviewError):
            self.R.build(s.path, s.digest)
        self.assertFalse(any(a[0][0] == 'makepkg' for a in self.executed))

    def test_symlink_recipe_is_refused_without_execution(self):
        (self.repo / 'PKGBUILD').unlink()
        (self.repo / 'PKGBUILD').symlink_to('/tmp/unreviewed')
        self.git('add', '.')
        self.git('commit', '-qm', 'symlink')
        with self.assertRaises(self.R.ReviewError):
            self.prepare()

    def test_cli_eof_and_no_decline_without_build(self):
        for answer in ('', 'no\n', 'y\n', '\n'):
            with mock.patch('sys.stdin', io.StringIO(answer)), mock.patch('sys.stdout', io.StringIO()):
                self.assertNotEqual(self.R.main(['install', 'safe-local']), 0)
        self.assertFalse(any(a[0][0] == 'makepkg' for a in self.executed))

    def test_split_recipe_installs_only_requested_name_without_debug_package(self):
        (self.repo / '.SRCINFO').write_text('pkgbase = safe-local\n\tarch = any\n\tdepends_otherarch = nope\n'
                                           'pkgname = safe-local\npkgname = safe-extra\n')
        self.git('commit', '-qam', 'split')
        self.listed = ['safe-local', 'safe-extra', 'safe-local-debug']
        s = self.prepare()
        self.R.build(s.path, s.digest)
        installed = next(a[0] for a in self.executed if '-U' in a[0])
        self.assertEqual([Path(x).name for x in installed if x.endswith('.zst')], ['safe-local-1-1-any.pkg.tar.zst'])

    def test_upgrade_leaves_ignored_packages_alone(self):
        replies = {'-Qm': b'safe-local 0-1\nheld-git 0-1\n', 'IgnorePkg': b'held-*\n'}
        with mock.patch.object(self.R, 'checked',
                               side_effect=lambda a, **k: replies.get(a[1], b'1\n')), \
                mock.patch('sys.stderr', io.StringIO()):
            self.assertEqual(self.R.upgrade_targets(), ['safe-local'])

    def test_cli_requires_full_explicit_approve(self):
        with mock.patch('sys.stdin', io.StringIO('approve\n')), mock.patch('sys.stdout', io.StringIO()):
            self.assertEqual(self.R.main(['install', 'safe-local']), 0)
        self.assertTrue(any('-U' in a[0] for a in self.executed))


if __name__ == '__main__':
    unittest.main()
