# Working on Pylos

Keep a change small enough to explain with a program. For a bug, save the shortest failing example as a regression test. For an optimization, compare the same work and verify the output first. Publish the toolchain, flags, repetitions and results, including regressions.

Prefer ordinary Pylos functions to language features. When behavior changes, update the reference, the [one-page guide](docs/guide.md), the relevant book examples and command help in the same pull request. Keep temporary experiments and generated files under `target/`.

1. Branch from current `main` and open a draft pull request with the scope and verification plan.
2. Run `make -j4 check` and, for compiler or runtime changes, `make sanitize`. Add focused checks for the behavior at risk.
3. Have another agent review the pushed diff against its base. Record the reviewed commit, findings and evidence in the pull request. Resolve findings, rerun checks and have the reviewer examine any fixes.
4. Merge only the reviewed revision after checks pass. Verify the resulting `main` checkout.

## Releasing

1. Change the version in `compiler/main.pylos`. `make check` names the other places that must match.
2. Merge that change, then tag the commit on `main` with the version, as in `git tag v0.4.0 && git push origin v0.4.0`.

The release workflow tests the tag on each platform and publishes the binaries with checksums. It also publishes `main` as the `nightly` prerelease once a day, if it changed. A nightly goes out without macOS when GitHub has no Mac to build it, and the next day's run tries again. While the version starts with 0, a new middle number can break existing programs and a new last number does not.
