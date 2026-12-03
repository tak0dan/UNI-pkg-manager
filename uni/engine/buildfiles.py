"""The build scripts of AUR and official Arch packages, to read before installing. Nothing is
executed or saved; the text is fetched over https with a time and size limit and made safe to
print.

    fetch("yay", "aur") -> BuildFile
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field

AUR = "https://aur.archlinux.org"
GITLAB = "https://gitlab.archlinux.org/archlinux/packaging/packages"
SEARCH = "https://archlinux.org/packages/search/json/"
HOSTS = ("aur.archlinux.org", "gitlab.archlinux.org", "archlinux.org")
TIMEOUT = 15
LIMIT = 1024 * 1024
PACKAGE = re.compile(r"[A-Za-z0-9@_+][A-Za-z0-9@._+-]{0,127}")
FILE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.+@-]{0,127}")

# Things worth a second look. They point at lines; they do not judge them.
RISKS = (
    (re.compile(r"\|\s*(sudo\s+)?(ba|z|da|fi)?sh\b"), "pipes text into a shell"),
    (re.compile(r"^(?!\s*(source|url|#)).*\b(curl|wget)\b(?![^\n]*depends)"), "downloads outside the source list"),
    (re.compile(r"\bbase64\s+(-d|--decode)\b|\beval\b"), "runs or decodes hidden text"),
    (re.compile(r"\bsudo\b|\bpkexec\b"), "asks for root"),
    (re.compile(r"\b(cp|mv|rm|ln|tee|install)\b[^#]*\s['\"]?/(etc|usr|home|root|boot|var)\b|>\s*/(etc|usr|boot)/"),
     "touches a system path outside the package folder"),
)


class BuildFileError(Exception):
    pass


@dataclass
class BuildFile:
    source: str
    name: str
    base: str
    file: str
    url: str
    text: str
    warnings: list[dict] = field(default_factory=list)
    install_file: str = ""  # the install script the PKGBUILD names, readable with file=


class _Redirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _allowed(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _allowed(url: str) -> None:
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "https" or parts.hostname not in HOSTS or "/users/sign_in" in parts.path:
        raise BuildFileError(f"not found, or redirected somewhere unexpected ({parts.scheme}://{parts.hostname})")


def get(url: str) -> bytes:
    _allowed(url)
    request = urllib.request.Request(url, headers={"User-Agent": "uni"})
    try:
        with urllib.request.build_opener(_Redirects).open(request, timeout=TIMEOUT) as reply:
            if reply.status != 200:
                raise BuildFileError(f"the server answered {reply.status}")
            if reply.headers.get_content_type() == "text/html":
                raise BuildFileError("the server sent a web page, not the file")
            data = reply.read(LIMIT + 1)
    except urllib.error.HTTPError as exc:
        raise BuildFileError("not found" if exc.code == 404 else f"the server answered {exc.code}") from exc
    except OSError as exc:
        raise BuildFileError(f"could not fetch it ({exc})") from exc
    if len(data) > LIMIT:
        raise BuildFileError(f"larger than {LIMIT} bytes; not showing it")
    return data


def plain(text: str) -> str:
    """Control characters, terminal escapes and invisible direction marks become visible marks."""
    lines = text.replace("\r\n", "\n").split("\n")
    return "\n".join("".join(c if c.isprintable() else "�" for c in line.replace("\t", "    "))
                     for line in lines)


def repo_name(name: str) -> str:
    """The name of a package's repository on Arch's GitLab, which cannot hold every character."""
    name = re.sub(r"([A-Za-z0-9]+)\+([A-Za-z]+)", r"\1-\2", name)
    name = name.replace("+", "plus")
    name = re.sub(r"[^A-Za-z0-9_.-]", "-", name)
    name = re.sub(r"[_-]{2,}", "-", name)
    return "unix-tree" if name == "tree" else name


def pkgbase(name: str, source: str) -> str:
    """The package a name is built from (split packages share one build file)."""
    if source == "aur":
        url, key, results = f"{AUR}/rpc/v5/info?" + urllib.parse.urlencode({"arg[]": name}), "PackageBase", "Name"
    else:
        url, key, results = f"{SEARCH}?" + urllib.parse.urlencode({"name": name}), "pkgbase", "pkgname"
    try:
        rows = json.loads(get(url))["results"]
        base = next((str(r[key]) for r in rows if r.get(results) == name), "")
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise BuildFileError(f"unreadable answer about {name} ({exc})") from exc
    if not base:
        raise BuildFileError(f"{name} is not in {'the AUR' if source == 'aur' else 'the official repositories'}")
    if not PACKAGE.fullmatch(base):
        raise BuildFileError("the package base has an unexpected name")
    return base


def url_for(base: str, source: str, file: str) -> str:
    if source == "aur":
        return f"{AUR}/cgit/aur.git/plain/{urllib.parse.quote(file)}?h={urllib.parse.quote(base)}"
    return f"{GITLAB}/{urllib.parse.quote(repo_name(base))}/-/raw/main/{urllib.parse.quote(file)}"


def risks(text: str) -> list[dict]:
    found = []
    for number, line in enumerate(text.split("\n"), 1):
        if line.lstrip().startswith("#"):
            continue
        found += [{"line": number, "why": why, "text": line.strip()[:200]}
                  for pattern, why in RISKS if pattern.search(line)]
    return found


def fetch(name: str, source: str, file: str = "PKGBUILD") -> BuildFile:
    if source in ("paru", "yay"):
        source = "aur"
    if source not in ("aur", "pacman"):
        raise BuildFileError("build files can be shown for AUR and official Arch packages only")
    if not PACKAGE.fullmatch(name) or not FILE.fullmatch(file):
        raise BuildFileError(f"not a package or file name: {name!r} {file!r}")
    base = pkgbase(name, source)
    url = url_for(base, source, file)
    text = plain(get(url).decode("utf-8", "replace"))
    install = re.search(r"""^\s*install=['"]?([^'"\s#]+)""", text, re.M)
    named = install[1].replace("$pkgname", name).replace("${pkgname}", name) if install else ""
    return BuildFile(source, name, base, file, url, text, risks(text),
                     named if file == "PKGBUILD" and FILE.fullmatch(named) else "")
