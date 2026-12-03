"""User-level npm, pnpm, and pip integrations used by Sunshine Store.

PyPI has no supported general search endpoint, so pip search is exact project-name
lookup through its JSON API. npm and pnpm use the public npm Registry search API.
Pip packages each live in a separate venv under the user's data directory.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from .model import Candidate

NPM_SEARCH = "https://registry.npmjs.org/-/v1/search"
PYPI_PROJECT = "https://pypi.org/pypi/{}/json"
NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,213}$")
NPM_NAME = re.compile(r"^(?:@[A-Za-z0-9._-]+/)?[A-Za-z0-9][A-Za-z0-9._-]{0,213}$")


def _norm_project(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _request(url: str) -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": "Sunshine-Store/1", "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=12) as response:
        return json.load(response)


def search(source: str, term: str, fetch=_request) -> list[Candidate]:
    """Return live candidates. For pip, only the exact normalized project name is queried."""
    if source not in ("npm", "pnpm", "pip") or not term.strip():
        return []
    if source == "pip":
        name = term.strip()
        if not NAME.fullmatch(name):
            return []
        url = PYPI_PROJECT.format(urllib.parse.quote(name, safe=""))
        try:
            data = fetch(url)
        except (OSError, ValueError, urllib.error.HTTPError):
            return []
        info = data.get("info") or {}
        if _norm_project(info.get("name") or "") != _norm_project(name):
            return []
        return [Candidate("pip", info["name"], info.get("version") or "", info.get("summary") or "",
                          url=info.get("project_url") or "")]
    params = urllib.parse.urlencode({"text": term, "size": 20})
    try:
        data = fetch(f"{NPM_SEARCH}?{params}")
    except (OSError, ValueError, urllib.error.HTTPError):
        return []
    out = []
    for row in data.get("objects") or []:
        pkg = row.get("package") or {}
        name = pkg.get("name")
        if name and NPM_NAME.fullmatch(name):
            out.append(Candidate(source, name, pkg.get("version") or "", pkg.get("description") or "",
                                 url=(pkg.get("links") or {}).get("homepage") or ""))
    return out


def _data_dir() -> Path:
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData/Local")
    else:
        base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local/share")
    return Path(base) / "uni" / "language-packages"


def _valid(name: str, source: str = "pip") -> str:
    pattern = NPM_NAME if source in ("npm", "pnpm") else NAME
    if not pattern.fullmatch(name):
        raise ValueError("invalid package name")
    return name


def pip_env(name: str) -> Path:
    # Normalize for a stable, traversal-proof per-project environment directory.
    safe = re.sub(r"[^A-Za-z0-9._-]", "_", _valid(name))
    return _data_dir() / "pip" / safe


def installed(source: str) -> set[str]:
    """Installed user-level package names for these manager-specific prefixes."""
    root = _data_dir()
    if source == "pip":
        folder = root / "pip"
        return {p.name for p in folder.iterdir() if p.is_dir() and (p / ".uni-installed").is_file()} if folder.is_dir() else set()
    if source not in ("npm", "pnpm"):
        return set()
    if not shutil.which(source):
        return set()
    if source == "npm":
        argv = ["npm", "ls", "--global", "--depth=0", "--json", "--prefix", str(root / "npm")]
    else:
        argv = ["pnpm", "ls", "--global", "--depth=0", "--json", "--global-dir", str(root / "pnpm/global")]
    try:
        from .backends import resolve_argv
        argv = resolve_argv(argv)
        proc = subprocess.run(argv, capture_output=True, text=True, timeout=20, check=False)
        data = json.loads(proc.stdout or "{}")
        rows = data if isinstance(data, list) else [data]
        return {name for row in rows if isinstance(row, dict)
                for name in (row.get("dependencies") or {}).keys()}
    except (OSError, subprocess.SubprocessError, ValueError):
        return set()


def outdated(source: str) -> list[str]:
    """Return update notices from the same user-scoped managers used for installation."""
    from .backends import resolve_argv
    root = _data_dir()
    if source == "npm":
        argv = ["npm", "outdated", "--global", "--json", "--prefix", str(root / "npm")]
        try:
            proc = subprocess.run(resolve_argv(argv),
                                  capture_output=True, text=True, timeout=60, check=False)
            rows = json.loads(proc.stdout or "{}")
            return [f"{name}  {row.get('current', '')} -> {row.get('latest', '')}" for name, row in rows.items()]
        except (OSError, subprocess.SubprocessError, ValueError):
            return []
    if source == "pnpm":
        base = str(root / "pnpm")
        argv = ["pnpm", "outdated", "--global", "--json", "--global-dir", base + "/global"]
        try:
            proc = subprocess.run(resolve_argv(argv),
                                  capture_output=True, text=True, timeout=60, check=False)
            data = json.loads(proc.stdout or "[]")
            rows = data if isinstance(data, list) else data.get("packages", [])
            return [f"{x.get('name', '')}  {x.get('current', '')} -> {x.get('latest', '')}" for x in rows if x.get("name")]
        except (OSError, subprocess.SubprocessError, ValueError):
            return []
    if source == "pip":
        rows = []
        for name in sorted(installed("pip"), key=str.casefold):
            env = pip_env(name)
            py = env / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
            try:
                proc = subprocess.run([str(py), "-m", "pip", "list", "--outdated", "--format=json"],
                                      capture_output=True, text=True, timeout=60, check=False)
                data = json.loads(proc.stdout or "[]")
                rows.extend(f"{x['name']}  {x.get('version', '')} -> {x.get('latest_version', '')}" for x in data)
            except (OSError, subprocess.SubprocessError, ValueError, KeyError):
                continue
        return rows
    return []


def command(source: str, operation: str, name: str) -> list[str]:
    """Build a no-shell, per-user command. Pip always creates a venv, avoiding PEP 668 writes."""
    name = _valid(name, source)
    if source == "npm":
        prefix = str(_data_dir() / "npm")
        return ["npm", "install" if operation == "install" else "uninstall", "--global", "--prefix", prefix, name]
    if source == "pnpm":
        root = str(_data_dir() / "pnpm")
        return ["pnpm", "add" if operation == "install" else "remove", "--global", "--global-dir", root + "/global",
                "--global-bin-dir", root + "/bin", name]
    if source == "pip":
        return [sys.executable, "-m", "uni.langpkg", operation, name]
    raise ValueError(f"unsupported language package source: {source}")


def _pip(operation: str, name: str) -> int:
    name = _valid(name)
    env = pip_env(name)
    if operation == "remove":
        if env.is_symlink():
            env.unlink()
        elif env.exists():
            shutil.rmtree(env)
        return 0
    env.parent.mkdir(parents=True, exist_ok=True)
    if not (env / ("Scripts/python.exe" if os.name == "nt" else "bin/python")).exists():
        subprocess.run([sys.executable, "-m", "venv", str(env)], check=True)
    py = env / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    result = subprocess.run([str(py), "-m", "pip", "install", name], check=False).returncode
    if result == 0:
        (env / ".uni-installed").write_text(name, encoding="utf-8")
    return result


def update_pip() -> int:
    """Upgrade each explicitly managed package inside its own venv."""
    status = 0
    for name in sorted(installed("pip"), key=str.casefold):
        env = pip_env(name)
        py = env / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        rc = subprocess.run([str(py), "-m", "pip", "install", "--upgrade", name], check=False).returncode
        status = status or rc
    return status


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv == ["update"]:
        return update_pip()
    if len(argv) != 2 or argv[0] not in ("install", "remove"):
        print("usage: python -m uni.langpkg install|remove PACKAGE", file=sys.stderr)
        return 2
    return _pip(argv[0], argv[1])


if __name__ == "__main__":
    raise SystemExit(main())
