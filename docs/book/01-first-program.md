# 1. Your first program

A file is already a program. Save this line in `try.pylos`.

```pylos
println("Hello, Pylos!")
```

```text
Hello, Pylos!
```

Run `./pylos try.pylos` from the repository root. You can also run `echo 'println(6 * 7)' | ./pylos -` without saving a file.

## Name a calculation

The arrow after the parameters gives the result type. The second arrow introduces a single expression. Pylos infers the type of `limit` from its value.

```pylos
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

Change `..=` to `..` and predict which line disappears. In a call to `println`, you choose the spacing between values. Only the final newline is automatic.

## Choose an exit code

Use `fn main` when your caller needs a status code. Put all executable statements inside functions once you introduce `main`. A zero exit code signals success.

```pylos
fn main() -> int {
    if argc() > 1 {
        println("usage: try [name]")
        return 2
    }
    let name = match argc() {
        0 => "world",
        _ => arg(0),
    }
    println("Hello, ", name, "!")
    return 0
}
```

```text
Hello, world!
```

Try `./pylos try.pylos Jack`, then give it two names. Inspect the last exit status with `echo $?`. The program name is excluded from `argc()` and the first user argument is `arg(0)`.

## Keep a native executable

```sh
./pylos check try.pylos
./pylos build try.pylos
./build/try Jack
```

Checking needs only the Pylos compiler. Building and running scripts use a C compiler. After a build, the executable can run directly on a compatible system.

[Book](README.md) · [Next · Make a useful tool →](02-useful-tools.md)
