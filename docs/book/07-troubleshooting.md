# 7. Read a diagnostic

Try `echo 'let n byte = 256' | ./pylos check -` at the shell. The first line tells you that the literal is out of range for `u8`, the underlying type of `byte`. The caret points to the expression. Decide whether the number is wrong or the type should hold more values.

```pylos
let n u16 = 256
println(n)
```

```text
256
```

An explicit narrowing cast can discard information. Increasing the width preserves the number here.

## Check before indexing

A type check cannot predict the length of every slice. Decide what your program should do for empty input.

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

## Choose the shortest useful check

| Symptom | Action |
| --- | --- |
| Expected `bool` | Write a condition such as `count > 0`. |
| Expected one width, found another | Decide the width of the calculation, then convert with `as` where needed. |
| Unknown name | Check spelling, scope, and the imports of the entry file. |
| Ambiguous import | Use the full filename, for example `import "helpers.pylos"`. |
| Failed lookup of an external symbol | Check the C symbol and linker inputs. Type checking cannot validate a foreign library. |
| Memory error | Reproduce with `./pylos run --sanitize try.pylos`. Check owners, aliases and thread lifetimes. |

The [tooling guide](../tooling.md) shows how an editor or coding agent can use `check --json` and then run the relevant tests. A clean check only establishes the static rules described in the [reference](../language.md).

[← Threads](06-threads.md) · [Book](README.md) · [Next · Exercises →](08-exercises.md)
