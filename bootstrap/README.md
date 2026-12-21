# A scanner written in Pylos

[lexer.pylos](lexer.pylos) reads its own source and other Pylos files. The Rust compiler and the host C compiler still build the scanner. This experiment tests one step toward self-hosting.

From the repository root, run the scanner on a file or pipe source into it.

```sh
./pylos bootstrap/lexer.pylos bootstrap/lexer.pylos
printf 'let n = 42\n' | ./pylos bootstrap/lexer.pylos -
```

With no file argument or with `-`, the scanner reads standard input. Each line gives a token kind, a zero-based start byte offset and an exclusive end byte offset. The second command prints

```text
Ident 0 3
Ident 4 5
Symbol 6 7
Int 8 10
Newline 10 11
Eof 11 11
```

Tools can recover the exact spelling by slicing the input bytes. Horizontal whitespace appears as gaps. Comments and newlines have their own spans. A CRLF pair counts as one newline. The scanner classifies keywords as identifiers and byte literals as integers, following the Rust lexer.

## Checking agreement

Run `cargo test --test bootstrap -- --nocapture`. The test builds the scanner once and compares every kind and span through end of file with the Rust lexer. It discovers `.pylos` sources recursively, skipping `.git`, `build`, `target` and `node_modules`. It also checks for missing fixtures and exercises standard input with empty input, mixed line endings, nested comments, UTF-8, escapes, numeric forms, ranges and operators.

The scanner assumes lexically valid source. It skips over escapes and numeric text without decoding values or checking their ranges. Invalid input can produce misleading tokens or stop the scanner. Use `./pylos check FILE` for diagnostics. Parsing, type checking and code generation remain in Rust.
