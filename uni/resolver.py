"""Name resolution: typed name -> program -> each source's own name -> ranked choice.

The command syntax and the spelling of a name only say which program is meant (identify.py).
Each source, in priority order, is then asked for that program under *its own* name. A name is
**verified** for a source, and may be installed automatically, only when one of these says so:

  typed      it was typed in that source's own namespace (or the source was named with --from)
  table      uni's curated table or the user's packages.toml
  appstream  the distro's and Flathub's AppStream catalogues publish the same application id
  repology   both are the main package of the same Repology project
  homepage   two reviewed repositories use the same name and declare the same upstream homepage

Everything else (same spelling elsewhere, the last part of an app id, a look-alike search hit, a
variant) is a **suggestion**: shown with the command that would accept it, never installed by uni.
Candidates are ranked by pin, then source priority. Equal rank means a real tie, which the caller
must resolve by asking.
"""

from __future__ import annotations

import dataclasses
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from . import appstream as appstream_mod
from . import detect
from . import names as names_mod
from .backends import Backend, BackendError
from .identify import Identity, identify, match_key
from .model import Candidate
from .names import NameSpec, ecosystem, foreign_manager, honour, parse_name, safe_ref
from .repology import REPOS, Repology, _VARIANT

DATA_PACKAGES = Path(__file__).parent / "data" / "packages.toml"

EXIT_NOT_FOUND = 3
EXIT_REFUSED = 4

# Repositories whose package metadata (here: the homepage field) passes a review.
REVIEWED = frozenset({"pacman", "apt", "dnf", "zypper", "xbps", "pkg", "brew"})
MAX_SUGGESTIONS = 8


@dataclass(frozen=True)
class Relation:
    to: str
    kind: str  # "renamed" (same project) or "fork" (different project, must confirm)


@dataclass
class PackageDB:
    aliases: dict[str, dict[str, list[str]]] = field(default_factory=dict)
    relations: dict[str, Relation] = field(default_factory=dict)
    variants: dict[str, dict[str, list[str]]] = field(default_factory=dict)  # other packages of a program
    spellings: dict[str, dict[str, list[str]]] = field(default_factory=dict)  # recognised, never installed
    collisions: dict[str, dict[str, str]] = field(default_factory=dict)  # ecosystem -> name -> what it is
    curated_only: set[str] = field(default_factory=set)  # programs whose gaps Repology must not fill
    own: set[tuple[str, str]] = field(default_factory=set)  # (program, ecosystem) from the user's file
    _index: dict | None = field(default=None, repr=False)

    @classmethod
    def load(cls, paths: list[Path]) -> "PackageDB":
        db = cls()
        for number, path in enumerate(paths):
            if not path.exists():
                continue
            data = tomllib.loads(path.read_text(encoding="utf-8"))
            for section in ("packages", "variants", "spellings"):
                target = db.aliases if section == "packages" else getattr(db, section)
                for term, per_backend in data.get(section, {}).items():
                    target.setdefault(term, {}).update(per_backend)
                    if section == "packages" and number:
                        db.own.update((term, eco) for eco in per_backend)
            for eco, entries in data.get("collisions", {}).items():
                db.collisions.setdefault(eco, {}).update(entries)
            db.curated_only.update(data.get("curated_only", []))
            for term, rel in data.get("relations", {}).items():
                if rel.get("kind") not in ("renamed", "fork"):
                    raise ValueError(f"{path}: relation '{term}' has unknown kind")
                db.relations[term] = Relation(rel["to"], rel["kind"])
        return db

    def _entries(self) -> dict[str, list[tuple[str, str]]]:
        if self._index is None:
            index: dict[str, list[tuple[str, str]]] = {}
            for table in (self.aliases, self.spellings):
                for program, per_eco in table.items():
                    for eco, listed in per_eco.items():
                        for name in listed:
                            index.setdefault(name.casefold(), []).append((program, eco))
            self._index = index
        return self._index

    def find(self, ecos: set[str] | None, name: str) -> dict[str, str]:
        """{program: ecosystem} for every program that `ecos` (None: any) knows as `name`."""
        found: dict[str, str] = {}
        for program, eco in sorted(self._entries().get(name.casefold(), [])):
            if ecos is not None and ecosystem(eco) not in ecos:
                continue
            listed = self.aliases.get(program, {}).get(eco, []) + self.spellings.get(program, {}).get(eco, [])
            if match_key(eco, name) in (match_key(eco, n) for n in listed):
                found.setdefault(program, eco)
        return found

    def known(self, name: str) -> bool:
        return name in self.aliases or bool(self.find(None, name))

    def names_in(self, program: str, source: str, table: str = "aliases") -> list[str]:
        per_eco = getattr(self, table).get(program, {})
        return per_eco.get(source) or per_eco.get(ecosystem(source)) or []


