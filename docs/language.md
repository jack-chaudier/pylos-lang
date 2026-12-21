# Writing Pylos

For a hands-on introduction, start with [The Book of Pylos](book/README.md). This page is the compact reference for version 0.2.0.

## From script to program

A file can contain declarations and top-level statements. To take control of the process exit code, move those statements into `fn main() -> int`. Main takes no parameters and may return `void`, `i32` or `int`. Use either an explicit main or top-level statements in a file.

```pylos
import "std/math"

fn main() -> int {
    if argc() != 2 {
        println("usage: gcd A B")
        return 2
    }
    println(gcd(parse_int(arg(0)), parse_int(arg(1))))
    return 0
}
```

Newlines separate statements. A semicolon also works. Arguments, parameters and array elements use commas. Braced lists accept commas or newlines. Comments start with `//` or use nested `/* ... */`. Identifiers use ASCII letters, digits and underscores and cannot start with a digit.

Functions declare parameter types and use `->` for the result type. Omitting the result means `void`. Use `=>` for a single expression. Functions may refer to later declarations. A direct `panic(message)` statement ends a control-flow path, so a function that panics on failure needs no dummy return after it.

```pylos
fn twice(n int) -> int => n * 2

fn sum(items []int) -> int {
    var total = 0
    for item in items {
        total += item
    }
    return total
}
```

## Values and types

```pylos
const size = 4
let fixed = 7
var changed byte = 255
changed += 1
assert(changed == 0)
count := 2
count *= fixed
let ratio = (count as float) / 4.0
```

- `let` binds an immutable value. `var` is mutable. `name := value` is shorthand for a new mutable binding. Parameters and loop variables are immutable. Each block has a scope.
- `const` is a file-level, read-only value initialized before the entry point. Constants may refer to other constants, including later ones. They cannot call functions, allocate heap storage or dereference a pointer, including through field access.
- Write an explicit type after the name, as in `let n i32 = 1`. A colon before a type is optional. Numeric literals take a compatible expected width when available. Otherwise integers default to `int` and floating literals to `float`. Use `as` to convert between numeric types. Mixed widths require an explicit cast.
- Integer types are `i8 i16 i32 i64 u8 u16 u32 u64`. Aliases are `int = i64`, `uint = u64` and `byte = u8`. Floats are `f32` and `f64`, with `float = f64`. Other built-ins are `bool`, `str`, `thread` and `void`.
- Number literals include decimal, binary `0b1010`, octal `0o12`, hexadecimal `0xff`, fractions and exponents. A single underscore may separate two digits of the same numeric part. A byte literal such as `'a'` is an integer literal in the range 0 through 255.
- Integer addition, subtraction, negation and multiplication wrap at the declared width. Division truncates toward zero. Integer division or remainder by zero and signed minimum divided or reduced modulo −1 fail. Shift counts must be in `0..width`. Signed right shift extends the sign on supported targets. Floating arithmetic uses the host floating-point environment.
- Expressions evaluate left to right. `and`, `or`, `not` mean `&&`, `||`, `!`. Logical AND and OR short-circuit. Conditions require `bool`. Equality on strings compares bytes.

An annotation, function signature or typed peer can set a literal's width. For example, with `let offset i32 = 3`, both `-1 < offset` and `offset > -1` work. Numeric context can also come from a field, an indexed value, an array element or a match result. Existing typed values keep their width. Use `as` when crossing widths deliberately. A local name hides an enum of the same name during field lookup.

## Expression order

From tightest to loosest, field access and indexing bind first, followed by prefix operators, then `as`, then the binary levels below. Binary operators at the same level group from the left. Use parentheses when combining bitwise operations and comparisons.

1. `*`, `/`, `%`
2. `+`, `-`
3. `<<`, `>>`
4. `<`, `<=`, `>`, `>=`
5. `==`, `!=`
6. `&`
7. `^`
8. `|`
9. `and`, `&&`
10. `or`, `||`

## Branches and iteration

```pylos
enum Mode { Read, Write }
fn describe(mode Mode) -> str => match mode {
    Mode.Read => "reading",
    Mode.Write => "writing",
}

for n in 5..=1 by -2 {
    println(n)
}
```

Match is an expression. Its subject is evaluated once, then patterns are evaluated in order until one is equal. Only the selected result runs. Arms must return the same value type. Cover both booleans or every enum variant, or end with a wildcard `_ => value`. Other subject types require a wildcard.

Use `if condition { ... } else if condition { ... } else { ... }`, `while condition { ... }`, `break` and `continue`. Parenthesize a record literal used directly in a control header to distinguish its braces from the body.

- `for i in lo..hi` excludes hi. `lo..=hi` includes it when reached. Bounds and step evaluate once, left to right, with the same integer type. The default step is one. A negative `by` step descends. A step pointing away from the endpoint produces an empty range. Zero fails at runtime.
- `for item in items` iterates over a fixed array by value, a slice by its captured view or a string by byte. Each iteration binds a copy of the element.
- `defer call(...)` runs at the end of the enclosing block in reverse registration order. Names resolve where defer appears. Arguments are evaluated at exit, after capturing a return value. Break and continue clean up the blocks they leave. Fatal errors and panics do not unwind.

