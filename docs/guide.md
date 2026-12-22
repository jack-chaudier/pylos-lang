# Pylos in one page

Pylos is a statically typed language that compiles to native code through C. Memory is managed by hand. Failure is an optional value. There are no classes, closures, exceptions, garbage collector, interpolation, truthiness, ternary, `++` or implicit conversions.

## Loop

```sh
pylos doc NAME            # exact behavior and ownership. Ask before writing a probe. Also doc FILE
pylos check --json FILE   # types only
pylos FILE ARGS...        # run with memory checks, cached when unchanged
pylos run --leaks FILE    # also fail on memory never freed
pylos test FILE           # run the test blocks, also those in imports. A leak fails
pylos fmt FILE            # format in place
pylos build FILE -o PATH  # optimized executable, without memory checks
```

`check` reports up to 20 errors, one per function. A syntax, import, constant or signature error is reported alone.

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

fn more(a MapEntry[str, int], b MapEntry[str, int]) -> bool => a.value > b.value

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
    sort_by(entries, more)
    for entry in entries {
        println(pad(entry.key, -12), pad(entry.value, 6))
    }
    return 0
}
```

A file has either top-level statements or `fn main`, never both. `main` takes no parameters and returns nothing, or a status from 0 to 255 as `i32` or `int`. Functions cannot see top-level variables, only `const`.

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
for i in 6..=0 by -2 {
    print(i, " ")
}
while count < 10 { // also while let x = f() { }, which stops at none
    count += 4
}
for item in grid { // also a slice, List, Map or iterator, or a str byte by byte
    print(item, " ")
}
let name = "pylos"
println(name[1..3] == "yl" and name[0] < 'z', " ", len(name))
let size = match len(name) { 0 => "none", 1, 2 => "short", _ => "long" }
println(size)
```

- Types: `int` (i64), `uint` (u64), `byte` (u8), `i8 i16 i32 u16 u32`, `float` (f64), `f32`, `bool`, `str`, `thread`, `[]T`, `[N]T`, `*T`. N is a literal.
- Widths never mix. Convert with `x as float`. A `bool` or an enum without fields converts to an integer, and nothing converts to an enum. Only a literal takes the width beside it. A named value does not, so write `const port i32 = 80`. An index must be `int`. A shift count can be any integer, and the result has the type of the left side. Write `1.0` for a float.
- Signed `+ - *` stop on overflow, or wrap in an optimized program. Unsigned always wraps. Integer division by zero, a shift out of range and a bad index stop every build.
- `let c = 'a'` makes a `byte`, so `s[0] == c` works. `'a' + n` takes the type of `n`. A byte wraps at 256, so write `(c - 'a') as int * 26`. Escapes are `\n \r \t \0 \\ \" \' \xNN`.
- Logic is written `and`, `or` and `not`. `and` and `or` short-circuit. Other operators and precedence follow C, so write `(x & 4) != 0`. `as` binds tighter than `*`. Strings compare by bytes. `+` does not join strings.
- `match` must cover every case or end with `_`. An arm takes one pattern or several, as in `1, 2 => ...`. A pattern can be a string or a `const`. In a statement, an arm is one statement or a block: `Op.Add => { total += n }, _ => return`. `if` is only a statement. A function needs `return`.
- `fn f(x int) -> int => x * 2` returns an expression. Parameters are immutable. Functions are not values.
- `enum Color { Red, Green }` defines `Color.Red`. It prints as `Red`, and `4.0` as `4`. A byte `c` prints with `c as int`, or as a character with `s[i..i + 1]` or `pad("", 1, c)`.
- A parameter `[]T` also accepts an array literal, as in `total([1, 2, 3])`, which lasts until the enclosing block ends. An array variable needs `xs[..]` and must be a `var`, even if it is only read.
- Records name every field: `Point { x: 1, y: 2 }`. `p.x` also works through a pointer. `&v` needs a `var`.
- A statement ends at the line break, except inside `(` or `[` and after an operator. `test`, `try`, `yield`, `none` and `in` are keywords.
- Everything runs from left to right, except that an assignment runs its value before its target, and `x[f()]` reads `x` after `f`.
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
```

A pattern is the name of a case and binds nothing. Read the fields on the value, as in `s.radius`. In an arm, a field that its cases lack fails `check`. Anywhere else, reading a field of another case stops the program. Store a call result with `let` before reading its fields. Cases can share a field, and `Event.Login, Event.Logout => println(e.name)` reads it. A case holds its own enum through `*T`, `List[T]` or `[]T`. Whole values cannot be compared, printed or hashed. A pointer to a field dies when the case changes.

## Optionals

`?T` is a `T` or `none`. A `T` converts to `?T` by itself.

```pylos
import "std/text"

fn half(s str) -> ?int {
    let n = s.to_int() else return none // also break, continue or a block that leaves
    return n / 2
}

if let n = half("8") {
    println(n)
}
var port = "x".to_int() else 0 // a default value has no braces
port = "y".to_int() else 8080 // assignment takes all these forms too
println((half("9") else port) + 1)