@dataclass(frozen=True)
class Suggestion:
    cand: Candidate
    why: str

    def command(self, op: str = "install") -> str:
        if self.cand.source == "brew" and self.cand.remote == "cask":
            return f"uni brew {op} --cask {self.cand.ref} --from brew"
        return f"uni {op} {self.cand.ref} --from {self.cand.source}"


@dataclass
class Resolution:
    term: str
    ranked: list[Candidate] = field(default_factory=list)
    tie: bool = False
    replacement: str | None = None  # set when the request is a fork of another project
    notes: list[str] = field(default_factory=list)
    hints: list[Candidate] = field(default_factory=list)  # matches in disabled sources
    skipped: Candidate | None = None  # --needed: the installed candidate that satisfies the term
    error: str | None = None
    code: int = 0
    spec: NameSpec | None = None
    identity: Identity | None = None
    evidence: dict[tuple[str, str], str] = field(default_factory=dict)
    decoration_notes: dict[str, list[str]] = field(default_factory=dict)  # source -> notes
    passed_over: list[tuple[str, str]] = field(default_factory=list)  # (source, why), in ranking order
    suggestions: list[Suggestion] = field(default_factory=list)

    @property
    def best(self) -> Candidate | None:
        return self.ranked[0] if self.ranked else None

    def why(self, cand: Candidate) -> str:
        return self.evidence.get((cand.source, cand.ref), "")

    def skipped_before(self, cand: Candidate, order: list[str]) -> list[tuple[str, str]]:
        """Sources ranked above the chosen one, each with the reason it was not used."""
        above = order[:order.index(cand.source)] if cand.source in order else []
        reasons = dict(self.passed_over)
        return [(sid, reasons.get(sid, "another source was picked")) for sid in above]


class Context:
    """Everything resolution needs: config, live backends, curated table, AppStream, Repology."""

    verbose = False  # every query is being printed, so nothing may animate

    def __init__(self, cfg: dict, backends: dict[str, Backend], native: str | None,
                 db: PackageDB, repology: Repology, appstream=None):
        self.cfg = cfg
        self.backends = backends
        self.native = native
        self.db = db
        self.repology = repology
        self._appstream = appstream
        self.warnings: list[str] = []  # backend failures seen during resolution, shown as notes
        self._queries: dict[tuple[str, str], list[Candidate] | BackendError] = {}

    @property
    def appstream(self) -> appstream_mod.AppStream:
        if self._appstream is None:
            self._appstream = appstream_mod.AppStream()
        elif isinstance(self._appstream, appstream_mod.LazyAppStream):
            self._appstream = self._appstream.load()
            self.warnings.extend(self._appstream.warnings)
        return self._appstream

    def query(self, sid: str, name: str) -> list[Candidate]:
        """A backend's exact-name lookup, asked once per name for each resolution."""
        key = (sid, name)
        if key not in self._queries:
            try:
                self._queries[key] = [c for c in self.backends[sid].query(name) if safe_ref(c.ref)]
            except BackendError as exc:
                self.warnings.append(f"{exc} (while looking up '{name}')")
                self._queries[key] = exc
        found = self._queries[key]
        if isinstance(found, BackendError):
            raise found
        return list(found)

    def forget_queries(self) -> None:
        self._queries.clear()

    def concrete(self, name: str) -> str | None:
        """Turn the config's logical 'native' into the detected manager's id."""
        return self.native if name == "native" else name

    def _source_cfg(self, sid: str) -> dict:
        key = "native" if sid == self.native else sid
        # An explicit [sources] winget entry (written by `uni scan` on Windows) outranks "native".
        if sid == self.native == "winget" and "winget" in self.cfg["sources"]:
            key = "winget"
        return self.cfg["sources"].get(key, {})

    def priority(self, sid: str) -> int:
        return self._source_cfg(sid).get("priority", 99)

    def rank(self, sid: str) -> tuple[bool, bool, int]:
        """Another system's manager ranks below every other source, whatever number it was given,
        and a language source below every source for programs."""
        return foreign_manager(sid, self.native), sid in detect.LANGUAGE_SOURCES, self.priority(sid)

    def enabled(self, sid: str) -> bool:
        return sid in self.backends and bool(self._source_cfg(sid).get("enabled"))

    def enabled_ids(self) -> list[str]:
        return sorted((s for s in self.backends if self.enabled(s)), key=self.rank)

    def pin_for(self, term: str) -> str | None:
        pin = self.cfg["pins"].get(term)
        return self.concrete(pin) if pin else None

    def available_ids(self) -> list[str]:
        return sorted(detect.ordered(self.backends, self.native),
                      key=lambda s: (foreign_manager(s, self.native), s in detect.LANGUAGE_SOURCES,
                                     not self.enabled(s), self.priority(s)))


