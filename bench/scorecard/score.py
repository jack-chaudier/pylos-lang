#!/usr/bin/env python3
"""Time the same four programs in Pylos, Go and Rust.

Usage: score.py [--runs N] [--builds N] [--out FILE] [--pylos DIR] [--old-pylos DIR] [workload ...]

Run it on a machine that is doing nothing else. It needs pylos, go, cargo and cc.
Each workload has a SPEC.md that all three programs follow, a build.sh with one
line per language, the arguments in run.txt and the SHA-256 of the output that
every program must print.
"""
import argparse
import hashlib
import json
import os
import shutil
import statistics
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(ROOT))
WORK = os.path.join(REPO, "target", "scorecard")
LANGS = ["pylos", "go", "rust"]
ENV = dict(os.environ)
ENV["PATH"] = REPO + ":" + ENV["PATH"]
ENV["PYLOS_CACHE"] = os.path.join(WORK, "cache")
# With --old-pylos, the source in pylos-1.0 is also built by an earlier compiler
# and timed in the same rounds, under the name pylos-old.
OLD_ENV = None


def build_lines(wdir):
    """Map each language to its line of build.sh."""
    lines = {}
    with open(os.path.join(wdir, "build.sh")) as f:
        for line in f:
            s = line.strip()
            if not s or s.startswith("#") or s.startswith("set ") or s.startswith("mkdir") or s.startswith("cd "):
                continue
            if "pylos build" in s:
                lines["pylos"] = s
            elif "cargo" in s or "rustc" in s:
                lines["rust"] = s
            elif "go build" in s:
                lines["go"] = s
    if "pylos-old" in LANGS and "pylos" in lines:
        lines["pylos-old"] = lines["pylos"].replace("pylos/main.pylos -o bin/pylos", "pylos-1.0/main.pylos -o bin/pylos-old")
    return lines


def timed(cmd, cwd, env=None):
    t = time.perf_counter()
    p = subprocess.run(cmd, shell=True, cwd=cwd, env=env or ENV, capture_output=True, text=True)
    return time.perf_counter() - t, p


def sources(wdir, lang):
    out = []
    ext = {"pylos": ".pylos", "pylos-old": ".pylos", "go": ".go", "rust": ".rs"}[lang]
    folder = "pylos-1.0" if lang == "pylos-old" else lang
    for base, dirs, files in os.walk(os.path.join(wdir, folder)):
        dirs[:] = [d for d in dirs if d not in ("target", "vendor")]
        for name in files:
            if name.endswith(ext):
                out.append(os.path.join(base, name))
    return sorted(out)


def loc(paths):
    """Lines of code: not blank, not a comment and not a test.

    Tests are a top-level `test` block in Pylos, a `_test.go` file in Go and
    whatever follows `#[cfg(test)]` up to the brace that closes it in Rust."""
    total = 0
    for path in paths:
        if path.endswith("_test.go"):
            continue
        test = False
        with open(path, encoding="utf-8") as f:
            for line in f:
                s = line.strip()
                if line.startswith(('test "', "#[cfg(test)]")):
                    test = True
                if not test and s and not s.startswith("//") and not s.startswith("#"):
                    total += 1
                if test and line.startswith("}"):
                    test = False
    return total


WRAP = os.path.join(WORK, "rsswrap")


def prepare(wdir):
    """Build the launcher and write the input of a workload if it is missing."""
    os.makedirs(WORK, exist_ok=True)
    if not os.path.exists(WRAP):
        subprocess.run(["cc", "-O2", "-o", WRAP, os.path.join(ROOT, "rsswrap.c")], check=True)
    gen = os.path.join(wdir, "gen.py")
    if os.path.exists(gen) and not os.path.isdir(os.path.join(wdir, "data")):
        os.makedirs(os.path.join(wdir, "data"))
        subprocess.run([sys.executable, gen], cwd=wdir, check=True)


