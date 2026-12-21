# 2. Make a useful tool

You have seven daily step counts. How many days reached 5,000 steps, and what was the average? Start by walking over the values once.

```pylos
let steps = [3200, 5400, 2800, 5000, 7300, 4700, 6600]
var total = 0
var reached = 0
for n in steps {
    total += n
    if n >= 5000 {
        reached += 1
    }
}
println("Goal days: ", reached)
println("Average: ", total / len(steps))
```

```text
Goal days: 4
Average: 5000
```

Use `let` by default and `var` where a value changes. Conditions have type `bool`. A new block gives you a fresh scope. The iteration variable `n` holds a copy of each count.

## Keep the fraction

Integer division drops the fractional part toward zero. Choose floating-point division explicitly by converting both operands. The parameter type `[4]int` means exactly four integers.

```pylos
fn average(values [4]int) -> float {
    var total = 0
    for value in values {
        total += value
    }
    return (total as float) / (len(values) as float)
}

println(average([7, 2, 9, 5]))
```

```text
5.75
```

Fixed arrays copy when passed to a function. [Chapter 5](05-memory.md) shows how to accept different lengths and share storage.

## Choose a width

Ordinary integers default to signed 64-bit `int`. A byte holds values from 0 to 255. Pylos checks a literal against the chosen width, then arithmetic wraps at that width. See what happens at the edge.

```pylos
var level byte = 255
level += 1
println(level)
for n in 5..=1 by -2 {
    println(n)
}
```

```text
0
5
3
1
```

Try changing the initial value to 256. Run `./pylos check try.pylos` to see the difference between an out-of-range literal and an operation that wraps.

[← First program](01-first-program.md) · [Book](README.md) · [Next · Work with text →](03-text.md)
