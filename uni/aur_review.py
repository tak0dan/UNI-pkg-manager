"""Explicit AUR review for capturing front ends and the CLI.

Preparation reads Git blobs and .SRCINFO as data. It never sources PKGBUILD.
Approval binds all recipes/dependencies to a digest. Building materializes those
bytes in new directories, without asking a helper to fetch recipes again.
"""
from __future__ import annotations

import argparse
import base64
import difflib
import fnmatch
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import unicodedata
import urllib.parse
import urllib.request
from dataclasses import dataclass

NAME = re.compile(r'[a-zA-Z0-9@_+][a-zA-Z0-9@_.+\-]{0,198}\Z')
MAX_BYTES = 4 * 1024 * 1024


class ReviewError(ValueError):
    pass


@dataclass
class CommandResult:
    returncode: int
    stdout: bytes


def command(argv, *, cwd=None, stream=False, quiet=False):
    p = subprocess.run(argv, cwd=cwd, stdin=subprocess.DEVNULL,
                       stdout=None if stream else subprocess.PIPE,
                       stderr=subprocess.DEVNULL if quiet else None, check=False)
    return CommandResult(p.returncode, p.stdout or b'')


def checked(argv, **kwargs):
    result = command(argv, **kwargs)
    if result.returncode:
        raise ReviewError(f"Command failed ({result.returncode}): {' '.join(map(str, argv))}")
    return result.stdout


def state_dir():
    return Path(os.environ.get('XDG_STATE_HOME') or Path.home() / '.local/state') / 'uni/aur-review'


def valid_name(name):
    if not isinstance(name, str) or not NAME.fullmatch(name):
        raise ReviewError(f'Invalid AUR package name: {name!r}')
    return name


def metadata(names):
    names = list(names)
    if len(names) > 100:  # the RPC refuses very long URLs
        return metadata(names[:100]) + metadata(names[100:])
    query = urllib.parse.urlencode([('arg[]', valid_name(n)) for n in names])
    req = urllib.request.Request('https://aur.archlinux.org/rpc/v5/info?' + query,
                                 headers={'User-Agent': 'uni-aur-review'})
    with urllib.request.urlopen(req, timeout=30) as resp:
        data = json.loads(resp.read(MAX_BYTES))
    if data.get('type') != 'multiinfo' or not isinstance(data.get('results'), list):
        raise ReviewError('Invalid AUR metadata; nothing was approved')
    return data['results']


def _write_files(root, files):
    for name, info in files.items():
        dest = PurePosixPath(name)
        if dest.is_absolute() or '..' in dest.parts or '.git' in dest.parts:
            raise ReviewError('Invalid reviewed file path')
        target = Path(root) / name
        target.parent.mkdir(parents=True, exist_ok=True)
        raw = base64.b64decode(info['data'], validate=True)
        if info['mode'] == '120000':   # re-checked here: only a link that stays inside the recipe is ever created
            if not _link_stays_inside(name, raw):
                raise ReviewError('Invalid reviewed file path')
            target.symlink_to(raw.decode('utf-8'))
            continue
        target.write_bytes(raw)
        target.chmod(0o755 if info['mode'] == '100755' else 0o644)


def suspcheck_scan(base, files):
    """What suspcheck (if installed) says about these exact recipe bytes. Data only: nothing is executed from the recipe."""
    exe = shutil.which('suspcheck')
    if not exe:
        return None
    with tempfile.TemporaryDirectory(prefix='uni-suspcheck-') as folder:
        _write_files(folder, files)
        try:
            run = subprocess.run([exe, 'api', 'scan', folder], capture_output=True, stdin=subprocess.DEVNULL, timeout=180,
                                 env={**os.environ, 'PKGBASE': base}, check=False)
            data = json.loads(run.stdout.decode('utf-8', 'replace'))
            if not isinstance(data, dict) or 'verdict' not in data:
                raise ValueError(data.get('error', 'unexpected answer') if isinstance(data, dict) else 'unexpected answer')
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            return {'verdict': 'unknown', 'score': None,
                    'findings': [{'level': 'warn', 'tier': None, 'source': 'suspcheck',
                                  'text': f'suspcheck could not scan this recipe: {exc}'}]}
    return {'verdict': data['verdict'], 'score': data.get('score'),
            'findings': [{k: f.get(k) for k in ('level', 'tier', 'source', 'text', 'where')} for f in data.get('findings', [])[:60]]}


