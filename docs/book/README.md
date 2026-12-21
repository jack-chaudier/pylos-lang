# The Book of Pylos

Start with a one-line script. By the end you will have written a small command-line tool, tested it, and divided work between two native threads.

Build the compiler once from the repository root with `make`. You need Rust 1.91 or newer, Make and a 64-bit C11 toolchain with POSIX threads. Each Pylos listing is a complete file. Save it as `try.pylos`, run `./pylos try.pylos`, then compare your output with the block below it. The repository tests run these same listings.

| Chapter | What you will do |
| --- | --- |
| [1. Your first program](01-first-program.md) | Run a script, add a function and choose an exit code |
| [2. Make a useful tool](02-useful-tools.md) | Summarize a week of readings with loops and types |
| [3. Work with text](03-text.md) | Parse arguments and count words in a byte string |
| [4. Organize a program](04-organization.md) | Combine records, enums, imports, decisions and tests |
| [5. Copies, views and owners](05-memory.md) | Change data deliberately and release a buffer once |
| [6. Share work between threads](06-threads.md) | Choose disjoint work and join before reading |
| [7. Read a diagnostic](07-troubleshooting.md) | Fix a type error and prevent an out-of-bounds access |
| [8. Exercises and solutions](08-exercises.md) | Solve three small problems and check your answers |

Keep the [language reference](../language.md) handy for operator precedence, type widths, library functions and the rules for memory and evaluation. The [compiler map](../compiler.md) and [scanner written in Pylos](../../bootstrap/) are a next step if you want to work on the language itself.

[Start chapter 1 →](01-first-program.md)
