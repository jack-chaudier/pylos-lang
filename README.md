<h1>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="site/logo-dark.svg">
    <img src="site/logo.svg" alt="Pylos" height="72">
  </picture>
</h1>

[![Release](https://img.shields.io/github/v/release/jack-chaudier/pylos-lang?label=release&color=a4431f)](https://github.com/jack-chaudier/pylos-lang/releases/latest)
[![CI](https://github.com/jack-chaudier/pylos-lang/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/jack-chaudier/pylos-lang/actions/workflows/ci.yml)
[![License](https://img.shields.io/badge/license-MIT-a4431f)](LICENSE)

Pylos is a small, statically typed language that runs like a script and compiles to native code. It is easy for a coding agent to learn: `pylos guide` prints the whole language on one page.

```pylos
import "std/text"

fn average(line str) -> ?float {
    var total = 0
    var count = 0
    var cells = line.split(',')
    while let cell = cells.next() {
        let n = cell.to_int() else {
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
- **Fast when built.** Nine small programs run between 0.87 and 1.41 times the time of their Rust versions. [See the measurements](bench/README.md).
- **Failure is a value.** A function that can fail returns an optional such as `?int`, and the compiler makes you unwrap it.
- **Errors that help.** `pylos check --json` reports every broken function in a few milliseconds and often suggests the fix.
- **Self-hosted.** The compiler is written in Pylos and emits C11. There is no VM or garbage collector.

Pylos is experimental. Indexing is checked, but memory is managed by hand and the compiler cannot prove it safe. There is no package manager.

## Install

Download the latest release for `macos-arm64`, `linux-x86_64` or `linux-arm64`. It is one file, so without `sudo` you can move it to any directory on your PATH.

```sh
name=pylos-$(uname -sm | sed 's/Darwin/macos/;s/Linux/linux/;s/aarch64/arm64/;s/ /-/')
curl -fL https://github.com/jack-chaudier/pylos-lang/releases/latest/download/$name.tar.gz | tar xz
sudo mv $name/pylos /usr/local/bin/
pylos guide
```

Running and building programs also needs a C11 compiler, such as Xcode's command line tools or GCC.

For the newest changes, replace `latest/download` with `download/nightly`. The nightly build comes from `main` each day that it changes and passes the same tests. `pylos --version` names its commit.

To build from source you need only Make and that C compiler. Run `make` in a checkout and use `./pylos`.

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

## Examples

- [hello.pylos](examples/hello.pylos) is a first script.
- [words.pylos](examples/words.pylos) counts words from a file or a pipe.
- [robot.pylos](examples/robot.pylos) moves a robot with an enum and `match`.
- [parallel.pylos](examples/parallel.pylos) splits work between threads.

## Learn

- [The guide](docs/guide.md) is the whole language on one page.
- [The Book of Pylos](docs/book/README.md) teaches it step by step.
- [The reference](docs/language.md) has the exact rules.
- [Tooling](docs/tooling.md) covers editors, agents, the JSON protocol and the run cache.
- [The compiler map](docs/compiler.md) and [contributing](CONTRIBUTING.md) are for working on Pylos itself.

## License

[MIT](LICENSE). The runtime and standard modules use [MIT No Attribution](runtime/LICENSE), so programs you build carry no notice requirement.
