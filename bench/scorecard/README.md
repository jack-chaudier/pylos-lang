# Scorecard: Pylos, Go and Rust

Four programs, each written three times from one specification. The three versions of a program must print the same bytes, and `score.py` compares each output with `expected.sha256`. These are larger than the programs in [the benchmarks](../README.md), and each uses the standard library of its language. The Rust JSON program also uses `serde_json`.

## Results

One shared machine with 4 cores of an Intel Xeon at 2.1 GHz and Linux 6.18, with GCC 13.3, Go 1.27.5 and Rust 1.97.0. [Samples](results.json)

Run time is the shortest of 21 runs in milliseconds, with the languages taking turns. Other work on the machine can only add time, so the shortest run is the one it disturbed least. Memory is the most the program held at once. The best time in each row is bold. Times on this machine differ by several percent from one session to the next, so a lead of a few percent can change hands: in a second session of the log program Rust took 830 and Pylos 848.

| Program | Pylos | Go | Rust | Pylos MB | Go MB | Rust MB |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| [Web log statistics](logs/SPEC.md) | **891** | 1,026 | 955 | 138 | 212 | 138 |
| [Shortest paths and trees](graph/SPEC.md) | **1,131** | 1,444 | 1,197 | 32 | 54 | 33 |
| [JSON orders](json/SPEC.md) | **444** | 1,836 | 984 | 264 | 553 | 846 |
| [Primes and Mandelbrot, 4 threads](parallel/SPEC.md) | 967 | **833** | 921 | 2.0 | 2.6 | 2.5 |
| Primes and Mandelbrot, 1 thread | 2,283 | **1,956** | 1,963 | 1.7 | 2.2 | 2.3 |

Rebuild time is the median of 7 optimized builds after a one-line edit, in milliseconds. Size is the stripped program. Lines leave out blank lines, comments and tests: the Pylos programs carry 80 lines of tests and the others none.

| Program | Pylos | Go | Rust | Pylos kB | Go kB | Rust kB | Pylos lines | Go lines | Rust lines |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Web log statistics | 1,175 | 235 | 1,289 | 54 | 1,657 | 405 | 98 | 138 | 104 |
| Shortest paths and trees | 469 | 169 | 339 | 30 | 1,496 | 357 | 173 | 203 | 206 |
| JSON orders | 1,696 | 236 | 1,335 | 82 | 2,571 | 490 | 112 | 157 | 106 |
| Primes and Mandelbrot | 326 | 203 | 849 | 22 | 1,500 | 378 | 139 | 166 | 168 |

Pylos spends most of a build in the C compiler. Go caches its packages. Four programs are a sample, not a ranking.

The Pylos programs use what 1.1 added: `own` in place of `defer` and `free`, loops with an index, records that take their fields from variables of the same name, `die`, and the library without imports. Together they have 522 lines, where the Go programs have 664 and the Rust programs 584. As written for 1.0 they had 701, and those sources are in `pylos-1.0` beside each program.

## Pylos 1.0.1 and 1.1.0

The programs as written for 1.0 and built by 1.0.1, beside the programs above built by 1.1.0, timed in the same rounds. Instructions are counted with Valgrind on inputs about a tenth of the size, and are the same on every run. The last column counts the 1.0 source built by 1.1.0, so it shows the compiler and the library without the rewrite.

| Program | 1.0.1 | 1.1.0 | Time | Lines | Instructions | Same source |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Web log statistics | 844 | 891 | +5.6% | 124 → 98 | +0.6% | −0.6% |
| Shortest paths and trees | 1,252 | 1,131 | −9.6% | 216 → 173 | −23.5% | −23.5% |
| JSON orders | 427 | 444 | +4.0% | 185 → 112 | +3.9% | +0.9% |
| Primes and Mandelbrot, 4 threads | 1,028 | 967 | −5.9% | 176 → 139 | −15.8% | −7.2% |
| Primes and Mandelbrot, 1 thread | 2,587 | 2,283 | −11.7% | 176 → 139 | −15.8% | −7.2% |

The JSON program is slower because it now asks the library to sort the keys of each object, with `JsonWriter.sort_keys()`, where the 1.0 source sorted them itself in about 30 lines. For the log program the times disagree with the instructions: a second session gave +1.9%, and a third, without the output file, −1.1%.

## Measure again

```sh
python3 bench/scorecard/score.py
```

It needs `pylos` built in this checkout, `go`, `cargo` and `cc`, and a machine that does nothing else. The first run writes the inputs with `gen.py`, which takes a few seconds. `--old-pylos DIR` also times the sources in `pylos-1.0`, which are the same programs written without the syntax added after 1.0, built by the `pylos` in another folder. Results go to `results.json`, and builds to `target/scorecard` and to `bin`, `data` and `rust/target` beside each program, which Git ignores.
