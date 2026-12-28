# 8. Check, test and debug

Work from the cheapest check to the most thorough.

```sh
pylos check try.pylos           # errors and warnings, no C compiler
pylos test try.pylos            # run the test blocks and look for leaks
pylos try.pylos                 # run it
pylos build try.pylos           # optimized executable, without memory checks
pylos build --checked try.pylos # optimized executable that keeps them
```

## Read a diagnostic

Try `echo 'let n byte = 256' | pylos check -`. The message says that the literal is out of range for `byte`. The caret points to the literal. Decide whether the number is wrong or the type should hold more.

```pylos
let n u16 = 256
println(n)
```

```text
256
```

A check reports up to three errors for each broken function and 20 in all, so fix them all and check again. An error in syntax, an import or a declaration, such as a constant or a signature, ends that declaration or top-level statement, and the rest is still checked. What uses a name from the broken part is not reported.

Editors and agents can ask for JSON.

```sh
echo 'let x = name' | pylos check --json -
```

```json
{"ok":false,"diagnostics":[{"file":"-","line":1,"column":9,"message":"unknown name 'name'","code":"unknown-name","end_line":1,"end_column":13}],"warnings":[]}
```

The [tooling guide](../tooling.md) describes the fields.

## Warnings and repairs

A warning is about code that is legal and probably not what you meant. The program still runs.

```pylos
let name = "  Ada "
name.trim()
println("[", name, "]")
```

```text
[  Ada ]
```

`pylos check try.pylos` says why the spaces are still there.

```text
try.pylos:2:1: warning: nothing uses the str that this returns, and it does nothing else. Write let result = name.trim() and use result, or let _ = name.trim() if losing it is meant
  |
2 | name.trim()
  | ^
```