def suspcheck_gate(folder, base):
    """The same gate paru and yay get: block, ask (on the terminal, if there is one) or one-time override. Raises to stop the build."""
    exe = shutil.which('suspcheck')
    if not exe:
        print('suspcheck is not installed: this recipe was not checked for malware or sanctioned sources.', file=sys.stderr, flush=True)
        return
    run = subprocess.run([exe, 'check', str(folder)], env={**os.environ, 'PKGBASE': base}, check=False)
    if run.returncode:
        raise ReviewError(f'suspcheck stopped {base}; nothing was built')


def repository(base):
    return f'https://aur.archlinux.org/{valid_name(base)}.git'


def digest(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True, separators=(',', ':'),
                                     ensure_ascii=True).encode()).hexdigest()


def visible(text):
    # Recipe text is untrusted: escapes, bidi and carriage returns must stay visible.
    return ''.join(c if c in '\n\t' or unicodedata.category(c)[0] != 'C'
                   else f'\\u{ord(c):04x}' for c in text)


def file_text(info):
    raw = base64.b64decode(info['data'], validate=True)
    try:
        return visible(raw.decode('utf-8'))
    except UnicodeDecodeError:
        return '[binary; complete hex follows]\n' + raw.hex() + '\n'


def baseline(base):
    path = state_dir() / (valid_name(base) + '.json')
    try:
        data = json.loads(path.read_text())
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        raise ReviewError(f'Cannot read trusted review baseline: {path}: {exc}') from exc
    if not isinstance(data, dict) or not isinstance(data.get('files'), dict) or 'maintainer' not in data:
        raise ReviewError(f'Invalid trusted review baseline: {path}')
    return data


def _link_stays_inside(name, raw):
    """A symbolic link of the recipe is accepted only if its relative target stays inside the recipe folder."""
    try:
        target = raw.decode('utf-8')
    except UnicodeDecodeError:
        return False
    if not target or target.startswith('/') or any(unicodedata.category(c)[0] == 'C' for c in target):
        return False
    depth = len(PurePosixPath(name).parts) - 1
    for part in PurePosixPath(target).parts:
        depth += -1 if part == '..' else (0 if part == '.' else 1)
        if depth < 0:
            return False
    return True


def fetch_recipe(base):
    with tempfile.TemporaryDirectory(prefix='uni-aur-fetch-') as tmp:
        repo = str(Path(tmp) / 'repo')
        checked(['git', '-c', 'core.hooksPath=/dev/null', 'clone', '--quiet', '--no-checkout',
                 '--depth=1', '--', repository(base), repo])
        def git(*args):
            return checked(['git', '-C', repo, *args])
        revision = git('rev-parse', 'HEAD').decode().strip()
        entries = git('ls-tree', '-rz', '--full-tree', revision).split(b'\0')
        files = {}
        size = 0
        for entry in filter(None, entries):
            header, rawname = entry.split(b'\t', 1)
            mode, kind, oid = header.decode().split()
            name = rawname.decode('utf-8')
            path = PurePosixPath(name)
            if (mode not in ('100644', '100755', '120000') or kind != 'blob' or path.is_absolute()
                    or '..' in path.parts or '.git' in path.parts
                    or any(unicodedata.category(c)[0] == 'C' for c in name)):
                raise ReviewError(f'Unsupported build file (symlink/submodule/path): {name!r}')
            blob_size = int(git('cat-file', '-s', oid))
            size += blob_size
            if size > MAX_BYTES or len(files) >= 500:
                raise ReviewError('Recipe is too large to review safely')
            raw = git('cat-file', 'blob', oid)
            if mode == '120000':   # a link is only reviewable when it stays inside the recipe (licence files are often links)
                if not _link_stays_inside(name, raw) or path.name in ('PKGBUILD', '.SRCINFO') or path.suffix == '.install':
                    raise ReviewError(f'Unsupported build file (symlink/submodule/path): {name!r}')
            files[name] = {'mode': mode, 'data': base64.b64encode(raw).decode()}
        if 'PKGBUILD' not in files or '.SRCINFO' not in files:
            raise ReviewError(f'{base} lacks PKGBUILD or .SRCINFO')
        return revision, files


