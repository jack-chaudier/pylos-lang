# Compiler map

Pylos is a single Rust crate. The library builds a translation unit. The CLI handles files, tools and processes.

| Stage | Source | Responsibility |
| --- | --- | --- |
| Scan | [lex.rs](../src/lex.rs) | Byte spans, numeric and byte literals, comments and newlines |
| Parse | [parse.rs](../src/parse.rs), [ast.rs](../src/ast.rs) | Declarations, lexical blocks and precedence-based expression parsing |
| Load | [source.rs](../src/source.rs) | Import graph, standard modules, line lookup and source excerpts |
| Declare | [compiler/mod.rs](../src/compiler/mod.rs), [types.rs](../src/compiler/types.rs) | Collect names and signatures, order constants, resolve types and order C layouts |
| Lower | [expr.rs](../src/compiler/expr.rs), [stmt.rs](../src/compiler/stmt.rs), [calls.rs](../src/compiler/calls.rs) | Check bodies, sequence side effects, track writable locations and emit C11 |
| Run | [pylos.h](../runtime/pylos.h), [backend.h](../runtime/backend.h) | Embedded allocation, I/O, runtime checks and thread support |
| Drive | [main.rs](../src/main.rs) | Stage private temporary outputs, invoke the host compiler, publish a complete binary or execute it |
| Format | [fmt.rs](../src/fmt.rs) | Format spans from the same scanner while retaining literals, comments and statement boundaries |

## Invariants

- Keep source offsets in bytes until diagnostic rendering. Each module owns its source and path. Parser recursion and expression tree height are capped at 64. The import depth limit is 128.
- Resolve aliases before comparing types. Gather all function signatures before checking bodies. Generate forward declarations for record, array and slice wrappers, then order layouts by by-value dependencies. Cycles through pointers or slices are allowed.
- A lowered value is a stable expression or an addressable place with a mutability flag. Snapshot a place before evaluating a later expression that can change it. Emit calls immediately. Keep lazy operands and match arms in their own C blocks.
- Each lexical scope records deferred code with the names in scope at registration. Capture a return value before cleanup. Break and continue unwind through the nearest loop scope.
- Exclusive stepped loops compute the number of visits using unsigned distance, avoiding signed overflow. For an exact immutable `int` induction variable, indexing checks whether the entire interval fits the current sequence. Otherwise the ordinary per-index check runs. The proof has to remain valid if a view is reassigned or a nested scope shadows the loop variable.
- The generated C contains the embedded runtime, user functions and a C entry point for the selected mode. Ordinary builds omit test bodies. No system compiler is needed to check a program. Linking is where unresolved external symbols are diagnosed.

## Working on the compiler

Run `make check` before and after changes. Extend Rust unit tests for syntax or formatting. Add observable, end-to-end regressions to [tests/language.rs](../tests/language.rs) for language behavior. Cover both acceptance and rejection. Run `make sanitize` on supported toolchains after memory or concurrency changes.

To inspect a generated program, use `./pylos emit-c examples/parallel.pylos -o build/parallel.c`. Host debug symbols refer to generated C. Pylos compile diagnostics and ordinary runtime bounds errors refer to the original source.

For performance changes, keep the original source and paired C control available. Compare answers before comparing times. Use the [benchmark protocol](../bench/README.md) and retain the samples.

## Checking, building and self-hosting

The checker and C emitter share a typed lowering pass. `compiler::check` validates the same declarations, bodies, type layouts and test blocks as a build. It skips assembling the final C translation unit and suppresses body text. Some intermediate type names and expressions are still constructed. The driver can render the same structured error as a source excerpt or as [JSON](tooling.md).

The compiler records each constant's incoming dependency count and the list of declarations that use it. Once a declaration is ready, checking it releases each outgoing edge once. This removes repeated scans of unresolved declarations when references point forward. Constants still initialize at program startup.

A generated temporary may supply storage for a new binding. Mutable reads still need snapshots when a later operation could change their value. Even a read through a string can observe mutable bytes through `text`. The [borrow checks](../src/compiler/borrow.rs) trace a few known sources of views and local addresses through immutable bindings. They stop at mutable assignments, calls into user code and many aggregate boundaries.

The [Pylos front end](../bootstrap/README.md) parses and formats its own source. Differential tests compare token spans, formatting and malformed input diagnostics with the Rust compiler. See the [design review](review.md) for the remaining steps toward self-hosting.
