# Pylos in one page

Pylos is a statically typed language that compiles to native code through C. Memory is managed by hand. Failure is an optional value. There are no classes, closures, exceptions, garbage collector, string interpolation, truthiness, ternary, `++` or implicit conversions.

## Loop

```sh
pylos check --json FILE   # types only
pylos FILE ARGS...        # run without optimizing, cached when unchanged
pylos test FILE           # run the test blocks, also those in imports
pylos run --sanitize FILE # find invalid memory use, not races. Also for test and build
pylos fmt FILE            # format in place
pylos build FILE -o PATH  # optimized executable
# leaks on Linux, then on macOS, where an optimized build can hide them
ASAN_OPTIONS=detect_leaks=1 pylos run --sanitize FILE
pylos build --debug FILE -o app && leaks --atExit -- ./app
```

`check` reports up to 20 errors, one per function, so fix them all and check again. A syntax, import, constant or signature error is reported alone.

`test` runs each test in its own process, so a crash or an endless loop stops only that one. It prints the failures, then a count. It fails if there are no tests. `--filter TEXT` picks tests by name, `--timeout SECONDS` replaces the limit of 10 for each, and `--json` gives the status, line, message, callers and output of each test that did not pass.

An error names the line and, unless the program is optimized, the calls that led there.

## A complete program

```pylos
import "std/io"
import "std/map"
import "std/sort"
import "std/text"

fn count_words(s str, counts *Map[str, int]) {
    for row in s.lines() {
        for word in row.words() {
            *counts.at(word) += 1
        }
    }
}

fn main() -> int {
    if argc() == 0 {
        eprintln("usage: words FILE")
        return 2
    }
    let s = io_read(arg(0)) else {
        eprintln("cannot read ", arg(0))
        return 2
    }
    defer free(s) // runs last, because the keys of counts are slices of s
    var counts Map[str, int] = Map.new()
    defer counts.free()
    count_words(s, &counts)
    let entries = counts.entries()
    defer free(entries)
    let order = alloc(int, len(entries))
    defer free(order)
    for i in 0..len(entries) {
        order[i] = -entries[i].value // negated, for descending order
    }
    sort_by(order, entries)
    for entry in entries {
        println(pad(entry.key, -12), pad(entry.value, 6))
    }
    return 0
}

test "counts across lines" {
    var counts Map[str, int] = Map.new()
    defer counts.free()
    count_words("b a\r\nb", &counts)
    assert(counts.get("b") == 2 and len(counts) == 2)
}
```

A file has either top-level statements or `fn main`, never both. `main` takes no parameters and returns nothing, `i32` or `int`. Functions cannot see top-level variables, only `const`.

## Syntax

```pylos
const masks [2]byte = [0x0f, 0xf0] // file level, cannot call a function
let fixed = 7 // immutable
var count i32 = 0 // mutable, the type follows the name
count += 1
var grid [4]int = [0; 4] // fixed array, copied on assignment
let part = grid[1..3] // []int slice, shares storage, also [1..] and [..3]
part[0] = 9
if fixed > 5 and not (count == 0) {
    println("yes")
} else {
    println("no")
}
for i in 0..4 {
    print(grid[i], " ")
}
for i in 6..=0 by -2 {
    print(i, " ")
}
while count < 10 { // also while let x = f() { }, which stops at none
    count += 4
}
for item in grid { // also a slice, List, Map or iterator, or a str byte by byte
    print(item, " ")
}
let size = match fixed {
    0 => "none",
    7 => "seven",
    _ => "many"
}
println(size)
let name = "pylos"
if name[0] == 'p' and name[1..3] == "yl" and name < "z" {
    println(len(name))
}
```

