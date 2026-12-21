# Compiler map

The compiler is a Pylos program. The Rust implementation in `src/` is only the seed that builds its first generation. [Bootstrapping](../bootstrap/README.md) explains how to build and compare three generations.

| Stage | Source | Responsibility |
| --- | --- | --- |
| Storage and diagnostics | [core](../compiler/core.pylos), [ast](../compiler/ast.pylos) | Arenas, buffers, syntax nodes, locations and error reporting |
| Scan and parse | [lex](../compiler/lex.pylos), [parse](../compiler/parse.pylos) | Token spans, literals, precedence and lexical blocks |
| Load | [load](../compiler/load.pylos) | Read sources and resolve imports, including the embedded standard modules |
| Declare | [decl](../compiler/decl.pylos), [types](../compiler/types.pylos), [constants](../compiler/constants.pylos) | Collect signatures, intern types, validate layouts and order constants |
| Lower | [body](../compiler/body.pylos), [expr](../compiler/expr.pylos), [methods](../compiler/methods.pylos), [calls](../compiler/calls.pylos), [stmt](../compiler/stmt.pylos) | Check values and statements, sequence effects and generate C11 |
| Assemble | [program](../compiler/program.pylos), [embed](../bootstrap/embed.pylos) | Compose the translation unit with the [runtime](../runtime/pylos.h) and [checks](../runtime/backend.h) |
| Drive | [main](../compiler/main.pylos), [native](../compiler/native.pylos) | Parse options, stage outputs, invoke the toolchain and run programs |
| Format | [fmt](../compiler/fmt.pylos) | Preserve tokens, comments and statement boundaries |

## Invariants

- Keep source offsets in bytes until diagnostic rendering. Each module owns its source and path. Parser recursion and expression tree height are capped at 64. The import depth limit is 128.
- Resolve aliases before comparing types. Gather all function signatures before checking bodies. Generate forward declarations for record, array and slice wrappers, then order layouts by by-value dependencies. Cycles through pointers or slices are allowed.
- A lowered value is a stable expression or an addressable place with a mutability flag. Snapshot a place before evaluating a later expression that can change it. Emit calls immediately. Keep lazy operands and match arms in their own C blocks.
- Each lexical scope records deferred code with the names in scope at registration. Capture a return value before cleanup. Break and continue unwind through the nearest loop scope.
- Exclusive stepped loops compute the number of visits using unsigned distance, avoiding signed overflow. For an exact immutable `int` induction variable, indexing checks whether the entire interval fits the current sequence. Otherwise the ordinary per-index check runs. The proof has to remain valid if a view is reassigned or a nested scope shadows the loop variable.
- The generated C contains the embedded runtime, user functions and a C entry point for the selected mode. Ordinary builds omit test bodies. No system compiler is needed to check a program. Linking is where unresolved external symbols are diagnosed.

## Working on the compiler

Run `make check` before and after changes. Keep focused unit tests beside the Pylos functions they exercise. Add language contracts to [the semantics suite](../tests/semantics.pylos) and observable process behavior to [the command-line suite](../tests/cli.py). Cover both acceptance and rejection. Run `make sanitize` on supported toolchains after memory or concurrency changes.

To inspect a generated program, use `./pylos emit-c examples/parallel.pylos -o build/parallel.c`. Host debug symbols refer to generated C. Pylos compile diagnostics and ordinary runtime bounds errors refer to the original source.

For performance changes, keep the original source and paired C control available. Compare answers before comparing times. Use the [benchmark protocol](../bench/README.md) and retain the samples.

## Checking, building and self-hosting

The checker and C emitter share a typed lowering pass. `pylos check` validates the same declarations, bodies, type layouts and test blocks as a build. It skips assembling the final C translation unit and suppresses body text. Some intermediate type names and expressions are still constructed. The driver can render the same structured error as a source excerpt or as [JSON](tooling.md).

An error inside a body does not unwind. [reject](../compiler/program.pylos) records it, lowers the remaining declarations on top of the abandoned frame with output suppressed, then exits. A generic declaration is a template. [infer](../compiler/expr.pylos) chooses type arguments without lowering an operand, and [instantiate](../compiler/types.pylos) appends the function to the declaration list, where the same loop reaches it. A method call becomes an ordinary call, once per body, because its receiver's type can differ between instances. The seed supports no generics, optionals, methods or standard modules, so `compiler/` cannot use them yet.

The compiler records each constant's incoming dependency count and the list of declarations that use it. Once a declaration is ready, checking it releases each outgoing edge once. This removes repeated scans of unresolved declarations when references point forward. Constants still initialize at program startup.

A generated temporary may supply storage for a new binding. Mutable reads still need snapshots when a later operation could change their value. Even a read through a string can observe mutable bytes through `text`. The [borrow checks](../compiler/expr.pylos) trace a few known sources of views and local addresses through immutable bindings. They stop at mutable assignments, calls into user code and many aggregate boundaries.

Compiler data lives in two arenas. One holds sources, types and global declarations. The other holds intermediate strings, scopes and names for the current function. Lowering copies completed function text into the translation unit before releasing that function's temporary storage. An aggregate stores its size, alignment and maximum by-value height, so caching its layout cannot make a deep type depend on declaration order.
