# 8. Exercises and solutions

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

The standard module already has a general `clamp`. Read its source and find the extra condition it checks.

</details>

## 2. Count readings above a threshold

Accept a slice of any length and count values strictly greater than five. Include an empty slice in your test.

<details>
<summary>Show one solution</summary>

```pylos
fn count_large(values []int) -> int {
    var count = 0
    for value in values {
        if value > 5 {
            count += 1
        }
    }
    return count
}

var values = [2, 7, 6, 5, 9]
println(count_large(values[..]))

test "empty input" {
    var a = [1]
    assert(count_large(a[..0]) == 0)
}
```

```text
3
```

</details>

## 3. Find the first negative value

Return its index, or −1 when there is no negative value. Try a negative number at the first position and another at the last position.

<details>
<summary>Show one solution</summary>

```pylos
fn first_negative(values []int) -> int {
    for i in 0..len(values) {
        if values[i] < 0 {
            return i
        }
    }
    return -1
}

var values = [3, 4, -5]
println(first_negative(values[..]))

test "first and missing" {
    var a = [-1, 3]
    assert(first_negative(a[..]) == 0)
    assert(first_negative(a[1..]) == -1)
}
```

```text
2
```

</details>

To go further, follow [the Pylos scanner](../../bootstrap/lexer.pylos) from its bottom loop into `scan`. Predict the token boundaries of `1..=3` and check them with `echo '1..=3' | ./pylos bootstrap/lexer.pylos`.

[← Diagnostics](07-troubleshooting.md) · [Book](README.md) · [Language reference →](../language.md)