def run_once(wdir, lang, args, out_path):
    """Wall seconds, peak kB, CPU seconds and exit status of one run.

    A small launcher starts the program: a child of this Python process would
    report Python's own peak memory as its floor."""
    report = out_path + ".usage"
    subprocess.run([WRAP, report, out_path, os.path.join("bin", lang)] + args.split(), cwd=wdir, env=ENV, check=True)
    with open(report) as f:
        wall, cpu, rss, code = f.read().split()
    return float(wall), int(rss), float(cpu), int(code)


def sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def measure(wdir, runs, run_file):
    name = os.path.basename(wdir)
    with open(os.path.join(wdir, run_file)) as f:
        args = f.read().strip()
    expected = None
    exp_path = os.path.join(wdir, "expected.sha256")
    if run_file == "run.txt" and os.path.exists(exp_path):
        with open(exp_path) as f:
            expected = f.read().split()[0]
    result = {"args": args, "langs": {}}
    out_path = os.path.join(wdir, "bin", "out.tmp")
    # Warm the file cache, then interleave languages so drift hits all alike.
    samples = {lang: [] for lang in LANGS}
    rss = {lang: 0 for lang in LANGS}
    cpu = {lang: [] for lang in LANGS}
    digests = {}
    for lang in LANGS:
        _, _, _, code = run_once(wdir, lang, args, out_path)
        digests[lang] = sha(out_path) if code == 0 else "exit %d" % code
    for _ in range(runs):
        for lang in LANGS:
            elapsed, maxrss, cputime, code = run_once(wdir, lang, args, out_path)
            samples[lang].append(elapsed)
            cpu[lang].append(cputime)
            rss[lang] = max(rss[lang], maxrss)
    for lang in LANGS:
        s = sorted(samples[lang])
        result["langs"][lang] = {
            "median_ms": round(statistics.median(s) * 1000, 1),
            "min_ms": round(s[0] * 1000, 1),
            "max_ms": round(s[-1] * 1000, 1),
            "cpu_ms": round(statistics.median(cpu[lang]) * 1000, 1),
            "peak_rss_mb": round(rss[lang] / 1024, 1),
            "output": digests[lang],
            "matches_expected": expected is None or digests[lang] == expected,
        }
    result["outputs_agree"] = len(set(digests.values())) == 1
    return result


