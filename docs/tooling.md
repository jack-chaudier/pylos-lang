# Pylos for editors and coding agents

A source file and a compiler are enough for a local feedback loop. This page writes `pylos`, for an [installed](#install-update-and-remove) compiler. In a checkout built with `make`, write `./pylos`. The `examples` paths are in a checkout.

```sh
pylos check --json examples/words.pylos
pylos check --fix examples/words.pylos
pylos fmt --check examples/words.pylos    # shows the first line that would change
pylos test examples/words.pylos
printf 'a b\nc\n' | pylos examples/words.pylos
```

The final command prints `3`. Passing tests show only what they check, so run a representative input too.

An agent that has never seen Pylos can start with `pylos guide`. It prints [one page](guide.md) covering the language, library and tools from the binary alone.

## Run code from the command line

```sh
pylos -e 'println([1, 2, 3])'
pylos -e 'own s = stdin()' -e 'println(len(s))' < README.md
pylos -e 'println("hello ", arg(0))' Ada
```

`pylos -e CODE ARGS...` runs the code like `echo CODE | pylos - ARGS...`, but leaves standard input to the script. Several `-e` after one another are joined with newlines, and everything after the last one goes to the script. An error names `-e` and the line in the joined code, as in `-e:2:9`. Relative imports start in the current directory. `check`, `test`, `build` and `emit-c` take `-e CODE` in place of a file too.

## Look something up

`pylos doc` says what something does, so that nobody has to write a program to find out. It reads the standard modules inside the binary, needs no C compiler and answers in milliseconds.

```sh
pylos doc trim                    # every function or method of that name
pylos doc for                     # the lines of the guide on a word of the language
pylos doc unused-result           # what a warning of pylos check is about
pylos doc append                  # not in Pylos, so it says what to write instead
pylos doc io_read                 # also str.trim, List.push, println, alloc, own or spawn
pylos doc Map get                 # the same as Map.get, unless a file is named Map
pylos doc Builder                 # a type and its methods, also str
pylos doc std/map                 # one line for each declaration in a module
pylos doc examples/words.pylos    # the declarations in a file, with line numbers
pylos doc examples/words.pylos words
```

A full entry is its module, as the import that a program may write or leave out, the comment with its edge cases and who owns the result, and the declaration as written, without a function's body. A list shows the first line of each. A file only has to parse, so this works while it still fails `check`. In your own file, the comment directly above a declaration is its entry, and the first line is the summary in the list. An unknown name is searched for in the names and first lines of the library, without regard to case, and a name from another language, such as `append` or `strlen`, gets what to write instead. At most 12 entries follow, one line each. The exit status is 1 when nothing was found. The output is plain text in a stable layout, so there is no `--json`.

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
{"ok":true,"diagnostics":[],"warnings":[]}
```

Try `echo 'let x = name' | pylos check --json -`. The process exits with status 1. Read stdout on failures too. If writing stdout fails, the driver exits unsuccessfully and reports the output error on stderr. Discard partial data in that case.

```json
{"ok":false,"diagnostics":[{"file":"-","line":1,"column":9,"message":"unknown name 'name'","code":"unknown-name","end_line":1,"end_column":13}],"warnings":[]}
```

- `diagnostics` holds up to three errors for each broken function or test and for the top-level statements, up to 20 in all. After an error, `check` leaves out the innermost statement around it, or one field of a struct, and goes on with the rest. If only the header of an `if` or a loop is wrong, its block is still checked. Where the text allows a certain repair that is no longer than what it replaces, `check` goes on as if it was made and leaves out nothing. After the first error of a function it reports errors in syntax, unknown names, wrong types and operators, wrong numbers of arguments, changes of what cannot change, and mistakes with optionals and missing fields. Where the brackets do not match, or a block has no braces, an error in syntax ends its declaration, and the rest of the file is still checked. When the header of a function is intact, its calls are checked too. Errors that use a name from a part that was left out, or one that a wrong statement declares, are not shown, so an entry never repeats an earlier one, and another can appear once that one is fixed. Entries of a file are in the order of its text. A path can refer to an imported file or a built-in module such as `<std/math>`.
- Positions are one-based. Columns count Unicode scalar values. For UTF-16 editors, convert the prefix of the reported line into UTF-16 code units.
- `end_line` and `end_column` are where the word, number, literal or sign at the position ends.
- `code` is the family of the error, from the table below. A message can change in any release, and a code keeps its meaning. A later version can add codes.
- `fix` is there only when nothing else can be meant and the text to write means just that. [The repairs](#repairs) are listed below. Its `edits` give the text to put between two positions, as in `{"edits":[{"line":1,"column":9,"end_line":1,"end_column":13,"text":"true"}]}`. Positions count in the file as it was checked, so apply one fix and check again.
- `suggest` has the same shape and stands in place of `fix` where the message names a repair that can be the wrong one. A guess can pass `check` and mean the opposite: `lock` resembles `unlock`. Read the program before you apply it. `--fix` never does. An edit that would leave its line with an error in syntax is left out, with and without `--fix`, and the message stays. Where the message leaves a choice, as between `own` and `let` for new memory, there is no edit. Another mistake on the line can still show up after it.
- When the compiler itself cannot finish, as without memory, there is still one report, with the code `tool`, and standard error says why.
- A failure without a source position, such as a missing entry file, has null values for `file`, `line`, `column`, `end_line` and `end_column`. Treat messages as human text. They may include a suggested repair, such as `did you mean 'count'?`.
- Invalid command-line options produce usage text on stderr. A missing executable or malformed response is a tool failure. Do not treat it as a successful check.

`pylos check --fix FILE` makes every repair that stands as a `fix`. It makes those of one check together and checks the text again, because a repair can uncover the next error, also on the same line. It looks at up to 1,000 errors at a time and not only at the ones that a report has room for. A repair is taken back when it leaves its error as it was, gives its own line a new error in syntax, or leaves a bracket or quote open that was not open before. An error in syntax does not count as new if it is also there with a `0` in place of the repair, or if it is on another line, where the first one hid it. The file is written once, at the end, and one with a second hard link is written in place, so both names stay one file. `--fix` then reports the errors that remain, as `check` does, and exits with status 1 if there are any. It does not change imported files. It stops after 100 repairs, and says on standard error when there are more to make, so run it again then.

Each repair is one line on standard error, in the order of the file, and so is each one that was taken back:

```text
main.pylos:3: True -> true
main.pylos:9: def -> fn
repaired 2 errors in main.pylos
```

Without `--fix` and `--json`, the output of `check` ends with a line that names this command when an error of the file has a certain repair:

```text
pylos check --fix main.pylos makes each certain repair that works. 2 of 3 have one
```

It counts the errors that this check reports. Only `--fix` finds out whether a repair is one to take back. After it, the next check can find more errors, so `--fix` can make more repairs than this line counts.

With `--fix --json` the object also has `fixed`, the number of repairs, the lists `edits` and `undone`, and `stopped_at_limit`, which is true when there are more repairs to make. The entries of the lists have `line`, `old` and `new`, and those of `undone` have the error that was left or came as `message`. Lines count in the file as it was written.

| `code` | Errors |
| --- | --- |
| `unknown-name` | A name that nothing declares, or a function used as a value |
| `unknown-function` | A call of a function that does not exist |
| `unknown-type` | A type or struct that does not exist |
| `unknown-method` | A method that the type lacks |
| `unknown-field` | A field that the type lacks |
| `unknown-case` | A case that the enum lacks |
| `missing-field` | A record that leaves out a field |
| `duplicate-name` | Two declarations of one name |
| `not-imported` | A name from a module without its import |
| `import` | A file or module that cannot be imported |
| `wrong-type` | A value of another type than the one needed |
| `wrong-operator` | An operator, an index or a loop that the type does not have |
| `argument-count` | Too many or too few arguments |
| `optional` | An optional used as a value, or a value used as an optional |
| `print-byte` | A byte where a character or a number has to be chosen |
| `print-value` | A value that print, concat and Builder.add cannot write |
| `unused-value` | A result that nothing uses |
| `immutable` | A change to something that cannot change |
| `match` | A match with missing, repeated or unreachable arms |
| `return` | A function without a result on some path |
| `control-flow` | Unreachable code, or break outside a loop |
| `out-of-range` | A number that does not fit |
| `constant` | A constant that cannot be computed |
| `type-arguments` | Wrong or unknown type arguments |
| `ownership` | A wrong use of own, free or borrowed memory |
| `arena` | A value that leaves its arena block |
| `thread` | A value that a thread cannot take or give |
| `main` | A wrong main function |
| `character` | A character that no token starts with |
| `unclosed` | A bracket, string or comment that does not end |
| `syntax` | Any other error in syntax |
| `limit` | More nesting or a larger type than the compiler takes |
| `tool` | A failure outside the source, such as an unreadable file |
| `other` | Anything else |

### Warnings

A warning is about code that is legal and probably not what was meant. `check` prints it like an error, as `file:line:column: warning: message`, after any errors, and still exits with status 0. With `--strict` a warning makes the status 1 and `ok` false. `run`, `test`, `build` and `emit-c` look for none, and neither does `check` while a declaration has an error, such as a mistake in syntax, a bad import, an unknown type or a function that is there twice. Repair that first. An error in the body of a function can hold back some warnings of that body and none of the others. A function with type parameters is looked at when something calls it. A block or value that constants keep from running, as in `if false { ... }`, gets no warning.

`warnings` is always in the JSON. A run shows up to 20 and says how many more there are, on a last line or as `warnings_left_out`, which is there only then. An entry has the fields of a diagnostic, but never a `fix`. Its `code` is from the table below, and it ends where the code that it is about ends. `empty-range`, `const-index` and `byte-widen` have `suggest` where one text is the repair, as an error does.

```sh
printf 'let xs = [1, 2]\nprintln(xs[2])\n' | pylos check --json -
```

```json
{"ok":true,"diagnostics":[],"warnings":[{"file":"-","line":2,"column":12,"message":"xs has the indexes 0 to 1, so this one stops the program","code":"const-index","end_line":2,"end_column":13}]}
```

| Code | What it is about | What to write |
| --- | --- | --- |
| `unused-result` | A call whose result is lost, although it does nothing else or its `bool` tells of a failure | `let short = s.trim()`, `own` if the result has to be freed, or `let _ =` to ignore it |
| `collection-copy` | A change through a copy of a `List`, `Map`, `Heap` or `Builder`, while the original is still used. The copy has a length of its own but the same items | `let ys = &xs`, `*List[int]` for a parameter, `m.at(k)` or `&bags[0]` for one inside another, or `m.set(k, l)` after the change |
| `spawn-dropped` | A thread that nothing joins, alone or in a list, so the end of the program stops it, finished or not | `join(t)`, or `let _ = spawn work()` if it may be stopped |
| `empty-range` | `for i in 5..0` or `for i in len(xs) - 1..=0`, which do not count down | `5..0 by -1`, `len(xs) - 1..=0 by -1` |
| `const-index` | An index that is wrong whatever the items are, such as `xs[len(xs)]` or `xs[-1]` | `xs[len(xs) - 1]` |
| `const-overflow` | A sum or product of constants that wraps in its unsigned type | A wider type, or `(200 + 100) as byte` if it has to wrap |
| `byte-widen` | A sum, product or shift of bytes, which wraps at 256, right inside a conversion to a wider type | `a as int + b as int`, with every operand converted before it is used, or `(a + b) as byte as int` if it has to wrap |
| `loop-change` | A change of a list in the loop over that list, under a condition or where the list may have room for it, when nothing after it leaves the loop | `for i in 0..len(xs)` for a `push`, or the change after the loop |
| `stale-argument` | A `List`, `Map` or `Heap` that is passed by value, although a later argument of the call may change it with a method like `pop` or through a pointer, as in `ids.get(intern(&ids, name))` | `let key = intern(&ids, name)` on a line of its own first |
| `skipped-path` | A mistake with memory in a place that a run may skip. This version makes it an error, so the code does not appear | What the message says |

The message names the form that ends the warning. No comment switches one off. `pylos doc unused-result` explains a code. There are none about the library. Later versions can add codes, so a program without warnings can get one from a newer compiler, while its errors stay the same.

### Repairs

These mistakes have a `fix`. Every other repair that a message names is a suggestion. One that makes a value in new memory names a word for who frees it only where that needs no guess. It says `own` where every later use is an operand, a condition, a loop over it, an index or method that gives a number, `bool` or byte, or an argument of a function that does not keep it: `print`, `println`, `eprint`, `eprintln`, `len`, `concat`, `join`, `clone`, `count`, `sum`, `sort`, `reverse`, and those of `std/io` that take a path or a text. It says `let` or `var` where the same block frees the variable on every path. Everything else can keep the value, as a function or method of the program, also one that has the name of a library method in its header, in any file of the program, a store, a `return`, a field, a thread and an address can. The message then names both words and when each is right. It names a place for a new line only where nothing before the value in its statement calls a function. Where the new line can change something itself, nothing before the value may read a variable either. The name in that line is one that the function does not have and no earlier message gives. A call that makes new memory inside the value gets a line and a name of its own only where `concat`, `join`, `to_upper` or `to_lower` makes a new text from it. A list, for one, keeps it.

| Written | Repair | Not where |
| --- | --- | --- |
| `def f(`, `func f(`, `function f(` | `fn f(` | the line has no `{` or `=>` |
| `fn f() int {`, `fn f(): int {` | `fn f() -> int {` | the word is not a type name |
| `pub fn f`, `pub struct S` | without `pub` | the name starts with `_`, also as in `P._f` |
| `int[]` and `int?` as the type of a parameter, field or result, or in brackets | `[]int`, `?int` | both signs stand there, or a `?`, `*`, `&`, `]` or `as` comes before |
| `List<int>`, `Map<str, int>` | `List[int]`, `Map[str, int]` | the line does not close it |
| `string`, `String`, `double`, `float64`, `int64`, `boolean` as a type | `str`, `float`, `int`, `bool` | |
| `let mut x`, `&mut x` | `var x`, `&x` | |
| `const x = 1` in a function | `let x = 1` | it has a type |
| `var x ?int` | `var x ?int = none` | it is a `let`, or of a type that is not optional |
| `} elif c {` | `} else if c {` | |
| `if c { a }; else { b }` as a value | without the `;` | |
| `loop {`, `for {` | `while true {` | |
| `for i := 0; i < n; i++ {`, also as in C | `for i in 0..n {` | a bound is not a number or a name with `let n = 5` or `let n int = ` above in the same function, the body can change `i`, or it is `var i` |
| `for i in range(n)`, `range(a, b)` | `0..n`, `a..b` | an argument is not an `int`, or there is a step |
| `for i, x in enumerate(xs)` | `for i, x in xs` | `xs` is a `Map` or a `str`, or there is a start |
| `if let Some(v) = x` | `if let v = x` | another pattern is inside |
| `case 1 =>`, `1 -> x` in a `match` | `1 =>` | `case` stands before a name |
| `i++`, `i--` and `++i` as a statement | `i += 1`, `i -= 1` | it is `*p++`, `xs.length++`, `++ i` or `--i`, which starts a comment in some languages |
| `if p->x`, `p->x = 1` | `p.x` | elsewhere it can be a function without a name |
| `Color::Red` | `Color.Red` | the first name is in lower case |
| `Color.Red()` | `Color.Red` | |
| `.5`, and `1.` also at the end of a line | `0.5`, `1.0` | after `..` |
| `'text'`, and `'a'` or `"a"` where the other type belongs | `"text"`, `"a"`, `'a'` | one character of several bytes |
| `# note` | `// note` | no space follows, a value can stand there, as after `return`, or the rest of the line has a bracket without its other one |
| `True`, `False` | `true`, `false` | |
| `f"text"` | `"text"` | the text has a `{` |
| `and` or `or` at the start of a line | at the end of the line above | that line ends in a comment, or not in a value |
| `println!("text")`, `panic!("text")`, `assert!(x)` | without `!` | the text has a `{` or `}`, or there are more values |
| `assert_eq(a, b)` | `assert(a == b)` | the two are not numbers, bools or strs of one type |
| `xs.len()`, `xs.size()`, `xs.length`, also of a `Map` | `len(xs)` | on a `str` only `s.len()`, and never where it is set |
| `xs.is_empty()` | `len(xs) == 0` | |
| `x.is_none()`, `x.is_some()` | `x == none`, `x != none` | `x` is a pointer |
| `s.startsWith(t)`, `s.endswith(t)`, `s.includes(t)` | `s.starts_with(t)`, `s.ends_with(t)`, `s.contains(t)` | there are more arguments |
| `xs.append(x)`, `m.put(k, v)`, `m.contains_key(k)` | `xs.push(x)`, `m.set(k, v)`, `m.has(k)` | the result is used |
| `int(n)`, `float(n)`, `ord(c)` | `n as int`, `n as float`, `c as int` | a value could be lost, `c` is a `str`, or `n` is a character |
| `n * x` with an `int` and a `float`, also `+`, `-` and `/` | `n as float * x` | an `int` belongs there, a shift or bit operator is beside it, or the `int` has a sign such as `-` or `~` |
| `f(xs)` with a `List` for a slice | `f(xs[..])` | it is not a plain argument |

## The test protocol

`pylos test FILE` runs every `test` block of the file, then those of its imports, one after the other, and exits with status 0 only if all of them passed. It prints the failures and one line of totals.

```text
failed: parses a row
  main.pylos:14: assertion failed: len(row) == 3 (2 == 3)
  called from main.pylos:31
  output:
    reading a,b
timed out: waits for the reply
  main.pylos:40: still running after 10 seconds
12 passed, 1 failed, 1 timed out
```

- Each test has a process of its own. A failed assertion, runtime error, crash, stack overflow or endless loop ends that test and no other. A constant or variable changed by one test is unchanged in the next. Files are shared, so give each test its own.
- `--filter TEXT` runs the tests whose name contains the text, with the same case. If there is none, the command fails and lists names.
- `--timeout SECONDS` limits each test, 10 seconds by default. Fractions work.
- A file without tests is a failure, because a run that checked nothing looks like success.
- The output of a failing test, stdout and stderr together, is cut to its last 20 lines and 2,000 bytes. If AddressSanitizer reports a mistake, the start of its report is shown instead. After ten failures only the size is shown. The output of a passing test is not shown.
- Output goes through memory and never to a file. A test that prints more than 64 MB is stopped. A file it writes can reach 256 MB, and it leaves no core dump. Memory is not limited.
- A process that a test starts through C is not stopped with it.
- `--checked` tests the optimized program and keeps every check, also for leaks. Errors name the line, but not the calls that led there. A timeout names only the test.
- `--release` tests the optimized program without these checks, so signed integers wrap. Errors then name only the line that failed, and a crash or timeout only the test.
- `--sanitize` replaces the checks of an ordinary run with those of the C compiler's sanitizers. A wrong use of memory still fails the test, but a test that leaks passes. On Linux, `ASAN_OPTIONS=detect_leaks=1` in the environment makes a leak fail the test, with the status `failed`. Apple's sanitizer cannot look for leaks.

`--json` writes one object to stdout, after the last test.

```json
{"ok":false,"diagnostics":[],"passed":12,"left_out":0,"failures":[{"name":"parses a row","test_line":12,"status":"failed","file":"main.pylos","line":14,"message":"assertion failed: len(row) == 3 (2 == 3)","callers":[{"file":"main.pylos","line":31,"function":null}],"output":"reading a,b\n","output_dropped":0,"ms":0.7}]}
```

| Field | Meaning |
| --- | --- |
| `ok` | Whether at least one test ran and all of them passed |
| `diagnostics` | Empty when the tests ran. If the program does not compile or link, no C compiler starts, there are no tests or no name matches, the object has only `ok`, this field and an empty `warnings`, in the format of `check --json`. |
| `passed`, `left_out` | How many tests passed, and how many `--filter` left out |
| `failures` | One entry for each test that did not pass, with the fields below |
| `test_line` | Where the test starts, in the file that declares it |
| `status` | `failed`, `crashed`, `timed out` or `leaked` |
| `file`, `line` | Where a test failed, in your source and not in the library. If that is unknown, `line` is null. |
| `message` | What went wrong, without the place. It can have several lines, and ends with `... (cut)` beyond 4,000 bytes. |
| `callers` | The calls that led there, the nearest first, each place once and at most eight. `function` is null in the test itself. |
| `output` | What the test wrote, cut as described above. Bytes that are not UTF-8 become U+FFFD. |
| `output_dropped` | How many bytes of it are left out |
| `ms` | Milliseconds from the start of the process to its end |

Later versions can add fields and values of `status`. If the C compiler fails, `diagnostics` says so and the compiler's own report is on stderr.

## The run cache

`pylos FILE` and `pylos test FILE` keep the native program they build. When the generated C, compiler command and related environment settings are unchanged, the next run starts it directly. Imports and the runtime are part of the generated C, so editing any of them causes a rebuild. `pylos run --leaks FILE` starts the same program as `pylos FILE` and only asks it to look for leaks at its end, so it does not compile again. The driver compares the complete key and the program's size on each use.

- Entries live in `$XDG_CACHE_HOME/pylos` or `~/.cache/pylos`. Set `PYLOS_CACHE` to another directory or to `off`. The driver keeps programs in a private `programs` subdirectory. A location you cannot write or do not own disables the cache.
- The cache takes up to 512 MB, which is room for thousands of scripts. Set `PYLOS_CACHE_MB` to another whole number of megabytes. Each new entry is counted, and one that would pass the limit first makes the run drop what was used longest ago, down to three quarters of the limit. So the cache is larger only while programs are compiled, by what those builds need, and when a single program is larger than the limit, since the last one always stays. A build that was killed leaves its files until the next look an hour later.
- Once a day, compiling a script or its tests into the cache also removes entries unused for a week and counts again, for what an older Pylos added. Delete the directory whenever no script is starting.
- An entry has the program and its key, which is the generated C without the runtime. The text of the runtime, about 140 KB, is one file that all entries link to. A small script takes about 60 KB.
- Upgrading the C compiler under the same command does not rebuild existing entries. Clear the cache when you want that.
- `build`, `emit-c` and `--sanitize` never use the cache.

On Linux, scripts and tests that are not optimized are compiled by `clang` if there is one, because it takes about a quarter less work, and by `cc` otherwise. `build`, `--checked`, `--release` and `--sanitize` use `cc`. If `clang` does not work, `cc` takes over and the cache remembers that. Set `CC` to choose the C compiler for everything. It can include a wrapper or options, as in `CC="ccache gcc"`. On macOS, leave it unset unless you need it. With `CC` and `SDKROOT` unset, the driver uses the compiler and SDK of Apple's command line tools. It asks `xcrun` for them when those tools are not installed or `DEVELOPER_DIR` is set.

A cached script replaces the `pylos` process. Signals reach it directly, so a timeout that stops `pylos` also stops the script. With the cache off or with `--sanitize`, the script is a child process. `pylos` passes SIGINT, SIGTERM and SIGHUP on to it and removes the build when it ends. SIGKILL cannot be passed on, so send that to the process group.

## Memory checks

`pylos FILE` and `pylos test FILE` check how the program uses memory, and stop at the first mistake they find. `build`, `emit-c`, `--release` and `--sanitize` leave these checks out. Mistakes that are certain from the text of one function are errors before the program runs, also in `check` and `build`. The reference [lists them](language.md#mistakes-that-check-finds).

`--checked` optimizes and keeps them, for a service that should stop at a mistake instead of continuing with wrong data, or for a test that is slow without optimization:

```sh
pylos build --checked server.pylos
pylos test --checked server.pylos
pylos run --checked --leaks server.pylos
```

Such a program finds what an ordinary run finds, also signed overflow, and reports it with the same file and line, and with the same text except in one case. For an access outside allocated memory, a report says `in C code, often for a wrong pointer` when a function of the C library made the access, and otherwise `Run it with --sanitize to find the cause`. Whether such a function copies a record, compares text or fills memory is up to the C compiler, so these words can differ, and so can the address when several parts of a value are read. A `free` of memory that did not come from `alloc`, such as a local array, ends in the C library too. Both runs stop at its line, one with `stopped by the C library` and the other perhaps with `invalid memory access`. An optimized program does not say `called from`, because an optimizer puts functions into their callers. A stack overflow and a test that ran too long have no line. `--checked` cannot be combined with `--release`, `--debug` or `--sanitize`.

- **Found:** use of freed memory, also of memory from an arena that ended, a free or resize of arena memory by another thread, growth of a collection whose arena ended or runs on another thread, a second or partial `free`, a view of a `List`, `Map` or `Builder` that changed since, a pointer to an entry that a `Map` removed, an access through a pointer outside allocated memory, and a write of up to 15 bytes past a block, at the latest when it is freed, when a test ends or with `--leaks`.
- **Not found:** a read, or a write of zeros, of up to 7 bytes past a block whose size is not a multiple of 8, a write past a block of 16, 32 or another multiple of 16 bytes when no block of that size lies right after it, a pointer that lands in another block, a local used after its function returned, when the compiler did not reject the program (use `--sanitize`), a buffer that your own code fills again, storage from `reserve`, a list after `pop` or `clear` until its next change, a removed map entry of less than 8 bytes, some changes to very large lists, with `--checked` a comparison of text, or its `hash_of`, through a pointer outside allocated memory when the program does not use the result, with `--checked` a write that leaves the same value, as in `p.n += 0`, to memory that can be read but not written, anything two threads do to the same memory at once, also a free by another thread between a check and the access, and what C does.
- In an arena, storage that a `List`, `Map` or `Builder` outgrew is reported as elsewhere. An optimized program stops when a `List`, `Map` or `Builder` needs more storage, or C's `realloc` resizes a block, and the arena that holds it ended or runs on another thread. It does not stop at any other mistake, so a `push` into storage of an arena that ended goes unnoticed when it still fits. There, `free` in an arena does nothing, and only storage that a collection outgrew is used again before the block ends. Put a long loop outside the arena. No run points out an arena that keeps too much.
- After 64 MB of later frees, an old pointer can reach new data without a report.
- The memory of an arena block is never a leak. A test that leaks fails with the status `leaked`. A script may leave memory to the exit, so only `pylos run --leaks` reports it, when `main` returns, with any status, and no thread runs.
- Four programs of the [scorecard](../bench/scorecard) and six small ones took these multiples of the instructions and of the time of `build`. The time compares the shortest of 15 runs on a busy machine:

  | Program | `pylos FILE`, instructions | `build --checked`, instructions | `build --checked`, time |
  | --- | --- | --- | --- |
  | logs | 9.1 | 2.9 | 1.5 |
  | graph | 5.0 | 2.2 | 2.9 |
  | json | 10.7 | 2.9 | 1.7 |
  | parallel | 7.4 | 1.9 | 1.2 |
  | `for i in 0..len(xs) { xs[i].cash += k }` over a million records, with a slice `xs` that is a parameter | 24.6 | 3.2 | 1.7 |
  | the same with a `var xs` or `own xs` | 26.2 | 6.4 | 2.0 |
  | the same with a `List` | 19.8 | 4.6 | 2.0 |
  | `n += m.get(i) else 0` and `m.has(i)` on a `Map` of 500 | 11.2 | 3.2 | 2.1 |
  | `for e in m { m.at(e.key).cash += k }` over a `Map` of a thousand | 15.7 | 5.5 | 4 |
  | `l.push(i)` and `l.pop()` on a `List` | 45.0 | 7.3 | 8 |

  The worst of these is a loop that does little more than change the length of a `List`. Each `push` and `pop` makes several checks, and `build` needs few instructions for them. After it come loops over a `List` or over a slice in a variable that can change, where each access has a check of its own. Of whole programs, those that mostly allocate cost the most time. The half of graph that builds and frees trees took 5 times as long, and the other half 1.4 times. Freed memory waits before it is used again, so new memory is rarely in the cache of the processor.

  Compared with a program that is not optimized either, an ordinary run takes about 1.5 times the instructions. A program with `--checked` takes 2.6 to 2.9 times as long to compile as with `build`.
- A checked program keeps 64 MB of freed memory. C cannot free or resize memory from `alloc`, as `getline` does, and stops the run.

## Debuggers and sanitizer reports

`pylos build --debug` and `--sanitize` record the source line of each statement, so a debugger stops at `main.pylos:9` and a sanitizer report names it. A statement that spans several lines counts as its first, except for the arms of a match. Functions keep their generated names, such as `pyf_total`. Code marked `pylos.h` is the runtime. On macOS a build puts the symbols in `PATH.dSYM` beside the program and replaces an older one there. Keep the two together.

## Editing and running

Use `pylos fmt -` with a buffer on stdin to preview formatting. Only apply its stdout if the buffer version is unchanged. Use `pylos fmt FILE...` to update files in place. It reports a file that it cannot format, updates the others and exits with status 1.

`fmt` keeps the line breaks you wrote and adds the ones that the standard layout needs. A block stays on one line when you wrote it on one with its header, if it holds a single statement with no block or comment in it. That goes for `if`, `while`, `for`, `fn` and `test`, as in `if x == none { return none }`, for an arm of a `match`, as in `Op.Add => { total += n },`, and for the `else` of a `let` or an assignment. An `if` with an `else` stays only if that is true of each of its blocks and all are on the same line, as in `if a { b() } else { c() }`. The same goes for an `if` that gives a value, as in `let x = if a { 1 } else { 2 }`. So does a `struct` or `enum` with commas between its fields or cases, as in `struct Rng { state uint }`. Every other block is spread over several lines, and so is always a block that is a statement of its own. `fmt` never joins lines and has no limit on their length. Where it breaks a line at a `;`, or the line ends there, it drops the `;`.

Where the language takes two spellings, `fmt` writes one of them. Both keep their meaning, and programs with either pass `check`.

| Written | `fmt` writes |
| --- | --- |
| `a && b`, `a \|\| b`, `!a` | `a and b`, `a or b`, `not a` |
| `x := 1` | `var x = 1` |
| `let x: int = 1`, `fn f(x: int)`, `struct P { x: int }` | `let x int = 1`, `fn f(x int)`, `struct P { x int }` |
| `if (x) {`, and the same for `while`, `match` and `for i in (xs) {` | `if x {`. Parentheses stay around a record, a default after `else` and a header over several lines. |
| `f();` at the end of a line or block | `f()` |

The [VS Code extension](../editors/vscode/README.md) does both, and adds highlighting and snippets.

After changing a public function, check each entry point that imports it. The compiler follows imports toward dependencies. It cannot find every caller of a library on disk. Memory checks only see code that runs, so cover pointer code with tests.

Running a script or its tests can read files, overwrite data and call foreign code with the process's privileges. Inspect unfamiliar source and use an isolated environment when appropriate. The language has no execution sandbox.
