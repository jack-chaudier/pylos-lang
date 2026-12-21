# Pylos 0.1.1 performance

These are local measurements on one Apple M1 Pro, arm64 Darwin 27.3.0. The compiler was built with Rust 1.93.0. Native builds used Apple Clang 21.0.0. All times are medians in milliseconds. Lower is faster.

[Compiler samples](compiler-results.json) · [Native samples](native-results.json) · [Original 0.1.0 samples](results.json)

## Compiler performance

The [driver comparison](compiler.py) alternates the original [0.1.0](https://github.com/jack-chaudier/pylos-lang/commit/99d1cae1bc4d7db0b4272fbcd66efe77d424cb26) and current release binaries on identical files. It builds each program and checks that the two executables print identical, nonempty output before timing. Each column includes process launch and file loading. There are 15 timed invocations per compiler and operation after warmup. Emission includes transferring self-contained C over a pipe. Neither timed command invokes Clang.

| Input | Check 0.1.0 | Check 0.1.1 | Emit C 0.1.0 | Emit C 0.1.1 | Generated C bytes, old → new |
| --- | ---: | ---: | ---: | ---: | ---: |
| [Hello](../examples/hello.pylos) | 4.15 | 4.05 | 4.09 | 4.11 | 7,522 → 7,403 |
| [Scanner](https://github.com/jack-chaudier/pylos-lang/blob/e42ccc41690951a6eb2b64c543d9cfb296085563/bootstrap/lexer.pylos) | 4.46 | 4.41 | 4.37 | 4.32 | 29,652 → 26,649 |
| 1,000 generated functions | 12.86 | 11.72 | 13.01 | 12.70 | 380,956 → 318,108 |
| 2,000 constants in dependency order | 9.98 | 8.97 | 10.28 | 9.67 | 316,848 → 275,000 |
| Same constants in reverse order | 83.02 | 8.58 | 83.86 | 9.14 | 316,848 → 275,000 |

**The strongest result is the removal of repeated work on reverse-ordered declarations.** Checking the reverse chain took about 9.7 times as long on the old compiler. The ordered control shows the size of the effect attributable to declaration order. A generator creates the two chains and the 1,000-function case. They exercise compiler scaling. They do not represent a typical application.

The compiler now reuses temporary storage and omits test bodies from ordinary C output. The generated function workload emitted about 16.5% fewer bytes. Differences on small programs are close to process-launch variation. C source length does not directly measure runtime speed or executable size. The scanner fixture replaces its two terminal panics with returns in both versions because 0.1.0 required explicit returns. The scanner measures its own valid source, so those failure paths are unused.

## Native performance against C

The [native harness](run.py) builds both sides with `-std=c11 -pthread -fno-strict-aliasing -ffp-contract=off -O3` and links libm. Each pair uses the same host compiler, warmed once. A build includes the Pylos driver, checks, C generation, compilation and linking on the Pylos side. The C side includes compilation and linking. The compiler's own Rust build is excluded.

| Workload | Input | Pylos run | C run | Pylos / C | Pylos build | C build |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| [Integer mix](mix.pylos) | 40M iterations | 78.86 | 78.79 | 1.001× | 81.12 | 66.61 |
| [Sieve, while](sieve.pylos) | 12M bytes | 20.53 | 18.21 | 1.127× | 83.88 | 70.54 |
| [Sieve, stepped range](stride.pylos) | 12M bytes | 17.84 | 17.92 | 0.995× | 88.48 | 73.77 |
| [Sieve, raw pointer](pointer.pylos) | 12M bytes | 19.71 | 17.49 | 1.127× | 83.70 | 71.41 |
| [Floating-point escape iterations](orbit.pylos) | 1000 × 1000 | 75.52 | 75.65 | 0.998× | 77.61 | 63.81 |
| [Word count](../examples/words.pylos) | 8 MiB | 7.09 | 7.13 | 0.995× | 82.61 | 69.56 |

1. Check output byte for byte on inputs 1, 31, 127 and the listed size. Fail on mismatches or nonzero exits. The word counter reads file prefixes of those lengths, with a second check against Python's `bytes.split()`.
2. Alternate build order for seven timed builds per language. Warm up the last binaries, then alternate launch order for 21 timed runs per language and validate every output.
3. Use a monotonic timer. Include process creation, argument handling, allocation, file access when applicable, computation, printing and exit. Exclude source generation for the word-count input. The repeated file is likely cached by the OS. This measures a warm read and scan. Cold storage throughput remains untested.

The three sieves use [one C implementation](sieve.c), separately timed for each pair. All count 788,060 primes. Stepping took about 13% less time than the Pylos while loop and kept bounds checks. The raw pointer version still trailed C. The sieve was used to tune this compiler and remains a development case. Other controls are [mix.c](mix.c), [orbit.c](orbit.c) and [words.c](words.c).

The small differences on the mix, stepped sieve, floating-point and word workloads are within the scale of observed timing variation. End-to-end builds still took about 17–22% longer than C. These are four algorithms on one host. Scheduling, frequency and cache state are uncontrolled. Larger application builds, cold storage, long-running memory use and thread scaling remain unmeasured.

## Pylos and Rust

[rust.py](rust.py) compares the 0.2.0 compiler with rustc 1.93 on the same M1 Pro. Both sides use safe indexing and the same algorithm. Rust uses `-C opt-level=3 -C codegen-units=1`. Outputs must match. Times are medians of 15 alternating runs in milliseconds. [Samples](rust-results.json).

| Workload | Pylos run | Rust run | Pylos / Rust | Pylos build | Rust build |
| --- | ---: | ---: | ---: | ---: | ---: |
| [Integer mix](mix.pylos) | 78.2 | 78.4 | 1.00× | 77 | 135 |
| [Sieve](sieve.pylos) | 18.7 | 21.7 | 0.86× | 85 | 140 |
| [Floating-point escape](orbit.pylos) | 74.6 | 86.5 | 0.86× | 79 | 136 |
| [Sort 2M integers](sort.pylos) | 77.2 | 54.2 | 1.42× | 120 | 218 |
| [Print 3M lines](print.pylos) | 137.7 | 133.7 | 1.03× | 79 | 164 |
| [Word frequency, 1.5M words](wordfreq.pylos) | 51.3 | 44.8 | 1.14× | 229 | 315 |

Pylos is level or ahead on the first three and within 4% on printing. Rust is ahead on sorting, where its standard library has a more elaborate algorithm, and on word frequency, even though its default hash resists crafted keys and the Pylos hash does not. These are six small programs on one machine. Rust also proves memory safety, which Pylos does not.

## Reproduce

Run from the repository root with a full Git history and Python 3. The two compilers build in separate directories. Use an empty temporary directory for the archived baseline.

```sh
make
old=$(mktemp -d)
git archive 99d1cae | tar -x -C "$old"
cargo build --manifest-path "$old/Cargo.toml" --release --locked
python3 bench/compiler.py --baseline "$old/target/release/pylos" --runs 15 --json target/compiler-samples.json
python3 bench/run.py --runs 21 --builds 7 --json target/native-samples.json
```

`make bench` runs the native suite without writing samples. For the separate coding-agent usability checks, see the [tooling guide](../docs/tooling.md).
