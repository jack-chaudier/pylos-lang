# Native benchmarks

Measured on an Apple M1 Pro, arm64 Darwin 27.3.0, with Apple Clang 21.0.0. These are local microbenchmarks for Pylos 0.1.0. The [raw samples](results.json) include compiler identity, output values and executable sizes.

| Workload | Input | Pylos run | C run | Pylos / C | Pylos build | C build |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| [Integer mix](mix.pyl) | 40M iterations | 80.02 ms | 80.30 ms | 0.997× | 81.61 ms | 69.00 ms |
| [Sieve, while](sieve.pyl) | 12M bytes | 20.88 ms | 18.38 ms | 1.136× | 92.10 ms | 76.95 ms |
| [Sieve, stepped range](stride.pyl) | 12M bytes | 18.26 ms | 18.10 ms | 1.009× | 95.62 ms | 78.15 ms |
| [Sieve, raw pointer](pointer.pyl) | 12M bytes | 20.59 ms | 17.97 ms | 1.146× | 89.59 ms | 76.11 ms |
| [Floating-point escape iterations](orbit.pyl) | 1000 × 1000 | 77.10 ms | 77.19 ms | 0.999× | 82.12 ms | 69.25 ms |

All times are medians. Lower is faster. The three sieve rows share [one C implementation](sieve.c), timed separately for each pair. They count 788,060 primes below 12 million. The other controls are [mix.c](mix.c) and [orbit.c](orbit.c).

The stepped loop took about 13% less time than the Pylos while loop. It computes the trip count once and allows the optimizer to hoist a check when the full range fits. Replacing slice access with raw pointers alone left most of the difference intact. The compiler was tuned using this sieve, so it is a development case. Sub-percent differences are within the observed timing variation. These results do not establish a general advantage over C.

## Reproduce

```sh
make
python3 bench/run.py --runs 21 --builds 7 --json build-samples.json
```

Run from the project root. Python uses only its standard library. `make bench` prints the same measurements without writing a report.

1. Build the release Pylos compiler separately. Compile each pair once to warm up toolchain initialization. Both paths use the same host compiler with `-std=c11 -pthread -fno-strict-aliasing -ffp-contract=off -O3` and link libm.
2. Compare stdout byte for byte at inputs 1, 31, 127 and the listed workload size. Fail on mismatches or nonzero exits.
3. Alternate build order across seven timed builds per language. Pylos build times include the driver, reading and checking source, code generation, host compilation and linking. C times include compilation and linking. The Rust build of the compiler is excluded.
4. Warm up the final binaries, then alternate order across 21 timed launches per language. Check every timed result. Run time includes process creation, argument handling, allocation, computation, printing the answer and process exit. The compiler is outside the execution timer.
5. Record milliseconds with a monotonic clock. CPU frequency, scheduling and cache state are uncontrolled. No debugger or sanitizer is enabled.

The measurements cover three algorithms on one host. They say little about large-project builds, I/O, multithreaded scaling or memory use in a long-running service.
