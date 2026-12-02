"""Corpus check: real read-only metadata -> the real resolver. Zero wrong matches allowed.

usage: python3 corpus.py REPO_DIR META_JSON CTR_DIR
The fake world answers `query` from the REAL metadata of each ecosystem (names that really exist there).
A match is wrong if the chosen package's own homepage (from that metadata) is not one of the program's
homes. The homes come from draft_table (upstream), not from the shipped table that the resolver uses.
"""
import json, os, sys
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, sys.argv[1], os.path.join(sys.argv[1], "tests")]
from draft_table import rows
from loadmeta import load_apt, load_dnf, load_zypper, homepage_matches
from fakeworld import world, run
from uni.model import Candidate
from uni import resolver

meta = json.load(open(sys.argv[2]))
ctr = sys.argv[3]
real = {k: {n: v for n, v in d.items() if v} for k, d in meta.items() if k not in ("cask",)}
real["cask"] = meta.get("cask", {})
for eco, fn, loader in (("apt", "apt_debian_trixie.txt", load_apt), ("dnf", "dnf.txt", load_dnf),
                        ("zypper", "zypper.txt", load_zypper)):
    d = loader(os.path.join(ctr, fn))
    if d:
        real[eco] = {n: v for n, v in d.items() if v}
ubuntu = {n: v for n, v in load_apt(os.path.join(ctr, "apt_ubuntu_24_04.txt")).items() if v}

SYNTAX = {"pacman": "pacman -S", "aur": "pacman -S", "apt": "apt install", "dnf": "dnf install",
          "zypper": "zypper install", "flatpak": "flatpak install", "winget": "winget install",
          "scoop": "scoop install", "choco": "choco install", "brew": "brew install", "nix": "uni install"}
SYSTEM = ("pacman", "apt", "dnf", "zypper")
TARGETS = ("pacman", "apt", "dnf", "zypper", "flatpak", "winget", "scoop", "choco", "brew", "nix", "aur")
db = resolver.PackageDB.load([resolver.DATA_PACKAGES])


# Upstream's own project pages that differ from the main domain (each seen in the metadata above, checked by hand).
EXTRA_HOMES = {"git": ["gitforwindows.org", "git-for-windows.github.io"], "fzf": ["junegunn.github.io"],
               "git-delta": ["dandavison.github.io", "crates.io/crates"], "delta": ["dandavison.github.io"], "rustup": ["rust-lang.github.io"],
               "ffmpeg": ["gyan.dev"], "syncthing": ["github.com/syncthing"], "mpv": ["mpv-player-windows"],
               "wget": ["eternallybored.org"], "bitwarden": ["github.com/bitwarden"], "element": ["riot.im"],
               "tmux": ["tmux.github.io"], "yq-python": ["kislyuk.github.io"], "firefox": ["mozilla.com"], "libreoffice": ["documentfoundation.org"],
               "telegram": ["github.com/telegramdesktop"], "zsh": ["zsh.sourceforge.net"],
               "ripgrep": ["crates.io/crates"], "bat": ["crates.io/crates"], "alacritty": ["crates.io/crates"],
               "fd": ["crates.io/crates"]}
# Accepted by hand: Fedora's wget2-wget is GNU Wget2 (the successor that provides `wget`); openSUSE's nodejs-default
# is the meta package that depends on the current nodejs and carries the packaging repository as homepage.
HAND_OK = {("wget", "dnf", "wget2-wget"), ("nodejs", "zypper", "nodejs-default")}


def pkgs_for(target):
    out = {}
    for eco, names in real.items():
        if eco == "cask":
            continue
        out[eco] = [Candidate(eco, n, v.get("version", "1"), remote="flathub" if eco == "flatpak" else None)
                    for n, v in names.items()]
    out["brew"] = out.get("brew", []) + [Candidate("brew", n, v.get("version", "1"), remote="cask")
                                          for n, v in real.get("cask", {}).items()]
    return out


def real_home(source, ref):
    eco = "cask" if source == "brew" and ref in real.get("cask", {}) and ref not in real.get("brew", {}) else source
    return (real.get(eco, {}).get(ref) or {}).get("url", "")


stats = {"programs": set(), "runs": 0, "installed": 0, "refused": 0, "wrong": [], "unverifiable": 0, "no_meta": 0}
for key, homes, row, _ in rows():
    homes = homes + EXTRA_HOMES.get(key, [])
    for source, typed in row.items():
        if source in ("cask",) or source not in SYNTAX or typed not in real.get(source, {}):
            continue
        for target in TARGETS:
            tname = row.get(target)
            if target == source or not tname or tname not in real.get(target, {}):
                continue
            native = target if target in SYSTEM else "pacman"
            order = [target] if target == native else [target, native]
            ctx = world(native, order, pkgs_for(target))
            line = f"{SYNTAX[source]} {typed}"
            try:
                _, draft, plan = run(ctx, line)
            except Exception as e:  # a crash is a failure too
                stats["wrong"].append((line, target, f"CRASH {e!r}")); continue
            stats["runs"] += 1
            if plan is None:
                stats["refused"] += 1  # refusing is safe; counted, listed below
                stats.setdefault("refused_list", []).append((line, target))
                continue
            for _, c in plan.items:
                stats["programs"].add(key)
                if c.source != target and c.source != native:
                    stats["wrong"].append((line, target, f"went to {c.source} {c.ref}")); continue
                home = real_home(c.source, c.ref)
                if (key, c.source, c.ref) in HAND_OK:
                    stats["installed"] += 1
                elif not home:
                    stats["unverifiable"] += 1
                elif not homepage_matches(home, homes):
                    stats["wrong"].append((line, target, f"{c.source} {c.ref} homepage {home}"))
                elif c.source == target and c.ref != tname and c.ref not in (db.variants.get(key, {}).get(target, [])):
                    stats["wrong"].append((line, target, f"expected {tname}, got {c.ref}"))
                else:
                    stats["installed"] += 1

# decoys: a look-alike never becomes the program
decoys = bad = 0
for key, homes, row, _ in rows():
    for source, typed in row.items():
        if source not in SYNTAX or source in ("cask",):
            continue
        for fake in (f"org.evil.{key}", f"{typed}-evil", f"{typed}x", f"x{typed}", typed.upper() + "1"):
            if fake in real.get(source, {}) or fake == typed:
                continue
            ctx = world("pacman", ["flatpak", "pacman"], {"flatpak": [Candidate("flatpak", fake, "1", remote="flathub")],
                                                            "pacman": [Candidate("pacman", key, "1")]})
            try:
                _, draft, plan = run(ctx, f"{SYNTAX[source]} {fake}")
            except Exception as e:
                bad += 1; stats["wrong"].append((fake, "decoy", f"CRASH {e!r}")); continue
            decoys += 1
            if plan is not None and any(c.ref == key and c.source == "pacman" for _, c in plan.items) and fake != typed:
                bad += 1; stats["wrong"].append((f"{SYNTAX[source]} {fake}", "decoy", "became " + key))
print(json.dumps({k: (len(v) if isinstance(v, (set, list)) else v) for k, v in stats.items() if k != "refused_list"}, indent=1))
print("decoys", decoys, "bad", bad)
for w in stats["wrong"]:
    print("WRONG", *w)
for r in stats.get("refused_list", [])[:40]:
    print("refused", *r)
sys.exit(1 if stats["wrong"] else 0)
