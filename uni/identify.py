"""Which program does a typed name mean?

The curated table (data/packages.toml, plus the user's own file) names programs and says what each
ecosystem calls them. A name is looked up in the namespace it was typed in first: `yq` typed for
apt or pacman is not the `yq` typed for brew.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from .names import NameSpec, ecosystem

CASELESS = frozenset({"winget", "msstore", "choco", "scoop"})


def match_key(eco: str, name: str) -> str:
    return name.casefold() if ecosystem(eco) in CASELESS else name


@dataclass(frozen=True)
class Identity:
    program: str | None  # key in the curated table, or None
    # namespace: the table knows this name in the namespace it was typed in
    # native: this system's own manager has a package of exactly this name
    # other: the table knows it as another ecosystem's name
    # key: it is uni's own name for the program
    # unknown / ambiguous / collision
    how: str
    detail: str = ""
    choices: tuple[str, ...] = ()  # the programs an ambiguous name could mean

    def describe(self, spec: NameSpec) -> str:
        if self.program is None:
            return self.detail or f"the package '{spec.name}' (not in uni's table)"
        return f"the program '{self.program}' ({self.detail})"


def table_ecos(ecos: frozenset[str], cask: bool | None) -> set[str]:
    wanted = set(ecos)
    if "brew" in wanted:
        wanted.add("cask")
        if cask is True:
            wanted.discard("brew")
        elif cask is False:
            wanted.discard("cask")
    return wanted


def identify(spec: NameSpec, db, native: str | None,
             native_has: Callable[[str], bool] = lambda name: False) -> Identity:
    """`native_has` asks the host's own manager whether it has a package of this exact name."""
    where = "/".join(sorted(spec.ecos)) or "no particular"
    ecos = table_ecos(spec.ecos, spec.cask)
    name = f"{spec.name}@{spec.version}" if spec.at else spec.name

    hits = db.find(ecos, name) or (db.find(ecos, spec.name) if spec.at else {})
    if len(hits) == 1:
        (program, eco), = hits.items()
        return Identity(program, "namespace", f"'{spec.name}' is its {eco} name")
    if hits:
        return _ambiguous(spec, hits)

    for eco in sorted(ecos):
        other = db.collisions.get(eco, {}).get(spec.name)
        if other:
            return Identity(None, "collision",
                            f"the {eco} package '{spec.name}', which is {other} and not the program "
                            "of that name elsewhere")

    family = ecosystem(native or "")
    if family in spec.ecos and not spec.spelled and native_has(spec.name):
        # uni's own name for a program for which the table says nothing in this namespace:
        # the table keeps naming it elsewhere, and the typed name stays good here.
        if spec.name in db.aliases and not any(db.names_in(spec.name, eco) for eco in ecos):
            return Identity(spec.name, "namespace", f"'{spec.name}' is uni's name for it, and {family} "
                                                    "has a package of that name")
        return Identity(None, "native", f"the {family} package '{spec.name}' (typed as a {where} name, "
                                        "and this system has a package of exactly that name)")

    everywhere = db.find(None, spec.name)
    if spec.cask is True:
        everywhere = db.find({"cask"}, spec.name) or everywhere
    if len(everywhere) == 1:
        (program, eco), = everywhere.items()
        return Identity(program, "other", f"'{spec.name}' is its {eco} name")
    if spec.name in everywhere:  # several programs, but one of them is called exactly this
        return _ambiguous(spec, everywhere)
    if everywhere:
        return _ambiguous(spec, everywhere)
    if spec.name in db.aliases:
        return Identity(spec.name, "key", f"'{spec.name}' is uni's name for it")
    return Identity(None, "unknown")


def _ambiguous(spec: NameSpec, hits: dict[str, str]) -> Identity:
    listed = ", ".join(f"{program} ({eco})" for program, eco in sorted(hits.items()))
    return Identity(None, "ambiguous", f"'{spec.name}' names different programs: {listed}",
                    tuple(sorted(hits)))
