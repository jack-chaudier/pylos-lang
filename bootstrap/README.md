# Bootstrapping Pylos

The Rust compiler still builds the command-line tool. It can also compile the [lexer](../compiler/lex.pylos), [parser](../compiler/parse.pylos) and [formatter](../compiler/fmt.pylos) written in Pylos. These share one token stream with decoded literal values and byte offsets into the original input.

The [test driver](lexer.pylos) accepts a file path or standard input. Its default output has one token per line with the kind, first byte and exclusive end byte. The final token marks the end of input.

```sh
make
printf '1..=3\n' | ./pylos bootstrap/lexer.pylos
./pylos bootstrap/lexer.pylos compiler/parse.pylos parse
./pylos bootstrap/lexer.pylos examples/hello.pylos fmt
```

Parsing a file here checks syntax only. Use `./pylos check FILE` to load imports and check types.

Run `cargo test --test bootstrap -- --nocapture` to build the driver once, parse every checked-in Pylos source and compare tokens and formatting with the Rust implementation. The same test checks malformed inputs, Unicode locations and parser depth limits.
