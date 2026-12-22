# Compiler map

The compiler is a Pylos program. [Bootstrapping](../bootstrap/README.md) explains how it builds itself.

| Stage | Source | Responsibility |
| --- | --- | --- |
| Storage and diagnostics | [core](../compiler/core.pylos), [ast](../compiler/ast.pylos) | Arenas, buffers, syntax nodes, locations and error reporting |
| Scan and parse | [lex](../compiler/lex.pylos), [parse](../compiler/parse.pylos) | Token spans, literals, precedence and lexical blocks |
| Load | [load](../compiler/load.pylos) | Read sources and resolve imports, including the embedded standard modules |
| Declare | [decl](../compiler/decl.pylos), [types](../compiler/types.pylos), [constants](../compiler/constants.pylos) | Collect signatures, intern types, validate layouts and order constants |
| Lower | [body](../compiler/body.pylos), [enums](../compiler/enums.pylos), [expr](../compiler/expr.pylos), [methods](../compiler/methods.pylos), [trace](../compiler/trace.pylos), [calls](../compiler/calls.pylos), [explain](../compiler/explain.pylos), [stmt](../compiler/stmt.pylos) | Check values and statements, sequence effects and generate C11 |
| Assemble | [program](../compiler/program.pylos), [embed](../bootstrap/embed.pylos) | Compose the translation unit with the [runtime](../runtime/pylos.h), the [line table](../runtime/trace.h) and the [test runner](../runtime/test.h) |
| Drive | [main](../compiler/main.pylos), [native](../compiler/native.pylos) | Parse options, stage outputs, invoke the toolchain and run programs |
| Format | [fmt](../compiler/fmt.pylos) | Preserve tokens, comments and statement boundaries |
| Look up | [doc](../compiler/doc.pylos) | Print signatures and comments from the standard modules or a file, and describe built-ins |

## Invariants

- Keep source offsets in bytes until diagnostic rendering. Each module owns its source and path. Parser recursion and expression tree height are capped at 64. The import depth limit is 128.
- A name belongs to a file. `find` in [types](../compiler/types.pylos) decides what it means there, and every node knows its file. A method is identified by its name and the declaration of its type, because two files can each have a `Node`. When only an import is missing, `use` reports it and continues as if it were there.
- Resolve aliases before comparing types. Gather all function signatures before checking bodies. Generate forward declarations for record, array and slice wrappers, then order layouts by by-value dependencies. Cycles through pointers or slices are allowed.
- A lowered value is a stable expression or an addressable place with a mutability flag. Snapshot a place before evaluating a later expression that can change it. An assignment lowers its place first, for the type, and emits that code after the value. Emit calls immediately. Keep lazy operands and match arms in their own C blocks.
- A record with a `view` method stands for its elements. `accessor` in [expr](../compiler/expr.pylos) finds the method without lowering anything, and `call_accessor` is the one place where an index, a slice, `len` or a loop borrows the elements. An index is lowered before that borrow. When an index calls something, `settle` runs what the chain calls, reads the pointers it follows and returns the same place with the results in it. Lowering that place runs no user code except a `view` that the program wrote, so a call does it after its arguments and an iterator loop does it on each pass. `&xs[i]` is an `&` over an index whose base has an accessor. A `for` loop finds `next` the same way.
- Each lexical scope records deferred code with the names in scope at registration. Capture a return value before cleanup. Break and continue unwind through the nearest loop scope.
- Exclusive stepped loops compute the number of visits using unsigned distance, avoiding signed overflow. Inside such a loop over `int`, indexing with the loop variable itself checks whether the entire interval fits the current sequence. Otherwise the ordinary per-index check runs. The proof has to remain valid if a view is reassigned or a nested scope shadows the loop variable.
- The generated C contains the embedded runtime, user functions and a C entry point for the selected mode. Ordinary builds omit test bodies. No system compiler is needed to check a program. Linking is where unresolved external symbols are diagnosed.
- On macOS, a cached script whose only foreign functions come from the standard modules is linked without the symbol list of the C library, and `runtime/pylos.h` declares what it uses instead of including headers. Both keep an edited script quick to start. Sanitized programs and everything `build` writes link normally.
- Code without optimization carries a table of its lines in a section of its own, which costs no instructions. `mark` in [body](../compiler/body.pylos) adds an entry wherever the line changes, also on the way back to an outer statement, and `py_trace` in [trace.h](../runtime/trace.h) follows the frame pointers after a failure. C code without frame pointers can hide the program's line. The error then has no line, because a wrong one is worse. It depends on `-O0`, so an optimized build has no table. The same builds check signed arithmetic, in `binary` in [expr](../compiler/expr.pylos). Every error goes through `py_tell` in [pylos.h](../runtime/pylos.h), which prints it or hands it to the test runner.
- `assert` lowers its condition in [explain](../compiler/explain.pylos). Parts that all have to hold become separate checks, and the code that describes a failure stays in the block that runs after one.
- `py_isolate` in [test.h](../runtime/test.h) is the only place that starts a test's process. It takes any function and an input, so tests that run on many inputs can use it too. The child describes its failure in shared memory and arms its own timer. `py_limit` starts the timer again. A failure can bring a status of its own in `py_failure`.
- Each thread has a spare stack, on which `py_fault` recognizes a stack overflow by the address of the fault. Only calls that are safe in a signal handler belong there. The comment beside it names the exception. Sanitized programs use the sanitizer's handler instead.

## Where a change goes

