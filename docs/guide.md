# Pylos in one page

Pylos is a small, statically typed language that compiles to native code through C. Memory is managed by hand. Failure is an optional value. There are no classes, closures, exceptions, string interpolation or garbage collector.

## Loop

```sh
pylos check --json FILE   # types only, a few ms, errors as JSON on stdout
pylos FILE ARGS...        # compile without optimizing and run, cached when unchanged
pylos test FILE           # run test blocks in the file and its imports
pylos run --sanitize FILE # find invalid memory use, not races. Also for test and build
ASAN_OPTIONS=detect_leaks=1 pylos run --sanitize FILE # on Linux, find leaks too
pylos fmt FILE            # format in place, one field or statement per line
pylos build FILE -o PATH  # optimized executable
```

`check --json` prints `{"ok":true,"diagnostics":[]}` or up to 20 errors, each with `file`, `line`, `column` and `message`. Lines and columns start at 1. It reports one error per function, so fix them all and check again. A syntax error is reported alone and can hide others. Many messages name the fix.

## A complete program

```pylos
import "std/io"
import "std/map"
import "std/sort"
import "std/text"

fn count_words(s str, counts *Map[str, int]) {
    var rows = s.lines()
    while let row = rows.next() {
        var words = row.split(' ')
        while let word = words.next() {
            if word != "" {
                *counts.at(word) += 1
            }
        }
    }
}

fn main() -> int {
    if argc() == 0 {
        eprintln("usage: words FILE [LIMIT]")
        return 2
    }
    var limit = 10
    if argc() > 1 {
        let n = arg(1).to_int() else {
            eprintln("not a number: ", arg(1))
            return 2
        }
        limit = n
    }
    let s = io_read(arg(0)) else {
        eprintln("cannot read ", arg(0))
        return 2
    }
    defer free(s)
    var counts Map[str, int] = Map.new()
    defer counts.free()
    count_words(s, &counts)
    let entries = counts.entries()
    defer free(entries)
    let order = alloc(int, len(entries))
    defer free(order)
    for i in 0..len(entries) {
        order[i] = -entries[i].value
    }
    sort_by(order, entries)
    for i in 0..len(entries) {
        if i == limit {
            break
        }
        println(entries[i].key, " ", entries[i].value)
    }
    return 0
}

test "words are counted across lines" {
    var counts Map[str, int] = Map.new()
    defer counts.free()
    count_words("b a\r\nb", &counts)
    let b = counts.get("b") else 0
    assert(b == 2 and counts.count == 2)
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
let part = grid[1..3]            // []int slice, shares storage, also [1..] and [..3]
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
let name = "pylos"
if name[0] == 'p' and name[1..3] == "yl" and name < "z" { println(len(name)) }
```

- Types: `int` (i64), `uint` (u64), `byte` (u8), `i8 i16 i32 u16 u32`, `float` (f64), `f32`, `bool`, `str`, `thread`, `[]T`, `[N]T`, `*T`. N is a literal.
- Widths never mix. Convert with `as`. A literal takes the width beside it, but `1` is never a float. Write `1.0`. `+ - *` wrap. Integer division by zero, division overflow and shifts out of range stop the program.
- `'a'` is a byte value, but `let c = 'a'` makes an `int`. Write `let c byte = 'a'`. `"a"` is a string. Escapes are `\n \r \t \0 \\ \" \' \xNN`.
- Operators: `+ - * / %`, `& | ^ ~ << >>`, `== != < <= > >=`, `and or not`. Precedence follows C, so write `(x & 4) != 0`. `as` binds tighter than `*`. Strings compare by bytes. `break`, `continue` and `else if` work as usual.
- `match` must cover every case or end with `_`. Each arm has one pattern. As a value its arms are expressions. As a statement each arm is one statement or a block, as in `match op { Op.Add => { total += n }, _ => return }`. `if` is only a statement. A function needs `return`.
- `fn f(x int) -> int => x * 2` is a one-expression function. Parameters are immutable. Functions are not values.
- `enum Color { Red, Green }` defines `Color.Red`. Enums and bytes print as numbers, and `4.0` prints as `4`.
- A function taking `[]T` also accepts an array literal, as in `total([1, 2, 3])`. An array variable needs `xs[..]`. The literal lasts until the enclosing block or match arm ends, so use `alloc` for a slice that is kept.
- Records name every field: `Point { x: 1, y: 2 }`. `p.x` also works through a pointer. `&v` needs a `var`.
- A statement ends at the line break, except inside `(` or `[` and after an operator.
- `defer call(...)` runs at the end of the block and evaluates its arguments then.
- Conditions must be `bool`. There is no truthiness, `++`, ternary or implicit conversion.

## Optionals

`?T` is a `T` or `none`. A `T` converts to `?T` by itself. Going back is always explicit. `maybe == 3` is true when it holds 3.

```pylos
import "std/text"

struct User { name str, age ?int }

fn next_age(u User) -> ?int {
    let age = u.age else { return none }    // the block must leave
    return age + 1
}

let ann = User { name: "Ann", age: "41".to_int() }
if let age = next_age(ann) { println(age) } else { println("unknown") }
let port = "x".to_int() else 8080            // a default, computed only for none
println(port, " ", ("7".to_int() else 0) + 1, " ", next_age(User { name: "Bo", age: none }) == none)
```

`while let item = next(&it) { ... }` repeats until `none`.

## Generics

```pylos
struct Pair[A, B] { left A, right B }

fn swap[A, B](p Pair[A, B]) -> Pair[B, A] => Pair { left: p.right, right: p.left }

let p = swap(Pair { left: 1, right: "one" })
println(p.left, " ", p.right)
```

