# Pylos 0.1.1 design and compiler review

**Recommendation** — Keep one language for small scripts and compiled programs. Preserve explicit ownership, predictable value semantics and a short command list. Make the common path easy to read before expanding the feature set.

This review starts from [the supplied 0.1.0 snapshot](https://github.com/jack-chaudier/pylos-lang/commit/99d1cae1bc4d7db0b4272fbcd66efe77d424cb26). The original suite passed. Focused counterexamples then exposed issues outside those tests. The [language tests](../tests/language.rs) and [scanner comparison](../tests/bootstrap.rs) exercise the changes against real native programs.

## Design decisions

| Question | Decision | Trade-off |
| --- | --- | --- |
| Which filename should readers recognize? | Use `.pylos` throughout the repository. Accept `.pls` and `.pyl`. | Two extra characters make the name unmistakable. Extensionless imports reject ambiguities so adding a second spelling cannot silently change the program. |
| How does a script become a program? | Start with top-level statements and introduce `main` for an explicit exit status. | One entry point per graph. A file with executable top-level statements cannot be imported. |
| How many spellings should beginners learn? | Teach `let`, `var`, type-after-name, `and`, `or` and `not` in the book. | Existing `:=`, optional colons and symbolic logic remain compatible. Avoid adding more aliases. |
| What belongs in the language? | Keep typed storage, control flow and a few runtime operations intrinsic. Put ordinary algorithms in Pylos modules. | The compiler already reserves 20 intrinsic function names, plus special forms including `alloc` and `sizeof`. Every extra intrinsic consumes a global name. |
| How much should be inferred? | Let context choose a numeric literal's width. Keep function signatures and conversions between typed values explicit. | Short expressions stay readable. A numeric calculation across declared widths still requires a deliberate cast. |
| Where should optimization live? | Preserve evaluation order and checks in Pylos. Give Clang straightforward C and let it optimize the target. | Builds inherit host toolchain latency and quirks. Debug symbols still point into generated C. |

## Correctness findings

| Area | Reproduced behavior in 0.1.0 | Change and remaining boundary |
| --- | --- | --- |
| Name lookup | A local record named `Mode` with field `High: 42` printed enum ordinal `0` for `Mode.High`. | Lexical values win during field lookup. A local with the same spelling can therefore hide an enum. |
| Literal inference | `-1 < x` failed for `i32` when `1 < x` succeeded. A leading `null` could fail against a pointer field. | Inspect typed peers without evaluating them. A side-effecting right operand still runs once. Typed widths never silently convert to one another. |
| Match and control flow | Duplicate negative literal patterns slipped through. A terminal `panic` required a dummy return. | Reject duplicate stable literal patterns and recognize a direct panic statement as terminal. Dynamic patterns can still overlap. |
| Constant initialization | A pointer field access could dereference null while initializing a constant. | Reject implicit pointer dereferences alongside explicit ones. Arithmetic in constants can still fail during startup. |
| Aggregate layout | Very large nested arrays passed checking and then failed in Clang. | Check size, alignment, padding and multiplication when ordering layouts for the 64-bit backend. A valid layout can still be too large for the stack or available memory. |
| Storage | Obvious frees of literals or stack views and returns of addresses into local arrays passed checking. | Follow direct addresses, views, immutable aliases and simple matches. No whole-program ownership analysis is implied. |
| Syntax and diagnostics | Misplaced numeric underscores were accepted. Bare CR line endings gave incorrect rows. | Enforce digit separators and share newline handling across renderers. The formatter also preserves an outer control block around a match condition. |

### Memory and threads remain the largest risks

`let` fixes a binding. A slice still grants write access to its elements. Copying a record containing a slice copies the view. This is cheap and permits clear data-parallel code, but two innocuous-looking records can share storage. A deferred cleanup also reads arguments at block exit. Keep the original allocation in a `let` binding and assign separate names to views.

The checker cannot establish who owns the result of an arbitrary function. Mutable rebinding, references hidden in records, double frees, pointer casts, unjoined threads and data races need human review and targeted tests. The sanitizer target exercises specific paths with AddressSanitizer and UndefinedBehaviorSanitizer. It neither detects every lifetime issue nor checks races. Raw-pointer indexing has no upper bound.

## What changed in the compiler

A dependency queue replaces repeated scans of unresolved constants. Work for ordering now scales with the number of declarations plus dependency edges. Type checking shares the same lowering rules as native builds, skips body output and still checks unused functions and tests. Reusing stable temporaries reduces generated C. Mutable reads and bytes read through a potentially aliased string are still captured before later side effects.

On the M1 Pro, the reverse-order 2,000-constant check went from **83.02 ms to 8.58 ms**. With the same declarations already ordered, it went from 9.98 ms to 8.97 ms. The generated 1,000-function case emitted 16.5% fewer C bytes. Small scripts remained around 4 ms to check. The [raw samples and controls](../bench/README.md) show where the optimization matters.

Native execution was close to C on four of six rows. Two sieve variants were about 13% slower. Native compilation and linking took 78–88 ms for the six Pylos programs, with an observable premium over direct C builds. Building once is still the best option for repeated launches. There is no persistent compilation cache.

## Self-hosting

Yes, the compiler can migrate into Pylos while continuing to emit C11. Writing assembly first is unnecessary. The existing Rust compiler can be the seed compiler. [Rust's own bootstrap guide](https://rustc-dev-guide.rust-lang.org/building/bootstrapping/intro.html) describes its move from an OCaml implementation to building Rust with an earlier Rust compiler.

1. **Start with a differential test.** The [Pylos scanner](../bootstrap/lexer.pylos) already reports the same kinds and byte spans as the Rust lexer across the checked-in corpus, including itself. It assumes valid input. Literal decoding and malformed-input diagnostics remain in Rust.
2. **Build the front end incrementally.** Add decoded token values and error cases, then a parser with arena-backed nodes addressed by indexes. Compare acceptance, rejection and locations with the Rust implementation. Keep layouts and symbol tables explicit.
3. **Reuse the C backend contract.** Port name resolution, type checking and emission. A Pylos-to-C program can write C to stdout and leave toolchain invocation to a small build script. A shell driver is sufficient during bootstrapping.
4. **Prove the cycle.** Use the Rust seed to build the Pylos compiler, use that compiler to build its own source, then repeat. Compare normalized C output and independently run the full positive, negative and runtime suites at each stage. Keep the seed available until a clean checkout can reproduce the chain.

A self-hosted compiler and direct machine-code generation are separate goals. Maintaining a second target backend would also mean owning instruction selection, ABI details, object files and debugging information. Keep that work behind measured needs.

## Is it a good language for agents?

**For a coding agent writing small tools, the early evidence is positive.** Simple syntax, explicit signatures, a local reference, structured compiler feedback and executable examples make the edit loop short. Two first drafts passed a [small independent functional trial](tooling.md). There was no comparison language or repair benchmark. Larger changes, wrong-but-compiling code and manual ownership remain open risks.

**For implementing an autonomous agent, Pylos is currently a better fit for a native worker than the whole service.** Its standard modules cover basic math and text. HTTP clients, structured data parsing, retries, cancellation and isolation would need libraries or foreign code. Keep those policies outside the core language. A controller can already pass data through stdin and consume a small program's stdout and exit status.

## Next experiments, in order

1. **Useful failures.** Add more precise ownership examples and typed diagnostics for returning storage through records. Measure both missed bugs and incorrect rejections. Prioritize recoverable parsing and I/O errors before expanding the library.
2. **Repeated builds.** Profile a multi-file edit loop. Cache only with a demonstrated win and invalidation tests for changed imports, toolchain, runtime, flags and environment. A stale executable is a correctness failure.
3. **Small libraries.** Use real programs, including the scanner, to identify duplicated code. A growable byte buffer and a fallible integer parser are candidates for library modules. Avoid adding names to every file.
4. **Generics when duplication justifies them.** Try explicit type parameters on ordinary functions first. Measure clarity of diagnostics, code size and compilation cost against handwritten versions. Avoid implicit conversions or a trait system by default.
5. **Broader validation.** Run clean builds on Linux, add randomized expression and evaluation-order comparisons, and study memory and throughput on longer tasks. For coding agents, use held-out repository edits and measure correct repairs, tool calls and regressions against familiar languages.
