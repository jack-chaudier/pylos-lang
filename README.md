# Pylos

Pylos is a small, statically typed language for scripts and native programs. Write statements at the top level, add functions when you need them, and build a standalone executable from the same file.

```pylos
fn square(x int) -> int => x * x

let limit = match argc() {
    0 => 5,
    _ => parse_int(arg(0)),
}

for i in 1..=limit by 2 {
    println(i, " squared is ", square(i))
}
```

The compiler is written in Rust with no third-party crates. Pylos owns parsing, type checking, control flow, memory operations and C11 generation. The host C compiler produces optimized machine code. Programs use the system C and POSIX libraries. There is no VM, garbage collector or separate Pylos runtime to install.

## Try it

Build with a current stable Rust toolchain, Make and a C11 compiler with POSIX threads. Development and benchmarks so far are on 64-bit Apple Silicon macOS. Linux is a target awaiting verification.

```sh
make
./pylos examples/hello.pyl Jack
printf 'one two\nthree\n' | ./pylos examples/words.pyl
./pylos test examples/words.pyl
./pylos build examples/parallel.pyl
./build/parallel
```

The last command prints `500000500000`. To run an inline script, try `echo 'println(6 * 7)' | ./pylos -`. With `pylos` on your PATH, an executable script can start with `#!/usr/bin/env pylos`.

`make` builds `target/release/pylos` and creates the local `./pylos` link. You can also use `cargo build --release --locked` directly. The standard modules and runtime are embedded in the compiler, so you can move the binary.

## Commands

| Command | Behavior |
| --- | --- |
| `pylos [run] FILE [--] [ARGS...]` | Compile in a private temporary directory, run, forward the exit status and clean up |
| `pylos build FILE [-o PATH]` | Produce an optimized native executable at PATH or `build/<stem>` |
| `pylos check FILE` | Check the entire import graph without invoking a C compiler |
| `pylos test FILE` | Execute test blocks in the entry file and its imports instead of running the program |
| `pylos fmt [--check] FILE...` | Format files in place or check their formatting without writing |
| `pylos emit-c FILE [-o PATH]` | Write self-contained C to stdout or a file |

Use `--release`, `--debug` or `--sanitize` before FILE on run, test and build. Build defaults to `-O3`. Run and test default to `-O0 -g` and recompile on each invocation. For frequent launches, build once. The sanitizer flag enables AddressSanitizer and UndefinedBehaviorSanitizer on supported toolchains. Use `-` for stdin. For formatting, `pylos fmt -` writes to stdout.

Set `CC` to an executable path to override the C compiler. On macOS the default driver pairs the compiler and SDK with `xcrun`, preferring standalone Command Line Tools when available. Explicit `DEVELOPER_DIR` and `SDKROOT` settings take precedence.

## Learn and explore

- [Language guide](docs/language.md) covers syntax, evaluation, memory, threads, I/O and interop.
- [Hello](examples/hello.pyl) shows functions and command-line arguments. [Words](examples/words.pyl) reads a file or pipeline.
- [Robot](examples/robot.pyl) uses enums, records, pattern matching and a pointer. [Parallel](examples/parallel.pyl) splits a buffer across two threads.
- [Benchmarks](bench/README.md) compare complete builds and native execution with equivalent C programs.
- [Compiler map](docs/compiler.md) explains where to make a change and how to test it.
- [VS Code support](editors/vscode) includes highlighting, snippets, compiler diagnostics and formatting. Open that folder in an Extension Development Host with the compiler on PATH or set `pylos.compilerPath` to an absolute path.

## Status

This is an experimental 0.1 compiler. Expect syntax and ABI changes. Bounds checks cover arrays, slices and strings. Pointers, buffer lifetimes, ownership, thread synchronization and foreign function signatures are the programmer's responsibility. Runtime failures stop the program. The current standard library is intentionally small, imports share one namespace, and there is no package manager, generic type system or borrow checker.

Run `make check` for formatting, lints, unit and integration tests. Run `make sanitize` for instrumented examples and `make bench` for benchmarks with Python 3.
