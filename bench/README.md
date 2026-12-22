# Performance

Medians in milliseconds on one Apple M1 Pro with Apple Clang and rustc 1.93. Lower is faster. Each run includes process launch, and every pair must print identical output. `make bench` needs rustc, measures again and rewrites the samples. `python3 tests/docs.py --write` updates these tables from them.

## Pylos and Rust

Both sides use safe indexing and the standard library of the language. Rust uses `-C opt-level=3 -C codegen-units=1`. [Harness](rust.py) · [Samples](rust-results.json)

<!-- table:rust -->
| Program | Pylos | Rust | Pylos / Rust | Pylos build | Rust build |
| --- | ---: | ---: | ---: | ---: | ---: |
| [Integer mix](mix.pylos) | 79.7 | 79.8 | 1.00× | 70 | 139 |
| [Sieve](sieve.pylos) | 20.3 | 23.2 | 0.88× | 89 | 159 |
| [Floating point](orbit.pylos) | 74.8 | 86.5 | 0.86× | 80 | 148 |
| [Sort 2M integers](sort.pylos) | 54.9 | 56.0 | 0.98× | 143 | 224 |
| [Print 3M lines](print.pylos) | 130.6 | 137.7 | 0.95× | 80 | 180 |
| [Word frequency](wordfreq.pylos) | 42.5 | 46.4 | 0.92× | 247 | 341 |
| [Five-body gravity](nbody.pylos) | 47.0 | 33.0 | 1.43× | 99 | 196 |
| [Multiply matrices](matrix.pylos) | 25.6 | 25.6 | 1.00× | 88 | 175 |
| [Binary search tree](tree.pylos) | 52.3 | 52.9 | 0.99× | 77 | 149 |
<!-- end -->

Rust is well ahead on five-body gravity, and the same loop in C is as slow as Pylos. The difference is a limit in Clang, which stops just short of unrolling the loop over five bodies completely. Raising it with `-mllvm -unroll-threshold=320` brings Pylos within a few percent. Rust stays fast without its aliasing guarantees, so overlapping pointers are not the cause. The last three programs were added after tuning on the first six, to check that the gains carry over.

Sorting uses random integers. Rust's library also recognizes partly sorted input, which this does not measure. Rust's default hash resists crafted keys and the Pylos hash does not. Rust proves memory safety, and Pylos does not.

## Pylos and C

Both sides use the same host compiler with `-O3`. The Pylos build includes checking and C generation. [Harness](run.py) · [Samples](native-results.json)

<!-- table:c -->
| Program | Pylos | C | Pylos / C | Pylos build | C build |
| --- | ---: | ---: | ---: | ---: | ---: |
| [Integer mix](mix.pylos) | 79.0 | 79.0 | 1.00× | 79 | 65 |
| [Sieve](sieve.pylos) | 20.3 | 17.6 | 1.15× | 83 | 70 |
| [Sieve, stepped range](stride.pylos) | 17.6 | 17.7 | 0.99× | 92 | 73 |
| [Sieve, raw pointer](pointer.pylos) | 19.7 | 17.2 | 1.15× | 82 | 69 |
| [Floating point](orbit.pylos) | 74.5 | 74.8 | 1.00× | 74 | 61 |
| [Count words](../examples/words.pylos) | 6.5 | 6.4 | 1.01× | 79 | 66 |
<!-- end -->

The stepped range and the raw pointer are variants of the same sieve. A stepped range keeps its bounds checks and still matches C, because one check covers the whole interval. The plain loop checks every index.

## Limits

Every program is small and ran on one machine with warm file caches. They say little about large applications, long-running memory use or thread scaling. The printing program writes through a 64 KiB buffer in Pylos and the 8 KiB default of `BufWriter` in Rust. The sieve was used to tune the compiler. Differences of a few percent are within the variation between runs.