def build(wdir, builds):
    lines = build_lines(wdir)
    info = {}
    for lang in LANGS:
        if lang not in lines:
            info[lang] = {"error": "no build line"}
            continue
        cold = []
        warm = []
        err = None
        env = OLD_ENV if lang == "pylos-old" else ENV
        srcs = sources(wdir, lang)
        main = ([s for s in srcs if os.path.basename(s).startswith("main.")] or srcs)[0]
        with open(main, "rb") as f:
            original = f.read()
        for i in range(builds):
            # Cold: no objects from an earlier build of this program. Rust
            # rebuilds its crates; Go and Pylos keep only what ships with the
            # toolchain, so an edit that changes the content makes them start over.
            for path in ("bin/" + lang, "rust/target" if lang == "rust" else None):
                if path:
                    full = os.path.join(wdir, path)
                    if os.path.isdir(full):
                        shutil.rmtree(full)
                    elif os.path.exists(full):
                        os.remove(full)
            os.makedirs(os.path.join(wdir, "bin"), exist_ok=True)
            for kind in (cold, warm):
                # The edit-compile loop: a one-line change, then build.
                with open(main, "wb") as f:
                    f.write(original + b"\n// edit %d\n" % time.time_ns())
                t, p = timed(lines[lang], wdir, env)
                with open(main, "wb") as f:
                    f.write(original)
                if p.returncode != 0:
                    err = (p.stderr or p.stdout)[-600:]
                    break
                kind.append(t)
            if err:
                break
        if err:
            info[lang] = {"error": err}
            continue
        # Leave a clean final build in place.
        _, p = timed(lines[lang], wdir, env)
        if p.returncode != 0 or not os.path.exists(os.path.join(wdir, "bin", lang)):
            info[lang] = {"error": "final build failed: " + (p.stderr or p.stdout)[-600:]}
            continue
        binary = os.path.join(wdir, "bin", lang)
        stripped = binary + ".stripped"
        shutil.copy(binary, stripped)
        subprocess.run(["strip", stripped], capture_output=True)
        info[lang] = {
            "cold_build_ms": round(statistics.median(cold) * 1000),
            "rebuild_ms": round(statistics.median(warm) * 1000),
            "binary_kb": round(os.path.getsize(binary) / 1024),
            "stripped_kb": round(os.path.getsize(stripped) / 1024),
            "loc": loc(sources(wdir, lang)),
        }
        os.remove(stripped)
    return info


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--runs", type=int, default=15)
    ap.add_argument("--builds", type=int, default=3)
    ap.add_argument("--out", default=os.path.join(ROOT, "results.json"))
    ap.add_argument("--pylos", help="directory that holds the pylos binary to use")
    ap.add_argument("--old-pylos", help="directory that holds an earlier pylos binary, timed beside the current one")
    ap.add_argument("workloads", nargs="*")
    a = ap.parse_args()
    if a.pylos:
        ENV["PATH"] = os.path.abspath(a.pylos) + ":" + ENV["PATH"]
    if a.old_pylos:
        global OLD_ENV
        OLD_ENV = dict(ENV)
        OLD_ENV["PATH"] = os.path.abspath(a.old_pylos) + ":" + ENV["PATH"]
        OLD_ENV["PYLOS_CACHE"] = ENV["PYLOS_CACHE"] + "-old"
        LANGS.append("pylos-old")
    names = a.workloads or sorted(d for d in os.listdir(ROOT) if os.path.isfile(os.path.join(ROOT, d, "build.sh")))
    results = {}
    for name in names:
        wdir = os.path.join(ROOT, name)
        print("==", name, file=sys.stderr, flush=True)
        prepare(wdir)
        entry = {"build": build(wdir, a.builds)}
        if any("error" in v for v in entry["build"].values()):
            print("   build failed:", entry["build"], file=sys.stderr)
            results[name] = entry
            continue
        entry["run"] = measure(wdir, a.runs, "run.txt")
        if os.path.exists(os.path.join(wdir, "run-single.txt")):
            entry["run_single"] = measure(wdir, a.runs, "run-single.txt")
        results[name] = entry
        for lang in LANGS:
            r = entry["run"]["langs"][lang]
            b = entry["build"][lang]
            print("   %-9s %8.1f ms  rss %7.1f MB  cold build %6d ms  rebuild %6d ms  %5d kB  %4d loc  %s" % (
                lang, r["median_ms"], r["peak_rss_mb"], b["cold_build_ms"], b["rebuild_ms"], b["stripped_kb"], b["loc"],
                "ok" if r["matches_expected"] else "OUTPUT DIFFERS"), file=sys.stderr, flush=True)
    meta = {
        "machine": subprocess.run("uname -srm; nproc; grep -m1 'model name' /proc/cpuinfo", shell=True, capture_output=True, text=True).stdout.strip(),
        "cc": subprocess.run("cc --version | head -1", shell=True, capture_output=True, text=True).stdout.strip(),
        "go": subprocess.run("go version", shell=True, capture_output=True, text=True).stdout.strip(),
        "rustc": subprocess.run("rustc --version", shell=True, capture_output=True, text=True).stdout.strip(),
        "pylos": subprocess.run("pylos --version; readlink -f $(command -v pylos)", shell=True, capture_output=True, text=True, env=ENV).stdout.strip(),
        "pylos_old": subprocess.run("pylos --version; readlink -f $(command -v pylos)", shell=True, capture_output=True, text=True, env=OLD_ENV).stdout.strip() if OLD_ENV else None,
        "runs": a.runs,
        "builds": a.builds,
    }
    with open(a.out, "w") as f:
        json.dump({"meta": meta, "workloads": results}, f, indent=1)
    print("wrote", a.out, file=sys.stderr)


if __name__ == "__main__":
    main()
