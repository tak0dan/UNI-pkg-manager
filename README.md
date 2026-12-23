[English](README.md) | [Українська](README.uk.md) | [Español](README.es.md) | [Français](README.fr.md)

# uni

A unified wrapper around native package managers and extra sources.

## New in 0.8.8
- Running `uni` or its `sunstore` alias without arguments opens the terminal store directly. `uni cli`, `uni tui`, `sunstore cli`, and `sunstore tui` do the same.
- AUR installs and upgrades skip the PKGBUILD review pager in the Store flow. The `paru` and `yay` command options remain available when running UNI directly.
- AUR package install commands, including Store updates, use the same review behavior.
- UNI builds AUR recipes itself (reviewed bytes straight to `makepkg`), so the paru/yay hooks of suspcheck never see them. When `suspcheck` is installed UNI runs it twice: the scan result is part of the review text (maintainer alerts first), and the same gate paru and yay get runs before `makepkg`: block stops the build, ask uses the terminal (nobody to ask in the Store window means the build is not made), and a sanctions-list hit needs the sudo password.

```
uni install discord           # resolves to the right package on this distro
uni search swww               # one table across every enabled source
uni --as apt install discord  # apt syntax, resolved through your hierarchy
uni --as flatpak install com.discordapp.Discord --dry-run
```

Run `uni` or its alias `sunstore` with no arguments to open the terminal store directly. You can
also use `uni cli`, `uni tui`, `sunstore cli`, or `sunstore tui`.

Design notes: [UNI_DESIGN.md](UNI_DESIGN.md).

## UNI is the engine

Everything an app store does lives here, in `uni.engine`, with no window needed:

| | |
|---|---|
| Catalogue and search | an instant local index for system repositories; live npm/pnpm Registry search and exact-name PyPI metadata lookup; AUR, Flathub, AppImage; on Windows, winget's index (Microsoft Store searched live) |
| Categories | 12 categories, 69 subcategories, from the freedesktop.org menu specification |
| Add-ons | themes, icons, cursors, wallpapers, widgets and more from the KDE Store, unpacked safely |
| Widgets | list, turn on and off: KDE Plasma, Xfce panel plugins, GNOME extensions, Windows widget programs, Conky and Windfall |
| Profiles and settings | save, export and import your settings, themes and app list |
| Planning | the fewest commands for a queue; one privileged helper call for what needs root |
| Windows programs on Linux | every Wine and Proton build found (system, Steam, Lutris, Bottles, Heroic) and existing prefixes |
| System detection | the base and the managers present, again after every installation and update |
| Store updates | asks the AUR on Arch bases, the newest release tag elsewhere |
| Command line | `uni`, `sunstore`, `uni cli ...`, `uni-cli ...` |