- Types: `int` (i64), `uint` (u64), `byte` (u8), `i8 i16 i32 u16 u32`, `float` (f64), `f32`, `bool`, `str`, `thread`, `[]T`, `[N]T`, `*T`. N is a literal.
- Widths never mix. Convert with `x as float`. A `bool` or an enum without fields converts to an integer, and nothing converts to an enum. Only a literal takes the width beside it. A named value does not, so write `const port i32 = 80`. An index must be `int`. A shift count has the type of the value it shifts. Write `1.0` for a float.
- `+ - *` wrap. Integer division by zero or overflow, a shift out of range and a bad index into an array, slice or `str` stop the program in every build.
- `let c = 'a'` makes an `int`. Write `let c byte = 'a'`. Escapes are `\n \r \t \0 \\ \" \' \xNN`.
- Logic is written `and`, `or` and `not`. `and` and `or` short-circuit. Other operators and precedence follow C, so write `(x & 4) != 0`. `as` binds tighter than `*`. Strings compare by bytes. `+` does not join strings.
- `match` must cover every case or end with `_`. An arm takes one pattern or several, as in `1, 2 => ...`. A pattern can be a string or a `const`. In a statement, an arm is one statement or a block: `Op.Add => { total += n }, _ => return`. `if` is only a statement. A function needs `return`.
- `fn f(x int) -> int => x * 2` returns an expression. Parameters are immutable. Functions are not values.
- `enum Color { Red, Green }` defines `Color.Red`. Such enums and bytes print as numbers, and `4.0` prints as `4`.
- A parameter `[]T` also accepts an array literal, as in `total([1, 2, 3])`, which lasts until the enclosing block ends. An array variable needs `xs[..]` and must be a `var`, even if it is only read.
- Records name every field: `Point { x: 1, y: 2 }`. `p.x` also works through a pointer. `&v` needs a `var`.
- A statement ends at the line break, except inside `(` or `[` and after an operator. `test` is a keyword.
- `defer call(...)` runs at the end of the block, the last one first. It evaluates its arguments then, after the return value.

## Enums with fields

```pylos
enum Shape {
    Empty, // a zeroed Shape is the first case
    Circle(radius float),
    Box(width float, height float)
}

fn area(s *Shape) -> float => match s {
    Shape.Empty => 0.0,
    Shape.Circle => 3.14 * s.radius * s.radius,
    Shape.Box => s.width * s.height
}

var s = Shape.Box(2.0, 3.0)
s.width += 1.0
if s == Shape.Box { // compares only the case
    println(s.height, " ", area(&s))
}
s = Shape.Empty
```

A pattern is the name of a case and binds nothing. Read the fields on the value, as in `s.radius`. In an arm, a field that its cases lack fails `check`. Anywhere else, reading a field of another case stops the program. Store a call result with `let` before reading its fields. Cases can share a field, as in `Login(name str), Logout(name str)`, and then `Event.Login, Event.Logout => println(e.name)`. A case holds its own enum through `*T`, `List[T]` or `[]T`. `enum Result[T] { Ok(value T), Error(message str) }` is generic. Whole values cannot be compared, printed or hashed. A pointer to a field dies when the case changes.

## Optionals

`?T` is a `T` or `none`. A `T` converts to `?T` by itself.

```pylos
import "std/text"

struct User {
    name str,
    age ?int
}

fn next_age(u User) -> ?int {
    let age = u.age else { // a block must leave: return, break, continue or panic
        return none
    }
    return age + 1
}

let ann = User { name: "Ann", age: "41".to_int() }
if let age = next_age(ann) {
    println(age)
}
var port = "x".to_int() else 0 // a default value has no braces
port = "y".to_int() else 8080 // assignment takes a default or a leaving block too
println(port, " ", ("7".to_int() else 0) + 1, " ", "x".to_int() == none)
```

## Memory

