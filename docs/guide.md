# Pylos in one page

Pylos is a small, statically typed language that compiles to native code through C. Memory is managed by hand. There are no classes, methods, closures, generics, exceptions, string interpolation or garbage collector.

## Loop

```sh
pylos check --json FILE   # types only, a few ms, first error as JSON on stdout
pylos FILE ARGS...        # compile and run, cached when unchanged
pylos test FILE           # run test blocks in the file and its imports
pylos run --sanitize FILE # find memory errors
pylos fmt FILE            # format in place
pylos build FILE -o PATH  # optimized executable
```

## A complete program

```pylos
import "std/strings"

const limit = 3

enum Kind { Blank, Word }
struct Tally { lines int, words int }

fn classify(line str) -> Kind {
    if len(trim(line)) == 0 {
        return Kind.Blank
    }
    return Kind.Word
}

fn add(t *Tally, line str) {
    t.lines += 1
    t.words += match classify(line) {
        Kind.Blank => 0,
        Kind.Word => 1,
    }
}

fn main() -> int {
    if argc() > limit {
        println("usage: tally [LINE...]")
        return 2
    }
    var t = Tally { lines: 0, words: 0 }
    for i in 0..argc() {
        add(&t, arg(i))
    }
    println(t.lines, " lines, ", t.words, " with text")
    return 0
}

test "blank lines are not words" {
    assert(classify(" \t") == Kind.Blank)
}
```

A file has either top-level statements or `fn main`, never both. `main` takes no parameters and returns nothing, `i32` or `int`. Top-level variables are invisible inside functions. Pass them as arguments or use `const`.

## Syntax

```pylos
let fixed = 7                    // immutable
var count i32 = 0                // mutable, the type follows the name
count += 1
let ratio = (fixed as float) / 2.0
var grid [4]int = [0; 4]         // fixed array, copied on assignment
let part = grid[1..3]            // []int slice, shares storage
part[0] = 9
if fixed > 5 and not (count == 0) {
    println("yes")
} else {
    println("no")
}
for i in 0..4 { print(grid[i], " ") }
for i in 6..=0 by -2 { print(i, " ") }
for item in grid { print(item, " ") }
while count < 3 { count += 1 }
let size = match fixed { 0 => "none", 7 => "seven", _ => "many" }
println(size)
```

- Types: `int` (i64), `uint` (u64), `byte` (u8), `i8 i16 i32 u16 u32`, `float` (f64), `f32`, `bool`, `str`, `thread`, `[]T`, `[N]T`, `*T`. N is a literal.
- Widths never mix. Convert with `as`. A literal takes the width beside it, but `1` is never a float. Write `1.0`. `+ - *` wrap. Integer division by zero, division overflow and shifts out of range stop the program.
- `'a'` is a byte. `"a"` is a string. Escapes are `\n \r \t \0 \\ \" \' \xNN`.
- `match` is an expression and must cover every case or end with `_`. Arms are expressions. `if` is a statement.
- `fn f(x int) -> int => x * 2` is a one-expression function. Parameters are immutable. Functions are not values.
- Records name every field: `Point { x: 1, y: 2 }`. `p.x` also works through a pointer. `&v` needs a `var`.
- `defer call(...)` runs at the end of the block and evaluates its arguments then.
- Conditions must be `bool`. There is no truthiness, `++`, ternary or implicit conversion.

## Built-in functions

| Call | Result |
| --- | --- |
| `print(...)`, `println(...)` | Write values with no separators. Records, arrays and slices cannot be printed. |
| `len(x)`, `argc()`, `arg(i)` | Length, argument count, argument. The program name is excluded. |
| `stdin()`, `read_file(path)`, `concat(a, b)`, `format_int(n)` | A new `str`. Free it. |
| `write_file(path, s)` | Replace a file |
| `parse_int(s)` | An `int`. Stops the program on bad input, so validate first when input is untrusted. |
| `alloc(T, n)`, `free(x)` | A zeroed `[]T`. Free the original once, never a literal, argument or subslice. |
| `text(bytes)`, `data(slice)`, `view(p, n)`, `sizeof(T)` | `[]byte` to `str`, slice to pointer, pointer to slice, size in bytes |
| `assert(cond)`, `panic(msg)` | Stop with status 1 and a source line on stderr |
| `spawn f(...)`, `join(t)` | Run a void function on a thread, then wait for it |
| `time()`, `sleep(s)` | Seconds as `float` |

`import "std/math"` adds `min max clamp gcd`. `import "std/strings"` adds `starts_with ends_with find contains is_space trim`. `import "helpers"` loads `helpers.pylos` beside the importer. All imports share one namespace.

Declare C functions with `extern fn sqrt(x float) -> float`. libc, libm and pthreads are linked. A `str` is not NUL-terminated.

## Growable buffer

```pylos
struct Buffer { items []int, count int }

fn push(b *Buffer, item int) {
    if b.count == len(b.items) {
        let bigger = alloc(int, 2 * b.count + 8)
        for i in 0..b.count {
            bigger[i] = b.items[i]
        }
        free(b.items)
        b.items = bigger
    }
    b.items[b.count] = item
    b.count += 1
}

var b = Buffer { items: alloc(int, 8), count: 0 }
for i in 0..100 { push(&b, i * i) }
println(b.count, " ", b.items[99])
free(b.items)
```
