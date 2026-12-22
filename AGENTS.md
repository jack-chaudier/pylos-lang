# Working in this repository

Read [CONTRIBUTING.md](CONTRIBUTING.md) for the review process and [docs/compiler.md](docs/compiler.md) for the compiler map. [docs/guide.md](docs/guide.md) is the whole language on one page. `./pylos guide` prints it.

- `make` builds the compiler and links `./pylos`. `make -j4 check` is the full gate and takes about half a minute. It fails on unformatted sources, so run `./pylos fmt` on the Pylos files you change. `make sanitize` is required after runtime or compiler changes.
- `compiler/*.pylos` is the compiler. `bootstrap/pylos.c` is an earlier build of it as C, which `make` compiles first. Never edit that file by hand.
- `runtime/pylos.h`, `std/*.pylos` and `docs/guide.md` are embedded into the compiler. Rebuild after editing them.
- `compiler/` must stay buildable by `bootstrap/pylos.c`. To use newer syntax there, first run `make seed` in a change of its own, without the new syntax.
- Test language behavior in `tests/semantics.pylos`, the library in `tests/std.pylos` and process behavior, including rejected programs, in `tests/cli.py`. Run one case with `python3 tests/cli.py target/bootstrap/stage2 Compiler.test_name`.
- `tests/docs.py` fails when a link breaks, a command, built-in or library function is undocumented, a reference listing fails, or a front page shows output or timings that no longer match. Fix the page, or run it with `--write` to refresh timings and the site's copy of the README example.
- Every `pylos` listing in the book, guide, README and reference is checked. Book listings must match the output block below them, and reference listings must be formatted and run cleanly.
