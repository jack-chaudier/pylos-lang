#!/usr/bin/env python3
"""Compare what an ordinary run and --checked say about the programs in tests/memory.

usage: tests/memory.py [PYLOS] [--jobs N] [--write] [NAME...]

Each program makes one mistake with memory, and NAME_ok.pylos is the same without it. An
ordinary run, --leaks and the tests must end the same way with --checked: the same status,
output and report, except for the lines `called from`, which an optimized program does not
have. No corrected program may be reported. Programs that check refuses are counted apart,
because they say nothing about --checked. The examples and benchmarks must also build with
--checked, so that C code which does not compile in that mode cannot hide.

--write keeps the results in tests/memory/table.tsv. This takes a few minutes, so `make
check` does not run it. Run it after a change of the checks or the heap.
"""
import argparse
import concurrent.futures
import os
import pathlib
import re
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parent.parent
PROGRAMS = ROOT / "tests/memory"
MODES = {"run": ["run"], "leaks": ["run", "--leaks"], "test": ["test"]}
# Two threads that race end differently each time. Memory of a stack is never checked, so
# what is left there after a function returned depends on the optimizer. enum_field_ptr
# follows a wrong pointer and stops at the same line, but in C code only without optimization.
# free_stack hands a local array to the C library's free, which stops at the same line either
# by itself or with a fault, as the bytes that the optimizer left in front of the array decide.
UNCERTAIN = {
    "race_counter": "race", "race_list_push": "race", "race_no_wait": "race",
    "stack_list_store": "stack", "stack_slice_return": "stack", "stack_slice_via_var": "stack",
    "stack_spawn": "stack", "stack_struct_ptr": "stack", "stack_struct_slice": "stack",
    "enum_field_ptr": "enum", "free_stack": "stack",
}


def run(pylos, cache, *args, cwd=PROGRAMS):
    try:
        result = subprocess.run([pylos, *args], cwd=cwd, stdin=subprocess.DEVNULL, capture_output=True,
                                timeout=300, env={**os.environ, "PYLOS_CACHE": cache})
    except subprocess.TimeoutExpired:
        return None, "", "ran too long"
    text = [part.decode("utf-8", "replace") for part in (result.stdout, result.stderr)]
    text = [re.sub(r"\n *called from [^\n]*", "", part) for part in text]
    # An address differs from run to run.
    return result.returncode, *(re.sub(r"0x[0-9a-f]{6,}", "0x...", part) for part in text)


def first_line(result):
    status, out, err = result
    found = re.search(r"^.*\.pylos:\d+: .*$", out + "\n" + err, re.M)
    return found[0].strip() if found else ("" if status == 0 else f"status {status}")


def compare(pylos, cache, name):
    refused = run(pylos, cache, "check", name + ".pylos")
    if refused[0] != 0:
        return name, "refused", first_line(refused), []
    differences, said = [], ""
    for mode, args in MODES.items():
        plain = run(pylos, cache, *args, name + ".pylos")
        checked = run(pylos, cache, args[0], "--checked", *args[1:], name + ".pylos")
        said = said or first_line(plain)
        if plain != checked:
            differences.append((mode, plain, checked))
        if name.endswith("_ok") and (plain[0] != 0 or checked[0] != 0):
            differences.append((mode + " reports a correct program", plain, checked))
    return name, "differs" if differences else "same", said, differences


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("pylos", nargs="?", default=str(ROOT / "pylos"))
    parser.add_argument("names", nargs="*")
    parser.add_argument("--jobs", type=int, default=2)
    parser.add_argument("--write", action="store_true")
    options = parser.parse_args()
    pylos = os.path.abspath(options.pylos)
    names = options.names or sorted(path.stem for path in PROGRAMS.glob("*.pylos"))
    broken = 0
    with tempfile.TemporaryDirectory() as cache, concurrent.futures.ThreadPoolExecutor(options.jobs) as pool:
        results = list(pool.map(lambda name: compare(pylos, cache, name), names))
        if not options.names:
            others = [*ROOT.glob("examples/*.pylos"), *ROOT.glob("bench/*.pylos"), *ROOT.glob("bench/scorecard/*/pylos/main.pylos")]
            built = pool.map(lambda path: (path, run(pylos, cache, "build", "--checked", str(path), "-o", f"{cache}/{'-'.join(path.parts[-3:])}.out")), others)
            for path, result in built:
                if result[0] != 0:
                    broken += 1
                    print(f"{path} does not build with --checked\n{result[2]}")
            print(f"{len(others)} other programs, {broken} do not build with --checked")
    for name, state, said, differences in results:
        for mode, plain, checked in differences:
            known = UNCERTAIN.get(name)
            broken += not known
            print(f"{name} {mode} differs{f' ({known})' if known else ''}\n    ordinary  {plain}\n    --checked {checked}")
    count = {state: sum(result[1] == state for result in results) for state in ("same", "differs", "refused")}
    reports = sum(state != "refused" and said != "" for _, state, said, _ in results)
    print(f"{len(results)} programs: {count['refused']} refused by check, {count['same']} the same in every mode, "
          f"{count['differs']} differ. {reports} are reported by an ordinary run")
    if options.write:
        rows = ["program\twith --checked\tthe ordinary report, or the error of check"]
        rows += [f"{name}\t{state}{' (' + UNCERTAIN[name] + ')' if state == 'differs' and name in UNCERTAIN else ''}\t{said}"
                 for name, state, said, _ in results]
        (PROGRAMS / "table.tsv").write_text("\n".join(rows) + "\n")
    sys.exit(broken != 0)


if __name__ == "__main__":
    main()