## Storage and ownership

```pylos
struct Point { x int, y int }
fn advance(p *Point) { p.x += 1 }

var p = Point { x: 0, y: 1 }
advance(&p)

var a [4]int = [0; 4]
let middle = a[1..3]
middle[0] = 7
assert(a[1] == 7)

let buf = alloc(int, 1024)
defer free(buf)
buf[0] = p.x
```

Records require each named field exactly once. Fixed arrays such as `[3]int` and records copy on assignment, calls and returns. Array lengths are positive integer literals. `[x; n]` evaluates x once. Use a slice to share storage.

| Form | Meaning |
| --- | --- |
| `[]T` | Pointer and signed 64-bit element count. Copying it shares storage. A let binding fixes the view and allows element writes. |
| `a[lo..hi]` | Half-open view. Bounds default to zero and length. A writable view of a fixed array requires a mutable array. |
| `str` | Read-only byte view. Indexing returns a byte. Slicing counts bytes and may split UTF-8. Embedded NULs are supported. |
| `*T` | Raw pointer. `&x` needs a mutable place. `*p` dereferences. `p.field` dereferences a pointer to a record. `null` needs a pointer context. |
| `alloc(T, n)` | Zero-initialized heap allocation returning a slice. Free the original allocation exactly once. |
| `data(slice)` | Raw pointer to the first element. Pointer indexing has no bounds check. |
| `view(p, n)` | Borrow n elements at p. You must supply a valid size, alignment and lifetime. |
| `text(bytes)` | Borrow a byte slice as a string without copying. |
| `sizeof(T)` | Host storage size in bytes including padding. |

Indexing arrays, slices and strings uses an `int` index. Invalid indices, slice ranges and null dereferences are checked in optimized builds too. Checks cannot detect dangling or forged pointers. A view cannot outlive its storage. Never free a literal, an argument, a subslice or stack memory. Avoid copying large arrays onto the stack. Memory management is manual.

The compiler rejects obvious invalid frees such as `free("literal")` and returning a direct address or view into local storage. It follows some `let` aliases and match arms. Mutable aliases, nested records, results from user functions, double frees and races can still escape these checks. Passing `check` does not establish memory safety.

## Scripts and standard library

| Function | Contract |
| --- | --- |
| `print(...)`, `println(...)` | Print arguments without automatic separators. The latter appends a newline. Floats use as many digits as it takes to read back the same value. |
| `argc()`, `arg(i)` | Number of user arguments and borrowed argument at zero-based index i. |
| `stdin()`, `read_file(path)` | Read all bytes into an owned string. Use `defer free(s)` with the original result. |
| `write_file(path, s)` | Create or truncate the named file and write all bytes. |
| `parse_int(s)`, `format_int(n)` | Strict signed decimal conversion. Formatting returns an owned string. |
| `concat(a, b)` | New owned string containing both inputs. |
| `len(value)` | Number of elements in a slice or array, or bytes in a string. |
| `time()`, `sleep(seconds)` | Monotonic seconds and delay in seconds, both using `float`. |
| `assert(condition)`, `panic(message)` | Exit on a failed assertion or an explicit panic. |

`import "helpers"` looks for a single matching `.pylos`, `.pls` or `.pyl` file relative to the importing file. A broken or looping symbolic link blocks automatic selection, so a different module cannot silently take its place. Use `import "helpers.pylos"` to name the intended file explicitly. Imported files contain declarations and tests only. Transitive imports share a single namespace, load once per canonical path and reject cycles. Embedded modules are written in Pylos.

- [std/math](../std/math.pylos) supplies `min`, `max`, `clamp` and nonnegative `gcd` on integers.
- [std/strings](../std/strings.pylos) supplies `starts_with`, `ends_with`, `find` (−1 on failure), `contains`, `is_space` and `trim`. Whitespace is ASCII. Trim returns a borrowed view.

## Threads, C and tests

```pylos
fn write(p *int) { *p = 42 }
var result = 0
let t = spawn write(&result)
join(t)
assert(result == 42)
```

Spawn calls a named void function on an OS thread. Arguments are copied. Pointers and slices still share their underlying storage. Keep it alive until join, join each handle exactly once and avoid conflicting accesses. See [parallel.pylos](../examples/parallel.pylos).

```pylos
extern fn sqrt(x float) -> float
test "foreign call" {
    assert(sqrt(81.0) == 9.0)
}
```

Extern declarations use the host C ABI. The programmer must match the symbol's actual signature. The driver links libc, pthreads and libm. For extra libraries, use `emit-c` and link manually. A string is a pair of data and length, with no guaranteed NUL terminator.

`pylos test file.pylos` checks the whole graph and runs test blocks in source traversal order. A failed assertion stops the run. Running the program normally skips the tests.
