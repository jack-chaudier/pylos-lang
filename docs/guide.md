# Pylos in one page

Pylos is a statically typed language that compiles to native code through C. Memory is managed by hand. Failure is an optional value. There are no classes, closures, exceptions, garbage collector, interpolation, truthiness, `?:`, `++` or implicit conversions.

## Loop

```sh
pylos doc NAME            # exact behavior and ownership. Ask before writing a probe. Also doc FILE
pylos check --json FILE   # errors and warnings. Nothing runs
pylos FILE ARGS...        # run with memory checks, cached when unchanged
pylos -e CODE ARGS...     # run the code itself
pylos run --release FILE  # optimized, without memory checks. --checked is optimized with them
pylos run --leaks FILE    # also fail on memory never freed
pylos test FILE           # run the test blocks, also those in imports. A leak fails
pylos fmt FILE            # format in place
pylos build FILE -o PATH  # optimized executable, without memory checks. --checked keeps them
```

`check` reports up to three errors per function and 20 in all. Fix all of them, then check again. `pylos check --strict FILE` also fails on code that is legal and probably wrong, such as a result that is never used.

## A complete program

```pylos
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
    own s = io_read(arg(0)) else { // freed last, because the keys of counts are slices of s
        eprintln("cannot read ", arg(0))
        return 2
    }
    own counts Map[str, int] = Map.new()
    count_words(s, &counts)
    own entries = counts.entries()
    sort_by(entries, more)
    for entry in entries {
        println(pad(entry.key, -12), pad(entry.value, 6))
    }
    return 0
}
```

