# 9. Exercises and solutions

Try each problem in a fresh `try.pylos`. Run it, add a test for one edge case, then compare your answer. Each solution is a complete program.

## 1. Clamp a reading

Keep a value between 0 and 10 using only `min` and `max` from `std/math`. Predict the results for −4, 6 and 14.

<details>
<summary>Show one solution</summary>

```pylos
import "std/math"

fn bounded(n int) -> int => min(10, max(0, n))

for n in [-4, 6, 14] {
    println(bounded(n))
}

test "endpoints stay fixed" {
    assert(bounded(0) == 0)
    assert(bounded(10) == 10)
}
```

```text
0
6
10
```

The standard module already has a general `clamp`. Read [its source](../../std/math.pylos) and find the extra condition it checks.

</details>

## 2. Find the first negative value

Return its index, or `none` when there is no negative value. Try a negative number at the first position and at the last.

<details>
<summary>Show one solution</summary>

```pylos
fn first_negative(values []int) -> ?int {
    for i in 0..len(values) {
        if values[i] < 0 {
            return i
        }
    }
    return none
}

if let at = first_negative([3, 4, -5]) {
    println(at)
}

test "first and missing" {
    assert(first_negative([-1, 3]) == 0)
    assert(first_negative([3]) == none)
}
```

```text
2
```

A result of `-1` would also work, but then nothing makes the caller check for it.

</details>

## 3. Sum a line of numbers

Add the comma-separated integers in a string. Return `none` if any field is not a number. Allow spaces around each field.

<details>
<summary>Show one solution</summary>

```pylos
import "std/text"

fn sum_line(line str) -> ?int {
    var total = 0
    var fields = line.split(',')
    while let field = fields.next() {
        let n = field.trim().to_int() else {
            return none
        }
        total += n
    }
    return total
}

println(sum_line("4, 5, 6") else 0)

test "one bad field spoils the line" {
    assert(sum_line("4,x") == none)
    assert(sum_line("") == none)
}
```

```text
15
```

An empty string has one empty field, which is not a number.

</details>

## 4. Find the first repeated word

Return the first word that appears a second time. Use a `Map`.

<details>
<summary>Show one solution</summary>

```pylos
import "std/map"
import "std/text"

fn first_repeat(s str) -> ?str {
    var seen Map[str, bool] = Map.new()
    defer seen.free()
    var words = s.words()
    while let word = words.next() {
        if seen.has(word) {
            return word
        }
        seen.set(word, true)
    }
    return none
}

println(first_repeat("one two three two one") else "none")

test "no repeat" {
    assert(first_repeat("a b c") == none)
}
```

```text
two
```

The result is a view into `s`, not into the map, so it stays valid after the map is freed.

</details>

## 5. Fill a caller's builder

Write numbers into a `Builder` separated by semicolons. The caller owns the builder and reuses it.

<details>
<summary>Show one solution</summary>

```pylos
import "std/text"

fn join_numbers(out *Builder, values []int) {
    out.clear()
    for i in 0..len(values) {
        if i > 0 {
            out.add_byte(';')
        }
        out.add_int(values[i])
    }
}

var out = Builder.new()
defer out.free()
join_numbers(&out, [1, 2, 3])
println(out.view())
join_numbers(&out, [40])
println(out.view())
```

```text
1;2;3
40
```

</details>

To go further, read [the word counter in the guide](../guide.md#a-complete-program), which adds a `LIMIT` argument to the program from chapter 6.

[← Debugging](08-debugging.md) · [Book](README.md) · [Language reference →](../language.md)
