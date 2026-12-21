# Bootstrapping Pylos

`make selfhost` builds the compiler from [its Pylos entry point](../compiler/main.pylos). Each stage reads the same sources. A host C11 toolchain assembles and links the generated C.

| Compiler | Built by | Role |
| --- | --- | --- |
| Seed | Cargo, or an existing Pylos executable supplied with `SEED=/path/to/pylos` | Reads the first version of the source |
| `target/bootstrap/stage1` | Seed | First Pylos implementation |
| `target/bootstrap/stage2` | Stage 1 | Compiler built by itself |
| `target/bootstrap/stage3` | Stage 2 | Independent repeat of the build |

The [embed tool](embed.pylos) converts the two runtime headers and two standard modules into string constants under `target/bootstrap/`. The generated executables can move without those files. No source tree is consulted when compiling an unrelated program with standard imports.

The target compares all three stages' emitted C byte for byte. It also rebuilds the embed tool with stage 3 and checks its output against the seed's. Binary equality can depend on the platform linker. A fixed point alone cannot detect a bug shared by all stages. Run `make check` and `make sanitize` to exercise the compiler and the programs it produces.

```sh
make selfhost
target/bootstrap/stage2 check compiler/main.pylos
target/bootstrap/stage2 examples/hello.pylos Jack
target/bootstrap/stage2 build compiler/main.pylos -o build/my-pylos
build/my-pylos test --release tests/semantics.pylos
```

The [scanner test driver](lexer.pylos) prints token kinds and byte offsets for a file or standard input. `cargo test --test bootstrap` checks token spans, formatting and syntax diagnostics against the Rust seed.