def _leaf(name: str) -> str:
    return name.rstrip(".").split(".")[-1].lower()


@dataclass(frozen=True)
class _Wanted:
    name: str  # the name in the source's namespace
    evidence: str
    order: int  # preference between several verified names of one source
    cask: bool | None = None  # brew: which kind this name is


@dataclass
class _Found:
    verified: list[tuple[Candidate, str, int]] = field(default_factory=list)
    loose: list[Candidate] = field(default_factory=list)  # answers under another name
    unsure: list[Suggestion] = field(default_factory=list)
    reason: str = ""


class _Search:
    """One typed name, looked for in one source after another."""

    def __init__(self, spec: NameSpec, identity: Identity, ctx: Context, explicit: bool):
        self.spec, self.identity, self.ctx, self.explicit = spec, identity, ctx, explicit
        self.db = ctx.db

    # ---- what to ask a source for
    def _typed_name(self, eco: str) -> str:
        if self.spec.at and eco == "brew":
            return f"{self.spec.name}@{self.spec.version}"
        return self.spec.name

    def _curated(self, sid: str) -> list[_Wanted]:
        program = self.identity.program
        if program is None:
            return []
        eco = ecosystem(sid)
        keys = [(sid, None)]
        if eco == "brew":
            keys = [("brew", False), ("cask", True)]
            if self.spec.cask is not None:
                keys = [k for k in keys if k[1] == self.spec.cask]
        wanted = []
        for key, cask in keys:
            for name in self.db.names_in(program, key):
                if self.spec.at and eco == "brew":
                    name = f"{name}@{self.spec.version}"
                owner = "your packages.toml" if (program, key) in self.db.own else "uni's curated table"
                wanted.append(_Wanted(name, f"{owner}: '{program}' is '{name}' in {eco}", len(wanted), cask))
        return wanted

    def wanted(self, sid: str) -> list[_Wanted]:
        eco = ecosystem(sid)
        curated = self._curated(sid)
        literal = self._typed_name(eco)
        own_namespace = eco in self.spec.ecos and (
            self.identity.program is None and self.identity.how != "ambiguous"
            or self.identity.how == "namespace" and not curated)
        if not (own_namespace or self.explicit):
            return curated
        if any(match_key(eco, w.name) == match_key(eco, literal) for w in curated):
            return curated
        if self.explicit and not own_namespace:
            why = f"you named {sid}, and '{literal}' is asked for under {sid}'s own name"
        else:
            why = f"'{literal}' was typed as a {'/'.join(sorted(self.spec.ecos))} name"
        # An exact name wins over other names of the same program. But when `literal` is, in this
        # source, the name of a *different* program than the one meant, the user has to choose.
        owners = set(self.db.find({eco}, literal)) - {self.identity.program}
        clash = bool(curated and owners and eco not in self.spec.ecos)
        first = _Wanted(literal, why, 0 if clash else -1, self.spec.cask if eco == "brew" else None)
        return [first, *curated]

    def anchors(self) -> list[tuple[str, str]]:
        """(ecosystem, name) pairs already known to be this program: where evidence starts from."""
        found: list[tuple[str, str]] = []
        if self.identity.program is not None:
            for eco, listed in self.db.aliases.get(self.identity.program, {}).items():
                found += [(eco, name) for name in listed]
        elif self.identity.how != "ambiguous":
            native = ecosystem(self.ctx.native or "")
            for eco in sorted(self.spec.ecos, key=lambda e: e != native):
                found.append((eco, self._typed_name(eco)))
        return found

    def _from_appstream(self, sid: str) -> tuple[list[_Wanted], list[tuple[str, str]]]:
        """(verified names, [(unclear name, why)])."""
        eco, native = ecosystem(sid), ecosystem(self.ctx.native or "")
        if native not in names_mod.SYSTEM_MANAGERS or eco not in (native, "flatpak"):
            return [], []
        catalogue = self.ctx.appstream
        for anchor_eco, anchor in self.anchors():
            if eco == native and anchor_eco == "flatpak":
                linked, leaf = catalogue.packages_for(anchor), _leaf(anchor)
                say = f"AppStream: {native}'s own catalogue ships the application id '{anchor}' in the package '{{}}'"
            elif eco == "flatpak" and anchor_eco == native:
                linked, leaf = catalogue.apps_for(anchor), anchor.lower()
                say = f"AppStream: the {native} package '{anchor}' ships the application id '{{}}', which Flathub publishes"
            else:
                continue
            if not linked:
                continue
            # A variant (firefox-esr) is another package, even when it kept the program's id.
            plain = [n for n in linked if eco == "flatpak" or not _VARIANT.search(n) or _VARIANT.search(leaf)]
            if len(plain) > 1:
                plain = [n for n in plain if (_leaf(n) if eco == "flatpak" else n.lower()) == leaf]
            if len(plain) == 1:
                return [_Wanted(plain[0], say.format(plain[0]), 0)], []
            return [], [(n, say.format(n) + ", but it is a variant or one of several") for n in linked]
        return [], []

    def _from_repology(self, sid: str) -> list[_Wanted]:
        eco = ecosystem(sid)
        if eco not in REPOS or self.identity.program in self.db.curated_only:
            return []
        targets = [eco]
        if eco == "brew":
            targets = {True: ["cask"], False: ["brew"], None: ["brew", "cask"]}[self.spec.cask]
        anchors = [a for a in self.anchors() if a[0] in REPOS]
        native = ecosystem(self.ctx.native or "")
        # Names AppStream links to an app id are good starting points too.
        for anchor_eco, anchor in self.anchors():
            if anchor_eco == "flatpak" and native in REPOS:
                linked = self.ctx.appstream.packages_for(anchor)
                if len(linked) == 1:
                    anchors.append((native, linked[0]))
        for anchor_eco, anchor in anchors[:3]:
            wanted_targets = [t for t in targets if t != anchor_eco]
            if not wanted_targets:
                continue
            project, linked = self.ctx.repology.link(anchor_eco, anchor, wanted_targets)
            if linked:
                return [_Wanted(name, f"Repology: {anchor_eco} '{anchor}' and {target} '{name}' are both the "
                                      f"main package of the project '{project}'", i,
                                None if eco != "brew" else target == "cask")
                        for i, (target, name) in enumerate(linked.items())]
        return []

    def _from_homepage(self, sid: str) -> list[_Wanted]:
        eco = ecosystem(sid)
        if eco not in REVIEWED:
            return []
        for anchor_eco, anchor in self.anchors():
            if anchor_eco == eco or anchor_eco not in REVIEWED or anchor_eco not in self.ctx.backends:
                continue
            try:
                here = self.ctx.query(anchor_eco, anchor)
                there = self.ctx.query(sid, anchor)
            except BackendError:
                continue
            for a in here:
                for b in there:
                    if (a.ref == b.ref == anchor and a.remote != "cask" and b.remote != "cask"
                            and same_homepage(a.url, b.url)):
                        return [_Wanted(anchor, f"homepage: {anchor_eco} and {eco} both call it '{anchor}' and "
                                                f"both name {a.url} as its homepage", 0)]
        return []

    # ---- asking
    def look(self, sid: str) -> _Found:
        found = _Found()
        wanted = self.wanted(sid)
        unclear: list[tuple[str, str]] = []
        if not wanted and self.identity.how != "ambiguous":
            wanted, unclear = self._from_appstream(sid)
            wanted = wanted or self._from_repology(sid) or self._from_homepage(sid)
        eco = ecosystem(sid)
        failed = ""
        for item in wanted:
            if not safe_ref(item.name):
                continue
            try:
                answers = self.ctx.query(sid, item.name)
            except BackendError as exc:
                failed = f"the lookup failed: {exc.message}"
                continue
            for cand in answers:
                if item.cask is not None and (cand.remote == "cask") != item.cask:
                    continue
                if match_key(eco, cand.ref) == match_key(eco, item.name):
                    found.verified.append((cand, item.evidence, item.order))
                else:
                    found.loose.append(cand)
        for name, why in unclear:
            found.unsure += [Suggestion(c, why) for c in self._quiet(sid, name) if c.ref == name]
        if not found.verified:
            if failed:
                found.reason = failed
            elif wanted:
                asked = ", ".join(dict.fromkeys(f"'{w.name}'" for w in wanted))
                found.reason = f"does not have it (asked for {asked})"
            else:
                found.reason = "no verified name for it there"
        return found

    def _quiet(self, sid: str, name: str) -> list[Candidate]:
        if not safe_ref(name):
            return []
        try:
            return self.ctx.query(sid, name)
        except BackendError:
            return []

    def guesses(self, sid: str, found: _Found) -> list[Suggestion]:
        """Look-alikes in one source. Only ever shown, never installed."""
        eco = ecosystem(sid)
        out = list(found.unsure)
        out += [Suggestion(c, f"{sid} answered with another name than the one asked for") for c in found.loose]
        spec = self.spec
        for program in (self.identity.program, *self.identity.choices):
            if program is None:
                continue
            if program in self.identity.choices:
                for name in self.db.names_in(program, sid):
                    out += [Suggestion(c, f"if you mean the program '{program}'")
                            for c in self._quiet(sid, name) if match_key(eco, c.ref) == match_key(eco, name)]
            for name in self.db.names_in(program, sid, "variants"):
                out += [Suggestion(c, f"a variant of '{program}': a different package")
                        for c in self._quiet(sid, name) if match_key(eco, c.ref) == match_key(eco, name)]
        out += [Suggestion(c, f"only the spelling '{spec.name}' matches; nothing shows it is the same program")
                for c in self._quiet(sid, spec.name)]
        leaf = _leaf(spec.name) if spec.spelled else spec.name.lower()
        if spec.spelled and leaf != spec.name:
            out += [Suggestion(c, f"only the last part of '{spec.name}' matches, and anyone can choose such a name")
                    for c in self._quiet(sid, leaf)]
        native = ecosystem(self.ctx.native or "")
        if eco == "flatpak":
            wanted_home = {_home(self.ctx.appstream.package_home.get(n, ""))
                           for e, n in self.anchors() if e == native} - {""}
            if wanted_home:
                for app, url in sorted(self.ctx.appstream.flathub.items()):
                    if _home(url) in wanted_home:
                        out += [Suggestion(c, f"Flathub lists the same homepage ({url}), which alone proves nothing")
                                for c in self._quiet(sid, app) if c.ref == app][:2]
        if not out:
            try:
                hits = self.ctx.backends[sid].search(leaf)
            except (BackendError, NotImplementedError):
                hits = []
            alike = [c for c in hits if safe_ref(c.ref) and (_leaf(c.ref) if eco == "flatpak" else c.ref.lower()) == leaf]
            out += [Suggestion(c, f"only the name looks like '{leaf}'") for c in alike[:3]]
        return out


