# Working on Pylos

Keep a change small enough to explain with a program. For a bug, save the shortest failing example as a regression test. For an optimization, compare the same work and verify the output first. Publish the toolchain, flags, repetitions and results, including regressions.

Prefer ordinary Pylos functions to language features. When behavior changes, update the reference, the [one-page guide](docs/guide.md), the relevant book examples and command help in the same pull request. Keep temporary experiments and generated files under `target/`.

1. Branch from current `main` and open a draft pull request with the scope and verification plan.
2. Run `make check` and, for compiler or runtime changes, `make sanitize`. Add focused checks for the behavior at risk.
3. Have another agent review the pushed diff against its base. Record the reviewed commit, findings and evidence in the pull request. Resolve findings, rerun checks and have the reviewer examine any fixes.
4. Merge only the reviewed revision after checks pass. Verify the resulting `main` checkout.