- Free each result marked **owned** below once. Call `free()` on each `List`, `Map` and `Builder`. Everything else borrows: slicing, `text`, `trim`, `split`, `lines` and `view` never copy. `concat(s, "")` does.
- A borrowed value, such as `xs[a..b]` or `&xs[i]`, dies when its owner is freed, grown or reused. The usual mistake is a `Map` with string keys sliced from a file, line buffer or `Builder` that is freed or cleared first. `check` passes, and the program prints wrong results with status 0. `--sanitize` finds freed memory, not reused memory.
- `push`, `set`, `at` and `add` can move the contents, so earlier views and pointers into them die too. Never add to a list inside a `for` over it. Link items by index, not by pointer.
- A `List` passed by value shares its items, like a slice, so `xs[i] = v` changes the caller's list. `push` needs a `*List[T]`. `xs[i]` works on both.
- `data(alloc(Node, 1))` is a `*Node` to one zeroed `Node`. `free(p)` releases it. Null is checked, the bounds of `p[i]` are not. Write `&p[i]`, not `p + i`.
- An assignment evaluates its value, then its target, so `xs[0] = grow(&xs)` is safe and `n += f(&n)` keeps the change `f` made.
- A stack overflow stops with status 1. Look for endless recursion.

## Generics

```pylos
struct Pair[A, B] {
    left A,
    right B
}

fn swap[A, B](p Pair[A, B]) -> Pair[B, A] => Pair { left: p.right, right: p.left }

let p = swap(Pair { left: 1, right: "one" })
println(p.left, " ", p.right)
```

Type arguments appear only in types. Calls infer them from their arguments or the expected type, as in `var xs List[int] = List.new()`.

## Built-in functions

| Call | Result |
| --- | --- |
| `print(...)`, `println(...)` | Write values in order, with no separators or `{}` placeholders. Records, arrays, slices and optionals cannot be printed. |
| `eprint(...)`, `eprintln(...)` | The same on stderr, unbuffered |
| `concat(...)` | The same as an **owned** `str`. `b.add(...)` appends to a `Builder`. |
| `fixed(x, 2)`, `pad(value, width)` | Only inside the calls above, with nothing to free. `fixed` writes a float with 2 decimal places. `pad` puts spaces before any value, even `fixed(x, 2)`, or after it for a negative width. `pad(7, 2, '0')` writes `07`. |
| `len(x)`, `argc()`, `arg(i)` | Length, argument count and argument, without the program name |
| `stdin()`, `format_int(n)`, `format_float(x, places)` | An **owned** `str` |
| `read_file(path)`, `write_file(path, s)`, `parse_int(s)` | Stop the program on failure. `read_file` is **owned**. Prefer `io_read`, `io_write` and `to_int`. |
| `alloc(T, n)`, `free(x)` | An **owned** zeroed `[]T`. `free` takes the original slice, `str` or pointer, never a part of it. |
| `text(bytes)`, `data(slice)`, `view(p, n)`, `sizeof(T)` | Borrow `[]byte` as `str`, a slice or `str` as pointer, a pointer as slice. Size in bytes. |
| `hash_of(x)` | A `uint` hash of a string, integer, bool or enum without fields |
| `assert(cond)`, `assert(cond, ...)`, `panic(msg)` | Stop with status 1 and a source line on stderr. A failed `assert` shows the part that was false and its values, so write `assert(a == b)`. What follows the condition is printed too, as in `assert(ok, "row ", i)`, and evaluated only then. |
| `spawn f(...)`, `join(t)` | Run a void function on a thread, then wait for it. There are no locks. |
| `time()`, `sleep(s)` | Seconds as `float`, only for elapsed time |

## Methods

```pylos
struct Counter {
    count int
}

fn Counter.new() -> Counter => Counter { count: 0 }
fn Counter.add(c *Counter, n int) {
    c.count += n
}
fn int.is_even(n int) -> bool => n % 2 == 0

var c = Counter.new()
c.add(4)
println(c.count, " ", c.count.is_even())
```

`value.name(args)` passes the value as the first argument, or its address when the method takes a pointer, which needs a `var`. Generic methods look like `fn List.push[T](xs *List[T], item T)`.

A type whose `view` method returns a slice or `str` works with `x[i]`, `x[a..b]`, `len(x)` and `for`. A type whose `next` method returns an optional works with `for`.

