# Pylos in one page

Pylos is a small, statically typed language that compiles to native code through C. Memory is managed by hand. Failure is an optional value. There are no classes, methods, closures, exceptions, string interpolation or garbage collector.

## Loop

```sh
pylos check --json FILE   # types only, a few ms, errors as JSON on stdout
pylos FILE ARGS...        # compile and run, cached when unchanged
pylos test FILE           # run test blocks in the file and its imports
pylos run --sanitize FILE # find invalid memory use, not races or leaks
pylos fmt FILE            # format in place, one field or statement per line
pylos build FILE -o PATH  # optimized executable
```

## A complete program

```pylos
import "std/io"
import "std/map"
import "std/sort"
import "std/text"

fn count_words(s str, counts *Map[str, int]) {
    var rows = lines(s)
    while let row = lines_next(&rows) {
        var words = split(row, ' ')
        while let word = split_next(&words) {
            if word != "" {
                *map_at(counts, word) += 1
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
        let n = to_int(arg(1)) else {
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
    var counts Map[str, int] = map()
    defer map_free(&counts)
    count_words(s, &counts)
    let entries = map_entries(&counts)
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
    var counts Map[str, int] = map()
    defer map_free(&counts)
    count_words("b a\r\nb", &counts)
    let b = map_get(&counts, "b") else 0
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
let name = "pylos"
if name[0] == 'p' and name[1..3] == "yl" and name < "z" { println(len(name)) }
```

- Types: `int` (i64), `uint` (u64), `byte` (u8), `i8 i16 i32 u16 u32`, `float` (f64), `f32`, `bool`, `str`, `thread`, `[]T`, `[N]T`, `*T`. N is a literal.
- Widths never mix. Convert with `as`. A literal takes the width beside it, but `1` is never a float. Write `1.0`. `+ - *` wrap. Integer division by zero, division overflow and shifts out of range stop the program.
- `'a'` is a byte. `"a"` is a string. Escapes are `\n \r \t \0 \\ \" \' \xNN`.
- Operators: `+ - * / %`, `& | ^ ~ << >>`, `== != < <= > >=`, `and or not`. Strings compare by bytes. `break`, `continue` and `else if` work as usual.
- `match` is an expression and must cover every case or end with `_`. Arms are expressions. `if` is a statement. A function needs `return`.
- `fn f(x int) -> int => x * 2` is a one-expression function. Parameters are immutable. Functions are not values.
- `enum Color { Red, Green }` defines `Color.Red`. Enums and bytes print as numbers.
- Records name every field: `Point { x: 1, y: 2 }`. `p.x` also works through a pointer. `&v` needs a `var`.
- `defer call(...)` runs at the end of the block and evaluates its arguments then.
- Conditions must be `bool`. There is no truthiness, `++`, ternary or implicit conversion.

## Optionals

`?T` is a `T` or `none`. A `T` converts to `?T` by itself. Going back is always explicit.

```pylos
import "std/text"

struct User { name str, age ?int }

fn next_age(u User) -> ?int {
    let age = u.age else { return none }    // the block must leave
    return age + 1
}

let ann = User { name: "Ann", age: to_int("41") }
if let age = next_age(ann) { println(age) } else { println("unknown") }
let port = to_int("x") else 8080            // a default, computed only for none
println(port, " ", (to_int("7") else 0) + 1, " ", next_age(User { name: "Bo", age: none }) == none)
```

`while let item = next(&it) { ... }` repeats until `none`.

## Generics

```pylos
struct Pair[A, B] { left A, right B }

fn swap[A, B](p Pair[A, B]) -> Pair[B, A] => Pair { left: p.right, right: p.left }

let p = swap(Pair { left: 1, right: "one" })
println(p.left, " ", p.right)
```

Type arguments appear only in types. Calls and record literals infer them from their arguments or the expected type, as in `var xs List[int] = list()`. A generic body is checked for each set of types that is used.

## Built-in functions

| Call | Result |
| --- | --- |
| `print(...)`, `println(...)` | Write values with no separators. Records, arrays, slices and optionals cannot be printed. |
| `eprint(...)`, `eprintln(...)` | The same on stderr |
| `len(x)`, `argc()`, `arg(i)` | Length, argument count, argument. The program name is excluded. |
| `stdin()`, `concat(a, b)`, `format_int(n)` | A new `str`. Free it. |
| `read_file(path)`, `write_file(path, s)`, `parse_int(s)` | Stop the program on failure. Prefer `io_read`, `io_write` and `to_int`. |
| `alloc(T, n)`, `free(x)` | A zeroed `[]T`. Free the original once, never a literal, argument or subslice. |
| `text(bytes)`, `data(slice)`, `view(p, n)`, `sizeof(T)` | `[]byte` to `str`, slice or `str` to pointer, pointer to slice, size in bytes |
| `hash_of(x)` | A `uint` hash of a string, integer, bool or enum |
| `assert(cond)`, `panic(msg)` | Stop with status 1 and a source line on stderr |
| `spawn f(...)`, `join(t)` | Run a void function on a thread, then wait for it. Keep several in `alloc(thread, n)`. |
| `time()`, `sleep(s)` | Seconds as `float` |

## Standard modules

| Import | Adds |
| --- | --- |
| `std/io` | `io_read(path) -> ?str` (free it), `io_write(path, s) -> bool`, `io_env(name) -> ?str` |
| `std/text` | `to_int(s) -> ?int`, `to_float(s) -> ?float` (the whole string must be a number in range, with no spaces), `split(s, byte)` with `split_next(&it) -> ?str`, `lines(s)` with `lines_next(&it) -> ?str`, and `Builder`: `builder()`, `builder_add(&b, s)`, `builder_add_byte`, `builder_add_int`, `builder_view(&b) -> str`, `builder_free(&b)` |
| `std/list` | `List[T]`: `list()`, `list_push(&xs, x)`, `list_pop(&xs) -> ?T`, `list_view(&xs) -> []T`, `xs.count`, `list_free(&xs)` |
| `std/map` | `Map[K, V]` in insertion order: `map()`, `map_set(&m, k, v)`, `map_get(&m, k) -> ?V`, `map_has`, `map_at(&m, k) -> *V` (adds a zero), `map_view(&m) -> []Entry[K, V]` with `key` and `value` (read only), `map_entries(&m)` for a copy to sort (free it), `m.count`, `map_free(&m)`. String keys are borrowed. Not for keys chosen by an attacker. |
| `std/sort` | `sort(slice)` ascending, `sort_by(keys, values)` reorders both by key. Both are stable. For descending numbers, use negated keys. For two orders, sort by the less important key first. |
| `std/strings` | `starts_with ends_with find contains is_space trim` |
| `std/math` | `min max clamp gcd` for `int` |

`import "helpers"` loads `helpers.pylos` beside the importer. All imports share one namespace. A view from `list_view`, `map_view`, `map_at` or `builder_view` is invalid after the next addition.

Declare C functions with `extern fn puts(s *byte) -> i32`. libc, libm and pthreads are linked. A `str` is a pointer and a length without a terminating zero. Pass `data(s)` and `len(s)` separately, or `data("literal\0")` where C expects a terminated string.
