"""Write uni/data/packages.toml from the draft table, minus whatever failed verification.

usage: python3 make_table.py META.json OUT.toml
A name is shipped only if it was seen in real metadata (see PRUNE rules at the end).
"""
import json, sys
sys.path.append(__file__.rsplit("/", 1)[0])
from draft_table import rows

# Corrections are made in draft_table.py itself; FIX stays for one-off overrides.
FIX: dict = {}
# Checked against the Microsoft Store catalogue that winget's msstore source reads: id, publisher, homepage.
MSSTORE = {"spotify": "9NCBCSZSJRSB", "telegram": "9NZTWSQNTD0S", "vlc": "XPDM1ZW6815MQM",
           "discord": "XPDC2RH70K22MN", "slack": "9WZDNCRDK3WP", "vscode": "XP9KHM4BK9FZ7Q",
           "firefox": "9NZVDKPMR9RD", "zoom": "XP99J3KP4XZ4VV"}
# AppImageHub entries whose GitHub project is the program's own. (The same feed's "Firefox", "Discord",
# "VLC" and "element" are third-party repackagings and are deliberately not listed.)
APPIMAGE = {"obsidian": "Obsidian", "audacity": "Audacity", "keepassxc": "KeePassXC", "neovim": "neovim",
            "bitwarden": "Bitwarden"}
VARIANTS = {
    "firefox": {"apt": ["firefox-esr"], "flatpak": [], "choco": ["firefoxesr"], "scoop": ["firefox-esr"],
                "cask": ["firefox@esr"], "nix": ["firefox-esr"], "winget": ["Mozilla.Firefox.ESR"]},
    "discord": {"aur": ["discord-canary", "discord-ptb"], "winget": ["Discord.Discord.Canary"],
                "cask": ["discord@canary"]},
    "neovim": {"aur": ["neovim-git"]},
    "libreoffice": {"pacman": ["libreoffice-still"], "choco": ["libreoffice-still"]},
    "vscode": {"choco": ["vscode-insiders"], "scoop": ["vscode-insiders"],
               "winget": ["Microsoft.VisualStudioCode.Insiders"], "cask": ["visual-studio-code@insiders"]},
    "nodejs": {"pacman": ["nodejs-lts-krypton", "nodejs-lts-jod"], "choco": ["nodejs-lts"],
               "scoop": ["nodejs-lts"], "winget": ["OpenJS.NodeJS.LTS"]},
    "thunderbird": {"apt": [], "flatpak": ["org.mozilla.thunderbird_esr"]},
    "wireshark": {"pacman": ["wireshark-cli"], "apt": ["tshark"]},
    "mpv": {"aur": ["mpv-git"], "scoop": ["mpv-git"]},
}
SPELLINGS = {
    "vscode": {"choco": ["vscode.install"]}, "git": {"choco": ["git.install"]},
    "vlc": {"choco": ["vlc.install"]}, "7zip": {"choco": ["7zip.install"]},
    "nodejs": {"choco": ["nodejs.install"]}, "neovim": {"choco": ["neovim.install"]},
}
# Same spelling, another program (each entry was read in that repository's own metadata).
COLLISIONS = {"apt": {"delta": "a heuristic minimizer of interesting files (not git-delta)",
                      "slack": "a configuration management program for lazy admins (not the Slack client)"}}
CURATED_ONLY = ["code-oss"]  # Repology files Code - OSS with Microsoft's build; they are not interchangeable
ORDER = "pacman aur apt dnf zypper flatpak snap nix brew cask winget msstore scoop choco appimage".split()


def table(meta, drop):
    out = {}
    for key, _, row, _ in rows():
        entry = dict(row)
        for (k, eco), value in FIX.items():
            if k == key:
                entry.pop(eco, None) if value is None else entry.__setitem__(eco, value)
        if key in MSSTORE:
            entry["msstore"] = MSSTORE[key]
        if key in APPIMAGE:
            entry["appimage"] = APPIMAGE[key]
        out[key] = {eco: entry[eco] for eco in ORDER if eco in entry and (key, eco) not in drop}
    return out


def q(s):
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def key(s):
    return s if all(c.isalnum() or c in "-_" for c in s) else q(s)


def section(name, data):
    lines = []
    for program, per in data.items():
        per = {e: v for e, v in per.items() if v}
        if not per:
            continue
        lines.append(f"[{name}.{key(program)}]")
        for eco in sorted(per, key=ORDER.index):
            value = per[eco] if isinstance(per[eco], list) else [per[eco]]
            lines.append(f"{eco} = [{', '.join(map(q, value))}]")
        lines.append("")
    return lines


HEADER = """# uni's curated table: what each ecosystem calls a program.
#
# An entry is evidence: uni installs the listed name automatically. So a name goes in only after it was
# read in that repository's real metadata and its homepage was seen to be the program's own.
# Keys are ecosystems (`cask` is Homebrew's cask namespace, `brew` its formulae). Users can add or
# override entries in ~/.config/uni/packages.toml, in the same format.
#
# [variants.*]    other packages of the same program (esr, canary, git): offered, never substituted
# [spellings.*]   further names that identify the program but are not installed under it
# [collisions.*]  in this ecosystem the name is a *different* program: never carry it elsewhere
# curated_only    programs whose gaps Repology must not fill
#
# [relations] describes renames and forks:
#   kind = "renamed"  same project, new name   -> resolved automatically
#   kind = "fork"     different project         -> the user must confirm
"""

if __name__ == "__main__":
    meta = json.load(open(sys.argv[1])) if sys.argv[1] != "-" else {}
    drop = set()
    for path in sys.argv[3:]:
        drop |= {tuple(x) for x in json.load(open(path))}
    lines = [HEADER, f"curated_only = [{', '.join(map(q, CURATED_ONLY))}]", ""]
    lines += section("packages", table(meta, drop))
    lines += section("variants", VARIANTS)
    lines += section("spellings", SPELLINGS)
    for eco, entries in COLLISIONS.items():
        lines.append(f"[collisions.{eco}]")
        lines += [f"{key(n)} = {q(d)}" for n, d in entries.items()]
        lines.append("")
    lines += ["[relations.swww]", 'to = "awww"', 'kind = "fork"']
    open(sys.argv[2], "w").write("\n".join(lines) + "\n")
