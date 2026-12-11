## Open as of 2026-12-11 (from the ISO 1.15 test run; verify each item before changing anything)
- [ ] UNI 0.8.4 was released from the laptop; check that the AUR package, the GitHub tag and packaging/ agree, and that the Sunshine repo copy (uni-pkg-git) follows it. GitHub and Sunshine packaging agree; the AUR/`uni-pkg-git` half remains outside the two-repository scope.
- [x] suspcheck gate before makepkg is in (841976b): add tests for block, ask, override, offline, and for yay/paru not installed.
- [x] install.ps1 untested on Windows.
- [x] UNI 0.8.4 release metadata matches the Sunshine Store packaging and GitHub release.

## Owner request 2026-12-11: adaptation engine and Microsoft Store detection (do in this order)
Context: Sunshine Store runs on almost all Linux distributions, Windows and macOS with ONE execution core (UNI) and per-system adaptation. UNI already has backends, a hierarchy, bootstrap recipes (`sources_setup`, `bootstrap`) and an msstore backend. First read what exists, then close the gaps below; do not rewrite what works.

### A. Microsoft Store is not detected on Windows (reproduce first, in the Windows 11 VM)
Findings from reading the code: `MsStoreBackend` inherits `Backend.available()`, which is only "platform is win32 and `winget` is on PATH"; it never checks that winget's `msstore` source works, and `msstore_problem()` is only called from the setup recipe, not from detection. Possible causes to test, in this order:
1. `winget` not on PATH of the process that runs UNI (App Execution Alias lives in `%LOCALAPPDATA%\Microsoft\WindowsApps`; not present when elevated/service/other user): fall back to `Get-AppxPackage Microsoft.DesktopAppInstaller` and its `InstallLocation\winget.exe`.
2. Source missing or unaccepted agreements: `winget source list` must contain `msstore`; every winget call needs `--accept-source-agreements --disable-interactivity`; `winget source update` first.
3. Certificate pinning / network inspection (error 0x8a15005e): report clearly; the existing recipe turns on a registry policy that bypasses certificate pinning. Make that step OPT-IN with an explicit warning and a clear undo, never automatic.
4. Store app itself: `Get-AppxPackage -Name Microsoft.WindowsStore` (current user) and `-AllUsers` (needs elevation); services AppXSvc, ClipSVC, InstallService are trigger-started, do not require them to be running.
Implement: a probe `detect_msstore()` returning a structured status (no-winget / app-missing / source-missing / agreements / pinning / network / ok, with the evidence line), used by detection (`available()` for msstore = ok), by the GUI/TUI/CLI "sources" page (show WHY it is unavailable and the fix), and by setup. Tests with a fake `winget`/PowerShell (fakeworld). Then verify in the VM: search, install, list, uninstall of one small Store app, via UNI and via the Sunshine Store window. Report the real outputs.

### B. Capability confidence levels (small, high value)
Per provider report: 0 unknown, 1 detected, 2 executable runs, 3 basic operation works (e.g. `winget --version`, `pacman -V`), 4 source reachable (search of a known id), 5 install+verify proven. A binary on PATH is level 2, not "usable". Use it for detection, ordering and the sources page.

### C. Installation contract (never report stronger success than the evidence)
After install, re-query the system (not just the exit code): package registered, version matches, mandatory dependencies present, executable/entry present. Result states: complete, partial (say exactly what was skipped), failed, rolled back, needs-recovery. Required / recommended / optional dependency policies: an optional skip is recorded and shown, a required skip is never "complete". Add tests for "main package installed but a required source was skipped".

### D. Failure classification and bounded fallback
Classify failures (provider missing/broken, source unavailable, package not found, dependency unresolved, permission, network, integrity, disk space, verification, ownership conflict, interrupted). Each gets a recovery policy; NEVER fall back after an integrity/signature failure; fallback chain is per package kind (a system library must not fall back to a second copy via Flatpak); max retries, max fallback depth, a provider that failed in this run is excluded until a repair changed its state, cycle detection (bootstrap A needs B needs A). After a bootstrap re-plan (capabilities changed), do not continue the old plan.

### E. Bootstrap and handoff
Model: bootstrap provider (what installed it) vs lifecycle provider (what manages it afterwards), states bootstrapped / operational / handoff-complete. Arch: install prerequisites with pacman, build yay/paru as an unprivileged user with makepkg, install the resulting PACKAGE with pacman (never copy a binary into /usr/bin), verify, then let the AUR helper manage itself. Windows: winget missing -> repair App Installer via the supported route first (Add-AppxPackage -RegisterByFamilyName as the updater already does), chocolatey/scoop are alternatives for other packages, do not assume they can install or repair winget. A helper that helped install a provider does not become its owner.

### F. Ownership, scope, journal
Never take over an installation that belongs to another manager (record it, delegate update/removal). Language ecosystems are scope-aware: npm/pnpm global vs project, pip only into a chosen virtual environment (never the system interpreter; respect externally-managed-environment), cargo, nuget later. Journal every step before running it (SQLite or JSON lines) so an interrupted run is reconciled against the real system state next time, not repeated blindly. Never run shell strings; structured argv only; AUR/PKGBUILD content is untrusted build input (UNI's suspcheck gate is the first guard).

When done: tick items here, write `docs/ADAPTATION.md` (what exists, what was added, what is left), commit and push as tak0dan (no AI attribution, no AUR push without the owner), and report what you could not verify.
