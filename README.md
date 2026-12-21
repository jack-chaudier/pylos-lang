# Pylos

Pylos is a small, statically typed language that runs like a script and compiles to native code. It is easy for a coding agent to learn: `pylos guide` prints the whole language on one page.

```pylos
import "std/text"

fn average(line str) -> ?float {
    var total = 0
    var count = 0
    var cells = split(line, ',')
    while let cell = split_next(&cells) {
        let n = to_int(cell) else {
            return none
        }
        total += n
        count += 1
    }
    return (total as float) / (count as float)
}

for line in ["3,4,8", "3,x,8"] {
    if let mean = average(line) {
        println(line, " averages ", mean)
    } else {
        println(line, " has a bad number")
    }
}
```

```text
3,4,8 averages 5
3,x,8 has a bad number
```

- **Quick to run.** An unchanged script starts in about 5 ms. The first run after an edit compiles in about 140 ms.
- **Fast when built.** Six small programs run between 0.86 and 1.42 times the time of their Rust versions. [See the measurements](bench/README.md).
- **Failure is a value.** A function that can fail returns an optional such as `?int`, and the compiler makes you unwrap it.
- **Errors that help.** `pylos check --json` reports every broken function in a few milliseconds and often suggests the fix.
- **Self-hosted.** The compiler is written in Pylos and emits C11. There is no VM or garbage collector.

Pylos is experimental. Indexing is checked, but memory is managed by hand and the compiler cannot prove it safe. There is no package manager.

## Install

You need Rust 1.91 or newer to build the first compiler, Make and a C11 compiler on 64-bit macOS or Linux.

```sh
git clone https://github.com/jack-chaudier/pylos-lang
cd pylos-lang
make
./pylos examples/hello.pylos Jack
```

To install it, copy `target/bootstrap/stage2` to a directory on your PATH as `pylos`. It has no other files.

## Use

| Command | Purpose |
| --- | --- |
| `pylos FILE [ARGS...]` | Run a script |
| `pylos check [--json] FILE` | Find errors without running or compiling |
| `pylos test FILE` | Run the `test` blocks in a file and its imports |
| `pylos build FILE [-o PATH]` | Write an optimized executable |
| `pylos fmt [--check] FILE...` | Format source |
| `pylos emit-c FILE [-o PATH]` | Write self-contained C11 |
| `pylos guide` | Print the language on one page |

## Learn

- [The guide](docs/guide.md) is the whole language on one page.
- [The Book of Pylos](docs/book/README.md) teaches it step by step.
- [The reference](docs/language.md) has the exact rules.
- [Tooling](docs/tooling.md) covers editors, agents, the JSON protocol and the run cache.
- [The compiler map](docs/compiler.md) and [contributing](CONTRIBUTING.md) are for working on Pylos itself.

## License

[MIT](LICENSE). The runtime and standard modules use [MIT No Attribution](runtime/LICENSE), so programs you build carry no notice requirement.
