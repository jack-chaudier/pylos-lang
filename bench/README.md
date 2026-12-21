# Performance

Medians in milliseconds on one Apple M1 Pro with Apple Clang and rustc 1.93. Lower is faster. Each run includes process launch, and every pair must print identical output. `make bench` measures again and rewrites the samples. `python3 tests/docs.py --write` updates these tables from them.

## Pylos and Rust

Both sides use safe indexing and the standard library of the language. Rust uses `-C opt-level=3 -C codegen-units=1`. [Harness](rust.py) · [Samples](rust-results.json)

<!-- table:rust -->
| Program | Pylos | Rust | Pylos / Rust | Pylos build | Rust build |
| --- | ---: | ---: | ---: | ---: | ---: |
| [Integer mix](mix.pylos) | 78.5 | 78.8 | 1.00× | 80 | 137 |
| [Sieve](sieve.pylos) | 19.4 | 22.3 | 0.87× | 89 | 144 |
| [Floating point](orbit.pylos) | 76.7 | 87.8 | 0.87× | 83 | 140 |
| [Sort 2M integers](sort.pylos) | 53.6 | 55.8 | 0.96× | 165 | 230 |
| [Print 3M lines](print.pylos) | 128.0 | 137.2 | 0.93× | 87 | 170 |
| [Word frequency](wordfreq.pylos) | 48.9 | 54.2 | 0.90× | 268 | 375 |
| [Five-body gravity](nbody.pylos) | 48.1 | 34.2 | 1.41× | 117 | 215 |
| [Multiply matrices](matrix.pylos) | 26.0 | 26.0 | 1.00× | 102 | 186 |
| [Binary search tree](tree.pylos) | 63.3 | 65.1 | 0.97× | 89 | 154 |
<!-- end -->

Rust is well ahead on five-body gravity. Its exclusive references prove that two bodies never overlap, so the optimizer can work on several at once. Pylos pointers may overlap, as in C. The last three programs were added after tuning on the first six, to check that the gains carry over.

Sorting uses random integers. Rust's library also recognizes partly sorted input, which this does not measure. Rust's default hash resists crafted keys and the Pylos hash does not. Rust proves memory safety, and Pylos does not.

## Pylos and C

Both sides use the same host compiler with `-O3`. The Pylos build includes checking and C generation. [Harness](run.py) · [Samples](native-results.json)

<!-- table:c -->
| Program | Pylos | C | Pylos / C | Pylos build | C build |
| --- | ---: | ---: | ---: | ---: | ---: |
| [Integer mix](mix.pylos) | 78.3 | 78.3 | 1.00× | 81 | 61 |
| [Sieve](sieve.pylos) | 19.3 | 17.0 | 1.14× | 88 | 69 |
| [Sieve, stepped range](stride.pylos) | 17.1 | 16.8 | 1.01× | 92 | 68 |
| [Sieve, raw pointer](pointer.pylos) | 19.4 | 16.9 | 1.15× | 87 | 68 |
| [Floating point](orbit.pylos) | 75.0 | 75.3 | 1.00× | 82 | 61 |
| [Count words](../examples/words.pylos) | 6.6 | 6.4 | 1.02× | 88 | 67 |
<!-- end -->

The stepped range and the raw pointer are variants of the same sieve. A stepped range keeps its bounds checks and still matches C, because one check covers the whole interval. The plain loop checks every index.

## Limits

Every program is small and ran on one machine with warm file caches. They say little about large applications, long-running memory use or thread scaling. The sieve was used to tune the compiler. Differences of a few percent are within the variation between runs.
