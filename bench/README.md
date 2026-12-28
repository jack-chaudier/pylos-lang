# Performance

Medians in milliseconds on one Apple M1 Pro with Apple Clang and rustc 1.93, measured with Pylos 1.0.0. Lower is faster. On Linux with GCC 13, version 1.1.0 runs each of the nine programs below within 0.2% of the instructions of 1.0.1 or in fewer: printing takes 48% fewer and the matrices 66%. Each run includes process launch, and every pair must print identical output. `make bench` needs rustc. It measures again and updates the samples, these tables and the front pages.

Four larger programs, each also written in Go and Rust, are in [the scorecard](scorecard/README.md).

## Pylos and Rust

Both sides use safe indexing and the standard library of the language. Rust uses `-C opt-level=3 -C codegen-units=1`. [Harness](rust.py) · [Samples](rust-results.json)

<!-- table:rust -->
| Program | Pylos | Rust | Pylos / Rust | Pylos build | Rust build |
| --- | ---: | ---: | ---: | ---: | ---: |
| [Integer mix](mix.pylos) | 80.5 | 80.5 | 1.00× | 95 | 149 |
| [Sieve](sieve.pylos) | 20.8 | 23.6 | 0.88× | 103 | 160 |
| [Floating point](orbit.pylos) | 77.6 | 89.4 | 0.87× | 97 | 152 |
| [Sort 2M integers](sort.pylos) | 55.2 | 56.7 | 0.97× | 147 | 241 |
| [Print 3M lines](print.pylos) | 132.4 | 137.3 | 0.96× | 101 | 178 |
| [Word frequency](wordfreq.pylos) | 44.7 | 49.6 | 0.90× | 190 | 346 |
| [Five-body gravity](nbody.pylos) | 49.0 | 34.7 | 1.41× | 126 | 222 |
| [Multiply matrices](matrix.pylos) | 27.1 | 26.6 | 1.02× | 117 | 192 |
| [Binary search tree](tree.pylos) | 59.7 | 60.5 | 0.99× | 102 | 160 |
<!-- end -->

Rust is well ahead on five-body gravity. The difference is a limit in Clang, which stops just short of unrolling the loop over five bodies completely. Building with `CC="cc -mllvm -unroll-threshold=320"` brings Pylos within a few percent. The last three programs were added after tuning on the first six, to check that the gains carry over.

Sorting uses random integers. Rust's library also recognizes partly sorted input, which this does not measure. Rust's default hash resists crafted keys and the Pylos hash does not. Rust proves memory safety, and Pylos does not.

## Pylos and C

Both sides use the same host compiler with `-O3`. The Pylos build includes checking and C generation. [Harness](run.py) · [Samples](native-results.json)

<!-- table:c -->
| Program | Pylos | C | Pylos / C | Pylos build | C build |
| --- | ---: | ---: | ---: | ---: | ---: |
| [Integer mix](mix.pylos) | 80.0 | 80.0 | 1.00× | 95 | 64 |
| [Sieve](sieve.pylos) | 20.8 | 18.1 | 1.15× | 104 | 73 |
| [Sieve, stepped range](stride.pylos) | 18.1 | 17.9 | 1.02× | 108 | 73 |
| [Sieve, raw pointer](pointer.pylos) | 21.0 | 17.9 | 1.17× | 101 | 72 |
| [Floating point](orbit.pylos) | 77.1 | 77.2 | 1.00× | 100 | 66 |
| [Count words](../examples/words.pylos) | 6.9 | 6.9 | 0.99× | 127 | 71 |
<!-- end -->

The stepped range and the raw pointer are variants of the same sieve. A stepped range keeps its bounds checks and still matches C, because one check covers the whole interval. The plain loop checks every index.

## Limits

Every program is small and ran on one machine with warm file caches. They say little about large applications, long-running memory use or thread scaling. The printing program writes through a 64 KiB buffer in Pylos and the 8 KiB default of `BufWriter` in Rust. The sieve was used to tune the compiler. Differences of a few percent are within the variation between runs.