test "half" {
    assert(half("8") == 4 and half("x") == none)
}
```

## Failures with a reason

`none` and `false` give no reason. When the caller needs one, return an enum, or an **owned** `?str` if there is no value to return.

```pylos
import "std/io"
import "std/text"

enum Result[T] {
    Ok(value T),
    Error(message str) // owned, so whoever handles it frees it
}

fn load_port(path str) -> Result[int] {
    let s = io_read(path) else return Result.Error(concat("cannot read ", path))
    defer free(s)
    let port = s.trim().to_int() else return Result.Error(concat("not a port: ", s))
    return Result.Ok(port)
}

fn save_next(path str) -> ?str {
    let port = load_port(path)
    if port == Result.Error {
        defer free(port.message)
        return concat("no port: ", port.message)
    }
    let s = concat(port.value + 1)
    defer free(s)
    if not io_write(path, s) {
        return concat("cannot write ", path)
    }
    return none
}

if let reason = save_next("/none/port") {
    println(reason)
    free(reason)
}
```

To pass a failure on as another `Result`, write `return Result.Error(port.message)`. Ignoring an optional, an enum or a `bool` of the library, as from `io_read` or `io_flush()`, fails `check`. `let _ = io_flush()` does it on purpose. A plain `xs.pop()` or `m.remove(k)` is fine. When a failure would leave a half-built `List` behind, let the caller own it with `defer xs.free()` and pass `&xs`.

## Memory

- Free each result marked **owned** below once. Call `free()` on each `List`, `Map` and `Builder`. Everything else borrows: slicing, `text`, `trim`, `split`, `lines` and `view` never copy. `concat(s, "")` does.
- A borrowed value, such as `xs[a..b]` or `&xs[i]`, lasts until its owner is freed or, for a collection, until something is added or removed, also inside a `for` over it. Only a `Map` lets its loop remove keys, and `m.at(k)` lasts while others are removed. The usual mistake is a `Map` with string keys sliced from a line buffer or `Builder` that is then cleared. Link items by index, not by pointer.
- A run stops at most of these mistakes and names the lines. `check` and optimized builds do not, so test first. Races and a buffer that your own code fills again always get through. A view of a local array after its function returned needs `--sanitize`.
- A `List` passed by value shares its items, like a slice, so `xs[i] = v` changes the caller's list. `push` needs a `*List[T]`. `xs[i]` works on both.
- `data(alloc(Node, 1))` is a `*Node` to one zeroed `Node`. `free(p)` releases it. Null is checked, the bounds of `p[i]` are not. Write `&p[i]`, not `p + i`.

## Generics

Structs, enums and functions take types, as in `struct Pair[A, B] { left A, right B }` and `fn left[A, B](p Pair[A, B]) -> A => p.left`. Type arguments appear only in types. Calls infer them from their arguments or the expected type, as in `var xs List[int] = List.new()`.

## Built-in functions

| Call | Result |
| --- | --- |
| `print(...)`, `println(...)` | Write values in order, with no separators or `{}` placeholders. Records, arrays, slices and optionals cannot be printed. |
| `eprint(...)`, `eprintln(...)` | The same on stderr, unbuffered |
| `concat(...)` | The same as an **owned** `str`. `b.add(...)` appends to a `Builder`. |
| `fixed(x, 2)`, `pad(value, width)` | Only inside the calls above, with nothing to free. `fixed` writes a float with 2 decimal places. `pad` puts spaces before any value, even `fixed(x, 2)`, or after it for a negative width. `pad(7, 2, '0')` writes `07`. |
| `len(x)`, `argc()`, `arg(i)`, `stdin()` | Length, argument count, argument without the program name, and all of standard input as an **owned** `str` |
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

var c = Counter.new()
c.add(4)
println(c.count)
```

`value.name(args)` passes the value as the first argument, or its address when the method takes a pointer, which needs a `var`. `fn int.even(n int) -> bool` adds a method to `int`, and `fn List.push[T](xs *List[T], item T)` is generic.

A type whose `view` method returns a slice or `str` works with `x[i]`, `x[a..b]`, `len(x)` and `for`. `for` also works with a `next` that takes a pointer and returns an optional, not of that same pointer type, or with a `view` that returns such an iterator. If `x` has a `len` method, `len(x)` calls that.

## Standard modules