# ------------------------------------------------------------------------------------------ homepages

_FORGES = ("github.com", "gitlab.com", "codeberg.org", "sourceforge.net", "bitbucket.org", "launchpad.net",
           "gitlab.gnome.org", "gitlab.freedesktop.org", "invent.kde.org", "sr.ht", "git.sr.ht")
# One domain, many programs: only a page below the front page identifies a program.
_UMBRELLAS = ("gnu.org", "kde.org", "apps.kde.org", "gnome.org", "apps.gnome.org", "freedesktop.org",
              "apache.org", "mozilla.org", "xfce.org", "docs.xfce.org", "python.org", "pypi.org", "github.io",
              "wikipedia.org", "google.com", "microsoft.com", "wiki.archlinux.org", "archlinux.org",
              "debian.org", "fedoraproject.org")


def _home(url: str) -> str:
    """A comparable form of a homepage, or "" when it does not identify one program."""
    url = re.sub(r"[?#].*$", "", (url or "").strip().lower())
    url = re.sub(r"^[a-z+]+://", "", url)
    url = re.sub(r"^www\.", "", url)
    url = re.sub(r"/index\.(html?|php)$", "", url).rstrip("/")
    url = re.sub(r"\.git$", "", url)
    host, _, path = url.partition("/")
    depth = len([p for p in path.split("/") if p])
    if not host or "." not in host:
        return ""
    if host in _FORGES and depth < 2:
        return ""
    if host in _UMBRELLAS and depth < 1:
        return ""
    return url


