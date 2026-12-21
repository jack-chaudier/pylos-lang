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
- A build removes entries unused for a week. Delete the directory whenever no script is starting.
- Upgrading the C compiler under the same command does not rebuild existing entries. Clear the cache when you want that.
- `build`, `emit-c` and `--sanitize` never use the cache.

A cached script replaces the `pylos` process. Signals reach it directly, so a timeout that stops `pylos` also stops the script. With the cache off or with `--sanitize`, the script is a child process. Stop the process group in that case.

## Editing and running

Use `pylos fmt -` with a buffer on stdin to preview formatting. Only apply its stdout if the buffer version is unchanged. Use `pylos fmt FILE` to update a file in place. The [VS Code extension](../editors/vscode/extension.js) demonstrates both structured diagnostics and buffer formatting.

After changing a public function, check each entry point that imports it. The compiler follows imports toward dependencies. It cannot find every caller of a library on disk. After changing ownership or pointer code, run a relevant test with `--sanitize`. Keep an ordinary optimized build in the loop too.

Running a script or its tests can read files, overwrite data and call foreign code with the process's privileges. Inspect unfamiliar source and use an isolated environment when appropriate. The language has no execution sandbox.

## What the small agent trial showed

Two independent coding agents were given separate tasks, access to the book, language reference, CLI help and compiler feedback. Each saved its first draft before checking. One [counted nonblank input lines](../bench/agents/lines.pylos). The other [located the earliest longest strictly increasing run](../bench/agents/runs.pylos) in signed integer arguments using a heap buffer.

Both first drafts passed `check --json` and matched independent Python results on 100 cases each. The repository copies have been through the formatter. Recheck them with `python3 bench/agents/check.py` after `make`. Cases include empty input, CRLF, whitespace, embedded NULs, a final line without a newline, ties, signed endpoints and short exhaustive sequences.

This is a usability smoke test on **two tasks**. The 200 inputs measure the two resulting programs. Each agent wrote just one solution. Neither agent needed a repair, so this trial tells us little about error recovery. It does not measure maintenance of large projects, compare models or rank languages.
