# 6. Lists, maps and generics

A buffer from `alloc` has a fixed length. `List` grows as you add to it. `Map` looks values up by key. Both own their storage, so declare them with `own`.

## Grow a list

The type in brackets says what the list holds. `List.new()` takes it from the declared type.

```pylos
own best List[int] = List.new()
for n in [3200, 5400, 2800, 7300] {
    if n >= 5000 {
        best.push(n)
    }
}
println(len(best), " goal days")
best[0] += 100
for n in best {
    println(n)
}
println(best.pop() else 0)
println(len(best))
```

```text
2 goal days
5500
7300
7300
1
```

`best[0]` and `best[..2]` work as they do on a slice. The bounds are those of the items in the list, so after the `pop`, `best[1]` stops the program. `best[..]` passes the items to a function that takes `[]int`. It copies nothing, and neither does `&best[0]`. A later `push` or `remove` ends both, so take a new slice or pointer after a change. Using the old one stops the run with `stale view`.

To count along, write two names: `for i, n in best` gives the position in `i`, from 0, and the item in `n`. It works for arrays, slices and strings too.

When the body changes the item, the item is the element itself, so `for n in best { n += 100 }` raises every number in `best`. So does `for entry in counts { entry.value = 0 }` for a map. Such a loop is short for one over the indexes that changes `best[i]`. If you remove items in it, an index can be out of bounds.

A list passed to a function by value shares its items. The function can read and change them, but only a `*List[int]` lets it add or remove some.

## Count word frequencies

`counts.at(word)` returns a pointer to the count, adding a zero for a new word. `counts.get(word)` returns `?int` and adds nothing. A key is not a position, so there is no `counts[word]`. A map keeps its keys in the order they arrived, and `for word, count in counts` visits them in that order. With one name, `for entry in counts` gives `entry.key` and `entry.value`. `counts.remove(word)` leaves the others in order. The loop may remove keys but not add any.

```pylos
fn count_words(s str, counts *Map[str, int]) {
    for word in s.words() {
        *counts.at(word) += 1
    }
}

fn more_frequent(a MapEntry[str, int], b MapEntry[str, int]) -> bool => a.value > b.value

fn report(s str) {
    own counts Map[str, int] = Map.new()
    count_words(s, &counts)
    own entries = counts.entries()
    sort_by(entries, more_frequent)
    for entry in entries {
        println(pad(entry.key, -5), pad(entry.value, 3))
    }
}

fn main() -> int {
    if argc() == 0 {
        report("to be or not to be\n")
        return 0
    }
    own input = io_read(arg(0)) else {
        eprintln("cannot read ", arg(0))
        return 2
    }
    report(input)
    return 0
}

test "repeated words add up" {
    own counts Map[str, int] = Map.new()
    count_words("a b a", &counts)
    assert(counts.get("a") == 2 and counts.get("c") == none)
}
```

```text
to     2
be     2
or     1
not    1
```

`pad` lines up the columns. A negative width puts the spaces after the text.

`sort_by` takes the name of a function that says whether its first argument comes before its second. Here a word comes first when it has the larger count. Sorting is stable, so words with equal counts keep their order. `counts.entries_by_value()` copies and sorts in one call, with equal counts in ascending order of their words. For plain numbers or strings in ascending order, `sort(xs)` needs no function.

The keys are views into `input`. The map does not copy them, so `input` must live at least as long as the map. Here the map is freed when `report` ends, before `main` frees the text.

## Build a string

`concat` allocates a new string every time. A `Builder` appends to one buffer. Both take the same values as `print`. `clear` empties a builder and keeps the storage for the next text.

```pylos
own line = Builder.new()
for word in ["blue", "green", "red"] {
    if len(line) > 0 {
        line.add(", ")
    }
    line.add(word)
}
println(line.view())
line.clear()
line.add("average ", fixed(2.0 / 3.0, 2), " of ", 3)
println(line.view())
```

```text
blue, green, red
average 0.67 of 3
```

`fixed(x, 2)` writes a float with two decimal places. It works only inside `print`, `concat` and `add`, and there is nothing to free. `view()` borrows the builder's buffer. Do not keep it past the next change. To keep the text, `line.take()` hands it over as a string that you free.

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

Structs take parameters the same way, as in `struct Pair[A, B] { left A, right B }`. `std/math` already has `min` and `max` for two values and `sum` for a slice.

[← Memory](05-memory.md) · [Book](README.md) · [Next · Share work between threads →](07-threads.md)
