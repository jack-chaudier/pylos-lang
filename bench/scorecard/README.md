# Scorecard: Pylos, Go and Rust

Four programs, each written three times from one specification. The three versions of a program must print the same bytes, and `score.py` compares each output with `expected.sha256`. These are larger than the programs in [the benchmarks](../README.md), and each uses the standard library of its language. The Rust JSON program also uses `serde_json`.

## Results

One shared machine with 4 cores of an Intel Xeon at 2.1 GHz and Linux 6.18, with GCC 13.3, Go 1.27.5 and Rust 1.97.0. [Samples](results.json)

Run time is the shortest of 21 runs in milliseconds, with the languages taking turns. Other work on the machine can only add time, so the shortest run is the one it disturbed least. Memory is the most the program held at once. The best time in each row is bold.

| Program | Pylos | Go | Rust | Pylos MB | Go MB | Rust MB |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| [Web log statistics](logs/SPEC.md) | **813** | 961 | 883 | 138 | 212 | 138 |
| [Shortest paths and trees](graph/SPEC.md) | **1,286** | 1,588 | 1,332 | 32 | 55 | 33 |
| [JSON orders](json/SPEC.md) | **356** | 1,711 | 790 | 264 | 555 | 847 |
| [Primes and Mandelbrot, 4 threads](parallel/SPEC.md) | 970 | 923 | **912** | 2.0 | 2.5 | 2.5 |
| Primes and Mandelbrot, 1 thread | 2,526 | 2,363 | **2,297** | 1.8 | 2.4 | 2.4 |

Rebuild time is the median of 7 optimized builds after a one-line edit, in milliseconds. Size is the stripped program. Lines leave out blank lines, comments and tests: the Pylos programs carry 88 lines of tests and the others none.

| Program | Pylos | Go | Rust | Pylos kB | Go kB | Rust kB | Pylos lines | Go lines | Rust lines |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Web log statistics | 1,141 | 221 | 1,134 | 54 | 1,657 | 405 | 124 | 138 | 104 |
| Shortest paths and trees | 534 | 199 | 418 | 30 | 1,496 | 357 | 216 | 203 | 206 |
| JSON orders | 1,755 | 256 | 1,506 | 78 | 2,571 | 490 | 185 | 157 | 106 |
| Primes and Mandelbrot | 396 | 206 | 783 | 22 | 1,500 | 378 | 176 | 166 | 168 |

Pylos spends most of a build in the C compiler. Go caches its packages. Four programs are a sample, not a ranking.

## Pylos 1.0.1 and now

The same Pylos sources built by 1.0.1 and by this commit, timed in the same rounds. A difference in time under 2% is noise on this machine. Instructions are counted with Valgrind on inputs about a tenth of the size, and are the same on every run.

| Program | 1.0.1 | Now | Time | Instructions |
| --- | ---: | ---: | ---: | ---: |
| Web log statistics | 824 | 813 | −1.3% | −0.4% |
| Shortest paths and trees | 1,330 | 1,286 | −3.3% | −23.5% |
| JSON orders | 369 | 356 | −3.7% | −2.2% |
| Primes and Mandelbrot, 4 threads | 1,021 | 970 | −4.9% | −7.2% |
| Primes and Mandelbrot, 1 thread | 2,548 | 2,526 | −0.9% | −7.2% |

## Measure again

```sh
python3 bench/scorecard/score.py
```

It needs `pylos` built in this checkout, `go`, `cargo` and `cc`, and a machine that does nothing else. The first run writes the inputs with `gen.py`, which takes a few seconds. `--old-pylos DIR` also times the sources in `pylos-1.0`, which are the same programs written without the syntax added after 1.0, built by the `pylos` in another folder. Results go to `results.json`, and builds to `target/scorecard` and to `bin`, `data` and `rust/target` beside each program, which Git ignores.