def srcinfo(files):
    text = base64.b64decode(files['.SRCINFO']['data'], validate=True).decode('utf-8')
    fields = {}
    for line in text.splitlines():
        key, sep, value = line.strip().partition(' = ')
        if sep:
            fields.setdefault(key, []).append(value)
    return fields


def missing(dependency):
    result = command(['pacman', '-T', '--', dependency])
    if result.returncode not in (0, 127):
        raise ReviewError('Cannot check installed dependencies')
    return result.returncode != 0


def upgrade_targets():
    out = checked(['pacman', '-Qm']).decode().splitlines()
    installed = dict(line.split(maxsplit=1) for line in out if line.strip())
    for name in checked(['pacman-conf', 'IgnorePkg']).decode().split():
        for held in fnmatch.filter(list(installed), name):
            print(f'Skipping {held}: listed in IgnorePkg', file=sys.stderr)
            del installed[held]
    if not installed:
        return []
    found = metadata(list(installed))
    names = []
    for row in found:
        name = row['Name']
        if name not in installed:
            raise ReviewError('Unexpected AUR metadata')
        # vercmp exits successfully and prints -1/0/1.
        if int(checked(['vercmp', row['Version'], installed[name]]).strip()) > 0:
            names.append(name)
    return names


class Session:
    def __init__(self, data):
        self.data = data
        self.digest = digest(data)
        self.text = render(data)
        self._tmp = tempfile.TemporaryDirectory(prefix='uni-aur-approved-')
        self.path = Path(self._tmp.name) / 'review.json'
        self.path.write_text(json.dumps(data))
        self.path.chmod(0o600)

    def close(self):
        self._tmp.cleanup()

    @property
    def argv(self):
        return [sys.executable, '-m', 'uni.aur_review', 'build', str(self.path), '--approval', self.digest]


def prepare(names=(), *, upgrade=False):
    names = upgrade_targets() if upgrade else list(names)
    packages, by_base, visiting, official = [], {}, set(), set()
    def visit(name):
        valid_name(name)
        rows = metadata([name])
        row = next((r for r in rows if r.get('Name') == name), None)
        if row is None:
            raise ReviewError(f'No AUR metadata for {name}; providers must be selected explicitly')
        base = valid_name(row['PackageBase'])
        if base in visiting:
            raise ReviewError(f'Cyclic AUR dependency: {base}; resolve it in a terminal')
        if base in by_base:
            if name not in by_base[base]['names']:
                by_base[base]['names'].append(name)
            return
        visiting.add(base)
        revision, files = fetch_recipe(base)
        fields = srcinfo(files)
        if fields.get('pkgbase') != [base] or name not in fields.get('pkgname', []):
            raise ReviewError(f'AUR metadata and .SRCINFO disagree for {name}')
        keys = [k + suffix for k in ('depends', 'makedepends', 'checkdepends')
                for suffix in ('', '_' + platform.machine())]
        scan = suspcheck_scan(base, files)
        deps = sorted({v for k in keys for v in fields.get(k, [])})
        for dep in deps:
            depname = re.split(r'[<>=]', dep)[0]
            valid_name(depname)
            if depname in fields.get('pkgname', []):
                continue
            if not missing(dep):
                continue
            # -Sp also resolves versioned and virtual (provides) dependencies; it changes nothing.
            repo = command(['pacman', '-Sp', '--', dep], quiet=True)
            if repo.returncode == 0:
                official.add(dep)
            else:
                visit(depname)
        package = {'base': base, 'revision': revision, 'files': files,
                   'maintainer': row.get('Maintainer'), 'requested': name, 'names': [name],
                   'dependencies': deps, 'previous': baseline(base), 'suspcheck': scan}
        packages.append(package)
        by_base[base] = package
        visiting.remove(base)
    for name in names:
        visit(name)
    for package in packages:
        package['explicit'] = [n for n in package['names'] if n in names]
    return Session({'schema': 1, 'packages': packages, 'official_dependencies': sorted(official)})


def render_scan(scan):
    if scan is None:
        return ['suspcheck: not installed, so no malware, sanctions or maintainer-alert check was made.\n']
    word = {'pass': 'nothing suspicious', 'ask': 'ASK FIRST', 'block': 'BLOCKED', 'unknown': 'unknown'}.get(scan['verdict'], scan['verdict'])
    score = f" (score {scan['score']})" if scan.get('score') is not None else ""
    out = [f"suspcheck: {word}{score}\n"]
    for f in sorted(scan['findings'], key=lambda f: f.get('tier') != 'alert'):
        label = 'ALERT' if f.get('tier') == 'alert' else (f.get('level') or 'note').upper()
        out.append(f"  [{label}] {visible(str(f.get('text')))}\n")
    return out