UNI is the engine: a library and a command line. [Sunshine Store](https://github.com/tak0dan/sunshine-store)
is the graphical front end and unified app-management interface used across SunshineOS's selectable Suns. UNI also works independently on supported Linux distributions and Windows.

Every step that changes the system is checked against the system afterwards, and its inverse is written
to an undo script first; the path is printed at the end. `uni sources` says which sources work here and
why one does not. Details: [docs/ADAPTATION.md](docs/ADAPTATION.md).

```
uni                                    # open the terminal store
sunstore                               # the exact same command through its alias
uni cli                                # open the terminal store directly
sunstore cli                           # the same direct launch through the alias
uni cli install htop                   # the same as: uni install htop   (also: uni-cli)
uni store                              # Sunshine Store in the terminal, when it is installed
uni catalog refresh | status | search krita
uni widgets                            # this desktop's widgets
uni widgets enable org.kde.plasma.systemmonitor.cpu
uni addons kinds | browse icons --search papirus | install icons 1166289 | remove 1166289
uni news
uni profile save Laptop | export Laptop laptop.json | import laptop.json
```

On Arch the package also installs the helper (`/usr/lib/uni/sunstore-helper`, with a polkit rule that
remembers your approval for a few minutes and accepts only plain package operations) and an optional
catalogue refresh timer: `systemctl --user enable --now uni-catalog.timer`.

## Install

**Windows 10 / 11**: one line in PowerShell. It installs Python if needed, adds the `uni` and
`sunstore` commands, and ranks **winget** first.

```powershell
irm https://raw.githubusercontent.com/tak0dan/UNI-pkg-manager/main/install.ps1 | iex
```

**Arch Linux** (and derivatives such as Garuda, EndeavourOS, Manjaro): one line, builds and installs a pacman package.

```sh
git clone https://github.com/tak0dan/UNI-pkg-manager && cd UNI-pkg-manager && makepkg -si
```

**Debian, Ubuntu, Fedora, openSUSE and their derivatives**:

```sh
curl -fsSL https://raw.githubusercontent.com/tak0dan/UNI-pkg-manager/main/install.sh | sh
```

It installs UNI into its own environment under `~/.local/share/uni`, installs only the system packages
that are missing, and adds the small root helper for your base. Run the same line again to update.
Set `UNI_YES=1` for an unattended installation. Needs Python 3.11 or newer.

Which sources you get depends on the system's base and on the managers it really has: the native one
(pacman with the AUR, apt, dnf, zypper, xbps, or `pkg` in Termux, which offers nothing else), plus Flatpak and Snap when
installed, AppImage and Wine. The system's own manager always comes first; another distribution's manager that happens to
be installed comes last and never runs without a confirmation of its own (`uni update` leaves it alone).
A `pacman` command on a Debian system (the game) is not mistaken for a package manager.

When installed, `npm`, `pnpm`, and `pip` are additional sources on Windows, Linux, and macOS. npm and pnpm use
dedicated per-user prefixes under the UNI data directory; pip creates one virtual environment per package there,
so it never writes to the system Python or bypasses PEP 668. npm and pnpm search the npm Registry. PyPI does not
provide a supported general search API, so pip lookup is exact project-name metadata only. On macOS, Homebrew
formulae and casks use UNI's existing Brew backend; the language package sources still invoke their native CLIs.

Check it works:

```sh
uni detect
```

Uninstall: `sudo pacman -R uni-pkg-git` on Arch. On other distributions: `rm -rf ~/.local/share/uni
~/.local/bin/uni ~/.local/bin/sunstore` and `sudo rm /usr/lib/uni/sunstore-helper
/usr/share/polkit-1/actions/io.github.tak0dan.uni.packages.policy`.

`uni` and `sunstore` are the same program; use whichever name you like.

## Maintenance: options, update, queue, migration

```
sunstore options                 # full-screen menu (nmtui style): sources, priority, update, queue, migration
uni scan [--write]               # detect package managers; on Windows --write ranks winget first
uni enable flatpak               # install and switch on a source (also snap, aur, nix, ...)
uni disable snap
uni update                       # update every package manager on the machine
uni update flatpak winget        # or only some
uni queue add install htop vlc   # collect changes ...
uni queue add remove nano
uni queue run                    # ... and run them as few commands as possible
uni migrate --dry-run            # Windows: show which programs a package manager can take over
uni migrate                      # reinstall the exact matches (asks first; nothing is uninstalled)
uni migrate --export plan.json   # save the plan, then on another PC: uni migrate --import plan.json
```

Every command that changes the system is shown first. `--dry-run` only prints.

**Flatpak and Snap on Windows** are Linux technologies, so uni runs them inside WSL. Install
WSL first (`wsl --install -d Ubuntu`, then restart), then `uni enable flatpak`. Graphical apps
open through WSLg.

**Migration** matches programs by exact winget name. Anything uncertain (including Chocolatey or
Scoop matches) is listed for you to decide;
drivers and runtimes are never touched. Reinstalling runs the program's installer over the
existing copy: close the program first and back up anything you cannot lose.

## Status

Implemented:

- Backends: pacman, AUR (via paru/yay), apt, dnf, zypper, xbps, Termux pkg, flatpak, snap, nix, AppImage, winget,
  the Microsoft Store (winget's msstore source; ranked after winget and before Flatpak),
  Chocolatey, Scoop.
- uni's own syntax: `install`, `remove`, `search`, `detect`, `log`. Foreign syntaxes: apt,
  dnf, pacman, zypper, flatpak. Unified ops translate; anything else passes straight through.
- Name resolution: bundled and user alias tables, then Repology (cached), then the literal name.
  Every name is verified live against each source.
- Source hierarchy: priorities, per-term pins, `--from SOURCE` or `--<source>` (exclusive, no fallback).
- Sources that are off (AUR, snap by default) are never chosen automatically, but matches are
  shown as hints and in `search`.
- Renames vs forks: `renamed` resolves automatically; `fork` asks first (`--accept-replacement`).
- Safety: refuses `pacman -Sy <pkg>`; optional snapper pre/post snapshots around each transaction.
- Interface: plain questions for install and remove (pick on ties, plan review, sudo once, live output).
- Logs: every native query, every resolution and every transaction; each transaction keeps its
  full output in a file.

Not implemented yet: Pacstall, COPR, OBS, PPA/extrepo sources; the pkgmap data source;
fleet dispatch.

## Usage

```
uni install <name>...   [--from SOURCE | --<source>] [--dry-run] [--yes] [--accept-replacement]
uni remove  <name>...   [--from SOURCE | --<source>] [--dry-run] [--yes]
uni search  <term>...   [--from SOURCE | --<source>] [--json]
uni detect              [--json]
uni log                 [-n COUNT]
```

- Syntax: `uni -S steam` and `uni apt install steam` pick the syntax from the first word.
  `--as SYNTAX` forces one; a symlink named `uni-<syntax>` does the same.
- Sources: `--flatpak`, `--aur`, `--snap`, `--pacman`, `--apt`, `--dnf`, `--zypper`, `--xbps`, `--pkg`, `--native`
  are shorthand for `--from <source>`. `--from` is exclusive: nothing falls back.
- `--with <source>` (or `--with=<source>`) is the same as `--from`, and reads well after a
  native command: `uni -S steam --with flatpak` installs Steam from Flatpak.
- Install and remove open the interface in a terminal. Enter confirms, Esc cancels, `q` closes
  when the run has finished. Native commands run non-interactively after you confirm, except
  the AUR helper, which runs in the terminal so you can review PKGBUILDs. sudo asks for the
  password once, before the run starts.
- Install no longer passes `--needed`, so an explicit install reinstalls.
- `--yes`, pipes, and `--dry-run` skip the interface and use plain output. Native managers
  then ask their own questions.
- `--dry-run` prints the native commands without running them.
- `--json` works with `search`, `detect`, and `install/remove --dry-run`.
- `-v` prints each native query to stderr as it runs.

Logs: `~/.local/state/uni/uni.log` (summary, one JSON object per line) and
`~/.local/state/uni/transactions/<time>-<op>.log` (commands plus full output). `uni log` prints
the summary.

Exit codes: `0` ok, `1` error or cancelled, `2` ambiguous (non-interactive tie), `3` not found,
`4` refused (fork not confirmed, unsafe command).

## Configuration

`~/.config/uni/config.toml` (or `$UNI_CONFIG`, or `--config PATH`). Defaults are shown.

```toml
[sources]
native  = { enabled = true,  priority = 1 }
flatpak = { enabled = true,  priority = 2 }
snap    = { enabled = false, priority = 3 }
aur     = { enabled = false, priority = 4, helper = "paru" }

[pins]
discord = "flatpak"

[syntax]
mode   = "translate"           # or "route"
route  = []                    # e.g. ["flatpak"]: flatpak commands go to flatpak only
notice = true                  # show "Understood as: ..." for translated commands

[safety]
snapper = true                 # used only when the snapper binary exists

[resolver]
repology   = true
cache_hours = 24

[general]
sudo = "sudo"
log  = true                    # transaction log: ~/.local/state/uni/uni.log
```

Lower priority number = preferred. Equal priority across candidates is a tie: uni asks
(interactively) or fails with exit code 2.

### Names and renames

Name mappings live in `~/.config/uni/packages.toml` and override the bundled table:

```toml
[packages.discord]
pacman  = ["discord"]
aur     = ["discord-git"]
dnf     = ["discord"]
flatpak = ["com.discordapp.Discord"]

[relations.swww]
to   = "awww"
kind = "fork"   # or "renamed"
```

## Modes

- **Translate** (default): any syntax becomes an intent and goes through the hierarchy.
  `flatpak install discord` on Arch installs the pacman package, and prints the notice.
- **Route**: a syntax in `route = [...]` only searches its own source, still with uni's
  resolver. `uni --as flatpak install x` in route mode only looks at flatpak.

## License

GPL-3.0-or-later. See [LICENSE](LICENSE).

## Development

```
python3 -m unittest discover -s tests -t . -v
```

Tests cover the frontends, resolver ranking and ties, the safety guard, backend parsers
(with fixtures), the Repology cache, config validation, the live pacman queries, and the
interactive questions. apt, dnf, zypper, and snap parsers are tested against fixtures only: those
managers are not installed on the development machine. CI runs the Windows installer, winget
search, a queued winget install and the migration scan on a Windows runner. Flatpak and Snap
through WSL have unit tests only.
