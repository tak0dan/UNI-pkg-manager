## Release status checked 2026-12-16
- [x] UNI 0.8.8 is published as GitHub release `v0.8.8`.
- [x] AUR `uni-pkg-git` is current at `0.8.8.r79.gc38a50e`.
- [x] Sunshine repository release `repo-2026d` contains `uni-pkg-git` 0.8.8 and the matching Store package.
- [x] The 0.8.8 release notes and README document the terminal-store aliases and AUR review behavior.
- [ ] Run the Windows installer and Microsoft Store backend in a real Windows 11 VM. Fakeworld/headless coverage does not verify winget source agreements, app registration, or real Store install/remove behavior.

## Owner request 2026-12-11: adaptation engine and Microsoft Store detection (do in this order)
Context: Sunshine Store runs on almost all Linux distributions, Windows and macOS with ONE execution core (UNI) and per-system adaptation. UNI already has backends, a hierarchy, bootstrap recipes (`sources_setup`, `bootstrap`) and an msstore backend. First read what exists, then close the gaps below; do not rewrite what works.

### A. Microsoft Store is not detected on Windows (reproduce first, in the Windows 11 VM)
Findings from reading the code: `MsStoreBackend` inherits `Backend.available()`, which is only "platform is win32 and `winget` is on PATH"; it never checks that winget's `msstore` source works, and `msstore_problem()` is only called from the setup recipe, not from detection. Possible causes to test, in this order:
1. `winget` not on PATH of the process that runs UNI (App Execution Alias lives in `%LOCALAPPDATA%\Microsoft\WindowsApps`; not present when elevated/service/other user): fall back to `Get-AppxPackage Microsoft.DesktopAppInstaller` and its `InstallLocation\winget.exe`.
2. Source missing or unaccepted agreements: `winget source list` must contain `msstore`; every winget call needs `--accept-source-agreements --disable-interactivity`; `winget source update` first.
3. Certificate pinning / network inspection (error 0x8a15005e): report clearly; the existing recipe turns on a registry policy that bypasses certificate pinning. Make that step OPT-IN with an explicit warning and a clear undo, never automatic.
4. Store app itself: `Get-AppxPackage -Name Microsoft.WindowsStore` (current user) and `-AllUsers` (needs elevation); services AppXSvc, ClipSVC, InstallService are trigger-started, do not require them to be running.
Implement: a probe `detect_msstore()` returning a structured status (no-winget / app-missing / source-missing / agreements / pinning / network / ok, with the evidence line), used by detection (`available()` for msstore = ok), by the GUI/TUI/CLI "sources" page (show WHY it is unavailable and the fix), and by setup. Tests with a fake `winget`/PowerShell (fakeworld). Then verify in the VM: search, install, list, uninstall of one small Store app, via UNI and via the Sunshine Store window. Report the real outputs.

### B. Keep it lean (owner decision 2026-12-11: "just doublecheck every step and write dynamically an undo script, but not more")
Do NOT build capability scores, state machines, journals/databases, ownership models or a rewritten resolver. The whole adaptation mechanism is these four things on top of what UNI already has:
1. **Double-check every step.** After each step (install, bootstrap, source setup, config change) re-query the real system and compare with what the step was meant to do (package registered, version, executable present, source listed, service state). Do not trust the exit code alone. A failed check stops the run with a clear message saying which step and what was expected; "complete" is only reported when every step's check passed, and a skipped required part is reported as "partial: X skipped".
2. **Write the undo script while running.** Each step that changes the system appends its own inverse (remove the package it installed, restore the file or registry value it changed from the value it read just before, remove the source it added, disable the service it enabled) to an undo script in the user's state directory (`undo-<timestamp>.sh` / `.ps1`), written BEFORE the step runs, from the values actually observed (never a fixed template). Print its path at the end. Steps that cannot be undone are marked in the script as comments saying so. The undo script must not remove anything that existed before the run (check first, e.g. only remove what this run installed).
3. **Bounded fallback.** Existing hierarchy; a provider that failed in this run is not tried again; fixed max depth; never fall back after an integrity/signature failure.
4. **Opt-in for anything security-weakening.** The registry policy that bypasses Microsoft Store certificate pinning is shown with a warning and applied only on an explicit yes, and its undo is in the undo script.
Tests: a fake world where a step "succeeds" but the double-check fails (run stops, undo script exists and, executed in the fake world, restores the starting state); undo script content derived from observed values; optional vs required skip wording.
Bootstrap detail kept from the discussion: on Arch build yay/paru as an unprivileged user with makepkg and install the resulting package with pacman (never copy a binary to /usr/bin), then verify; on Windows repair App Installer via the supported route (Add-AppxPackage -RegisterByFamilyName) before trying another provider; npm/pnpm global vs project and pip only into a chosen virtual environment (never the system interpreter) stay as they are; structured argv only, no shell strings.

When done: tick items here, write `docs/ADAPTATION.md` (what exists, what was added, what is left), commit and push as tak0dan, and report what could not be verified. The owner has authorized the 0.8.8 AUR publication recorded above.

### Status 2026-12-16 (branch work/132-store-uni, not pushed or released)
- [x] A: `detect_msstore()`, detection, sources pages (`uni sources`, menu, Sunshine Store), setup; tests with fake winget/PowerShell.
- [ ] A: verify in a Windows 11 VM (search, install, list, uninstall of a small Store app via UNI and the Store).
- [x] B: double check, undo script, bounded fallback, opt-in; fake-world tests. See `docs/ADAPTATION.md`.
- [ ] B: run the Windows paths (`.ps1` undo, App Installer registration, registry check) on real Windows.
