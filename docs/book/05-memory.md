# 5. Copies, views and owners

Before you call a function, decide whether it needs its own value or a view into yours. Here the original and the slice see a change. The fixed array copy keeps its old value.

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

A slice is a pointer and an element count. The range `1..3` covers indexes 1 and 2. A `let` binding keeps the same view while allowing element writes. You need a mutable fixed array to create this view.

## Accept any length

Keep the allocation in the caller. The function only needs a slice, and the same function works on part of a buffer.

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
```

```text
25
13
```

Allocation fills every byte with zero. The fourth integer starts at zero. Register cleanup immediately against the original `let` binding. A deferred call evaluates its arguments when the block exits and runs in reverse registration order. A panic or fatal error stops the process without running that cleanup.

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

Here `&` takes the address of a mutable value and `*` follows it. A raw pointer carries no length. Use a slice when you need to index a sequence with bounds checks.

| If you have | Who releases it? |
| --- | --- |
| A fixed array or a record | Its enclosing scope manages the value. Any heap data referenced by its fields still needs an owner. |
| The result of `alloc`, `concat`, `format_int`, `format_float`, `stdin` or `read_file` | The owner calls `free` once on the original result. |
| A literal, argument, subslice, `text` or `trim` result | Keep the underlying storage alive. Never free the borrowed result. |

The compiler catches some immediate mistakes such as returning the address of a local variable. It cannot track every alias. A dangling pointer can be non-null and a freed slice can still have a plausible length. Use `./pylos run --sanitize try.pylos` to check exercised paths on a supported toolchain.

[← Organization](04-organization.md) · [Book](README.md) · [Next · Share work between threads →](06-threads.md)
