# Working on Pylos

Keep a change small enough to explain with a program. For a bug, save the shortest failing example as a regression test. For an optimization, compare the same work and verify the output first. Publish the toolchain, flags, repetitions and results, including regressions.

Prefer ordinary Pylos functions to language features. When behavior changes, update the reference, the [one-page guide](docs/guide.md), the relevant book examples and command help in the same pull request. Keep temporary experiments and generated files under `target/`.

1. Branch from current `main` and open a draft pull request with the scope and verification plan.
2. Run `make -j4 check` and, for compiler or runtime changes, `make sanitize`. Add focused checks for the behavior at risk.
3. Have someone else review the pushed diff against its base. Record the reviewed commit, findings and evidence in the pull request. Resolve findings, rerun checks and have the reviewer examine any fixes.
4. Merge only the reviewed revision after checks pass. Verify the resulting `main` checkout.

No test runs when `main` changes. Only the site is published again, when a file in `site` changed. That is safe only while the rule for `main` takes nothing but squashed pull requests that are up to date and passed the `gate` check, with no way around it. If that rule changes, give `.github/workflows/ci.yml` a `push` trigger for `main` again.

## Releasing

1. Change the version in `compiler/main.pylos`. `make check` names the other places that must match.
2. Merge that change, then tag the commit on `main` with the version, as in `git tag v1.1.0 && git push origin v1.1.0`.
3. The release workflow tests the tag on each platform and publishes the binaries with checksums. Then write what is new and what breaks, for people who upgrade: `gh release edit TAG --notes-file FILE`.

A release needs every platform. When GitHub has no Mac, the workflow ends after 15 minutes and publishes nothing. Run the missing job again with `gh run rerun RUN --failed`, or build on a Mac and publish by hand within five days, while the Linux builds are kept:

```sh
git clone --branch TAG https://github.com/jack-chaudier/pylos-lang release && cd release
export MACOSX_DEPLOYMENT_TARGET=13.0    # or the binary needs the macOS it was built on
make -j4 check && make sanitize
mkdir pylos-macos-arm64 && cp LICENSE pylos-macos-arm64/
cp target/bootstrap/stage2 pylos-macos-arm64/pylos
tar -czf pylos-macos-arm64.tar.gz pylos-macos-arm64
gh run download RUN && mv linux-*/*.tar.gz .
shasum -a 256 *.tar.gz > SHA256SUMS
gh release create TAG --verify-tag --title "Pylos VERSION" --notes-file FILE *.tar.gz SHA256SUMS
```

The workflow also publishes `main` as the `nightly` prerelease once a day, if it changed. It goes out with the Linux builds first. A run half an hour later adds the macOS build, or a later one that day once GitHub has a Mac. A macOS run without a Mac ends as cancelled. A red one is a failed test.

A new last number only fixes things. A new middle number can add to the language and the library. Neither breaks a program, as [the README](README.md#what-10-promises) says.
