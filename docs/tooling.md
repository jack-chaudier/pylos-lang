# Pylos for editors and coding agents

A source file and a compiler are enough for a local feedback loop. Use `./pylos` from the repository root after `make`, or `pylos` from PATH after installation.

```sh
./pylos check --json examples/words.pylos
./pylos fmt --check examples/words.pylos
./pylos test examples/words.pylos
printf 'a b\nc\n' | ./pylos examples/words.pylos
```

The final command prints `3`. A passing test command can also mean that a file contained zero tests. Check the reported test count and run a representative input.

An agent that has never seen Pylos can start with `pylos guide`. It prints [one page](guide.md) covering the language, library and tools from the binary alone.

## Install, update and remove

The [README](../README.md#install) has the install commands. Each release also has a `SHA256SUMS` file. To check a download before unpacking it, set `name` as the README does and run:

```sh
url=https://github.com/jack-chaudier/pylos-lang/releases/latest/download
curl -fLO $url/$name.tar.gz
curl -fLO $url/SHA256SUMS
grep $name SHA256SUMS | shasum -a 256 -c    # or sha256sum -c
tar xzf $name.tar.gz
```

- The macOS binary is not notarized. A `curl` download runs as it is. macOS can block one saved by a browser until you run `xattr -d com.apple.quarantine pylos`.
- To update a downloaded binary, install it again. To update a checkout, run `git pull && make`, then `sudo make install` if you installed it.
- `make install` copies the compiler to `/usr/local/bin`. `make PREFIX="$HOME/.local" install` uses `~/.local/bin`.
- To remove Pylos, delete the binary, or run `sudo make uninstall` with the same `PREFIX`. Then delete the run cache, `~/.cache/pylos` unless you moved it.

## The check protocol

Pass one file or `-` for standard input. The command checks declarations, function bodies, tests and imported modules without running application code or invoking the native compiler. Standard input resolves relative imports from the current working directory. A file resolves them from its own directory.

A successful check exits with status 0. With `--json` it writes one JSON object followed by a newline on stdout.

```json
{"ok":true,"diagnostics":[]}
```

Try `echo 'let x = name' | ./pylos check --json -`. The process exits with status 1. Read stdout on failures too. If writing stdout fails, the driver exits unsuccessfully and reports the output error on stderr. Discard partial data in that case.

```json
{"ok":false,"diagnostics":[{"file":"-","line":1,"column":9,"message":"unknown name 'name'"}]}
```

- `diagnostics` holds one error for each broken function or test and one for the top-level statements, up to 20. A syntax, import, constant or signature error is reported alone. Entries can be out of line order. A path can refer to an imported file or a built-in module such as `<std/math>`.
- Positions are one-based. Columns count Unicode scalar values. For UTF-16 editors, convert the prefix of the reported line into UTF-16 code units.
- A failure without a source position, such as a missing entry file, has null values for `file`, `line` and `column`. Treat messages as human text. They may include a suggested repair, such as `did you mean 'count'?`.
- Invalid command-line options produce usage text on stderr. A missing executable or malformed response is a tool failure. Do not treat it as a successful check.

## The run cache

`pylos FILE` and `pylos test FILE` keep the native program they build. When the generated C, compiler command and related environment settings are unchanged, the next run starts it directly. Imports and the runtime are part of the generated C, so editing any of them causes a rebuild. The driver compares the complete key and the program's size on each use.

- Entries live in `$XDG_CACHE_HOME/pylos` or `~/.cache/pylos`. Set `PYLOS_CACHE` to another directory or to `off`. The driver keeps programs in a private `programs` subdirectory. A location you cannot write or do not own disables the cache.
- Once a day, compiling a script or its tests into the cache also removes entries unused for a week. Delete the directory whenever no script is starting.
- Upgrading the C compiler under the same command does not rebuild existing entries. Clear the cache when you want that.
- `build`, `emit-c` and `--sanitize` never use the cache.

Set `CC` to choose the C compiler. It can include a wrapper or options, as in `CC="ccache gcc"`. On macOS, leave it unset unless you need it. With `CC` and `SDKROOT` unset, the driver uses the compiler and SDK of Apple's command line tools. It asks `xcrun` for them when those tools are not installed or `DEVELOPER_DIR` is set.

A cached script replaces the `pylos` process. Signals reach it directly, so a timeout that stops `pylos` also stops the script. With the cache off or with `--sanitize`, the script is a child process. Stop the process group in that case.

## Debuggers and sanitizer reports

`pylos build --debug` and `--sanitize` record the source line of each statement, so a debugger stops at `main.pylos:9` and a sanitizer report names it. A statement that spans several lines counts as its first, except for the arms of a match. Functions keep their generated names, such as `pyf_total`. Code marked `pylos.h` is the runtime. On macOS a build puts the symbols in `PATH.dSYM` beside the program and replaces an older one there. Keep the two together.

## Editing and running

Use `pylos fmt -` with a buffer on stdin to preview formatting. Only apply its stdout if the buffer version is unchanged. Use `pylos fmt FILE` to update a file in place. The [VS Code extension](../editors/vscode/README.md) does both, and adds highlighting and snippets.

After changing a public function, check each entry point that imports it. The compiler follows imports toward dependencies. It cannot find every caller of a library on disk. After changing ownership or pointer code, run a relevant test with `--sanitize`. It ignores leaks. On Linux, set `ASAN_OPTIONS=detect_leaks=1` to report them, which also makes a leaking program exit with status 1. Keep an ordinary optimized build in the loop too.

Running a script or its tests can read files, overwrite data and call foreign code with the process's privileges. Inspect unfamiliar source and use an isolated environment when appropriate. The language has no execution sandbox.

## What agent trials showed

Fresh agents that knew only the compiler and its guide wrote programs, and the results were compared with independent Python versions.

| Trial | Tasks | First drafts that passed `check` | Most repair rounds |
| --- | --- | ---: | ---: |
| Before optionals and collections | Four small programs | 0 of 4 | 1 |
| After | The same four | 4 of 4 | 0 |
| Harder | Three programs and a change to one | 1 of 4 | 1 |

All programs ended up correct. In the harder trial, four of the five compile errors compared an optional with a plain value, which the language now allows. Each trial used one agent, so these are signs of where the language is awkward and not measures of any model.
