# How Pylos builds itself

The compiler is written in Pylos, so building it takes a Pylos compiler. [pylos.c](pylos.c) is that first one: an earlier version of the compiler, translated to C by itself. `make` needs only a C compiler.

| Program in `target/bootstrap/` | Built by | From |
| --- | --- | --- |
| `stage0` | The C compiler | `bootstrap/pylos.c` |
| `stage1` | `stage0` | The current sources |
| `stage2` | `stage1` | The current sources. This is the compiler you use. |
| `stage3` | `stage2` | The current sources, as a check |

`make selfhost` compares the C that the last three produce, byte for byte. A stable result can still contain a bug that every stage shares, so `make check` and `make sanitize` test behavior.

[embed.pylos](embed.pylos) turns the runtime, standard modules and guide into string constants, so the finished compiler is a single file.

## Replacing the first compiler

`pylos.c` only has to be able to build the current sources. It does not follow every change. When the compiler's own code should use a newer feature, add the feature first, run `make seed` as the last step of that pull request and commit the new file. Use the feature in a later change.

The file is generated and has no comments worth reviewing. Do not review it by eye. Pull requests are squashed, so at the commit on `main` that last changed it, `make seed` must reproduce it exactly. CI rebuilds a changed file from the one it replaces and the reviewed sources, so nothing can enter the compiler through this file alone.
