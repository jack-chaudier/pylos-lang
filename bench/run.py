#!/usr/bin/env python3
"""Measure end-to-end builds and standalone native programs with matched flags."""
import argparse
import json
import os
from pathlib import Path
import platform
from statistics import median
import subprocess
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
HERE = ROOT / "bench"
FLAGS = ["-std=c11", "-pthread", "-fno-strict-aliasing", "-ffp-contract=off", "-fno-math-errno", "-O3"]
CASES = {"mix": 40_000_000, "sieve": 12_000_000, "stride": 12_000_000, "pointer": 12_000_000, "orbit": 1000, "words": 8 * 1024 * 1024}


def native_cc():
    if "CC" in os.environ:
        return [os.environ["CC"]]
    if platform.system() == "Darwin" and "SDKROOT" not in os.environ:
        tools = Path("/Library/Developer/CommandLineTools")
        if (tools / "usr/bin/clang").is_file():
            os.environ.setdefault("DEVELOPER_DIR", str(tools))
        return ["xcrun", "--sdk", "macosx", "cc"]
    return ["cc"]


def timed(cmd):
    start = time.perf_counter_ns()
    output = subprocess.check_output(cmd, cwd=ROOT, timeout=90)
    return (time.perf_counter_ns() - start) / 1e6, output


def measure(name, size, args, directory):
    bins = {k: directory / (name + "-" + k) for k in ("pylos", "c")}
    baseline = "sieve" if name in ("stride", "pointer") else name
    folder = ROOT / "examples" if name == "words" else HERE
    commands = {
        "pylos": [args.compiler, "build", folder / (name + ".pylos"), "-o", bins["pylos"]],
        "c": native_cc() + FLAGS + [HERE / (baseline + ".c"), "-lm", "-o", bins["c"]],
    }
    # Exclude first-use SDK/compiler initialization and check more than one input.
    for cmd in commands.values():
        timed(cmd)
    for n in [1, 31, 127, size]:
        argument = str(n)
        if name == "words":
            argument = directory / "words.txt"
            sample = b"  blue green\tred\n\n  amber\vblack\0white light\r\n"
            data = (sample * (n // len(sample) + 1))[:n]
            argument.write_bytes(data)
        answers = [timed([exe, argument])[1] for exe in bins.values()]
        if name == "words" and int(answers[0]) != len(data.split()):
            raise SystemExit("word count disagrees with Python bytes.split")
        if answers[0] != answers[1]:
            raise SystemExit(f"{name}({n}) mismatch: {answers}")
    expected = answers[0]
    results = {k: {"build_ms": [], "run_ms": []} for k in bins}
    for i in range(args.builds):
        for lang in list(bins)[::(-1 if i % 2 else 1)]:
            ms, _ = timed(commands[lang])
            results[lang]["build_ms"].append(ms)
    for lang, exe in bins.items():
        results[lang]["bytes"] = exe.stat().st_size
        timed([exe, argument])
    for i in range(args.runs):
        for lang in list(bins)[::(-1 if i % 2 else 1)]:
            ms, output = timed([bins[lang], argument])
            if output != expected:
                raise SystemExit(f"unstable result for {name} ({lang})")
            results[lang]["run_ms"].append(ms)
    for metric in ["build_ms", "run_ms"]:
        py, c = [median(row[metric]) for row in results.values()]
        print(f"{name:6} {metric:10} Pylos {py:8.3f}   C {c:8.3f}   Pylos/C {py/c:.3f}x")
    return {"input": size, "answer": expected.decode().strip(), **results}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--compiler", type=Path, default=ROOT / "target/bootstrap/stage2")
    p.add_argument("--runs", type=int, default=11)
    p.add_argument("--builds", type=int, default=5)
    p.add_argument("--json", type=Path)
    args = p.parse_args()
    if min(args.runs, args.builds) < 1:
        p.error("runs and builds must be positive")
    args.compiler = args.compiler.resolve()
    if not args.compiler.is_file():
        p.error("build the compiler first with make")
    info = {
        "system": platform.system(), "release": platform.release(), "arch": platform.machine(),
        "cc": subprocess.check_output(native_cc() + ["--version"], text=True).splitlines()[0],
        "flags": FLAGS, "compiler": timed([args.compiler, "--version"])[1].decode().strip(),
    }
    if platform.system() == "Darwin":
        info["cpu"] = subprocess.check_output(["sysctl", "-n", "machdep.cpu.brand_string"], text=True).strip()
    print(info)
    with tempfile.TemporaryDirectory() as tmp:
        info["cases"] = {k: measure(k, n, args, Path(tmp)) for k, n in CASES.items()}
    if args.json:
        args.json.write_text(json.dumps(info, indent=2) + "\n")


if __name__ == "__main__":
    main()
