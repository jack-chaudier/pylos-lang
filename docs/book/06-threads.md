# 6. Share work between threads

First draw a boundary through the array. The left worker writes indexes 0 through 2. The right worker writes 3 through 5. Each receives its own view, and neither needs to know about the other.

```pylos
fn fill(items []int, start int) {
    for i in 0..len(items) {
        items[i] = start + i
    }
}

var numbers = [0; 6]
let mid = len(numbers) / 2
let left = spawn fill(numbers[..mid], 1)
let right = spawn fill(numbers[mid..], mid + 1)
join(left)
join(right)

var total = 0
for n in numbers {
    total += n
}
println(total)
```

```text
21
```

`spawn` starts a named function that returns `void`. Its arguments are copied. Slices still point to the original elements. A `join` waits until that worker has finished. Join each handle exactly once before reading its output or leaving the scope where its storage lives.

For six numbers, a sequential loop is simpler and avoids thread startup costs. Try the [million-element version](../../examples/parallel.pylos) to see the same design with heap storage. Change the size to an odd number and update its expected total.

## What could go wrong?

If the right slice starts at `mid - 1`, both workers write the same element. The program has a data race even if both values happen to agree. Bounds checks cannot diagnose that overlap. The compiler also cannot prove every path joins both workers. Keep creation and joining close together, and review all early returns.

[← Memory](05-memory.md) · [Book](README.md) · [Next · Read a diagnostic →](07-troubleshooting.md)
