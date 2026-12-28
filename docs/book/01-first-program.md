# 1. Your first program

A file is already a program. Save this line in `try.pylos`.

```pylos
println("Hello, Pylos!")
```

```text
Hello, Pylos!
```

Run `pylos try.pylos` in the folder that holds it. You can also run `echo 'println(6 * 7)' | pylos -` without saving a file.

## Name a calculation

A function lists each parameter with its type. The type after `->` is the result, and `=>` introduces a body of one expression. `let` names a value that does not change. Pylos infers that `limit` is an `int`.

```pylos
// The range 1..=limit includes limit.
fn square(x int) -> int => x * x

let limit = 3
for i in 1..=limit {
    println(i, " squared is ", square(i))
}
```

```text
1 squared is 1
2 squared is 4
3 squared is 9
```

Change `..=` to `..` and predict which line disappears. A call to `println` adds no spaces between values, only the final newline. A statement ends at the end of its line, so you do not need semicolons.

## Choose an exit code

A program can also start in a function `main`, which returns the status code for its caller. A file of statements does that with `return 2`. Once a file has a `main`, every statement goes inside a function. A zero exit code signals success.

```pylos
fn main() -> int {
    if argc() > 1 {
        println("usage: try [name]")
        return 2
    }
    var name = "world"
    if argc() == 1 {
        name = arg(0)
    }
    println("Hello, ", name, "!")
    return 0
}
```

```text
Hello, world!
```

`argc()` is the number of arguments and `arg(0)` is the first one. The program name is not included. `var` declares `name` because its value can change. Try `pylos try.pylos Jack`, then give it two names and inspect the status with `echo $?`.

## Keep a native executable

```sh
pylos check try.pylos
pylos build try.pylos
./build/try Jack
pylos fmt try.pylos
```

`check` finds type errors in a few milliseconds and needs only the Pylos compiler. Running and building also need a C compiler. `build` writes an optimized executable to `build/`. `fmt` rewrites the file in the standard layout. A short block that you wrote on one line, such as `if n == 0 { return }`, stays on one line.

[Book](README.md) · [Next · Loops and types →](02-useful-tools.md)
