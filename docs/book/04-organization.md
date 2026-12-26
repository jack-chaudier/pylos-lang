# 4. Organize a program

A record groups values that belong together. An enum names each possible state. Bring them together to classify the readings from chapter 2.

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

fn first_reached(readings []Reading) -> ?str {
    for r in readings {
        if classify(r) == Goal.Reached {
            return r.day
        }
    }
    return none
}

var week = [Reading { day: "Wed", steps: 4100 }, Reading { day: "Thu", steps: 5000 }]
var reached = 0
var missed = 0
for r in week {
    let label = match classify(r) {
        Goal.Below => "keep going",
        Goal.Reached => "goal reached"
    }
    println(r.day, " ", label)
    match classify(r) {
        Goal.Below => missed += 1,
        Goal.Reached => reached += 1
    }
}
println(reached, " reached, ", missed, " missed")
if let day = first_reached(week[..]) {
    println("first: ", day)
}

test "the boundary counts" {
    let r = Reading { day: "Mon", steps: 5000 }
    assert(classify(r) == Goal.Reached)
}
```

```text
Wed keep going
Thu goal reached
1 reached, 1 missed
first: Thu
```

The first `match` produces a value, so its arms must agree on a type. The second stands alone as a statement, and each arm is one statement or a block. `match` must cover every variant. Add a variant and `check` fails until each `match` decides what it means. A final `_ => ...` covers the rest when one fallback suits them all.

An `if` also produces a value when each branch is one value: `let label = if r.steps < 5000 { "keep going" } else { "goal reached" }`. It always needs the `else`.

`first_reached` returns `?str`. Return a plain value when you find one and `none` when you do not. `week` is a `var` because `week[..]` takes a slice of it.

A field that takes a variable of its own name needs no colon. With `let day = "Mon"`, `Reading { day, steps: 5000 }` means `Reading { day: day, steps: 5000 }`. End a record with `..` when the other fields start at zero, as in `Reading { day, .. }`.

## Give a case its own data

A workout is a walk, a swim or a rest day, and each kind needs different details. Put the details in the case.

```pylos
enum Workout {
    Rest,
    Walk(minutes int, steps int),
    Swim(minutes int, laps int)
}

fn describe(w Workout) {
    match w {
        Workout.Rest => println("rest")
        Workout.Walk => println("walked ", w.steps, " steps")
        Workout.Swim => println("swam ", w.laps, " laps")
    }
}

var week = [Workout.Walk(40, 5200), Workout.Rest, Workout.Swim(30, 24)]
week[2].laps += 6
var minutes = 0
for w in week {
    describe(w)
    match w {
        Workout.Walk, Workout.Swim => minutes += w.minutes
        Workout.Rest => {}
    }
}
println(minutes, " minutes")
if week[0] == Workout.Walk {
    println("first a walk of ", week[0].minutes)
}
```

```text
walked 5200 steps
rest
swam 30 laps
70 minutes
first a walk of 40
```

A pattern is just the name of the case. The fields stay on the value, so the arm for `Workout.Walk` reads `w.steps`. Try `w.laps` there and `check` rejects it, because a walk has no laps. Outside a `match`, the program checks the case when it reads the field and stops if it is the wrong one, so test with `==` first.

A walk and a swim both have `minutes`, so they can share an arm that reads it.

## Give a type its own functions

A function named `Type.name` belongs to that type and can be called on its values. A method that changes the value takes a pointer, and the call passes the address for you.

```pylos
struct Counter {
    steps int,
    days int
}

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

Go back to the first listing. Move `Reading`, `Goal`, `classify` and the test into a new file beside `try.pylos` called `goals.pylos`. Put `import "goals"` at the top of `try.pylos`.

```sh
pylos check try.pylos
pylos test try.pylos
pylos try.pylos
```

The checker follows imports, and `test` runs imported tests too. An imported file holds declarations and tests, not statements. A file sees the names of the files it imports, but not what those import. Start a name with `_` to keep it in its file.

## Use a standard module

The standard modules are built into the compiler, and their names need no import. `std/time` handles calendar dates.

```pylos
let due = "2026-03-01".to_date() else {
    panic("not a date")
}
let start = Date { year: 2026, month: 1, day: 1 }
println(due.days() - start.days(), " days")
```

```text
59 days
```

`to_date` returns `none` for text such as `2026-02-30`. `Date.today()` gives the current date in UTC. To time your code, use the built-in `time()`, which returns seconds from an arbitrary start. The [guide](../guide.md#standard-modules) lists every module.

[← Text](03-text.md) · [Book](README.md) · [Next · Copies, views and owners →](05-memory.md)