def same_homepage(a: str, b: str) -> bool:
    return bool(_home(a)) and _home(a) == _home(b)


# ------------------------------------------------------------------------------------------ resolve

def language_name(term: str, source: str, syntax: str = "uni") -> NameSpec:
    """`name`, `name@version` (npm, pnpm; a scoped name keeps its leading @) or `name==version` (pip)."""
    name, sep, version = term.partition("==") if source == "pip" else term.rpartition("@")
    if not (sep and name and version):
        name, version = term, ""
    return NameSpec(typed=term, name=name, syntax=syntax, ecos=frozenset({source}), origin=source, version=version)


def resolve(term: str, ctx: Context, source: str | None = None, installed_only: bool = False,
            syntax: str = "uni", hints: dict | None = None) -> Resolution:
    res = Resolution(term)
    ctx.forget_queries()
    pinned = ctx.pin_for(term)
    if source is None and pinned in detect.LANGUAGE_SOURCES and pinned in ctx.backends:
        source = pinned  # a pin is how the user says that a plain name does mean this package
    if source in detect.LANGUAGE_SOURCES:  # their names and versions follow their own rules
        spec = language_name(term, source, syntax)
        rel = None
    else:
        spec = parse_name(term, syntax, ctx.native, hints, ctx.db.known)
        rel = ctx.db.relations.get(spec.name)
    if rel and rel.kind == "renamed":
        res.notes.append(f"'{spec.name}' was renamed to '{rel.to}'; using '{rel.to}'")
        spec = dataclasses.replace(spec, name=rel.to)
    elif rel:
        res.replacement = rel.to
        res.notes.append(f"'{rel.to}' replaces '{spec.name}' upstream; it is a different project")
        spec = dataclasses.replace(spec, name=rel.to)
    res.spec = spec

    if source is not None:
        if source not in ctx.backends:
            res.error = f"'{source}' is not available on this system"
            res.code = 1
            return res
        sources = [source]  # explicit: exclusive, no fallback, priorities ignored
    else:
        sources = [s for s in ctx.enabled_ids() if s not in detect.LANGUAGE_SOURCES]  # never for a plain name
        if not sources:
            res.error = "no enabled sources; check [sources] in the config"
            res.code = 1
            return res

    def native_has(name: str) -> bool:
        if ctx.native not in ctx.backends:
            return False
        try:
            return any(c.ref == name for c in ctx.query(ctx.native, name))
        except BackendError:
            return False

    identity = identify(spec, ctx.db, ctx.native, native_has)
    res.identity = identity
    search_ = _Search(spec, identity, ctx, explicit=source is not None)

    pin = (ctx.pin_for(term) or ctx.pin_for(spec.name)
           or (ctx.pin_for(identity.program) if identity.program else None))
    sources = sorted(sources, key=lambda s: (s != pin, ctx.rank(s)))

    found: dict[str, _Found] = {}
    ranked: list[tuple[tuple, Candidate]] = []
    refused: list[str] = []
    for sid in sources:
        found[sid] = result = search_.look(sid)
        usable = []
        for cand, evidence, order in result.verified:
            outcome = honour(spec, cand, remove=installed_only)
            if outcome.cand is None:
                result.reason = f"has {cand.ref}, but {outcome.reason}"
                refused.append(f"{sid} has '{cand.ref}', but {outcome.reason}")
                continue
            if installed_only and not ctx.backends[sid].installed(cand.ref):
                result.reason = f"{cand.ref} is not installed from it"
                continue
            usable.append((order, outcome.cand, evidence, outcome.notes))
        for order, cand, evidence, notes in usable:
            if (cand.source, cand.ref) in res.evidence:
                continue
            res.evidence[(cand.source, cand.ref)] = evidence
            res.decoration_notes[sid] = notes
            # The exact name you typed wins over other names of the same program.
            exact = -1 if order < 0 else 0
            ranked.append(((0 if (pin and sid == pin) else 1, ctx.rank(sid), exact, order), cand))
        if not usable:
            res.passed_over.append((sid, result.reason))

    ranked.sort(key=lambda item: item[0])
    res.ranked = [cand for _, cand in ranked]
    if ranked:
        res.tie = sum(1 for key, _ in ranked if key == ranked[0][0]) > 1
    else:
        # A source that answers one name with several different packages: the user may choose
        # among them, in the picker. It is a tie, so nothing is ever installed from it unasked.
        for sid in sources:
            loose = {c.ref: c for c in found[sid].loose if honour(spec, c).cand is not None}
            if len(loose) > 1 and not installed_only:
                res.ranked, res.tie = list(loose.values()), True
                for cand in res.ranked:
                    res.evidence[(sid, cand.ref)] = "none: pick it yourself"
                break

    if not res.ranked or source is None:
        _suggest(res, search_, sources, found, installed_only)

    if source is None and not installed_only:
        # Show where else the program exists, so a disabled source (AUR, snap) is discoverable.
        for sid in ctx.available_ids():
            if not ctx.enabled(sid) and sid not in detect.LANGUAGE_SOURCES:
                res.hints += [c for c, _, _ in search_.look(sid).verified]

    res.notes.extend(ctx.repology.warnings + ctx.warnings)
    if ctx.repology.warnings:
        ctx.repology.warnings.clear()
    ctx.warnings.clear()
    if identity.how == "ambiguous":
        res.notes.append(identity.detail)

    if not res.ranked:
        where = source or ", ".join(sources)
        verb = "installed" if installed_only else "found"
        res.error = f"'{term}' not {verb} in: {where}"
        res.code = EXIT_NOT_FOUND
        if refused:
            res.error += "\n  " + "\n  ".join(dict.fromkeys(refused))
            res.code = EXIT_REFUSED
        if identity.how == "ambiguous":
            res.error += f"\n  {identity.detail}"
        if res.suggestions:
            op = "remove" if installed_only else "install"
            res.error += "\n  Unverified suggestions (uni never installs these by itself):"
            for item in res.suggestions:
                res.error += f"\n    {item.cand.source} {item.cand.ref}: {item.why}\n      to accept: {item.command(op)}"
        return res

    if pin and not any(c.source == pin for c in res.ranked):
        res.notes.append(f"pin for '{term}' is '{pin}' but nothing matched there; using the next source")
    return res