## Standard modules

| Import | Adds |
| --- | --- |
| `std/text` | On `str`: `s.trim()` of spaces, tabs and line ends, `s.starts_with(p), s.ends_with(p), s.contains(p), s.find(p) -> ?int, s.to_int() -> ?int, s.to_float() -> ?float`. `s.split(','), s.lines(), s.words()` go in a loop, as in `for line in s.lines()`, or in a `var` to call `it.next() -> ?str`. `split` keeps empty pieces. Lines end at `\n` or `\r\n`, and a final one adds no empty line. On `byte`, for ASCII: `is_digit is_letter is_space to_lower`. `Builder` makes strings: `Builder.new()`, `b.add(...)`, `b.add_byte(c)` for a character, `b.view() -> str`, `b.clear()` to reuse it, `b.take() -> str` (**owned**, leaves it empty), `b.free()`. |
| `std/list` | `List[T]`: `List.new(), xs.push(x), xs[i], xs[i] = v, xs[i].field += 1, &xs[i], xs[a..b], len(xs), for x in xs, xs.pop() -> ?T, xs.insert(at, x), xs.remove(at) -> T, xs.reserve(n), xs.clear(), xs.free()`. `xs[..]` or `xs.view()` is a `[]T`. |
| `std/map` | `Map[K, V]` in insertion order: `Map.new(), m.set(k, v), m.get(k) -> ?V, m.has(k), len(m), m.free()`, `m.remove(k) -> ?V` (the last entry takes its place), `m.at(k) -> *V` (adds a zero), `for e in m` with `e.key` and `e.value`. There is no `m[k]`. `m.view()` is a `[]Entry[K, V]`, where changing a key or the order breaks the map unchecked, and `m.entries()` is an **owned** copy to sort. String keys are borrowed. Not for keys chosen by an attacker. |
| `std/sort` | `sort(slice)` ascending, for numbers and `str`, `sort_by(keys, values)` reorders both by key, `reverse(slice)`. Sorting is stable. For two orders, sort by the less important key first. |
| `std/io` | `io_read(path) -> ?str` (**owned**, `none` for a directory), `io_read_line() -> ?str` (a line of standard input, each one **owned**), `io_write(path, s) -> bool, io_env(name) -> ?str` (borrowed), `io_flush() -> bool`. Output to a pipe is held until the buffer fills or the program ends, so a server must flush. |
| `std/time` | `unix_time() -> int` seconds since 1970, `Date.today()` in UTC, `Date` with `year`, `month` and `day`, `d.days() -> int` since 1970 to compare or subtract, `Date.from_days(n)`, `s.to_date() -> ?Date` for a real date, exactly `YYYY-MM-DD`, `b.add_date(d)` on a `Builder` |
| `std/math` | `min(a, b), max(a, b), clamp(x, low, high), gcd(a, b)`. On `float`: `x.sqrt() x.abs() x.floor() x.ceil() x.sin() x.cos() x.exp() x.log() x.pow(y)`. |

`to_int` and `to_float` return `none` unless the entire string is a number in range, so trim it first. Both accept `+5` and `007`, not `0xff` or `1_000`. `to_float` also accepts `.5` and `1e3`, not `inf`.

`import "helpers"` loads `helpers.pylos` beside the importer. All files share one namespace, and `std/map` takes the name `Entry`. Import what each file uses, or it fails `check` alone.

## C functions

`extern fn exit(code i32)` declares a C function. This one ends the program from any depth, writes held output and skips `defer`. libc, libm and pthreads are linked. C `int` is `i32` and `char *` is `*byte`. A missing pointer is `null`, not `none`. `p as *int` casts it. A `struct` has the layout of the same C struct, so pass `&record`. Callbacks and variadic functions such as `printf`, `open` and `fcntl` are not supported. A `str` has no terminating zero. Pass `data(s)` and `len(s)` separately, or `data("literal\0")` as a C string. `data("")` is null.
