# 2. Loops and types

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

Use `let` by default and `var` where a value changes. A condition must be a `bool`, so write `count > 0` rather than `count`. The loop variable `n` holds a copy of each count.

## Keep the fraction, then test it

Integer division drops the fraction. To keep it, convert both sides with `as`. Types never convert by themselves.

The parameter type `[]int` is a slice, a view of any number of integers. An array literal can be passed straight in. To pass an array held in a variable, write `steps[..]`. A slice could write into the array, so that array must be a `var`.

```pylos
fn average(values []int) -> float {
    var total = 0
    for value in values {
        total += value
    }
    return (total as float) / (len(values) as float)
}

var steps = [3200, 5400, 2800, 5000, 7300, 4700, 6600]
println(average(steps[..]))
println(average([7, 2, 9, 5]))

test "the fraction survives" {
    assert(average([1, 2]) == 1.5)
}
```

```text
5000
5.75
```

A `test` block holds checks. `pylos try.pylos` skips it. `pylos test try.pylos` runs it. `assert` stops the test when its condition is false and shows the values. Change `1.5` to `2.0` and read the message.

## Repeat until something is true

Use `while` when you do not know the number of passes. `break` leaves a loop and `continue` starts the next pass. A range can step down with `by`.

```pylos
var total = 0
var days = 0
while total < 20000 {
    total += 4500
    days += 1
}
println(days, " days")

for n in 9..=1 by -2 {
    if n == 5 {
        continue
    } else if n < 3 {
        break
    }
    println(n)
}
```

```text
5 days
9
7
3
```

## Choose a width

Whole numbers default to the signed 64-bit `int`. A `byte` holds 0 to 255. A literal must fit its type. Arithmetic on a `byte` or another unsigned type wraps at the edge. On an `int` or another signed type it stops the program there, unless the program is optimized without `--checked`.

```pylos
var level byte = 255
level += 1
println(level as int)
let wide = 300
println(wide as byte as int)
```

```text
0
44
```

Casting to a narrower type drops the high bits. A `byte` can stand for a character or a number, so `println(level)` is an error that asks which one you mean. Try `var level byte = 256` and run `pylos check try.pylos` to see that an out-of-range literal is an error.

[← First program](01-first-program.md) · [Book](README.md) · [Next · Text and bad input →](03-text.md)