| Change | Places |
| --- | --- |
| Built-in function | `intrinsics` and `expr_call` in [calls](../compiler/calls.pylos), its result type in `probe_intrinsic` in [expr](../compiler/expr.pylos), any C in the [runtime](../runtime/pylos.h), the [guide](guide.md), the [reference](language.md), `builtin_docs` in [doc](../compiler/doc.pylos) and the [editor grammar](../editors/vscode/syntaxes/pylos.tmLanguage.json). After 1.0, a program may already have the name, so recognize it only where `find` has none, as `formats` does for `pad` |
| How `print`, `concat` and `Builder.add` write a value | `Piece`, `pieces` and `write_piece` in [calls](../compiler/calls.pylos), and the `py_out` functions in the [runtime](../runtime/pylos.h) |
| Syntax | [lex](../compiler/lex.pylos), [parse](../compiler/parse.pylos) and its `parse_keyword`, node kinds in [ast](../compiler/ast.pylos), probing and lowering in [expr](../compiler/expr.pylos) or [stmt](../compiler/stmt.pylos), [constants](../compiler/constants.pylos), [fmt](../compiler/fmt.pylos), the editor grammar, the guide and the reference |
| Standard function | Its file in `std/`, with a comment that `pylos doc` prints, and that module's row in the guide. A helper starts with `_`. Before 1.0, `python3 tests/docs.py --write` adds the name to `first_names` in [load](../compiler/load.pylos) |
| Standard module | A file in `std/`, `standard_modules`, `standard_source` and the unknown-module message in [load](../compiler/load.pylos), a line in [embed](../bootstrap/embed.pylos), a row in the guide, the list in the [reference](language.md) and the [import snippet](../editors/vscode/snippets/pylos.json) |
| Command or option | `driver_help`, `driver_usage` and `driver` in [main](../compiler/main.pylos), [native](../compiler/native.pylos), the [tooling page](tooling.md) and, for a command, the README |

[The documentation check](../tests/docs.py) catches many of the places left out. The compiler's own sources cannot use a new feature until [the first compiler](../bootstrap/README.md) has it.

## Working on the compiler

Run `make check` before and after changes. Keep focused unit tests beside the Pylos functions they exercise. After `make`, `./pylos test compiler/main.pylos` runs them. Add language contracts to [the semantics suite](../tests/semantics.pylos), library behavior to [the library suite](../tests/std.pylos) and observable process behavior, including rejected programs, to [the command-line suite](../tests/cli.py). Cover both acceptance and rejection. `make check` also requires formatted sources, so run `./pylos fmt` on the files you change. Run `make sanitize` on supported toolchains after compiler or runtime changes.

To inspect a generated program, use `./pylos emit-c examples/parallel.pylos -o build/parallel.c`. If the C compiler rejects what the checker accepted, that is a compiler bug. Debug and sanitized builds add `#line` directives, so their symbols refer to Pylos lines. [joined](../compiler/body.pylos) puts the code of a statement on one line, because C counts lines after a directive. `emit-c`, release builds and cached scripts leave the directives out. Pylos compile diagnostics and ordinary runtime bounds errors refer to the original source.

For performance changes, keep the original source and paired C control available. Compare answers before comparing times. Use the [benchmark protocol](../bench/README.md) and retain the samples.

## Checking, building and self-hosting

The checker and C emitter share a typed lowering pass. `pylos check` validates the same declarations, bodies, type layouts and test blocks as a build. It skips assembling the final C translation unit and suppresses body text. Some intermediate type names and expressions are still constructed. The driver can render the same structured error as a source excerpt or as [JSON](tooling.md).

An error inside a body does not unwind. [reject](../compiler/program.pylos) records it, lowers the remaining declarations on top of the abandoned frame with output suppressed, then exits. A generic declaration is a template. [infer](../compiler/expr.pylos) chooses type arguments without lowering an operand, and [instantiate](../compiler/types.pylos) appends the function to the declaration list, where the same loop reaches it. A method call becomes an ordinary call, once per body, because its receiver's type can differ between instances.

An enum with fields is a tag and storage that its cases share. Each field name has one offset in the whole enum, chosen in [enums](../compiler/enums.pylos), so the C struct has one member for it and reading a field costs a test of the tag and a load. Each case with fields also becomes a function declaration that constructs it, which gives calls their type inference and argument checks. An arm of a match records which cases its subject can have. That turns a wrong field into a compile error, but it removes the test of the tag only when the subject cannot change. The C compiler removes most of the others. A wrong field is left to the test at run time when the arm uses its subject as a whole, because that may change or test the case. It is still an error when the subject cannot change and no case of the arm has the field.

The compiler records each constant's incoming dependency count and the list of declarations that use it. Once a declaration is ready, checking it releases each outgoing edge once. This removes repeated scans of unresolved declarations when references point forward. Constants still initialize at program startup.

A generated temporary may supply storage for a new binding. Mutable reads still need snapshots when a later operation could change their value. Even a read through a string can observe mutable bytes through `text`. The [borrow checks](../compiler/expr.pylos) trace a few known sources of views and local addresses through immutable bindings. They stop at mutable assignments and many aggregate boundaries. [The tracer](../compiler/trace.pylos) follows a call from the syntax tree of the function it names, and answers only when all of its results come from one parameter, or all from storage nobody may free. A rule about some of the results would reject correct programs.

Compiler data lives in two arenas. One holds sources, types and global declarations. The other holds intermediate strings, scopes and names for the current function. Lowering copies completed function text into the translation unit before releasing that function's temporary storage. An aggregate stores its size, alignment and maximum by-value height, so caching its layout cannot make a deep type depend on declaration order.
