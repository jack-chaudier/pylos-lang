# 4. Organize a program

A record groups values that belong together. An enum gives a name to each possible state. Bring them together to classify a reading from chapter 2.

```pylos
struct Reading {
    day str
    steps int
}

enum Goal {
    Below,
    Reached
}

fn classify(r Reading) -> Goal {
    if r.steps >= 5000 {
        return Goal.Reached
    }
    return Goal.Below
}

let today = Reading { day: "Thu", steps: 5000 }
let label = match classify(today) {
    Goal.Below => "keep going",
    Goal.Reached => "goal reached",
}
println(today.day, " ", label)

test "the boundary counts" {
    let r = Reading { day: "Mon", steps: 5000 }
    assert(classify(r) == Goal.Reached)
}
```

```text
Thu goal reached
```

A match can produce a value, and then all arms must agree on its type. It can also stand alone as a statement with a block in each arm. Cover every variant here so a new enum variant forces you to decide what it means. A final `_ => ...` covers any remaining cases when the same fallback makes sense for all of them.

## Give a type its own functions

A function named after a type can be called on its values. A method that changes the value takes a pointer, and the call passes the address for you.

```pylos
struct Counter { steps int, days int }

fn Counter.add(c *Counter, steps int) {
    c.steps += steps
    c.days += 1
}

fn Counter.average(c Counter) -> int => c.steps / c.days

var week = Counter { steps: 0, days: 0 }
week.add(4200)
week.add(5800)
println(week.average())
```

```text
5000
```

`week` is a `var` because `add` changes it.

## Split the file

Move `Reading`, `Goal`, `classify` and its test to a neighboring file called `goals.pylos`. Leave the statements beginning with `let today` through `println` in `try.pylos` and put `import "goals"` at the top.

```sh
./pylos check try.pylos
./pylos test try.pylos
./pylos try.pylos
```

The checker visits the entire graph. The test command runs imported tests too. Regular execution runs the entry program. Imported modules can contain declarations and tests. Each module loads once, and names are shared across modules. Pick distinct names.

## Use a standard module

```pylos
import "std/math"

let divisor = gcd(18, 12)
println(18 / divisor, "/", 12 / divisor)
```

```text
3/2
```

You can read [std/math](../../std/math.pylos) in a single sitting. The standard modules are embedded in the compiler, so an import needs no network or package installation.

[← Text](03-text.md) · [Book](README.md) · [Next · Copies, views and owners →](05-memory.md)