| Import | Adds |
| --- | --- |
| `std/text` | On `str`: `s.trim()` of ASCII whitespace, `s.starts_with(p), s.ends_with(p), s.contains(p), s.find(p) -> ?int, s.to_int() -> ?int, s.to_float() -> ?float`. `s.split(','), s.lines(), s.words()` go in a loop, as in `for line in s.lines()`, or in a `var` to call `it.next() -> ?str`. `split` keeps empty pieces. Lines end at `\n` or `\r\n`, and a final one adds no empty line. On `byte`, for ASCII: `is_digit is_letter is_space to_lower`. `Builder` makes strings: `Builder.new()`, `b.add(...)`, `b.add_byte(c)` for a character, `b.view() -> str`, `b.clear()` to reuse it, `b.take() -> str` (**owned**, leaves it empty), `b.free()`. |
| `std/list` | `List[T]`: `List.new(), xs.push(x), xs[i], xs[i] = v, xs[i].field += 1, &xs[i], xs[a..b], len(xs), for x in xs, xs.pop() -> ?T, xs.insert(at, x), xs.remove(at) -> T, xs.reserve(n), xs.truncate(n), xs.clear(), xs.free()`. `xs[..]` or `xs.view()` is a `[]T`. |
| `std/map` | `Map[K, V]` in insertion order: `Map.new(), m.set(k, v), m.get(k) -> ?V, m.has(k), len(m), m.clear(), m.free()`, `m.remove(k) -> ?V`, `m.at(k) -> *V` (adds a zero), `for e in m` with copies in `e.key` and `e.value`. The loop may remove keys and change values with `set`, but not add a key. There is no `m[k]`. `var it = m.view()`, a `MapView[K, V]`, then `it.next()` gives the oldest entry. `m.entries()` is an **owned** `[]MapEntry[K, V]` to sort. String keys are borrowed. Not for keys chosen by an attacker. |
| `std/sort` | `sort(slice)` ascending, for numbers and `str`. `sort_by(slice, before)` takes the name of a function that says whether its first argument comes first, as `more` does above. It is false for equal items. Both are stable. `reverse(slice)`. |
| `std/io` | `io_read(path) -> ?str` (**owned**, `none` for a directory), `io_read_line() -> ?str` (a line of input, **owned**), `io_write(path, s) -> bool, io_env(name) -> ?str` (borrowed), `io_flush() -> bool`. A server must flush, because output to a pipe is held back. |
| `std/json` | `json_parse(s) -> JsonDoc` copies `s`. The document is `JsonDoc.Ok` with `doc.root`, or `JsonDoc.Error` with `doc.line`, `doc.column` and `doc.message`. Call `doc.free()` either way. A `Json` value is one of `Json.Null`, `Json.Bool`, `Json.Number`, `Json.String`, `Json.Array` and `Json.Object`, for `==` and `match`. `v.get("key")` and `v.at(0)` give a `Json`, or `Json.Null` when nothing is there, so they chain. `v.to_int(), v.to_float(), v.to_bool(), v.to_str() -> ?str, v.to_array() -> ?[]Json, v.to_object() -> ?[]JsonEntry` with `e.key` and `e.value` are `none` for any other kind. `JsonWriter` makes JSON from your own data, always valid: `JsonWriter.new()` or `JsonWriter.pretty()`, `w.object()` and `w.array()` until `w.end()`, `w.key("id").add(7)`, `w.add(x)` for a string, number, bool or `Json`, `w.view() -> str`, `w.take() -> str` (**owned**), `w.free()`. |
| `std/time` | `unix_time() -> int` seconds since 1970, `Date.today()` in UTC, `Date` with `year`, `month` and `day`, `d.days() -> int` since 1970, `Date.from_days(n)`, `s.to_date() -> ?Date` for a real date, exactly `YYYY-MM-DD`, `b.add_date(d)` on a `Builder` |
| `std/math` | `min(a, b), max(a, b), clamp(x, low, high), gcd(a, b)`. On `float`: `x.sqrt() x.abs() x.floor() x.ceil() x.sin() x.cos() x.exp() x.log() x.pow(y)`. |

`to_int` and `to_float` return `none` unless the entire string is a number in range, so trim it first. Both accept `+5` and `007`, not `0xff` or `1_000`. `to_float` also accepts `.5` and `1e3`, not `inf`.

```pylos
import "std/json"

let doc = json_parse("{\"user\": {\"name\": \"Ada\"}, \"scores\": [3, 4]}")
defer doc.free()
if doc == JsonDoc.Error {
    eprintln(doc.line, ":", doc.column, ": ", doc.message)
    return
}
let level = doc.root.get("user").get("level").to_int() else 1 // missing, or not an integer
let scores = doc.root.get("scores").to_array() else return
var total = level
for score in scores {
    total += score.to_int() else return
}
var w = JsonWriter.new()
defer w.free()
w.object()
w.key("name").add(doc.root.get("user").get("name"))
w.key("totals").array()
w.add(total)
w.end()
w.end()
println(w.view())
```

`import "helpers"` loads `helpers.pylos` beside the importer. A file sees its own names and those of the files it imports, not what those import, except that a type brings the methods declared beside it. Write names alone, `parse(s)` and not `helpers.parse(s)`. A name that starts with `_`, also of a field, stays in its file. Two files can each have a `helper`, but using a name that two imports share is an error, and so is declaring one that you import. Files may import each other, but not one with top-level statements.

## C functions

`extern fn exit(code i32)` declares a C function. It ends the program at once, writes held output and skips `defer`. libc, libm and pthreads are linked. C `int` is `i32` and `char *` is `*byte`. A missing pointer is `null`, not `none`. `p as *int` casts it. A `struct` has the layout of the same C struct, so pass `&record`. Callbacks and variadic functions such as `printf`, `open` and `fcntl` are not supported. A `str` has no terminating zero. Pass `data(s)` and `len(s)` separately, or `data("literal\0")` as a C string.
