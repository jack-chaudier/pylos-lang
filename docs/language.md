# The Pylos language

For a hands-on introduction, start with [The Book of Pylos](book/README.md). This page is the reference for version 1.0.1. The README says [what stays compatible](../README.md#what-10-promises).

## From script to program

A file can contain declarations and top-level statements. A `return` among the statements ends the script. `return 2` gives the program that status, and a bare `return` 0. `fn main() -> int` does the same for a program that is a function. Main takes no parameters and may return `void`, `i32` or `int`. A status is 0 to 255, and any other stops the program with an error. One given to C's `exit` is not checked. Use either an explicit main or top-level statements in a file.

```pylos
import "std/math"
import "std/text"

fn main() -> int {
    if argc() != 2 {
        println("usage: gcd A B")
        return 2
    }
    let a = arg(0).to_int() else return 2
    let b = arg(1).to_int() else return 2
    println(gcd(a, b))
    return 0
}
```

Newlines separate statements. A semicolon also works. A statement continues onto the next line inside `(` or `[` and after an operator, `.` or `=`, so break a long line after the operator, not before it. Arguments, parameters and array elements use commas. Braced lists accept commas or newlines. Comments start with `//` or use nested `/* ... */`, and a first line starting with `#!` is ignored. Identifiers use ASCII letters, digits and underscores and cannot start with a digit.

Functions declare parameter types and use `->` for the result type. Omitting the result means `void`. Use `=>` for a single expression. Functions may refer to later declarations. A `panic(...)`, `die(...)` or `exit(...)` statement ends a control-flow path, so it needs no dummy return after it. Neither does a call of a function [that never returns](#functions-that-never-return).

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
var count = 2
count *= fixed
let ratio = (count as float) / 4.0
```

- `let` binds an immutable value. `var` is mutable. `name := value` also makes a mutable binding, and `pylos fmt` writes it as `var name = value`. `let _ = value` evaluates the value and drops it. `own` binds a value that is [freed at the end of the block](#owned-bindings). `try` and `yield` are reserved for later and cannot be names. Parameters and loop variables are immutable. Each block has a scope.
- `const` is a file-level, read-only value initialized before the entry point. Constants may refer to other constants, including later ones. They are built from literals, operators, casts, `sizeof`, arrays, records, enum cases and fields. They cannot call functions, allocate heap storage, index, slice, use `match` or `else`, or dereference a pointer, including through field access.
- Write an explicit type after the name, as in `let n i32 = 1`. A colon before a type is optional. Numeric literals take a compatible expected width when available. Otherwise integers default to `int` and floating literals to `float`. An integer literal is never a float, so write `1.0`. Mixed widths require an explicit cast.
- Integer types are `i8 i16 i32 i64 u8 u16 u32 u64`. Aliases are `int = i64`, `uint = u64` and `byte = u8`. Floats are `f32` and `f64`, with `float = f64`. Other built-ins are `bool`, `str`, `thread` and `void`.
- Number literals include decimal, binary `0b1010`, octal `0o12`, hexadecimal `0xff`, fractions and exponents. A decimal number cannot start with an extra zero, as in `010`. A single underscore may separate two digits of the same numeric part. A byte literal such as `'a'` is an integer literal in the range 0 through 255. It takes the integer type that is expected or stands beside it. Without one it is a `byte`, as in `let c = 'a'`, but a calculation on literals alone, such as `'a' - 'b'`, is then done in `int`. Where a `byte` is expected it wraps, as in `c = 'b' * 3`. A `byte` wraps at 256, so calculate with letters as in `(c - 'a') as int * 26`. Quoted bytes and strings accept the escapes `\n \r \t \0 \\ \" \'` and `\xNN`, and end on the line where they start.
- Arithmetic operators are `+ - * / %`, bit operators are `& | ^ ~ << >>` and each binary one has a compound assignment such as `+=`. There is no `++`. `+` does not join strings.
- Addition, subtraction, negation and multiplication of unsigned integers wrap at the declared width. On signed integers, a result that does not fit fails `check` between integer literals and named constants, and otherwise stops a program built without optimization or with `--checked`. Any other optimized program wraps, with `--sanitize` too. Compute in the unsigned type where wrapping is meant, as in `(x as uint * 31) as int`. `<<` and `as` drop high bits in every build. Division truncates toward zero. Integer division or remainder by zero and signed minimum divided or reduced modulo −1 fail. A shift count can have any integer type and must be in `0..width`, and the result has the type of the shifted value. Signed right shift extends the sign on supported targets. Floating arithmetic uses the host floating-point environment, and `%` is for integers only.
- `as` converts between any two numeric types, between pointer types and between a pointer and an integer. It turns `bool` and values of an enum without fields into integers and integers into `bool`. An integer keeps its low bits when narrowed. A float truncates toward zero and fails for NaN or a value outside the target's range. The range is checked before truncating, so `-0.5 as uint` fails. No integer converts to an enum.
- `and`, `or`, `not` mean `&&`, `||`, `!`. Logical AND and OR short-circuit. Conditions require `bool`. `while true` without a break needs no return after it. Equality and ordering on strings compare bytes.
- `==` and `!=` compare two values of the same type by their parts: records field by field, slices and arrays item by item, optionals and [enums with fields](#enums-with-fields) by what they hold, and pointers by address. A `List` can also stand beside a slice, an array or a literal, as in `xs == [1, 2]`, and a `Builder` beside a `str`. Two values of `Map` are equal when they hold the same keys with equal values, in any order. Floats keep their own rule, so a value with a NaN in it is not equal to itself. Where a type can contain itself, as in `struct Node { kids List[Node] }`, items in the same storage count as equal without a look at them, NaN included, and two values that nest more deeply than the stack allows stop the program with an error.
- A `thread` has no `==`, and neither has a type with a field that starts with `_` outside the file that declares it, or a value with such a part.

An annotation, function signature or typed peer can set a literal's width. For example, with `let offset i32 = 3`, both `-1 < offset` and `offset > -1` work. Numeric context can also come from a field, an indexed value, an array element or the result of a `match` or `if`. Existing typed values keep their width. Use `as` when crossing widths deliberately. A local name hides an enum of the same name during field lookup.

## Expression order

From tightest to loosest, field access and indexing bind first, followed by prefix operators, then `as`, then the binary levels below. Binary operators at the same level group from the left. As in C, comparisons bind tighter than `&`, `^` and `|`, so write `(x & 4) != 0`. `not` is a prefix operator, so write `not (a == b)`. `-x.floor()` negates the result. On a number, as in `-7.5.floor()`, that is an error, so write `(-7.5).floor()` or `-(7.5.floor())`.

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

Everything is evaluated once, from left to right, except that an assignment evaluates its value before its target. So `n + next(&n)` adds the old `n`, `xs[0] = grow(&xs)` writes to the list as `grow` left it, and `a += f()` calls `f` and then adds to `a`, keeping what `f` did to `a`. In `xs[i] = next(&i)` the index is the new `i`.

When an index or bound calls a function, the chain runs in two steps. First a call or literal that it starts with, the indexes and bounds and the pointers it follows are evaluated, each once and from left to right, as in `grid[row()][column()]`. Only then is the place found and read, so `w.rows[0].cells[w.grow()]` is safe even if `grow` moves the rows.

## Branches and iteration

```pylos
enum Mode {
    Read,
    Write
}
fn describe(mode Mode) -> str => match mode {
    Mode.Read => "reading",
    Mode.Write => "writing",
}

for n in 5..=1 by -2 {
    println(n)
}
```

Match is an expression or a statement. Its subject is evaluated once, then patterns are evaluated in order until one is equal. The subject needs `==`, so no pattern can match an array or an optional. A pattern written twice is an error, also a record if all its fields are literals. An arm can list several patterns separated by commas, as in `1, 2 => "few"`, and runs when any of them is equal. `|` and `or` between patterns are rejected. Only the selected result runs. Arms must return the same value type. Cover both booleans or every enum variant, or end with a wildcard `_ => value`. Other subject types require a wildcard.

As a statement, each arm holds one statement or a block, and `break` and `continue` apply to the loop around the match. When every arm leaves the function, no return is needed after it.

```pylos
fn sign(n int) -> int {
    match n > 0 {
        true => return 1
        false => {
            println("not positive")
            return 0
        }
    }
}
```

Use `if condition { ... } else if condition { ... } else { ... }`, `while condition { ... }`, `break` and `continue`. Parenthesize a record literal used directly in a control header to distinguish its braces from the body.

`if` gives a value where an expression is expected.

```pylos
fn grade(points int) -> str => if points > 89 { "A" } else if points > 79 { "B" } else { "C" }

let n = -4
let size = if n < 0 { -n } else { n }
println(size, " ", grade(85))
```

- `if c { a } else { b }` means exactly `match c { true => a, false => b }`: the types must agree, only the chosen branch runs, and `own` takes its value if it can own both.
- Each branch is one value and the last `else` is required. For more than one step, declare a `var` before an `if` statement and assign in its branches.
- The condition is a `bool` and unwraps nothing. For a default write `(v else b)`.
- A statement that starts with `if` stays a statement, whatever its blocks hold. A function returns the value with `=>` or `return`.

A statement that starts with `{` is a block with its own scope. Its names, its `own` variables and its `defer` calls end with it, and `return`, `break` and `continue` pass through it. Use one to free a large value before the function goes on.

- `for i in lo..hi` excludes hi. `lo..=hi` includes it when reached. Bounds and step evaluate once, left to right. The bounds have the same integer type, and the step can have any. The default step is one. A negative `by` step descends. A step pointing away from the endpoint produces an empty range. Zero fails at runtime.
- `for item in items` iterates over a fixed array by value, a slice by its captured view, a string by byte, the elements of a [collection](#collections-and-iterators) or the values of an iterator. Each iteration binds a copy of the element.
- `for i, item in items` also counts the items from 0 in `i`, an `int`. Over a [`Map`](#imports-and-the-standard-library) or its `view()` the two names are the key and the value, as in `for word, count in counts`. A `continue` counts too. A range takes one name. Name what you do not need `_`. Neither name can be assigned to.
- `defer call(...)` runs at the end of the enclosing block in reverse registration order. Names resolve where defer appears. Arguments are evaluated at exit, after capturing a return value. Break and continue clean up the blocks they leave. Fatal errors and panics do not unwind. To free one value, [`own`](#owned-bindings) is shorter.

The item of a `for` loop is a copy, so assigning to it or a part of it, taking its address, slicing an array in it or calling a method on it that takes a pointer is an error. The same holds for the value of a `Map` entry. To change the element, loop over the indexes, and for a `Map` use the pointer from `m.at(key)`:

```pylos
struct Trader {
    cash int
}

var traders = [Trader { cash: 5 }, Trader { cash: 7 }]
for i in 0..len(traders) { traders[i].cash += 10 }
own stock Map[str, int] = Map.new()
stock.set("bolt", 4)
for name, _ in stock { *stock.at(name) *= 2 }
println(traders[1].cash, " ", stock.get("bolt") else 0)
```

What a pointer or slice in the item refers to is not a part of the copy, so `for r in rows { r.cells[0] = 1 }` is allowed when `cells` is a slice or a `List`.

## Enums with fields

```pylos
import "std/list"

enum Value {
    Null,
    Number(number float),
    Text(text str),
    Raw(text str),
    Array(items List[Value])
}

enum Parsed[T] {
    Ok(value T),
    Error(line int, message str)
}

fn width(v *Value) -> int {
    match v {
        Value.Null, Value.Number => return 1
        Value.Text, Value.Raw => return len(v.text)
        Value.Array => {
            var total = 0
            for i in 0..len(v.items) {
                total += width(&v.items[i])
            }
            return total
        }
    }
}

fn parse(s str) -> Parsed[Value] {
    if s == "" {
        return Parsed.Error(1, "nothing to parse")
    }
    return Parsed.Ok(Value.Text(s))
}

var list = Value.Array(List.new())
defer list.items.free()
let first = parse("abc")
if first == Parsed.Ok {
    list.items.push(first.value)
}
list.items[0].text = "changed"
list.items.push(Value.Null)
assert(width(&list) == 8 and list.items[1] == Value.Null)
```

A case can declare fields in parentheses, each with a name and a type. `Value.Text(s)` makes a value from the fields in order. A slice field does not accept an array literal, which would not outlive its block. A case without fields is written `Value.Null`. A name such as `Value.Text` alone stands for the case in a pattern or beside `==` and `!=`, which test only the case.

- Fields are read and written on the value, also through a pointer. `v = Value.Null` or `*v = Value.Null` changes the case.
- A pattern names a case and binds nothing. The subject can be the enum, a pointer to it or a path such as `e.kind`. Only its tag is copied. A match without `_` must cover every case.
- Inside an arm, naming a field of the subject that not every case of the arm has is a compile error. After `_` it is one when none of the remaining cases has the field. An arm that uses the subject as a whole, as in `*v = Value.Null`, `change(v)` or `v == Value.Text`, may change or test the case, so its reads are checked at run time instead. The compiler does not see a change through another name. After `let tok = &l.tok`, a call of `l.next()` can change the case of `tok`, so match again before you read a field of the new case.
- Every other read or write of a field that some case lacks tests the case at run time, in every build. The wrong case stops the program with a message such as `Value.Null has no field 'text'`. No test is needed for a field that every case has, or in an arm whose subject is a `let` or a parameter that is not a pointer.
- The result of a call has to be stored before its fields are read, because nothing could test its case first.
- Cases may use the same field name only with the same type. It is then one field, which stays readable in an arm that they share.
- Fields of different cases share storage. A value holds a four-byte tag and its largest case, with alignment. It can be a little larger, because a shared field has the same offset in every case. Zeroed storage, as from `alloc` or `Map.at`, holds the first case with zeroed fields.
- An enum contains itself only through a pointer, slice or `List`, like a record.
- A generic enum infers its type arguments like a function. A case that does not mention a parameter takes it from the expected type, as in `return Parsed.Error(1, "...")`.
- `==` compares two whole values, the case and its fields. `value == Shape.Circle` only tests the case. Values cannot be hashed or converted to a number. A pointer to a field, or a slice of an array in one, is invalid once the case changes. The compiler does not check that.

## Optional values

```pylos
import "std/text"

fn half(n int) -> ?int {
    if n % 2 != 0 {
        return none
    }
    return n / 2
}

fn quarter(n int) -> ?int {
    let h = half(n) else return none
    return half(h)
}

if let q = quarter(12) {
    println(q)
}
let n = "oops".to_int() else 0
assert(n == 0 and quarter(6) == none)
```

`?T` holds a `T` or `none`. A `T` converts to `?T` where one is expected. An optional cannot hold another optional, so a generic function that returns `?T` has no version for `T = ?int`. A record around the inner one, such as `struct Slot { value ?int }`, can be the `T`. For a pointer, a `*T` that can be `null` needs no optional. `none` needs a known optional type.

- `let x = value else { ... }` binds the value. Its block must return, break, continue, panic, die or exit. It also works with `var`. An annotation gives the type of `x`, without the question mark. An assignment to an existing variable takes the same block, as in `x = value else { return }` or `total += value else { break }`.
- `else return`, `else return result`, `else break` and `else continue` stand for a block with that one statement. They end a `let`, `var` or assignment and stay on its line, so they cannot be used inside brackets, in a header or after an expression that is a statement or a `return` value. The result can have a default of its own: `let x = a else return b else 0` returns `b else 0`. `fmt` keeps the form that was written.
- `value else other` is the value inside, or `other`, which is evaluated only for `none`. It binds more loosely than every operator, so use parentheses inside a larger expression, as in `(s.to_int() else 0) + 1`, and in the header of `if`, `while`, `for` or `match`. Outside brackets, `value else` and the start of `other` stay on one line.
- `panic(...)`, `die(...)`, `exit(...)` and a call of a function [that never returns](#functions-that-never-return) end the program, so they can stand where a default, an arm of a `match` or a branch of an `if` gives a value of any type, as in `(s.to_int() else die("not a number: ", s)) + 1` and `_ => panic("no such case")`. At least one arm or branch must give a value.
- `if let x = value { ... } else { ... }` binds x in the first block. `while let x = value { ... }` evaluates value before each pass and stops at `none`. With `own` in the place of `let`, the block also [frees](#owned-bindings) x.
- `==` and `!=` compare an optional with `none` or with a plain value, which is equal when the optional holds it. Two optionals are equal when both are `none` or hold equal values. Zeroed storage is `none`.

### Failures with a reason

`none` and `false` do not say what went wrong. A function whose caller needs to know returns an enum, or an owned `?str` when it has no value to return.

```pylos
import "std/io"
import "std/text"

enum Result[T] {
    Ok(value T),
    Error(message str) // always owned
}

fn parse_port(s str) -> Result[int] {
    let port = s.trim().to_int() else return Result.Error(concat("not a port: ", s))
    return Result.Ok(port)
}

fn load_port(path str) -> Result[int] {
    own s = io_read(path) else return Result.Error(concat("cannot read ", path))
    let port = parse_port(s)
    if port == Result.Error {
        defer free(port.message)
        return Result.Error(concat(path, ": ", port.message))
    }
    return port
}

test "a bad port" {
    let port = parse_port("x")
    assert(port == Result.Error and port.message == "not a port: x")
    free(port.message)
}

let port = load_port("/none/port.txt")
if port == Result.Error {
    println(port.message)
    free(port.message)
}
let _ = io_write("/none/log.txt", "done")
```

- Make every message with `concat`, even a fixed one, so that whoever handles the failure can free it. Only a script or test on Linux reports the free of a literal, when it runs.
- `return port` hands on both the value and the message, but only from a function with the same result type. Otherwise write `return Result.Error(port.message)`, and do not free the message.
- A call that returns an optional, an enum or, from the standard library, a `bool` cannot be a statement or follow `defer`. This makes a failed `io_read` or `io_write` hard to overlook. The rule holds for your own functions too, whatever their enum means. Test the result, or write `let _ = io_write(...)` to ignore it on purpose. After `defer`, call a function of your own that does so. A generic function that returns `T` or `?T` hands back an item, so `xs.pop()` and `m.remove(k)` can stand alone, and so can a method named `next`. Other ignored results are not reported.

### Functions that never return

A function without a result never returns when each way through its body comes to `panic`, `die`, `exit` or a call of another such function, and no `return` comes before that. A call of it then counts as `die` does: no `return` is needed after it, and it can stand for a value after `else`, in an arm or in a branch.

```pylos
fn fail(line int, message str) {
    eprintln("line ", line, ": ", message)
    exit(2)
}

fn digit(line int, c byte) -> int {
    if c.is_digit() {
        return (c - '0') as int
    }
    fail(line, concat("not a digit: ", char(c)))
}

let count = "12".to_int() else fail(1, "not a number")
println(count + digit(1, '7'))
```

A call of a method counts when the method of that type never returns, whatever other types have a method of that name. Inside a function whose own end is in question, the type of the receiver has to be plain from what is written. A name means there what it means everywhere: the innermost variable or parameter whose scope has the call in it. These receivers are plain:

- a parameter, or a variable of `let`, `var` or `own` with a type beside its name,
- a variable without one whose value is itself plain, also through any number of other variables, but not with an `else` after it,
- a record such as `Log { n: 1 }`, and the result of a function or method whose declaration names its type,
- a field of a plain struct, `&x` and `*x` of a plain `x`, and the name of a type, as in `Log.stop()`.

With any other receiver the call counts as one that returns: a `const`, the variable of a `for`, `if let` or `while let`, a variable from `value else other`, an item such as `xs[0]`, the value of an `if`, a `match` or `x else y`, the result of a cast or of a function built into the language, such as `concat` or `len`, which has no declaration, a literal such as `"a"`, and any type with type arguments or that is a type parameter. Copy it first into a variable with a type, as in `let log Log = logs[0]`. A loop does not count, not even `while true`.

Functions can call each other in a circle, in any order. A call back into the circle does not count by itself, so each way needs an end outside of it: `fn f(n int) { f(n + 1) }` counts as a function that returns, and so does one that ends on one way and calls itself on another. It counts once a `die` comes after both.

Unlike after `die`, other statements may follow the call, and the checks of [memory](#mistakes-that-check-finds) take them as if it returned.

## Generic declarations

```pylos
struct Stack[T] {
    items []T,
    count int
}

fn peek[T](s *Stack[T]) -> ?T {
    if s.count == 0 {
        return none
    }
    return s.items[s.count - 1]
}

var s = Stack { items: alloc(str, 1), count: 0 }
defer free(s.items)
assert(peek(&s) == none)
```

A struct, enum or function lists type parameters in brackets. The compiler makes one copy for each distinct set of types. Types are written out, as in `Stack[int]`. They cannot be written at a call or record literal, which infer them, first from arguments with a known type, then from the expected type and last from the defaults of literals. A body is checked for each set of types that is used, so an unused generic function is not checked. Any operation valid for the actual types is allowed. `main` and extern functions cannot be generic.

## Methods

```pylos
struct Point {
    x int,
    y int
}

fn Point.origin() -> Point => Point { x: 0, y: 0 }
fn Point.shift(p *Point, dx int) {
    p.x += dx
}
fn Point.sum(p Point) -> int => p.x + p.y

var p = Point.origin()
p.shift(3)
assert(p.sum() == 3 and Point.sum(p) == 3)
```

A function whose name starts with a type and a dot belongs to that type. The type can be a struct, an enum or a built-in scalar such as `str`, and any file may add to it. Aliases share methods, so `int.half` is `i64.half`.

- `value.name(args)` calls the function with value as its first argument. If the method takes a pointer, the call passes the value's address, so the value must be a mutable place. If the value is a pointer and the method takes the record itself, the call dereferences it.
- `Type.name(args)` calls the function with exactly the arguments shown. A variable with the same name as the type hides it.
- Methods are resolved during compilation from the static type. They can be generic, with type parameters after the full name. A field and a method may share a name, because functions are never stored in fields.
- `extern fn float.sqrt(x float) -> float` declares a foreign method. It calls the C function `sqrt` without taking the name from the program.

## Collections and iterators

```pylos
import "std/list"

struct Team {
    name str,
    scores List[int]
}

struct League {
    teams List[Team]
}

fn best(league League) -> int {
    var top = 0
    for team in league.teams {
        for i in 0..len(team.scores) {
            if team.scores[i] > top {
                top = team.scores[i]
            }
        }
    }
    return top
}

var league = League { teams: List.new() }
league.teams.push(Team { name: "Red", scores: List.new() })
league.teams[0].scores.push(3)
league.teams[0].scores[0] += 4
assert(best(league) == 7 and len(league.teams[0].scores[..]) == 1)
```

A record whose `view` method takes only the record and returns a slice or `str` stands for those elements. `x[i]`, `x[i] = v`, `&x[i]`, `x[a..b]`, `len(x)` and `for item in x` then mean the same as with `x.view()`, on the record or on a pointer to it. `List` and `Builder` are such records, and your own can be.

- `x`, the index and `view` run once each, and `view` runs last. Bounds are those of the view, so a list checks its count and not its capacity. The error names your line.
- `x[i]` borrows nothing after the expression. `&x[i]`, `x[a..b]` and a `for` loop borrow the elements, so do not add to the collection while you use them.
- `List.view` takes the list by value. A list in a parameter or a `let` can therefore be read, and its items changed, like those of a slice. Adding or removing items needs a `*List[T]` or a `var`. A `view` that takes a pointer needs a mutable place.
- A `get` method gives a type no index. Only `view` does. A type with a `view` and a `get` that takes a key is looked up by key, so `m[key]` is an error that names `m.get`. A `get` that takes an `int`, in a type with no `set`, reads by position, so the `view` can be indexed.
- A receiver or `&place` runs its indexes and follows its pointers in turn with the other arguments. So in `rows[f()].cells.push(g())` f runs before g, and `t.cur.kids.push(t.child())` adds to the old `t.cur` even if `child` changes it. Its address is taken after all of them, so `w.rows[0].cells.push(w.grow())` is safe although `grow` may move the rows. Pointers and views are not looked up again, so one from `m.at(key)`, or `xs[..]` in `sum(xs[..], grow(&xs))` and `&xs[0]` in a record literal before `grow(&xs)`, is stale once the storage moves.
- `p[i]` on a pointer to such a record indexes its elements. To step through several records in memory, write `view(p, n)[i]`.
- In an optimized loop that writes through a pointer to a list, the compiler may read the list again after each write. A slice taken before the loop avoids that.

A record whose `next` method takes a pointer to it and returns an optional is an iterator. A `for` loop calls `next` before each pass and stops at `none`. An iterator in a `var` moves along, so you can take a header line with `rows.next()` and loop over the rest. Any other is copied first. In `for x in w.readers[f()]` the index runs once, and the loop finds that reader again for each pass, so the body may add to the list. It keeps to the pointers it followed at first, so in `for x in node.items` the body may change `node`.

The `next` of a linked list returns another node, not the next value of the same iterator, so `for` rejects a `next` that returns a pointer to its own type. Write a `while` loop.

A `view` can also return an iterator, as that of `Map` does. Then `for item in x` loops over it, and there is no index or slice. With two names, the first counts what it gives, unless that comes from a `Map`. If a record has a `len` method that takes only the record and returns `int`, `len(x)` calls it, whatever its `view` returns. Inside that method, `len` of its own parameter counts the view.

## Storage and ownership

```pylos
struct Point {
    x int,
    y int
}
fn advance(p *Point) {
    p.x += 1
}

var p = Point { x: 0, y: 1 }
advance(&p)

var a [4]int = [0; 4]
let middle = a[1..3]
middle[0] = 7
assert(a[1] == 7)

own buf = alloc(int, 1024)
buf[0] = p.x
```

A record literal names each field exactly once, or ends with `..`, as in `Point { x: 1, .. }` and `Point { .. }`. The fields that it does not name are then zero, as in storage from `alloc`: a number is 0, a `bool` false, a string or slice empty, a pointer `null`, an optional `none` and an enum its first case. A zeroed `List`, `Map` or `Builder` is an empty one. A name alone stands for a field and the variable or constant of that name, so `Point { x, y: 2 }` means `Point { x: x, y: 2 }`. Fixed arrays such as `[3]int` and records copy on assignment, calls and returns. Array lengths are positive integer literals, not constants. `[x; n]` evaluates x once. `[]` is an empty slice where a slice type is expected. Use a slice to share storage. An array literal passed where a function expects a slice, as in `total([1, 2, 3])`, lasts as long as a variable declared just before that statement. Only a parameter written as `[]T` accepts one. A list of slices or a spawned call could keep it for longer, so both reject it. Returning such a literal through a call, as in `return id([1, 2])`, is rejected when the compiler can see that every result of `id` is a view of that parameter. It does not see through a `var`, a record or a method call inside `id`, and it accepts a function that only sometimes returns such a view. The caller can then get storage that is already gone.

| Form | Meaning |
| --- | --- |
| `[]T` | Pointer and signed 64-bit element count. Copying it shares storage. A let binding fixes the view and allows element writes. |
| `a[lo..hi]` | Half-open view. Bounds default to zero and length. A fixed array must be a `var` to be sliced, even if the slice is only read. |
| `str` | Read-only byte view. Indexing returns a byte. Slicing counts bytes and may split UTF-8. Embedded NULs are supported. |
| `*T` | Raw pointer. `&x` needs a mutable place. `*p` dereferences. `p.field` dereferences a pointer to a record. `null` needs a pointer context. |
| `alloc(T, n)` | Zero-initialized heap allocation returning a slice. Fails for a negative count or when memory runs out. |
| `free(x)` | Release the allocation behind a slice, `str` or pointer. Free each one exactly once. |
| `data(slice)`, `data(str)` | Raw pointer to the first element. `data("")` is null. Never write through a string's pointer. Pointer indexing has no bounds check. |
| `view(p, n)` | Borrow n elements at p. Fails for a negative n, or a null p with a nonzero n. You must supply a valid size, alignment and lifetime. |
| `text(bytes)` | Borrow a byte slice as a string without copying. |
| `sizeof(T)` | Host storage size in bytes including padding. |

Indexing arrays, slices and strings uses an `int` index. Invalid indices, slice ranges and null dereferences are checked in optimized builds too. A view cannot outlive its storage. Never free a literal, a program argument from `arg`, a subslice or stack memory. A function may free a slice it was passed when it owns the allocation. Avoid copying large arrays onto the stack. Memory management is manual.

### Arena blocks

An arena block owns the memory that is allocated while it runs, so nothing in it needs a `free`. Only a collection from outside keeps its storage outside, as below.

```pylos
struct Node {
    value int
    next *Node
}

fn sum(n int) -> int {
    arena {
        var head *Node = null
        for i in 0..n {
            let node = data(alloc(Node, 1))
            *node = Node { value: i, next: head }
            head = node
        }
        var total = 0
        while head != null {
            total += head.value
            head = head.next
        }
        return total
    }
}

assert(sum(5) == 10)
```

- What the block or anything it calls allocates on the same thread belongs to it. All of it is released together when the block ends, also through `return`, `break` or `continue`. A return value is computed first and a `defer` in the block runs before the release.
- `free` still works inside the block and is not needed, except for storage that lies outside, such as the text that `take()` gives from a `Builder` or `JsonWriter` made before the block. An optimized program without `--checked` then keeps the memory until the block ends.
- Memory belongs to the innermost block that runs, also when that block is in a calling function.
- A `List`, `Map` or `Builder` has its storage where it is itself: in a variable with the arena that runs at the declaration, in an item or a field with the memory that holds it. So a collection that was made outside the block can collect results in it and outlive it, also in a value of a `Map` or an item of `alloc(List[int], n)`. One made inside goes with the arena, and `check` rejects storing it outside, also while it is empty: write `grid[0] = List.new()` and fill `grid[0]`. Storage outside every arena is ordinary memory, and still needs its `free`.
- A copy of a collection, such as a parameter or `var c = xs`, keeps the place of the one it was copied from, also when that one is still empty. So `out = add(out, 1)` in the block leaves `out` with storage outside, where `add` copies its parameter, pushes and returns it. `List.new()` has no place yet and gets that of the variable, item or field it is stored in.
- A collection that has storage keeps its place, also after `free` and `take`. A list that grew in a variable of the block is still in the arena when it is then stored outside. What `b.take()` gives lies where the builder does, and outside every arena it needs its `free`. A type of your own that grows with `alloc` gets memory of the arena that runs.
- A collection that needs more storage after its arena ended, or on a thread other than the one that runs its arena, stops the program, also an optimized one. A thread may make a change that fits in the storage there is, in every kind of run, as after `reserve`.
- A thread started inside the block does not share it, and what the thread allocates is ordinary memory. The thread cannot free or resize memory of the arena. It may use it if it is joined before the block ends, in one of the two forms that an [owned value](#owned-bindings) needs, and the compiler rejects any other. This also counts what a function of your own returns in the block, an item or field that is read out of memory of the arena, and `&` of a variable of the block.
- Using the memory after the block ended is a mistake like any use of freed memory. A script or `pylos test` reports it. Memory that a C function allocates, also with `realloc` of null, is not part of the arena.
- `own` works in the block and is not needed for memory. Owned values and each `defer` of the block run in reverse order, and the arena is released after them. An `own` from outside keeps its value and its place, so an owned collection can be filled in the block. Memory of the arena cannot be handed over: `return x` of an owned `x` from the block is rejected.
- The compiler rejects memory that clearly leaves the block: the direct result of `alloc`, `concat`, `stdin` or a library function whose result is owned, or a collection that a variable of the block was declared with, also through a variable, a slice or `&` of an item, that is returned, assigned to a place from outside, or stored in a collection from outside with `push`, `insert`, `set` or as the key of `m.at`. That includes such memory in a record, enum case or array literal, and in one arm of a `match` or the fallback of an `else`. A `Map` keeps a new key, so make a key that is not a literal or a view of older text before the block, or count in a map that is made in the block. It accepts what is not certain, such as memory in a struct that a variable holds or from a function of your own, and leaves that to a checked run.
- An optimized program reserves a range of addresses when the first arena takes memory. That uses no memory, but a limit such as `ulimit -v` counts it, so the range takes at most an eighth of the limit. Blocks that do not fit in it come from ordinary memory, and are released with the arena like the others.
- An arena that has to grow while arenas inside it run takes at least one page of memory, often 4 KB, for itself. This adds up when 100,000 calls that each have such an arena are active at once.
- `arena` is a name everywhere else. It starts a block only as the first word of a statement with `{` after it.

### Invalid memory use

The compiler rejects the mistakes in the next section. A script or `pylos test` finds most others when the code runs. An optimized build looks only with `--checked`. [Memory checks](tooling.md#memory-checks) lists what they cover.

### Mistakes that check finds

`check`, and so every build and run, rejects a mistake with memory when the text of one function shows that it happens each time that place runs:

- `free` of borrowed storage, such as `free("literal")`, `free(arg(0))`, `free(a[1..])`, `free(&a[2])`, `free(s.trim())`, the address of a local variable, or a view of a `List`, `Map` or `Builder` variable. In a name that keeps its first value, a slice from `0` or from an index that is not written out counts only with `let`, since it may be all of the memory.
- `return` of an address or view of local storage, such as `return &x` or `return a[..]` for a fixed array `a`. This includes a variable that never had another value, and a field of a returned record or enum case.
- A store of such a value through a parameter, as in `*out = a[..]`, `out.p = &x` or `rows.push(a[..])`, when nothing that follows in the function could take it out again. A view of what `own` or a `defer` of the function frees counts too, here and in the next rule.
- `return` of a thread that was given such a value, as in `return spawn work(&x)`.
- `view(&x, 2)` for one variable `x`, and `view(&a[1], 4)` when the array `a` has fewer than 5 elements. Only a length and an index that are a number or a `const` count.
- `return` of what a `defer` of the function frees, such as `return s` or `return s[1..]` after `defer free(s)`, and `return xs[..]` after `defer xs.free()`. This includes a field of a returned record or enum case, but not a returned `List`, `Map` or `Builder` itself.
- A use of `x` in a statement after `free(x)` in the same block or in a block inside it, until `x` is assigned. In a loop, an assignment further down in that loop counts too, since it may have run before. This includes a use through a name that refers to the same memory, and `return` of `x` or of a part of it, such as `return x[1..]`.
- A second `free` of the same memory. This includes `free(x)` while a `defer free(x)` or `own x` waits to run, unless `x` is assigned later or the program could end first. A name that is declared as `null`, `[]` or `""` and never changed has no memory, so it may be freed and used again.
- A use of a view of a `List`, `Map` or `Builder` variable, such as `xs[a..b]`, `&xs[i]`, `b.view()` or `m.at(k)`, after a change to it in the same block or in one around it. The change can also stand earlier in the same line, as in `println(xs.remove(0), v[0])`. The changes are `push`, `insert`, `remove`, `add`, `add_byte` and `free`, `clear` of a `Map`, and `remove` of the same key written out twice. `push`, and `insert` or `remove` at another index than `0`, count only for a list that starts as `List.new()` in the function, is not lent with `&` and has no call of `reserve`. `add` counts when some argument is a number, a `bool` or text written out.
- A deferred call that uses what is freed or changed by the time it runs, such as `defer println(s)` before or after `free(s)`, or before `defer free(s)`, which runs first. The deferred calls of a block run together or not at all, so a condition, a loop or a call that may fail after them changes nothing. There is no error if no way through the rest of the block comes to its end or leaves it, because each comes to a call that never returns or to a `while true` that nothing leaves. `panic`, `die`, `exit`, `assert(false)`, the C functions `exit`, `_exit`, `_Exit`, `abort` and `quick_exit`, and a function whose every way ends like that never return. Every other call counts as one that returns, also `join` of a thread, a call back into a circle of functions, and a method on a value whose type is not plain from the declarations, such as an item of a list. After a `free` that is not deferred, a loop or a call that may not return does count, since the program could stop between the two. Write `defer free(s)` above the other `defer`.
- A `List` that is passed by value to a call when a later argument of the same call is a `remove` that ends its views, as in `println(xs, xs.remove(0))`. The call gets the list as it was before. `remove` of a `Map` and `pop` of a `Heap` may find nothing to take out, and a function that gets the collection with `&` may change nothing, so there `check` only [warns](#warnings).
- One of these changes to `xs` in the body of `for x in xs`, also in a block of its own or an arena block there, unless a statement after it may leave the loop. A change in an `if`, a `match` or an inner loop is accepted, since it may not run, but `check` [warns](#warnings) about one of a list. A `Map` may remove keys.
- Reading `xs[i]` after `free_all(xs[..])` in the same block, or calling `free_all` or `m.free_values()` twice, when nothing between the two could give the collection other items. The same goes for a value that was taken before the call, as in `let x = xs[i]` or `let v = *m.at(k)`. The items have to be ones that `own` frees with `free(x)`.
- The misuse of an [owned binding](#owned-bindings).

It follows a `let`, a `var` that is never assigned again and whose address is not taken, and a call to a function whose every result it can trace to one parameter or to storage nobody may free. It does not look into the values of conditions, fields, items of a collection or what a called function frees or stores. Where one of these leaves a doubt, it accepts the program. For one name it looks at the last 200 frees or changes before a use, and in a call at the first 40 changes that a function makes through its parameters. The time grows with the size of the program, but faster for a function with thousands of names that are each freed and assigned again in a loop. A view taken through a pointer to a collection counts only until a call of a function of the program, of `join(thread)` or `sleep`, or of a library function that calls a method `before` of the program or is given items which hold or point to collections, such as `reverse(rows[..])` for a list of lists. Such a call may put another collection where the pointer leads.

A use reads or writes the memory. These are uses:

- `x[i]`, `*x`, a field through a pointer, and a `for` over `x` or its `split`, `words`, `fields` or `lines`, or their `to_list`
- text or a slice that is printed or given to `concat`, `panic`, `die` or `Builder.add`, and a `List` or `Map` there after `free_all` or `free_values`
- text that is compared, matched with a text pattern or hashed
- an argument of a C function
- the first argument, or the receiver, of `trim`, `to_lower`, `to_int`, `to_float`, `to_date`, `starts_with`, `ends_with`, `find`, `contains`, `char_count`, `utf8_error`, `replace`, `to_upper`, `join` of texts, `List.from`, `free_all`, `count`, `sum`, `fill`, `clone`, `sort`, `sort_by`, `sort_with`, `reverse`, `json_parse` and the `io_` functions
- a pointer to a `List`, `Map`, `Builder` or `JsonWriter` whose items or methods are used, a text key for `at` and `set` of a `Map`, and text for `key` and `add` of a `JsonWriter`

Copying the value is not a use, and neither is `len(x)`, a slice of `x`, `==` between slices, which reads the items only when the lengths are equal, comparing or printing a pointer, storing it or passing it to a function of the program. A copy still refers to the freed memory, so reading through the copy is a use.

One rule holds for every place where a use can stand, a whole line or a part of one. A use counts if the `free` or the change surely ran before it whenever the use is evaluated. A run may skip the use: it can stand in an `if`, a loop, an arm or an `else` block, after a `return` that may leave the function, in the condition of an `else if`, on the right side of `and` or `or`, after the `else` that gives a default, in a value or a later pattern of a `match`, or after the condition of an `assert`. Then the message says that the mistake happens whenever that place runs. A `free` or a change that may not have run never counts, and neither does one in a part of a line that may be skipped:

```text
free(s)
if verbose { println(s) }       // rejected: s is freed whenever this line runs
assert(ok, "bad ", s)           // rejected: s is freed whenever the assert fails

if done { free(s) }
println(s)                      // accepted: s may not be freed
```

A block that stands alone and an [arena block](#arena-blocks) always run, so a `free`, a change or a `defer` in one counts for the code after it too. In an arena block the same rules apply: `free(x)` ends `x` there as well. A run stops at a later use, and so does an optimized program built with `--checked`. Without it, an optimized program keeps the memory until the block ends.

Pylos 1.0 accepted all of these but the first two in their direct forms, and left them to checked runs. A few do no harm when there is no data: a view of an empty list or `Builder` after a change, `free(&xs[0])` or `free(b.view())` when nothing else frees the collection, a change of a list or map with one item in its own loop, such as `push` or `clear`, a second `free` of an `x` that happens to be `null` or an empty literal, `free_all` twice on a list without items, using `x` after `free(x)`, or an item after `free_all`, when it happens to be `""`, printing a slice after its `free` when it has no items, a `free` of a view that happens to start where its allocation starts, such as `free(s.trim())` when `s` starts with no space, storing an empty slice of a local array, and storing the address of a local variable in scratch storage of the caller, such as `slots[0] = &x`, that only the function itself reads. They break the same rules and are errors too. For the last one, clear the place before the return, or keep the scratch storage in a local variable.

### Owned bindings

```pylos
import "std/list"
import "std/text"

enum Names {
    Ok(all List[str]),
    Error(message str)
}

// A copy of each word. The caller frees them and the list.
fn copy_words(s str) -> Names {
    own all List[str] = List.new()
    own note = concat("no words in ", len(s), " bytes")
    for word in s.words() {
        all.push(concat(word))
    }
    if len(all) == 0 {
        return Names.Error(note) // frees all, and hands over note
    }
    return Names.Ok(all) // frees note, and hands over all
}

let names = copy_words("red green")
if names == Names.Error {
    own message = names.message
    println(message)
    return
}
own all = names.all
defer free_all(all[..]) // frees the words, before all is freed
assert(len(all) == 2 and all[1] == "green")
```

`own x = value` declares a variable and frees its value when the block ends. It takes a type and an `else` like `let`. After an `else` that leaves, there is nothing to free.

- The value must be one that the block may free: the result of `alloc`, `concat` or `stdin`, of a function or method of the program, or of a library function that hands over what it returns, such as `io_read`, `List.new` or `clone`. A record or enum case may stand there too. `xs.pop()`, `xs.remove(i)` and `m.remove(key)` take the item out of the collection.
- `own left = pair.left` takes a field out of a record or enum case of the program. The record does not own it any more, so nothing else may free it. This is how a value leaves a result, as in `own all = names.all`. It is refused for the field of another `own` variable whose type has a `free` method, because that method may free the field too.
- Anything else is refused, because something else owns it: a literal, another variable, a parameter, an item `xs[i]`, a slice, and library results that borrow, such as `m.get(key)` or `s.trim()`. A result that is a view of an argument counts as that argument. The message says what to write: a copy, `let`, or a call that takes the item out. A function that is to free its parameter says `defer free(s)`.
- Every value that a variable can get must be one that the block may free, also each fallback after an `else` and each arm of a `match` and branch of an `if`. An empty `""` or `[]`, `null` and `none` are harmless, so `own s = io_read(path) else ""` works. For other text write a copy, as in `else concat("none")`, or leave, as in `else return`.
- A value whose type has a `free` method, such as a `List` or your own record, is released as by `x.free()`. So is a pointer to such a type. Any other slice, `str` or pointer is released as by `free(x)`. An optional of one of these is released only when it holds a value. Any other type is an error.
- `if own x = f() { ... }` and `while own x = f() { ... }` unwrap an optional like `if let` and `while let`, and free its value when that block or pass ends. With `none` there is nothing to free. `while own item = items.pop() { ... }` empties a list of owned values.
- For a pointer to a type with a `free` method, `own` calls that method and nothing else, so the method must free the pointer too. If it frees only what the value holds, the block that the pointer refers to is left. `pylos test` and `pylos run --leaks` report that.
- It happens wherever the block is left, also by `break`, `continue`, `return` or the `else` of a later statement, and at the end of a script. The order is that of a `defer` on the next line, so the last value is freed first.
- `return x` gives the value to the caller and does not free it. So does a return with `x` in a record, an enum case or an array in one of these, as in `return Names.Ok(x)` or `return Pair { left: x, right: y }`. Other owned values are still freed. In `return f() else x` and in a `match` after `return`, each path hands over its own value and frees the rest. To return something that depends on `x`, such as `x[1..]`, return a copy.
- The variable is mutable like a `var`, so `x.push(1)`, `x[0] = 1` and `&x` work. Only `x = other` is an error, because the first value would be lost.
- Freeing a list does not free what its items own. `free_all(xs[..])` from `std/list` frees every item in the way `own` in the calling file would, and `m.free_values()` does that for the values of a map. An item that has nothing to free, such as an `int`, is an error. Neither frees the collection itself or the keys of a map, and the items cannot be used afterwards. A record with owned fields needs a `free` method for this.

The compiler rejects a second `free` of the variable and a returned view of it. It also rejects keeping `x` where it lasts longer than its block:

- in a `List` or `Map`, by `xs.push(x)`, `xs.insert(i, x)`, `xs[i] = x`, `m.set(k, x)`, or as a key of `m.set` or `m.at`,
- by `last = x` or `r.name = x` for a variable declared before `x`, or for a parameter and what it points to.

The same goes for what contains `x` or is a view of it: a `let` name for it, `x[1..]`, `x.trim()`, `Job { name: x }`, an enum case or an array. A variable that is declared after `x` may take it. It then refers to `x`, so it cannot be returned or stored in something that lasts longer, unless it was cleared or changed in another way that may have dropped the value.

The compiler goes by where the names are declared. It also rejects a collection that is emptied in time, or that ends in the same block as `x` but was declared before it, and `m.at(x)` where the map has an equal key already. There, store a copy, or declare `x` with `let` and free it yourself.

A thread that is given `x`, or anything that refers to it, must be joined before `x` is freed. That includes `x` in a record or collection, a slice or view of it, `&` of anything in it, and `x` as the receiver of a method. The compiler accepts two forms:

- `let t = spawn show(x)` or `var t = spawn show(x)`, and `join(t)` of the same variable on every way to the end of the block, with no other value for `t` between them. `defer join(t)` after the `spawn` covers every way at once.
- Threads kept in one array, slice or `List` variable, by `ts[i] = spawn show(x)`, `ts.push(spawn show(x))` or an array literal, and after the last of them a loop over that whole variable that joins each item: `for t in ts { join(t) }`, or `for i in 0..len(ts) { join(ts[i]) }`. Each store has to have a [place of its own](#a-place-for-each-thread).

```pylos
import "std/list"

fn show(s str) {
    assert(s == "job 1")
}

own x = concat("job ", 1)
let t = spawn show(x)
var ts List[thread] = List.new()
defer ts.free()
for _ in 0..3 {
    ts.push(spawn show(x))
}
join(t)
for each in ts {
    join(each)
}
```

`join(spawn show(x))` is fine as well, and so is a thread before a `while true` that nothing leaves, because `x` is then never freed. The compiler rejects every other form at the `spawn`, also where it would be right: a `join` in one branch only, a `return`, `break` or `continue` before it, or one through a copy, a pointer, a field or a function of your own. A call that gets `&t`, or a method that takes its value by pointer, may put another thread in `t`, so it comes after the join. Deferred calls run in reverse order. A `defer` of such a call therefore stands before `defer join(t)`. Write one of the two forms.

#### A place for each thread

A thread is lost when another value takes its place in the list before the join. So the function has to make the list itself, with `alloc`, `List.new()` or an array literal, and use it for nothing but to store, read and join threads, for `len` and to free it. A second name for it, a slice of it as a value or a call that gets it is an error at the `spawn`, wherever it stands in the function. A method that you declare yourself, such as a `List.last` of your own, is a call that gets the list where you call it. `len(ts)` calls a `List.len` of your own. To join the threads in another function, start them there too. While the threads run, nothing may take one out of the list or move it, so `pop`, `remove`, `insert`, `truncate` and `clear` come after the join. A `defer` that names the list, such as `defer free(ts)`, has to stand directly in the block that declares the list. The value that is stored is a `spawn`, or an `if` or `match` with a `spawn` as each of its values. `[spawn show(x); 4]` starts one thread and stores it four times, so it is an error unless stores by index replace the copies. In a loop, `ts.push(spawn show(x))` on a `List` always has a place of its own. A store by index has one in these forms:

- `ts[i] = spawn show(x)`, where `i` is the variable of a `for` around it over a range, or the position in `for i, item in items`. `ts[i + 1]` and `ts[i - 1]` with any number count too.
- `ts[i * w + j]`, where `i` and `j` are the variables of two `for` loops, one inside the other, and that of `j` goes over `0..w`. `w` is the same number or name in both places. The order in the sum and in the product is free, as in `ts[j + w * i]`.
- `ts[k]` in a loop, where `k` is a `var` that changes in it by `k += 1`, or by `k -= 1`, with any positive number. No line of the function may move it the other way or take its address, and none may set it to another value while the threads run.

Outside of a loop, one store can have any index. Two stores that can both run before the join are apart if each index is a number or the variable of a `for` over a range without `by`, and the ranges are apart as they are written: `ts[0]` and `for i in 1..9`, or `0..n` and `n..m`. Such a bound, and `w` above, is a number, a `const`, a parameter or a `let` that is declared before the loops. A name counts as what it was declared as there, so an inner `let n` is another bound than the `n` around it. Three or more ranges have to be apart by numbers, as in `0..2`, `2..4` and `4..9`. For another bound, write `let n = len(items)` first. In a `for`, two stores at the same `ts[i]` are fine in different branches of an `if` or `match`. Anything else is an error, also where it would be right. Two stores at `ts[k]` in a row with `k += 1` between them are one example, and `ts[k]` for the keys `k` of a `Map` is another.

The rule takes the arithmetic of the program to be right, and each index to be inside of the list. A checked run verifies both, and a program that is built with `--release` does not. It does not cover a value that is declared with `let` and freed by hand. Free that only where every thread that uses it has been joined.

A thread that is started in a function that the block calls, as in `let t = start(x)`, cannot be seen, and neither can `x` in the result of your own function, as in `spawn work(new_job(x))`. A checked run reports it when such a thread uses `x` too late.

It does not see what your own functions store, as in `keep(&xs, x)`, a store through a pointer or slice in a local variable, or the second of two owned values in one variable. A script or `pylos test` finds those mistakes when the code runs. For a value that several places share or that is freed early, use `let` and `free`.

`own` is a keyword only at the start of a statement, with a name after it on the same line. It can still name a variable, function, field or type.

## Scripts and standard library

| Function | Contract |
| --- | --- |
| `print(...)`, `println(...)`, `eprint(...)`, `eprintln(...)` | Print arguments without automatic separators. The names ending in ln append a newline. Those starting with e write to stderr. One call is written as a unit. There are no `{}` or `%d` placeholders. A first string with one `{}`, `{:...}`, `%d` or the like for each value after it is rejected, unless it contains a quote or a brace after a parenthesis, which look like JSON or code. To write such text, split it, as in `"{", "}"`. An enum without fields prints the name of its case, such as `Green`, and `c as int` is its number. [Values with parts](#printing-whole-values) are written as in the source. A pointer prints its address, so write `*p` for what it leads to. A lone byte could mean a character or a number, so it is rejected. Write `char(c)` for the character and `c as int` for the number. Floats use as many digits as it takes to read back the same value. Every NaN is `nan` without a sign, and infinity is `inf` or `-inf`. |
| `fixed(x, places)`, `pad(value, width)`, `pad(value, width, fill)` | How `print`, `concat` and `Builder.add` write one argument. They have no value of their own. `fixed` takes a float and 0 to 100 places, rounded from the exact value. `pad` fills up to `width` characters before the value, or after it for a negative width, with spaces or the byte `fill`. Zeros go after a minus sign. The value can be a `fixed`. A program that declares its own function with one of these names gets that one. |
| `join(thread)` | Wait for a thread, as [below](#threads-c-and-tests). With two arguments, `join(parts, ", ")` is the function of `std/text`. A program that declares its own function `join` gets that one. |
| `argc()`, `arg(i)`, `arg(i, default)` | Number of user arguments and borrowed argument at zero-based index i. An index out of range gives the default, a `str`, and fails without one. |
| `stdin()` | Read all of standard input into an owned string. Bind it with `own`, or free the original result. |
| `concat(...)` | New owned string of everything `print` would write, also of a whole record or `List`. A lone byte is rejected, as in `print`. |
| `hash_of(value)` | Well-mixed `uint` hash of a string, integer, bool or enum without fields. It may change between versions. |
| `char(c)` | The byte `c` as a string of length 1, borrowed from a fixed table. `char(195)` is one byte of a longer character, so slice the text for those. A program that declares its own `char` gets that one. |
| `len(value)` | Number of elements in a slice, array or collection, or bytes in a string or `Builder`. |
| `time()`, `sleep(seconds)` | Monotonic seconds and delay in seconds, both using `float`. The start of `time()` is arbitrary. A negative delay fails. The date is in `std/time`. |
| `assert(condition)`, `assert(condition, ...)`, `panic(...)` | Stop on a failed assertion or an explicit panic. The values of `panic` and those after a condition are what `print` takes. They are evaluated and shown only when it is false. |
| `die(...)` | Write the arguments to stderr as `eprintln` does, then end the program with status 1, as C's `exit(1)` does. Held output is written. `defer` and any memory still to be freed are skipped. It names no source line, because it is for a failure of the input and not of the program, as in `let log = io_read(path) else die("cannot read ", path)`. A test that calls it fails. A program that declares its own `die` gets that one. |
| `exit(status)` | End the program with a status from 0 to 255, an `int`, as `return status` from `main` does. Any other status stops the program with an error. Held output is written, and if that fails a status of 0 becomes 1. `defer`, `own` and any memory still to be freed are skipped, as for `die`. A test that calls it fails, also with 0. A program that declares its own `exit`, also as `extern fn exit`, gets that one. |

A failure prints the file, line and a message on stderr and exits with status 1. In a program built without optimization, a second line lists the calls that led there, each place once and at most eight. If the failure is inside the library, the error names your line that called it and then the library's. An optimized program names only the line that failed, and no line for a stack overflow. With `--checked` it also names your line for a failure inside the library, but never the calls that led there. A crash inside a C library can hide your line, and then the error has only the callers. Output to a file or pipe is held until a buffer fills or the program ends. `io_flush()` from `std/io` sends it sooner.

### Printing whole values

`print`, `concat`, `Builder.add`, `die` and `panic` write a value with parts as the source does.

```pylos
struct Point {
    x int,
    y int
}

enum Shape {
    Empty,
    Circle(center Point, radius float)
}

let p = Point { x: 1, y: -2 }
let found ?Point = none
println(p, " ", Shape.Circle(p, 2.5), " ", found)
println([1.5, 2.0], ["a", "b\n"])
own ages Map[str, int] = Map.new()
ages.set("Ada", 36)
println(ages)
```

```text
Point { x: 1, y: -2 } Shape.Circle(Point { x: 1, y: -2 }, 2.5) none
[1.5, 2]["a", "b\n"]
{"Ada": 36}
```

- A `str` in another value is quoted and escaped, but bytes that are not UTF-8 stay as they are. An enum has its type, as in `Hue.Red`, and a `byte` is a number. By themselves they are `a`, `Red` and an error.
- An optional is its value or `none`. A slice, an array and a `List` are their items in brackets. A `Map` has its entries in order in braces, a `Builder` is its text, and a `Json` is JSON.
- A pointer in another value shows the record, enum with fields, slice or array that it leads to, or `null`. Any other pointer, and one that is printed by itself, is an address. A pointer that leads back to a value around it is written as `...`, as is a slice of the same items as one around it, and each pointer after the first 100.
- What a program cannot see of a value is written as `..`, alone and in another value. So a `Heap` is `Heap { .. }`, `s.words()` is `{ .. }` because its type has no name to write, and a pointer in another value to a type of C such as `struct FILE {}` leads to `FILE { .. }`. Fields that start with `_` in the program's own files are shown. A value with a `thread` in it cannot be printed.

## Imports and the standard library

`import "helpers"` loads `helpers.pylos`, relative to the importing file. `import "helpers.pylos"` does the same. Imported files contain declarations and tests only. Each file loads once per canonical path. Files may import each other, but not one with top-level statements. A name starting with `std/` is always the embedded module, which is written in Pylos.

A name stands for what the file itself declares, or else for what a file it imports declares.

- Imports are not passed on. If `a` imports `b` and `b` imports `c`, `a` does not see the names of `c`. `check` lists every missing import between the files of a program at once. A method declared in the file of its type needs no import.
- A name of a standard module needs no import. When neither the file nor its imports have a name, and one standard module does, the file means that one, as if the line `import "std/list"` were there. This covers functions, types and methods, such as `min(a, b)`, `List[int]` and `s.trim()`. A name of the program always comes first, and `check` says which file to import when another file of the program has it. An imported module can clash with your names, one that is only used cannot.
- A name that starts with `_` is visible only in its file. This covers functions, types, constants, methods and fields. Only that file can then write a literal of the struct, also one with `..`, or make the case of an enum, so give other files a function such as `Account.new`. They can still copy, pass and store such a value. The fields of `List`, `Map` and `Builder` are private, because their layout may change.
- Declaring a name that an import also declares is an error, and so is using one that two imports declare. Neither can silently change what a call means. A name that a standard module gains after 1.0 is the exception. It gives way to the names of the program, so a new release does not break one.
- Generic code uses the names of the file it is written in.
- C has a single set of names, so all files that declare a C function must agree on its types. The C functions of the standard modules are hidden and need not match.

The standard modules are [text](../std/text.pylos), [list](../std/list.pylos), [heap](../std/heap.pylos), [map](../std/map.pylos), [sort](../std/sort.pylos), [io](../std/io.pylos), [json](../std/json.pylos), [time](../std/time.pylos) and [math](../std/math.pylos). The [guide](guide.md#standard-modules) lists their functions, and `pylos doc` says what each one does and who owns its result.

- Free the results of `io_read`, `io_read_line`, `io_list`, `Map.entries`, `Map.entries_by_key`, `Map.entries_by_value`, `clone`, `to_list`, `Builder.take`, `to_lower`, `to_upper`, `join` and `replace`. Call `free` on a `FileLines`, `List`, `Heap`, `Map` or `Builder` when done with it.
- Never free the result of `io_env`, which belongs to the process. `check` rejects it. The pieces from `trim`, `split`, `lines`, `words` and `fields` borrow their input, and `view` borrows the collection until its next addition or removal. A pointer from `Map.at` lasts until a key is added or its own key is removed. A map also borrows its string keys. When an equal key is there, `set` and `at` keep that one and not the new one.
- `List.free` and `Map.free` release the storage and not what the items, keys and values own. Free those first, as below.
- `sum(xs)` from `std/math` adds the numbers of a slice in a value of their own type, so it overflows like `+` and bytes wrap at 256. `fill(xs, x)` and `clone(xs)` from `std/list` work on a slice of any type, and `count(xs, x)` on one whose items have `==`. Free what `clone` returns. Its items are copied like any value, so a `str` in it borrows the same bytes as before.
- `s.split(",").to_list()` collects the pieces in a `List[str]`, to index them or to test how many there are. So do `s.lines().to_list()`, `s.words().to_list()` and `s.fields(" \t").to_list()`. After some calls of `next`, it has the rest. The list is owned, and the pieces still borrow `s`.
- `split` cuts at one text and keeps empty pieces. `words` cuts at any run of space, tab, `\n`, vertical tab, form feed and `\r`, and `fields(" \t")` at any run of the bytes it is given, so neither gives an empty piece. `lines` ends a line at `\n` or `\r\n`, and at nothing else.
- `s.count(part)` is how often `part` occurs without overlap, from left to right as `replace` goes, so `"aaa".count("aa")` is 1. An empty `part` stops the program, as for `split` and `replace`.
- `len(s)` counts bytes. `s.char_count()` counts characters, which are code points, as `pad` does. It does not say how wide a terminal shows them. In text that is not valid UTF-8 it counts each byte that does not continue a character. `s.utf8_error()` is the byte offset where the first invalid UTF-8 starts, or `none`. An offset from `find` is in bytes, so `s[..at].char_count()` characters come before it.
- A `Map` keeps its keys in the order they were added. Setting a key again leaves it in its place, and removing it and adding it again moves it to the end. `for key, value in m` gives copies of both, and `for e in m` copies of the entries, as `e.key` and `e.value`. Its body may remove any key, which the loop then no longer visits, and change a value with `m.set(key, v)` or `*m.at(key) = v`. It must not add a key, which can move the entries, or clear the map. `m.view()` is the same iterator, a `MapView[K, V]`, so `var it = m.view()` and `it.next()` give the oldest entry. To sort, use the copy from `Map.entries`. `m.entries_by_key()` is that copy in ascending order of the keys. `m.entries_by_value()` has the largest value first, and equal values in ascending order of their keys, as for the most frequent words. A float NaN comes after all other values. Both order `false` before `true` and the cases of an enum as they are declared. The values that `entries_by_value` sorts are numbers, `str`, `bool` or an enum without fields. A copy shares the entries, so change a map through one variable or a `*Map[K, V]`. A checked run stops at the next use of a map after a copy that shares its storage added or removed a key or was cleared, and names both lines. A copy of an empty map can have no storage to share. It is then a map of its own, so the first map never gets what is added to the copy, and no run reports that. `check` [warns](#warnings) about both. It also stops where an argument changes the map that the same call takes by value before it, as in `ids.get(intern(&ids, name))`, so write `let key = intern(&ids, name)` first. If the map never had an entry, it has no storage that the run could compare. The call then gets the empty map, and only `check` [warns](#warnings). A `for` loop stops at its next turn after an added key or a `clear`, also one in a function that it calls. It skips the removed keys. `len` and `free` do not look.
- Removing a key takes the same time in a map of any size. Its entry keeps its memory until the map next grows, which leaves removed entries out.
- `io_read_line` drops the line end, `\n` or `\r\n`. It does not lock standard input, so only one thread may read. It can be followed by `stdin()`, which reads the rest. A closed input or a read error looks like the end of the input.
- `io_lines(path)` reads a file line by line and holds one line at a time, for a file that is too large for `io_read`. Write `own lines = io_lines(path) else { ... }` and `for line in lines { ... }`. The lines are those of `s.lines()`. Each one is borrowed until the next is read, so a line to keep needs `concat(line)`. A checked run stops at one that was kept without that. A line must fit in memory, as with any allocation. After a read error the lines end without the one that was cut off, and `lines.failed()` is `true`. A pipe such as `/dev/stdin` gives each line as soon as it is complete.
- `io_write` empties the file first, so a crash can leave a part of the new text. To replace a file safely, call `io_write` with another name in the same folder and, if it gives `true`, `io_rename` that onto the old name. Readers then see the old file or the new one. Neither call waits for the disk, so a power loss can still lose the new text. Against that, declare C's `fsync` and call it on the new file and on its folder.
- `b.add(...)` takes what `concat` takes and copies it. All of it is written before the builder changes, so `b.add(b.view(), 1)` is safe.
- `List.from(items)` copies the items of a slice to a new list, which is owned, as in `own xs = List.from([1, 2, 3])`. Text in it is borrowed as before. `xs.last()` is a copy of the last item that leaves it in the list, or `none` for an empty one.
- `List.push` and `List.pop` take the same time in a list of any size, on average. `List.insert` and `List.remove` move all later items, so many of them at the front of a long list are slow. `List.reserve` at least doubles a list that has storage, so it can come before every batch.
- A type is ordered when it has `<`, which numbers and strings do, or a method `before`, as in `fn Task.before(a Task, b Task) -> bool => a.cost < b.cost`. It says whether `a` comes before `b` and must be false for equal items. The library asks it where it needs an order: in `sort`, `min`, `max`, `clamp` and `Heap[T]`. `max` gives the one that comes last. Where a type has both, `<` counts, and a `Heap` says so. `m.entries_by_value()` takes only numbers, strings, `bool` and enums, since "largest first" could mean two things for a method `before`. In a program, `<` stays an error for such a type.
- A `Heap[T]` gives back the smallest item first, or the one that comes before all others. Equal ones come out in no particular order, so also compare a number that counts up where that matters. `h.push(x)` and `h.pop()` take time in proportion to the logarithm of the number of items. For the largest first, use a struct whose `before` compares the other way. `h.free()` does not free what the items own, so empty the heap first, as in `while own x = h.pop() {}`. The storage of a `Heap` is that of a `List`, also in an arena. A copy shares the items, so change a heap through one variable or a `*Heap[T]`. A checked run stops at the next use of a heap after a copy that shares its storage added or took out an item, and names the line of that change. As with a map, a copy of an empty heap is a heap of its own, and only `check` warns about it.
- `List.insert`, `List.remove` and `List.truncate` fail outside the list, `gcd` for a negative number, `clamp` for bounds in the wrong order, `b.add_date` for a negative year, and `split` and `replace` for an empty text to look for. An optimized program without `--checked` names the line in the module, any other the line that called it.
- NaN has no order. `sort` puts every NaN at the end. A `Heap` does not, so keep it out.
- `sort`, `sort_by` and `sort_with` need time in proportion to at most n log n for n items, whatever their order. While they run, they take memory for as many items again.
- `sort_by(rows, busier)` sorts by a function `fn busier(a Row, b Row) -> bool` that says whether `a` comes before `b`. Only the name of a function can stand there, also of a method or a generic one, as in `Row.busier`. The function must be false for equal items, so compare with `<` or `>`. A function that contradicts itself, as `<` does for NaN or `<=` for equal items, leaves an unspecified order, but every item is still there once and nothing is read outside the slice. The compiler makes a copy of the sort for each function, so a small one costs no call in an optimized program.
- `sort_with(xs, order)` sorts by a method of a record, for a comparison that needs more than the two items. After `struct ByTotal { totals Map[str, int] }` and `fn ByTotal.before(order ByTotal, a str, b str) -> bool => (order.totals.get(a) else 0) > (order.totals.get(b) else 0)`, write `sort_with(names[..], ByTotal { totals })`. The rules for the function of `sort_by` hold for `before`. The order can also be an enum or a pointer to a record.
```pylos
import "std/list"
import "std/map"

var names List[str] = List.new()
names.push(concat("user", 1))
names.push(concat("user", 2))
var ages Map[str, int] = Map.new()
ages.set(concat("user", 3), 36)

for name in names {
    free(name)
}
names.free()
for e in ages {
    free(e.key)
}
ages.free()
```

### JSON

```pylos
import "std/json"

// The orders with a new status, and the total of their prices, or none if one has no price.
fn close_orders(orders []Json) -> ?str {
    own w = JsonWriter.new()
    var total = 0.0
    w.object()
    w.key("orders").array()
    for order in orders {
        total += order.get("price").to_float() else return none
        let entries = order.to_object() else return none
        w.object()
        for e in entries {
            if e.key != "status" {
                w.key(e.key).add(e.value)
            }
        }
        w.key("status").add("closed")
        w.end()
    }
    w.end()
    w.key("total").add(total)
    w.end()
    return w.take()
}

own doc = json_parse("[{\"id\": 7, \"price\": 2.50}, {\"price\": 1, \"status\": null}]")
assert(doc == JsonDoc.Ok)
let orders = doc.root.to_array() else return
own closed = close_orders(orders) else return
assert(closed == "{\"orders\":[{\"id\":7,\"price\":2.50,\"status\":\"closed\"},{\"price\":1,\"status\":\"closed\"}],\"total\":3.5}")

let bad = json_parse("{\n  \"a\": 01\n}")
assert(bad == JsonDoc.Error and bad.line == 2 and bad.column == 9)
println(bad.message)
```

`json_parse` accepts what RFC 8259 defines and nothing else. Comments, trailing commas, `NaN`, leading zeros, half of a surrogate pair and invalid UTF-8 are errors. It skips a byte order mark at the start. Arrays and objects can be inside each other as deeply as memory allows, and nothing that reads or writes them runs out of stack. Printing a `Json` with `print` stops the program when it is nested too deeply, like any value. The text holds one value, so parse JSON Lines line by line.

- The document has its own copy of the text, so the input can be freed at once. `doc.free()` releases everything read from the document, and nothing else in it needs a `free`. Reading `doc.root` after an error stops the program, so compare with `JsonDoc.Error` first.
- `get` and `at` give `Json.Null` for a missing key or item and for a value that is not an object or array. The `else` after `to_int` and the others therefore covers a missing value, `null` and the wrong kind. To treat the wrong kind as an error, keep the value of `get` and compare it with `Json.Null` before you use a default. `v.has(key)` tells `null` from a missing key.
- A number keeps its text. `to_int` is `none` for `1.0`, `1e3` and an integer beyond 64 bits and never rounds. `to_float` gives the nearest float for any number, or `none` when it is too large. `w.add(v)` writes the digits as they were.
- When a key is repeated, `get` finds the last one, and `to_object` has them all.
- `get` and `has` look through the keys from the end. For thousands of lookups in one large object, fill a `Map` from `to_object` first, unless an attacker can choose the keys.
- `JsonWriter` stops the program at a call in the wrong place, such as a value without a key in an object or `view` before the last `end`, so what it returns is always valid. It does not notice a repeated key. NaN and infinity are written as `null`. `add` does not take a `byte`, an enum of your own, an optional or a slice. Write an array with `w.array()` and a loop.
- In a string or key, a `JsonWriter` escapes `"` and `\` with a `\`, writes backspace, form feed, newline, carriage return and tab as `\b`, `\f`, `\n`, `\r` and `\t`, and any other byte below 0x20 in the form `\u001f`, with small hex digits. A byte that is not UTF-8 becomes U+FFFD. Everything else stays as it is, also `/`, 0x7f and characters that are not ASCII.
- `JsonWriter.new()` writes no spaces and line breaks. `JsonWriter.pretty()` puts each item and key on a line of its own, indented by two spaces for each level, with `": "` after a key and the comma at the end of the line. An empty array is `[]` and an empty object `{}`. Neither writes a line break after the end.
- After `w.sort_keys()`, a `JsonWriter` puts the keys of every object in byte order, at every depth, whether they come from `w.key` or from a `Json`. The order is that of the bytes a reader gets for each key, so not of its escapes. A byte that is not UTF-8 sorts as the U+FFFD written for it. A repeated key stays there each time, in the order it was added, so `get` still finds the same one. Call it before the first value. It stays on after `take` and `free`. An object whose keys come out of order is rearranged when it ends, which copies its text.
- The slices of `to_array` and `to_object` are the document's own, so `items[i] = v` replaces a value and `get` then finds the new one. Nothing can be added or removed. For that, write a new document, as above, with the values that stay.

## Threads, C and tests

```pylos
fn write(p *int) {
    *p = 42
}
var result = 0
let t = spawn write(&result)
join(t)
assert(result == 42)
```

Spawn calls a named void function or method on an OS thread. Arguments are copied. Pointers and slices still share their underlying storage. Keep it alive until join, join each handle exactly once and avoid conflicting accesses. A second join of a handle, or of a copy of it, stops the program with an error at its line. On Linux with glibc that is certain while fewer than 64 other threads were joined in between in a program from `build` or run with `--release`, and fewer than 256 in any other run and with `--debug`, `--checked` or `--sanitize`. After that, and on other systems from the start, the system may have given the handle to a newer thread, or its memory to the program. The second join can then wait for that thread, the error can name a later join, and the program can crash. Fewer threads count under a limit on addresses, as from `ulimit -v`. The program does not wait for a thread that is never joined. See [parallel.pylos](../examples/parallel.pylos).

```pylos
extern fn sqrt(x float) -> float
test "foreign call" {
    assert(sqrt(81.0) == 9.0)
}
```

Extern declarations use the host C ABI. The compiler replaces `sqrt`, `fabs`, `floor`, `ceil` and `trunc` on `float` with processor instructions where it can, so do not rely on `errno` after a math function. The programmer must match the symbol's actual signature. Optionals have no C equivalent and are rejected. Use a pointer and compare it with `null`. Records have the layout of the matching C struct. Enums with fields have no such layout, so pass a pointer that C does not look into. A `thread` is a `pthread_t`, also in a record or behind a pointer, and a thread that C started can be joined. One that C joins or detaches must not be joined again. Callbacks and variadic functions are not supported. The compiler rejects the `printf` and `scanf` families by name and cannot detect the others. Several files may declare the same function with the same types. The driver links libc, pthreads and libm. For extra libraries, use `emit-c` and link manually. A string is a pair of data and length, with no guaranteed NUL terminator.

A failed `assert` shows its condition as written, with the values in it. If several parts all have to hold, as with `and`, it shows the first that did not. The message is the same in every build. It reads only memory that the condition used, so it shows two sides up to the first part that differs, and `...` for what `==` did not get to. Slices of other lengths differ before any item, so they show how many they have, as in `[3 items]`.

```pylos
import "std/text"

fn half(n int) -> ?int {
    if n % 2 != 0 {
        return none
    }
    return n / 2
}

test "halves" {
    for n in [2, 4, 6] {
        assert(half(n) == n / 2, "n is ", n)
    }
    let word = "half"
    assert(half(3) == none and word.starts_with("ha"))
}
```

| Condition | Shown when it is false |
| --- | --- |
| `half(n) == 3` | `half(n) == 3 (2 == 3)`, or `(none == 3)` |
| `p == Point { x: 1, y: 2 }` | `p == Point { x: 1, y: 2 } (Point { x: 0, ... } == Point { x: 1, ... })` |
| `xs == [1, 2, 3]` | `xs == [1, 2, 3] ([1, 5, ...] == [1, 2, ...])`, or `([2 items] == [1, 2, 3])` |
| `a == 1 and b == 2` | The first part that is false |
| `a == 1 or b == 2` | The whole condition, without values |
| `word.starts_with("x")` | `word.starts_with("x") (word = "h"...)`, with the arguments that are numbers, `bool` or enums, and of text what a function of the library read. If the lengths gave the answer, they are shown, as in `(len(word) = 0)`. Text for a function of the program is left out, since the function may not have looked at it |
| `done` | `done` |

Every part is evaluated once. Strings are quoted, and long ones are cut around the first difference, as are long slices and lists. Pointers are addresses, because that is what `==` compares. An argument is shown as it is after the call.

`pylos test file.pylos` checks the whole graph and runs the test blocks, those of the entry file first and then those of each import. It runs neither top-level statements nor `main`. Running the program normally skips the tests. Each test runs in a new process, after the others are done, and sees no arguments and an empty standard input. It passes when its block ends. A test that calls `die` fails, and so does one that calls `exit`, even with status 0. Threads that still run when the block ends are stopped. The [tooling page](tooling.md#the-test-protocol) has the options, limits and JSON format.

## Warnings

`pylos check` also warns about code that is legal and probably not what was meant. A warning changes nothing about what the program does, and only `pylos check --strict` fails on one. The [tooling page](tooling.md#warnings) has an example of each repair. Code that constants keep from running, such as the block of `if n > 4` with `const n = 3`, gets no warning.

- `unused-result`: a call whose result is lost, although it does nothing else or its `bool` tells of a failure.
- `collection-copy`: a change through a copy of a `List`, `Map`, `Heap` or `Builder`, while the original is still used. The original does not get what a `push` or a `set` of a new key adds. A `pop` from a `Heap` or a `remove` moves the items that both have. `pop` and `truncate` on a copy of a `List` change nothing else and get no warning. An item of a loop counts as part of what the loop is over, so `var l = b.items` in `for b in bags` is such a copy too.
- `spawn-dropped`: a thread that nothing joins, alone or in a list, so the end of the program stops it, finished or not. A thread that a loop starts and leaves alone gets no warning if the loop never ends or the program sleeps after it, as a server does.
- `empty-range`: a loop that is meant to count down, such as `for i in 5..0` or `for i in len(xs) - 1..=0`. A range counts up.
- `const-index`: an index that is wrong whatever the items are, such as `xs[3]` for a `[3]int`, `xs[len(xs)]` or `xs[-1]`.
- `const-overflow`: a sum or product of constants that wraps in its unsigned type, as in `let b byte = 200 + 100`.
- `byte-widen`: a sum, product or shift of bytes, which wraps at 256, right inside a conversion to a wider type, as in `(a + b) as int`. If it has to wrap, `(a + b) as byte as int` says so. A letter that changes case, as in `(c + ('a' - 'A')) as int`, gets none, because no ASCII letter wraps there.
- `loop-change`: a change of a list in the loop over that list, under a condition or where the list may have room for it, when nothing after it leaves the loop.
- `stale-argument`: a `List`, `Map` or `Heap` that is passed by value, although a later argument of the call may change it. That is a method that takes something out of it or adds a key, as in `println(xs, xs.pop())`, or a function of the program that changes it through a pointer, as in `ids.get(intern(&ids, name))`. The collection can be a variable, a field like `t.ids`, what a pointer refers to, a value of an `if` or `match`, or the result of a function that returns its parameter. These changes and values are not followed, so they get no warning:
  - a collection behind an index, as in `rows[i].ids`, in a record or array made in the argument, or in a field of a returned record, as in `both(t).ids`
  - the result of a function that returns one of two parameters
  - an address that an `if`, a `match` or an `else` chooses, as in `add(if big { &xs } else { &ys })`
  - a pointer that is kept in another record
  - a change that the function makes through another name for its parameter, as in `let q = xs` and `q.push(1)`, or through the address of a field, as in `let q = &t.xs`
  - a change by a function that also puts another collection in the place, since it may have kept the one before
- `skipped-path`: a [mistake with memory](#mistakes-that-check-finds) in a place that a run may skip. This version makes it an error, so the code does not appear.

## Limits

- Syntax nests at most 64 levels, counting blocks, brackets, type constructors and each default in `a else b else c`. A chain of `else if` can be any length, also in an `if` that gives a value.
- An expression tree is at most 64 high, so a chain of 65 terms joined by `+` or `or` is too long. Split it.
- Imports nest at most 128 files deep. Types nest at most 128 levels by value. The type arguments of one generic type are at most 100,000 bytes when written out. A generic declaration has at most 10,000 instances. One that keeps needing itself with larger types, as in `fn f[T](x T) { f([x]) }`, is rejected as endless once they are 32 levels deeper.
- The main thread and every other thread can use 256 MB of stack, enough for a tree walker with a `match` of 20 arms to go more than 30,000 calls deep in a script or test. On Linux, a hard limit from `ulimit -s` still applies to the main thread. Under a limit on address space of less than 8 GB, as from `ulimit -v`, other threads get 8 MB, and on Linux with glibc all threads share one heap, where otherwise each of the first ones gets its own.
- A stack overflow is reported once the program's output is written. If it happens inside a C function that is printing, or while another thread is stuck printing, some output can be lost. Files opened through C are not flushed. A thread started by a C library has no such report and ends the program with a signal. With an unlimited stack size, as after `ulimit -s unlimited`, an overflow is not recognized. A program from `emit-c` that you compile with Clang on Linux needs its option `-fstack-clash-protection` for the report of an overflow by a very large variable.
