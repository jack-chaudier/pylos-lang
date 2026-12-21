# 3. Work with text

A `str` is a view of bytes. The string `"π"` has one Unicode character and two UTF-8 bytes. The built-in `len` and indexing operations count those bytes.

```pylos
import "std/text"

let clean = "  blue green  ".trim()
println(clean)
println(clean.starts_with("blue"))
println(len("π"))
```

```text
blue green
true
2
```

The helper `trim` borrows a part of the original string. The literal lives for the whole program. If the string came from a file, you would need to keep its buffer alive while using the trimmed result.

## Expect bad input

`to_int` returns an optional, written `?int`. It holds a number, or `none` when the text is not one. Use `else` to choose a default or to leave.

```pylos
import "std/text"

fn describe(s str) {
    let n = s.to_int() else {
        println(s, " is not a number")
        return
    }
    println(s, " doubled is ", n * 2)
}

describe("21")
describe("twenty")
println("oops".to_int() else 0)
```

```text
21 doubled is 42
twenty is not a number
0
```

The compiler stops you from using a `?int` as an `int`, so you cannot forget the bad case.

## Count the start of each word

Count a word when a non-space byte follows whitespace or starts the input. A boolean is all the state you need. The default sentence makes the tool easy to try.

```pylos
import "std/text"

fn words(s str) -> int {
    var count = 0
    var inside = false
    for b in s {
        let space = b.is_space()
        if not inside and not space {
            count += 1
        }
        inside = not space
    }
    return count
}

let input = match argc() {
    0 => "  blue\tgreen  red\n",
    _ => arg(0),
}
println(words(input))

test "empty input" {
    assert(words("") == 0)
}
```

```text
3
```

Try `./pylos try.pylos "a phrase in quotes"`. Without the quotes the shell passes multiple arguments. This program only examines the first.

## Read a whole file

The repository's [word counter](../../examples/words.pylos) accepts a path or reads a pipe. Both input functions allocate storage, so the program registers `defer free(input)` once after choosing which one to call.

```sh
printf 'one two\nthree\n' | ./pylos examples/words.pylos
./pylos examples/words.pylos README.md
./pylos test examples/words.pylos
```

The first command prints `3`. To change the definition of whitespace, read [the implementation of is_space](../../std/text.pylos). It recognizes the ASCII space, tab, line feed, vertical tab, form feed and carriage return.

[← Loops and types](02-useful-tools.md) · [Book](README.md) · [Next · Organize a program →](04-organization.md)
