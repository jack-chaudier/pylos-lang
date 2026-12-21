#!/usr/bin/env python3
"""Alternate two Pylos drivers on the same source files. Standard library only."""
import argparse
import json
import os
import platform
from pathlib import Path
from statistics import median
import subprocess
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]


def invoke(*args):
    start = time.perf_counter_ns()
    result = subprocess.check_output(args, timeout=90)
    return (time.perf_counter_ns() - start) / 1e6, result


def fixtures():
    yield "hello", (ROOT / "examples/hello.pylos").read_text(), []
    # 0.1.0 requires a return after panic in a value-returning function.
    # These failure paths are outside the valid-input measurement.
    # Keep the original, self-contained measurement fixture pinned in Git.
    scanner = subprocess.check_output(
        ["git", "show", "e42ccc41690951a6eb2b64c543d9cfb296085563:bootstrap/lexer.pylos"],
        cwd=ROOT, text=True,
    )
    scanner = scanner.replace('    panic("unterminated block comment")', '    return len(s)')
    scanner = scanner.replace('    panic("unterminated literal")', '    return len(s)')
    yield "scanner", scanner, ["scanner.pylos"]
    functions = [
        f"fn example{i}(x int) -> int {{ let y = x * 3 + {i}; return y - x }}"
        for i in range(1000)
    ]
    yield "functions", "\n".join(functions + ["println(example999(7))"]), []
    chain = ["const c0 = 1"] + [f"const c{i} = c{i - 1} + 1" for i in range(1, 2000)]
    for name, order in [("ordered", chain), ("reversed", list(reversed(chain)))]:
        yield name, "\n".join(order + ["println(c1999)"]), []


def measure(drivers, name, source, args, runs):
    path = Path(name + ".pylos")
    path.write_text(source)
    results = {key: {"check_ms": [], "emit_ms": []} for key in drivers}
    outputs = []
    for key, driver in drivers.items():
        exe = Path(key).resolve()
        invoke(driver, "build", path, "-o", exe)
        outputs.append(invoke(exe, *args)[1])
        invoke(driver, "check", path)
        results[key]["c_bytes"] = len(invoke(driver, "emit-c", path)[1])
    if not outputs[0] or outputs[0] != outputs[1]:
        raise SystemExit(f"native output disagreement for {name}")
    for i in range(runs):
        for cmd, metric in [("check", "check_ms"), ("emit-c", "emit_ms")]:
            for key in list(drivers)[::(-1 if i % 2 else 1)]:
                ms, _ = invoke(drivers[key], cmd, path)
                results[key][metric].append(ms)
    for metric in ["check_ms", "emit_ms", "c_bytes"]:
        values = [result[metric] for result in results.values()]
        old, new = [median(v) if isinstance(v, list) else v for v in values]
        print(f"{name:10} {metric:10} {old:10.3f} -> {new:10.3f}  {new/old:.3f}x")
    return {"source_bytes": path.stat().st_size, **results}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--compiler", type=Path, default=ROOT / "target/bootstrap/stage2")
    parser.add_argument("--runs", type=int, default=15)
    parser.add_argument("--json", type=Path)
    args = parser.parse_args()
    if args.runs < 1:
        parser.error("runs must be positive")
    drivers = {"baseline": args.baseline.resolve(), "candidate": args.compiler.resolve()}
    info = {"system": platform.system(), "release": platform.release(), "arch": platform.machine(),
            "versions": {k: invoke(v, "--version")[1].decode().strip() for k, v in drivers.items()}}
    # Use short, stable relative file names in emitted C and diagnostics.
    cwd = Path.cwd()
    with tempfile.TemporaryDirectory() as temp:
        os.chdir(temp)
        try:
            info["cases"] = {name: measure(drivers, name, source, argv, args.runs)
                             for name, source, argv in fixtures()}
        finally:
            os.chdir(cwd)
    if args.json:
        args.json.write_text(json.dumps(info, indent=2) + "\n")


if __name__ == "__main__":
    main()
