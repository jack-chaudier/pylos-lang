# Working in this repository

Read [CONTRIBUTING.md](CONTRIBUTING.md) for the review process and [docs/compiler.md](docs/compiler.md) for the compiler map. [docs/guide.md](docs/guide.md) is the whole language on one page. `./pylos guide` prints it.

- `make` builds the compiler and links `./pylos`. `make check` is the full gate and takes about half a minute. `make sanitize` is required after runtime or compiler changes.
- `compiler/*.pylos` is the compiler people use. `src/*.rs` is the seed that bootstraps it. Put features in `compiler/`. Change `src/` only when the runtime interface changes or the seed can no longer build `compiler/`.
- `runtime/*.h`, `std/*.pylos` and `docs/guide.md` are embedded into the compiler. Rebuild after editing them.
- `compiler/` must stay buildable by the seed. New syntax cannot be used there until the seed accepts it.
- Test language behavior in `tests/semantics.pylos` and process behavior in `tests/cli.py`. Run one case with `python3 tests/cli.py target/bootstrap/stage2 Compiler.test_name`.
- `tests/docs.py` fails when a link breaks, a command or library function is undocumented, or a front page shows output or timings that no longer match. Fix the page, or run it with `--write` to refresh timings and the site's copy of the README example.
- Every `pylos` listing in the book, guide, README and reference is checked. Book listings must match the output block below them.
