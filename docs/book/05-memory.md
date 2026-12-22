# 5. Copies, views and owners

Pylos has no garbage collector. Before you call a function, decide whether it needs its own value or a view into yours. Here the original and the slice see a change. The fixed array copy keeps its old value.

```pylos
var values = [2, 4, 6, 8]
let copy = values
let middle = values[1..3]
middle[0] = 10
println(values[1], " ", copy[1], " ", middle[0])
```

```text
10 4 10
```

`values` has the type `[4]int`, a fixed array of exactly four integers. It is copied on assignment, calls and returns. A slice is a pointer and an element count. The range `1..3` covers indexes 1 and 2. A `let` slice keeps the same view but still allows element writes. Slicing a fixed array needs a `var`, even if the slice is only read.

## Allocate and release

`alloc` makes a zeroed buffer whose size can be decided while the program runs. Register its cleanup on the next line.

```pylos
fn sum(values []int) -> int {
    var total = 0
    for x in values {
        total += x
    }
    return total
}

let buffer = alloc(int, 4)
defer free(buffer)
buffer[0] = 12
buffer[1] = 8
buffer[2] = 5
println(sum(buffer))
println(sum(buffer[1..3]))
println(sum([1, 2, 3]))
```

```text
25
13
6
```

`defer` runs its call when the enclosing block ends, in reverse order of registration. A panic or runtime error stops the process without running it.

The literal in `sum([1, 2, 3])` needs no `free`, but it lasts only until the block ends. A function that keeps its argument for longer needs a buffer from `alloc`.

## Pass an address

```pylos
fn increment(p *int) {
    *p += 1
}

var count = 9
increment(&count)
println(count)
```

```text
10
```

`&` takes the address of a `var` and `*` follows it. A pointer carries no length, so use a slice for a sequence that needs bounds checks.

## Who releases it?

| If you have | Who releases it? |
| --- | --- |
| A fixed array or a record | The language. Heap data that its fields refer to still needs an owner. |
| The result of `alloc`, `concat`, `stdin`, `io_read`, `io_read_line`, `Map.entries` or `Builder.take` | The owner calls `free` once on the original result. |
| A `List`, `Map` or `Builder` | The owner calls its `free` method, as in `defer xs.free()`. |
| A literal, argument, subslice, `text` or `trim` result | Keep the original storage alive. Never free the view. |

## What the compiler cannot see

It rejects the obvious mistakes, such as `free("text")` or returning a view of a local array. It does not track every alias. This program frees a buffer and then reads it.

```sh
cat > try.pylos <<'END'
let buffer = alloc(int, 2)
free(buffer)
println(buffer[0])
END
./pylos check try.pylos
./pylos try.pylos
```

`check` passes. The run stops and names all three lines.

```text
try.pylos:3: runtime error: use of freed memory
  16 bytes allocated at try.pylos:1, freed at try.pylos:2
```

It also catches a second `free` and a view of a list, map or builder that has changed since. A test that leaves memory behind fails. For a script, use `./pylos run --leaks try.pylos`.

Only code that runs is checked, and never in an optimized build. Some mistakes get through, such as a buffer that your own code fills again. The [tooling guide](../tooling.md#memory-checks) lists them.

[← Organization](04-organization.md) · [Book](README.md) · [Next · Lists, maps and generics →](06-collections.md)
