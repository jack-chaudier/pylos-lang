# 7. Share work between threads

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

`spawn` starts a named function or method that returns nothing. Its arguments are copied. Slices still point to the original elements. A `join` waits until that worker has finished. Join each handle exactly once before reading its output or leaving the scope where its storage lives.

For six numbers, a sequential loop is simpler and avoids thread startup costs. Try the [million-element version](../../examples/parallel.pylos) to see the same design with heap storage. Change the size to an odd number and update its expected total.

## Start several workers

Keep the handles in an allocation and give each worker its own slot for a result. Add the results after every worker has finished.

```pylos
fn add(values []int, out *int) {
    var sum = 0
    for v in values {
        sum += v
    }
    *out = sum
}

own numbers = alloc(int, 1000)
for i in 0..len(numbers) {
    numbers[i] = i + 1
}
own workers = alloc(thread, 4)
var parts = [0; 4]
let size = len(numbers) / len(parts)
for i in 0..len(parts) {
    workers[i] = spawn add(numbers[i * size..(i + 1) * size], &parts[i])
}
var total = 0
for i, worker in workers {
    join(worker)
    total += parts[i]
}
println(total)
```

```text
500500
```

The length here divides evenly. For any length, make the last worker's slice end at `len(numbers)`.

## What could go wrong?

In the first listing, if the right slice starts at `mid - 1`, both workers write the same element. That is a data race even if both write the same value. Bounds and memory checks cannot see the overlap. The standard library has no locks or channels, so design the parts not to overlap.

The compiler looks for a missing `join` only where a worker uses an `own` value or memory of an `arena`. There it accepts `join(t)` of the variable that keeps the thread, or a loop over all of them as above, on every way out. Elsewhere, keep `spawn` and `join` close together and review early returns.

[← Lists, maps and generics](06-collections.md) · [Book](README.md) · [Next · Check, test and debug →](08-debugging.md)