`pylos check --strict` exits with status 1 when there is a warning, which suits a script that guards a commit. `pylos doc unused-result` explains the code of a warning, and the [tooling guide](../tooling.md#warnings) lists them all.

Some errors can only be meant one way. `pylos check --fix` repairs those in the file and prints each change. Write a function the way another language would.

```sh
printf 'fn sign(n int) int {\n    if n < 0 {\n        return -1\n    } elif n == 0 {\n        return 0\n    }\n    return 1\n}\n' > try.pylos
pylos check --fix try.pylos
```

```text
try.pylos:1: fn sign(n int) int { -> fn sign(n int) -> int {
try.pylos:4: elif -> else if
repaired 2 errors in try.pylos
```

Every other repair that a message names is a suggestion, and the choice is yours.

## Common compile errors

Messages say `int`, `uint`, `byte` and `float`, even where a program writes `i64`, `u64`, `u8` or `f64`.

| Message | What to do |
| --- | --- |
| `expected bool, found int` | Write a condition such as `count > 0`. |
| `expected i32, found int. i32 cannot hold every int. Use int there, or write n as i32 where the value is sure to fit` | Widen what receives the value, or check its range and convert with `as`. |
| `operator '+' is not defined for ?int. Unwrap it with (value else default) or if let x = value { }` | Unwrap the optional first. |
| `unknown name 'cont', did you mean 'count'?` | Check the spelling and the scope. |
| `'Goal' is in goals.pylos. Add import "goals"` | Add the import. |
| `unknown name 'total', a top-level variable is only visible to top-level statements. Pass it as an argument or declare a const` | Do what it says. |
| `assignment requires a mutable place. Declare it with var` | Change `let` to `var`. |
| `expected []int, found [2]int. Slice it with xs[..]` | Pass `xs[..]`. |
| `slicing an array requires a mutable place. Declare it with var` | Declare the array with `var` before you slice it. |
| `non-exhaustive match, add Goal.Below, or end with '_ => ...'` | Add an arm for each case it names, or a `_` arm. |
| `'laps' is a field of Workout.Swim, but this arm matches Workout.Walk` | Read the field in the arm of its own case. |
| `'f' must return int on every path` | Add a `return` for the remaining path. |

A misspelt `extern` function passes `check`, because Pylos cannot see the C library. The build of a program that calls it then fails in the linker and ends with `native compilation failed`.

## Tests

Put a `test` block beside the code it checks. A test passes when it reaches its end.

```pylos
fn initials(name str) -> str {
    var b = Builder.new()
    for word in name.words() {
        b.add(word[..1])
    }
    return b.take()
}

test "takes the first letter of each word" {
    for name in ["ada lovelace", "  ada   lovelace "] {
        own got = initials(name)
        assert(got == "al", "for the name ", name)
    }
}

println(initials("grace hopper"))
```

```text
gh
```

`pylos test try.pylos` prints `1 passed`. Change `"al"` to `"AL"`, and it prints this instead.

```text
failed: takes the first letter of each word
  try.pylos:12: assertion failed: for the name ada lovelace: got == "AL" ("al" == "AL")
0 passed, 1 failed
```

- Compare values inside the `assert`, because it shows both sides. `assert(ok)` can only say that `ok` was false. Add values after the condition when they help, as in the example.
- Each test runs in its own process. One that crashes or never ends is reported, and the others still run. `--timeout 1` waits one second for each instead of ten.
- A test that passes prints nothing. `print` in a test that fails appears below its message. It takes any value, so `println(goal)` shows a whole record and `println(xs)` every item of a `List`.
- `--filter letter` runs the tests with that text in their name.
- `--json` gives an editor or agent the same facts as [data](../tooling.md#the-test-protocol).

## Runtime errors

A runtime error prints the file and line, then exits with status 1. Unless the program is optimized, the next line lists the calls that led there.

A type check cannot predict the length of a slice. Decide what your program does for empty input.

```pylos
fn first_or_zero(values []int) -> int {
    if len(values) == 0 {
        return 0
    }
    return values[0]
}

var values = [7, 8]
println(first_or_zero(values[..0]))
println(first_or_zero(values[..]))
```

```text
0
7
```

Remove the length test and the first call stops with `runtime error: index 0 is out of bounds for length 0`. The error names the line of the `return`, and below it the line of the call.

| Message | Cause |
| --- | --- |
| `runtime error: index 3 is out of bounds for length 3` | The last index is one less than the length. A slice range has a similar message. |
| `runtime error: Workout.Rest has no field 'laps'` | You read a field of another case. Test with `==` or `match` first. |
| `runtime error: null pointer` | You followed a `null` pointer. |
| `runtime error: 9223372036854775807 + 1 overflows int. ...` | The result does not fit. The rest of the message shows how to wrap on purpose. An optimized program wraps silently, unless you build it with `--checked`. |
| `runtime error: division by zero` | Integer division or remainder by zero. |
| `runtime error: assertion failed: n == 3 (2 == 3)` | An `assert` was false. The values are in parentheses. |
| `runtime error: assertion failed: at < len(xs) (9 < 1), in List.remove (<std/list>:...)` | The library checked an argument. The error starts with your line that called it. |
| `panic: ...` | Your own `panic`. |
| `runtime error: stack overflow. ...` | A function kept calling itself, or holds a large array. |
| `runtime error: invalid memory access at 0x10. ...` | You followed a pointer that is not null but wrong, often to freed memory. See below. An optimized program ends without a message, unless you build it with `--checked`. |

## Memory errors

A run or a test stops at the first one it finds and names the lines. So does a program from `pylos build --checked`. Any other optimized build may crash or print wrong values instead. [Chapter 5](05-memory.md#what-the-compiler-cannot-see) lists what gets through.

- `use of freed memory`: free later, or keep a copy from `concat(s, "")`.
- `stale view`: take the view again after the change, or keep an index.
- `second free of the same memory`: choose one owner. Copies of a `List` share its items.
- `leak`: declare the value on the line it names with `own`, or free it.

[← Threads](07-threads.md) · [Book](README.md) · [Next · Exercises →](09-exercises.md)
