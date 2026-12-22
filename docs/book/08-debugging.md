# 8. Check, test and debug

Work from the cheapest check to the most thorough.

```sh
./pylos check try.pylos           # types and imports, no C compiler
./pylos test try.pylos            # run the test blocks
./pylos try.pylos                 # run it
./pylos test --sanitize try.pylos # find invalid memory use in the tests
./pylos build try.pylos           # optimized executable
```

## Read a diagnostic

Try `echo 'let n byte = 256' | ./pylos check -`. The message says that the literal is out of range for `u8`, the type behind `byte`. The caret points to the literal. Decide whether the number is wrong or the type should hold more.

```pylos
let n u16 = 256
println(n)
```

```text
256
```

A check reports one error for each broken function, up to 20, so fix them all and check again. An error in syntax, an import, a constant or a signature is reported alone.

Editors and agents can ask for JSON.

```sh
echo 'let x = name' | ./pylos check --json -
```

```json
{"ok":false,"diagnostics":[{"file":"-","line":1,"column":9,"message":"unknown name 'name'"}]}
```

The [tooling guide](../tooling.md) describes the fields.

## Common compile errors

Messages say `int`, `uint`, `byte` and `float`, even where a program writes `i64`, `u64`, `u8` or `f64`.

| Message | What to do |
| --- | --- |
| `expected bool, found int` | Write a condition such as `count > 0`. |
| `expected i32, found int. i32 cannot hold every int. Use int there, or write n as i32 where the value is sure to fit` | Widen what receives the value, or check its range and convert with `as`. |
| `operator '+' is not defined for ?int. Unwrap it with (value else default) or if let x = value { }` | Unwrap the optional first. |
| `cannot print ?int, which may be none. Unwrap it first, as in if let x = value { ... }` | Do what it says. |
| `cannot print Point. Print its parts` | Print a record's fields one by one. |
| `unknown name 'cont', did you mean 'count'?` | Check the spelling and the scope. |
| `unknown name 'Map'. Add import "std/map"` | Add the import. |
| `unknown name 'total', a top-level variable is only visible to top-level statements. Pass it as an argument or declare a const` | Do what it says. |
| `assignment requires a mutable place. Declare it with var` | Change `let` to `var`. |
| `expected []int, found [2]int. Slice it with xs[..]` | Pass `xs[..]`. |
| `slicing an array requires a mutable place. Declare it with var` | Declare the array with `var` before you slice it. |
| `non-exhaustive match, add Goal.Below, or end with '_ => ...'` | Add an arm for each case it names, or a `_` arm. |
| `'laps' is a field of Workout.Swim, but this arm matches Workout.Walk` | Read the field in the arm of its own case. |
| `'f' must return int on every path` | Add a `return` for the remaining path. |
| `ambiguous import 'helpers', include the file extension` | Write `import "helpers.pylos"`. |

A misspelt `extern` function passes `check`, because Pylos cannot see the C library. The build then fails in the linker and ends with `native compilation failed`.

## Tests

Put a `test` block beside the code it checks. A test passes when it reaches its end.

```pylos
import "std/text"

fn initials(name str) -> str {
    var b = Builder.new()
    for word in name.words() {
        b.add(word[..1])
    }
    return b.take()
}

test "takes the first letter of each word" {
    for name in ["ada lovelace", "  ada   lovelace "] {
        let got = initials(name)
        defer free(got)
        assert(got == "al", "for the name ", name)
    }
}

println(initials("grace hopper"))
```

```text
gh
```

`./pylos test try.pylos` prints `1 passed`. Change `"al"` to `"AL"`, and it prints this instead.

```text
failed: takes the first letter of each word
  try.pylos:15: assertion failed: for the name ada lovelace: got == "AL" ("al" == "AL")
0 passed, 1 failed
```

- Compare values inside the `assert`, because it shows both sides. `assert(ok)` can only say that `ok` was false. Add values after the condition when they help, as in the example.
- Each test runs in its own process. One that crashes or never ends is reported, and the others still run. `--timeout 1` waits one second for each instead of ten.
- A test that passes prints nothing. `print` in a test that fails appears below its message.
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
| `runtime error: 9223372036854775807 + 1 overflows int. ...` | The result does not fit. The rest of the message shows how to wrap on purpose. An optimized program wraps silently. |
| `runtime error: division by zero` | Integer division or remainder by zero. |
| `runtime error: assertion failed: n == 3 (2 == 3)` | An `assert` was false. The values are in parentheses. |
| `runtime error: assertion failed: at < xs.count (9 < 1), in List.remove (<std/list>:52)` | The library checked an argument. The error starts with your line that called it. |
| `panic: ...` | Your own `panic`. |
| `runtime error: invalid or out-of-range decimal integer` | `parse_int` got bad text. Use `to_int` to handle it. |
| `runtime error: stack overflow` | A function kept calling itself, or holds a large array. |
| `runtime error: invalid memory access at 0x10` | You followed a pointer that is not null but wrong, often to freed memory. See below. An optimized program ends without a message. |
| `runtime error: cannot open 'name': ...` | `read_file` failed. Use `io_read` to handle it. |

## Memory errors

A dangling pointer or a second `free` may crash, print wrong values or appear to work. Run it again with `--sanitize`, then check the owners, aliases and thread lifetimes from [chapter 5](05-memory.md). The sanitizer ignores leaks by default. On Linux, `ASAN_OPTIONS=detect_leaks=1` reports them. On macOS, run `./pylos build --debug try.pylos -o app && leaks --atExit -- ./app`.

[← Threads](07-threads.md) · [Book](README.md) · [Next · Exercises →](09-exercises.md)
