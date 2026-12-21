#!/usr/bin/env python3
"""Compare safe Pylos with safe Rust on equal inputs. Outputs must match."""
import argparse
import json
from pathlib import Path
import random
from statistics import median
import subprocess
import tempfile
import time

HERE = Path(__file__).resolve().parent
CASES = {"mix": 40_000_000, "sieve": 12_000_000, "orbit": 1000, "sort": 2_000_000, "print": 3_000_000, "wordfreq": 1_500_000,
         "nbody": 1_000_000, "matrix": 500, "tree": 300_000}


def timed(cmd):
    start = time.perf_counter_ns()
    output = subprocess.check_output(cmd, timeout=90)
    return (time.perf_counter_ns() - start) / 1e6, output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compiler", type=Path, default=HERE.parent / "target/bootstrap/stage2")
    parser.add_argument("--runs", type=int, default=15)
    parser.add_argument("--json", type=Path)
    args = parser.parse_args()
    report = {"rustc": subprocess.check_output(["rustc", "--version"], text=True).strip(), "cases": {}}
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        for name, size in CASES.items():
            argument = str(size)
            if name == "wordfreq":
                rng = random.Random(7)
                vocabulary = ["".join(rng.choices("abcdefghij", k=rng.randint(2, 9))) for _ in range(50_000)]
                argument = tmp / "words.txt"
                argument.write_text(" ".join(rng.choices(vocabulary, k=size)))
            exes = {"pylos": tmp / f"{name}-pylos", "rust": tmp / f"{name}-rust"}
            builds = {
                "pylos": [args.compiler, "build", HERE / f"{name}.pylos", "-o", exes["pylos"]],
                "rust": ["rustc", "--edition=2024", "-Copt-level=3", "-Ccodegen-units=1", HERE / f"rust/{name}.rs", "-o", exes["rust"]],
            }
            times = {lang: {"build_ms": [timed(cmd)[0] for _ in range(3)], "run_ms": []} for lang, cmd in builds.items()}
            expected = timed([exes["rust"], argument])[1]
            for i in range(args.runs):
                for lang in list(exes)[::-1 if i % 2 else 1]:
                    ms, output = timed([exes[lang], argument])
                    if output != expected:
                        raise SystemExit(f"{name}: {lang} printed a different answer")
                    times[lang]["run_ms"].append(ms)
            report["cases"][name] = times
            pylos, rust = (median(times[lang]["run_ms"]) for lang in ("pylos", "rust"))
            build = [median(times[lang]["build_ms"]) for lang in ("pylos", "rust")]
            print(f"{name:9} run  Pylos {pylos:7.1f}  Rust {rust:7.1f}  {pylos / rust:5.2f}x    build  Pylos {build[0]:6.0f}  Rust {build[1]:6.0f}")
    if args.json:
        args.json.write_text(json.dumps(report, indent=2) + "\n")


if __name__ == "__main__":
    main()
