# Pylos

Pylos is a small, statically typed language for scripts and native programs. Start with statements in a file. Give a calculation a name when you want to reuse it. Build the same file into an executable when you want to keep it.

```pylos
fn square(x int) -> int => x * x

for i in 1..=10 {
    println(i, " squared is ", square(i))
}
```

**[Read The Book of Pylos](docs/book/README.md)** · [Language reference](docs/language.md) · [Design review](docs/review.md) · [Benchmarks](bench/README.md)

## Try it in a minute

From a checkout, run `make` with Rust 1.91 or newer, Make and a 64-bit C11 toolchain with POSIX threads. The self-hosted compiler has been tested on Apple Silicon macOS with Clang and Debian arm64 with GCC.

```sh
make
./pylos examples/hello.pylos Jack
printf 'one two\nthree\n' | ./pylos examples/words.pylos
./pylos test examples/words.pylos
./pylos build examples/parallel.pylos
./build/parallel
```

The word counter prints `3`. The two workers in the last program produce `500000500000`. To run a line from stdin, try `echo 'println(6 * 7)' | ./pylos -`.

`make` builds the compiler and creates the local `./pylos` link. To install it on your Cargo path, use `cargo install --path . --locked`. The binary embeds the runtime and both standard modules. You can move it or start an executable script with `#!/usr/bin/env pylos` once it is on your PATH.

## Everyday commands

| Command | Purpose |
| --- | --- |
| `pylos FILE [ARGS...]` | Run a script and forward its exit status |
| `pylos check FILE` | Check types across the import graph without running the program or invoking a C compiler |
| `pylos build FILE [-o PATH]` | Write an optimized native executable to PATH or `build/<stem>` |
| `pylos test FILE` | Run test blocks in the entry file and its imports |
| `pylos fmt [--check] FILE...` | Format files in place or check formatting without writing |

Use `pylos COMMAND --help` for options. The explicit `run` spelling also works. Use `--debug`, `--release` or `--sanitize` before FILE on run, test and build. Build defaults to `-O3`. Run and test default to `-O0 -g` and recompile on each invocation. For repeated launches, build once. `pylos emit-c FILE [-o PATH]` exposes self-contained C11 for inspection or custom linking.

Use **`.pylos`** for new files. The short `.pls` spelling and existing `.pyl` files work too. An extensionless import such as `import "helpers"` finds the single matching file next to its importer. Spell out the extension when multiple matches exist.

## What fits in Pylos today

- [Hello](examples/hello.pylos) combines functions, arguments and tests. [Words](examples/words.pylos) accepts a file or a pipeline.
- [Robot](examples/robot.pylos) uses enums, records, matching and a pointer. [Parallel](examples/parallel.pylos) splits a buffer between native threads.
- [Math](std/math.pylos) and [strings](std/strings.pylos) are small modules written in Pylos. The [self-hosted compiler](bootstrap/README.md) builds its own source. See [contributing](CONTRIBUTING.md) for the review process.
- [VS Code support](editors/vscode/README.md) provides highlighting, formatting and diagnostics. [Tooling for editors and coding agents](docs/tooling.md) describes the machine-readable `check --json` interface.

**Try the self-hosted 0.2.0 compiler** with `make selfhost` and `target/bootstrap/stage2 examples/hello.pylos Jack`. Its lexer, parser, type checker, formatter, C emitter and native build driver are written in Pylos. The target verifies a third build before succeeding.

The default build still uses the experimental 0.1.1 seed during the transition. The Rust compiler has no third-party crates. It emits C11 and uses the host compiler to generate machine code. Executables use system libraries and need no Pylos installation. There is no VM or garbage collector.

Array, slice and string indexing stays checked in optimized builds. Memory ownership, pointer validity, foreign declarations and synchronization are still the programmer's responsibility. Imports share a namespace. There is no package manager, generic type system or full borrow checker.

## Work on the compiler

Start with the [compiler map](docs/compiler.md). Run `make check` for formatting, lints, language tests, scanner comparisons and the book's examples. Run `make sanitize` for instrumented programs and `make bench` for the native comparisons with Python 3. The [performance report](bench/README.md) includes raw samples and reproduction commands.
