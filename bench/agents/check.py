#!/usr/bin/env python3
"""Replay the functional checks for the two agent-written Pylos scripts."""
from itertools import product
import json
from pathlib import Path
import random
import subprocess
import tempfile

HERE = Path(__file__).resolve().parent
COMPILER = HERE.parents[1] / "target/bootstrap/stage2"


def text_cases(rng):
    samples = [
        b"", b"\n", b"plain", b"w\n", b"\r\n\r\n", b"\t\n x  \r\n ", b"\0\n",
        "π\n 😀\r\n".encode(), b"word\n\n\ntrail", b"\n".join([b"x"*8500, b" ", b"x"*17000]),
    ]
    samples += [bytes(rng.choices(b"\t\r\n\v \fabc", k=rng.randrange(150))) for _ in range(90)]
    for raw in samples:
        count = sum(bool(line.strip()) for line in raw.split(b"\n"))
        yield [], raw, f"{count}\n".encode()


def run_cases(rng):
    samples = [[], [1], [-(2**63), 0, 2**63-1], [2**63-1, -(2**63)],
               [7, 6, 5, 4, 4, 4], [1, 2, 3, 0, 1, 2], [9, -1, 0, 9, 9, 10, 11]]
    samples += list(product(range(-1, 2), repeat=4))
    samples += [[rng.randint(-200, 200) for _ in range(rng.randrange(1, 50))] for _ in range(12)]
    for values in samples:
        best, first = 0, -1
        for start in range(len(values)):
            end = start + 1
            while end < len(values) and values[end] > values[end - 1]:
                end += 1
            if end - start > best:
                best, first = end - start, start
        yield list(map(str, values)), b"", f"{best} {first}\n".encode()


def main():
    rng = random.Random(420)
    with tempfile.TemporaryDirectory() as tmp:
        for name, cases in [("lines", text_cases(rng)), ("runs", run_cases(rng))]:
            script = HERE / f"{name}.pylos"
            report = json.loads(subprocess.check_output([COMPILER, "check", "--json", script]))
            if report != {"ok": True, "diagnostics": []}:
                raise SystemExit(report)
            exe = Path(tmp) / name
            subprocess.run([COMPILER, "build", script, "-o", exe], check=True)
            count = 0
            for count, (args, stdin, expected) in enumerate(cases, 1):
                actual = subprocess.check_output([exe, *args], input=stdin, timeout=2)
                if actual != expected:
                    raise SystemExit(f"{name} case {count}: expected {expected!r}, got {actual!r}")
            print(f"{name}: {count} cases passed")


if __name__ == "__main__":
    main()