def render(data):
    parts = ['AUR build review — untrusted code runs with your user account.\n'
             'Review every recipe and diff, including dependencies. Approval applies only to these recipe revisions.\n'
             'External sources (especially VCS sources) can still change; inspect checksums and source URLs.\n']
    for p in data['packages']:
        previous = p['previous']
        now = p['maintainer'] or '(orphaned)'
        parts += [f"\n=== {p['base']} — revision {p['revision']} ===\n",
                  f"Packages to install: {', '.join(p['names'])}\n",
                  f"AUR maintainer: {visible(now)} (RPC metadata, not the Git author)\n"]
        if previous is None:
            parts.append('No trusted maintainer baseline — FIRST REVIEW; previous ownership is unknown.\n')
        elif previous['maintainer'] != p['maintainer']:
            parts.append(f"MAINTAINER CHANGED: {visible(previous['maintainer'] or '(orphaned)')} -> {visible(now)}\n")
        else:
            parts.append('Maintainer unchanged since the last successful reviewed install.\n')
        parts += render_scan(p.get('suspcheck'))
        if previous:
            parts.append(f"Previous reviewed revision: {previous['revision']}\n")
        old = previous['files'] if previous else {}
        for name in sorted(set(old) | set(p['files'])):
            before, after = old.get(name), p['files'].get(name)
            if before != after:
                parts.append(f'\nDIFF {name} (mode {before["mode"] if before else "absent"} -> '
                             f'{after["mode"] if after else "absent"})\n')
                parts.extend(difflib.unified_diff(file_text(before).splitlines(keepends=True) if before else [],
                                                file_text(after).splitlines(keepends=True) if after else [],
                                                fromfile='previous/' + name, tofile='reviewed/' + name))
        for name, info in sorted(p['files'].items()):
            parts += [f'\nFULL FILE {name} (mode {info["mode"]})\n', file_text(info), '\n']
    parts.append('\nOfficial repository dependencies: ' + (', '.join(data['official_dependencies']) or 'none') + '\n')
    if not data['packages']:
        parts.append('No AUR updates to review.\n')
    return ''.join(parts)


def save_baseline(package):
    root = state_dir()
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    data = {k: package[k] for k in ('revision', 'maintainer', 'files')}
    fd, tmp = tempfile.mkstemp(dir=root)
    try:
        with os.fdopen(fd, 'w') as f:
            json.dump(data, f)
        os.replace(tmp, root / (valid_name(package['base']) + '.json'))
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


CONFLICT_MARK = 'UNI-CONFLICT '


def find_conflicts(archives, names):
    """Files a built package would put where another installed package already has its file.
    pacman only says so after it has tried; this looks first, so a person can choose before anything is changed."""
    found = []
    for archive in archives:
        listing = command(['pacman', '-Qlpq', '--', archive], quiet=True)
        for line in listing.stdout.decode('utf-8', 'replace').splitlines():
            if not line or line.endswith('/'):
                continue
            path = '/' + line.lstrip('/')
            if not os.path.lexists(path) or os.path.isdir(path) and not os.path.islink(path):
                continue
            owner = command(['pacman', '-Qoq', '--', path], quiet=True)
            who = owner.stdout.decode('utf-8', 'replace').strip()
            if owner.returncode == 0 and who and who not in names:
                found.append({'path': path, 'owner': who})
    return found


def ask_conflict(conflicts, stdin=None):
    """Offer the choices (a window of the store answers through the terminal; at a console the person types).
    Returns 'overwrite', 'remove' or '' (cancel). End of input is a cancel."""
    stdin = stdin or sys.stdin
    owners = sorted({c['owner'] for c in conflicts})
    print('\nThe new package would replace files that belong to another installed package:')
    for c in conflicts[:30]:
        print(f"  {c['path']}  (owned by {c['owner']})")
    if len(conflicts) > 30:
        print(f'  … and {len(conflicts) - 30} more')
    print(CONFLICT_MARK + json.dumps({'conflicts': conflicts, 'owners': owners}), flush=True)
    print('Choose: overwrite (replace those files), remove (uninstall ' + ', '.join(owners) +
          ' first), or cancel [cancel]: ', end='', flush=True)
    answer = stdin.readline().strip().lower()
    print()
    return answer if answer in ('overwrite', 'remove') else ''