Type arguments appear only in types. Calls and record literals infer them from their arguments or the expected type, as in `var xs List[int] = List.new()`. A generic body is checked for each set of types that is used.

## Built-in functions

| Call | Result |
| --- | --- |
| `print(...)`, `println(...)` | Write values with no separators. Records, arrays, slices and optionals cannot be printed. |
| `eprint(...)`, `eprintln(...)` | The same on stderr |
| `len(x)`, `argc()`, `arg(i)` | Length, argument count, argument. The program name is excluded. |
| `stdin()`, `concat(a, b)`, `format_int(n)`, `format_float(x, places)` | A new `str`. Free it. `concat(s, "")` copies. `format_float(2.0 / 3.0, 2)` is `0.67`. |
| `read_file(path)`, `write_file(path, s)`, `parse_int(s)` | Stop the program on failure. Prefer `io_read`, `io_write` and `to_int`. |
| `alloc(T, n)`, `free(x)` | A zeroed `[]T`. Free the original once, never a literal, argument or subslice. |
| `text(bytes)`, `data(slice)`, `view(p, n)`, `sizeof(T)` | `[]byte` to `str`, slice or `str` to pointer, pointer to slice, size in bytes |
| `hash_of(x)` | A `uint` hash of a string, integer, bool or enum |
| `assert(cond)`, `panic(msg)` | Stop with status 1 and a source line on stderr. A failed comparison shows both sides. |
| `spawn f(...)`, `join(t)` | Run a void function or method on a thread, then wait for it. Keep several in `alloc(thread, n)`. |
| `time()`, `sleep(s)` | Seconds as `float`. `time()` only measures elapsed time. For the date, use `std/time`. |

## Methods

```pylos
struct Counter { count int }

fn Counter.new() -> Counter => Counter { count: 0 }
fn Counter.add(c *Counter, n int) { c.count += n }
fn int.is_even(n int) -> bool => n % 2 == 0

var c = Counter.new()
c.add(4)
println(c.count, " ", c.count.is_even())
```

A function named `Type.name` belongs to a type. `value.name(args)` passes the value as the first argument, or its address when the method takes a pointer, which needs a `var`. `Type.name(args)` calls it directly. Generic methods put type parameters after the name, as in `fn List.push[T](xs *List[T], item T)`.

## Standard modules

| Import | Adds |
| --- | --- |
| `std/text` | On `str`: `s.trim()`, `s.starts_with(p)`, `s.ends_with(p)`, `s.contains(p)`, `s.find(p) -> ?int`, `s.to_int() -> ?int`, `s.to_float() -> ?float`, and `s.split(',')`, `s.lines()` and `s.words()`, whose `it.next()` returns `?str`. On `byte`, for ASCII: `is_digit is_letter is_space to_lower`. `Builder` makes strings: `Builder.new()`, `b.add(s)`, `b.add_byte(c)`, `b.add_int(n)`, `b.add_float(x, places)`, `b.view()`, `b.clear()` to reuse it, `b.free()`. |
| `std/list` | `List[T]`: `List.new()`, `xs.push(x)`, `xs.pop() -> ?T`, `xs.insert(at, x)`, `xs.remove(at) -> T`, `xs.view() -> []T`, `xs.count`, `xs.reserve(n)`, `xs.free()` |
| `std/map` | `Map[K, V]` in insertion order: `Map.new()`, `m.set(k, v)`, `m.get(k) -> ?V`, `m.has(k)`, `m.remove(k) -> ?V` (the last entry takes its place), `m.at(k) -> *V` (adds a zero), `m.count`, `m.view()` for read-only `[]Entry[K, V]` with `key` and `value`, `m.entries()` for a copy to sort (free it), `m.free()`. String keys are borrowed. Not for keys chosen by an attacker. |
| `std/sort` | `sort(slice)` ascending, `sort_by(keys, values)` reorders both by key, `reverse(slice)`. Sorting is stable. For two orders, sort by the less important key first. |
| `std/io` | `io_read(path) -> ?str` (free it), `io_write(path, s) -> bool`, `io_env(name) -> ?str`, `io_flush() -> bool`. Output to a pipe is held until exit, so a server or a child process must flush. |
| `std/time` | `unix_time() -> int` seconds since 1970, `Date.today()` in UTC, `Date { year: 2026, month: 1, day: 31 }`, `d.days() -> int` since 1970 to compare or subtract, `Date.from_days(n)`, `s.to_date() -> ?Date` for `YYYY-MM-DD`, `b.add_date(d)` on a `Builder` |
| `std/math` | `min(a, b)`, `max(a, b)`, `clamp(x, low, high)`, `gcd(a, b)`. On `float`: `x.sqrt()`, `x.abs()`, `x.floor()`, `x.ceil()`, `x.sin()`, `x.cos()`, `x.exp()`, `x.log()`, `x.pow(y)`. |

`to_int` and `to_float` return `none` unless the entire string is a number in range, so trim it first. A result of `view` or `at` is invalid after the next addition. `import "helpers"` loads `helpers.pylos` beside the importer, and `"../lib/helpers"` also works. All imports share one namespace.

Declare C functions with `extern fn puts(s *byte) -> i32`. libc, libm and pthreads are linked. A missing pointer is `null`, not `none`: `if p == null { ... }`. `*p` reads through a pointer and `p as *int` casts it. A `struct` has the layout of the same C struct, so `&record` can be passed. Function pointers and callbacks are not supported. Do not declare a variadic function such as `printf`. A `str` is a pointer and a length without a terminating zero, and `data("")` is null. Pass `data(s)` and `len(s)` separately, or `data("literal\0")` where C expects a terminated string.
