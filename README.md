<h1>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="site/logo-dark.svg">
    <img src="site/logo.svg" alt="Pylos" height="72">
  </picture>
</h1>

[![Release](https://img.shields.io/github/v/release/jack-chaudier/pylos-lang?label=release&color=a4431f)](https://github.com/jack-chaudier/pylos-lang/releases/latest)
[![Nightly](https://github.com/jack-chaudier/pylos-lang/actions/workflows/release.yml/badge.svg?branch=main)](https://github.com/jack-chaudier/pylos-lang/actions/workflows/release.yml)
[![License](https://img.shields.io/badge/license-MIT-a4431f)](LICENSE)

Pylos is a small, statically typed language that runs like a script and compiles to native code. It is easy for a coding agent to learn: `pylos guide` prints the whole language on one page.

```pylos
fn average(line str) -> ?float {
    var total = 0
    var count = 0
    for cell in line.split(",") {
        let n = cell.to_int() else return none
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

- **Quick to run.** On Linux x86-64 with GCC 13, an unchanged small script starts in about 5 ms. After an edit it first compiles, which takes about 100 ms.
- **Fast when built.** Nine small programs run between 0.87 and 1.41 times the time of their Rust versions. [See the measurements](bench/README.md).
- **Failure is a value.** A function that can fail returns an optional such as `?int`, or an enum with the reason. The compiler rejects a result that you ignore.
- **Memory without a collector.** `own` frees a value at the end of its block, and `arena { }` frees everything that a block allocates. What you free by hand is checked: `check` rejects a mistake that one function shows, a run or a test stops at a use of freed memory and names the lines, and a test that leaks fails. Optimized builds leave the checks of a run out, unless you ask for them with `build --checked`.
- **Errors that help.** `pylos check --json` needs no C compiler and answers in a few milliseconds. It reports up to three errors in each broken function or test and in the top-level statements, up to 20 in all, and often gives the code to write. A syntax error does not hide the errors in other declarations.
- **Self-hosted.** The compiler is written in Pylos and emits C11. There is no VM or garbage collector.

The checks find most memory mistakes in the code that runs, not all of them. [Memory checks](docs/tooling.md#memory-checks) lists what they miss.

## Install

Releases are built for `macos-arm64`, `linux-x86_64` and `linux-arm64`. Running and building programs also needs a C11 compiler: Xcode's command line tools (`xcode-select --install`) on macOS, or GCC or Clang on Linux.

```sh
os=$(uname -s | sed 's/Darwin/macos/;s/Linux/linux/')
arch=$(uname -m | sed 's/aarch64/arm64/')
name=pylos-$os-$arch
url=https://github.com/jack-chaudier/pylos-lang/releases
curl -fL $url/latest/download/$name.tar.gz | tar xz
sudo mkdir -p /usr/local/bin
sudo mv $name/pylos /usr/local/bin/
echo 'println("hello")' | pylos -
```

The compiler is one file, so without `sudo` you can move it to any directory on your PATH. [Tooling](docs/tooling.md#install-update-and-remove) covers checksums, updates, browser downloads and removal.

These pages describe `main`, which can be ahead of the release. `pylos guide` always describes the binary you have. For the newest changes, replace `latest/download` with `download/nightly`. The nightly build comes from `main` each day that it changes and passes the same tests. It can lack a macOS build.

To build from source you need Git, Make and that C compiler:

```sh
git clone https://github.com/jack-chaudier/pylos-lang
cd pylos-lang
make                # builds ./pylos
sudo make install   # optional, copies it to /usr/local/bin
```

## Use

| Command | Purpose |
| --- | --- |
| `pylos FILE [ARGS...]` | Run a script |
| `pylos -e CODE [ARGS...]` | Run the code itself |
| `pylos run [OPTION] FILE` | Run a script with an option, such as `--leaks` |
| `pylos check [--json] [--fix] FILE` | Find errors without running or compiling, and make the repairs that are certain |
| `pylos test FILE` | Run the `test` blocks in a file and its imports, each in its own process |
| `pylos build FILE [-o PATH]` | Write an optimized executable. `--checked` keeps the memory checks |
| `pylos fmt [--check] FILE...` | Format source |
| `pylos emit-c FILE [-o PATH]` | Write self-contained C11 |
| `pylos guide` | Print the language on one page |
| `pylos doc [NAME]` | Say what a function, type, built-in or word of the language does. `pylos doc FILE` lists what a file declares |

`pylos help COMMAND` lists a command's options, and `pylos help run` covers running scripts.

A coding agent can learn Pylos from the binary alone. Add this to your project's agent instructions:

```text
Run `pylos guide` before writing Pylos, and `pylos doc NAME` when unsure what
something does. After each edit run `pylos check --json FILE`, then
`pylos test FILE`, which also finds memory errors and leaks. Cover pointer code with tests.
```

## Examples

In a checkout, run one with `./pylos examples/hello.pylos`.

- [hello.pylos](examples/hello.pylos) is a first script.
- [words.pylos](examples/words.pylos) counts words from a file or a pipe.
- [robot.pylos](examples/robot.pylos) moves a robot with an enum and `match`.
- [parallel.pylos](examples/parallel.pylos) splits work between threads.

## What 1.0 promises

A program that passes `check` in 1.0 and follows [the reference](docs/language.md) keeps compiling and keeps its meaning in every 1.x release. The same goes for the standard library, the commands with their options, and the JSON of `check` and `test`, which can only gain fields and values. A library name added later gives way to the same name in your program.

Any release can change the text of messages, the layout that `fmt` writes, the generated C, the values of `hash_of` and speed. It can also start to reject or stop a program that was always wrong, such as one that reads freed memory.

The binaries are built for macOS 13 or later on Apple silicon, and for Linux with glibc 2.35 or later on x86-64 and arm64. Windows is not supported.

Pylos stays small on purpose. It has no garbage collector, exceptions, closures or classes. 1.0 also has no networking, package manager or locks between threads. [C functions](docs/language.md#threads-c-and-tests) can fill some of these gaps.

## Learn

- [The guide](docs/guide.md) is the whole language on one page.
- [The Book of Pylos](docs/book/README.md) teaches it step by step.
- [The reference](docs/language.md) has the exact rules.
- [Tooling](docs/tooling.md) covers editors, agents, the JSON protocol and the run cache.
- [The compiler map](docs/compiler.md) and [contributing](CONTRIBUTING.md) are for working on Pylos itself.

## License

[MIT](LICENSE). The runtime and standard modules use [MIT No Attribution](runtime/LICENSE), so programs you build carry no notice requirement.
