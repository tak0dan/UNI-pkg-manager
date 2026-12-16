# Adaptation: checks, undo and the Microsoft Store

One execution core (UNI) with per-system backends. This page lists what the adaptation consists of.
Deliberately not built: capability scores, state machines, journals, ownership models, a new resolver.

## What already existed
Backends per package manager, the source hierarchy, `sources_setup` recipes, `bootstrap` recipes with
fallbacks, the `msstore` backend, the privileged helper.

## What was added
1. **Double check** (`uni/checked.py`). After a step the system is asked again (package registered,
   remote listed, service enabled and running, registry value, executable present). A failed check stops
   the run and names the step and what was expected. "complete" is printed only when every step was
   checked; otherwise "finished, but not verified: ..." or "partial: X skipped".
2. **Undo script**: `~/.local/state/uni/undo-<time>.sh` (`.ps1` on Windows). Written before each step from
   what was observed just before it, newest first. What existed before is left alone; what cannot be
   told or undone is a comment. The path is printed at the end. Run it by hand: `sh <path>`.
3. **Bounded fallback**: at most 4 attempts, a failed provider is not retried in the run, and nothing
   else is tried after a signature or checksum failure.
4. **Opt-in**: the certificate pinning bypass for the Microsoft Store needs a typed `yes`; `--yes`
   does not give it, and front ends that cannot ask skip it (run `uni enable msstore` in a terminal).
5. A step that failed and changed nothing keeps no live undo. A network outage never resets winget's
   sources, and `msstore` is enabled only when the Store then answers.
- `uni/msstore.py`: `detect_msstore()` returns ok / no-winget / app-missing / source-missing /
  agreements / pinning / network / error with the evidence line. It decides whether the `msstore`
  backend is available and is shown by `uni sources`, the sources menu and Sunshine Store.
- winget is also found through App Installer's folder when its alias is not on PATH.
- `bootstrap winget` first re-registers App Installer (`Add-AppxPackage -RegisterByFamilyName`).

## What is checked
pacman (also paru, yay, UNI's AUR builds), apt, dnf, zypper, xbps, flatpak (also in WSL), snap,
winget, choco, scoop, brew, npm, pnpm, pip environments, the Store helper, flatpak remotes, `systemctl
enable`, `reg add`, winget sources, and recipes that name what they install.

## What is left
- Nothing here has run on a real Windows system. winget exit codes and texts for agreements and network
  errors, `winget list` for Microsoft Store ids, and the `.ps1` undo script need a Windows 11 VM.
- Not verified (reported as such): upgrades, AppImage, nix, widget programs on Windows, raw commands.
- Undo does not remove dependencies a step pulled in, and reinstalls the current version, not the old one.
- Pinned versions are checked for presence only.
- Sunshine Store checks steps with UNI 0.8.9 or newer; with 0.8.8 it behaves as before.