def _suggest(res: Resolution, search_: _Search, sources: list[str], found: dict[str, _Found],
             installed_only: bool) -> None:
    """Guesses for every source ranked above the chosen one (all of them when none was chosen)."""
    best = res.best
    above = sources[:sources.index(best.source)] if best else sources
    seen = {(c.source, c.ref) for c in res.ranked}
    for sid in above:
        for item in search_.guesses(sid, found[sid]):
            key = (item.cand.source, item.cand.ref)
            if key in seen or len(res.suggestions) >= MAX_SUGGESTIONS:
                continue
            if installed_only and not search_.ctx.backends[sid].installed(item.cand.ref):
                continue
            seen.add(key)
            res.suggestions.append(item)
            res.passed_over = [(s, f"{why}; only an unverified guess ({item.cand.ref})"
                                if s == sid and "guess" not in why else why) for s, why in res.passed_over]


def search(term: str, ctx: Context, source: str | None = None) -> list[Candidate]:
    """Raw search across every available source, enabled or not.

    Enabled sources sort by priority; disabled ones come after, so they are
    visible without ever being chosen automatically.
    """
    from rapidfuzz import fuzz

    sources = [source] if source else [s for s in ctx.available_ids()
                                       if s not in detect.LANGUAGE_SOURCES or ctx.enabled(s)]
    found: list[Candidate] = []
    for sid in sources:
        try:
            found.extend(ctx.backends[sid].search(term))
        except BackendError as exc:
            ctx.warnings.append(str(exc))

    def key(c: Candidate):
        on = ctx.enabled(c.source)
        return (foreign_manager(c.source, ctx.native), c.source in detect.LANGUAGE_SOURCES, not on, ctx.priority(c.source), c.source != ctx.native,
                -fuzz.WRatio(term, c.ref), c.ref)

    return sorted(found, key=key)
