# 6. Lists, maps and generics

A buffer from `alloc` has a fixed length. `List` grows as you add to it. `Map` looks values up by key. Both own their storage, so each needs `free`.

## Grow a list

The type in brackets says what the list holds. `List.new()` takes it from the declared type.

```pylos
import "std/list"

var best List[int] = List.new()
defer best.free()
for n in [3200, 5400, 2800, 7300] {
    if n >= 5000 {
        best.push(n)
    }
}
println(best.count, " goal days")
for n in best.view() {
    println(n)
}
println(best.pop() else 0)
println(best.count)
```

```text
2 goal days
5400
7300
7300
1
```

`view()` is a slice of the elements and copies nothing. A later `push` can move the elements, so take a new view after you add.

## Count word frequencies

`counts.at(word)` returns a pointer to the count, adding a zero for a new word. `counts.get(word)` returns `?int` and adds nothing. A map keeps its keys in the order they arrived.

```pylos
import "std/io"
import "std/map"
import "std/sort"
import "std/text"

fn count_words(s str, counts *Map[str, int]) {
    var words = s.words()
    while let word = words.next() {
        *counts.at(word) += 1
    }
}

fn report(s str) {
    var counts Map[str, int] = Map.new()
    defer counts.free()
    count_words(s, &counts)
    let entries = counts.entries()
    defer free(entries)
    let order = alloc(int, len(entries))
    defer free(order)
    for i in 0..len(entries) {
        order[i] = -entries[i].value
    }
    sort_by(order, entries)
    for entry in entries {
        println(entry.key, " ", entry.value)
    }
}

fn main() -> int {
    if argc() == 0 {
        report("to be or not to be\n")
        return 0
    }
    let input = io_read(arg(0)) else {
        eprintln("cannot read ", arg(0))
        return 2
    }
    defer free(input)
    report(input)
    return 0
}

test "repeated words add up" {
    var counts Map[str, int] = Map.new()
    defer counts.free()
    count_words("a b a", &counts)
    assert(counts.get("a") == 2 and counts.get("c") == none)
}
```

```text
to 2
be 2
or 1
not 1
```

`sort_by` puts both slices in ascending order of the first. Negating the counts puts the largest first. Sorting is stable, so words with equal counts keep their order.

The keys are views into `input`. The map does not copy them, so `input` must live at least as long as the map. Here `report` frees the map before `main` frees the text.

## Build a string

`concat` allocates a new string every time. A `Builder` appends to one buffer. `clear` empties it and keeps the storage for the next text.

```pylos
import "std/text"

var line = Builder.new()
defer line.free()
for word in ["blue", "green", "red"] {
    if line.count > 0 {
        line.add(", ")
    }
    line.add(word)
}
println(line.view())
line.clear()
line.add("average ")
line.add_float(2.0 / 3.0, 2)
println(line.view())
```

```text
blue, green, red
average 0.67
```

`view()` borrows the builder's buffer. Do not keep it past the next change.

## Write one function for many types

`List` and `Map` are generic, and your functions can be too. Name the type parameters in brackets. The compiler infers them at each call and checks the body for each type you use.

```pylos
fn largest[T](items []T) -> ?T {
    if len(items) == 0 {
        return none
    }
    var best = items[0]
    for item in items {
        if item > best {
            best = item
        }
    }
    return best
}

println(largest([3, 9, 4]) else 0)
println(largest(["pear", "fig"]) else "nothing")
```

```text
9
pear
```

Structs take parameters the same way, as in `struct Pair[A, B] { left A, right B }`. `std/math` already has `min` and `max` for two values.

[← Memory](05-memory.md) · [Book](README.md) · [Next · Share work between threads →](07-threads.md)
