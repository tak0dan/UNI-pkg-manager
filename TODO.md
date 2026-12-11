## Open as of 2026-12-11 (from the ISO 1.15 test run; verify each item before changing anything)
- [ ] UNI 0.8.4 was released from the laptop; check that the AUR package, the GitHub tag and packaging/ agree, and that the Sunshine repo copy (uni-pkg-git) follows it. GitHub and Sunshine packaging agree; the AUR/`uni-pkg-git` half remains outside the two-repository scope.
- [x] suspcheck gate before makepkg is in (841976b): add tests for block, ask, override, offline, and for yay/paru not installed.
- [x] install.ps1 untested on Windows.
- [x] UNI 0.8.4 release metadata matches the Sunshine Store packaging and GitHub release.
