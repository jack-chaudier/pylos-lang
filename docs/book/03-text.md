# 3. Text and bad input

A `str` is a view of bytes. The string `"π"` has one Unicode character and two UTF-8 bytes. `len` and indexing count bytes. Methods such as `trim` and `split` come from the standard module `std/text`, and need no import.

```pylos
let clean = "  blue green  ".trim()
println(clean)
println(clean.starts_with("blue"))
println(clean[..4], " ", clean[0] == 'b')
println(len("π"))
```

```text
blue green
true
blue true
2
```

`trim` and `clean[..4]` copy nothing. They are views into the original string. This literal lives for the whole program. If the string came from a file, you would need to keep its buffer alive while you use the view.

## Expect bad input

`to_int` returns an optional, written `?int`. It holds a number, or `none` when the text is not one. You cannot use it as an `int` until you say what happens for `none`.

```pylos
var total = 0
for field in "12, 30, x, 8".split(",") {
    let n = field.trim().to_int() else {
        println("not a number: ", field.trim())
        continue
    }
    total += n
}
println(total)

if let at = "blue green".find("green") {
    println("green starts at byte ", at)
}
println("ten".to_int() else 0)
```

```text
not a number: x
50
green starts at byte 5
0
```

`split`, `lines` and `words` give their pieces to a `for` loop one at a time. There are four ways to unwrap an optional.

- `let x = value else { ... }` keeps the value. The block must leave, with `return`, `break`, `continue`, `panic`, `die` or `exit`. A single `return`, `break` or `continue` needs no block, as in `let x = value else return 1`. Neither does `else die("cannot read ", path)`, which prints its values on stderr and ends the program with status 1.
- `if let x = value { ... }` runs the block only when there is a value.
- `while let x = value { ... }` repeats until `none`.
- `value else other` supplies a default.

## Count the words in a file

`words()` yields the runs of bytes between spaces, so counting them takes one loop. `io_read` returns `?str`, which makes a missing file your decision. The text it returns is yours to release. `own` instead of `let` does that when the function ends.

```pylos
fn count_words(s str) -> int {
    var count = 0
    for word in s.words() {
        count += 1
    }
    return count
}

fn main() -> int {
    if argc() == 0 {
        println(count_words("  blue\tgreen  red\n"))
        return 0
    }
    own input = io_read(arg(0)) else {
        eprintln("cannot read ", arg(0))
        return 2
    }
    println(count_words(input))
    return 0
}

test "empty input" {
    assert(count_words("") == 0)
}
```

```text
3
```

Run it on this repository's `README.md`, then on a file that does not exist. `eprintln` writes to stderr, so the message stays out of the output that a pipe reads.

## Read a pipe

`stdin()` reads all of standard input into a string that you release. The repository's [word counter](../../examples/words.pylos) takes a path or reads a pipe. From the root of a checkout, run it like this.

```sh
printf 'one two\nthree\n' | pylos examples/words.pylos
```

It prints `3`. To see what counts as a space, read `is_space` in [std/text](../../std/text.pylos).

To answer each line as it arrives, write `while own line = io_read_line() { ... }`. The function is in `std/io` and returns `none` at the end of the input. Each line is a string of its own, and `own` frees it after each pass. For a file that is too large for `io_read`, write `own lines = io_lines(path) else { ... }` and then `for line in lines { ... }`. Those lines are borrowed, each until the next. [Chapter 5](05-memory.md) says more about that.

[← Loops and types](02-useful-tools.md) · [Book](README.md) · [Next · Organize a program →](04-organization.md)