def build(path, approval, conflict="ask"):
    data = json.loads(Path(path).read_text())
    if not approval or digest(data) != approval:
        raise ReviewError('Approval missing or reviewed content changed; review again')
    if data.get('schema') != 1:
        raise ReviewError('Unsupported review format')
    # A primary-maintainer transfer while the dialog was open invalidates approval.
    for p in data['packages']:
        rows = metadata([p['requested']])
        row = next((r for r in rows if r.get('Name') == p['requested']), None)
        if not row or row.get('PackageBase') != p['base'] or row.get('Maintainer') != p['maintainer']:
            raise ReviewError('AUR ownership changed after review; review again')
    if data['official_dependencies']:
        checked(['pkexec', 'pacman', '-S', '--needed', '--asdeps', '--noconfirm', '--',
                 *data['official_dependencies']], stream=True)
    for p in data['packages']:
        with tempfile.TemporaryDirectory(prefix='uni-aur-build-') as folder:
            root = Path(folder)
            _write_files(root, p['files'])
            # Reviewed bytes only reach makepkg through the suspcheck gate (paru and yay hooks never see this path).
            suspcheck_gate(root, p['base'])
            print(f"Building reviewed {p['base']} at {p['revision']}", flush=True)
            # Never --syncdeps: makepkg cannot fetch an unreviewed AUR recipe.
            checked(['makepkg', '--cleanbuild', '--force', '--noconfirm'], cwd=folder, stream=True)
            listed = checked(['makepkg', '--packagelist'], cwd=folder).decode().splitlines()
            # A split recipe (and the debug package, which may not even be produced) lists
            # more than was asked for: install only the reviewed names.
            built = {Path(a).name.rsplit('-', 3)[0]: a for a in listed}
            archives = [built.get(n) for n in p['names']]
            if any(a is None or not Path(a).is_file() or Path(a).is_symlink()
                   or not Path(a).resolve().is_relative_to(root.resolve()) for a in archives):
                raise ReviewError('Build did not produce local package archives')
            new_deps = [n for n in p['names'] if n not in p['explicit']
                        and command(['pacman', '-Qq', '--', n]).returncode != 0]
            overwrite = []
            conflicts = find_conflicts(archives, set(p['names']))
            if conflicts:
                choice = conflict if conflict in ('overwrite', 'remove') else (ask_conflict(conflicts) if conflict == 'ask' else '')
                if not choice:
                    raise ReviewError('The new package conflicts with files of another package; nothing was installed')
                if choice == 'remove':
                    checked(['pkexec', 'pacman', '-R', '--noconfirm', '--', *sorted({c['owner'] for c in conflicts})], stream=True)
                else:
                    overwrite = [a for c in conflicts for a in ('--overwrite', c['path'])]
            checked(['pkexec', 'pacman', '-U', '--noconfirm', *overwrite, '--', *archives], stream=True)
            if new_deps:
                checked(['pkexec', 'pacman', '-D', '--asdeps', '--', *new_deps], stream=True)
            save_baseline(p)
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='action', required=True)
    sub.add_parser('install').add_argument('names', nargs='+')
    sub.add_parser('upgrade')
    b = sub.add_parser('build')
    b.add_argument('manifest')
    b.add_argument('--approval', required=True)
    b.add_argument('--conflict', choices=('ask', 'cancel', 'overwrite', 'remove'), default='ask',
                   help='what to do when files belong to another package (default: ask)')
    args = parser.parse_args(argv)
    try:
        if args.action == 'build':
            return build(args.manifest, args.approval, args.conflict)
        session = prepare(getattr(args, 'names', []), upgrade=args.action == 'upgrade')
        try:
            print(session.text, flush=True)
            if not session.data['packages']:
                return 0
            print('Type approve to build and install these exact recipes; anything else cancels: ', end='', flush=True)
            if sys.stdin.readline().strip() != 'approve':
                print('\nAUR review canceled; nothing was built.')
                return 1
            return build(session.path, session.digest)
        finally:
            session.close()
    except (ReviewError, OSError, ValueError, KeyError) as exc:
        print(f'AUR review stopped: {exc}', file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == '__main__':
    sys.exit(main())
