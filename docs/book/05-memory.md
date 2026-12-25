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

`alloc` makes a zeroed buffer whose size can be decided while the program runs. Declare it with `own`, and its block releases it.

```pylos
fn sum(values []int) -> int {
    var total = 0
    for x in values {
        total += x
    }
    return total
}

own buffer = alloc(int, 4)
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

`own` frees the value when the enclosing block ends, also when a `return` or `break` leaves it early. A panic or runtime error stops the process without that. An `own` variable can be changed like a `var`, but not replaced by another value. To free a value before the function goes on, put `{` and `}` around the lines that use it. They make a block of their own.

The literal in `sum([1, 2, 3])` needs no `free`, but it lasts only until the block ends. A function that keeps its argument for longer needs a buffer from `alloc`.

## Hand it to the caller

A `return` of the variable itself passes the value on, and nothing is freed. The caller then owns it.

```pylos
fn squares(count int) -> []int {
    own result = alloc(int, count)
    own scratch = alloc(int, count)
    for i in 0..count {
        scratch[i] = i + 1
        result[i] = scratch[i] * scratch[i]
    }
    return result
}

own first = squares(3)
println(first[0], " ", first[1], " ", first[2])
```

```text
1 4 9
```

`scratch` is freed when `squares` returns, and `first` at the end of the script. `return result[1..]` would be an error, because the slice points into a buffer that is freed.

## Run something at the end

`defer` runs any call when the block ends. Use it for work other than one `free`, such as freeing what a list of slices holds.

```pylos
fn free_rows(rows [][]int) {
    println("freeing ", len(rows), " rows")
    for row in rows {
        free(row)
    }
}

own rows = alloc([]int, 2)
defer free_rows(rows)
for i in 0..len(rows) {
    rows[i] = alloc(int, i + 1)
}
println(len(rows[1]))
```

```text
2
freeing 2 rows
```

`own` and `defer` run in reverse order, the last one first. So `free_rows` still finds the rows, and then `rows` itself is freed.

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
| The result of `alloc`, `concat`, `stdin`, `io_read`, `io_read_line`, `Map.entries` or `Builder.take` | `own` frees it at the end of the block. After `let`, call `free` once on the original result. |
| A `List`, `Map` or `Builder` | `own`, or a call of its `free` method, as in `xs.free()`. Free what its items own first, as in `free_all(xs[..])` or `m.free_values()`. |
| Anything allocated in an `arena` block | The block, at its end. |
| A literal, argument, subslice, `text` or `trim` result | Keep the original storage alive. Never free the view. |

## Release everything at once

A block of work often makes many small things and needs none of them afterwards. An arena block owns all of them.

```pylos
// Add the longest word of each line to lengths, as a number.
fn measure(text str, lengths *List[int]) {
    for line in text.lines() {
        arena {
            var words Map[int, List[str]] = Map.new()
            var longest = 0
            for word in line.words() {
                words.at(len(word)).push(word)
                if len(word) > longest {
                    longest = len(word)
                }
            }
            lengths.push(longest)
            println(concat(longest, " letters: "), words.at(longest)[0])
        }
    }
}

own lengths List[int] = List.new()
measure("a small part\nof everything", &lengths)
println(lengths[0] + lengths[1])
```

```text
5 letters: small
10 letters: everything
15
```

The map, the lists in it and the text from `concat` have no `free` and no `own`. All of it goes at the end of each pass, also after a `return`, `break` or `continue`. The one thing that needs a `free` in an arena is text that `take()` gives you from a `Builder` or `JsonWriter` made before the block, because its storage lies outside.

`lengths` is declared outside, so its storage is outside too and lasts. A `List`, `Map` or `Builder` has its storage where it is itself: in a variable with the arena that runs at the declaration, in an item or a field with the memory that holds it. So the lists in a map from outside last as well. Take results out like this, as plain values in a collection from outside. A `str` or slice made inside is gone after the block. The compiler rejects the clear cases, such as `return concat(longest, "")` in the arena, and a checked run reports the others.

## What the compiler cannot see

It rejects a mistake that one function shows for certain, such as `free("text")`, a use of `buffer` after `free(buffer)`, or returning a view of a local array. It does not look into the functions that you call. This program reads a buffer that a function has freed.

```sh
cat > try.pylos <<'END'
fn finish(items []int) {
    free(items)
}
let buffer = alloc(int, 2)
finish(buffer)
println(buffer[0])
END
pylos check try.pylos
pylos try.pylos
```

`check` passes. The run stops and names all three lines.

```text
try.pylos:6: runtime error: use of freed memory
  16 bytes allocated at try.pylos:4, freed at try.pylos:2
```

It also catches a second `free` and a view of a list, map or builder that has changed since. A test that leaves memory behind fails. For a script, use `pylos run --leaks try.pylos`.

Only code that runs is checked. An optimized build has the checks only with `pylos build --checked`, which makes it slower. Some mistakes get through, such as a buffer that your own code fills again. The [tooling guide](../tooling.md#memory-checks) lists them.

[← Organization](04-organization.md) · [Book](README.md) · [Next · Lists, maps and generics →](06-collections.md)