A file has either top-level statements, which `return 2` ends with that status, or `fn main`, which returns nothing or an `int` status from 0 to 255. Functions cannot see top-level variables, only `const`, also an array.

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
} else if fixed == 5 {
    println("no")
} else {
    println("maybe")
}
for i in -2..3 { // -2 to 2. With 3 it is -2..=3, and 6..=0 by -2 goes down. An empty range runs no times
    if i == 0 { continue } // or break, also in while
    print(i, " ")
}
while count < 10 { // also while true, and while let x = f() { }, which stops at none
    count += 4
}
for item in grid { // also a slice, List, Map or iterator, or a str byte by byte
    print(item, " ")
}
for i, word in "go on".words() { // i counts from 0, with all of those but a Map: for key, value in m
    print(i, ":", word, " ")
}
let name = "pylos"
println(name[1..3] == "yl" and name[0] < 'z', " ", len(name))
if name[0].is_letter() or name[0].is_digit() or name[0].is_space() {
    println(char(name[0].to_upper()), name[1..]) // Pylos. A byte prints only as char(c) or c as int
}
let size = match len(name) {
    0 => "none",
    1, 2 => "short",
    _ => "long"
}
println(size)
```

- Types: `int` (i64), `uint` (u64), `byte` (u8), `i8 i16 i32 u16 u32`, `float` (f64), `f32`, `bool`, `str`, `thread`, `[]T`, `[N]T`, `*T`. N is a literal. A `str` holds any bytes, also zeros and invalid UTF-8.
- Widths never mix. Convert with `x as float`. Only a literal takes the width beside it, and a float literal needs its point, as in `1.0`. An index is an `int`. `as` also turns a `bool` or an enum without fields into an integer, but nothing into an enum.
- Signed `+ - *` stop on overflow, or wrap in an optimized program without `--checked`. Unsigned always wraps. Division by zero, a shift out of range and a bad index stop every program.
- `'a'` is a `byte`, like `s[0]`. A byte wraps at 256, so write `(c - 'a') as int * 26`. Escapes are `\n \r \t \0 \\ \" \' \xNN`.
- Logic is written `and`, `or` and `not`. `and` and `or` stop at the side that decides, so `i < len(s) and s[i] == '-'` is safe. Other operators and precedence follow C, so write `(x & 4) != 0`. `as` binds tighter than `*`. `==` and `<` compare strings by bytes, and `==` compares records, slices, lists, maps, optionals and enums by what is in them, so `xs == [1, 2]` works for a `List` too.
- `match` covers every case or ends with `_`. A pattern can also be a string or a `const`. When `match` is a statement, an arm is one statement, also an assignment, or a block: `Op.Add => total += n, Op.Sub => { total -= n }, _ => return`.
- `if` gives a value when both branches are one value: `let sign = if n < 0 { -1 } else { 1 }`. A function needs `return`, but not after `panic`, `die`, `exit`, a function that always ends in one, or a `while true` without `break`.
- The item of a `for` is a copy. To change the elements, write `for i in 0..len(xs) { xs[i] += 1 }`, or `for key, _ in m { *m.at(key) += 1 }` for a `Map`.
- `fn f(x int) -> int => x * 2` returns an expression. Parameters are immutable. Functions are not values.
- `panic(...)`, `die(...)`, `exit(2)` and a function of yours that always ends in one stand for any value after `else` and in an arm or branch, as in `_ => die("bad ", n)`.
- `enum Color { Red, Green }` defines `Color.Red`. It prints as `Red`. The float `4.0` prints as `4`.
- A parameter `[]T` also accepts an array literal, as in `total([1, 2, 3])`. `[]` is an empty slice where the type is known. An array variable is passed as `xs[..]` and must be a `var`, even if it is only read.
- Records name every field: `Point { x: 1, y: 2 }`. `Point { x, y: 2 }` takes the variable `x`, and `Point { x: 1, .. }` makes the other fields zero. In the header of `if`, `while`, `for` or `match`, write `(Point { x: 1, y: 2 })`. `p.x`, methods, `xs[i]`, `len` and `for` also work through a pointer, such as a `*List[T]` or `*Map[K, V]`.
- A statement ends at the line break, except inside `(` or `[` and after an operator. Short blocks belong on one line: `if not ok { return false }`.
- Everything runs from left to right, except that an assignment runs its value before its target.
- `own x = f()` declares a mutable variable that cannot be assigned again and is freed at the end of the block, also after `return`, `break` or an `else` that leaves. See [Memory](#memory). A fallback must be owned too, as in `else concat("none")`, or empty, as in `else ""`. To own an item of a collection, take it out with `xs.pop()`, `xs.remove(i)` or `m.remove(k)`, since `xs[i]` and `m.get(k)` only borrow it. `if own x = f() { }` and `while own x = f() { }` are `if let` and `while let` that free `x`. A statement `{ ... }` is a block of its own, which ends them early.
- `defer call(...)` runs at the end of the block, the last one first and in turn with `own`. It evaluates its arguments then, after the return value.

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

A pattern is the name of a case and binds nothing. Read the fields on the value, as in `s.radius`. `check` knows the case only in an arm. Anywhere else, reading a field of another case stops the program. Cases can share a field, and `Event.Login, Event.Logout => println(e.name)` reads it. A case holds its own enum through `*T`, `List[T]` or `[]T`. A pointer to a field dies when the case changes.

## Optionals

`?T` is a `T` or `none`. A `T` converts to `?T` by itself. There is no optional of an optional, also not as the `?T` of a generic function. Put the inner one in a struct, as in `struct Slot { value ?int }`, or use a `*T` that can be `null`.

```pylos
fn half(s str) -> ?int {
    let n = s.to_int() else return none // or break, continue, panic(...), die(...), { ... }
    return n / 2
}

if let n = half("8") {
    println(n)
}
var port = "x".to_int() else 0 // a default value. In a header, put it in ( )
port = "y".to_int() else 8080 // assignment takes all these forms too
println((half("9") else port) + 1)

test "half" {
    assert(half("8") == 4 and half("x") == none)
}
```

## Failures with a reason

`none` and `false` give no reason. When the caller needs one, return an enum, or an **owned** `?str` if there is no value to return.

```pylos
enum Result[T] {
    Ok(value T),
    Error(message str) // owned, so whoever handles it frees it
}

fn load_port(path str) -> Result[int] {
    own s = io_read(path) else return Result.Error(concat("cannot read ", path))
    let port = s.trim().to_int() else return Result.Error(concat("not a port: ", s))
    return Result.Ok(port)
}

fn save_next(path str) -> ?str {
    let port = load_port(path)
    if port == Result.Error {
        defer free(port.message)
        return concat("no port: ", port.message)
    }
    own s = concat(port.value + 1)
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

To pass a failure on as another `Result`, write `return Result.Error(port.message)`. Ignoring an optional, an enum or a `bool` of the library is an error, unless you write `let _ = f()`. A plain `xs.pop()` or `m.remove(k)` is fine. When a failure would leave a half-built `List` behind, let the caller own it with `own xs List[T] = List.new()` and pass `&xs`.

## Memory

- Free each result marked **owned** below, and each `List`, `Map` and `Builder`, once. Declare it with `own` and the block does that, with `free(x)` or `x.free()`. `own` is for variables, not fields. For a record that owns its fields, declare `fn P.free(p *P)`, which frees them, and write `own p = load()`. Everything else borrows: slicing, `text`, `trim`, `split`, `lines` and `view` never copy. `concat(s, "")` does.
- `return x`, `return Result.Ok(x)` and `return Pair { left: x, right: y }` hand an `own` value to the caller and do not free it. Never free or assign it yourself. Do not store it, or a record or slice of it, in something that lasts longer, such as a list that you return. For that, use `let` and free it with the collection. Freeing a list does not free its items: write `defer free_all(xs[..])` after `own xs`, and `defer m.free_values()` after `own m` for a `Map`.
- An owned result that has no name is not freed: `println("total ", money(512))` leaks what `money` returns. Write `own m = money(512)` first. `pylos run --leaks` and `pylos test` report such a leak, `check` does not.
- A borrowed value, such as `xs[a..b]` or `&xs[i]`, lasts until its owner is freed or, for a collection, until something is added or removed, also inside a `for` over it. Only a `Map` lets its loop remove keys, and `m.at(k)` lasts while others are removed. The usual mistake is a `Map` with keys sliced from a `Builder` that is then cleared. Link items by index, not by pointer.
- A run stops at most of these mistakes and names the lines. `check` finds only what one function shows for certain, such as `return s` after `defer free(s)`, a use of `s` after `free(s)`, or of `let v = xs[..]` after `xs.push(1)`. Optimized builds look only with `--checked`, so test first. Races and a buffer that your own code fills again always get through. Another view of a local array after its function returned needs `--sanitize`.
- A `List` passed by value shares its items, like a slice, so `xs[i] = v` changes the caller's list. To add or remove, take a `*List[T]`.
- A thread that uses an `own` value or memory of an `arena` must be joined before the block ends, on every way out, in one of two forms: `let t = spawn f(x)` and `join(t)` (or `defer join(t)`), or `ts.push(spawn f(x))` or, with the variable of the `for` around it, `ts[i] = spawn f(x)`, and then `for t in ts { join(t) }`. Do not give `ts` a second name or pass it to a call anywhere in the function. Do not take anything out of it before that loop, and write `defer free(ts)` only in the block that declares it. Any other `join` is an error at the `spawn`.
- `arena { ... }` releases everything that is allocated while the block runs, on every way out. Nothing in it needs a `free` or an `own`, except what `take()` gives you from a `Builder` or `JsonWriter` made before the block. That includes text that your own functions return in it, also without a name, as in `println(money(512))`. Do not return, or store outside, a `str`, slice or pointer made inside. In a loop, put the arena in the loop. A function whose arena ends in a `while true` without a `break` needs no `return` after it.
- With an `arena`, a `List`, `Map` or `Builder` has its storage where it is itself: in a variable with the arena that runs at the declaration, in an item or a field with the memory that holds it. A copy keeps the place of the first one. So collect results in one from before the block, as plain values. A list that grew in a variable of the block is still in the arena when it is then stored outside.
- `data(alloc(Node, 1))` is a `*Node` to one zeroed `Node`. `free(p)` releases it. Null is checked, the bounds of `p[i]` are not. Write `&p[i]`, not `p + i`.

## Generics

Structs, enums and functions take types, as in `struct Pair[A, B] { left A, right B }` and `fn left[A, B](p Pair[A, B]) -> A => p.left`. Type arguments appear only in types. Calls infer them from their arguments or the expected type, as in `var xs List[int] = List.new()`.

## Built-in functions

| Call | Result |
| --- | --- |
| `print(...)`, `println(...)` | Write values in order, with no separators. Records print as `Point { x: 1, y: 2 }`, lists as `[1, 2]`, maps as `{"a": 1}` and an empty optional as `none`. For a `byte`, write `char(c)` or `c as int`. |
| `eprint(...)`, `eprintln(...)` | The same on stderr, unbuffered |
| `concat(...)` | The same as an **owned** `str`. `b.add(...)` appends to a `Builder`. |
| `fixed(x, 2)`, `pad(value, width)` | Only inside the calls above, with nothing to free. `fixed` writes a float with 2 decimal places. `pad` puts spaces before any value, even `fixed(x, 2)`, or after it for a negative width. The width counts characters, not bytes. `pad(7, 2, '0')` writes `07`. |
| `char(c)` | The byte `c` as a borrowed `str` |
| `len(x)`, `argc()`, `arg(i)`, `arg(i, default)`, `stdin()` | Length, which for a `str` counts bytes and `s.char_count()` characters, argument count, argument `i` from 0 after the program name (borrowed), and without it `default` or a stop, and all of standard input as an **owned** `str` |
| `alloc(T, n)`, `free(x)` | An **owned** zeroed `[]T`, empty for `alloc(T, 0)`. A zeroed `List`, `Map` or `Builder` is an empty one. `free` takes the original slice, `str` or pointer, never a part of it. |
| `text(bytes)`, `data(slice)`, `view(p, n)`, `sizeof(T)` | Borrow `[]byte` as `str`, a slice or `str` as pointer, a pointer as slice. Size in bytes. |
| `hash_of(x)` | A `uint` hash of a string, integer, bool or enum without fields |
| `assert(cond)`, `assert(cond, ...)`, `panic(...)` | Stop with status 1 and a source line on stderr. A failed `assert(a == b)` shows both values up to where they differ. `assert(ok, "row ", i)` adds a note. |
| `die(...)` | `eprintln(...)`, then stop with status 1, for bad input: `let s = io_read(path) else die("cannot read ", path)`. It skips `defer`. |
| `exit(status)` | Stop with that status, 0 to 255, also skipping `defer` |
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

Names of the library need no import, and names of your program come before them.

| Module | Has |
| --- | --- |
| `std/text` | On `str`: `s.trim()` without the space, `\t`, `\n`, `\r`, `\x0b` and `\x0c` at both ends. `s.starts_with(p), s.ends_with(p), s.contains(p), s.count(p) -> int, s.find(p) -> ?int, s.to_int() -> ?int, s.to_float() -> ?float`. `s.char_count() -> int` counts code points, and a wrong byte as one, and `s.utf8_error() -> ?int`, the offset of the first invalid UTF-8. `s.replace(from, to) -> str`, `s.to_lower() -> str` and `s.to_upper() -> str`, for ASCII, and `join(words[..], ", ") -> str` (all **owned**). `s.split(","), s.lines(), s.words(), s.fields(" \t")` go in a loop, as in `for line in s.lines()`, or in a `var` to call `it.next() -> ?str`. `s.split(",").to_list()`, also after the others, is an **owned** `List[str]` of borrowed pieces, to index and count. `split` keeps empty pieces. `words` splits on the same six bytes as `trim`, and `fields` only on those in its text, so `s.fields(" \t")` is for a format with other blanks. Neither gives an empty piece. Lines end at `\n` or `\r\n`, and a final one adds no empty line. A lone `\r` stays. On `byte`, for ASCII: `is_digit is_letter is_space to_lower to_upper`. `Builder` makes strings: `Builder.new()`, `b.add(...)` of what `print` takes, `b.add_byte(c)`, `b.view() -> str` (borrowed until the next change), `b.clear()` to reuse it, `b.take() -> str` (**owned**, leaves it empty), `b.free()`. |
| `std/list` | `List[T]`: `List.new()`, `List.from([1, 2])`, which copies a slice, `xs.push(x), xs[i], xs[i] = v, xs[i].field += 1, &xs[i], xs[a..b], len(xs), for x in xs, xs.pop() -> ?T, xs.last() -> ?T, xs.insert(at, x), xs.remove(at) -> T, xs.reserve(n), xs.truncate(n), xs.clear(), xs.free()`. `insert` and `remove` shift the later items. The program stops at an `at` out of range, where `insert` allows `len(xs)`, and at a `truncate` to more than `len(xs)`. `xs[..]` or `xs.view()` is a `[]T`. For any slice, `fill(xs, x)` sets every item, `clone(xs) -> []T` is an **owned** copy, and `count(xs, x)` says how many items equal `x`. `free_all(xs)` frees each item as `own` would, but not `xs`. |
| `std/map` | `Map[K, V]` in insertion order: `Map.new(), m.set(k, v), m.get(k) -> ?V, m.has(k), len(m), m.clear(), m.free()`, `m.remove(k) -> ?V`, `m.at(k) -> *V` (adds a zero), `for key, value in m` with copies, or `for e in m` with `e.key` and `e.value`. The loop may remove keys and change values with `set`, but not add a key. `var it = m.view()`, a `MapView[K, V]`, then `it.next()` gives the oldest entry. `m.entries()` is a `[]MapEntry[K, V]` to sort, `m.entries_by_key()` a sorted one, and `m.entries_by_value()` has the largest value first and equal ones by ascending key, all **owned**. `m.free_values()` frees each value as `own` would, but not the map or its keys. String keys are borrowed. Not for keys chosen by an attacker. |
| `std/sort` | `sort(slice)` puts the smallest first. A type is ordered when it has `<`, as numbers and `str` do, or a method `fn Task.before(a Task, b Task) -> bool => a.cost < b.cost`, false for equal items. For another order, `sort_by(slice, more)` takes the name of such a function, and `sort_with(slice, ByTotal { totals })` a record with the data it needs and `fn ByTotal.before(order ByTotal, a str, b str) -> bool`. All are stable. `reverse(slice)`. |
| `std/heap` | `Heap[T]`, a priority queue of ordered items, smallest first: `Heap.new(), h.push(x), h.pop() -> ?T, h.peek() -> ?T, len(h), h.free()` |
| `std/io` | `io_read(path) -> ?str`, the whole file (**owned**, `none` if it is missing, a directory or not readable, `""` if empty). For a file too large for that, `own lines = io_lines(path) else { ... }`, a `FileLines`, then `for line in lines`, or `lines.next() -> ?str`. A line is borrowed until the next, so keep `concat(line)`. `lines.failed()` then tells a read error from the end, and `lines.free()` closes it. `io_read_line() -> ?str` (a line of input, **owned**), `io_write(path, s), io_append(path, s), io_rename(from, to), io_remove(path), io_exists(path), io_make_dir(path)` give a `bool`, `io_list(path) -> ?[]str` the sorted names in a folder (one **owned** slice), `io_env(name) -> ?str` (borrowed), `io_flush() -> bool`. A server must flush, as a pipe holds output back. |
| `std/json` | `json_parse(s) -> JsonDoc` takes strict JSON, copies `s` and gives `JsonDoc.Ok` with `doc.root`, or `JsonDoc.Error` with `doc.line`, `doc.column` and `doc.message`. A `Json` is `Json.Null`, `Json.Bool`, `Json.Number`, `Json.String`, `Json.Array` or `Json.Object`, for `==` and `match`. `v.get("key")` and `v.at(0)` chain, because they give `Json.Null` when nothing is there. `v.has("key")` tells that from `null`. `v.to_int(), v.to_float(), v.to_bool(), v.to_str() -> ?str, v.to_array() -> ?[]Json, v.to_object() -> ?[]JsonEntry` with `e.key` and `e.value` are `none` for another kind. `to_int` is also `none` for a number with a point or exponent, such as `1.0`. `w.add(v)` writes a parsed `1.50` back as `1.50`. `JsonWriter.new()` or `JsonWriter.pretty()` writes your own data: `w.object()` or `w.array()` until `w.end()`, `w.key("id").add(7)`, `w.add(x)` for a string, number, bool or `Json`, `w.view() -> str`, `w.take() -> str` (**owned**), `w.free()`. `w.sort_keys()` before the first value puts the keys of every object in byte order. |
| `std/time` | `unix_time() -> int` seconds since 1970, `Date.today()` in UTC, `Date` with `year`, `month` and `day`, `d.days() -> int` since 1970, `Date.from_days(n)`, `s.to_date() -> ?Date` for a real date, exactly `YYYY-MM-DD`, `b.add_date(d)` on a `Builder` |
| `std/math` | `min(a, b), max(a, b), clamp(x, low, high)` of any ordered type, `sum(slice)` of any number type, `gcd(a, b)`. On `float`: `x.sqrt() x.abs() x.floor() x.ceil() x.round() x.sin() x.cos() x.exp() x.log() x.pow(y)`. On `int`: `n.abs()`. |

`to_int` and `to_float` return `none` unless the entire string is a number in range, so trim it first. Both accept `-5`, `+5` and `007`, not `0xff` or `1_000`. `to_float` also accepts `.5` and `1e3`, not `inf`.

```pylos
own doc = json_parse("{\"user\": {\"name\": \"Ada\"}, \"scores\": [3, 4]}")
if doc == JsonDoc.Error {
    eprintln(doc.line, ":", doc.column, ": ", doc.message)
    return
}
let user = doc.root.get("user")
let level = user.get("level").to_int() else 1 // missing, or not an integer
let scores = doc.root.get("scores").to_array() else return
own w = JsonWriter.new()
w.object()
w.key("name").add(user.get("name"))
w.key("points").array()
for score in scores {
    w.add(level * (score.to_int() else 0))
}
w.end()
w.end()
println(w.view())
```

`import "helpers"` loads `helpers.pylos` beside the importer. A file sees its own names and those of the files it imports, not what those import, except that a type brings the methods declared beside it. Write names alone, as in `parse(s)`. A name that starts with `_`, also of a field, stays in its file. Do not declare a name that an import has. Files may import each other, but not one with top-level statements.

## C functions

`extern fn getpid() -> i32` declares a C function. libc, libm and pthreads are linked. C `int` is `i32` and `char *` is `*byte`. A missing pointer is `null`, not `none`. `p as *int` casts it. A `struct` has the layout of the same C struct, so pass `&record`. Callbacks and variadic functions such as `printf`, `open` and `fcntl` are not supported. A `str` has no terminating zero. Pass `data(s)` and `len(s)` separately, or `data("literal\0")` as a C string.
