# Performance

Medians in milliseconds on one Apple M1 Pro with Apple Clang and rustc 1.93. Lower is faster. Each run includes process launch, and every pair must print identical output. `make bench` measures again and rewrites the samples. `python3 tests/docs.py --write` updates these tables from them.

## Pylos and Rust

Both sides use safe indexing and the standard library of the language. Rust uses `-C opt-level=3 -C codegen-units=1`. [Harness](rust.py) · [Samples](rust-results.json)

<!-- table:rust -->
| Program | Pylos | Rust | Pylos / Rust | Pylos build | Rust build |
| --- | ---: | ---: | ---: | ---: | ---: |
| [Integer mix](mix.pylos) | 78.2 | 78.4 | 1.00× | 77 | 135 |
| [Sieve](sieve.pylos) | 18.7 | 21.7 | 0.86× | 85 | 140 |
| [Floating point](orbit.pylos) | 74.6 | 86.5 | 0.86× | 79 | 136 |
| [Sort 2M integers](sort.pylos) | 77.2 | 54.2 | 1.42× | 120 | 218 |
| [Print 3M lines](print.pylos) | 137.7 | 133.7 | 1.03× | 79 | 164 |
| [Word frequency](wordfreq.pylos) | 51.3 | 44.8 | 1.14× | 229 | 315 |
<!-- end -->

Rust is ahead on sorting, where its library has a more elaborate algorithm, and on word frequency, even though its default hash resists crafted keys and the Pylos hash does not. Rust also proves memory safety, which Pylos does not.

## Pylos and C

Both sides use the same host compiler with `-O3`. The Pylos build includes checking and C generation. [Harness](run.py) · [Samples](native-results.json)

<!-- table:c -->
| Program | Pylos | C | Pylos / C | Pylos build | C build |
| --- | ---: | ---: | ---: | ---: | ---: |
| [Integer mix](mix.pylos) | 78.3 | 78.2 | 1.00× | 78 | 60 |
| [Sieve](sieve.pylos) | 18.8 | 16.6 | 1.13× | 84 | 67 |
| [Sieve, stepped range](stride.pylos) | 16.5 | 16.4 | 1.01× | 89 | 68 |
| [Sieve, raw pointer](pointer.pylos) | 19.6 | 16.8 | 1.17× | 84 | 68 |
| [Floating point](orbit.pylos) | 75.2 | 75.3 | 1.00× | 80 | 62 |
| [Count words](../examples/words.pylos) | 6.4 | 6.4 | 1.01× | 87 | 68 |
<!-- end -->

The stepped range and the raw pointer are variants of the same sieve. A stepped range keeps its bounds checks and still matches C, because one check covers the whole interval. The plain loop checks every index.

## Limits

These are small programs on one machine with warm file caches. They say little about large applications, long-running memory use or thread scaling. The sieve was used to tune the compiler. Differences of a few percent are within the variation between runs.
