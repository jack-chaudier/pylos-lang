# The Book of Pylos

Start with a one-line script. By the end you will have written a command-line tool that counts words, tested it and divided work between native threads.

`./pylos guide` lists the whole language on one page. Read that to look something up. Read the book to learn it by running programs, and to learn what the compiler checks, what it cannot check and who releases memory.

Build the compiler once from the repository root with `make`. You need Make and a 64-bit C11 toolchain with POSIX threads. If you installed a release of the same version, type `pylos` wherever the book writes `./pylos`.

Save a Pylos listing as `try.pylos`, run `./pylos try.pylos`, then compare your output with the block below it. The repository tests run these listings.

| Chapter | What you will do |
| --- | --- |
| [1. Your first program](01-first-program.md) | Run a script, add a function and choose an exit code |
| [2. Loops and types](02-useful-tools.md) | Summarize a week of readings and test the result |
| [3. Text and bad input](03-text.md) | Split text, handle optional values and read a file |
| [4. Organize a program](04-organization.md) | Use records, enums, `match`, methods, imports and dates |
| [5. Copies, views and owners](05-memory.md) | Share storage deliberately and release it once |
| [6. Lists, maps and generics](06-collections.md) | Count word frequencies and build strings |
| [7. Share work between threads](07-threads.md) | Give each worker its own part and join before reading |
| [8. Check, test and debug](08-debugging.md) | Read diagnostics and find memory errors |
| [9. Exercises and solutions](09-exercises.md) | Solve five small problems and check your answers |

The [language reference](../language.md) has the exact rules for operators, type widths, evaluation and memory. To work on the language itself, start with the [compiler map](../compiler.md).

[Start chapter 1 →](01-first-program.md)
