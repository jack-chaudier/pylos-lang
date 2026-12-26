"""Black-box language, diagnostic, and native driver tests. No Python packages required."""
import concurrent.futures
import itertools
import json
import math
import multiprocessing
import os
from pathlib import Path
from random import Random
import platform
import re
import resource
import select
import shutil
import signal
import struct
import subprocess
import sys
import tempfile
import time
import unittest

import hints

ROOT = Path(__file__).resolve().parents[1]
PYLOS = Path(sys.argv.pop(1)).resolve() if len(sys.argv) > 1 else ROOT / "pylos"
# These tests end several hundred programs by a signal on purpose. A system can hand every
# such end to a program of its own, with a core_pattern that begins with "|" as on Ubuntu,
# and then starts that program each time, whatever the limit for core files is. Only the
# limit 1 is different: with it the kernel makes no core at all. Without it these tests took
# 439 seconds in place of 148 on Ubuntu 24.04, where a second program reads every core.
# A test that `pylos test` runs sets a limit of its own and is still handed over.
if sys.platform == "linux":
    most = resource.getrlimit(resource.RLIMIT_CORE)[1]
    if most == resource.RLIM_INFINITY or most >= 1:
        resource.setrlimit(resource.RLIMIT_CORE, (1, most))


class Commands(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.source = self.root / "main.pylos"
        self.cache = self.root / "a/b/cache/programs"

    def started(self, *command, seconds=45):
        """Run a program that was built. One that does not end fails here, with what it was doing."""
        run, doing = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE), ""
        try:
            out, err = run.communicate(timeout=seconds)
        except subprocess.TimeoutExpired:
            doing = subprocess.run(["ps", "-o", "stat=,time=", "-p", str(run.pid)], capture_output=True, text=True).stdout.strip()
            run.kill()
            out, err = run.communicate()
        if doing:
            self.fail(f"{[str(part) for part in command]} still ran after {seconds} s, with state and processor time {doing}. It had written {out[-200:]!r} and {err[-400:]!r}")
        return subprocess.CompletedProcess(command, run.returncode, out, err)

    def invoke(self, *args, data=b"", status=0, exe=PYLOS, timeout=45, **env):
        result = subprocess.run([exe, *args], input=data, cwd=self.root, capture_output=True,
                                env={**os.environ, "PYLOS_CACHE": str(self.cache.parent), **env}, timeout=timeout)
        allowed = status if isinstance(status, dict) else [status]
        self.assertIn(result.returncode, allowed, (args, result.stdout, result.stderr))
        return result

    def script(self, code, expected, *args):
        self.source.write_text(code)
        for mode in ("--debug", "--release"):
            self.assertEqual(self.invoke("run", mode, "main.pylos", *args).stdout, expected)

    def check(self, code, error=None):
        self.source.write_text(code)
        result = self.invoke("check", "--json", "main.pylos", status=int(error is not None),
                             CC="pylos-does-not-need-a-c-compiler-for-check")
        self.assertEqual(result.stderr, b"")
        report = json.loads(result.stdout)
        if error is None:
            self.assertEqual((report["ok"], report["diagnostics"], list(report)), (True, [], ["ok", "diagnostics", "warnings"]))
            return
        self.assertFalse(report["ok"])
        diagnostic, = report["diagnostics"]
        self.assertIn(error, diagnostic["message"])
        return diagnostic


class Compiler(Commands):
    def test_layout_height_is_independent_of_declaration_order(self):
        for count in (129, 130):
            rows = [f"struct R{i} {{ field R{i + 1} }}" for i in range(count - 1)]
            rows.append(f"struct R{count - 1} {{ field int }}")
            for order in (rows, rows[::-1]):
                self.check("\n".join(order), "nested value type" if count > 129 else None)
        self.check("struct List { next *List, children []List }")
        self.check("fn f() -> void {}\nf()")
        self.check("fn f() -> *void {}", "expected a value type")
        self.check("let x [0]Missing = 1", "array length")
        self.check("let x [2147483648][3]void = 1", "array length")

    def test_check_build_and_test_agree_on_rejections(self):
        cases = [
            ("let x = 1\nx += 2", "mutable place"),
            ("var x u8 = 256", "out of range"),
            ("let x = false + true", "operator"),
            ("fn f() -> int { if true { return 1 } }", "every path"),
            ("fn f(x int) {}\nf(true)", "expected int"),
            ("fn f() -> int { return }", "expected a return value"),
            ("struct Bad { next Bad }", "recursive"),
            ("struct Bad { a [2]Bad }", "recursive"),
            ("struct Pair { x int }\nlet p = Pair {}", "missing field 'x' for Pair. Write x: and its value, or end with .. to make every field that is not named zero"),
            ("let x = match true { true => 2 }", "non-exhaustive"),
            ("enum D { A, B }\nlet v = match D.A { D.A => 1, D.A => 2, _ => 0 }", "duplicate match"),
            ("const a = b + b\nconst b = a", "cyclic"),
            ("const x = time()", "constant expression"),
            ("let a = [1,2]\nlet s = a[..]", "Declare it with var"),
            ("break", "outside a loop"),
            ("fn main() {}\nprintln(1)", "top-level"),
            ("let t = spawn println(1)", "named function"),
            ("let p = null", "pointer type"),
            ("var arr = [1,2]\narr[true] = 1", "expected int"),
            ("println(sizeof([1073741824][134217728]int))", "too large"),
            ("println(sizeof([2147483647][2147483647]int))", "too large"),
            ("struct T { a [2147483647]int }\nprintln(sizeof([2147483647]T))", "too large"),
            ('var a = [1 as byte]\nfree(match true { true => "lit", false => text(a[..]) })', "borrowed"),
            ("fn f(b bool) -> *int { var n = 1; return match b { true => &n, false => null } }", "local storage"),
            ("let a i8 = 0\nlet b i16 = 1\nprintln(a + b)", "cannot mix i8 and i16"),
            ("let a byte = 3\nprintln(-1 < a)", "out of range"),
            ("let a i32 = 0\nlet xs = [2147483648, a]", "out of range"),
            ("struct S { a int }\nconst p *S = null\nconst bad = p.a", "dereference"),
            ("println(match -1 { -1 => 1, -1 => 2, _ => 3 })", "duplicate match"),
            ('test "invalid" { let x int = true }', "expected int"),
            ("fn leak() -> *int { var x = 2; return &x }", "local storage"),
            ("fn leak() -> []int { var x = [2]; let v = x[..]; return v }", "local storage"),
            ("fn leak() -> str { var x [1]byte = [2]; return text(x[..]) }", "local storage"),
            ('let s = "literal"\ndefer free(s)', "borrowed"),
            ("free(arg(0))", "borrowed"),
            ("let a = alloc(byte, 2)\nlet s = a[1..]\nfree(s)", "borrowed"),
            ("var a = 0\nfree(&a)", "borrowed"),
            ('panic("stop")\nprintln(2)', "unreachable"),
        ]
        for code, reason in cases:
            with self.subTest(code=code):
                err = self.check(code, reason)
                self.assertEqual(err["file"], "main.pylos")
                self.assertGreaterEqual(err["line"], 1)
                for command in ("build", "test", "emit-c"):
                    failed = self.invoke(command, "main.pylos", status=1, CC="must-not-run")
                    self.assertIn(err["message"], failed.stderr.decode())
                    self.assertIn(b"^", failed.stderr)
                    self.assertEqual(failed.stdout, b"")

    def test_dynamic_patterns_do_not_prove_coverage(self):
        pattern = "match true { true => true, false => false }"
        for expr in (pattern, "[true, true][1]"):
            self.check("let v = match false { true => 1, " + expr + " => 2 }", "non-exhaustive")
            self.check("let v = match false { " + expr + " => 0, true => 1, false => 2 }")
        self.check("enum E { A, B }\nlet v = match E.B { E.A => 1, [E.A][0] => 2 }", "non-exhaustive")

    def test_diagnostics_on_bytes_paths_and_depth(self):
        for raw in (b"\xe2\x82", b"// \xff\n", b'println("\xff")'):
            result = self.invoke("check", "--json", "-", data=raw, status=1)
            self.assertIn("UTF-8", json.loads(result.stdout)["diagnostics"][0]["message"])
        for expr in ("!" * 1000, "f(" * 1000, "if true {" * 1000, "x" + ".x" * 1000):
            self.check(expr, "deep")
        self.check("fn many(x [1000]int) {}\nmany([" + "1," * 1000 + "])")
        file = self.root / 'a"b.pylos'
        file.write_text('println("🌊", bad)')
        failed = self.invoke("check", file.name, "--json", status=1)
        err = json.loads(failed.stdout)["diagnostics"][0]
        self.assertEqual((err["file"], err["line"], err["column"]), (file.name, 1, 14))
        self.assertEqual(self.check('let x = "π"\r\n\tlet y = )', "expression")["column"], 10)

    def test_import_graph_and_tests(self):
        lib = self.root / "lib.pylos"
        lib.write_text("const x = 0\rconst y = missing\r")
        err = self.check('import "lib"', "unknown name")
        self.assertEqual((err["file"], err["line"], err["column"]), ("lib.pylos", 2, 11))
        lib.write_text("println(1)")
        self.check('import "lib"', "only contain declarations")
        lib.write_text('const A = B + 1\nconst B = 41\nfn answer() -> int => A\ntest "imported" { assert(B == 41) }')
        code = '''import "lib"
import "./lib.pylos"
import "std/math"
test "constants" { assert(answer() == 42) }
println(gcd(answer(), 21))'''
        self.script(code, b"21\n")
        out = self.invoke("test", "main.pylos").stdout
        self.assertEqual(out, b"2 passed\n")
        lib.write_text(lib.read_text().replace("B == 41)", "B == 42)"))
        out = self.invoke("test", "main.pylos", status=1).stdout.decode()
        self.assertEqual(out, "failed: imported\n  lib.pylos:4: assertion failed: B == 42 (41 == 42)\n1 passed, 1 failed\n")
        kept = lib.read_text()
        self.invoke("build", "main.pylos", "-o", "sub/../lib.pylos", status=1)
        self.assertEqual(lib.read_text(), kept)

    def test_files_may_import_each_other(self):
        (self.root / "even.pylos").write_text('''import "odd"
import "main"
const LOW = 1
fn even(n int) -> bool {
    if n == 0 { return base() }
    return odd(n - LOW)
}''')
        (self.root / "odd.pylos").write_text('''import "even"
import "main"
const STEP = LOW
fn odd(n int) -> bool {
    if n == 0 { return not base() }
    return even(n - STEP)
}''')
        code = 'import "even"\nfn base() -> bool => true\n'
        self.script(code + 'fn main() { println(even(7), " ", even(8)) }', b"false true\n")
        found = self.check(code + "println(1)", "only contain declarations")
        self.assertEqual((found["file"], found["line"]), ("main.pylos", 3))

    def files(self, **sources):
        for name, code in sources.items():
            (self.root / f"{name}.pylos").write_text(code)

    def test_each_file_has_its_own_names(self):
        same = "enum Mode { Off, On }\nconst LIMIT = %s\nfn helper() -> int => LIMIT * 10\nfn Node.show(n Node) -> int => n.v + %s\n" \
               'fn work(out *int) { *out = helper() }\ntest "%s" { assert(helper() == %s0) }\n'
        self.files(a="struct Node { v int }\nfn make_a() -> Node => Node { v: helper() }\n" + same % (3, 1, "a", 3),
                   b="struct Node { v int, w str }\nfn make_b() -> Node => Node { v: helper(), w: \"\" }\n"
                     "fn thread_b() -> int {\nvar n = 0\nlet t = spawn work(&n)\njoin(t)\nreturn n\n}\n" + same % (4, 2, "b", 4))
        both = 'import "a"\nimport "b"\n'
        self.script(both + 'println(make_a().show(), " ", make_b().show(), " ", thread_b())', b"31 42 40\n")
        self.assertTrue(self.invoke("test", "main.pylos").stdout.endswith(b"2 passed\n"))
        for use, name in (("println(helper())", "helper"), ("println(LIMIT)", "LIMIT"), ("fn f(n Node) {}", "Node"),
                          ("let n = Node { v: 1 }", "Node"), ("println(Mode.On)", "Mode"), ("fn Node.f() {}", "Node")):
            self.assertRegex(self.check(both + use, f"'{name}' is in both")["message"], r"[ab].pylos and [ab].pylos. Rename one$")
        self.check(both + "var n = make_a()\nn = make_b()", "expected Node in a.pylos, found Node in b.pylos")
        # Otherwise a new declaration would quietly take over calls.
        self.check('import "a"\nfn helper() -> int => 9', "'helper', first declared at a.pylos:5")
        self.check('import "a"\nfn Node.show(n Node) -> int => 9', "'Node.show', first declared at a.pylos:6")
        self.files(a="fn _helper() -> int => 3\nfn from_a() -> int => _helper()")
        self.script('import "a"\nfn _helper() -> int => 9\nprintln(from_a(), _helper())', b"39\n")
        self.check('import "a"\nfn f() -> int => _helper()', "'_helper' is in a.pylos and stays there")

    def test_one_check_names_every_missing_import(self):
        (self.root / "sub").mkdir()
        self.files(**{"leaf": 'import "std/text"\nstruct Leaf { v int }\nconst SIZE = 2\nfn Leaf.new() -> Leaf => Leaf { v: 1 }\n'
                              'fn Leaf.size(x Leaf) -> int => SIZE + ("1".to_int() else 0)\nfn str.shout(s str) -> str => s',
                      "sub/deep": "fn deep(x Leaf) -> int => x.v + SIZE + only_in_main(x)"})
        code = 'import "leaf"\nimport "sub/deep"\nfn only_in_main(x Leaf) -> int => x.size()\n'
        self.source.write_text(code + 'fn main() { println(deep(Leaf.new()), "a".trim()) }')
        report = json.loads(self.invoke("check", "--json", "main.pylos", status=1).stdout)["diagnostics"]
        self.assertCountEqual([(x["file"], x["message"]) for x in report], [
            ("sub/deep.pylos", "'Leaf' is in leaf.pylos. Add import \"../leaf\""),
            ("sub/deep.pylos", "'only_in_main' is in main.pylos. Add import \"../main\"")])
        # Advice is right however a file was reached, and following it once is enough.
        (self.root / "sub/more").mkdir()
        self.files(**{"base": "fn base() -> int => deepest() + 1", "v1.2": "fn dotted() -> int => 5",
                      "sub/deep": 'import "../base"\nimport "./more/end"\nfn deep() -> int => base()',
                      "sub/more/end": "fn deepest() -> int => top() + dotted() + aside()", "sub/aside": "fn aside() -> int => 0",
                      "top": "fn top() -> int => 3"})
        code = 'import "./sub/../sub/deep"\nimport "top"\nimport "v1.2.pylos"\nimport "sub/aside"\nfn main() { println(deep()) }'
        self.source.write_text(code)
        report = json.loads(self.invoke("check", "--json", "main.pylos", status=1).stdout)["diagnostics"]
        advice = [(Path(os.path.normpath(x["file"])), re.search('Add (import ".*")', x["message"])[1]) for x in report]
        self.assertCountEqual([line for _, line in advice], ['import "sub/more/end"', 'import "../../top"', 'import "../../v1.2"', 'import "../aside"'])
        for file, line in advice:
            path = self.root / file
            path.write_text(f"{line}\n{path.read_text()}")
        self.assertEqual(self.invoke("run", "main.pylos").stdout, b"9\n")
        self.files(mid='import "leaf"\nfn mid() -> Leaf => Leaf.new()')
        # The methods beside a type come with it. Others need their file.
        self.script('import "mid"\nprintln(mid().size(), mid().v)', b"31\n")
        for use in ("fn f(x Leaf) {}", "let x = Leaf { v: 1 }", "println(SIZE)", "let x = Leaf.new()", "fn Leaf.f() {}",
                    'println("a".shout())', "var x = 1\nx = SIZE"):
            self.check(f'import "mid"\n{use}', 'in leaf.pylos. Add import "leaf"')
        self.files(mid="fn mid() -> int => base()")
        self.check('import "mid"\nfn base() -> int => 1\nprintln(mid())', "top-level statements, so no file can import it")
        # pad is only known inside print, unless the file itself declares it.
        self.files(mid="fn pad(n int, w int) -> int => 9\nfn mid() -> int => pad(1, 2)", leaf="fn leaf() { println(pad(1, 3)) }")
        self.script('import "leaf"\nimport "mid"\nleaf()\nprintln(mid())', b"  1\n9\n")

    def test_a_standard_name_needs_no_import(self):
        # Each kind of name brings its module: a type, a function, a method of a built-in type
        # or of a library type, a case, a record, a constructor and a declared method.
        uses = """fn List.second[T](xs List[T]) -> T => xs[1]
fn day_of(d Date) -> int => d.day
struct Row { names List[str] }
fn older(a MapEntry[str, int], b MapEntry[str, int]) -> bool => a.value > b.value
own xs List[int] = List.new()
for word in " 3 1 2 ".trim().split(" ") { xs.push(word.to_int() else 0) }
sort(xs[..])
own b = Builder.new()
b.add_date(Date { year: 2024, month: 5, day: 6 })
println(xs.second(), " ", max(1, 2), " ", (2.25).sqrt(), " ", 'a'.is_letter(), " ", b.view(), " ", (-4).abs())
println(io_exists("none"), " ", Json.Null == Json.Null, " ", day_of(Date.from_days(3)))
own m Map[str, int] = Map.new()
m.set("k", 2)
own entries = m.entries()
sort_by(entries, older)
let row = Row { names: List.new() }
println(entries[0].key, len(row.names))
"""
        self.script(uses, b"2 2 1.5 true 2024-05-06 4\nfalse true 4\nk0\n")
        self.assertEqual(self.invoke("-", data=uses.encode()).stdout, b"2 2 1.5 true 2024-05-06 4\nfalse true 4\nk0\n")
        # The C code is that of the same program with its imports.
        found = self.invoke("emit-c", "main.pylos").stdout
        modules = ("text", "list", "map", "sort", "io", "json", "time", "math")
        self.source.write_text("; ".join(f'import "std/{name}"' for name in modules) + "; " + uses)
        self.assertEqual(self.invoke("emit-c", "main.pylos").stdout, found)
        # One that is written means the same, and a module that no name needs is not read.
        self.source.write_text('println("a b".words().to_list()[1])')
        self.assertNotIn(b"#define PY_FOLDERS 1\n", self.invoke("emit-c", "main.pylos").stdout)
        self.script('import "std/list"\nown xs List[int] = List.new()\nxs.push(min(4, 5))\nprintln(xs[0])', b"4\n")

    def test_newer_names_need_no_import(self):
        for code, out in (('own s = join(["a", "b"], "-")\nprintln(s)', b"a-b\n"), ('own s = "ab".to_upper()\nprintln(s)', b"AB\n"),
                          ("own xs = List.from([1, 2])\nprintln(len(xs))", b"2\n"), ("fn f(xs *List[int]) -> int => xs.last() else 7\nown xs List[int] = List.new()\nprintln(f(&xs))", b"7\n"),
                          ("struct Up { by int }\nfn Up.before(o Up, a int, b int) -> bool => a * o.by < b * o.by\nvar xs = [1, 2]\nsort_with(xs[..], Up { by: -1 })\nprintln(xs[0])", b"2\n"),
                          ("own h Heap[int] = Heap.new()\nh.push(2)\nh.push(1)\nprintln(h.peek() else 0, h.pop() else 0, len(h))", b"111\n"),
                          ("fn first(h *Heap[str]) -> str => h.pop() else \"none\"\nvar h Heap[str] = Heap.new()\nprintln(first(&h))\nh.free()", b"none\n"),
                          ('import "std/heap"\nfn f() {}\njoin(spawn f())\nprintln(char(\'a\'), arg(0, "b"))', b"ab\n")):
            with self.subTest(code=code):
                self.script(code, out)
        # The program's own come first, also where the library's module is loaded for another name.
        self.script('fn join(a int, b int) -> int => a * b\nfn str.to_upper(s str) -> int => 5\nstruct Heap { n int }\nfn sort_with(n int) -> int => n\nlet h = Heap { n: 1 }\n'
                    'own w = "a b".words().to_list()\nprintln(join(2, 3), "a".to_upper(), h.n, sort_with(4), w[1])', b"6514b\n")

    def test_a_program_without_imports_loads_a_few_times(self):
        # Methods and functions of the program with the names of the library, in files that do
        # not see them, hide what a file needs. Each file then needs something else.
        uses = ['s.contains("a") as int', 'len(s.trim())', "s.to_int() else 0", "(2.5).floor() as int", "(-3).abs()",
                "len(s.words().to_list())", "len(s.replace(s, s))", "s[0].is_digit() as int", "(s.to_date() == none) as int"]
        clash = "struct R { x int }\n" + "".join(f"fn R.{name}(r R) -> int => r.x\n" for name in (
            "contains", "trim", "to_int", "floor", "abs", "words", "replace", "is_digit", "to_date", "to_list"))
        count = 300
        for i in range(count):
            body = f"fn h_{i}(s str) -> int => {uses[i % len(uses)]}\n"
            (self.root / f"m{i}.pylos").write_text(body)
        calls = "".join(f'    n += h_{i}(" a ")\n' for i in range(count))
        imports = "".join(f'import "m{i}"\n' for i in range(count))
        self.source.write_text(f"{imports}{clash}fn main() {{\n    var n = 0\n{calls}    println(n)\n}}\n")
        # Nothing of an earlier load is given back, so the memory of a check counts them.
        # Four take 12 MB here, and one for each file took more than 400 MB.
        result = subprocess.run(["/bin/sh", "-c", 'ulimit -v 100000 2>/dev/null; exec "$0" check main.pylos', PYLOS],
                                cwd=self.root, capture_output=True, timeout=45)
        self.assertEqual((result.returncode, result.stderr), (0, b""))

    def test_names_of_the_program_come_before_the_library(self):
        # The file that uses text for trim keeps its own names of that module, and of others.
        self.files(shapes="struct Date { x int }\nfn count(n int) -> int => n + 100\nfn trimmed(s str) -> str => s.trim()\n"
                          'fn str.words(s str) -> int => 7\ntest "list" {\n    own xs List[int] = List.new()\n    xs.push(1)\n    assert(len(xs) == 1)\n}')
        self.script('import "shapes"\nstruct Builder { x int }\nfn sum(x int) -> int => x * 2\nlet d = Date { x: 1 }\nlet b = Builder { x: 5 }\n'
                    'println(d.x, " ", count(1), " ", trimmed(" a "), " ", "a b".words(), " ", sum(4), " ", b.x, " ", " c".trim(), " ", max(1, 2))',
                    b"1 101 a 7 8 5 c 2\n")
        self.assertTrue(self.invoke("test", "main.pylos").stdout.endswith(b"1 passed\n"))
        self.script("fn clone(xs []int) -> int => 3\nvar xs = [1]\nfill(xs[..], 6)\nprintln(clone(xs[..]), xs[0])", b"36\n")
        self.script("fn id[Date](x Date) -> Date => x\nlet sum = 1\nprintln(id(sum))", b"1\n")
        # A method of a type of the program is not looked for in the library, and a type of
        # another file is named as before.
        self.check("struct Builder { x int }\nvar b = Builder { x: 1 }\nb.add_date(3)", "Builder has no method 'add_date'")
        self.files(a="fn a() { own m Map[str, int] = Map.new() }", b="struct Map { x int }")
        self.check('import "a"\nimport "b"\na()', "'Map' is in b.pylos. Add import \"b\", or import \"std/map\" for the one of the library")
        # A name that nothing declares may be a function of the library.
        self.assertEqual(self.check("fn f() { println(count) }", "unknown name")["message"], "unknown name 'count'. The library has a "
                         "function of that name, but functions are not values. Call it with parentheses")
        self.assertIn("unknown name 'sum'", self.check("fn f() { sum += 1 }", "unknown name")["message"])

    def test_a_name_of_another_file_is_not_that_of_the_library(self):
        # One name never means two functions without a word about it, however the main file comes.
        self.files(b="fn f() -> int => min(1, 2)", c="fn f() -> int => max(1, 2) + min(1, 2)")
        own = "fn min(a int, b int) -> int => 99\n"
        instead = 'mport "std/math" for the one of the library'
        for file in ("b", "c"):
            code = f'import "{file}"\n{own}'
            self.check(code + "fn main() { println(f(), min(1, 2)) }", f"'min' is in main.pylos. Add import \"main\", or i{instead}")
            # A script says so too, but nothing can import it.
            self.check(code + "println(f())", f"'min' is in main.pylos, which has top-level statements, so no file can import it. Add i{instead}")
            for end in ("fn main() { println(f(), min(1, 2)) }", "println(f())"):
                error = self.invoke("-", data=(code + end).encode(), status=1).stderr.decode()
                self.assertIn(f"{file}.pylos:1:", error)
                self.assertIn(f"'min' is in the program on standard input, and no file can import that. Add i{instead}", error)
        self.files(b='import "std/math"\nfn f() -> int => min(1, 2)')
        self.assertEqual(self.invoke("-", data=(f'import "b"\n{own}println(f(), " ", min(1, 2))').encode()).stdout, b"1 99\n")

    def test_advice_is_that_of_the_program_with_its_imports(self):
        for module, code, message in (
            ("math", "println(sqrt(2.0))", "unknown function 'sqrt', it is a method of float. Call it as 2.0.sqrt()"),
            ("text", 'println(trim(" a "))', "unknown function 'trim', it is a method of str. Call it as \" a \".trim()"),
            ("text", 'println(find("a", "b"))', "unknown function 'find', it is a method of str. Call it as \"a\".find(\"b\")"),
            ("list", "push(1)", "unknown function 'push', it is a method of List. Call it as value.push(...)"),
            ("math", 'println(" a ".min(1))', "str has no method 'min'. Call the function as min(\" a \", 1)"),
        ):
            for head in ("", f'import "std/{module}"\n'):
                # Whatever comes first in the file.
                for text in (f"fn main() {{\n{code}\n}}", f'fn a() {{\n{code}\n}}\nfn main() {{ println("x".contains("x")) }}',
                             f'fn main() {{ println("x".contains("x")) }}\nfn a() {{\n{code}\n}}'):
                    with self.subTest(code=head + text):
                        self.assertEqual(self.check(head + text, "")["message"], message)
        # A variable that is missing reads the same with and without the module.
        for body in ("let n = count", "println(max(1, 2), count)"):
            self.assertEqual(self.check(f"fn f() {{\n    {body}\n}}", "")["message"], "unknown name 'count'. The library has a "
                             "function of that name, but functions are not values. Call it with parentheses")
        self.check("fn f() { let counts = 1\nlet n = count }", "unknown name 'count', did you mean 'counts'?")
        # Loading the module for a message names each error once.
        self.source.write_text("fn a() { println(nope) }\nfn b() { println(sqrt(2.0)) }\nfn main() {}")
        report = json.loads(self.invoke("check", "--json", "main.pylos", status=1).stdout)["diagnostics"]
        self.assertEqual([item["line"] for item in report], [1, 2])
        # Two types of one name say where they are.
        self.check('struct List { n int }\nfn main() { var xs List = "a b".words().to_list() }',
                   "expected List in main.pylos, found List[str] in std/list")

    def test_errors_are_those_of_the_program_with_its_imports(self):
        # The first error comes before anything needs the library. It is reported once.
        code = 'fn f() -> int {\n    return "a"\n}\nfn g() {\n    own xs List[int] = List.new()\n    xs.psh(1)\n}\nfn h() {\n    println(qq, "1".to_int() else 0)\n}\n'
        self.source.write_text(code)
        plain = self.invoke("check", "main.pylos", status=1).stderr
        report = json.loads(self.invoke("check", "--json", "main.pylos", status=1).stdout)
        self.assertEqual([(x["line"], x["message"]) for x in report["diagnostics"]], [
            (2, 'expected int, found str'), (6, "List[int] has no method 'psh', did you mean 'push'?"), (9, "unknown name 'qq'")])
        self.source.write_text('import "std/list"; import "std/text"; ' + code)
        self.assertEqual(self.invoke("check", "main.pylos", status=1).stderr.replace(b'import "std/list"; import "std/text"; ', b""), plain)

    def test_the_library_and_a_program_share_names(self):
        self.script("""import "std/map"
import "std/io"
import "std/list"
import "std/text"
struct Entry { x int }
struct Lines { n int }
extern fn strlen(s *byte) -> int
fn io_name() -> int => 7
fn min(a int, b int) -> int => a
fn List.last[T](xs List[T]) -> T => xs[len(xs) - 1]
fn key(e MapEntry[str, Entry]) -> str => e.key
var m Map[str, Entry] = Map.new()
m.set("k", Entry { x: 5 })
for e in m { println(key(e), e.value.x, strlen(data("abc\\0")), io_name(), min(2, 1)) }
m.free()
var xs List[int] = List.new()
xs.push(4)
println(xs.last(), Lines { n: 1 }.n)
xs.free()""", b"k5372\n41\n")
        for code, module in (('fn min(a int, b int) -> int => a', "math"), ("struct Map { x int }", "map"),
                             ("fn List.push[T](xs List[T], x int) {}", "list"), ("fn str.trim(s str) -> str => s", "text"),
                             ("fn byte.is_digit(c byte) -> bool => true", "text")):
            found = self.check(f'println(1)\nimport "std/{module}"\n{code}', f"std/{module} already defines it")
            self.assertEqual((found["file"], found["line"]), ("main.pylos", 3))
        self.files(own="fn min(a int, b int) -> int => a")
        both = 'import "own"\nimport "std/math"\n'
        self.script(both + "println(max(1, 2))", b"2\n")
        self.check(both + "println(min(1, 2))", "'min' is in both ")
        for name in ("strchr(null, 1)", "merge(1)"):
            self.assertNotIn(". ", self.check(f'import "std/io"\nimport "std/sort"\n{name}', "unknown function")["message"])

    def test_names_the_library_gained_after_1_0_give_way(self):
        imports = 'import "std/json"\nimport "std/list"\nimport "std/map"\nimport "std/math"\n'
        for code, output in (
                # Functions of the program, with other parameters and results.
                ("""fn sum(a int, b int) -> str => "mine"
fn fill(p *int) {
    *p = 7
}
fn clone(n int) -> int => n + 1
var n = 1
fill(&n)
println(sum(1, 2), n, clone(1))""", b"mine72\n"),
                # A method, also when the library has one on that type.
                ("""fn JsonWriter.sort_keys(w *JsonWriter, n int) -> int => n * 2
fn List.fill[T](xs *List[T], x T) => xs.push(x)
fn List.clone[T](xs List[T]) -> int => len(xs)
fn List.sum(xs List[int]) -> int => xs[0]
var w = JsonWriter.new()
println(w.sort_keys(4))
var b = JsonWriter.pretty()
b.object()
b.key("b").add(1)
println(b.sort_keys(1))
b.key("a").add(2)
b.end()
println(b.view())
b.free()
var xs List[int] = List.new()
xs.fill(5)
println(xs.clone(), xs.sum())
xs.free()""", b'8\n2\n{\n  "b": 1,\n  "a": 2\n}\n15\n'),
                # Variables, parameters, fields, types and constants.
                ("""struct Total {
    sum int
    fill bool
    clone str
}
fn add(sum int, fill int, clone int) -> int => sum + fill + clone
let t = Total { sum: 1, fill: true, clone: "c" }
var sum = 0
let fill = 2
for clone in 0..3 {
    sum += clone
}
println(t.sum, t.fill, t.clone, sum, fill, add(1, 2, 3))""", b"1truec326\n"),
                ("""struct sum {
    x int
}
enum fill { A, B }
const clone = 3
fn sum.next(s sum) -> int => s.x + clone
println(sum { x: 1 }.next(), fill.B)""", b"4B\n"),
                ("""struct Box[sum] {
    x sum
}
fn first[fill](xs []fill) -> fill => xs[0]
println(Box { x: 1 }.x, first([2]))""", b"12\n"),
                ("""fn List.to_list[T](xs List[T]) -> str => "mine"
fn str.to_list(s str) -> int => 5
fn to_list(n int) -> int => n
var xs List[int] = List.new()
println(xs.to_list(), "a".to_list(), to_list(6))""", b'mine56\n'),
                ("""fn List.from(n int) -> List[int] {
    var xs List[int] = List.new()
    xs.push(n)
    return xs
}
fn List.last[T](xs List[T], back int) -> T => xs[len(xs) - 1 - back]
own xs = List.from(6)
xs.push(7)
println(xs.last(1), len(xs))""", b'62\n'),
                ("""fn count(s str) -> int => 8
fn List.count(xs List[int], x int) -> str => "own"
struct Bag { count int }
var xs List[int] = List.new()
println(count("a"), xs.count(1), Bag { count: 3 }.count)
if true {
    var count = 0
    for i in 0..3 { count += i }
    println(count)
}""", b'8own3\n3\n'),
                ("""fn Map.entries_by_key[K, V](m Map[K, V], n int) -> int => n
fn Map.entries_by_value[K, V](m Map[K, V]) -> str => "mine"
fn sort(n int) -> int => n
var m Map[str, int] = Map.new()
println(m.entries_by_key(3), m.entries_by_value(), sort(4))""", b'3mine4\n'),
                ("""fn free_all(xs List[str]) => println("mine ", len(xs))
fn Map.free_values[K, V](m *Map[K, V], n int) -> int => n
own xs List[str] = List.new()
defer free_all(xs)
own m Map[str, int] = Map.new()
println(m.free_values(2))""", b'2\nmine 0\n'),
                ("""import "std/text"
fn str.to_lower(s str, n int) -> int => n
fn to_lower(s str) -> str => "mine"
println("A".to_lower(4), to_lower("A"), 'A'.to_lower() == 'a')""", b'4minetrue\n'),
                ("""import "std/text"
fn str.to_upper(s str) -> int => len(s)
fn join(b *Builder, items []int) {
    for i, item in items { b.add(pad("", i), item) }
}
var b = Builder.new()
join(&b, [1, 2])
println(b.view(), "abc".to_upper())""", b"1 23\n"),
                # The library's own code still means its own names.
                ("""fn sort_by(x int) -> int => x
fn memcpy(x int) -> int => x
fn memmove(x int) -> int => x
var w = JsonWriter.new()
w.sort_keys()
w.object()
w.key("b").add(sort_by(1))
w.key("a").add(memcpy(memmove(2)))
w.end()
println(w.view())
w.free()
let c = clone([3])
println(c[0])
free(c)""", b'{"a":2,"b":1}\n3\n')):
            with self.subTest(code=code):
                self.script(imports + code, output)
        self.files(own="""import "std/json"
fn sum(n int) -> int => n
fn fill(n int) -> int => n
fn clone(n int) -> int => n
fn JsonWriter.sort_keys(w *JsonWriter) -> int => 4
""")
        # An import of the program comes before the library, whichever is first.
        use = "var w = JsonWriter.new()\nprintln(sum(1), fill(2), clone(3), w.sort_keys())"
        self.script('import "own"\n' + imports + use, b"1234\n")
        self.script(imports + 'import "own"\n' + use, b"1234\n")

    def test_pieces_say_how_to_get_a_list(self):
        pre = 'import "std/text"\nlet s = "a,b"\n'
        self.check(pre + 'let x = s.split(",").collect()', "_Split has no method 'collect'. Use to_list")
        self.check(pre + "let x = s.lines()[0]", "Use a for loop, or call to_list() first and free the list")

    def test_join_of_texts_and_of_threads(self):
        self.source.write_text("""import "std/text"
fn double(p *int) { *p *= 2 }
var n = 4
let t = spawn double(&n)
join(t)
own s = join(["a", "b"], ", ")
println(s, n)
""")
        for modes in ([], ["run", "--release"], ["run", "--sanitize"], ["run", "--leaks"]):
            self.assertEqual(self.invoke(*modes, "main.pylos").stdout, b"a, b8\n")
        # Without the import, and only when two arguments ask for it.
        self.source.write_text(self.source.read_text().removeprefix('import "std/text"\n'))
        self.assertEqual(self.invoke("run", "--leaks", "main.pylos").stdout, b"a, b8\n")
        self.script("println(\"a\".to_upper() == \"A\")\nown s = join([], \"\")\nfn f() -> str { return join([\"a\"], \"b\") }\nown t = f()\nprintln(len(s), t)", b"true\n0a\n")
        self.source.write_text('fn f() {}\njoin(spawn f())\nown xs List[int] = List.new()\nprintln(min(1, 2))')
        found = self.invoke("emit-c", "main.pylos").stdout
        self.source.write_text('import "std/list"; import "std/math"; ' + self.source.read_text())
        self.assertEqual(self.invoke("emit-c", "main.pylos").stdout, found)
        self.check("own s = join(1, 2, 3)", "'join' expects 2 arguments, got 3")
        pre = 'own w = "a b".words().to_list()\n'
        for code, rule in ((pre + 'own s = w.join(", ")', 'Write own s = join(w[..], ", ")'), (pre + 'own s = ",".join(w)', 'Write own s = join(w[..], ",")'),
                           (pre + 'own s = "a".words().join("")', 'Write own parts = "a".words().to_list() and own s = join(parts[..], "")'),
                           ('let s = ", ".join(["a"])', 'Write own s = join(["a"], ", ")'),
                           (pre + 'own s = join(w, ",")', "Slice it with [..]"), (pre + 'own s = join([1], ",")', "expected str, found int"),
                           (pre + "join(w[..])", "expected thread, found []str"), (pre + 'fn f() -> str { arena { return join(["a"], "") } }', "cannot return memory of the arena"),
                           ('println("-".repeat(3))', """Write pad("", 3, '-')"""), ('println(repeat("-", 3))', """write pad("", n, '-')""")):
            with self.subTest(code=code):
                self.check(code, rule)

    def test_a_list_is_made_from_a_slice(self):
        pre = 'import "std/list"\nvar a = [1, 2]\n'
        for code, rule in (("var xs List[int] = [1, 2, 3]", "expected List[int], found [3]int. A List has a copy of the items. Write own xs List[int] = List.from([1, 2, 3])"),
                           ("var xs List[int] = a", "Write own xs List[int] = List.from(a[..])"), ("fn f(b []int) -> List[int] => b[1..]", "Write List.from(b[1..]), which the caller has to free"),
                           ("own xs = List.from(a)", "Slice it with a[..]"), ("println(a.last() else 0)", "Write a[len(a) - 1], which stops"),
                           ("fn f(b []int) -> int => b.last() else 0", "Write b[len(b) - 1], which stops"),
                           ("own xs = List.from([1])\nlet n = xs.peek()", "Use last"),
                           ('own xs = List.from(["a"])\nown s = xs.last() else return', "this one is borrowed"),
                           ("fn f() -> List[int] { arena { return List.from([1]) } }", "cannot return memory of the arena")):
            with self.subTest(code=code):
                self.check(pre + code, rule)
        self.source.write_text(pre + "let xs = List.from(a[..])\nprintln(xs.last() else 0)")
        result = self.invoke("run", "--leaks", "main.pylos", status=1)
        self.assertEqual(result.stdout, b"2\n")
        self.assertIn(b"16 bytes", result.stderr)

    def test_count_needs_a_slice_of_items_with_equality(self):
        pre = 'import "std/list"\nenum F { A(x int), B }\nvar xs List[int] = List.new()\n'
        self.check(pre + "let n = xs.count(1)", "Call the function as count(xs[..], 1)")
        self.check(pre + "let n = count(xs, 1)", "found List[int]. Slice it with [..]")
        self.check("fn f(xs []Json) -> int => count(xs, Json.Null)", "operator '==' is not defined for Json. It has fields that only std/json can see, because they start with _. "
                   "To test only the case, write value == Json.Null, in count[Json]")

    def test_entries_by_value_need_ordered_values(self):
        pre = 'import "std/map"\nstruct S { x int }\nenum F { A(x int), B }\n'
        for ty in ("S", "F", "?int", "[]int", "*int", "[2]int"):
            with self.subTest(ty=ty):
                error = self.check(f"{pre}var m Map[int, {ty}] = Map.new()\nlet a = m.entries_by_key()\nlet b = m.entries_by_value()", ty)
                self.assertEqual(error["message"], f"Map.entries_by_value needs values that have an order, and {ty} has none. "
                                 "Take a copy with m.entries(), and sort it with sort_by and a function of your own")
                self.assertEqual((error["line"], error["column"]), (6, 9))

    def test_two_free_methods_are_an_error_in_every_order(self):
        method = 'import "r"\nfn R.free(r R) {\n    println("%s ", r.s)\n    free(r.s)\n}'
        self.files(r="struct R { s str }\nfn mk(s str) -> R => R { s: concat(s) }", e1=method % "e1", e2=method % "e2",
                   a='import "r"\nimport "e1"\nfn use_a() {\n    own xs List[R] = List.new()\n    xs.push(mk("a"))\n    defer free_all(xs[..])\n}')
        fill = 'own xs List[R] = List.new()\nxs.push(mk("m"))\ndefer free_all(xs[..])\n'
        values = 'own m Map[int, R] = Map.new()\nm.set(1, mk("m"))\ndefer m.free_values()\n'
        for order in ("e2 e1 a", "e1 e2 a", "a e2 e1", "a e1 e2", "e1 a e2"):
            head = "".join(f'import "{name}"\n' for name in order.split()) + 'import "r"\n'
            for code in (fill + "use_a()", "use_a()\n" + fill, values, 'own x = mk("m")'):
                with self.subTest(order=order, code=code):
                    self.assertRegex(self.check(head + code, "'R.free' is in both")["message"], r"is in both e[12]\.pylos and e[12]\.pylos\. Rename one")
        self.script('import "a"\nimport "e1"\nimport "r"\n' + fill + "use_a()", b"e1 a\ne1 m\n")
        # The error is at the call in the program, however long that is.
        head = 'import "e2"\nimport "e1"\nimport "r"\n'
        for tail in ("", 'println("unrelated statement")\n' * 300):
            for code in (fill, values):
                found = self.check(head + code + tail, "'R.free' is in both")
                self.assertEqual((found["file"], found["line"], found["column"]), ("main.pylos", 6, 7))

    def test_own_takes_a_new_thread_number_or_bool(self):
        self.script('fn thread.free(t thread) {\n    join(t)\n}\n\nfn work() {}\n\nown a = spawn work()', b"")
        # The thread may print before or after the method starts, so the method prints only once the thread has ended.
        self.script('fn thread.free(t thread) {\n    join(t)\n    println("joined")\n}\nfn work() {\n    println("work")\n}\n'
                    'if true { own t = spawn work() }\nprintln("end")', b"work\njoined\nend\n")
        pre = 'fn int.free(x int) => println("free ", x)\nfn bool.free(x bool) => println("free ", x)\nvar n = 4\n'
        for value, shown in (("1 + 2", b"3"), ('len("abc")', b"3"), ("7", b"7"), ("-n", b"-4"), ("n * 2", b"8"), ("n < 5", b"true"), ("not (n < 5)", b"false"), ("true", b"true")):
            with self.subTest(value=value):
                self.script(f"{pre}own a = {value}", b"free " + shown + b"\n")
        self.check(pre + "own a = n", "this one is borrowed")
        self.check(pre + "let p = &n\nown a = *p", "this one is borrowed")

    def test_own_calls_the_free_method_of_a_built_in_type(self):
        for ty, value, shown in (("int", "3", "3"), ("bool", "true", "true"), ("float", "2.5", "2.5"), ("f32", "1.5", "1.5"),
                                 ("u16", "9", "9"), ("byte", "7", None)):
            show = "x" if shown else "x as int"
            with self.subTest(ty=ty):
                self.script(f"""fn {ty}.free(x {ty}) => println("freed ", {show})
fn make() -> {ty} => {value}
fn give() -> {ty} {{
    own b = make()
    return b
}}
fn maybe() -> ?{ty} => {value}
if true {{
    own a = make()
    own c = give()
}}
if own o = maybe() {{ println("in") }}""", f"freed {shown or 7}\nfreed {shown or 7}\nin\nfreed {shown or 7}\n".encode())
        pre = 'fn int.free(x int) => println("mine")\n'
        self.script(pre + "fn work() => println(1)\nfn start() -> thread => spawn work()\nfn thread.free(x thread) => join(x)\n"
                    "own t = start()", b"1\n")
        # free(x) releases a slice, whatever its items have. A pointer to a type with the method goes to it.
        self.script(pre + "own p = data(alloc(int, 1))", b"mine\n")
        self.script(pre + "fn maybe() -> ?[]int => alloc(int, 2)\nown a = alloc(int, 1)\nif own b = maybe() { println(len(b)) }", b"2\n")
        self.check(pre + "own a = [1, 2]", "[2]int has nothing to free. Write let a")
        self.check(pre + "let n = 3\nown a = n", "this one is borrowed. Write let a")
        self.check(pre + "own a = [3][0]", "this one is borrowed")

    def test_free_all_calls_the_method_that_own_would(self):
        call = """own one = make(1)
own xs List[R] = List.new()
defer free_all(xs[..])
xs.push(make(2))
own m Map[int, R] = Map.new()
defer m.free_values()
m.set(1, make(3))"""
        method = 'fn R.free(r *R) {\n    println("free ", r.s)\n    free(r.s)\n}\n'
        record = "struct R { s str }\nfn make(n int) -> R => R { s: concat(n) }\n"
        std = 'import "std/list"\nimport "std/map"\n'
        shown = b"free 3\nfree 2\nfree 1\n"
        self.files(r=record, whole=record + method, method='import "r"\n' + method)
        for files, own in (("", record + method), ('import "whole"\n', ""), ('import "r"\n', method), ('import "r"\nimport "method"\n', "")):
            with self.subTest(files=files):
                self.script(std + files + own + call, shown)
        # On a str, a number and a generic type, also behind an optional or a pointer.
        self.script(std + """fn str.free(s str) {
    println("str ", s)
    free(s)
}
fn int.free(n int) => println("int ", n)
struct Box[T] { p *T }
fn Box.free[T](b *Box[T]) {
    println("box")
    free(b.p)
}
free_all([concat("a")])
free_all([7])
let none_yet ?Box[int] = none
free_all([none_yet, Box { p: data(alloc(int, 1)) }])
var last = Box { p: data(alloc(str, 1)) }
free_all([&last])
own m Map[int, str] = Map.new()
m.set(1, concat("b"))
m.free_values()
free_all([alloc(int, 1)])""", b"str a\nint 7\nbox\nbox\nstr b\n")
        # Two files can see different methods for one type. Each call uses the one its file sees.
        self.files(plain="struct P { n int }", first='import "plain"\nfn P.free(p P) => println("first ", p.n)',
                   user='import "std/list"\nimport "plain"\nimport "first"\nfn use() => free_all([P { n: 1 }])')
        pre = 'import "std/list"\nimport "plain"\nimport "user"\nuse()\n'
        self.script(pre + 'fn P.free(p P) => println("main ", p.n)\nfree_all([P { n: 2 }])', b"first 1\nmain 2\n")
        self.check(pre + "free_all([P { n: 2 }])", "P has nothing to free. Declare fn P.free, or remove this call")
        # A generic function of the program passes the call on.
        self.script(pre + 'fn drop[T](xs []T) => free_all(xs)\nfn str.free(s str) {\n    print("mine ")\n    free(s)\n}\ndrop([concat("a")])\nprintln()',
                    b"first 1\nmine \n")

    def test_an_item_that_free_all_freed_is_freed_memory(self):
        pre = 'import "std/list"\nimport "std/map"\nstruct R { s str }\nfn R.free(r *R) => free(r.s)\n'
        for items, use in (("var xs = [concat(\"a\")]", "println(xs[0])"),
                           ("var xs = [alloc(int, 1)]", "println(xs[0][0])"),
                           ("var xs = [data(alloc(int, 1))]", "println(*xs[0])"),
                           ("var o ?str = concat(\"a\")\nvar xs = [o]", "println(xs[0] else \"\")"),
                           ("var xs = [R { s: concat(\"a\") }]", "println(xs[0].s)"),
                           ("own xs = alloc(str, 1)\nxs[0] = concat(\"a\")", "println(xs[0])"),
                           ("own xs List[str] = List.new()\nxs.push(concat(\"a\"))", "println(xs[0])"),
                           ("own xs List[List[int]] = List.new()\nxs.push(List.new())\nxs[0].push(1)", "println(xs[0][0])")):
            with self.subTest(items=items):
                self.source.write_text(f"{pre}{items}\nif len(xs) > 0 {{ free_all(xs[..]) }}\n{use}")
                error = self.invoke("main.pylos", status=1).stderr.decode()
                line = (pre + items).count("\n") + 2
                self.assertIn(f"main.pylos:{line + 1}: runtime error: use of freed memory", error)
                self.assertRegex(error, f"bytes allocated at main.pylos:[0-9]+( by List.push)?, freed at main.pylos:({line} by free_all|4\n)")
        self.source.write_text(pre + 'own m Map[int, str] = Map.new()\nm.set(1, concat("a"))\nm.free_values()\nprintln(m.get(1) else "")')
        self.assertRegex(self.invoke("main.pylos", status=1).stderr.decode(), "use of freed memory\n.*freed at main.pylos:7 by Map.free_values")
        # A view of the list itself still dies when the list grows.
        self.source.write_text(pre + "own xs List[int] = List.new()\nxs.push(1)\nlet v = xs[..]\nif len(v) > 0 { xs.push(2) }\nprintln(v[0])")
        self.assertIn("stale view\n  the collection changed at main.pylos:8 by List.push", self.invoke("main.pylos", status=1).stderr.decode())

    def test_hints_for_the_library_are_not_for_a_type_of_that_name(self):
        for name, method in (("Map", "free_all"), ("Map", "contains"), ("List", "append"), ("Builder", "chr"), ("Heap", "add")):
            with self.subTest(name=name, method=method):
                found = self.check(f"struct {name} {{ a int }}\nvar m = {name} {{ a: 1 }}\nm.{method}(1)", "has no method")
                self.assertEqual(found["message"], f"{name} has no method '{method}'")

    def test_hints_for_freeing_a_map_name_free_values(self):
        pre = 'import "std/list"\nimport "std/map"\nown m Map[str, str] = Map.new()\n'
        for code in ("m.free_all()", "free_all(m)", "free_all(m.entries())", "own e = m.entries()\nfree_all(e)"):
            with self.subTest(code=code):
                self.check(pre + code, "For the values, write m.free_values()")
        # A program can have its own free_all.
        self.check('import "std/map"\nfn free_all(m Map[int, int]) {}\nvar m Map[int, int] = Map.new()\nm.free_all()',
                   "Call the function as free_all(m)")

    def test_a_function_for_slices_is_named_only_for_slices(self):
        pre = 'import "std/list"\nimport "std/map"\nimport "std/text"\nvar m Map[int, int] = Map.new()\nvar b = Builder.new()\nvar xs List[int] = List.new()\n'
        for call, ty in (("3.count(3)", "int"), ("m.count(1)", "Map[int, int]"),
                         ("b.count('a')", "Builder"), ('"a".words().count("a")', "_Words")):
            with self.subTest(call=call):
                message = self.check(f"{pre}let n = {call}", "has no method")["message"]
                self.assertEqual(message, f"{ty} has no method 'count'")
        self.check(pre + "let n = xs.count(1)", "Call the function as count(xs[..], 1)")
        self.check(pre + "var ys = [1]\nlet n = ys.count(1)", "Call the function as count(ys[..], 1)")

    def test_free_all_takes_items_that_own_something(self):
        pre = 'import "std/list"\nimport "std/map"\nstruct S { x int }\nvar xs List[str] = List.new()\nvar m Map[int, S] = Map.new()\n'
        declare = "S has nothing to free. Declare fn S.free, or remove this call"
        one = " has nothing to do, because "
        # A free method with other parameters or with a result that must be tested is for a loop in the program.
        other = "fn S.free(s *S, n int) => println(s.x, n)\n"
        gives = "fn S.free(s S) -> ?int => s.x\n"
        takes = " frees with a method that takes only the {}, and S.free is declared with other parameters. Free each {} in a loop, as in "
        drops = " would drop the ?int that S.free returns. Free each {} and test the result in a loop, as in "
        for_items = "for i, _ in xs { xs[i].free(...) }"
        for_values = "for key, _ in m { m.at(key).free(...) }"
        for code, message in ((pre + "free_all([1])", f"free_all{one}int has nothing to free. Remove this call"),
                              (pre + "free_all([S { x: 1 }])", "free_all" + one + declare),
                              (pre + "m.free_values()", "Map.free_values" + one + declare),
                              (pre + other + "free_all([S { x: 1 }])", "free_all" + takes.replace("{}", "item") + for_items),
                              (pre + other + "m.free_values()", "Map.free_values" + takes.replace("{}", "value") + for_values),
                              (pre + gives + "free_all([S { x: 1 }])", "free_all" + drops.replace("{}", "item") + for_items),
                              (pre + gives + "m.free_values()", "Map.free_values" + drops.replace("{}", "value") + for_values)):
            with self.subTest(code=code):
                error = self.check(code, "S" if "S" in message else "int")
                self.assertEqual((error["message"], error["line"], error["column"]), (message, code.count("\n") + 1, 1))
        self.script(pre + other + "var ys = [S { x: 1 }]\nfor i, _ in ys { ys[i].free(2) }\nm.set(1, ys[0])\nfor key, _ in m { m.at(key).free(3) }", b"12\n13\n")
        self.check(pre + "xs.free_all()", "Call the function as free_all(xs[..])")
        for code, reason in (("if len(xs) > 0 { free_all(xs[..]) }\nfree_all(xs[..])", "second free of the same memory, in free_all"),
                             ('xs.push("b")\nfree_all(xs[..])', "free of memory that was not allocated, such as a string literal, in free_all")):
            with self.subTest(code=code):
                self.source.write_text(f'{pre}xs.push(concat("a"))\n{code}')
                self.assertIn(reason, self.invoke("main.pylos", status=1).stderr.decode())

    def test_sum_takes_numbers(self):
        pre = """import "std/math"
struct S { a int }
enum E { A, B }
var o ?int = 1
"""
        for item, ty in (('"a"', "str"), ("S { a: 1 }", "S"), ("E.A", "E"), ("o", "?int")):
            message = f"sum takes a slice of numbers, not of {ty}"
            with self.subTest(item=item):
                self.assertEqual(self.check(f"{pre}let x = sum([{item}])", message)["message"], message)
        self.check(pre + "let x = sum([true])", "operator '+' is not defined for bool, in sum[bool]")

    def test_a_function_called_like_a_method_gets_its_receiver_back(self):
        pre = """import "std/list"
import "std/math"
struct Row { cells []int }
var a = [1, 2]
var row = Row { cells: a[..] }
var xs List[int] = List.new()
"""
        for call, hint in (("a[..].sum()", "sum(a[..])"), ("a[1..].fill(0)", "fill(a[1..], 0)"),
                           ("row.cells.sum()", "sum(row.cells)"), ("alloc(int, 2).sum()", "sum(alloc(int, 2))")):
            with self.subTest(call=call):
                found = self.check(f"{pre}let x = {call}", "Call the function as ")
                self.assertEqual(found["message"].partition("Call the function as ")[2], hint)
        # A copy has to be freed, so the hint has the own that does it.
        for call, hint in (("row.cells[..1].clone()", "clone(row.cells[..1])"), ("xs.clone()", "clone(xs[..])"), ("xs[..].clone()", "clone(xs[..])"), ("a.clone()", "clone(a[..])")):
            with self.subTest(call=call):
                self.assertTrue(self.check(f"{pre}let x = {call}", "has no method 'clone'")["message"].endswith(f"Write own x = {hint}"))

    def test_a_generic_function_says_when_it_needs_a_slice(self):
        for call, found in (('clone("abc")', "str"), ("clone(3)", "int"), ("clone(o)", "?[]int")):
            message = f"expected a slice, found {found}"
            with self.subTest(call=call):
                self.assertEqual(self.check(f'import "std/list"\nvar o ?[]int = none\nlet c = {call}', message)["message"], message)
        self.check('import "std/list"\nlet e []int = clone([])')

    def test_private_helpers_of_one_name_do_not_meet(self):
        self.files(lib="""// Doubles.
fn _step(n int) -> int => n * 2
fn double(n int) -> int => _step(n)
enum _Kind { None, Held(x int) }
struct Point { x int }
fn Point._half(p Point) -> int => p.x / 2
fn Point.half(p Point) -> int => p._half()
enum Shape { Circle(r int), Dot }
test "kind" {
    let k = _Kind.Held(3)
    assert(k.x == 3 and _step(2) == 4)
}
""")
        code = """import "lib"
// Adds one.
fn _step(n int) -> int => n + 1
enum _Kind { None(y int), Other }
test "kind" {
    let k = _Kind.None(9)
    assert(k == _Kind.None and k.y == 9)
    assert(_step(1) == 3)
}
fn main() { println(double(4), _step(4), Point { x: 6 }.half()) }
"""
        self.script(code, b"853\n")
        report = self.invoke("test", "main.pylos", status=1).stdout.decode()
        self.assertIn("main.pylos:8: assertion failed: _step(1) == 3 (2 == 3)", report)
        self.assertIn("1 passed, 1 failed", report)
        self.assertEqual(self.doc("lib.pylos", "_step"), "lib.pylos:2\n// Doubles.\nfn _step(n int) -> int\n")
        self.assertEqual(self.doc("main.pylos", "_step"), "main.pylos:3\n// Adds one.\nfn _step(n int) -> int\n")
        # Two types of one name are told apart by their files.
        self.files(shapes="enum Shape { Dot, Box(x int) }\nfn shape() -> Shape => Shape.Dot", between='import "shapes"\nfn found() -> Shape => shape()')
        own = 'import "between"\nenum Shape { Dot, Box(y int) }\n'
        self.check(own + "match found() { Shape.Dot => {}, _ => {} }", "expected a case of Shape in shapes.pylos, found one of Shape in main.pylos")
        self.check(own + "println(found() == Shape.Dot)", "cannot compare Shape in shapes.pylos with Shape in main.pylos")
        # A hint names only what the file can use.
        seen = 'import "lib"\nimport "std/io"\nimport "std/time"\n'
        for use, message in (
            ("_stop(1)", "unknown function '_stop'"), ("_half(Point { x: 1 })", "unknown function '_half'"),
            ("Held(1)", "unknown function 'Held'"), ("_io_open", "'_io_open' is in std/io and stays there, because it starts with _"),
            ("Point { x: 1 }.half_()", "Point has no method 'half_', did you mean 'half'?"),
            ("Dot", "unknown name 'Dot'. It is a case of Shape, written Shape.Dot"),
            ("Point { x: 1 }._half()", "'Point._half' is in lib.pylos and stays there, because it starts with _"),
            ("clock_gettime(0, null)", "unknown function 'clock_gettime'"),
        ):
            with self.subTest(use=use):
                self.assertEqual(self.check(f"{seen}println({use})", message)["message"], message)
        for use in ("_io_open", "Date._floor", "clock_gettime", "_SortSpan.skip"):
            with self.subTest(doc=use):
                error = self.invoke("doc", use, status=1).stderr.decode()
                self.assertNotIn("did you mean", error)
        # These are in the library too, but importing it would not help.
        for code in ("struct Date { x int }\nprintln(Date { x: 1 }.days())", "println(fabs(1.0))", "let x _Split = 1"):
            self.assertNotIn("import", self.check(code, "")["message"])

    def test_sort_with_needs_a_fitting_method(self):
        pre = 'import "std/sort"\nstruct R { n int }\nvar xs = [2, 3, 1]\n'
        call = "\nsort_with(xs[..], R { n: 1 })"
        form = "sort_with needs R.before in the form fn R.before(order R, a int, b int) -> bool"
        found = self.check(pre + call, "sort_with needs an order, and R.before is not declared. Declare fn R.before(order R, a int, b int) -> bool, which says whether a comes before b")
        self.assertEqual((found["file"], found["line"], found["column"]), ("main.pylos", 5, 1))
        for method in ("(a int, b int) -> bool => true", "(r *R, a int, b str) -> bool => true", "(r R, a str, b str) -> bool => true",
                       "(r R, a int, b int) -> int => 1", "(r R, a int) -> bool => true", "(r R, a int, b int, c int) -> bool => true",
                       "() -> bool => true", "[T](r R, a T, b T) -> int => 1", "[T, U](r R, a T, b T) -> bool => true"):
            with self.subTest(method=method):
                found = self.check(pre + "fn R.before" + method + call, form)
                self.assertEqual((found["file"], found["line"]), ("main.pylos", 5))
        for call, rule in (("fn less(a int, b int) -> bool => a < b\nsort_with(xs[..], less)", "To sort by a function, write sort_by(xs[..], less)"),
                           ("sort_with(xs[..], 3)", "sort_with takes a record with a method before, as in struct ByTotal { totals Map[str, int] }, found int"),
                           ("sort_with(xs[..], xs)", "found [3]int"), ("sort_with(xs[..], nope)", "unknown name 'nope'"),
                           ("sort_with(xs, R { n: 1 })", "Slice it with xs[..]"), ("sort_with(xs[..])", "'sort_with' expects 2 arguments, got 1"),
                           ("fn go[T](ys []T) { sort_with(ys, R { n: 1 }) }\ngo(xs[..])", "in go[int] needed at main.pylos:5")):
            with self.subTest(call=call):
                self.check(pre + call, rule)
        # The method can be in another file than the record, and only there.
        self.files(record="struct R { n int }", order="""import "std/sort"
import "record"
fn R.before(r R, a int, b int) -> bool => a * r.n < b * r.n
fn arrange(xs []int, n int) { sort_with(xs, R { n }) }""")
        show = "for x in xs { print(x) }\n"
        self.script('import "std/sort"\nimport "order"\nvar xs = [2, 3, 1]\narrange(xs[..], 1)\n' + show + "arrange(xs[..], -1)\n" + show, b"123321")
        # A program's own sort_with comes first.
        self.script('import "std/sort"\nfn sort_with(a int, b int) -> int => a + b\nprintln(sort_with(1, 2))', b"3\n")
        self.source.write_text(pre + "fn R.before(r R, a int, b int) -> bool { panic(\"no order\") }\nsort_with(xs[..], R { n: 1 })")
        self.assertEqual(self.invoke("main.pylos", status=1).stderr, b"main.pylos:4: panic: no order\n  called from main.pylos:5\n")

    def test_an_order_is_less_or_a_method_before(self):
        pre = "struct S { n int }\nlet a = S { n: 1 }\nvar xs = [a]\n"
        for call, name in (("min(a, a)", "min"), ("max(a, a)", "max"), ("clamp(a, a, a)", "clamp"), ("sort(xs[..])", "sort")):
            with self.subTest(call=call):
                found = self.check(pre + "\n" + call, f"{name} needs items that have an order, and S has none. Declare fn S.before(a S, b S) -> bool")
                self.assertEqual((found["line"], found["column"]), (5, 1))
                self.check(pre + "fn S.before(a S) -> bool => true\n" + call, f"{name} needs S.before in the form fn S.before(a S, b S) -> bool")
        for ty, value in (("bool", "true"), ("*S", "&s"), ("E", "E.A")):
            with self.subTest(ty=ty):
                self.check(f"struct S {{ n int }}\nenum E {{ A, B }}\nvar s = S {{ n: 1 }}\nlet m = min({value}, {value})", f"and {ty} has none. Declare fn {ty.strip('*')}.before(a {ty}, b {ty}) -> bool")
        self.check("let m = min([1][..], [2][..])", "[]int cannot have one")
        # In 1.0 the numbers of a program with this method sorted by <, and still do.
        self.script("fn int.before(a int, b int) -> bool => a > b\nvar xs = [2, 3, 1]\nsort(xs[..])\nfor x in xs { print(x) }\nprintln(max(1, 2))", b"1232\n")
        # The program itself keeps its <, and a Map does not guess which value is largest.
        before = pre + "fn S.before(a S, b S) -> bool => a.n < b.n\n"
        self.check(before + "println(a < a)", "operator '<' is not defined for S. Compare its fields")
        self.check(before + "own m Map[int, S] = Map.new()\nlet e = m.entries_by_value()", "Map.entries_by_value needs values that have an order, and S has none")
        self.source.write_text(before + "println(clamp(a, S { n: 3 }, S { n: 2 }).n)")
        self.assertIn(b"assertion failed: not (high < low), in clamp", self.invoke("main.pylos", status=1).stderr)

    def test_a_heap_needs_items_with_a_fitting_method(self):
        pre = 'import "std/heap"\nstruct S { n int }\n'
        make = "own h Heap[S] = Heap.new()\n"
        for call in ("push(S { n: 1 })", "pop()"):
            name = call[:call.index("(")]
            found = self.check(pre + make + "h." + call, f"Heap.{name} needs items that have an order, and S has none. Declare fn S.before(a S, b S) -> bool, which says whether a comes before b")
            self.assertEqual((found["file"], found["line"]), ("main.pylos", 4))
        for method in ("(a S) -> bool => true", "(a S, b S) -> int => 1", "(a *S, b *S) -> bool => true", "(a int, b int) -> bool => true"):
            with self.subTest(method=method):
                self.check(pre + "fn S.before" + method + "\n" + make + "h.push(S { n: 1 })", "Heap.push needs S.before in the form fn S.before(a S, b S) -> bool")
        for code, rule in (("own h Heap[int] = Heap.new()\nfn int.before(a int, b int) -> bool => a > b\nh.push(1)",
                            "a Heap orders int by <, and does not ask int.before. For another order, put the item in a struct that has the method"),
                           ("own h Heap[*S] = Heap.new()\nh.push(null)", "Declare fn S.before(a *S, b *S) -> bool"),
                           ("own h Heap[[]int] = Heap.new()\nh.push([1])", "[]int cannot have one. Put it in a struct with a method before"),
                           (make + "h.push(1)", "Declare fn S.before"), (make + "h.add(S { n: 1 })", "Use push"), (make + "let n = h.top()", "Use peek"),
                           ("own h Heap[str] = Heap.new()\narena { h.push(concat(\"a\")) }", "cannot store memory of the arena in h"),
                           ("own h Heap[str] = Heap.new()\nif true {\n    own s = concat(\"a\")\n    h.push(s)\n}", "'s' is freed")):
            with self.subTest(code=code):
                self.check(pre + code, rule)
        self.check("own h PriorityQueue[int] = Heap.new()", "unknown type 'PriorityQueue'. Write Heap")
        self.script('own h Heap[str] = Heap.new()\nh.push("b")\nh.push("a")\nprintln(h.pop() else "", len(h), h.peek() else "")', b"a1b\n")
        # Two files that order the same type in their own way each get what they declare.
        low = """import "s"
fn S.before(a S, b S) -> bool => a.n < b.n
fn lowest(xs []S) -> int {
    own h Heap[S] = Heap.new()
    for x in xs { h.push(x) }
    let first = h.pop() else return 0
    let same = min(xs[0], min(xs[1], xs[2]))
    assert(same == first)
    var ys = clone(xs)
    defer free(ys)
    sort(ys)
    assert(ys[0] == first)
    return first.n
}"""
        self.files(s="struct S { n int }", low=low, high=low.replace("a.n < b.n", "a.n > b.n").replace("lowest", "highest"))
        three = "([S { n: 2 }, S { n: 1 }, S { n: 3 }])"
        self.script(f'import "s"\nimport "low"\nimport "high"\nprintln(lowest{three}, highest{three})', b"13\n")
        self.files(caller=f'import "s"\nfn call() {{ println(min(S {{ n: 1 }}, S {{ n: 2 }}).n) }}')
        self.check('import "caller"\nimport "low"\ncall()', "'S.before' is in low.pylos. Add import \"low\"")
        # A program's own Heap comes first.
        self.script("""import "std/heap"
struct Heap { n int }
fn Heap.new(n int) -> Heap => Heap { n }
fn Heap.push(h *Heap, n int) { h.n += n }
var h = Heap.new(2)
h.push(3)
println(h.n)""", b"5\n")

    def test_sort_by_takes_only_a_fitting_function(self):
        pre = """import "std/list"
import "std/map"
import "std/sort"
struct Row { busy int }
fn busier(a Row, b Row) -> bool => a.busy > b.busy
fn less(a Row, b Row) -> int => a.busy - b.busy
fn points(a *Row, b *Row) -> bool => a.busy < b.busy
fn pair[A, B](a A, b B) -> bool => true
fn apply[F](f F) {}
let rows = alloc(Row, 2)
let keys = alloc(int, 2)
"""
        needs = "sort_by needs a function that says whether a comes before b, as in fn "
        no_name = "sort_by needs the name of a function that compares two items, as in sort_by(users, older)"
        for code, message in (
            ("sort_by(rows, less)", needs + "less(a Row, b Row) -> bool"), ("sort_by(rows, points)", needs + "points(a Row, b Row) -> bool"),
            ("sort_by(keys, busier)", needs + "busier(a int, b int) -> bool"), ("sort_by(rows, pair)", needs + "pair(a Row, b Row) -> bool"),
            ("sort_by(keys, rows)", no_name), ("sort_by(rows, busier(rows[0], rows[1]))", no_name),
            ("var m Map[int, int] = Map.new()\nsort_by(m, busier)", "expected a slice, found Map[int, int]. Pass m.entries(), a copy to free"),
            ("var m Map[int, int] = Map.new()\nsort_by(m.view(), busier)", "expected a slice, found MapView[int, int]. Pass m.entries(), a copy to free"),
            ("sort(rows)", "sort needs items that have an order, and Row has none. Declare fn Row.before(a Row, b Row) -> bool, which says whether a comes before b, or write sort_by(xs, first)"),
            ("sort_by(rows, busyer)", "unknown function 'busyer', did you mean 'busier'?"),
            ("var xs List[Row] = List.new()\nsort_by(xs, busier)", "expected a slice, found List[Row]. Slice it with xs[..]"),
            ("let f = busier", "unknown name 'busier', functions are not values. Call it, as in busier(...). To choose one while the program runs, match on an enum"),
            ("apply(busier)", "unknown name 'busier', functions are not values. Call it, as in busier(...). To choose one while the program runs, match on an enum"),
        ):
            with self.subTest(code=code):
                self.assertEqual(self.check(pre + code, message)["message"], message)
        self.script(pre + """fn sorted(rows []Row) {
    defer sort_by(rows, busier)
    join(spawn sort_by(rows, busier))
}
rows[1].busy = 2
sorted(rows)
println(rows[0].busy)
struct Name { text str }
fn Row.first(a Row, b Row) -> bool => a.busy < b.busy
fn Name.first(a Name, b Name) -> bool => a.text < b.text
fn order[T](xs []T) { sort_by(xs, T.first) }
var names = [Name { text: "b" }, Name { text: "a" }]
order(rows)
order(names[..])
println(rows[0].busy, names[0].text)""", b"2\n0a\n")

    def test_a_private_field_stays_in_its_file(self):
        self.files(bank="""struct Account { name str, _cents int }
struct Box[T] { _item T }
enum Coin { None, Some(_worth int), Fake(name str) }
fn Account.new(name str) -> Account => Account { name: name, _cents: 5 }
fn Account.cents(a Account) -> int => a._cents
fn Account.name_is(a Account, name str) -> bool => a.name == name
fn Box.new[T](item T) -> Box[T] => Box { _item: item }
fn Box.item[T](b Box[T]) -> T => b._item
fn coin() -> Coin => Coin.Some(2)
fn worth(c Coin) -> int => match c { Coin.Some => c._worth, _ => 0 }
""")
        start = 'import "bank"\nimport "std/list"\nimport "std/map"\nimport "std/text"\n'
        self.script(start + """var a = Account.new("x")
let b = a
a.name = "y"
println(a.name, b.name, b.cents(), Box.new(7).item(), worth(coin()), coin() == Coin.Some, worth(Coin.Fake("z")))
struct Own { rows List[int], by Map[str, int], out Builder, account Account }
var own = Own { rows: List.new(), by: Map.new(), out: Builder.new(), account: a }
own.rows.push(4)
own.by.set("k", 6)
own.out.add("hi")
println(own.rows[0], *own.by.at("k"), own.out.view(), own.account.name)""", b"yx572true0\n46hiy\n")
        pre = start + 'var a = Account.new("x")\nvar xs List[int] = List.new()\nlet m Map[int, int] = Map.new()\nlet b = Builder.new()\n'
        stays = "' stays in bank.pylos, because it starts with _"
        for code, message in (
            ("println(a._cents)", "'_cents" + stays + ". Call a.cents()"), ("a._cents = 1", "'_cents" + stays + ". Call a.cents()"),
            ("println(Box.new(1)._item)", "'_item" + stays + ". Call value.item()"),
            ("println(a.name_is)", "Account has no field 'name_is'. Call a.name_is(...)"), ("println(a.cent)", "Account has no field 'cent'"), ("println(a.cents)", "Account has no field 'cents'. Call a.cents()"),
            ('a = Account { name: "", _cents: 1 }', "only bank.pylos can make this Account, because its field '_cents' starts with _. Use Account.new()"),
            ('a = Account { name: "" }', "only bank.pylos can make this Account, because its field '_cents' starts with _. Use Account.new()"),
            ("let c = Coin.Some(1)", "only bank.pylos can make this Coin.Some, because its field '_worth' starts with _"),
            ("let c = coin()\nmatch c { Coin.Some => println(c._worth), _ => {} }", "'_worth" + stays),
            ("fn peek[T](x T) -> int => x._cents\nprintln(peek(a))", "'_cents" + stays + ". Call x.cents(), in peek[Account] needed at main.pylos:10"),
            ("println(a == a)", "operator '==' is not defined for Account. It has fields that only bank.pylos can see, because they start with _"),
            ("struct S { a Account }\nlet s = S { a }\nprintln(s == s)", "operator '==' is not defined for S. Its field 'a' has type Account, which has fields that only bank.pylos can see, because they start with _"),
            ("println(xs._count)", "'_count' stays in std/list, because it starts with _. Use len(xs), or xs.truncate(n) to keep the first n"),
            ("println(xs.count)", "List[int] has no field 'count'. Use len(xs), or xs.truncate(n) to keep the first n"), ("xs.items[0] = 1", "List[int] has no field 'items'. Use xs[..]"),
            ("println(len(m.entries))", "Map[int, int] has no field 'entries'. Call m.entries()"),
            ("println(m.count)", "Map[int, int] has no field 'count'. Use len(m)"), ("println(m[1])", "a Map has no index. Read with m.get(key), write with m.set(key, value) or count with *m.at(key) += 1"),
            ("println(len(b._bytes))", "'_bytes' stays in std/text, because it starts with _. Use b[..]"),
        ):
            with self.subTest(code=code):
                self.assertEqual(self.check(pre + code, message)["message"], message)

    def test_a_file_is_not_a_prefix(self):
        self.files(shapes="const SIDES = 4\nstruct Shape { n int }\nfn area() -> int => 1")
        for use in ("math.min(1, 2)", "shapes.area()", "shapes.SIDES"):
            self.check(f'import "std/math"\nimport "shapes"\nprintln({use})', f"is a file. Write its names alone, as in f(x)")
        self.check('import "shapes"\nfn f(x shapes.Shape) {}', "write a type alone")
        self.check('import "std/list"\nprintln(len(list))', "unknown name 'list'")
        self.script('import "shapes"\nlet shapes = Shape { n: 3 }\nprintln(shapes.n)', b"3\n")

    def test_generic_code_uses_the_names_of_its_own_file(self):
        self.files(lib="fn scale() -> int => 10\nfn twice[T](x T) -> int => x.size() * scale()\n"
                       "struct Box[T] { item T }\nfn Box.of[T](x T) -> Box[T] => Box { item: x }",
                   other="struct T { n int }\nstruct Box[T] { a T, b T }\nfn Box.size[T](b Box[T]) -> int => 3\n"
                         "fn pair() -> Box[int] => Box { a: 1, b: 2 }")
        code = 'import "lib"\nimport "other"\nstruct P { n int }\nfn P.size(p P) -> int => p.n\n'
        self.script(code + 'println(twice(P { n: 4 }), " ", twice(pair()))', b"40 30\n")
        found = self.check('import "lib"\nfn int.size(n int) -> int => n\nfn f() -> int => twice(4)', "is in main.pylos")
        self.assertIn("twice[int] needed at main.pylos:3", found["message"])

    def test_an_import_looks_only_for_pylos_files(self):
        for name in ("lib.pls", "v1.2.pylos"):
            (self.root / name).write_text("const answer = 42")
        for name in ("lib", "lib.pls"):
            found = self.check(f'import "{name}"\nprintln(answer)', "cannot import")
            self.assertEqual(found["message"], f"cannot import '{name}': there is no {name}.pylos")
        (self.root / "lib.pls").rename(self.root / "lib.pylos")
        for name in ("lib", "lib.pylos", "lib/.", "./lib/.", "lib.pylos/.", "lib/./.", "v1.2", "v1.2.pylos"):
            self.script(f'import "{name}"\nprintln(answer)', b"42\n")

    def test_exit_status_arguments_and_staged_output(self):
        self.source.write_text('fn main() -> int { println(argc(), ":", arg(0), "-", arg(1)); return 37 }')
        args = ["--help", "with spaces"]
        run = self.invoke("main.pylos", *args, status=37)
        self.assertEqual(run.stdout, b"2:--help-with spaces\n")
        name = "dir with spaces/program"
        self.invoke("build", "main.pylos", "-o", name)
        self.assertEqual(self.invoke(*args, exe=self.root / name, status=37).stdout, run.stdout)
        # A run passes on the same arguments as the built program, also a --.
        for given in (("--", "a"), ("-", "--")):
            expected = self.invoke(*given, exe=self.root / name, status=37).stdout
            self.assertEqual(expected, "2:{}-{}\n".format(*given).encode())
            for command in ((), ("run", "--release")):
                self.assertEqual(self.invoke(*command, "main.pylos", *given, status=37).stdout, expected)
        self.invoke("build", "main.pylos", "-o", name, status=1, CC="missing-pylos-cc")
        self.assertEqual(self.invoke(*args, exe=self.root / name, status=37).stdout, run.stdout)
        alias = self.root / "link"
        alias.symlink_to(self.source)
        for dest in ("main.pylos", "link"):
            failed = self.invoke("emit-c", "main.pylos", "-o", dest, status=1)
            self.assertIn(b"refusing to overwrite", failed.stderr)
        self.assertFalse(list(self.root.rglob(".pylos-*")))

    def test_a_status_that_does_not_fit_is_an_error(self):
        message = "exit status {} is outside 0..=255. Return 1 for a failure".format
        self.check("exit(300)", "exit status 300 is outside 0..=255. Write exit(1) for a failure")
        self.source.write_text("exit(argc() - 1)")
        self.assertEqual(self.invoke("main.pylos", status=1).stderr, b"main.pylos:1: runtime error: exit status -1 is outside 0..=255. Write exit(1) for a failure\n")
        for ty in ("int", "i32"):
            self.source.write_text(f"fn status(n {ty}) -> {ty} => n * 256\nfn main() -> {ty} {{\n    println(1)\n    return status(argc() as {ty} - 1)\n}}")
            for mode in ("--debug", "--release", "--sanitize"):
                for args, value in (((), -256), (("a", "b"), 256)):
                    failed = self.invoke("run", mode, "main.pylos", *args, status=1)
                    self.assertEqual((failed.stdout, failed.stderr), (b"1\n", f"main.pylos:4: runtime error: {message(value)}\n".encode()))
                self.invoke("run", mode, "main.pylos", "a")
            for value in (256, -1):
                self.check(f"fn main() -> {ty} => {value}", message(value))
        # Only the main that starts the program has a status.
        self.check("fn f() -> int => 256\nfn main() -> int => 255")

    def test_output_failure_keeps_a_failing_status(self):
        self.source.write_text('import "std/text"\nfn main() -> int { println(1); return (arg(0).to_int() else 1) }')
        self.invoke("build", "main.pylos")
        for status, expected in ((0, 1), (2, 2), (255, 255), (37, 37)):
            with open(os.devnull, "rb") as sink:
                out = subprocess.run([self.root / "build/main", str(status)], stdout=sink, stderr=subprocess.PIPE)
            self.assertEqual(out.returncode, expected)
            self.assertIn(b"cannot write standard output", out.stderr)

    def test_cached_runs_follow_every_input(self):
        def entries():
            return sorted(self.cache.glob("run-*"))
        lib = self.root / "lib.pylos"
        lib.write_text("fn answer() -> int => 1")
        self.source.write_text('import "lib"\nprintln(answer(), " ", argc())')
        self.assertEqual(self.invoke("main.pylos").stdout, b"1 0\n")
        entry, = entries()
        built = (entry / "program").stat().st_ino
        # A hit must not need a compiler, and arguments are not part of the key.
        self.assertEqual(self.invoke("main.pylos", "x", "--y").stdout, b"1 2\n")
        self.assertEqual((entry / "program").stat().st_ino, built)
        self.assertEqual(len(entries()), 1)
        lib.write_text("fn answer() -> int => 2")
        self.assertEqual(self.invoke("main.pylos").stdout, b"2 0\n")
        self.assertEqual(self.invoke("run", "--release", "main.pylos").stdout, b"2 0\n")
        self.assertEqual(len(entries()), 3)
        self.invoke("main.pylos", CC="missing-pylos-cc", status=1)
        self.assertEqual(len(entries()), 3)
        # Another compiler earlier on PATH is a different toolchain.
        tools = self.root / "tools"
        tools.mkdir()
        cc = "cc"
        if sys.platform == "darwin":
            cc = "env DEVELOPER_DIR=/Library/Developer/CommandLineTools xcrun --sdk macosx cc"
            if not Path("/Library/Developer/CommandLineTools/usr/bin/clang").exists():
                cc = "xcrun --sdk macosx cc"
        (tools / "pylos-test-cc").write_text(f'#!/bin/sh\nexec {cc} "$@"\n')
        (tools / "pylos-test-cc").chmod(0o755)
        other = self.root / "other"
        for place in (tools, other):
            if place == other:
                tools.rename(other)
            self.invoke("main.pylos", CC="pylos-test-cc", PATH=f"{place}:{os.environ['PATH']}")
        self.assertEqual(len(entries()), 5)
        self.assertEqual(self.cache.stat().st_mode & 0o777, 0o700)
        # A colliding, truncated or incomplete entry is rebuilt, never trusted.
        lib.write_text("fn answer() -> int => 1")
        (entry / "key").write_bytes(b"another program")
        self.assertEqual(self.invoke("main.pylos").stdout, b"1 0\n")
        self.assertNotEqual((entry / "program").stat().st_ino, built)
        whole = (entry / "program").read_bytes()
        for damage in (None, b"", b"echo wrong", whole[:-100], b"#" * len(whole)):
            (entry / "program").unlink()
            if damage is not None:
                (entry / "program").write_bytes(damage)
                (entry / "program").chmod(0o755)
            self.assertEqual(self.invoke("main.pylos").stdout, b"1 0\n")
            self.assertEqual((entry / "program").stat().st_size, len(whole))
        # The cache is optional.
        blocked = self.root / "file"
        blocked.write_text("")
        for place in ("off", str(blocked), str(blocked / "nested")):
            self.assertEqual(self.invoke("main.pylos", PYLOS_CACHE=place).stdout, b"1 0\n")
        self.assertEqual(len(entries()), 5)
        self.assertFalse(list(self.cache.glob(".pylos-*")))

    def test_pruning_only_touches_old_entries_it_named(self):
        self.cache.mkdir(parents=True)
        old = [self.cache / name for name in ("run-0123456789abcdef", ".pylos-abcdef", "heap-0123456789abcdef")]
        keep = [self.cache / name for name in ("run-fedcba9876543210", "photos", "run-2024-01-01-batch", "run-0000000000000000")]
        for path in old + keep:
            path.mkdir()
        (old[0] / "key").touch()
        (old[2] / "key").touch()
        for path in old + keep[1:]:
            os.utime(path, (0, 0))
        self.source.write_text("println(1)")
        self.invoke("main.pylos")
        self.assertEqual([p.exists() for p in old + keep], [False] * 3 + [True] * 4)
        # Looking again waits until the next day. Other names are not ours.
        other = self.cache.parent / "pruned-photos"
        other.mkdir()
        stamp, = self.cache.parent.glob("pylos-pruned-*")
        old[1].mkdir()
        os.utime(old[1], (0, 0))
        for day, kept in ((stamp.name, True), ("pylos-pruned-1", False)):
            stamp = stamp.rename(stamp.with_name(day))
            self.source.write_text(f'println("{day}")')
            self.invoke("main.pylos")
            self.assertEqual(old[1].exists(), kept)
        self.assertTrue(other.is_dir())
        self.assertEqual(len(list(self.cache.parent.glob("pylos-pruned-*"))), 1)

    def test_programs_share_the_runtime_in_their_keys(self):
        def run(n, *flags):
            self.source.write_text(f"println({n})")
            self.assertEqual(self.invoke("run", *flags, "main.pylos").stdout, f"{n}\n".encode())
        run(1)
        common, = self.cache.glob("runtime-*")
        whole = common.read_bytes()
        run(2)
        first, second = self.cache.glob("run-*")
        for entry in (first, second):
            self.assertTrue((entry / "runtime").samefile(common))
            self.assertLess((entry / "key").stat().st_size, 4096)
        self.assertGreater(len(whole), 100_000)
        # An optimized program has less of it. A build with other text in it is another program.
        run(1, "--release")
        self.assertEqual(len(list(self.cache.glob("runtime-*"))), 2)
        # Each entry is compared with all of the runtime, so damage costs a build and no more.
        for damage in (b"", whole[:-1], b"/" + whole[1:], whole + b"\n"):
            common.write_bytes(damage)
            for n in (1, 2, 3):
                run(n)
            for entry in self.cache.glob("run-*"):
                self.assertIn((entry / "runtime").read_bytes()[:100], [path.read_bytes()[:100] for path in self.cache.glob("runtime-*")])
            self.assertEqual(common.read_bytes(), whole)
        common.unlink()
        run(4)
        self.assertEqual(common.read_bytes(), whole)

    def cached(self):
        """The kilobytes of the entries, with each file counted once."""
        files = {}
        for path in [self.cache, *self.cache.rglob("*")]:
            at = path.lstat()
            files[at.st_ino] = at.st_blocks // 2
        return sum(files.values())

    def test_the_cache_keeps_what_was_used_last(self):
        def run(n, **env):
            self.source.write_text(f"println({n})")
            self.assertEqual(self.invoke("main.pylos", **env).stdout, f"{n}\n".encode())
            return max(self.cache.glob("run-*"), key=lambda path: path.stat().st_mtime_ns)
        counted = self.cache.parent / "pylos-size"
        first = run(0)
        self.assertEqual(int(counted.read_text()), self.cached() - self.cache.stat().st_blocks // 2)
        for n in range(1, 40):
            entry = run(n, PYLOS_CACHE_MB="1")
            self.assertTrue(entry.exists())
            self.assertLessEqual(self.cached(), 1024 + 16)
            self.assertLessEqual(int(counted.read_text()), 1024)
            # A run that starts an entry uses it.
            self.assertEqual(run(0), first)
        self.assertGreater(len(list(self.cache.glob("run-*"))), 4)
        # Without a count, or with one that makes no sense, the next build looks.
        for again, text in enumerate((None, "", "-5", "9" * 30, "x"), 100):
            counted.unlink()
            if text is not None:
                counted.write_text(text)
            run(again)
            self.assertAlmostEqual(int(counted.read_text()), self.cached(), delta=16)
        # Nor does anything else of that name stop a script.
        for again, make in enumerate((Path.mkdir, os.mkfifo, lambda path: (path.mkdir(), (path / "x").touch()),
                                      lambda path: path.symlink_to("missing")), 200):
            if counted.is_dir():
                counted.rmdir()
            else:
                counted.unlink()
            make(counted)
            run(again)
            run(again + 100)
            if counted.is_dir():
                (counted / "x").unlink()
            else:
                self.assertAlmostEqual(int(counted.read_text()), self.cached(), delta=16)
        # The entry that a run needs stays, however small the limit.
        last = run(1000, PYLOS_CACHE_MB="0")
        self.assertEqual(list(self.cache.glob("run-*")), [last])
        self.assertEqual(len(list(self.cache.glob("runtime-*"))), 1)
        # Anything but a number means the default.
        for n, limit in enumerate(("", "many", "-1", "1.5")):
            run(2000 + n, PYLOS_CACHE_MB=limit)
        self.assertEqual(len(list(self.cache.glob("run-*"))), 5)

    def test_a_full_cache_does_not_stop_a_script(self):
        self.source.write_text("println(7)")
        script = """mount -t tmpfs -o size=6m tmpfs cache && mount -t tmpfs -o size=100k tmpfs small || exit 77
for free in 0 50 100 140 400 1000 3000 5000; do
    rm -rf cache/*
    mkdir cache/programs
    head -c $((6144 - free))k /dev/zero > cache/fill
    PYLOS_CACHE=cache "$0" main.pylos || exit 1
done
ls cache/programs | grep -c run-
rm -rf cache/*
head -c 6144k /dev/zero > cache/fill
PYLOS_CACHE=cache TMPDIR="$PWD/small" "$0" main.pylos && exit 1
cat /dev/zero > small/fill
TMPDIR="$PWD/small" "$0" build main.pylos -o main && exit 1
"$0" build main.pylos -o small/main
"""
        for name in ("cache", "small"):
            (self.root / name).mkdir(exist_ok=True)
        if not shutil.which("unshare"):
            self.skipTest("needs a disk of its own")
        result = subprocess.run(["unshare", "-rm", "/bin/sh", "-c", script, PYLOS], cwd=self.root, capture_output=True, text=True, timeout=120)
        if "7" not in result.stdout:
            self.skipTest("needs a disk of its own: " + result.stderr)
        tail = result.stderr
        self.assertEqual((result.returncode, result.stdout), (1, "7\n" * 8 + "1\n"), tail)
        self.assertIn("there is no room to build the program in", tail)
        self.assertIn("or PYLOS_CACHE to", tail)
        self.assertIn(f"there is no room to build the program in '{self.root.resolve()}/small'. Set TMPDIR to a folder on another disk\n", tail)
        self.assertIn("The program is built where it is written, so write it to another disk\n", tail)

    def test_parallel_runs_keep_a_small_cache_within_its_limit(self):
        random = Random(5)
        for i in range(40):
            body = "" if i % 3 else f"let xs = alloc(int, {i + 1})\nxs[{i}] = 1\nfree(xs)\n"
            (self.root / f"p{i}.pylos").write_text(f"{body}println({i}, arg(0))\ntest \"t\" {{ assert({i} >= 0) }}\n")
        def run(turn):
            i = random.randrange(40) if turn % 4 else turn % 3
            if turn % 10 == 9:
                return i, self.invoke("test", f"p{i}.pylos", PYLOS_CACHE_MB="1").stdout, b"1 passed\n"
            flags = ["--release"] if turn % 7 == 6 else []
            result = self.invoke("run", *flags, f"p{i}.pylos", str(turn), PYLOS_CACHE_MB="1")
            self.assertEqual(result.stderr, b"")
            return i, result.stdout, f"{i}{turn}\n".encode()
        with concurrent.futures.ThreadPoolExecutor(12) as pool:
            for i, printed, wanted in pool.map(run, range(200)):
                self.assertEqual(printed, wanted, i)
        self.assertLessEqual(self.cached(), 1024 + 16)
        self.assertFalse(list(self.cache.glob(".pylos-*")))

    def test_missing_foreign_functions_are_link_errors(self):
        self.source.write_text("extern fn pylos_missing() -> i32\nprintln(pylos_missing())")
        for command in ("run", "build"):
            self.assertIn(b"pylos_missing", self.invoke(command, "main.pylos", status=1).stderr)

    @unittest.skipUnless(sys.platform == "darwin" and "CC" not in os.environ, "Apple's default compiler")
    def test_a_selected_developer_directory_is_honoured(self):
        self.source.write_text("println(1)")
        selected = subprocess.run(["xcode-select", "-p"], check=True, capture_output=True, text=True).stdout.strip()
        self.assertEqual(self.invoke("main.pylos", DEVELOPER_DIR=selected).stdout, b"1\n")
        self.source.write_text("println(2)")
        # For a directory that exists, macOS would open a window that offers to install tools.
        self.invoke("main.pylos", DEVELOPER_DIR=str(self.root / "missing"), status=1)

    @unittest.skipUnless(os.access("/Library/Developer/CommandLineTools/usr/bin/clang", os.X_OK), "Apple's command line tools")
    def test_the_default_compiler_is_run_directly(self):
        # An empty PATH hides xcrun, so only a compiler named in full can run.
        (self.root / "empty").mkdir()
        self.source.write_text("println(1)")
        env = {name: value for name, value in os.environ.items() if name not in ("CC", "SDKROOT", "DEVELOPER_DIR")}
        env.update(PATH=str(self.root / "empty"), PYLOS_CACHE=str(self.cache.parent))
        # Apple's python3 and make name the SDK of these tools for what they start.
        for more in ({}, {"SDKROOT": "/Library/Developer/CommandLineTools/SDKs/MacOSX.sdk"}):
            with self.subTest(more=more):
                result = subprocess.run([PYLOS, "main.pylos"], cwd=self.root, capture_output=True, env={**env, **more}, timeout=45)
                self.assertEqual((result.returncode, result.stdout, result.stderr), (0, b"1\n", b""))

    def test_help_lists_every_command(self):
        listed = re.findall(r"^  pylos ([a-z][a-z-]*) ", self.invoke("--help").stdout.decode(), re.M)
        self.assertEqual(sorted(set(listed)), ["build", "check", "doc", "emit-c", "fmt", "guide", "run", "test"])
        for name in listed:
            self.assertTrue(self.invoke("help", name).stdout.startswith(b"pylos "), name)

    def test_a_signal_during_a_build_leaves_nothing_behind(self):
        # A C compiler that says when it runs and then takes its time. It is one
        # process, because a shell ignores an interrupt while it starts another.
        cc = self.root / "cc"
        cc.write_text('#!/bin/sh\necho x > "$0.started"\nexec sleep 20\n')
        cc.chmod(0o755)
        started = self.root / "cc.started"
        self.source.write_text('test "x" {}')
        folder = self.root / "stage"
        folder.mkdir()
        away = {"PYLOS_CACHE": "off", "TMPDIR": str(folder)}
        commands = [(["build", "main.pylos", "-o", "stage/main"], {}), (["main.pylos"], away),
                    (["test", "--json", "main.pylos"], away), (["main.pylos"], {"PYLOS_CACHE": str(folder)})]
        def stop(command, more, send, number, group=True):
            started.unlink(missing_ok=True)
            env = {**os.environ, "PYLOS_CACHE": str(self.cache.parent), "CC": str(cc), **more}
            run = subprocess.Popen(command, cwd=self.root, env=env, start_new_session=True,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            deadline = time.monotonic() + 30
            while not started.exists() and time.monotonic() < deadline:
                time.sleep(0.01)
            send(run.pid, number)
            out = run.communicate(timeout=10)
            self.assertEqual((run.returncode, *out), (-number, b"", b""))
            self.assertEqual([str(path) for path in folder.rglob(".pylos-*")], [])
        for command, more in commands:
            for number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
                with self.subTest(command=command, number=number):
                    stop([PYLOS, *command], more, os.killpg, number)
        # A signal to the driver alone reaches the C compiler too.
        stop([PYLOS, "build", "main.pylos", "-o", "stage/main"], {}, os.kill, signal.SIGTERM)

    def test_a_signal_reaches_a_program_outside_the_cache(self):
        folder = self.root / "stage"
        folder.mkdir()
        self.source.write_text("""import "std/io"
extern fn getpid() -> i32
extern fn signal(number i32, action *byte) -> *byte
extern fn exit(status i32)
if argc() > 0 { signal(2, 1 as *byte) }
println(getpid())
assert(io_flush())
sleep(match argc() { 0 => 20.0, _ => 1.0 })
exit(7)
""")
        env = {**os.environ, "PYLOS_CACHE": "off", "TMPDIR": str(folder)}
        for args, send, number, status in [([], os.killpg, signal.SIGINT, -signal.SIGINT), ([], os.kill, signal.SIGINT, -signal.SIGINT),
                                           ([], os.kill, signal.SIGTERM, -signal.SIGTERM), (["ignore"], os.killpg, signal.SIGINT, 7)]:
            with self.subTest(args=args, send=send.__name__, number=number):
                run = subprocess.Popen([PYLOS, "main.pylos", *args], cwd=self.root, env=env, start_new_session=True,
                                       stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                child = int(run.stdout.readline())
                send(run.pid, number)
                self.assertEqual((*run.communicate(timeout=10), run.returncode), (b"", b"", status))
                with self.assertRaises(ProcessLookupError):
                    os.kill(child, 0)
                self.assertEqual(list(folder.iterdir()), [])

    def test_messages_about_files_and_the_c_compiler_say_what_to_do(self):
        folder = self.root / "folder"
        folder.mkdir()
        for command in (["check"], ["fmt", "--check"], []):
            for path, message in (("folder", "This is a directory. Name a file in it"), ("absent.pylos", "No such file. Check the path")):
                with self.subTest(command=command, path=path):
                    self.assertEqual(self.invoke(*command, path, status=1).stderr.decode(), f"{path}: {message}\n")
        self.source.write_text("println(1)")
        for command in ("run", "build"):
            self.assertEqual(self.invoke(command, "main.pylos", status=1, CC="nosuchcc").stderr.decode(),
                             "could not start the C compiler 'nosuchcc'. Install one, or set CC to the command to use\n")

    def test_odd_environment_values_do_not_break_a_build(self):
        self.source.write_text("println(1)")
        odd = self.root / 'a "b'
        odd.mkdir()
        for more in ({"PYLOS_CACHE": "off", "TMPDIR": ""}, {"PYLOS_CACHE": "off", "TMPDIR": str(odd)}, {"PYLOS_CACHE": str(odd)}):
            with self.subTest(more=more):
                self.assertEqual(self.invoke("main.pylos", **more).stdout, b"1\n")
        self.assertEqual([path.name for path in odd.glob(".pylos-*")], [])

    def test_concurrent_first_runs_share_one_entry(self):
        self.source.write_text("println(arg(0))")
        env = {**os.environ, "PYLOS_CACHE": str(self.cache.parent)}
        runs = [subprocess.Popen([PYLOS, "main.pylos", str(i)], cwd=self.root, env=env,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE) for i in range(12)]
        def finish():
            for i, run in enumerate(runs):
                self.assertEqual((*run.communicate(timeout=45), run.returncode), (f"{i}\n".encode(), b"", 0))
            self.assertEqual(len(list(self.cache.glob("run-*"))), 1)
            # Beside it there is only the runtime, and a heap where Pylos did not bring that.
            self.assertIn(sorted(path.name.split("-")[0] for path in self.cache.iterdir()), (["run", "runtime"], ["heap", "run", "runtime"]))
        finish()
        # Repairing a damaged entry must not disturb a run that just started it.
        for name in ("key", "program", "runtime", "key"):
            entry, = self.cache.glob("run-*")
            (entry / name).unlink()
            runs = [subprocess.Popen([PYLOS, "main.pylos", str(i)], cwd=self.root, env=env,
                                     stdout=subprocess.PIPE, stderr=subprocess.PIPE) for i in range(12)]
            finish()

    def test_programs_share_one_heap_that_repairs_itself(self):
        # Only the heap that a plain cc needs comes with Pylos.
        env = {**os.environ, "PYLOS_CACHE": str(self.cache.parent), "CC": "cc"}
        edits = iter(range(100, 200))
        def run():
            """Start new programs at once, which all need the heap."""
            edit = next(edits)
            for i in range(8):
                (self.root / f"{i}.pylos").write_text(f"let a = alloc(int, 1)\na[0] = {i}\nprintln(a[0], {edit})\nfree(a)\n")
            runs = [subprocess.Popen([PYLOS, f"{i}.pylos"], cwd=self.root, env=env, stdout=subprocess.PIPE,
                                     stderr=subprocess.PIPE) for i in range(8)]
            for i, one in enumerate(runs):
                self.assertEqual((*one.communicate(timeout=45), one.returncode), (f"{i}{edit}\n".encode(), b"", 0))
            self.assertFalse(list(self.cache.glob(".pylos-*")))
            entry, = self.cache.glob("heap-*")
            return entry
        entry = run()
        whole = (entry / "heap.o").read_bytes()
        built = (entry / "heap.o").stat().st_ino
        self.assertEqual((run() / "heap.o").stat().st_ino, built)
        for damage in (None, b"", whole[:-100]):
            (entry / "heap.o").unlink()
            if damage is not None:
                (entry / "heap.o").write_bytes(damage)
            self.assertEqual((run() / "heap.o").read_bytes(), whole)
        (entry / "key").write_bytes(b"another heap")
        self.assertEqual((run() / "heap.o").read_bytes(), whole)
        # Threads need a heap of their own. Optimized programs need none.
        self.source.write_text("fn f() {}\njoin(spawn f())")
        self.invoke("run", "--release", "main.pylos", CC="cc")
        self.assertEqual(len(list(self.cache.glob("heap-*"))), 1)
        self.invoke("main.pylos", CC="cc")
        self.assertEqual(len(list(self.cache.glob("heap-*"))), 2)
        self.assertRegex(self.invoke("0.pylos", PYLOS_CACHE="off").stdout, b"^01..\n$")

    def compilers(self):
        """A cc and a clang for PATH that log their names and arguments."""
        log = self.root / "log"
        both = []
        for name in ("cc", "clang"):
            file = self.root / "bin" / name
            file.parent.mkdir(exist_ok=True)
            file.write_text(f'#!/bin/sh\necho {name} "$@" >> {log}\nexec {shutil.which(name) or shutil.which("cc")} "$@"\n')
            file.chmod(0o755)
            both.append(file)
        return log, *both

    @unittest.skipUnless(sys.platform == "linux", "macOS has one compiler")
    def test_clang_compiles_checked_runs(self):
        log, cc, clang = self.compilers()
        plain = {name: value for name, value in os.environ.items() if name != "CC"}
        edits = iter(range(100, 200))
        def used(*command, edit=True, **env):
            """The compilers that a command starts, in turn."""
            log.write_text("")
            if edit:
                self.source.write_text(f"println({next(edits)})\ntest \"a\" {{ assert(true) }}\n")
            result = subprocess.run([PYLOS, *command, "main.pylos"], cwd=self.root, capture_output=True, timeout=45, env={
                **plain, "PATH": f"{cc.parent}:{os.environ['PATH']}", "PYLOS_CACHE": str(self.cache.parent), **env})
            self.assertEqual(result.returncode, 0, result.stderr)
            return [line.split()[0] for line in log.read_text().splitlines()], result.stderr
        for command in (["run"], ["run", "--debug"], ["run", "--leaks"], ["test"]):
            self.assertEqual(used(*command), (["clang"], b""))
        for command in (["run", "--release"], ["build"], ["run", "--sanitize"], ["test", "--release"], ["run", "--checked"], ["test", "--checked"]):
            self.assertEqual(used(*command), (["cc"], b""))
        # Its heap comes from the compiler that links it, as the program is for others.
        self.assertEqual(used("build", "--checked"), (["cc", "cc"], b""))
        # CC always wins. It compiles a heap once.
        self.assertEqual(used("run", CC=str(cc)), (["cc", "cc"], b""))
        self.assertEqual(used("run", CC=str(cc)), (["cc"], b""))
        # A clang that does not work is tried once.
        clang.write_text(f"#!/bin/sh\necho clang >> {log}\necho no headers >&2\nexit 1\n")
        self.assertEqual(used("run"), (["clang", "cc", "cc"], b"no headers\n"))
        self.assertEqual(used("run", edit=False)[1], b"")
        self.assertEqual(used("run"), (["cc"], b""))

    @unittest.skipUnless(sys.platform == "linux", "the heap is part of pylos on Linux")
    def test_pylos_carries_the_heap_of_checked_runs(self):
        whole = PYLOS.read_bytes()
        mark = whole[-42:]
        self.assertEqual(mark[:10], b"pylos-heap")
        size = int(mark[26:], 16)
        log, cc, _ = self.compilers()
        plain = {name: value for name, value in os.environ.items() if name != "CC"}
        edits = iter(range(100, 200))
        def run(pylos, code, *flags, **env):
            log.write_text("")
            edit = next(edits)
            self.source.write_text(f"{code}\nlet a = alloc(int, 1)\nprintln(a[0] + {edit})\nfree(a)\n")
            result = subprocess.run([pylos, "run", *flags, "main.pylos"], cwd=self.root, capture_output=True, timeout=45, env={
                **plain, "PATH": f"{cc.parent}:{os.environ['PATH']}", "PYLOS_CACHE": str(self.cache.parent), **env})
            self.assertEqual((result.stdout, result.returncode), (f"{edit}\n".encode(), 0), result.stderr)
            return len(log.read_text().splitlines())
        threads = "fn f() {}\njoin(spawn f())"
        for code in ("", threads):
            self.assertEqual(run(PYLOS, code), 1)
            self.assertEqual(run(PYLOS, code, PYLOS_CACHE="off"), 1)
        self.assertFalse(list(self.cache.glob("heap-*")))
        # Another C compiler, or another setting for it, compiles a heap of its own.
        self.assertEqual(run(PYLOS, "", CC=str(cc)), 2)
        self.assertEqual(run(PYLOS, "", CPATH=str(self.root)), 2)
        # A copy without the heaps, as strip leaves it, or with one that does not link still runs.
        # The cache then has a heap for the next program.
        other = self.root / "other"
        for contents, first in ((whole[:-1], 2), (whole[:-42 - size] + bytes(size) + mark, 3)):
            shutil.rmtree(self.cache)
            other.write_bytes(contents)
            other.chmod(0o755)
            self.assertEqual([run(other, threads) for _ in range(2)], [first, 1])

    def test_stopping_a_script_stops_its_program(self):
        self.source.write_text('import "std/io"\nlet _ = io_write("ready", "")\nsleep(3.0)\nlet _ = io_write("survived", "")')
        env = {**os.environ, "PYLOS_CACHE": str(self.cache.parent)}
        run = subprocess.Popen([PYLOS, "main.pylos"], cwd=self.root, env=env)
        deadline = time.monotonic() + 30
        while not (self.root / "ready").exists():
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.02)
        run.terminate()
        self.assertEqual(run.wait(timeout=5), -signal.SIGTERM)
        time.sleep(3.2)
        self.assertFalse((self.root / "survived").exists())

    def test_numbers_print_exactly(self):
        self.script('''let narrow f32 = 0.1
let low = -9223372036854775808
let high uint = 18446744073709551615
let small i8 = -128
println(0.1 + 0.2, " ", 1.0 / 3.0, " ", narrow, " ", 2.5, " ", 4.0, " ", 1e300, " ", -0.0)
println(low, " ", high, " ", small, " ", 0, " ", 'a' as int)''',
                    b"0.30000000000000004 0.3333333333333333 0.1 2.5 4 1e+300 -0\n"
                    b"-9223372036854775808 18446744073709551615 -128 0 97\n")

    def test_numbers_print_like_c(self):
        random = Random(1)
        tens = [10.0 ** i for i in range(-7, 24)]
        values = [0.0, -0.0, 0.5, 1.5, 2.5, 5e-324, 1.7976931348623157e308, 999999999999999.5]
        values += [math.nextafter(x, to) for x in tens + [2.0 ** i for i in range(-15, 60)] for to in (0, x, math.inf)]
        values += [random.uniform(-1, 1) * random.choice(tens) for _ in range(2000)]
        values += [random.randrange(10 ** random.randint(1, 15)) / random.choice(tens[7:]) for _ in range(1000)]
        values += [random.randrange(-2 ** 40, 2 ** 40) / 2 ** random.randint(1, 40) for _ in range(1000)]
        def shortest(x, first, last, same):
            return next(s for s in (f"{x:.{n}g}" for n in range(first, last + 1)) if same(float(s)) == x)
        def narrow(x):
            return struct.unpack("f", struct.pack("f", x))[0]
        expected = []
        for i, x in enumerate(values):
            line = [shortest(x, 15, 17, float), f"{x:.{i % 40}f}"]
            if abs(x) < 1e38:
                line.append(shortest(narrow(x), 6, 9, narrow))
            expected.append(" ".join(line))
        self.source.write_text("""import "std/io"
import "std/text"
let s = io_read(arg(0)) else { panic("no input") }
var i = 0
var rows = s.lines()
while let row = rows.next() {
    let x = row.to_float() else { panic(row) }
    print(x, " ", fixed(x, i % 40))
    if x.abs_below(1e38) { print(" ", x as f32) }
    println()
    i += 1
}
fn float.abs_below(x float, limit float) -> bool => x < limit and x > -limit
""")
        (self.root / "numbers").write_text("\n".join(map(repr, values)))
        for mode in ("--debug", "--release"):
            found = self.invoke("run", mode, "main.pylos", "numbers").stdout.decode().splitlines()
            self.assertEqual(found, expected)

    def test_reading_lines_from_standard_input(self):
        code = '''import "std/io"
print("> ")
while let line = io_read_line() {
    print("[", line, "]")
    free(line)
}
println(io_read_line() == none)'''
        self.source.write_text(code)
        self.invoke("build", "main.pylos")
        long = b"x" * 1000
        for data, lines in ((b"", []), (b"\n", [b""]), (b"a\r\n\nb", [b"a", b"", b"b"]), (b"\0\r\n\xff\r", [b"\0", b"\xff\r"]),
                            (long + b"\n" + long, [long, long])):
            expected = b"> " + b"".join(b"[" + line + b"]" for line in lines) + b"true\n"
            self.assertEqual(self.invoke(exe=self.root / "build/main", data=data).stdout, expected)

    def test_text_that_only_looks_like_a_placeholder_prints(self):
        self.script('''println("{}")
println("{}", ",")
println("{\\"a\\": {}", 1)
println("{} of {}", 1)
println("100% ", 5, " 50%discount")
println("http://x/?q%3d", 7)
println("a%2f 50%d", 7)
println("%used ", 7)
println("caf%c3%a9?id=", 7)
println("%i = load ", 7)
println("fn main() {}\\n", 7)
println("{:id ", 7)
println("a", "{}", 1)
fn pad(n int, width int) -> str => "mine"
println(pad(1, 2))
''', b'{}\n{},\n{"a": {}1\n{} of {}1\n100% 5 50%discount\nhttp://x/?q%3d7\na%2f 50%d7\n%used 7\ncaf%c3%a9?id=7\n%i = load 7\nfn main() {}\n7\n{:id 7\na{}1\nmine\n')

    def test_reading_a_file_starts_where_the_stream_is(self):
        self.source.write_text('''import "std/io"
let s = io_read("/dev/stdin") else { panic("unreadable") }
println(len(s))''')
        self.invoke("build", "main.pylos")
        for size in (0, 1, 4095, 4096, 4097, 100000):
            (self.root / "input").write_bytes(b"x" * size)
            self.assertEqual(self.invoke(exe=self.root / "build/main", data=b"x" * size).stdout, f"{size}\n".encode())
            with open(self.root / "input", "rb", buffering=0) as stream:
                skipped = len(stream.read(10))
                out = subprocess.run([self.root / "build/main"], stdin=stream, capture_output=True, check=True).stdout
            # Linux opens the file behind /dev/stdin again, from the start.
            self.assertIn(int(out), (size - skipped, size) if sys.platform == "linux" else (size - skipped,))

    @unittest.skipUnless(sys.platform == "darwin", "Apple's headers")
    def test_runtime_declarations_match_apple_headers(self):
        declared, code = "", "#include <stddef.h>\n"
        for name in ("pylos.h", "test.h", "arena.h"):
            part, rest = (ROOT / "runtime" / name).read_text().split("!defined(PY_ASAN)\n")[1].split("#else\n", 1)
            declared += part
            code = "\n".join(re.findall("^#(?:define _X|include).*", rest, re.M)) + "\n" + code
        # Give each structure a second name and compare the layouts.
        pattern = re.compile(r"^(?:typedef )?struct (\w*) ?\{ (.*) \} ?(\w*);\n", re.M)
        self.assertEqual(len(pattern.findall(declared)), 9)
        for tag, fields, alias in pattern.findall(declared):
            real, copy = alias or f"struct {tag}", f"struct mine_{alias or tag}"
            names = [a or b for a, b in re.findall(r"\b(\w+)(?:\[\d+\])?;|\(\*(\w+)\)", fields)]
            names = [name for name in names if name not in ("si_from", "si_rest")]
            for name in names:
                code += f"enum {{ {alias or tag}_{name} = offsetof({real}, {name}) }};\n#undef {name}\n"
            code += f"{copy} {{ {fields} }};\n"
            for name in names:
                code += f'_Static_assert({alias or tag}_{name} == offsetof({copy}, {name}), "{name}");\n'
            code += f'_Static_assert(sizeof({real}) == sizeof({copy}), "{real}");\n'
        for name, value in re.findall(r"^#define ([A-Z]\w+) (.*)$", declared, re.M):
            if name != "NULL":
                code += f'_Static_assert({name} == ({value}), "{name}");\n'
        for name in re.findall(r"^#define (\w+)", declared, re.M):
            code += f"#undef {name}\n"
        # C accepts a second declaration only when it agrees with the first.
        code += pattern.sub("", declared)
        for arch in ("arm64", "x86_64"):
            result = subprocess.run(["xcrun", "--sdk", "macosx", "cc", "-arch", arch, "-std=c11", "-Werror", "-D_FORTIFY_SOURCE=0",
                                     "-fsyntax-only", "-x", "c", "-"], input=code.encode(), capture_output=True)
            self.assertEqual((result.returncode, result.stderr), (0, b""))

    @unittest.skipUnless(sys.platform == "linux" and shutil.which("clang"), "clang on Linux")
    def test_the_runtime_declares_what_it_calls_on_macos(self):
        # Apple's compiler reads the runtime's own declarations and not the headers.
        # Clang reads the same text here when it is told that the system is Apple's.
        flags = "-D__APPLE__ -D__MACH__ -U__linux__ -U__linux -Ulinux -U__gnu_linux__ -U__GLIBC__ -U__ELF__"
        cc = self.root / "apple-cc"
        cc.write_text('#!/bin/sh\nfor f in "$@"; do case "$f" in *.c)\n'
                      f'    clang -std=c11 -fsyntax-only -Wno-everything -Werror=implicit-function-declaration {flags} "$f" || exit 1;;\n'
                      'esac; done\nexec cc "$@"\n')
        cc.chmod(0o755)
        code = ('import "std/io"\nimport "std/json"\nimport "std/list"\nimport "std/map"\nimport "std/sort"\nimport "std/text"\n'
                "fn work(out *int) { *out = 1 }\nfn got() -> int {\n    var n = 0\n    join(spawn work(&n))\n"
                "    let xs = alloc(int, 3)\n    free(xs)\n    return n\n}\n"
                'println(got())\ntest "one" { assert(got() == 1) }')
        # Only a program with an arena block has the memory of arenas.
        for source in (code, code.replace("    let xs = alloc(int, 3)\n    free(xs)\n", "    arena { alloc(int, 3)[0] = n }\n")):
            self.source.write_text(source)
            for command in (["run"], ["run", "--release"], ["run", "--leaks"], ["test"], ["test", "--release"], ["build"]):
                with self.subTest(command=command, arena=source != code):
                    result = self.invoke(*command, "main.pylos", CC=str(cc), PYLOS_CACHE="off")
                    self.assertEqual(result.stderr, b"")

    @unittest.skipUnless(sys.platform == "linux", "the test of the constants that the runtime copies for macOS")
    def test_the_memory_of_arenas_is_tried_out_where_its_constants_are_copies(self):
        self.source.write_text("fn main() {\n    arena {\n        let xs = alloc(int, 1000)\n        println(xs[999])\n    }\n}")
        self.invoke("emit-c", "main.pylos", "-o", "main.c")
        # 2 is PROT_WRITE. Without it, a write would stop the program with a signal.
        for write, status in ((2, 0), (0, 1)):
            with self.subTest(write=write):
                self.invoke("-std=c11", "-O1", "-w", f"-DPY_PROBE={write}", "main.c", "-o", "main", "-lm", "-lpthread", exe="cc")
                result = self.invoke(exe=self.root / "main", status=status)
                self.assertEqual(result.stdout, b"" if status else b"0\n")
                if status:
                    self.assertIn(b"main.pylos:3: runtime error: this system does not give an arena its memory in the way that Pylos expects. Please report this", result.stderr)

    def test_a_resize_into_storage_right_behind_copies_no_overlap(self):
        (self.root / "copy.h").write_text("""#include <stdio.h>
#include <stdlib.h>
#include <string.h>
static inline void *checked_copy(void *to, const void *from, size_t size) {
    size_t apart = to > from ? (size_t)((char *)to - (char *)from) : (size_t)((char *)from - (char *)to);
    if (apart && apart < size) {
        fputs("overlap\\n", stderr);
        exit(3);
    }
    return memmove(to, from, size);
}
#define memcpy checked_copy
""")
        self.source.write_text("""import "std/list"
extern fn realloc(p *byte, n uint) -> *byte
arena {
    var xs List[int] = List.new()
    var old []byte = []
    for i in 0..1100 {
        // The next push moves the list right behind this block, and a later one away.
        if len(xs) == 504 { old = alloc(byte, 16); fill(old, 7 as byte) }
        xs.push(i)
        // Keeps the list from growing where it is.
        alloc(byte, 1)[0] = 1
    }
    // Move on to another chunk.
    for _ in 0..12 { alloc(byte, 10000)[0] = 1 }
    let p = realloc(data(old), 5000)
    var sum = 0
    for i in 0..16 { sum += p[i] as int }
    println(sum, " ", len(xs))
}
""")
        self.invoke("emit-c", "main.pylos", "-o", "main.c")
        self.invoke("-std=gnu11", "-O1", "-w", "-include", "copy.h", "main.c", "-o", "main", "-lm", "-lpthread", exe="cc")
        self.assertEqual(self.invoke(exe=self.root / "main").stdout, b"112 1100\n")

    @unittest.skipUnless(sys.platform == "linux", "a limit on addresses that the system applies")
    def test_the_first_arena_leaves_addresses_for_ordinary_memory(self):
        self.source.write_text("""arena { println(len(alloc(int, 100))) }
let big = alloc(byte, 150000000)
big[len(big) - 1] = 1
println(len(big))
free(big)""")
        self.invoke("emit-c", "main.pylos", "-o", "main.c")
        # PY_PROBE takes the way of macOS, which has the same rule.
        for flags in ((), ("-DPY_PROBE=2",)):
            with self.subTest(flags=flags):
                self.invoke("-std=c11", "-O1", "-w", *flags, "main.c", "-o", "main", "-lm", "-lpthread", exe="cc")
                result = self.invoke("-c", "ulimit -v 400000; exec ./main", exe="/bin/sh")
                self.assertEqual(result.stdout, b"100\n150000000\n")

    @unittest.skipUnless(sys.platform == "linux", "a library that is loaded first, for calls that fail")
    def test_a_system_whose_memory_differs_is_noticed(self):
        (self.root / "calls.c").write_text("""#define _GNU_SOURCE
#include <dlfcn.h>
#include <stdlib.h>
#include <sys/mman.h>
#include <unistd.h>
static long left;
static int is(char kind) { const char *s = getenv("CALLS"); return s && *s == kind; }
void *mmap(void *at, size_t size, int prot, int flags, int fd, off_t from) {
    void *(*real)(void *, size_t, int, int, int, off_t) = dlsym(RTLD_NEXT, "mmap");
    // k: what is mapped again keeps its contents. n: nothing can be reserved.
    if (is('k') && flags & MAP_FIXED) return at;
    if (is('n') && prot == PROT_NONE) return MAP_FAILED;
    void *got = real(at, size, prot, flags, fd, from);
    if (prot == PROT_NONE && got != MAP_FAILED) left += (long)size;
    return got;
}
// t: a large table of the sizes cannot be opened. The end tells whether 2 GB stay reserved.
int mprotect(void *at, size_t size, int prot) {
    int (*real)(void *, size_t, int) = dlsym(RTLD_NEXT, "mprotect");
    return is('t') && size > 65536 && prot == (PROT_READ | PROT_WRITE) ? -1 : real(at, size, prot);
}
int munmap(void *at, size_t size) {
    int (*real)(void *, size_t) = dlsym(RTLD_NEXT, "munmap");
    left -= (long)size;
    return real(at, size);
}
__attribute__((destructor)) static void report(void) { if (is('t')) dprintf(2, "left %d\\n", left >> 31 != 0); }
int pipe(int ends[2]) { return is('p') ? -1 : pipe2(ends, 0); }
""")
        self.invoke("-shared", "-fPIC", "calls.c", "-o", "calls.so", exe="cc")
        self.source.write_text("""fn main() {
    for i in 1..4 {
        arena {
            let xs = alloc(int, 1000000)
            println(xs[999999])
            xs[999999] = i
        }
    }
}""")
        self.invoke("emit-c", "main.pylos", "-o", "main.c")
        self.invoke("-std=c11", "-O1", "-w", "-DPY_PROBE=2", "main.c", "-o", "main", "-lm", "-lpthread", exe="cc")
        for kind in "-npkt":
            with self.subTest(kind=kind):
                env = {"LD_PRELOAD": str(self.root / "calls.so"), "CALLS": kind}
                result = self.invoke(exe=self.root / "main", status=int(kind == "k"), **env)
                self.assertEqual(result.stdout, b"" if kind == "k" else b"0\n0\n0\n")
                if kind == "t":
                    self.assertEqual(result.stderr, b"left 0\n")
                self.assertEqual(b"this system does not give an arena its memory" in result.stderr, kind == "k")

    @unittest.skipUnless(sys.platform == "linux", "the way in which macOS gives memory back")
    def test_memory_that_is_mapped_again_is_zero_and_hidden(self):
        # With PY_PROBE, Linux takes the way of macOS, as far as its own calls allow.
        self.source.write_text("""import "std/list"
fn used(bytes []byte) -> int {
    var n = 0
    for x in bytes { n += (x != 0) as int }
    return n
}
fn main() {
    let size = len(arg(0)) * 1000000
    var kept []byte = []
    for i in 0..3 {
        arena {
            let a = alloc(byte, size)
            println(used(a))
            fill(a, 7 as byte)
            if argc() > 1 { point(&kept, a) }
        }
    }
    if argc() > 1 { println(kept[size / 2] as int) }
}
fn point(p *[]byte, to []byte) { *p = to }
""")
        self.invoke("emit-c", "main.pylos", "-o", "main.c")
        flags = ("-std=c11", "-O1", "-w", "-DPY_PROBE=2", "main.c", "-lm", "-lpthread")
        self.invoke(*flags, "-o", "main", exe="cc")
        # Blocks below 4 MB are kept for the next arena, and larger ones go back.
        for size in ("1", "123456"):
            with self.subTest(size=size):
                self.assertEqual(self.invoke(size, exe=self.root / "main").stdout, b"0\n0\n0\n")
        # The sanitizer has to report a later use of either.
        apple = self.root / "cc"
        apple.write_text('#!/bin/sh\nexec cc -DPY_PROBE=2 "$@"\n')
        apple.chmod(0o755)
        for size in ("1", "123456"):
            with self.subTest(size=size, sanitize=True):
                result = self.invoke("run", "--sanitize", "main.pylos", size, "x", status=1, CC=str(apple), PYLOS_CACHE="off")
                self.assertIn(b"use-after-poison", result.stderr)

    def test_many_errors_take_the_memory_of_one(self):
        def peak(line):
            self.source.write_text("".join(f"struct S{i} {{\n    {line.format(i)}\n}}\n" for i in range(8000)))
            log = os.open(self.root / "errors", os.O_WRONLY | os.O_CREAT | os.O_TRUNC)
            pid = os.posix_spawn(PYLOS, [PYLOS, "check", str(self.source)], os.environ, file_actions=[(os.POSIX_SPAWN_DUP2, log, 2)])
            os.close(log)
            _, status, usage = os.wait4(pid, 0)
            errors = (self.root / "errors").read_text().count(": error: ")
            return os.waitstatus_to_exitcode(status), errors, usage.ru_maxrss * (1 if sys.platform == "darwin" else 1024)

        *_, clean = peak("a int")
        # The program is loaded again after an error, and once kept what each load had read.
        for line, count in (("a = 1 2", 20), ("a Missing{}", 20)):
            with self.subTest(line=line):
                status, errors, broken = peak(line)
                self.assertEqual((status, errors), (1, count))
                self.assertLess(broken, clean + (24 << 20))

    def test_types_that_double_at_every_level_check_at_once(self):
        # Every look through what a type holds, and all code that is written for each part of one.
        uses = """fn a(x {T}) {{ }}
fn b(x *{T}) -> {I} => {P}
fn c(x *{T}, y *{T}) -> bool => *x == *y
fn d(x *{T}, y *{T}) {{ assert(*x == *y) }}
fn e(x *{T}) -> str => concat(*x)
fn g(x *{T}) {{ let t = spawn k(x); join(t) }}
fn k(x *{T}) {{ }}
fn h(x *{T}, xs []{T}) -> {T} {{
    arena {{ println(1) }}
    *x = xs[0]
    xs[0] = xs[1]
    return *x
}}
fn i(xs []{T}) {{ for s in xs {{ var c = s; let p = &c; c = *p }} }}
println(1)
"""
        shapes = {
            "records": ("struct S{i} {{ a S{j}, b S{j} }}", "x.a", "S39"), "arrays": ("struct S{i} {{ a [1]S{j}, b [1]S{j} }}", "x.a", "[1]S39"),
            "optionals": ("struct S{i} {{ a ?S{j}, b ?S{j} }}", "x.a", "?S39"), "enums": ("enum S{i} {{ A(x S{j}), B(y S{j}) }}", "x.x", "S39"),
        }
        for leaf in ("int", "str", "List[int]"):
            for name, (shape, part, inner) in shapes.items():
                with self.subTest(name=name, leaf=leaf):
                    types = "".join(shape.format(i=i, j=i - 1) + "\n" for i in range(1, 41))
                    self.source.write_text(f"struct S0 {{ v {leaf} }}\n" + types + uses.format(T="S40", I=inner, P=part))
                    self.invoke("check", "main.pylos")
                    self.invoke("emit-c", "main.pylos")
            with self.subTest(name="generic types", leaf=leaf):
                inner = "P[" * 39 + "S0" + "]" * 39
                self.source.write_text(f"struct S0 {{ v {leaf} }}\nstruct P[T] {{ a T, b T }}\n" + uses.format(T=f"P[{inner}]", I=inner, P="x.a"))
                self.invoke("check", "main.pylos")
                self.invoke("emit-c", "main.pylos")
        # Two looks give up after a few levels, but ten fields at each make those many.
        types = "".join(f"struct S{i} {{ {', '.join(f'f{j} S{i - 1}' for j in range(10))} }}\n" for i in range(1, 9))
        self.source.write_text("struct S0 { v int }\n" + types + """fn f(m *Map[str, S8], y *S8) { for k, _ in m { m.at(k).f0 = y.f0 } }
fn g(xs *List[int], y *S8) { xs.push(sizeof(S8)); println(y == null) }
var xs = [1]
let p = xs[..]
var l List[int] = List.new()
g(&l, null)
println(p[0], " ", l[0])
l.free()
""")
        self.invoke("check", "main.pylos")
        self.assertEqual(self.invoke("run", "main.pylos").stdout, b"true\n1 800000000\n")

    def test_large_records_compare_show_and_move_like_small_ones(self):
        # A type with many parts gets functions of its own for this work.
        self.source.write_text("struct S0 { v str, l List[int] }\n" + "".join(f"struct S{i} {{ a S{i - 1}, b S{i - 1} }}\n" for i in range(1, 8)) + """
enum E { None, Some(x S7), Two(x S7, n int) }
struct H { e E, s [2]S7 }
fn grow(l *List[int]) { for i in 0..20 { l.push(i) } }
fn main() {
    var x = S7 { .. }
    x.b.a.b.a.b.a.b.v = "deep"
    var y = x
    println(x == y)
    y.b.a.b.a.b.a.b.v = "Deep"
    println(x == y, " ", x != y)
    var h = H { .. }
    arena {
        var z = x
        z.a.a.a.a.a.a.a.v = "z"
        h.s[1] = z
        h.e = E.Two(z, 3)
        grow(&h.s[1].b.b.b.b.b.b.b.l)
        if h.e == E.Two { grow(&h.e.x.b.b.b.b.b.b.b.l) }
        var w = h
        grow(&w.s[0].a.a.a.a.a.a.a.l)
    }
    println(len(h.s[1].b.b.b.b.b.b.b.l), " ", h.s[1].b.b.b.b.b.b.b.l[19], " ", h.s[1].a.a.a.a.a.a.a.v)
    if h.e == E.Two {
        println(h.e.x.b.b.b.b.b.b.b.l[19])
        h.e.x.b.b.b.b.b.b.b.l.free()
    }
    h.s[1].b.b.b.b.b.b.b.l.free()
    assert(x == y)
}
""")
        for mode in ((), ("--sanitize",), ("--release",)):
            with self.subTest(mode=mode):
                result = self.invoke("run", *mode, "main.pylos", status=1)
                self.assertEqual(result.stdout, b"true\nfalse true\n20 19 z\n19\n")
                shown = result.stderr.decode()
                self.assertIn("x == y (S7 { a: S6 { a: S5 {", shown)
                self.assertEqual((shown.count('v: "deep"'), shown.count('v: "Deep"')), (1, 1))
        # The comparison ended before it came to the string that was freed, and so does the message.
        self.source.write_text("struct S0 { n int, v str }\n" + "".join(f"struct S{i} {{ a S{i - 1}, b S{i - 1} }}\n" for i in range(1, 8)) + """
fn main() {
    var x = S7 { .. }
    x.b.b.b.b.b.b.b.v = concat("text ", 1)
    var y = x
    y.a.a.a.a.a.a.a.n = 1
    free(x.b.b.b.b.b.b.b.v)
    assert(x == y)
}
""")
        self.assertRegex(self.invoke("run", "main.pylos", status=1).stderr, rb"main.pylos:16: runtime error: assertion failed: x == y \(S7 { a: .*S0 { n: 0, \.\.\. }, \.\.\. }.* == S7 { .*S0 { n: 1, \.\.\. }")

    def test_check_reports_every_broken_declaration(self):
        self.source.write_text("""fn a() -> int => missing
fn b[T](x T) -> T => other
fn c() { b(1); b("x") }
fn fine() -> int => 1
test "t" { assert(1) }
let x = fine()
println(y)""")
        result = self.invoke("check", "--json", "main.pylos", status=1)
        found = [(d["line"], d["message"]) for d in json.loads(result.stdout)["diagnostics"]]
        self.assertEqual(sorted(found), [(1, "unknown name 'missing'"), (2, "unknown name 'other', in b[int] needed at main.pylos:3"),
                                 (5, "expected bool, found int"), (7, "unknown name 'y'")])
        human = self.invoke("check", "main.pylos", status=1).stderr.decode()
        self.assertEqual(human.count(": error: "), 4)
        # A failed instance is not rebuilt, and its next user is skipped.
        self.source.write_text("""struct Box[T] { item T }
fn take[T](b *Box[T]) -> ?T => b.item
fn a(b *Box[?int]) { take(b) }
fn c(b *Box[?int]) { take(b) }
fn d() -> int => missing""")
        result = self.invoke("check", "--json", "main.pylos", status=1)
        self.assertEqual(result.stderr, b"")
        self.assertEqual([d["line"] for d in json.loads(result.stdout)["diagnostics"]], [2, 5])
        self.source.write_text("\n".join(f"fn f{i}_() -> int => bad{i}" for i in range(50)))
        result = self.invoke("check", "--json", "main.pylos", status=1)
        self.assertEqual(len(json.loads(result.stdout)["diagnostics"]), 20)

    def test_optionals_and_generics_reject_misuse(self):
        pre = "fn get(n int) -> ?int => n\nstruct Box[T] { item T }\nfn make[T]() -> ?T => none\n"
        cases = [
            ("let x = get(1) else { println(1) }", "must return"),
            ("let x = 1 else 2", "expected an optional value"),
            ("let x int = 1 else 2", "expected an optional value"),
            ("let x ?int = get(1) else { panic(\"\") }", "without the question mark"),
            ("fn f() -> int { while true { break } }", "every path"),
            ("struct P[A, B] { a A, b B }\nfn f[T](x T) { f(P { a: x, b: x }) }\nf(1)", "larger generic types"),
            ("fn all[T](xs []T) {}\nvar xs = [1, 2]\nall(xs)", "Slice it"),
            ("fn all[T](xs []T) {}\nall([])", "cannot be empty"),
            ("let xs = []", "as in let xs []int = []"),
            ("let xs [2]int = []", "a fixed array cannot be empty"),
            ("fn all[T](xs []T) {}\nvar items = [1]\nall(itmes[..])", "did you mean 'items'"),
            ("fn low[T](a T, b T) -> bool => a < b\nprintln(low(true, false))", "in low[bool] needed at main.pylos:5"),
            ("if let x = 3 { println(x) }", "expected an optional value"),
            ("let x = get(1) else true", "expected int"),
            ("let x = none", "optional type"),
            ("println(3 == none)", "only an optional"),
            ("println(get(1) == true)", "expected int"),
            ("let x = get(1) + 1", "not defined for ?int"),
            ("var x ??int = none", "another optional"),
            ("struct R { next ?R }", "recursive"),
            ("if let x = get(1) { println(1) } else { println(x) }", "unknown name"),
            ("let x = make()", "cannot infer"),
            ("var b Box = Box { item: 1 }", "type arguments"),
            ("var b Box[int, int] = Box { item: 1 }", "'Box' takes 1 type argument, found 2"),
            ("var b Box[int] = Box { item: true }", "expected int"),
            ("var b get[int] = 1", "not a generic struct"),
            ("fn f[T, T](x T) {}", "duplicate type parameter"),
            ("fn grow[T](x T) { grow(Box { item: x }) }\ngrow(1)", "larger generic types"),
            ("extern fn abs(x i32) -> i32\nextern fn abs(x int) -> int", "different types"),
            ("fn leak() -> ?[]int { var a = [1]; return a[..] }", "local storage"),
            ("fn f[T](x T) { f([x; 2]); f([x; 3]) }", None),
            ("fn f[T](x T) { f([x; 2]); f([x; 3]) }\nf(1)", "more than 10000 sets of types"),
            ("struct S[T] { a *S[[2]T], b *S[[3]T] }\nvar s ?S[int] = none", "larger generic types"),
        ]
        for code, reason in cases:
            with self.subTest(code=code):
                self.check(pre + code, reason)
        self.check("extern fn abs(x i32) -> i32\nextern fn abs(x i32) -> i32")

    def test_one_statement_can_follow_else(self):
        source = """import "std/text"
fn f(o ?int, xs []?int) -> int {
    let own = concat("a", "b")
    defer free(own)
    let x = o else return len(own)
    var t = 0
    for i in 0..9 {
        t += xs[i] else break
        t = o else continue
    }
    match x {
        1 => t = o else return -x,
        _ => t += "4".to_int() else return t else 5
    }
    return t
}
println(f(none, []), f(2, [1, none]), "x".to_int() else 7)
"""
        source = source.replace("[]),", "[1]),").replace("return t else 5", "return o else 5")
        blocks, count = re.subn(r"else ((?:return|break|continue)\b[^,\n]*)", r"else { \1 }", source)
        self.assertEqual(count, 5)
        self.script(source, b"267\n")
        # The short form is the block, down to the generated C.
        code = []
        for text in (source, blocks):
            self.source.write_text(text)
            code.append(self.invoke("emit-c", "main.pylos").stdout)
        self.assertEqual(*code)

        place = "ends a let, var or assignment and stays on its line"
        get = "fn get(n int) -> ?int => n\nfn id(n int) -> int => n\n"
        for body, reason in [
            ("return id(get(1) else return 2)", "else return " + place),
            ("let x = (get(1) else return 2) + 1\nreturn x", "else return " + place),
            ("if (get(1) else return 2) > 1 { }\nreturn 1", "else return " + place),
            ("let x = get(1)\nelse return 2\nreturn x", "else return " + place),
            ("let x = get(1) else return get(2) else return 3\nreturn x", "else return " + place),
            ("return get(1) else return 2", "else return " + place),
            ("while true { get(1) else break }", "else break " + place),
            ("let x = get(1) else\nreturn 2\nreturn x", "expected '{'"),
            ("if let x = get(1) { return x } else return 2", "a body needs { }. Write { return 2 }"),
            ("let x = get(1) else return id(2), id(3)\nreturn x", "expected a newline"),
            ("let x = get(1) else break\nreturn x", "loop control outside a loop"),
            ("let x = get(1) else return\nreturn x", "expected a return value"),
            ("let x = get(1) else return true\nreturn x", "expected int, found bool"),
            ("let x = 1 else return 2\nreturn x", "expected an optional value"),
        ]:
            with self.subTest(body=body):
                self.check(get + "fn f() -> int {\n" + body + "\n}", reason)
        self.check('fn f(o ?str) -> str => o else "{"\nfn g(o ?str) -> str => o else "return"')

    def test_a_reported_failure_is_not_ignored(self):
        pre = 'import "std/io"\nimport "std/map"\nimport "std/text"\nvar m Map[str, int] = Map.new()\n'
        for code, name in [('io_write("a", "b")', "io_write"), ("io_flush()", "io_flush"), ('m.has("a")', "m.has"),
                           ('"a".starts_with("b")', '"a".starts_with'), ("match 1 { 1 => io_flush(), _ => {} }", "io_flush")]:
            with self.subTest(code=code):
                call = "io_flush()" if code.startswith("match") else code
                self.check(pre + code, f"nothing uses the bool that {name} returns. Write if not {call} {{ ... }}, or let _ = {call} to ignore it")
        self.check(pre + "fn f() { defer io_flush() }", "nothing uses the bool that io_flush returns. Defer a function of your own that tests it, or has let _ = io_flush() to ignore it")
        own = pre + """enum Saved { Yes, No }
enum Result[T] { Ok(value T), Error(message str) }
fn save() -> Saved => Saved.No
fn load[T](x T) -> Result[T] => Result.Ok(x)
fn find(s str) -> ?int => s.to_int()
fn same[T](x T) -> T => x
let maybe ?int = 1
"""
        for call, ty, name, use in (
                ("save()", "Saved", "save", "let result = save() and test it"),
                ("load(1)", "Result[int]", "load", "let result = load(1) and test it"),
                ('find("1")', "?int", "find", 'if let x = find("1") { ... }')):
            with self.subTest(call=call):
                self.check(own + call, f"nothing uses the {ty} that {name} returns. Write {use}, or let _ = {call} to ignore it")
                self.check(own + use.replace("...", "").replace(" and test it", "") + f"\nlet _ = {call}")
        self.check(own + "fn f() { defer save() }", "nothing uses the Saved that save returns. Defer a function of your own")
        # What it holds may be owned, so ignoring it would leak.
        for code, advice in (('io_read("a")', 'Write if own x = io_read("a") { ... }'),
                             ('fn f() { defer io_read("a") }', "Defer a function of your own that tests it")):
            found = self.check(pre + code, "nothing uses the ?str that io_read returns. ")
            self.assertTrue(found["message"].endswith(advice), found)
        self.check(own + 'same(Saved.No)\nsame(maybe)\nm.remove("a")\nfn f(m *Map[str, int]) { defer m.remove("a") }')
        # The name of a type parameter hides an enum's.
        self.check(own + "fn give[Saved](x Saved) -> Saved => x\ngive(1)\ngive(Saved.No)")
        self.check(own + 'var lines = "a\\nb".lines()\nlines.next()\nfn f() { var words = "a".words(); defer words.next() }')
        self.check(pre + """let _ = io_write("/none/a", "b")
let _ = io_flush()
if not io_flush() { }
let done = io_flush() and io_flush()
fn last() -> bool => io_flush()
last()
println(done)""")
        self.check("fn io_write(n int) -> bool => n > 0\nio_write(1)")
        self.check(pre + "fn drain() { let _ = io_flush() }\nfn f() { defer drain() }")
        # A bool that a generic function hands back is an item, not a report.
        self.check('import "std/list"\nfn drop_first[T](xs *List[T]) { xs.remove(0) }\nvar xs List[bool] = List.new()\nxs.push(true)\ndrop_first(&xs)')
        for code in ("let _ = 1\nprintln(_)", "fn f(_ int) -> int => _", "_ = 1", "for _ in 0..3 { println(_) }"):
            self.check(code, "_ drops a value, so it cannot be read. Give the value a name, or drop it with let _ = value")

    def test_reserved_words(self):
        for word in ("try", "yield"):
            for code in ("let {} = 1", "fn {}() {{}}", "fn f({} int) {{}}", "struct S {{ {} int }}", "for {} in 0..3 {{}}", "let x = {} 1"):
                with self.subTest(word=word, code=code):
                    self.assertIn(word, self.check(code.format(word), "Choose another name")["message"])
        self.check("try f()", "there are no exceptions. Failure is an optional: let x = f() else return none")

    def test_assertions_show_both_sides(self):
        pre = """import "std/text"
struct Card { suit str, good bool }
fn Card.beats(c Card, other str, by int) -> bool => c.good and c.suit == other and by > 0
fn half(n int) -> ?int { if n % 2 == 1 { return none }; return n / 2 }
enum Shade { Dark, Light }
let shade = Shade.Light
let maybe ?Shade = shade
let one = 1
let two = 2
let s = "a,b"
let card = Card { suit: "red", good: false }
"""
        cases = [
            ("assert(one + 1 == 3)", "one + 1 == 3 (2 == 3)"),
            ('assert(s != "a,b")', 's != "a,b" ("a,b" != "a,b")'),
            ("let x f32 = 0.5\nassert(x > 2.0)", "x > 2.0 (0.5 > 2)"),
            ("assert(card.good)", "card.good"),
            ("assert(one == 1 and two == 1)", "two == 1 (2 == 1)"),
            ("assert(one == 2 or two == 3 or s.ends_with(s[..1]))", "one == 2 or two == 3 or s.ends_with(s[..1])"),
            ("assert(not (one == 2 or two == 2))", "not (two == 2) (2 == 2)"),
            ("assert(not (one == 1 and two == 2))", "not (one == 1 and two == 2)"),
            ("assert(not not (one == 2))", "not not (one == 2) (1 == 2)"),
            ("assert((one == 2 and two == 2) or one > two)", "(one == 2 and two == 2) or one > two"),
            ("assert(half(3) != none)", "half(3) != none (none != none)"),
            ("assert(none == half(4))", "none == half(4) (none == 2)"),
            ("assert(shade == Shade.Dark)", "shade == Shade.Dark (Light == Dark)"),
            ("assert(maybe != Shade.Light, shade)", "Light: maybe != Shade.Light (Light != Light)"),
            ("assert(half(4) == 3)", "half(4) == 3 (2 == 3)"),
            ("assert(7 == half(3))", "7 == half(3) (7 == none)"),
            ('assert(s.contains("x"))', 's.contains("x") (s = "a,b")'),
            ('assert(not s.contains(","))', 'not s.contains(",") (s = "a,"...)'),
            ("assert(card.beats(s, two))", "card.beats(s, two) (two = 2)"),
            ("assert(s.starts_with(card.suit))", 's.starts_with(card.suit) (s = "a,b")'),
            ("assert(s ==\n    // why\n    \"\\0\\x01\\n\")", None),
            ('assert(one == 2, "cell ", two, " of ", fixed(1.0, 2))', "cell 2 of 1.00: one == 2 (1 == 2)"),
            ('assert(false, "stop")', "stop: false"),
        ]
        for code, shown in cases:
            with self.subTest(code=code):
                self.source.write_text(pre + code)
                err = self.invoke("main.pylos", status=1).stderr.decode()
                line = (pre + code).count("\n") + 1 - (2 if shown is None else 0)
                if shown is None:
                    self.assertTrue(err.endswith('("a,b" == "\\0\\x01\\n")\n'), err)
                else:
                    self.assertEqual(err, f"main.pylos:{line}: runtime error: assertion failed: {shown}\n")
        # The message of a true assertion is not evaluated.
        self.script("""fn loud(n int) -> int { println("evaluated"); return n }
assert(loud(1) == 1, "never ", loud(2))""", b"evaluated\n")
        self.check("assert()", "expects a condition")
        self.check('assert(true, "n = {}", 3)', "no placeholders")
        self.source.write_text("""let long = concat(pad("", 500, 'x'), "y", pad("", 300, 'z'))
assert(long == concat(pad("", 500, 'x'), "Y", pad("", 300, 'z')))""")
        err = self.invoke("main.pylos", status=1).stderr.decode()
        self.assertIn('xy' + "z" * 89 + '"... == ..."', err)
        self.assertIn("They differ from byte 500 on, and have 801 and 801 bytes", err)
        self.assertLess(len(err), 500)
        self.script("""var n = 0
fn next(n *int) -> int { *n += 1; return *n }
assert(next(&n) == 1 and next(&n) < next(&n))
assert(next(&n) == 4)
fn maybe(n int) -> ?int => n
let none_yet ?int = none
println(n, maybe(3) == 3, 3 == maybe(4), maybe(3) != 3, none_yet == 0, none_yet != 0)""", b"4truefalsefalsefalsetrue\n")

    def test_a_failed_search_is_shown_as_fast_as_it_was_made(self):
        # Every place in this text looks like the start of the needle for long.
        self.source.write_text("""own b = Builder.new()
for i in 0..2_000_000 { b.add_byte('a') }
b.add("bc")
let s = b.view()
let needle = s[1_900_000..len(s) - 1]
println(s.contains(needle))
assert(not s.contains(needle), "found")
""")
        for mode in ([], ["run", "--release"]):
            before = resource.getrusage(resource.RUSAGE_CHILDREN).ru_utime
            result = self.invoke(*mode, "main.pylos", status=1)
            self.assertLess(resource.getrusage(resource.RUSAGE_CHILDREN).ru_utime - before, 20)
            self.assertEqual(result.stdout, b"true\n")
            self.assertTrue(result.stderr.endswith(b' = ..."' + b"a" * 119 + b'b"...)\n'), result.stderr)

    def test_writing_json_in_an_arena_needs_no_room_for_each_value(self):
        if sys.platform != "linux":
            return
        self.source.write_text("""own doc = json_parse("[1, [2, {\\"a\\": [3]}]]")
if doc == JsonDoc.Error { return 1 }
arena {
    own w = JsonWriter.new()
    w.array()
    for i in 0..500_000 { w.add(doc.root) }
    w.end()
    println(len(w.view()))
}
""")
        self.invoke("build", "main.pylos", "-o", "build/main")
        limit = lambda: resource.setrlimit(resource.RLIMIT_AS, (60 << 20, 60 << 20))
        result = subprocess.run([self.root / "build/main"], capture_output=True, preexec_fn=limit)
        self.assertEqual((result.returncode, result.stdout), (0, b"9000001\n"), result.stderr)

    def test_an_assertion_shows_only_text_that_the_call_read(self):
        self.source.write_text("""fn drop(s str) { free(s) }
fn main() {
    var b = Builder.new()
    for i in 0..30000 { b.add("abcdefgh") }
    let s = b.take()
    b.add("y")
    for i in 0..40000 { b.add("abcdefgh") }
    let p = b.view()
    drop(s)
    match arg(0) {
        "starts" => assert(s.starts_with(p))
        "ends" => assert(s.ends_with(p))
        _ => assert(s.contains(p))
    }
}
""")
        # The answer comes from the lengths, so the freed text is not touched.
        for mode in ([], ["--release"], ["--checked"], ["--debug"], ["--sanitize"]):
            for line, (given, name) in enumerate((("starts", "starts_with"), ("ends", "ends_with"), ("", "contains")), 11):
                with self.subTest(mode=mode, name=name):
                    result = self.invoke("run", *mode, "main.pylos", given, status=1)
                    self.assertEqual(result.stderr.decode(), f"main.pylos:{line}: runtime error: assertion failed: "
                                     f"s.{name}(p) (len(s) = 240000, len(p) = 320001)\n")
        long = 'pad("", 200, \'a\')'
        a = "a" * 120
        for before, condition, shown in (
                ('let s = "half"', 's.starts_with("x")', 's = "h"...'),
                ('let s = "half"', 'not s.starts_with("ha")', 's = "ha"...'),
                ('let s = "half"', 'not s.starts_with("")', 's = ""...'),
                ('let s = "half"', 's.starts_with("halves")', "len(s) = 4"),
                ('let s = "half"', 's.ends_with("x")', 's = ..."f"'),
                ('let s = "half"', 's.ends_with("half ")', "len(s) = 4"),
                ('let s = "half"', 'not s.ends_with("half")', 's = "half"'),
                ('let s = "half"', 's.contains("x")', 's = "half"'),
                ('let s = "half"', 's.contains("low")', 's = "ha"...'),
                ('let s = "half"', 'not s.contains("al")', 's = "hal"...'),
                ('let s = "half"', 'not s.contains("")', 's = ""...'),
                ('let s = ""', 's.contains("x")', "len(s) = 0"),
                # A character that was read in part is left out.
                ('let s = "\\xe2\\x82\\xacb"', 's.starts_with("ab")', 's = ""...'),
                ('let s = "\\xe2\\x82\\xacb"', 's.starts_with("abc")', 's = "\u20ac"...'),
                ('let s = "b\\xe2\\x82\\xac"', 's.ends_with("ab")', 's = ...""'),
                ('let s = "b\\xe2\\x82\\xac"', 's.ends_with("abc")', 's = ..."\u20ac"'),
                (f"own s = concat({long}, \"b\")", 's.contains("bb")', f's = "{a}"...'),
                (f"own s = concat({long}, \"b\")", 'not s.contains("ab")', f's = ..."{a[1:]}b"'),
                (f"own s = concat({long}, \"b\")", f"s.ends_with(s[..150])", f's = ..."{a[1:]}b"'),
                ('let s = "no/such/file"', "io_exists(s)", 's = "no/such/file"'),
                ('let s = "no\\0such"', "io_exists(s)", 's = "no\\0"...'),
                ('let s = ""', "io_exists(s)", 's = ""')):
            with self.subTest(before=before, condition=condition):
                self.source.write_text(f"{before}\nassert({condition})")
                for mode in ("--debug", "--sanitize"):
                    error = self.invoke("run", mode, "main.pylos", status=1).stderr.decode()
                    self.assertEqual(error, f"main.pylos:2: runtime error: assertion failed: {condition} ({shown})\n")

    def test_inference_prefers_context_and_stays_linear(self):
        self.script("""fn id[T](x T) -> T => x
struct P[A, B] { a A, b B }
fn swap[A, B](p P[A, B]) -> P[B, A] => P { a: p.b, b: p.a }
fn first[T](x [2]T) -> T => x[0]
fn narrow[T](x T) -> T { let y i32 = x; return y }
fn echo(n ?int) -> ?int => n
enum C { Red, Green }
let k i32 = 5
let b i32 = id(id(5))
let p P[i32, i32] = swap(P { a: 1, b: 2 })
let f i32 = first([1, k])
let n ?i32 = narrow(5)
println(id(5) == k, " ", b, " ", p.a, " ", f, " ", n != none, " ", id(C.Green), " ", id(sizeof(int)))
println((echo(none) else 4) + 1, " ", echo(none) else echo(7) else 2)
println(id(match true { true => 1, false => 2 }))
fn same[T](a T, b T) -> bool => a == b
var bytes = [7, 8]
let at = &bytes[0]
println(same(0, hash_of("x")), " ", at as *int[1])""", b"true 5 2 1 true Green 8\n5 7\n1\nfalse 8\n")
        self.check("fn id[T](x T) -> T => x\nprintln(" + "id(" * 40 + "1" + ")" * 40 + ")")
        depth = 14
        self.check("struct P[A, B] { a A, b B }\nlet x = " + "P { a: 1, b: " * depth + "2" + " }" * depth)

    VALUE = """enum Value {
    Null,
    Number(number float),
    Text(text str),
    Raw(text str),
    Array(items [2]int)
}
fn change(v *Value) -> int {
    *v = Value.Number(1.0)
    return 0
}
"""

    def test_a_field_of_another_case_stops_the_program(self):
        for code, lacks in (
            ("var v = Value.Null\nprintln(1)\nprintln(v.text)", "Null has no field 'text'"),
            ("var v = Value.Number(1.0)\nprintln(1)\nv.text = \"a\"", "Number has no field 'text'"),
            ("var v = Value.Raw(\"a\")\nprintln(1)\nlet p = &v.number", "Raw has no field 'number'"),
            # The case changes inside an arm, a value or an index.
            ("var v = Value.Raw(\"a\")\nprintln(1)\nmatch v { Value.Raw => { change(&v); println(v.text) }, _ => {} }", "Number has no field 'text'"),
            ("var v = Value.Text(\"a\")\nprintln(1)\nmatch v { Value.Text => { v = Value.Null; println(v.text) }, _ => {} }", "Null has no field 'text'"),
            ("var v = Value.Array([1, 2])\nprintln(1)\nprintln(v.items[change(&v)])", "Number has no field 'items'"),
            ("var v = Value.Array([1, 2])\nprintln(1)\nv.items[0] = change(&v)", "Number has no field 'items'"),
            ("var v = Value.Array([1, 2])\nprintln(1)\nv.items[0] += change(&v)", "Number has no field 'items'"),
            ("var v = Value.Array([1, 2])\nprintln(1)\nlet s = v.items[change(&v)..]", "Number has no field 'items'"),
        ):
            self.source.write_text(self.VALUE + code + "\n")
            for mode in ("--debug", "--release", "--sanitize"):
                with self.subTest(code=code, mode=mode):
                    result = self.invoke("run", mode, "main.pylos", status=1)
                    self.assertEqual(result.stdout, b"1\n")
                    self.assertEqual(result.stderr.decode(), f"main.pylos:14: runtime error: Value.{lacks}\n")
        self.source.write_text(self.VALUE + "let p = null as *Value\nmatch p { _ => {} }\n")
        self.assertIn(b"main.pylos:13: runtime error: null pointer", self.invoke("run", "main.pylos", status=1).stderr)

    def test_a_place_is_found_after_what_can_move_it(self):
        # Each letter in turn.
        feed = """struct Feed { letters str, at int }
fn Feed.next(f *Feed) -> ?str {
    f.at += 1
    if f.at > len(f.letters) {
        return none
    }
    return f.letters[f.at - 1..f.at]
}
"""
        self.script(feed + """import "std/list"
import "std/text"
struct Node { kids List[int], name str }
struct Tree { nodes List[Node], all []Node }
fn Tree.add(t *Tree) -> int {
    t.nodes.push(Node { kids: List.new(), name: "n" })
    let all = alloc(Node, len(t.all) + 1)
    all[0].kids = t.all[0].kids
    free(t.all)
    t.all = all
    return len(t.nodes) - 1
}
fn put(n int, to *List[int], more int) { to.push(n * 100 + more) }
var t = Tree { nodes: List.new(), all: alloc(Node, 1) }
t.add()
for i in 0..40 {
    t.nodes[0].kids.push(t.add())
    t.all[0].kids.push(t.add())
    put(7, &t.nodes[0].kids, t.add())
}
fn next(i *int) -> int {
    *i += 1
    return *i
}
var lists [2]List[int] = [List.new(), List.new()]
var i = -1
lists[next(&i)].push(i)
println(lists[0][0])
fn say(n int) -> int {
    print(n, " ")
    return n
}
fn List.move(xs *List[List[int]], n int) -> int { // new storage for every list
    for i in 0..9 {
        xs.push(List.new())
    }
    return say(n)
}
fn both(a *List[int], n int, b *List[int], m int) {
    a.push(n)
    b.push(m)
}
fn all(xs *List[List[int]]) -> *List[List[int]] {
    say(9)
    return xs
}
var grid List[List[int]] = List.new()
grid.move(0)
grid[grid.move(1)].push(grid.move(2))
both(&grid[grid.move(1)], grid.move(2), &grid[grid.move(3)], grid.move(4))
all(&grid)[say(1)][say(0)] = say(5)
grid[i].push(next(&i))
println("| ", grid[1][0], grid[1][1], grid[3][0], grid[0][0])
struct Reader { words Feed, left int }
struct Desk { readers List[Reader], first List[int] }
fn Reader.next(r *Reader) -> ?str {
    r.left -= 1
    return r.words.next()
}
struct Walk {
    cur *Twig,
    root *Twig
}
struct Twig {
    kids List[int],
    words Feed,
    next *Twig
}
fn Walk.child(t *Walk) -> int { // the next index and a new current twig
    t.cur = t.cur.next
    return 7
}
var leaf = Twig { kids: List.new(), words: Feed { letters: "yz", at: 0 }, next: null }
var stem = Twig { kids: List.new(), words: Feed { letters: "ab", at: 0 }, next: &leaf }
var tree = Walk { cur: &stem, root: &stem }
tree.cur.kids.push(tree.child())
print(len(stem.kids), len(leaf.kids), " ")
var twig = &stem
for word in twig.words {
    print(word)
    if twig.next != null {
        twig = twig.next
    }
}
println()
var desk = Desk { readers: List.new(), first: List.new() }
desk.readers.push(Reader { words: Feed { letters: "abcd", at: 0 }, left: 9 })
i = 0
for word in desk.readers[say(i)] {
    print(word)
    i += 5
    for j in 0..9 {
        desk.readers.push(Reader { words: Feed { letters: "x", at: 0 }, left: 0 })
    }
    if word == "b" {
        break
    }
}
for word in desk.readers[0] {
    print(word)
}
println(" ", desk.readers[0].left)
println(len(t.nodes[0].kids), " ", t.nodes[0].kids[78], " ", t.nodes[0].kids[79], " ", len(t.all[0].kids), " ", t.all[0].kids[39])
""", b"0\n0 1 2 1 2 3 4 5 9 1 0 | 5241\n10 ab\n0 abcd 4\n80 118 820 40 119\n")
        kinds = """import "std/list"
import "std/text"
enum Kind {
    Number(number int, more [6]int),
    Items(items List[int]),
    Out(out Builder),
    Words(words Feed)
}
fn change(k *Kind) -> int {
    *k = Kind.Number(4096, [4096; 6])
    return 0
}
"""
        for code, printed, field in (
            ("var k = Kind.Items(List.new())\nk.items.push(change(&k))", b"", "items"),
            ("var k = Kind.Items(List.new())\nk.items.insert(change(&k), 2)", b"", "items"),
            ('var k = Kind.Out(Builder.new())\nk.out.add("a", change(&k))', b"", "out"),
            ('var k = Kind.Words(Feed { letters: "1b", at: 0 })\nfor w in k.words { println(w); change(&k) }', b"1\n", "words"),
            # A view that the program wrote is a call like any other.
            ("struct Own { kind *Kind, xs [1]int }\nfn Own.view(o *Own) -> []int { change(o.kind); return o.xs[..] }\n"
             "var k = Kind.Items(List.new())\nvar own = Own { kind: &k, xs: [1] }\nk.items.push(own[0])", b"", "items"),
        ):
            self.source.write_text(kinds + code + "\n" + feed)
            for mode in ("--debug", "--release", "--sanitize"):
                with self.subTest(code=code, mode=mode):
                    result = self.invoke("run", mode, "main.pylos", status=1)
                    self.assertEqual((result.stdout, result.stderr.decode()),
                                     (printed, f"main.pylos:{13 + code.count(chr(10))}: runtime error: Kind.Number has no field '{field}'\n"))

    def test_enum_mistakes_name_the_repair(self):
        arm = "fn f(v *Value) { match v { %s, _ => {} } }"
        binds = "a pattern is only the name of a case. Write Value.Text => and read v.text"
        text = "'text' is a field of Value.Text and Value.Raw, but this arm "
        for code, message in (
            (arm % "Value.Text(s) => println(s)", binds),
            (arm % "Text(s) => println(s)", binds),
            (arm % "Text => {}", binds),
            (arm % "Value.Null() => {}", "a pattern is only the name of a case. Write Value.Null =>"),
            ("struct S { v Value }\nfn f(s S) { match s.v { Value.Text(t) => {}, _ => {} } }", "a pattern is only the name of a case. Write Value.Text => and read s.v.text"),
            (arm % "1 => {}", "expected a case of Value, such as Value.Null, or _ for the rest"),
            ("enum Other { Null }\n" + arm % "Other.Null => {}", "expected a case of Value, such as Value.Null, or _ for the rest"),
            (arm % "Value.Txt => {}", "unknown case 'Value.Txt', did you mean 'Text'?"),
            (arm % "Value.Null, Value.Null => {}", "duplicate match pattern"),
            ("fn f(v Value) { match v { Value.Null, _ => {} } }", "_ matches everything, so it stands alone"),
            ("fn f(v Value) { match v { Value.Null => {} } }",
             "non-exhaustive match, add Value.Number, Value.Text, Value.Raw and Value.Array, or end with '_ => ...'"),
            ("fn f(v Value) -> int => match v { Value.Null, Value.Raw, Value.Text, Value.Array => 1 }",
             "non-exhaustive match, add Value.Number, or end with '_ => ...'"),
            (arm % "Value.Null => println(v.text)", text + "matches Value.Null. If the case can have changed since, match again"),
            (arm % "Value.Text, Value.Number => println(v.text)", text + "also matches Value.Number. If the case can have changed since, match again"),
            (arm % "Value.Text => { v.number = 1.0 }", "'number' is a field of Value.Number, but this arm matches Value.Text. If the case can have changed since, match again"),
            ("fn f(v Value) { match v { Value.Text, Value.Raw => {}, _ => println(v.text) } }", text + "matches Value.Null, Value.Number and Value.Array"),
            ("struct S { v Value }\nfn f(s *S) { match s.v { Value.Null => println(s.v.text), _ => {} } }", text + "matches Value.Null. If the case can have changed since, match again"),
            ("fn f(v Value) { match v { Value.Text => { if v == Value.Number { println(v.number) } }, _ => {} } }",
             "'number' is a field of Value.Number, but this arm matches Value.Text"),
            ("fn f(v Value) { match v { Value.Text, Value.Number => println(v.text), _ => {} } }", text + "also matches Value.Number"),
            ('let v = Value.Text { text: "a" }', "a case has no braces. Write Value.Text(text) to make one, and only the name in a pattern"),
            ('let v = Value.Text {\n    text: "a"\n}', "a case has no braces. Write Value.Text(text) to make one, and only the name in a pattern"),
            # A pointer that has to be read before the argument still names the arm's subject.
            ("fn n() -> int => 1\nfn f(w *Value) {\nvar v = w\nmatch v { Value.Null => put(&v.number, n()), _ => {} } }\nfn put(p *int, n int) { *p = n }",
             "'number' is a field of Value.Number, but this arm matches Value.Null. If the case can have changed since, match again"),
            (arm % "Value.Text | Value.Null => {}", "patterns cannot be joined with | or 'or'. Separate them with a comma, as in 1, 2 => ..."),
            (arm % "Value.Text => {}, else => {}", "write _ for the remaining cases"),
            (arm % "x => {}", "unknown name 'x'. A pattern binds nothing. Write _ for the remaining cases"),
            ("fn f(n int) { match n { 1 => {}, x => {} } }", "unknown name 'x'. A pattern binds nothing. Write _ for the remaining cases"),
            (arm % 'Value.Text if v.text == "a" => {}', "a pattern is only the name of a case. Put the condition inside the arm"),
            ("extern fn f(v Value)", "C has no enums with fields. Declare a pointer to one"),
            ("extern fn f() -> Value", "C has no enums with fields. Declare a pointer to one"),
            ("fn f() -> Value => Value.Null\nprintln(f().text)",
             "store this value with let before reading 'text', so that its case can be tested, as in if v == Value.Text"),
            ("fn f(v ?Value) { match v { Value.Text => {}, _ => {} } }", "?Value may be none. Unwrap it first, as in if let x = value { ... }"),
            ("let v = Value.Text", "'Value.Text' has fields. To make one, write Value.Text(...)"),
            ("let v = Value.Null()", "'Value.Null' has no fields. Write it without parentheses"),
            ('let v = Value.Text("a", "b")', "'Value.Text' expects 1 argument, got 2. It takes (text str)"),
            ("let v = Value.Text(1)", "expected str, found int. Write s = concat(1) in a line before this one, and s here. Put own before it if nothing needs it after this block, or let if something keeps it and has to free it later"),
            ('let v = Value.Text(text: "a")', "arguments have no names. Pass them in order"),
            ('let v = Text("a")', "unknown function 'Text'. It is a case of Value, written Value.Text(...)"),
            ("let v = Null", "unknown name 'Null'. It is a case of Value, written Value.Null"),
            ("let v = Value", "unknown name 'Value', it is a type. Name a case, as in Value.Null"),
            ("let v = Value.Null\nprintln(v.txt)", "Value has no field 'txt', did you mean 'text'?"),
            ("let v = Value.Null\nlet same = v < v", "operator '<' is not defined for Value. Match on it and compare its fields"),
            ("let same = 1 == Value.Null", "cannot compare int with Value.Null"),
            ("let n = Value.Null as int", "cannot cast Value to int"),
            ("let h = hash_of(Value.Null)", "hash_of expects a string, integer, bool or enum, found Value"),
            ('let v = Value.Text("a")\nv.text = "b"', "assignment requires a mutable place. Declare it with var"),
            ("fn f(v Value) { if let Value.Text(s) = v { println(s) } }",
             "let here unwraps an optional and has no patterns. Test a case with if v == Value.Text, then read v.text"),
            ("fn Value.Text(x int) {}", "duplicate declaration 'Value.Text', first declared at main.pylos:4"),
        ):
            with self.subTest(code=code):
                self.assertEqual(self.check(self.VALUE + code, "")["message"], message)
        # An arm that uses the subject as a whole can change or test its case, so
        # its reads are checked at run time.
        for code in (
            arm % "Value.Text => { *v = Value.Number(v.number) }",
            "fn f(v Value) { match v { Value.Text, Value.Number => { if v == Value.Text { println(v.text) } }, _ => {} } }",
            arm % "Value.Text => { change(v)\nprintln(v.number) }",
            arm % "Value.Text => { *v = Value.Null\nprintln(v.number) }",
            arm % "Value.Text => { for i in 0..2 { if i > 0 { println(v.number) }\nchange(v) } }",
            arm % "Value.Text => { match v { Value.Number => println(v.number), _ => {} } }",
            "fn f(v Value) { match v { Value.Null => {}, _ => println(v.text) } }",
        ):
            self.check(self.VALUE + code)
        result = "enum Result[T] { Ok(value T), Error(line int, message str), Empty }\n"
        for code, message in (
            ("enum E { A(x int), B(x str) }", "field 'x' has two types. Cases that share a field name must give it the same type"),
            ("enum E[T] { A(x T), B(x int) }\nlet e E[str] = E.A(\"a\")", "field 'x' has two types. Cases that share a field name must give it the same type, in E[str] needed at main.pylos:2"),
            ("enum E { A(x int, x int) }", "duplicate field 'x'"),
            ("enum E { A(x int), A }", "duplicate case 'A'"),
            ("enum E { A(), B }", "a case without fields has no parentheses"),
            ("enum E { A(*E), B }", "expected a name and then a type, as in count int"),
            ("enum E { A(List[E]), B }", "expected a name and then a type, as in count int"),
            ("enum E { A { x int }, B }", "write the fields of a case in parentheses, as in Text(text str)"),
            ("enum E { A, B(e E) }", "recursive or excessively nested value type 'E', use a pointer to break cycles"),
            ("struct S { e E }\nenum E { A(s S), B }", "recursive or excessively nested value type 'E', use a pointer to break cycles"),
            (result + "let r = Result.Empty", "cannot infer the type parameters of 'Result.Empty'. Write the type, as in let x Result[int] = Result.Empty"),
            (result + 'let r Result[int] = Result.Ok("a")', "expected Result[int], found Result[str]"),
            (result + "let r Result = Result.Ok(1)", "'Result' needs type arguments, such as Result[int]"),
            (result + "let r = Result.Ok(1)\nmatch r { Result.Ok => {} }", "non-exhaustive match, add Result.Error and Result.Empty, or end with '_ => ...'"),
            (result + "let r = Result.Ok(1)\nmatch r { Result.Ok(x) => {}, _ => {} }", "a pattern is only the name of a case. Write Result.Ok => and read r.value"),
            ("enum C { " + ", ".join(f"C{i}" for i in range(9)) + " }\nfn f(c C) { match c { C.C0 => {} } }",
             "non-exhaustive match, add C.C1, C.C2, C.C3, C.C4, C.C5, C.C6, C.C7 and C.C8, or end with '_ => ...'"),
        ):
            with self.subTest(code=code):
                self.assertEqual(self.check(code, "")["message"], message)
        self.check("enum E[T] { A(x T), B(x int) }\nlet e E[int] = E.A(1)")
        self.check("enum S { A(xs []int), B }\nlet s = S.A([1, 2])", "found an array. One converts by itself only for a parameter")
        self.check("enum E { A(x int, y i64), B(y int, x i64), C(next *E, all []E) }")

    def test_methods_resolve_by_type(self):
        self.script("""struct Box[T] { item T }
struct Plain { item int }
enum Color { Red, Green }
fn Box.of[T](item T) -> Box[T] => Box { item: item }
fn Box.set[T](b *Box[T], item T) { b.item = item }
fn Box.get[T](b Box[T]) -> T => b.item
fn Plain.get(p *Plain) -> int => -p.item
fn int.double(n int) -> int => n * 2
fn i64.half(n int) -> int => n / 2
fn Color.is_red(c Color) -> bool => c == Color.Red
fn read[T](x *T) -> int => x.get()
fn next(n *int) -> *int { *n += 1; return n }
var b = Box.of(4)
b.set(b.get().double() + 1)
var p = Plain { item: 7 }
let at = &b
let words Box[str] = Box.of("w")
var calls = 0
println(b.get(), at.get(), words.get(), " ", read(&b), " ", read(&p), " ", Color.Green.is_red())
println(next(&calls).double(), " ", 9.half().double(), " ", int.double(3), " ", calls)
{ }""".replace("\n{ }", ""), b"99w 9 -7 false\n2 8 6 1\n")
        for code, reason in (
            ("fn Missing.f(x int) {}", "unknown type 'Missing'"),
            ("fn void.f() {}", "unknown type 'void'"),
            ("fn int.f(x int) {}\nfn i64.f(x int) {}", "duplicate declaration"),
            ("struct P { x int }\nfn P.f(p P) {}\nlet P = 3\nP.f()", "has no method"),
        ):
            self.check(code, reason)

    def test_references_to_local_storage_are_traced_through_calls(self):
        pre = """import "std/io"
import "std/text"
struct Node { value int, next *Node }
fn same(xs []int) -> []int => xs
fn rest(xs []int) -> []int {
    let tail = xs[1..]
    if len(xs) > 5 { return tail[1..] } else if len(xs) > 4 { return same(xs) }
    return view(data(tail), len(tail))
}
fn pick[T](first []T, second []T) -> []T => second
fn copy(xs []int) -> []int {
    let result = alloc(int, len(xs))
    for i in 0..len(xs) { result[i] = xs[i] }
    return result
}
fn either(xs []int, ys []int) -> []int {
    if len(xs) > 0 { return xs }
    return ys
}
fn inner(xs []int) -> []int {
    for i in 0..3 { let xs = alloc(int, 1); return xs }
    return xs
}
fn next(n *Node) -> *Node => n.next
fn value(n *Node) -> *int => &n.value
fn loop(xs []int, n int) -> []int {
    if n > 0 { return loop(xs, n - 1) }
    return xs
}
fn label(good bool) -> str => match good { true => "good", false => arg(0) }
fn maybe(good bool) -> str => match good { true => "good", false => "" }
fn find(xs []int) -> ?[]int => alloc(int, len(xs))
fn blocks(xs []int, ys []int) -> []int {
    let tail = xs[1..]
    if len(xs) > 9 { let tail = ys; println(len(tail)) } else { let ys = tail; return ys }
    return tail
}
fn letters(r str) -> str {
    if let r = r.find("x") { println(r) }
    let r2 = "note"
    if len(r) > 3 { return r2 }
    return "literal"
}
"""
        for code in ("fn f() -> []int => same([1, 2])", "fn f() -> []int => rest([1, 2])",
                     "fn f(xs []int) -> []int => pick(xs, [1, 2])",
                     "fn f(xs []int) -> []int => blocks([1, 2], xs)",
                     "fn f() -> []int { let xs = same([1]); return xs }",
                     "fn f() -> []int { var a = [1]; return same(a[..]) }",
                     "fn f() -> ?*int { var n = Node { value: 1, next: null }; return value(&n) }"):
            with self.subTest(code=code):
                self.check(pre + code, "local storage")
        for code in ('if let home = io_env("HOME") { free(home) }', "free(label(true))", 'free(letters("a"))'):
            with self.subTest(code=code):
                self.check(pre + code, "cannot free borrowed storage")
        # Each of these is correct for some value of its arguments.
        self.check(pre + """fn a() -> []int => copy([1, 2])
fn b(xs []int) -> []int => pick([1, 2], xs)
fn c(xs []int) -> []int => either(xs, [1])
fn d() -> []int => inner([1])
fn e(n *Node) -> *Node { var first = Node { value: 1, next: n }; return next(&first) }
fn f() -> int { let xs = same([1, 2]); return xs[0] + len(rest([1, 2])) }
fn g(xs []int) -> []int => loop(xs, 3)
free(maybe(false))
free(copy(same([1])))
if let home = io_env("HOME") { free(concat(home, "")) }""")

    def test_own_rejects_what_would_free_twice_or_too_early(self):
        pre = """import "std/json"
import "std/list"
import "std/map"
import "std/text"
struct Plain { n int }
struct Timer { n int }
fn Timer.free(t *Timer) -> bool => t.n > 0
struct Loud { n int }
fn Loud.free(t Loud) -> ?str => none
struct Odd { n int }
fn Odd.free(t Odd, how int) {}
struct Row { names List[str], next *List[str] }
struct Text { s str }
enum Result { Ok(text str), Error(message str) }
fn first(s str) -> str => s[..1]
fn same(s str) -> str { let t = first(s); return t }
fn make[T](x T) -> T => x
fn keep[T](x T) { own y = make(x) }
"""
        make = 'own s = concat("a")\n'
        tree = "struct Tree { left *Tree }\nfn Tree.free(t *Tree) { free(t) }\n"
        maybe = "fn f(n int) -> ?str => none\n"
        show = "fn show(s str) {}\n"
        row = "var rows List[Text] = List.new()\n"
        kept = 'own kept List[str] = List.new()\n'
        names = "fn f() -> List[str] { " + make + "var out List[str] = List.new()\nout.push(s)\n"
        used = "this thread uses 's', which is freed at the end of its block. "
        cases = [
            # Freed a second time.
            (make + "free(s)", "own already frees 's' at the end of its block. Remove this call, or declare s with let", 2),
            (make + "defer free(s)", "own already frees 's'", 2),
            (make + "if len(s) > 0 { free(s) }", "own already frees 's' at the end of its block, so this is a mistake whenever it runs. Remove this call, or declare s with let", 2),
            ("own xs List[int] = List.new()\nxs.free()", "own already frees 'xs'", 2),
            ("own xs List[int] = List.new()\ndefer xs.free()", "own already frees 'xs'", 2),
            ("own xs List[int] = List.new()\nList.free(&xs)", "own already frees 'xs'", 2),
            ('own doc = json_parse("1")\ndoc.free()', "own already frees 'doc'", 2),
            (make + "let t = s\nfree(t)", "cannot free borrowed storage", 3),
            # Assigned as a whole.
            (make + 's = concat("b")', "'s' keeps its first value, which is freed at the end of its block. "
             "Write another own, or declare s with var and free each value", 2),
            ('own s ?str = none\ns = concat("b")', "'s' keeps its first value", 2),
            ("fn f() -> ?str => none\n" + make + "s = f() else return", "'s' keeps its first value", 3),
            # Not the block's to free.
            ('own s = "literal"', "own frees a value at the end of its block, and this one is borrowed. "
             'Write let s, or own a copy, as in own s = concat("literal")', 1),
            ("own s = arg(0)", "own a copy, as in own s = concat(arg(0))", 1),
            # Every fallback and arm counts.
            (maybe + 'own s = f(1) else "lit"', "own frees a value at the end of its block, and this one is borrowed. "
             'Write concat("lit"), or leave there, as in else return', 2),
            (maybe + 'let other = "x"\nown s = f(1) else other', "Write concat(other), or leave there", 3),
            (maybe + 'own s = f(1) else f(2) else "d"', 'Write concat("d"), or leave there', 2),
            ('import "std/io"\nown s = io_env("HOME") else ""', "Write let s, or own a copy, as in own s = concat(io_env(\"HOME\") else \"\")", 2),
            ("fn f() -> ?[]int => none\nlet a = alloc(int, 1)\nown b = f() else a", "Leave there, as in else return, or give a new value", 3),
            ('own s = match argc() {\n    0 => "zero",\n    _ => concat(1)\n}', 'this one is borrowed. Write concat("zero")', 2),
            ('own s = match argc() {\n    0 => concat(1),\n    1 => match argc() { 0 => "", _ => "b" },\n    _ => "c"\n}', 'this one is borrowed. Write concat("b")', 3),
            (maybe + 'own s = match argc() { 0 => f(1) else "x", _ => "" }', 'this one is borrowed. Write concat("x")', 2),
            # An item stays in its collection.
            ('var m Map[str, List[int]] = Map.new()\nown xs = m.get("a") else return', "this one is borrowed. "
             'Write let xs. If this block has to free the item, take it out with m.remove("a")', 2),
            ('var m Map[str, str] = Map.new()\nown s = m.get("a") else ""', 'Write let s. If this block has to free the item, take it out with m.remove("a")', 2),
            ("var xs List[str] = List.new()\nown x = xs[0]", "Write let x. If this block has to free the item, take it out with xs.remove(0)", 2),
            ("fn f(xs []str) { own x = xs[0] }", "Write let x, or own a copy, as in own x = concat(xs[0])", 1),
            ("fn f(rows []Text) { own x = rows[0].s }", "own a copy, as in own x = concat(rows[0].s)", 1),
            ("fn f(p *List[int]) { own x = *p }", "this one is borrowed. Write let x", 1),
            ("var m Map[str, str] = Map.new()\nfor e in m { own k = e.key }", "own a copy, as in own k = concat(e.key)", 2),
            ('import "std/text"\nvar it = "a b".words()\nown w = it.next() else return', "this one is borrowed. Write let w", 3),
            ('own doc = json_parse("1")\nown s = doc.root.to_str() else return', "this one is borrowed. Write let s", 2),
            # The owner is another variable.
            ("fn f(s str) { own x = s }", "this one is borrowed. Write let x. If the function is to free its parameter, write defer free(s)", 1),
            ("fn f(xs List[int]) { own x = xs }", "write defer xs.free()", 1),
            ("let a = concat(1)\nown x = a\nfree(a)", "Write let x. If this block has to free the value, declare a with own", 2),
            ("for x in [concat(1)] { own y = x }", "Write let y, or own a copy, as in own y = concat(x)", 1),
            ("const name = \"a\"\nown x = name", "own a copy, as in own x = concat(name)", 2),
            ("fn f(s str) { own x = same(s) }", "own a copy, as in own x = concat(same(s))", 1),
            ("fn Text.free(t Text) { free(t.s) }\nown t = Text { s: concat(1) }\nown s = t.s", "this one is borrowed. Write let s", 3),
            (make + "own t = s", "this one is borrowed", 2),
            (make + "own t = s.trim()", "this one is borrowed", 2),
            ("own xs List[int] = List.new()\nown ys = xs", "this one is borrowed. Write let ys", 2),
            ("var a = [1, 2]\nown b = a[..]", "this one is borrowed. Write let b", 2),
            ("let a = alloc(int, 2)\nown b = a[1..]", "this one is borrowed", 2),
            ("var n = 1\nown p = &n", "this one is borrowed", 2),
            ('import "std/io"\nown home = io_env("HOME") else return', "this one is borrowed. Write let home", 2),
            ('let name = "a"\nown x = name', "Write let x, or own a copy, as in own x = concat(name)", 2),
            # Nothing to free.
            ("own n = 1", "own frees a value at the end of its block, and int has nothing to free. Write let n", 1),
            ("own n = \"1\".to_int()", "?int has nothing to free. Write let n", 1),
            ("own p = Plain { n: 1 }", "Plain has nothing to free. Write let p, or declare fn Plain.free", 1),
            ("own o = Odd { n: 1 }", "own frees a value with Odd.free, which must take only the value. Write let o, and free it yourself", 1),
            ("own a = [1, 2]", "[2]int has nothing to free. Write let a", 1),
            ("keep(1)", "int has nothing to free. Write let y, in keep[int]", None),
            ("own l = Loud { n: 1 }", "nothing would use the ?str that Loud.free returns. Write let l, and defer a function of your own that tests it", 1),
            ("own _ = concat(1)", "own needs a name, as in own x = value", 1),
            ("own xs List[int]", "Write own xs List[int] = List.new()", 1),
            # A returned view of what the return frees.
            ("fn f() -> str { " + make + "return s[1..] }", "this refers to 's', which is freed here. "
             "Return a copy, as in concat(s[1..])", 2),
            ("fn f() -> *int { own xs = alloc(int, 1)\nreturn &xs[0] }", "this refers to 'xs'", 2),
            ("fn f() -> str { " + make + "return s.trim() }", None, 2),
            ("fn f() -> str { " + make + "return same(s) }", "this refers to 's'", 2),
            ("fn f() -> ?str { " + make + "let t = first(s)\nreturn t }", "this refers to 's'", 3),
            ("fn f() -> str { " + make + 'return match len(s) { 0 => "", _ => s[1..] } }', "this refers to 's'", 2),
            (maybe + "struct Name { s str }\nfn g() -> Name { " + make + "return match 1 { 1 => Name { s: f(1) else s }, _ => Name { s } } }", "this refers to 's', which is freed here", 4),
            # An optional may hold it, too.
            (maybe + "if own s = f(1) { free(s) }", "own already frees 's' at the end of its block", 2),
            (maybe + "while own s = f(1) { s = concat(1) }", "'s' keeps its first value", 2),
            ('import "std/io"\nif own s = io_env("HOME") {}', "this one is borrowed. Write let s", 2),
            ('if own n = "1".to_int() {}', "int has nothing to free. Write let n", 1),
            (maybe + kept + "while own s = f(1) { kept.push(s) }", "'s' is freed at the end of its block, and kept lasts longer", 3),
            (maybe + "if own _ = f(1) {}", "own needs a name", 2),
            ('fn f() -> str { own s ?str = concat("a")\nif let t = s { return t }\nreturn "" }', "this refers to 's'", 2),
            ("fn f() -> str { own b = alloc(byte, 1)\nreturn text(b) }", "this refers to 'b'", 2),
            ("fn f() -> []int { own xs List[int] = List.new()\nreturn xs.view() }", "this refers to 'xs'", 2),
            ("fn f() -> []int { own xs List[int] = List.new()\nreturn xs[..] }", "this refers to 'xs'", 2),
            ("fn f() -> *int { own xs List[int] = List.new()\nreturn &xs[0] }", "this refers to 'xs'", 2),
            ("fn f() -> List[int] { own xs List[int] = List.new()\nlet ys = xs\nreturn ys }", "this refers to 'xs'", 3),
            ("fn f() -> str { own b = Builder.new()\nreturn b.view() }", "this refers to 'b'", 2),
            ("fn f() -> str { own w = JsonWriter.new()\nreturn w.view() }", "this refers to 'w'", 2),
            ("fn f() -> *int { own m Map[str, int] = Map.new()\nreturn m.at(\"a\") }", "this refers to 'm'", 2),
            ("fn f() -> *int { own t = Text { s: \"\" }\nreturn null }\nfn Text.free(t Text) {}\nfn g() -> *str { own t = Text { s: \"\" }\nreturn &t.s }", "this refers to 't'", 5),
            # Kept in a collection that lasts longer.
            ("fn f(xs *List[str]) { " + make + "xs.push(s) }", "'s' is freed at the end of its block, and xs lasts longer. "
             "Store a copy, or declare s with let and free it yourself", 2),
            ("fn f(r *Row) { " + make + "r.names.insert(0, s) }", "and r.names lasts longer", 2),
            ("fn f(rows List[List[str]]) { " + make + "rows[0].push(s) }", "and rows[0] lasts longer", 2),
            ("var m Map[str, int] = Map.new()\ndefer m.free()\n" + make + "m.set(s, 1)", "and m lasts longer", 4),
            ("var m Map[int, str] = Map.new()\ndefer m.free()\nfor i in 0..2 { " + make + "m.set(i, s) }", "and m lasts longer", 4),
            ("own xs List[str] = List.new()\n" + make + "xs.push(s)", "and xs lasts longer", 3),
            ("own xs List[?str] = List.new()\n" + make + "List.push(&xs, s)", "and xs lasts longer", 3),
            (kept + "if true { " + make + "kept[0] = s }", "'s' is freed at the end of its block, and kept[0] lasts longer. "
             "Store a copy, declare kept after s, or declare s with let and free it yourself", 3),
            ("fn f(xs *List[str]) { " + make + "xs[0] = s }", "and xs[0] lasts longer. Store a copy, or declare s with let", 2),
            (kept + "if true { " + make + "let t = s\nkept.push(t) }", "this refers to 's', which is freed at the end of its block, and kept lasts longer", 4),
            # So does what takes it along, or a view of it.
            (row + "if true { " + make + "rows.push(Text { s }) }", "this refers to 's', which is freed at the end of its block, and rows lasts longer. "
             "Store a copy, declare rows after s, or declare s with let and free it yourself", 3),
            (row + "if true { " + make + "let r = Text { s }\nrows.push(r) }", "this refers to 's'", 4),
            (row + "if true { " + make + "rows[0] = Text { s: same(s) } }", "and rows[0] lasts longer", 3),
            (row + "if true { " + make + 'rows.push(match 1 { 1 => Text { s: "" }, _ => Text { s } }) }', "this refers to 's'", 3),
            ("var all List[Result] = List.new()\nif true { " + make + "all.push(Result.Ok(s)) }", "this refers to 's'", 3),
            ("var pairs List[[2]str] = List.new()\nif true { " + make + 'pairs.push(["", s]) }', "this refers to 's'", 3),
            ("fn f(xs *List[str]) { " + make + "xs.push(s[1..]) }", "this refers to 's'", 2),
            ("fn f(xs *List[str]) { " + make + "xs.push(s.trim()) }", "this refers to 's'", 2),
            ("fn f(xs *List[str], n ?str) { " + make + "xs.push(n else s) }", "this refers to 's'", 2),
            ("fn f(xs *List[str]) { own w = JsonWriter.new()\nxs.push(w.view()) }", "this refers to 'w'", 2),
            ('fn f(xs *List[Json]) { own doc = json_parse("1")\nxs.push(doc.root) }', "this refers to 'doc'", 2),
            ("var m Map[str, int] = Map.new()\nif true { " + make + "*m.at(s) += 1 }", "'s' is freed at the end of its block, and m lasts longer", 3),
            ("var m Map[str, int] = Map.new()\nif true { " + make + "let n = m.at(s[1..]) }", "this refers to 's'", 3),
            ("var m Map[int, str] = Map.new()\nif true { " + make + "*m.at(1) = s }", "and *m.at(1) lasts longer. Store a copy, declare m after s", 3),
            ("var m Map[int, List[str]] = Map.new()\nif true { " + make + "m.at(1).push(s) }", "and m.at(1) lasts longer", 3),
            ("var m Map[int, Row] = Map.new()\nif true { " + make + "m.at(1).names.push(s) }", "and m.at(1).names lasts longer", 3),
            # An assignment keeps it too.
            ('var last = ""\nfor i in 0..2 { own s = concat(i)\nlast = s }', "'s' is freed at the end of its block, and last lasts longer. "
             "Store a copy, declare last after s, or declare s with let and free it yourself", 3),
            ('var last ?str = none\nif true { ' + make + "last = s.trim() }", "this refers to 's'", 3),
            ('var last = Text { s: "" }\nif true { ' + make + "last = Text { s } }", "this refers to 's'", 3),
            ('var last = Text { s: "" }\nif true { ' + make + "last.s = s }", "and last.s lasts longer. Store a copy, declare last after s", 3),
            ("fn f(t *Text) { " + make + "t.s = s }", "and t.s lasts longer. Store a copy, or declare s with let", 2),
            ("fn f(xs []str) { " + make + "xs[0] = s }", "and xs[0] lasts longer", 2),
            ("own xs = alloc(str, 2)\nfor i in 0..2 { own s = concat(i)\nxs[i] = s }", "and xs[i] lasts longer", 3),
            ("fn f() -> str { " + make + 'var last = ""\nlast = s\nreturn last }', "this refers to 's', which is freed here", 4),
            ("fn f() -> Text { " + make + "let t = Text { s }\nreturn t }", "this refers to 's', which is freed here", 3),
            ("struct Both { all [2]str }\nfn f() -> Both { " + make + 'return Both { all: ["", s[1..]] } }', "this refers to 's', which is freed here", 3),
            # A thread may use it until it is joined.
            (show + "fn f() { " + make + "let t = spawn show(s)\nif len(s) > 0 { return }\njoin(t) }", "this thread uses 's', which is freed at the end of its block. The way out on line 22 has no join before it. "
             "Write join(t) before that on every way, or defer join(t) after this line. No other form of join counts", 3),
            (show + "fn f() -> thread { " + make + "return spawn show(s) }", used + "Keep the thread in a variable t, and write join(t) before that. No other", 3),
            (show + "fn f() -> thread { " + make + "let t = spawn show(s[1..])\nreturn t }", used + "The way out on line 22 has no join", 3),
            (show + "fn f() { " + make + "spawn show(s) }", used + "Keep the thread", 3),
            (show + "fn f() { " + make + "let _ = spawn show(s) }", used + "Keep the thread", 3),
            (show + "fn Text.show(t *Text) {}\nfn f() { own t = data(alloc(Text, 1))\nlet u = spawn t.show() }", "this thread uses 't', which is freed", 4),
            (show + "for i in 0..3 { own s = concat(i)\nlet t = spawn show(s)\nif i == 1 { continue }\njoin(t) }", used + "The way out on line 22", 3),
            (show + "var ts List[thread] = List.new()\nfor i in 0..3 { own s = concat(i)\nts.push(spawn show(s)) }\nfor t in ts { join(t) }",
             used + "That is in each pass of the loop on line 21, and ts is from before it. Join the thread there, with let t = spawn f(x) and join(t) in place of ts, or declare s before the loop", 4),
            (show + make + "let t = spawn show(s)\nlet u = spawn show(s)\njoin(t)", used + "Write join(u)", 4),
            (show + make + "own ts = alloc(thread, 2)\nts[0] = spawn show(s)\nif argc() > 0 { return }\njoin(ts[0])", used + "The way out on line 23 has no join before it. After the last spawn, write for t in ts", 4),
            # A collection that has stored an owned value refers to it.
            (names + "return out }", "this refers to 's', which is freed here. Store a copy of s instead, or declare s with let", 4),
            (names + "let more = out\nreturn more }", "this refers to 's'", 5),
            (names + "out.push(\"b\")\nout.reserve(9)\nif len(out) > 1 { println(1) } else { out.push(\"c\") }\nreturn out }", "this refers to 's'", 7),
            ("fn f() -> List[str] { " + make + "own out List[str] = List.new()\nout.insert(0, s)\nreturn out }", "this refers to 's'", 4),
            ("fn f() -> List[str] { " + make + "let t = s\nvar out List[str] = List.new()\nout.push(t)\nreturn out }", "this refers to 's'", 5),
            ("fn f() -> List[str] { " + make + 'var out List[str] = List.new()\nout.push("")\nout[0] = s\nreturn out }', "this refers to 's'", 5),
            ("fn f() -> Row { " + make + "var out = Row { names: List.new(), next: null }\nout.names.push(s)\nreturn out }", "this refers to 's'", 4),
            ("fn f() -> ?Row { " + make + "var out List[str] = List.new()\nout.push(s)\nreturn Row { names: out, next: null } }", "this refers to 's'", 4),
            ("enum Got { All(names List[str]), No }\nfn f(c bool) -> Got { " + make + "var out List[str] = List.new()\n"
             "if c { out.push(s) } else { out.clear()\nreturn Got.No }\nreturn Got.All(out) }", "this refers to 's'", 6),
            ("fn f() -> Map[int, str] { " + make + "own m Map[int, str] = Map.new()\nm.set(1, s)\nreturn m }", "this refers to 's'", 4),
            ("fn f() -> Map[str, int] { " + make + "own m Map[str, int] = Map.new()\nm.set(s, 1)\nm.set(\"b\", 2)\nreturn m }", "this refers to 's'", 5),
            ("var kept List[str] = List.new()\nif true { " + make + "var out List[str] = List.new()\nout.push(s)\nkept = out }", "this refers to 's', which is freed at the end of its block, and kept lasts longer", 5),
            ("own all List[List[str]] = List.new()\n" + make + "var out List[str] = List.new()\nout.push(s)\nall.push(out)",
             "this refers to 's', which is freed at the end of its block, and all lasts longer", 5),
            # A view of a local variable is not one of the owned value beside it.
            ("fn second(s str, t []int) -> []int => t\nfn f() -> []int { " + make + "var local = [1, 2]\nreturn second(s, local[..]) }", "cannot return a reference to local storage", 4),
            ("fn second(s str, t []int) -> []int => t\nfn f() -> []int { " + make + "var local = [1, 2]\nlet t = second(s, local[..])\nreturn t }", "cannot return a reference to local storage", 5),
            ('fn f() -> str { own s ?str = concat("a")\nif let t = s { return t }\nreturn "" }', "freed here. Return a copy, as in concat(t)", 2),
            # A pointer to something that has its own free.
            (tree + "own t = data(alloc(Tree, 1))\nt.free()", "own already frees 't' at the end of its block. Remove this call, or declare t with let", 4),
            (tree + "own t = data(alloc(Tree, 1))\ndefer Tree.free(t)", "own already frees 't'", 4),
            (tree + "own t = data(alloc(Tree, 1))\nfree(t)", "own already frees 't'", 4),
            ("fn Row.free(r Row) {}\nown r = data(alloc(Row, 1))\nr.free()", "own already frees 'r'", 3),
            ("own t = data(alloc(Loud, 1))", "nothing would use the ?str that Loud.free returns. Write let t", 1),
        ]
        for code, message, line in cases:
            with self.subTest(code=code):
                found = self.check(pre + code, message if message else "this refers to 's'")
                if line:
                    self.assertEqual(found["line"], pre.count("\n") + line)
        # concat takes no optional, so there is no copy to suggest.
        found = self.check('import "std/io"\nown home = io_env("HOME") else return', "borrowed. Write let home")
        self.assertNotIn("concat", found["message"])

    # What a thread is given, and which joins count for it. An owned value and an arena have the
    # same rule, so each case runs with both.
    THREADS = """import "std/list"
import "std/map"
import "std/text"
struct Row { s str, n int, next *Row, all List[str] }
struct Pool { ts List[thread] }
enum Part { Text(s str), None }
fn show(s str) {}
fn use(xs []int) {}
fn one(p *int) {}
fn row(r Row) {}
fn Row.go(r *Row) {}
fn list(xs *List[str]) {}
fn many(xs []str) {}
fn some(p Part) {}
fn count(m Map[str, int]) {}
fn idle() {}
fn same(s str) -> str => s
fn maybe(s str) -> ?str => s
fn keep(r *Row, s str) { r.s = s }
fn wait(ts []thread) { for t in ts { join(t) } }
fn idle_list() -> []thread => []
fn clob(ts []thread) -> int { ts[0] = spawn idle(); return 0 }
fn clob_it(ts []thread) { ts[0] = spawn idle() }
fn reverse(ts []thread) {}
fn sort(ts []thread) {}
fn swap(ts []thread, i int, j int) {}
fn show_at(s str, n int) {}
fn maybe_int(n int) -> ?int => n
fn arg_count() -> int => argc()
const SIZE = 5
fn start(s str) -> thread => spawn show(s)
fn Pool.wait(p *Pool) { for t in p.ts { join(t) } }
fn go(n int, other str) {
"""
    BLOCKS = (("own", "{ own s = concat(1); own xs = alloc(int, 4); own rows = alloc(Row, 2); rows[0].s = s\n"),
              ("arena", "arena { let s = concat(1); let xs = alloc(int, 4); let rows = alloc(Row, 2); rows[0].s = s\n"))

    def threads(self, cases, messages):
        for kind, block in self.BLOCKS:
            for code in cases:
                with self.subTest(kind=kind, code=code):
                    self.check(self.THREADS + block + code + "\n} }", messages and messages[kind])

    def test_a_join_of_a_thread_counts_in_two_forms(self):
        self.threads((
            "let t = spawn show(s); join(t)",
            "var t = spawn show(s); println(1); join(t)",
            "join(spawn show(s))",
            "let t = spawn show(s); defer join(t); if n > 0 { return }",
            "let a = spawn show(s); let b = spawn show(s); join(a); join(b)",
            "let t = spawn show(s); if n > 0 { join(t); return }; join(t)",
            "let t = spawn show(s); if n > 0 { join(t) } else { join(t) }",
            "let t = spawn show(s); match n { 0 => join(t), _ => { println(1); join(t) } }",
            "for i in 0..3 { let t = spawn show(s); if i == n { join(t); continue }; join(t) }",
            "for i in 0..3 { let t = spawn show(s); join(t); if i == n { break } }",
            "let t = spawn show(s); let k = maybe(other) else { join(t); return }; join(t); println(k)",
            "let t = spawn show(s); if n > 9 { panic(\"no\") }; join(t)",
            "let t = spawn show(s); for t in 0..2 { println(t) }; join(t)",
            "if n > 0 { let t = spawn show(s); join(t) }",
            "let ts = alloc(thread, 4); for i in 0..4 { ts[i] = spawn show(s) }; for t in ts { join(t) }; free(ts)",
            "own ts = alloc(thread, 4); for i in 0..4 { ts[i] = spawn show(s) }; for i in 0..len(ts) { join(ts[i]) }",
            "let ts = alloc(thread, 4); for i in 0..2 { for j in 0..2 { ts[i * 2 + j] = spawn show(s) } }; for i, t in ts { println(i); join(t) }",
            "let ts = alloc(thread, 4); var i = 0; while i < 4 { ts[i] = spawn show(s); i += 1 }; for t in ts { join(t) }",
            "let ts = alloc(thread, 4); for i in 0..4 { if i == n { ts[i] = spawn show(s) } else { ts[i] = spawn idle() } }; for t in ts { join(t) }",
            "let ts = alloc(thread, 4); for i in 0..2 { ts[i] = spawn show(s) }; for i in 2..4 { ts[i] = spawn show(s) }; for t in ts { join(t) }",
            "let ts = alloc(thread, 2); ts[0] = spawn show(s); ts[1] = spawn show(s); for t in ts { join(t) }",
            "var ts [4]thread = [spawn show(s); 4]; for i in 1..4 { ts[i] = spawn show(s) }; for t in ts { join(t) }",
            "let ts = [spawn show(s); 1]; for t in ts { join(t) }",
            "let ts = [spawn show(s), spawn show(s[1..])]; for t in ts { join(t) }",
            # Each store has a place of its own.
            "let ts = alloc(thread, 9); for i in 0..n { ts[i] = spawn show(s) }; for i in n..9 { ts[i] = spawn show(s) }; for t in ts { join(t) }",
            "let ts = alloc(thread, 9); let k = len(xs); for i in 0..k { ts[i] = spawn show(s) }; println(xs[..]); for i in k..9 { ts[i] = spawn idle() }; for t in ts { join(t) }",
            "let ts = alloc(thread, 9); for i in 1..=8 { ts[i - 1] = spawn show(s) }; for t in ts { join(t) }",
            "let ts = alloc(thread, 9); ts[0] = spawn show(s); for i in 1..9 { ts[i] = spawn show(s) }; for t in ts { join(t) }",
            "let ts = alloc(thread, 9); for i in 8..=0 by -1 { ts[i] = spawn show(s) }; for t in ts { join(t) }",
            "let ts = alloc(thread, 9); for i, x in xs { println(x); ts[i] = spawn show(s) }; for t in ts { join(t) }",
            "let ts = alloc(thread, 9); var i = 8; while i >= 0 { ts[i] = spawn show(s); i -= 1 }; for t in ts { join(t) }",
            "let ts = alloc(thread, 9); var k = 0; for x in xs { if x > 0 { ts[k] = spawn show(s); k += 1 } }; for t in ts { join(t) }",
            "let ts = alloc(thread, 9); for i in 0..3 { for j in 0..n { ts[j + i * n] = spawn show(s) } }; for t in ts { join(t) }",
            "let ts = alloc(thread, 9); for _ in 0..2 { for i in 0..9 { ts[i] = spawn show(s) }; for t in ts { join(t) } }",
            "let ts = alloc(thread, 9); ts[n + 1] = spawn show(s); for t in ts { join(t) }",
            "{ var ts = [spawn idle()]; wait(ts[..]) }; let ts = alloc(thread, 9); ts[0] = spawn show(s); for t in ts { join(t) }",
            "var ts List[thread] = List.new(); defer ts.free(); for _ in 0..4 { ts.push(spawn show(s)) }; for t in ts { join(t) }; if n > 0 { return }",
            "var ts List[thread] = List.new(); ts.push(spawn show(s)); for t in ts { if n > 0 { join(t); continue }; join(t) }; ts.push(spawn show(s)); for t in ts { join(t) }",
            # Nothing is freed after a loop that does not end.
            "spawn show(s); while true { sleep(0.1) }",
            "if n > 0 { spawn show(s); while true { sleep(0.1) } }; println(s)",
            "while true { spawn show(s); sleep(0.1) }",
        ), None)

    def test_a_thread_without_a_join_in_one_of_the_two_forms_is_rejected(self):
        messages = {"own": "this thread uses 's', which is freed at the end of its block. ",
                    "arena": "this thread uses memory of the arena, which is released when the block ends. "}
        self.threads((
            "spawn show(s)",
            "let _ = spawn show(s)",
            "let t = spawn show(s)",
            # A join of something else.
            "let t = spawn show(s); let u = spawn idle(); join(u)",
            "let t = spawn show(s); join(spawn idle())",
            "let t = spawn show(s); join(start(other))",
            "let t = spawn show(s); let u = spawn idle(); defer join(u)",
            "let t = spawn show(s); let u = [spawn idle()]; for x in u { join(x) }",
            "let t = spawn show(s); { let t = spawn idle(); join(t) }",
            # One way without it.
            "let t = spawn show(s); if n > 0 { join(t) }",
            "let t = spawn show(s); if n > 0 { return }; join(t)",
            "let t = spawn show(s); match n { 0 => join(t), _ => {} }",
            "let t = spawn show(s); let k = maybe(other) else { return }; join(t); println(k)",
            "let t = spawn show(s); let k = maybe(other) else return; join(t); println(k)",
            "let t = spawn show(s); for _ in 0..n { join(t) }",
            "for i in 0..3 { let t = spawn show(s); if i == n { continue }; join(t) }",
            "for i in 0..3 { if i == n { spawn show(s); break } }",
            "for i in 0..3 { if i == n { spawn show(s); continue } }",
            "for i in 0..3 { let t = spawn show(s); if i == n { break }; join(t) }",
            "spawn show(s); while true { break }",
            "spawn show(s); while true { if n > 0 { return } }",
            "spawn show(s); while true { let k = maybe(other) else break; println(k) }",
            "if n > 0 { let t = spawn show(s); defer println(1) }",
            # Another value in the variable.
            "var t = spawn show(s); t = spawn idle(); join(t)",
            "var t = spawn idle(); join(t); t = spawn show(s); join(t)",
            "var t = spawn show(s); defer join(t); t = spawn idle()",
            "var t = spawn show(s); let p = &t; *p = spawn idle(); join(t)",
            # Forms that would need proof.
            "var t = spawn show(s); let p = &t; join(*p)",
            "let t = spawn show(s); let u = t; join(u)",
            "let t = spawn show(s); let u = spawn show(s); for x in [t, u] { join(x) }",
            "let t = spawn show(s); let u = [t]; join(u[0])",
            "var t ?thread = none; t = spawn show(s); if let x = t { join(x) }",
            "var p = Pool { ts: List.new() }; p.ts.push(spawn show(s)); p.wait()",
            "var p = Pool { ts: List.new() }; p.ts.push(spawn show(s)); for t in p.ts { join(t) }",
            "let t = match n { 0 => spawn show(s), _ => spawn idle() }; join(t)",
            "var m Map[int, thread] = Map.new(); m.set(1, spawn show(s)); for _, t in m { join(t) }",
        ), messages)
        self.threads((
            # One item, some items, or only some of the time.
            "let ts = alloc(thread, 1); ts[0] = spawn show(s); join(ts[0])",
            "let ts = alloc(thread, 2); ts[1] = spawn show(s); for t in ts[1..] { join(t) }",
            "let ts = alloc(thread, 2); ts[1] = spawn show(s); for i in 0..2 { join(ts[i]) }",
            "let ts = alloc(thread, 2); ts[1] = spawn show(s); for i in 1..len(ts) { join(ts[i]) }",
            "let ts = alloc(thread, 2); ts[1] = spawn show(s); wait(ts)",
            "let ts = alloc(thread, 2); ts[1] = spawn show(s); let us = ts; for t in us { join(t) }",
            "let ts = [spawn show(s), spawn idle()]; for t in ts { if n > 0 { break }; join(t) }",
            "let ts = [spawn show(s), spawn idle()]; for t in ts { if n > 0 { join(t) } }",
            "let ts = [spawn show(s), spawn idle()]; for t in ts { { let t = spawn idle(); join(t) } }",
            "let ts = [spawn show(s), spawn idle()]; for i in 0..len(ts) { join(ts[0]); println(i) }",
            "let ts = [spawn show(s), spawn idle()]; if n > 0 { for t in ts { join(t) } }",
            "let ts = [spawn show(s), spawn idle()]; if n > 0 { return }; for t in ts { join(t) }",
            "var ts List[thread] = List.new(); ts.push(spawn show(s)); while let t = ts.pop() { join(t) }",
            "var ts List[thread] = List.new(); ts.push(spawn show(s)); let _ = ts.pop(); for t in ts { join(t) }",
            "var ts List[thread] = List.new(); ts.push(spawn show(s)); ts.clear(); for t in ts { join(t) }",
            "var ts List[thread] = List.new(); ts.push(spawn show(s)); ts = List.new(); for t in ts { join(t) }",
            "var ts List[thread] = List.new(); ts.push(spawn show(s)); for t in ts { join(t) }; ts.push(spawn show(s))",
            # Another thread in the same place.
            "var ts = [spawn show(s), spawn idle()]; ts[0] = spawn idle(); for t in ts { join(t) }",
            "let ts = alloc(thread, 2); for _ in 0..4 { ts[n] = spawn show(s) }; for t in ts { join(t) }",
            "let ts = alloc(thread, 2); for i in 0..4 { ts[i % 2] = spawn show(s) }; for t in ts { join(t) }",
            "let ts = alloc(thread, 2); for _ in 0..2 { for i in 0..2 { ts[i] = spawn show(s) } }; for t in ts { join(t) }",
            "let ts = alloc(thread, 2); for i in 0..2 { ts[i] = spawn show(s) }; for i in 0..2 { ts[i] = spawn idle() }; for t in ts { join(t) }",
            "let ts = alloc(thread, 2); for i in 0..2 { ts[i] = spawn show(s); ts[i] = spawn idle() }; for t in ts { join(t) }",
            # Maybe in the same place.
            "let ts = alloc(thread, 9); var m = 2; for i in 0..m { ts[i] = spawn show(s) }; m = 1; for i in m..9 { ts[i] = spawn idle() }; for t in ts { join(t) }",
            "let ts = alloc(thread, 9); var m = 2; let p = &m; for i in 0..m { ts[i] = spawn show(s) }; *p = 1; for i in m..9 { ts[i] = spawn idle() }; for t in ts { join(t) }",
            "let ts = alloc(thread, 9); for i in 0..len(xs) { ts[i] = spawn show(s) }; for i in len(xs)..9 { ts[i] = spawn idle() }; for t in ts { join(t) }",
            "let ts = alloc(thread, 9); let k = 0; for i in 0..3 { ts[i] = spawn show(s); ts[k] = spawn idle() }; for t in ts { join(t) }",
            "let ts = alloc(thread, 9); for i in 0..3 { ts[i + 1] = spawn show(s); ts[i] = spawn idle() }; for t in ts { join(t) }",
            "let ts = alloc(thread, 9); for i in 0..3 { ts[i] = spawn show(s); for j in 0..1 { ts[j] = spawn idle() } }; for t in ts { join(t) }",
            "let ts = alloc(thread, 9); for i in 0..3 { for j in 0..3 { ts[i + j] = spawn show(s) } }; for t in ts { join(t) }",
            "let ts = alloc(thread, 9); for i in 0..3 { ts[i * 0] = spawn show(s) }; for t in ts { join(t) }",
            "let ts = alloc(thread, 9); let w = 3; for i in 0..n { for j in 0..w { ts[i * n + j] = spawn show(s) } }; for t in ts { join(t) }",
            "let ts = alloc(thread, 9); for i in 0..2 { let w = 3 - i; for j in 0..w { ts[i * w + j] = spawn show(s) } }; for t in ts { join(t) }",
            "let ts = alloc(thread, 9); for i in 0..2 { for _ in 0..2 { for j in 0..2 { ts[i * 2 + j] = spawn show(s) } } }; for t in ts { join(t) }",
            "let ts = alloc(thread, 9); var i = 0; while i < 4 { ts[i] = spawn show(s); i += 0 }; for t in ts { join(t) }",
            "let ts = alloc(thread, 9); var i = 0; while i < 4 { ts[i] = spawn show(s); i += n }; for t in ts { join(t) }",
            "let ts = alloc(thread, 9); var i = 0; while i < 4 { ts[i] = spawn show(s); i += 2; i -= 1 }; for t in ts { join(t) }",
            "let ts = alloc(thread, 9); var i = 0; let p = &i; while i < 4 { ts[i] = spawn show(s); *p = 0; i += 1 }; for t in ts { join(t) }",
            "let ts = alloc(thread, 9); var i = 0; while i < 4 { ts[i] = spawn show(s); if n == i { continue }; i += 1 }; for t in ts { join(t) }",
            "var m Map[int, int] = Map.new(); let ts = alloc(thread, 9); for k, _ in m { ts[k] = spawn show(s) }; for t in ts { join(t) }",
            "let us = alloc(thread, 2); let ts = us; ts[0] = spawn show(s); for t in ts { join(t) }",
            "let ts = alloc(thread, 2); let us = ts; ts[0] = spawn show(s); us[0] = spawn idle(); for t in ts { join(t) }",
            "var ts = [spawn show(s), spawn idle()]; let us = ts[..]; us[0] = spawn idle(); for t in ts { join(t) }",
            "var ts List[thread] = List.new(); for i in 0..2 { ts.insert(0, spawn show(s)); ts[i] = spawn show(s) }; for t in ts { join(t) }",
            "var ts List[thread] = List.new(); ts.push(spawn idle()); for i in 0..2 { ts[i] = spawn show(s); ts.insert(0, spawn idle()) }; for t in ts { join(t) }",
            "var ts List[thread] = List.new(); ts.push(spawn idle()); for t in ts { join(t); ts[0] = spawn show(s) }",
            "var ts List[thread] = List.new(); defer ts.push(spawn show(s))",
        ), messages)
        # What the message says when a join is no help. It never offers let, because the thread can
        # still run after the join.
        places = ("Give each thread a place of its own: ts.push(spawn f(x)) with var ts List[thread] = List.new(), or ts[i] = spawn f(x) with the variable of the for around it, "
                  "or ts[i * w + j] with for j in 0..w inside. Two such loops need ranges like 0..n and n..m, with numbers or names that never change, and three or more need numbers")
        two = "let ts = alloc(thread, 2)\n"
        line = (self.THREADS + self.BLOCKS[0][1]).count("\n") + 3
        for code, reason in ((two + "ts[0] = spawn show(s)\nts[0] = spawn idle()", "The store on line 0 may take its place in ts. " + places),
                             (two + "for i in 0..2 {\nts[i * 0] = spawn show(s) }", "A later run of this line may store in the same place of ts. " + places),
                             (two + "for i in 0..n { ts[i] = spawn show(s) }\n{ let n = 1; for i in n..2 { ts[i] = spawn idle() } }",
                              "The store on line 0 may take its place in ts, because n has two declarations and is another value there. Give one of them its own name. " + places),
                             (two + "ts[0] = spawn show(s)\nwait(ts)", "ts is given to a call on line 0, which may store in it. "
                              "Join the threads in the function that starts them, with for t in ts { join(t) }, and give ts to no other"),
                             (two + "ts[0] = spawn show(s)\nlet us = ts\nprintln(len(us))", "Something else may store in ts through its use on line 0. "
                              "Only store threads in ts, ask for its length, join them all with for t in ts { join(t) } and free it"),
                             (two + "ts[0] = spawn show(s)\nif n > 0 { defer free(ts) }", "The deferred call on line 0 uses ts at the end of an inner block, which can be before the join. "
                              "Write that defer in the block that declares ts"),
                             ("var ts List[thread] = List.new()\nts.push(spawn show(s))\nts.clear()",
                              "Line 0 may take the thread out of ts or move it before it is joined. Do that after for t in ts { join(t) }"),
                             ("let ts = [spawn show(s); 4]", "[spawn f(x); 4] starts one thread and stores it 4 times. Write [spawn f(x)] for one, or start each with ts.push(spawn f(x)) on a List"),
                             ("let ts = same_list(alloc(thread, 2))\nts[0] = spawn show(s)", "Something else may store in ts, because this function did not make it with alloc, List.new() or [ ]. "
                              "Make the list and join its threads in the function that starts them")):
            with self.subTest(code=code):
                found = self.check("fn same_list(ts []thread) -> []thread => ts; " + self.THREADS + self.BLOCKS[0][1] + code + "\nfor t in ts { join(t) }\n} }", messages["own"] + reason.replace("ine 0", "ine %d" % line))
                self.assertNotIn("with let", found["message"])
        self.check(self.THREADS + self.BLOCKS[0][1] + "let ts = alloc(thread, 2); ts[0] = spawn show(s); spawn wait_one(ts[0]); for t in ts { join(t) } } }\nfn wait_one(t thread) { join(t) }",
                   messages["own"] + "The thread that is started on line %d gets a thread of ts and may join it first. Give no thread of ts to another thread, and join them all with for t in ts { join(t) }" % (line - 2))
        # A program that follows each of them is right.
        self.threads((
            "var ts List[thread] = List.new(); ts.push(spawn show(s)); ts.push(spawn idle()); for t in ts { join(t) }",
            "let ts = alloc(thread, 2); for i in 0..2 { ts[i] = spawn show(s) }; for t in ts { join(t) }",
            "let ts = alloc(thread, 4); let w = 2; for i in 0..2 { for j in 0..w { ts[i * w + j] = spawn show(s) } }; for t in ts { join(t) }",
            "let ts = alloc(thread, 9); for i in 0..n { ts[i] = spawn show(s) }; { let k = 1; println(k); for i in n..2 { ts[i] = spawn idle() } }; for t in ts { join(t) }",
            "let ts = alloc(thread, 9); for i in 0..2 { ts[i] = spawn show(s) }; for i in 2..4 { ts[i] = spawn show(s) }; for i in 4..9 { ts[i] = spawn show(s) }; for t in ts { join(t) }",
            "let ts = alloc(thread, 2); defer free(ts); ts[0] = spawn show(s); println(len(ts)); for t in ts { join(t) }",
            "var ts List[thread] = List.new(); ts.push(spawn show(s)); for t in ts { join(t) }; ts.clear()",
            "let ts = [spawn show(s)]; for t in ts { join(t) }",
        ), None)
        # One thread that is only not joined has no other place to go wrong.
        for kind, block in self.BLOCKS:
            found = self.check(self.THREADS + block + "let t = spawn show(s) } }", messages[kind] + "Write join(t) before that on every way, or defer join(t) after this line. No other form of join counts, and to join a thread twice is an error")
            # To declare it with let, or before the arena, moves the mistake and does not end it.
            self.assertNotIn("with let", found["message"])
            self.assertNotIn("with own", found["message"])
        self.check(self.THREADS + "let s = concat(1); let t = spawn show(s); join(t); free(s) }")

    def test_a_name_in_a_list_of_threads_is_its_declaration(self):
        # The same words for something else are another place, and the same place in other words is not.
        end = "; for t in ts { join(t) }"
        self.threads([code + end for code in (
            "let ts = alloc(thread, 9); let n = 4; match len(ts) { n => {}, _ => {} }; for i in 0..n { ts[i] = spawn show(s) }; for i in n..9 { ts[i] = spawn show(s) }",
            "{ let n = 3; println(n) }; let ts = alloc(thread, 9); for i in 0..n { ts[i] = spawn show(s) }; for i in n..9 { ts[i] = spawn show(s) }",
            "let ts = alloc(thread, 9); for i in 0..2 { ts[i] = spawn show(s); { let i = 0; println(i) } }",
            "let ts = alloc(thread, 9); var k = 0; while k < 4 { ts[k] = spawn show(s); { var k = 9; k -= 1; println(k) }; k += 1 }",
            "{ let ts = [1]; println(ts[0]) }; let ts = alloc(thread, 2); ts[0] = spawn show(s)",
            "let ts = alloc(thread, 2); ts[0] = spawn show(s); { let ts = [idle_list()]; wait(ts[0]) }",
        )], None)
        self.threads([code + end for code in (
            "let ts = alloc(thread, 9); { let n = 3; for i in 0..n { ts[i] = spawn show(s) } }; for i in n..9 { ts[i] = spawn idle() }",
            "let ts = alloc(thread, 9); for i in 0..n { ts[i] = spawn show(s) }; { let n = 0; for i in n..9 { ts[i] = spawn idle() } }",
            "let ts = alloc(thread, 9); for i in 0..SIZE { ts[i] = spawn show(s) }; { let SIZE = 0; for i in SIZE..9 { ts[i] = spawn idle() } }",
            "let ts = alloc(thread, 9); for n in 0..2 { ts[n] = spawn show(s) }; for i in n..9 { ts[i] = spawn idle() }",
            "let ts = alloc(thread, 9); for _ in 0..2 { let k = arg_count(); for i in 0..k { ts[i] = spawn show(s) } }",
            "let ts = alloc(thread, 9); for r in 0..2 { let k = r; for i in 0..k { ts[i] = spawn show(s) }; for i in k..9 { ts[i] = spawn show(s) } }",
            "let ts = alloc(thread, 9); for i in 0..2 { let w = 3; for j in 0..w { let w = 1; ts[i * w + j] = spawn show(s) } }",
            "let ts = alloc(thread, 9); for i in 0..3 { let n = 2 - i; for j in 0..n { ts[i * n + j] = spawn show(s) } }",
            "let ts = alloc(thread, 9); for i in 0..2 { { let i = 0; ts[i] = spawn show(s) } }",
            "let ts = alloc(thread, 9); for i in 0..2 { for i in 0..2 { ts[i] = spawn show(s) } }",
            "let ts = alloc(thread, 9); var k = 0; for _ in 0..2 { { var k = 0; ts[k] = spawn show(s); k += 1 }; k += 1 }",
            "let ts = alloc(thread, 9); var k = 0; for _ in 0..2 { ts[k] = spawn show(s); { var k = 0; k += 1; println(k) } }",
            "let ts = alloc(thread, 9); ts[0] = spawn show(s); { let ts = [spawn idle()]; for t in ts { join(t) } }; if n > 0 { return }",
        )] + ["let ts = alloc(thread, 2); ts[0] = spawn show(s); { let ts = [spawn idle()]; for t in ts { join(t) } }"],
            {"own": "this thread uses 's'", "arena": "this thread uses memory of the arena"})

    def test_each_use_of_a_list_of_threads_counts(self):
        messages = {"own": "this thread uses 's'", "arena": "this thread uses memory of the arena"}
        fill = "for i in 0..2 { ts[i] = spawn show(s) }; "
        lists = "let ts = alloc(thread, 2); "
        # A call in each kind of expression.
        for code in ("for i in 0..clob(ts) { println(i) }", "for i in clob(ts)..3 { println(i) }", "for x in xs[clob(ts)..] { println(x) }", "for x in xs[..clob(ts)] { println(x) }",
                     "for i in 0..9 by clob(ts) { println(i) }", "if clob(ts) > 0 {}", "while clob(ts) > 0 { break }", "println(xs[clob(ts)])", "xs[clob(ts)] = 1", "xs[0] = clob(ts)", "xs[0] += clob(ts)",
                     "println(xs[..][clob(ts)])", "let k = maybe_int(n) else clob(ts); println(k)", "var k = 0; k = maybe_int(n) else { clob(ts); return }; println(k)", "println(-clob(ts))",
                     "println(match n { 0 => clob(ts), _ => 1 })", "println(match clob(ts) { 0 => 1, _ => 2 })", "println(if n > 0 { clob(ts) } else { 1 })", "match clob(ts) { 0 => {}, _ => {} }",
                     "println([clob(ts), 1])", "println([clob(ts); 2])", "println(Row { n: clob(ts), .. }.n)", "println(clob(ts) as float)", "defer clob(ts)", "if n > 9 { return clob_it(ts) }", "join(spawn clob_it(ts))",
                     "for x in xs[..len(ts[..clob(ts)])] { println(x) }", "println(len(ts), clob(ts))", "let other_name = ts; println(len(other_name))", "println(len(ts[..]))", "let p = &ts[0]; join(*p)", "{ println(n + clob(ts)) }"):
            self.threads([lists + fill + code + "; for t in ts { join(t) }"], messages)
        for code in ("for t in ts[clob(ts)..] { join(t) }", "for t in ts { join(t); clob(ts) }", "for i in 0..len(ts) { join(ts[i]); clob(ts) }"):
            self.threads([lists + fill + code + "; for t in ts { join(t) }"], messages)
        for code in ("ts[clob(ts)] = spawn show(s)", "ts[0] = spawn show_at(s, clob(ts))"):
            self.threads([lists + code + "; for t in ts { join(t) }"], messages)
        self.threads(["var ts = alloc(thread, 2); var us = alloc(thread, 2); " + fill + "us = ts; for t in ts { join(t) }", "var ts = alloc(thread, 2); let p = &ts; " + fill + "println(len(*p)); for t in ts { join(t) }"], messages)
        # Whatever takes one out or moves one, and where a deferred call runs.
        push = "var ts List[thread] = List.new(); ts.push(spawn show(s)); "
        for call in ("ts.clear()", "ts.truncate(0)", "if ts.pop() == none {}", "ts.remove(0)", "ts.insert(0, spawn idle())", "ts.free()", "reverse(ts[..])", "sort(ts[..])", "swap(ts[..], 0, 1)"):
            for code in (call, "{ " + call + " }", "if n > 0 { " + call + " }", "for _ in 0..2 { " + call + " }"):
                self.threads([push + code + "; for t in ts { join(t) }"], messages)
        for call in ("ts.clear()", "ts.truncate(0)", "ts.free()", "free(ts)"):
            start = "let ts = alloc(thread, 2); ts[0] = spawn show(s); " if call == "free(ts)" else push
            for code in ("{ defer " + call + " }", "if n > 0 { defer " + call + " }", "for _ in 0..2 { defer " + call + " }", "match n { 0 => { defer " + call + " }, _ => {} }")[call == "free(ts)":]:
                self.threads([start + code + "; for t in ts { join(t) }"], messages)
            self.threads([start + "defer " + call + "; for t in ts { join(t) }", start.replace("ts.push(", "defer " + call + "; ts.push(").replace("ts[0]", "defer " + call + "; ts[0]") + "for t in ts { join(t) }"], None)
        self.threads([push + "ts.reserve(9); println(len(ts)); for t in ts { join(t) }; ts.clear(); ts.push(spawn show(s)); for t in ts { join(t) }",
                      lists + "for i in 0..2 { ts[i] = if i == n { spawn show(s) } else { spawn idle() } }; for t in ts { join(t) }",
                      lists + "for i in 0..2 { ts[i] = match n { 0 => spawn show(s), 1 => spawn idle(), _ => spawn show(s) } }; for t in ts { join(t) }",
                      push + "ts.push(if n > 0 { spawn show(s) } else { spawn idle() }); for t in ts { join(t) }"], None)
        self.threads([lists + "let u = spawn idle(); ts[0] = if n > 0 { spawn show(s) } else { u }; for t in ts { join(t) }",
                      lists + "for i in 0..2 { ts[0] = if i == n { spawn show(s) } else { spawn idle() } }; for t in ts { join(t) }"], messages)

    def test_the_index_of_a_row_can_be_written_in_any_order(self):
        rows = "let ts = alloc(thread, 9); let w = 3; for i in 0..3 { for j in 0..w { ts[%s] = spawn show(s) } }; for t in ts { join(t) }"
        self.threads([rows % index for index in ("i * w + j", "w * i + j", "j + i * w", "j + w * i")], None)
        self.threads([rows % index for index in ("j * w + i", "w * j + i", "i * w - j", "i * j + w", "w * w + j", "i * w + i", "i * w + j + 0")],
                     {"own": "or ts[i * w + j] with for j in 0..w inside", "arena": "or ts[i * w + j] with for j in 0..w inside"})
        self.threads(["let ts = alloc(thread, 9); var k = 0; ts[k] = spawn show(s); k += 1; ts[k] = spawn show(s); for t in ts { join(t) }"],
                     {"own": "Give each thread a place of its own", "arena": "Give each thread a place of its own"})

    def test_a_name_of_the_library_is_its_declaration_for_a_list_of_threads(self):
        # A program can declare each of these, and its own may put another thread in the list.
        main = "\nfn show(s str) {}\nfn idle() {}\nfn f() {\nown s = concat(1)\nvar ts List[thread] = List.new()\nts.push(spawn show(s))\n%s\nfor t in ts { join(t) } }"
        for name, more, use in (("last", ")", "ts.last()"), ("pop", ")", "ts.pop()"), ("reserve", ", n int)", "ts.reserve(9)"), ("clear", ")", "ts.clear()"), ("free", ")", "defer ts.free()"),
                                ("push", ", t thread)", "println(1)"), ("insert", ", i int, t thread)", "ts.insert(0, spawn idle())"), ("remove", ", i int)", "ts.remove(0)"), ("truncate", ", n int)", "ts.truncate(1)")):
            with self.subTest(name=name):
                self.check(f"fn List.{name}(xs List[thread]{more} {{ xs[0] = spawn idle() }}" + main % use,
                           f"List.{name} is a function of this program and not the one of the library, so on line")
        # A loop over a view and len of the list call it by name.
        self.check("fn List.view(xs List[thread]) -> []thread => alloc(thread, 0)" + (main % "").replace("in ts", "in ts.view()"), "List.view is a function of this program and not the one of the library, so on line 9")
        self.check("fn List.len(xs List[thread]) -> int { xs[0] = spawn idle()\nreturn 0 }" + main % "println(len(ts))", "List.len is a function of this program and not the one of the library, so on line 9")
        # Nothing else of a list calls one that a program declares.
        for own in ("view(xs List[thread]) -> []thread => alloc(thread, 0)", "at(xs List[thread], i int) -> *thread => null", "next(xs List[thread]) -> ?thread => none", "len(xs List[thread]) -> int => 0"):
            for use in ("", "ts[0] = spawn idle()", "for i in 0..1 { println(i) }", "ts.reserve(9)"):
                if use.startswith("ts[0]"):
                    code = (main % "").replace("ts.push(spawn show(s))", "ts.push(spawn idle())\nfor t in ts { join(t) }\nts[0] = spawn show(s)")
                else:
                    code = main % use
                with self.subTest(own=own, use=use):
                    self.check("fn List." + own + code)
        self.check("fn List.view(xs List[thread]) -> []thread => alloc(thread, 0)" + main % "println(len(ts))")
        self.check("fn List.new(xs List[thread]) -> List[thread] => xs\nfn show(s str) {}\nfn f(us List[thread]) {\nown s = concat(1)\nvar ts List[thread] = List.new(us)\nts.push(spawn show(s))\nfor t in ts { join(t) } }",
                   "List.new is a declaration of this program and not the one of the library, so something else may store in ts. Give it another name")
        # That is no reason for a list that did not come from it.
        self.check("fn List.new(xs List[thread]) -> List[thread] => xs\nfn show(s str) {}\nfn f(us List[thread]) {\nown s = concat(1)\nvar ts = us\nts.push(spawn show(s))\nfor t in ts { join(t) } }",
                   "Something else may store in ts, because this function did not make it with alloc, List.new() or [ ]")
        self.check("fn join(t thread) {}" + main % "", "The join on line 1 is a function of this program and waits for nothing here. Give that function another name, so that join(t) waits for the thread t")
        hidden = "The join on line 1 is a function of this program and waits for nothing here. Give that function another name. "
        for code, advice in (("ts.push(spawn show(s))", "After the last spawn, write for t in ts { join(t) } before that"), ("spawn show(s)", "Keep the thread in a variable t, and write join(t) before that"),
                             ("let t = spawn show(s)", "Write join(t) before that on every way")):
            head = "\nfn show(s str) {}\nfn f() {\nvar ts List[thread] = List.new()\nown s = concat(1)\n" + code
            self.check("fn join(a str, b str) -> str => a" + head + " }", hidden + advice)
            followed = {"ts": "\nfor t in ts { join(t) }"}.get(code[:2], "\njoin(t)")
            self.check("fn joined(a str, b str) -> str => a" + head.replace("\nspawn", "\nlet t = spawn") + followed + " }")
        # Another thread that gets the list may still use it.
        self.check(self.THREADS + "own s = concat(1); var ts List[thread] = List.new(); ts.push(spawn show(s)); spawn ts.clear(); for t in ts { join(t) } }", "ts is given to a call on line")

    CLOBBER = "own s = concat(1)\nvar t = spawn show(s)\n%s }\nfn clobber(t *thread) { *t = spawn idle() }\nfn thread.done(t thread) -> bool => true\nfn thread.swap(t *thread) { *t = spawn idle() }"

    def test_a_deferred_call_can_replace_a_thread(self):
        late = "The deferred call on line %d may put another thread in t before it is joined. Write defer join(t) after that line, so that it runs first, and no other join of t"
        line = self.THREADS.count("\n") + 3
        for code, at in (("defer join(t)\ndefer clobber(&t)", 1), ("defer join(t)\ndefer t.swap()", 1), ("{ defer clobber(&t) }\njoin(t)", 0), ("defer join(t)\nif n > 0 { defer clobber(&t) }", 1),
                         ("defer join(t)\nfor _ in 0..2 {\ndefer clobber(&t) }", 2), ("defer join(t)\n{\n{ defer clobber(&t) } }", 2)):
            with self.subTest(code=code):
                self.check(self.THREADS + self.CLOBBER % code, late % (line + at))
        # A join that runs before the deferred call is right.
        for code in ("defer clobber(&t)\ndefer join(t)", "defer clobber(&t)\njoin(t)", "defer t.swap()\ndefer join(t)", "join(t)\n{ defer clobber(&t) }", "defer clobber(&t)\nif n > 0 { join(t)\nreturn }\njoin(t)",
                     "{ defer clobber(&t)\njoin(t) }", "defer clobber(&t)\n{ defer join(t) }", "defer println(&t == null)\ndefer join(t)"):
            with self.subTest(code=code):
                self.check(self.THREADS + self.CLOBBER % code)

    def test_a_thread_is_replaced_only_through_a_pointer(self):
        used = "this thread uses 's', which is freed at the end of its block. "
        line = self.THREADS.count("\n") + 3
        self.check(self.THREADS + self.CLOBBER % "println(t.done())\njoin(t)")
        self.check(self.THREADS + self.CLOBBER % "defer join(t)\nprintln(t.done())")
        self.check(self.THREADS + self.CLOBBER % "println(t.done())", used + "Write join(t) before that on every way, or defer join(t) after this line. "
                   "No other form of join counts. The call on line %d gets t too, and must not join it" % line)
        for call in ("t.swap()", "clobber(&t)"):
            self.check(self.THREADS + self.CLOBBER % (call + "\njoin(t)"), used + "Line %d may put another thread in t. Write join(t) before that line, and give t to no other" % line)
            self.check(self.THREADS + self.CLOBBER % ("join(t)\n" + call))

    def test_a_variable_for_a_second_thread_is_named(self):
        used = "this thread uses 's', which is freed at the end of its block. "
        line = self.THREADS.count("\n") + 3
        self.check(self.THREADS + self.CLOBBER % "t = spawn show(s)\njoin(t)", used + "Line %d puts another value in t. Keep that one in a variable of its own, and write join(t) before that on every way" % line)
        self.check(self.THREADS + self.CLOBBER % "join(t)\nt = spawn show(s)\njoin(t)", used + "Keep the thread in a variable of its own and not in t, which was declared before, and join that variable before that")
        self.check(self.THREADS + self.CLOBBER % "let u = spawn show(s)\njoin(t)\njoin(u)")

    def test_a_thread_in_code_that_never_runs_is_no_mistake(self):
        for code in ("if DEBUG { return }", "if DEBUG { let u = spawn show(s) }", "if DEBUG { clobber(&t) }", "if not DEBUG {} else { return }", "while DEBUG { return }", "match SIZE { 9 => return, _ => {} }",
                     "if DEBUG { free(s) }"):
            with self.subTest(code=code):
                self.check("const DEBUG = false\n" + self.THREADS + self.CLOBBER % (code + "\njoin(t)"))
                changed = code.replace("SIZE {", "n {").replace("not DEBUG", "n > 0").replace("DEBUG", "n > 0")
                self.check("const DEBUG = false\n" + self.THREADS + self.CLOBBER % (changed + "\njoin(t)"), "own already frees 's'" if "free" in code else "this thread uses 's'")
        self.check("const DEBUG = false\nfn f() -> str { own s = concat(1)\nif DEBUG { return s[1..] }\nreturn \"\" }")
        self.check("const DEBUG = false\nfn f() { let s = concat(1)\nif DEBUG { free(s)\nprintln(s) }\nfree(s) }")

    def test_an_if_after_other_statements_of_an_else_is_no_else_if(self):
        messages = {"own": "this thread uses 's'", "arena": "this thread uses memory of the arena"}
        self.threads(["let ts = alloc(thread, 9); if n == 1 { ts[1] = spawn idle() } else { " + code + "; if n == 2 { ts[1] = spawn idle() } }; for t in ts { join(t) }"
                      for code in ("ts[0] = spawn show(s); ts[0] = spawn idle()", "for _ in 0..2 { ts[0] = spawn show(s) }")], messages)
        self.threads(["let t = spawn show(s); if n == 1 { join(t) } else { if n == 3 { return }; if n == 2 { println(n) }; join(t) }"], messages)

    def test_a_position_is_a_place_for_a_thread(self):
        # The position in a loop counts its passes, whatever the loop goes over.
        loop = "own s = concat(1); let ts = alloc(thread, 9); var ns = [1, 2]; var xs = ns[..]; for i, x in xs { ts[i] = spawn show(s); %s }; for t in ts { join(t) } }"
        for code in ("println(x)", "xs = xs[1..]", "xs = ns[..]; println(x)"):
            self.check(self.THREADS + loop % code)
        for around in ("for _ in 0..2 {", "while n > 0 {"):
            self.check(self.THREADS + "own s = concat(1); let ts = alloc(thread, 9); let ns = [1, 2]; " + around + " for i, x in ns { ts[i] = spawn show(s); println(x) } }; for t in ts { join(t) } }", "A later run of this line may store in the same place of ts")
        for over in ("m", "m.view()"):
            found = self.check(self.THREADS + "own s = concat(1); let ts = alloc(thread, 9); var m Map[int, int] = Map.new(); for k, v in " + over + " { ts[k] = spawn show(s); println(v) }; for t in ts { join(t) } }",
                               "A key of a Map, such as k on line %d, does not count as a place of its own in ts. Give each thread a place of its own" % (self.THREADS.count("\n") + 1))
            self.assertNotIn("A later run", found["message"])
        # A loop over the keys that counts its passes gives each a place.
        self.check(self.THREADS + "own s = concat(1); let ts = alloc(thread, 9); var m Map[int, int] = Map.new(); var i = 0; for k, v in m { ts[i] = spawn show(s); i += 1; println(k, v) }; for t in ts { join(t) } }")

    def test_threads_take_time_in_step_with_the_program(self):
        # Each of these took a time that grew with the square of its length.
        start = "own s = concat(1); let ts = alloc(thread, 99999); "
        join = "for t in ts { join(t) }"
        for code in (
            start + "for i in 0..9 { match i { " + ", ".join(f"{i} => {{ ts[i] = spawn show(s) }}" for i in range(2000)) + ", _ => {} } }; " + join,
            start + "; ".join(f"ts[{i * 7919 % 99991}] = spawn show(s)" for i in range(2000)) + "; " + join,
            start + "; ".join(f"for i in {i * 3}..{i * 3 + 3} {{ ts[i] = spawn show(s) }}" for i in range(4000)) + "; " + join,
            "own s = concat(1); " + "; ".join(f"let t{i} = spawn show(s)" for i in range(2000)) + "; " + "; ".join(f"join(t{i})" for i in range(2000)),
            "var ts List[thread] = List.new(); " + "; ".join(f"own s{i} = concat(1); ts.push(spawn show(s{i}))" for i in range(1000)) + "; " + join,
        ):
            self.check(self.THREADS + code + " }")
        # The same with one mistake in it.
        self.check(self.THREADS + start + "; ".join(f"ts[{i * 7919 % 99991}] = spawn show(s)" for i in range(500)) + "; ts[7919] = spawn show(s); " + join + " }", "may take its place in ts")

    def test_a_view_past_a_variable_or_an_array_is_rejected(self):
        for code, message in (
            ("var x = 5\nprintln(view(&x, 1000)[0])", "this view has 1000 elements, but 'x' is one variable. Take the memory from alloc, as in own xs = alloc(int, 1000), or write view(&x, 1)"),
            ("var x = 5\nprintln(view(&x, 5_000_000_000)[0])", "is one variable. Write view(&x, 1)"),
            ("var a = [0; 4]\nprintln(view(&a, 2)[0][0])", "this view has 2 elements, but 'a' is one variable. Write a[..2] for its items, or write view(&a, 1)"),
            ("var a = [0; 4]\nprintln(view(&a, 9)[0][0])", "this view has 9 elements, but 'a' is one variable. Write a[..] for its items, or write view(&a, 1)"),
            ("var a = [0; 4]\nprintln(view(&a[0], N)[0])", "this view has 5 elements from index 0, but 'a' has 4. Write a[0..] for the rest of it"),
            ("var a = [0; 4]\nif argc() == 4 { println(view(&a[1], 4)[0]) }", "this view has 4 elements from index 1, but 'a' has 4, so this goes past it whenever it runs. Write a[1..] for the rest of it"),
        ):
            with self.subTest(code=code):
                found = self.check("const N = 5\n" + code, message)
                self.assertEqual((found["line"], found["code"]), (3, "out-of-range"))
        self.accepts("const N = 4\n", [
            "var x = 5\nprintln(view(&x, 1)[0], len(view(&x, 0)))",
            "var a = [0; 4]\nprintln(view(&a[0], N)[0], view(&a[1], 3)[0], len(view(&a[3], 1)))",
            "let n = 9\nvar a = [0; 4]\nprintln(view(&a[0], n)[0])",
            "let a = alloc(int, 9)\nprintln(view(&a[1], 8)[0])",
            # Code that never runs.
            "var a = [0; 4]\nif N == 5 { println(view(&a[1], 4)[0]) }",
        ])

    def test_a_const_is_no_index_of_a_list_of_threads(self):
        self.threads(["let ts = alloc(thread, 99); let w = 3; for j in 0..w { ts[%s] = spawn show(s) }; for t in ts { join(t) }" % index
                      for index in ("SIZE * w + j", "j + w * SIZE", "SIZE")],
                     {"own": "A later run of this line may store in the same place", "arena": "A later run of this line may store in the same place"})

    def test_a_store_of_a_thread_can_stand_in_many_loops(self):
        for loop, store in (("for _ in 0..1 {", "ts[k] = spawn show(s); k += 1"), ("while k < 1 {", "ts[k] = spawn show(s); k += 1"),
                            ("for _ in 0..1 {", "ts.push(spawn show(s))")):
            made = "alloc(thread, 9)" if "[k]" in store else "List.new()"
            code = "var ts " + ("" if "[k]" in store else "List[thread] ") + "= " + made + "; var k = 0; " + loop * 40 + store + "}" * 40 + "; for t in ts { join(t) }; assert(k < 9)"
            self.threads([code], None)

    def test_a_list_of_threads_can_outlive_what_they_use(self):
        messages = {"own": "this thread uses 's', which is freed at the end of its block. ",
                    "arena": "this thread uses memory of the arena, which is released when the block ends. "}
        # The list outlives what the threads use.
        line = self.THREADS.count("\n") + 1
        start = self.THREADS + "var ts List[thread] = List.new()\n"
        end = "\nfor t in ts { join(t) } }"
        there = "Join the thread there, with let t = spawn f(x) and join(t) in place of ts"
        for code, own, advice in (
            ("for i in 0..3 {\nown s = concat(i); ts.push(spawn show(s)) }", True, f"That is in each pass of the loop on line {line + 1}, and ts is from before it. {there}, or declare s before the loop"),
            ("for i in 0..3 {\nfor j in 0..3 {\nown s = concat(i, j); ts.push(spawn show(s)) } }", True,
             f"That is in each pass of the loop on line {line + 2}, and ts is from before it. {there}, or declare s before the loop on line {line + 1}"),
            ("for i in 0..3 {\nown s = concat(i)\nfor _ in 0..3 { ts.push(spawn show(s)) } }", True, f"That is in each pass of the loop on line {line + 1}, and ts is from before it. {there}, or declare s before the loop"),
            ("for i in 0..3 { arena { ts.push(spawn use(alloc(int, 1))) } }", False, f"That is in each pass of the loop on line {line + 1}, and ts is from before it. {there}"),
            ("{ own s = concat(1); ts.push(spawn show(s)) }", True, f"That block starts after ts. {there}, or declare s before ts"),
            ("arena { ts.push(spawn use(alloc(int, 1))) }", False, f"That block starts after ts. {there}"),
        ):
            with self.subTest(code=code):
                self.assertTrue(self.check(start + code + end, messages["own" if own else "arena"])["message"].endswith(advice))
                self.check(start + code.replace("ts.push(spawn show(s))", "let t = spawn show(s); join(t)").replace("ts.push(spawn use(alloc(int, 1)))", "let t = spawn use(alloc(int, 1)); join(t)") + end)
        self.check(self.THREADS + "own s = concat(1)\nvar ts List[thread] = List.new()\nfor i in 0..3 { println(i); for _ in 0..3 { ts.push(spawn show(s)) } }" + end)
        # What stands in no loop is joined after the whole loop that fills the list.
        self.check(self.THREADS + "own s = concat(1)\nvar ts List[thread] = List.new()\nfor i in 0..3 {\nfor _ in 0..3 { ts.push(spawn show(s)) } } }",
                   messages["own"] + f"After the loop on line {line + 2}, write for t in ts {{ join(t) }} before that on every way. No other form of join counts, and to join a thread twice is an error")

    def test_every_way_to_give_memory_to_a_thread_is_seen(self):
        self.threads((
            "spawn show(s[1..])", "spawn show(s.trim())", "spawn show(same(s))", "spawn show(maybe(s) else \"\")",
            "spawn show(match n { 0 => s, _ => \"\" })", "for part in s.split(\",\") { spawn show(part) }",
            "spawn one(&xs[0])", "spawn one(data(xs))", "spawn use(xs[1..])", "spawn one(&xs[1..][0])", "spawn one(&rows[0].n)",
            "spawn rows[0].go()", "spawn row(rows[0])", "spawn show(rows[0].s)", "let r = &rows[0]; spawn r.go()", "let r = &rows[0]; let q = r; spawn one(&q.n)",
            "spawn row(Row { s: s, .. })", "spawn some(Part.Text(s))", "let p = Part.Text(s); spawn some(p)", "let two = [other, s]; for x in two { spawn show(x) }",
            "for x in [other, s] { spawn show(x) }", "var a = \"\"; a = s; spawn show(a)", "var a = \"\"; for _ in 0..2 { spawn show(a); a = s }",
            "var r = Row { s: \"\", .. }; r.s = s; spawn row(r)", "var r = Row { s: \"\", .. }; keep(&r, s); spawn row(r)", "var r = Row { s: \"\", .. }; let p = &r; p.s = s; spawn row(r)",
            "var r = Row { s: \"\", next: &rows[0], .. }; spawn r.go()", "rows[1].all.push(s); spawn many(rows[1].all[..])",
            "var all List[str] = List.new(); all.push(s); spawn list(&all)", "var all List[str] = List.new(); all.push(s); spawn show(all[0])",
            "var all List[str] = List.new(); all.push(s); for x in all { spawn show(x) }", "var all List[str] = List.new(); all.push(s); while let x = all.pop() { spawn show(x) }",
            "var m Map[str, int] = Map.new(); m.set(s, 1); spawn count(m)", "var m Map[str, int] = Map.new(); *m.at(s) += 1; for k, _ in m { spawn show(k) }",
            "if let x = maybe(s) { spawn show(x) }", "let x = maybe(s) else return; spawn show(x)",
            "var two = [other, s]; let p = two[..]; spawn show(p[0])", "var r = Row { s: s, .. }; let p = &r; let x = p.s; spawn show(x)",
            "var two = [other, s]; let p = two[..]; own all = clone(p); spawn show(all[0])", "spawn show(clone([s])[0])",
            "for i in 0..len(rows) { spawn one(&rows[i].n) }", "let some = rows[..]; for i in 0..len(some) { let p = &some[i]; spawn one(&p.n) }", "for i in 0..len(xs) { spawn one(&xs[i]) }",
            "for i in 0..len(rows) { rows[i].s = s }; spawn show(rows[0].s)", "for i in 0..len(rows) { spawn rows[i].go(); rows[i].s = s }", "spawn show(if n == 0 { s } else { \"\" })",
            "for i in 0..len(rows) { let p = &rows[i]; p.s = s }; spawn row(rows[1])", "var a = [Row { s: \"\", .. }]; for i in 0..len(a) { a[i].s = s }; spawn row(a[0])",
            "spawn show(arg(0, s))", "own all = List.from([s]); spawn show(all[0])", "own all = List.from([other, s]); spawn show(all.last() else \"\")",
            "var h Heap[str] = Heap.new(); h.push(s); spawn show(h.peek() else \"\")", "var h Heap[str] = Heap.new(); h.push(s); while let x = h.pop() { spawn show(x) }",
        ), {"own": "this thread uses '", "arena": "this thread uses memory of the arena"})
        for code in ("var all List[str] = List.new(); spawn list(&all)", "var v = Row { s: \"\", .. }; spawn v.go()", "var i = 0; spawn one(&i)",
                     "spawn show(concat(1))", "spawn show(join([other], \"\"))", "spawn show(other.to_upper())", "spawn use(List.from([1])[..])", "spawn use(alloc(int, 1))", "var b = Builder.new(); b.add(1); spawn show(b.view())"):
            with self.subTest(code=code):
                self.check(self.THREADS + "arena { " + code + " } }", "this thread uses memory of the arena")
        # Numbers, and memory that nothing here frees.
        self.threads(("spawn show(other)", "spawn show(other[n..])", "let o = other; spawn show(o)", "spawn show(\"a\")", "spawn idle()",
                      "let k = xs[0]; let r = Row { s: other, n: k, .. }; spawn show(other)"), None)
        for code in ("own s = concat(1); let copy = concat(s); spawn show(copy)", "own all List[str] = List.new(); all.push(other); for x in all { spawn show(x) }",
                     "own names = alloc(str, 1); names[0] = other; spawn show(names[0])",
                     "own names = alloc(str, 1); names[0] = other; own all = List.from(names); spawn show(all[0])",
                     "var nums = [1, 2]; arena { for i in 0..len(nums) { nums[i] += 1; spawn one(&nums[i]) } }", "let t = spawn show(other); own s = concat(1); println(s, n); join(t)"):
            with self.subTest(code=code):
                self.check(self.THREADS + code + " }")

    def test_a_thread_that_uses_two_things_has_one_message(self):
        head = "fn both(a []int, b []int) {}\n"
        released = "this thread uses memory of the arena"
        for code, message in (
            ("arena { own xs = alloc(int, 1); let t = spawn both(xs, alloc(int, 1)) }", "this thread uses 'xs'"),
            ("own xs = alloc(int, 1)\narena { let t = spawn both(xs, alloc(int, 1)) }", released),
            ("own xs = alloc(int, 1)\narena { let t = spawn both(alloc(int, 1), xs) }", released),
            ("own xs = alloc(int, 1)\narena { let t = spawn both(alloc(int, 1), xs); return }", released),
            ("own xs = alloc(int, 1)\nown ys = alloc(int, 1)\nlet t = spawn both(xs, ys)", "this thread uses 'ys'"),
        ):
            with self.subTest(code=code):
                self.source.write_text(head + code)
                result = self.invoke("check", "--json", "main.pylos", status=1)
                found = [d["message"] for d in json.loads(result.stdout)["diagnostics"]]
                self.assertEqual(len(found), 1)
                self.assertIn(message, found[0])
        # A return can give what the thread uses to the caller.
        self.check("fn f(xs []int) {}\nfn made(n int) -> []int { own xs = alloc(int, 1)\nspawn f(xs)\nreturn match n { 0 => xs, _ => xs } }")
        self.check("fn f(xs []int) {}\nfn made(n int) -> []int { own xs = alloc(int, 1)\nspawn f(xs)\nreturn match n { 0 => xs, _ => [] } }", "this thread uses 'xs'")

    def test_own_accepts_what_may_be_right(self):
        self.script("""import "std/list"
import "std/map"
import "std/text"
struct Row { names List[str], next *List[str] }
struct Node { next *Node, n int }
fn Node.free(n *Node) { println("nodes ", n.n) }
struct Pair { left str, right str }
fn Pair.free(p Pair) { free(p.left); free(p.right) }
fn count(xs List[str]) -> int => len(xs)
fn a() -> str {
    // A name that is an item, a number or a copy is no view of the owned value.
    own words List[str] = List.new()
    words.push("one")
    own grid = alloc([]int, 1)
    grid[0] = alloc(int, 2)
    defer free(grid[0])
    if grid[0][1] > 0 {
        return concat(grid[0][1])
    }
    return words[0]
}
fn b(rows *Row) -> int {
    own s = concat("abc")
    var inner List[str] = List.new()
    defer inner.free()
    inner.push(s)
    if true {
        var deeper Map[str, str] = Map.new()
        defer deeper.free()
        deeper.set(s, s)
    }
    // This points to a collection that dies first, which the compiler cannot know.
    rows.next = &inner
    rows.next.push(s)
    var p = &rows.names
    p = &inner
    p.push(s)
    // A copy may be stored.
    rows.names.push(concat(s))
    return count(inner)
}
fn c() -> int {
    let p = data(alloc(Node, 1))
    p.n = 5
    defer free(p)
    defer p.free()
    own q = data(alloc(int, 1))
    return p.n + *q
}
fn d() -> Pair {
    own whole = Pair { left: concat("l"), right: concat("r") }
    own p ?Pair = Pair { left: concat(whole.left), right: concat(whole.right) }
    let q = p else return whole
    return Pair { left: concat(q.left), right: concat(q.right) }
}
fn e(first str) -> str {
    own s = concat(first)
    own t = concat(s)
    own none_yet ?[]int = none
    own empty []int = []
    return t
}
println(a())
var rows = Row { names: List.new(), next: null }
defer rows.names.free()
println(b(&rows))
free(rows.names[0])
println(c())
own pair = d()
own text = e("x")
println(pair.left, pair.right, text)
""", b"one\n3\nnodes 5\n5\nlrx\n")
        self.invoke("run", "--leaks", "main.pylos")

    def test_own_values_may_be_kept_as_long_as_they_live(self):
        self.script("""import "std/json"
import "std/list"
import "std/map"
import "std/text"
struct Job { name str, n int }
struct Pair { both [2]str }
struct Rows { all []Job, first *Job }
fn array() -> Pair {
    own a = concat("a", 1)
    own b = concat("b", 1)
    own c = concat("c", 1)
    return Pair { both: [a, b] }
}
fn first(xs []str) -> str => xs[0]
fn item() -> str {
    own xs = alloc(str, 1)
    xs[0] = "item"
    return first(xs)
}
fn number() -> int {
    own s = concat("a b")
    own jobs List[Job] = List.new()
    jobs.push(Job { name: s[1..], n: 3 })
    let job = Job { name: s, n: 4 }
    var other = job
    other.name = "x"
    var counts Map[str, int] = Map.new()
    defer counts.free()
    *counts.at(s) += 2
    return job.n + jobs[0].n + *counts.at(s)
}
fn replaced() -> Job {
    own s = concat("a b")
    var job = Job { name: s, n: 1 }
    job = Job { name: "other", n: 2 }
    var last = ""
    last = s
    last = "last"
    return Job { name: last, n: job.n }
}
fn with_view() -> Rows {
    own rows = alloc(Job, 2)
    return Rows { all: rows, first: &rows[0] }
}
var names List[str] = List.new()
var last = ""
for i in 0..3 {
    own line = concat("w", i, " x")
    names.push(concat(line[1..]))
    last = match i { 0 => "zero", _ => "more" }
    var parts List[str] = List.new()
    for word in line.words() { parts.push(word) }
    parts.free()
}
let pair = array()
println(pair.both[0], pair.both[1], names[2], last, item(), number(), replaced().name)
for s in pair.both { free(s) }
for s in names { free(s) }
names.free()
free(with_view().all)
""", b"a1b12 xmoreitem9last\n")
        self.invoke("run", "--leaks", "main.pylos")

    def test_own_unwraps_an_optional_and_each_path_of_a_return_hands_over_its_value(self):
        self.source.write_text("""import "std/list"
import "std/map"
import "std/io"
struct P { s str, n int }
enum R { Ok(s str), Bad(p P), No }
fn mk(n int) -> ?str {
    if n % 2 == 0 { return concat("mk", n) }
    return none
}
fn a(b bool) -> str {
    own x = concat("x")
    own y = concat("y")
    return match b {
        true => x,
        _ => y
    }
}
fn b(n int) -> str {
    own x = concat("x", n)
    return mk(n) else x
}
fn c(n int) -> ?str {
    own x = concat("x", n)
    own z = concat("z", n)
    if n < 3 {
        return mk(n) else match n {
            1 => z,
            _ => x
        }
    }
    return match n {
        3 => none,
        4 => mk(1) else x,
        5 => concat(x, z),
        _ => z
    }
}
fn d(n int) -> R {
    own x = concat("x", n)
    own z = concat("z", n)
    return match n {
        0 => R.Ok(x),
        1 => R.Bad(P { s: z, n }),
        2 => R.No,
        _ => R.Bad(P { s: x, n })
    }
}
fn e(n int) -> str {
    var words List[str] = List.new()
    defer words.free()
    words.push(concat("b"))
    words.push(concat("a"))
    own out = concat(n)
    while own w = words.pop() {
        if w == "b" and n == 0 { continue }
        own old = concat(out)
        if n == 2 and w == "b" { return w }
        println(w, old)
    }
    if own x = mk(n) {
        println(x)
        if n == 4 { return x }
    } else if own y = mk(n + 1) {
        println("next ", y)
    } else {
        println("never")
    }
    return out
}
for i in 0..6 {
    own p = a(i % 2 == 0)
    own q = b(i)
    own r = c(i)
    println(p, q, r else "none")
}
for i in 0..3 {
    let r = d(i)
    match r {
        R.Ok => {
            own s = r.s
            println(s)
        }
        R.Bad => {
            own s = r.p.s
            println(s)
        }
        _ => println("no")
    }
}
for i in 0..6 {
    own s = e(i)
    println("= ", s)
}
while own line = io_read_line() { println(line) }
""")
        want = (b"xmk0mk0\nyx1z1\nxmk2mk2\nyx3none\nxmk4x4\nyx5x5z5\nx0\nz1\nno\na0\nmk0\n= 0\na1\nb1\nnext mk2\n= 1\n"
                b"a2\n= b\na3\nb3\nnext mk4\n= 3\na4\nb4\nmk4\n= mk4\na5\nb5\nnext mk6\n= 5\nq\nw\n")
        for mode in ("--leaks", "--release", "--sanitize"):
            self.assertEqual(self.invoke("run", mode, "main.pylos", data=b"q\nw").stdout, want)

    def test_a_thread_may_use_an_owned_value_until_its_join(self):
        self.script("""import "std/list"
struct Job { text str, n int }
struct Pool { threads List[thread] }
fn Pool.wait(p *Pool) {
    for t in p.threads { join(t) }
    p.threads.free()
}
struct Worker { t thread, n int }
fn show(s str) {
    assert(len(s) > 0)
}
fn work(j *Job) {
    j.n = len(j.text)
}
fn str.shout(s str) {
    assert(len(s) > 0)
}
fn wait(xs []thread) {
    for t in xs { join(t) }
}
fn a() {
    own msg = concat("job ", 1)
    let t = spawn show(msg)
    let u = spawn msg.shout()
    defer join(u)
    if len(msg) > 100 {
        join(t)
        return
    }
    join(t)
    if len(msg) > 0 { return }
}
fn b() {
    own msg = concat("job ", 1)
    own jobs = alloc(Job, 4)
    own handles = alloc(thread, 4)
    for i in 0..4 {
        jobs[i] = Job { text: msg[i..], n: 0 }
        handles[i] = spawn work(&jobs[i])
    }
    for h in handles { join(h) }
    var more List[thread] = List.new()
    defer more.free()
    for i in 0..3 { more.push(spawn show(msg)) }
    for i in 0..len(more) { join(more[i]) }
}
fn c() {
    own msg = concat("job ", 1)
    var hs [2]thread = [spawn show(msg), spawn show("x")]
    for h in hs { join(h) }
    for i in 0..3 {
        own s = concat(i)
        let t = spawn show(s)
        if i == 1 {
            join(t)
            continue
        }
        join(t)
    }
}
a()
b()
c()
println("done")
""", b"done\n")
        self.invoke("run", "--leaks", "main.pylos")

    def test_own_may_free_an_empty_value(self):
        self.source.write_text("""fn none_there() -> ?str => none
fn f(n int) {
    own s = none_there() else ""
    own t = match n { 0 => "", _ => concat(n) }
    own xs []int = match n { 0 => [], _ => alloc(int, n) }
    own p *int = match n { 0 => null, _ => data(alloc(int, 1)) }
    own maybe ?str = match n { 0 => none, _ => concat(n) }
    println(s, t, len(xs), p == null, maybe else "none")
}
f(0)
f(2)
""")
        for mode in ("--leaks", "--release", "--sanitize"):
            self.assertEqual(self.invoke("run", mode, "main.pylos").stdout, b"0truenone\n22false2\n")
        self.invoke("build", "main.pylos", "-o", "main")
        self.assertEqual(self.invoke(exe=self.root / "main").stdout, b"0truenone\n22false2\n")

    def test_a_collection_may_drop_an_owned_value(self):
        self.script("""import "std/list"
import "std/map"
import "std/text"
struct Both { name str, all List[str] }
fn emptied(how int) -> List[str] {
    own s = concat("s", how)
    var out List[str] = List.new()
    out.push(s)
    if how == 0 {
        out.clear()
        return out
    } else if how == 1 {
        let _ = out.pop()
        out.push("one")
        return out
    } else if how == 2 {
        out[0] = "two"
        return out
    } else if how == 3 {
        out.free()
        out = List.new()
        out.push("three")
        return out
    }
    replace_all(&out)
    return out
}
fn replace_all(xs *List[str]) { for i in 0..len(xs) { xs[i] = "all" } }
fn sometimes(how int) -> List[str] {
    own s = concat("s", how)
    var out List[str] = List.new()
    if how == 0 {
        out.push(s)
        println(out[0])
        out.free()
        return List.new()
    }
    match how {
        1 => {
            out.push(s)
            out.clear()
        }
        _ => {}
    }
    for i in 0..3 {
        if i == how {
            out.push(s)
            out.clear()
            break
        }
    }
    if how == 9 { out.push(s) } else { return out }
    let p = &out
    p.clear()
    return out
}
fn both() -> Both {
    own s = concat("name")
    var all List[str] = List.new()
    all.push(s)
    // The caller gets the string that the list refers to.
    return Both { name: s, all: all }
}
fn overwritten() -> Map[int, str] {
    own s = concat("a")
    own m Map[int, str] = Map.new()
    m.set(1, s)
    m.set(1, "b")
    return m
}
for how in 0..5 {
    own got = emptied(how)
    print(len(got), " ")
    if len(got) > 0 { print(got[0], " ") }
}
println()
for how in [0, 1, 2, 9] {
    own got = sometimes(how)
    print(len(got), " ")
}
own pair = both().all
println(pair[0])
free(pair[0])
own m = overwritten()
println(m.get(1) else "")
""", b"0 1 one 1 two 1 three 1 all \ns0\n0 0 0 0 name\nb\n")
        self.invoke("run", "--leaks", "main.pylos")

    def test_a_number_from_an_owned_value_may_be_returned(self):
        self.script("""import "std/map"
struct Size { count int, wide bool }
struct Shelf { size Size, items []int }
fn Shelf.free(s Shelf) { free(s.items) }
fn Shelf.view(s Shelf) -> []int => s.items
fn distinct(xs []int) -> int {
    own seen Map[int, bool] = Map.new()
    for x in xs { seen.set(x, true) }
    return len(seen)
}
fn parity(xs []int) -> int {
    own seen Map[int, bool] = Map.new()
    for x in xs { seen.set(x % 2, true) }
    let n = len(seen)
    if n > 1 { return n }
    return match n { 0 => 0, _ => len(seen) }
}
fn shelf() -> Size {
    own s = Shelf { size: Size { count: 2, wide: true }, items: alloc(int, 2) }
    s[1] = s.size.count
    let size = s.size
    return size
}
println(distinct([1, 2, 2]), parity([1, 3]), shelf().count)
""", b"212\n")

    def test_own_frees_a_pointer_by_the_method_of_its_type(self):
        self.script("""struct Node { left *Node, right *Node, n int }
fn Node.free(n *Node) {
    if n == null { return }
    n.left.free()
    n.right.free()
    free(n)
}
fn build(depth int) -> *Node {
    own n = data(alloc(Node, 1))
    n.n = depth
    if depth > 0 {
        n.left = build(depth - 1)
        n.right = build(depth - 1)
    }
    return n
}
fn some(depth int) -> ?*Node => build(depth)
struct Box[T] { item T }
fn Box.free[T](b Box[T]) { free(b.item) }
struct Plain { n int }
fn size(n *Node) -> int {
    if n == null { return 0 }
    return 1 + size(n.left) + size(n.right)
}
own t = build(3)
own nothing *Node = null
own maybe = some(2)
own missing ?*Node = none
own inside = some(1) else return
own plain = data(alloc(Plain, 1))
own boxed = Box { item: concat("boxed") }
println(size(t), size(inside), nothing == null, plain.n, boxed.item)
""", b"153true0boxed\n")
        self.invoke("run", "--leaks", "main.pylos")
        self.invoke("run", "--sanitize", "main.pylos", ASAN_OPTIONS="detect_leaks=1" if sys.platform == "linux" else "")
        # A method that leaves the pointer leaves its block.
        self.source.write_text("""struct In { kids []int }
fn In.free(n *In) { free(n.kids) }
own x = data(alloc(In, 1))
x.kids = alloc(int, 5)
""")
        err = self.invoke("run", "--leaks", "main.pylos", status=1).stderr
        self.assertEqual(err, b"main.pylos:3: leak: 16 bytes in 1 block, never freed\n")

    def test_a_block_ends_what_it_owns(self):
        text = 'fn show(x str) { println("end ", x) }\n'
        self.source.write_text(text + 'let n = 1\n{\n    own s = concat("a", n)\n    defer show(s)\n    let n = 2\n    println(s, n)\n}\n'
                               '{}\nfor i in 0..2 {\n    {\n        own s = concat("b", i)\n        defer show(s)\n        if i == 0 { continue }\n'
                               '        println("last")\n    }\n}\nprintln(n)\n')
        for args in (("main.pylos",), ("run", "--leaks", "main.pylos"), ("run", "--release", "main.pylos")):
            self.assertEqual(self.invoke(*args).stdout, b"a12\nend a1\nend b0\nlast\nend b1\n1\n")
        for code, error in (("{ let x = 1 }\nprintln(x)", "unknown name 'x'"),
                            ("fn f() -> int { { return 1 } }\nfn g() -> int { { f() } }", "'g' must return int on every path"),
                            ("fn f() { { return }\nprintln(1) }", "unreachable statement"), ("{ break }", "loop control outside a loop"),
                            ("{ println(1)", "is never closed"), ("fn f() -> int { { return 1 }\n{} }", "unreachable statement"),
                            ("struct P { x int }\nlet p = P\n{ x: 1 }", "the brace of a record goes on the line of its name, as in P { ... }"),
                            ("struct P { x int }\nlet x = 1\nlet p = P // c\n\n{\n    x\n}", "goes on the line of its name"),
                            ("struct P { x int, y int }\nfn f() -> P {\n    return P\n    {\n        x: 1\n        y: 2\n    }\n}", "goes on the line of its name"),
                            ("const N = 1\nlet a = N\n{ x: int = 1 }", "expected a newline"), ("const N = 1\nlet a = N\n{ a }", "expected a call or assignment"),
                            ("let p = { x: 1 }", "a record starts with its type. Write Point { x: 1 }")):
            with self.subTest(code=code):
                self.check(code, error)
        # What a block keeps outlives an owned value of the block.
        self.check('import "std/list"\nvar all List[str] = List.new()\n{\n    own s = concat("a")\n    all.push(s)\n}\nprintln(all[0])', "'s' is freed")

    def test_own_stays_an_ordinary_name(self):
        self.script("""import "std/list"
struct own {
    own int
    own2 []int
}
enum Kind { own, other }
enum Held { own(own int), None }
fn f(own int, xs []int) -> int => own + len(xs)
fn own.own(own own) -> int => own.own
struct Two { a own, own own }
fn g() -> own {
    return own { own: 1, own2: [] }
}
fn use() {
    let own = 1
    println(own)
}
use()
var own = 3
own = 4
own += 1
(own) = own as int
println(own, f(own, []))
if own > 2 and own < 9 or own == 0 {
    println(match own { 1 => 2, _ => own })
}
for own in 0..2 { print(own) }
println()
own -= 1
var x = own
own = x
let k = Kind.own
match k {
    Kind.own => own = 9
    Kind.other => {}
}
println(own, " ", g().own(), " ", k)
let two = Two { a: g(), own: g() }
println(two.own.own + (Held.own(2) == Held.own) as int)
""", b"1\n55\n5\n01\n9 1 own\n2\n")
        # A function, an array and a record of that name start statements too.
        self.script("""fn own(x int) -> int {
    println("own ", x)
    return x
}
own(1)
own (2)
""", b"own 1\nown 2\n")
        self.script("""struct Box { x int }
fn Box.show(b *Box) { println(b.x) }
var own = [1, 2]
own[0] = 3
own [1] = 4
println(own[0] + own[1])
if true {
    var own = Box { x: 1 }
    own.x = 2
    own.show()
}
""", b"7\n2\n")
        # A keyword or a line break after it does not start a declaration.
        self.check("var own = 1\nown and true", "expected a call or assignment")
        self.check("var own = 1\nvar x = 2\nown\nx = 3", "expected a call or assignment")

    def test_checked_runs_catch_a_misused_owned_value(self):
        pre = """import "std/list"
fn drop(s str) { free(s) }
fn put(xs *List[str], s str) { xs.push(s) }
"""
        for body, line, message in (
            ('own s = concat("a")\nlet n = 1\ndrop(s)', 4, "second free of the same memory"),
            ('var xs List[str] = List.new()\nif true {\n    own s = concat("a")\n    put(&xs, s)\n}\nprintln(xs[0])', 9, "use of freed memory"),
            ('own xs List[int] = List.new()\nxs.push(1)\nvar ys = xs\nys.free()', 4, "second free of the same memory, in List.free"),
        ):
            with self.subTest(body=body):
                self.source.write_text(pre + body)
                err = self.invoke("main.pylos", status=1).stderr.decode()
                self.assertIn(message, err)
                self.assertIn(f"main.pylos:{line}", err.split("\n")[0])
        self.assertIn("freed at main.pylos:", err)
        # What an owned list holds is not freed with it.
        self.source.write_text(pre + 'own xs List[str] = List.new()\nput(&xs, concat("a"))\n')
        self.assertIn(b"main.pylos:5: leak: ", self.invoke("run", "--leaks", "main.pylos", status=1).stderr)

    def rejects(self, pre, cases):
        """Check programs that each have one mistake. The line counts from the end of pre."""
        for code, message, line in cases:
            with self.subTest(code=code):
                found = self.check(pre + code, message)
                self.assertEqual(found["line"], pre.count("\n") + line)
                self.assertIn(found["code"], ("ownership", "thread", "arena"))

    def accepts(self, pre, cases):
        for code in cases:
            with self.subTest(code=code):
                self.check(pre + code)

    def test_a_return_of_what_a_defer_frees_is_rejected(self):
        pre = """import "std/list"
import "std/map"
import "std/text"
struct Row { s str, n int }
struct Two { s str, t str }
enum Found { Text(s str), Nothing }
fn skip(s str) -> str => s[1..]
fn swap(s *str) { *s = "" }
fn move(from *List[int], to *List[int]) { *to = *from; *from = List.new() }
"""
        make = 'let s = concat("a", 1)\ndefer free(s)\n'
        items = "var xs List[int] = List.new()\ndefer xs.free()\nxs.push(1)\n"
        self.rejects(pre, [
            ("fn f() -> str { " + make + "return s }", "'s' is freed by the defer on line 11 before the caller gets it. "
             "Return a copy, or remove that defer and let the caller free s", 3),
            ("fn f() -> str { " + make + "return s[..1] }", "this refers to 's', which is freed by the defer on line 11", 3),
            ("fn f() -> str { " + make + "return s.trim() }", "this refers to 's'", 3),
            ("fn f() -> str { " + make + "return skip(s) }", "this refers to 's'", 3),
            ("fn f() -> str { " + make + "let t = s[1..]\nif len(t) > 1 { return t }\nreturn \"\" }", "this refers to 's'", 4),
            ("fn f() -> str { " + make + "var t = s\nprintln(t)\nreturn t }", "this refers to 's'", 5),
            ("fn f() -> ?str { " + make + "return s }", "'s' is freed by the defer", 3),
            ("fn f() -> Row { " + make + "return Row { s: s, n: 1 } }", "'s' is freed by the defer", 3),
            ("fn f() -> Found { " + make + "return Found.Text(s[1..]) }", "this refers to 's'", 3),
            ("fn f(s str) -> str { defer free(s)\nreturn s.trim() }", "this refers to 's'", 2),
            ("fn f() -> *int { let a = alloc(int, 2)\ndefer free(a)\nreturn &a[1] }", "this refers to 'a'", 3),
            ("fn f() -> *int { let p = data(alloc(Row, 1))\ndefer free(p)\nreturn &p.n }", "this refers to 'p'", 3),
            ("fn f() -> []int { " + items + "return xs[..] }", "this refers to 'xs', which is freed by the defer on line 11", 4),
            ("fn f() -> *int { " + items + "let p = &xs[0]\nreturn p }", "this refers to 'xs'", 5),
            ("fn f() -> str { var b = Builder.new()\ndefer b.free()\nb.add(1)\nreturn b.view() }", "this refers to 'b'", 4),
            ("fn f() -> *int { var m Map[int, int] = Map.new()\ndefer m.free()\nreturn m.at(1) }", "this refers to 'm'", 3),
            # An own variable has the rule built in, also inside a record.
            ('fn f() -> Row { own s = concat("a")\nreturn Row { s: s[1..], n: 1 } }', "this refers to 's', which is freed here. "
             "Store a copy of s instead, or declare s with let", 2),
            ("fn f[T](x T) -> []T { let a = alloc(T, 1)\ndefer free(a)\nreturn a }\nprintln(len(f(1)), len(f(true)))", "'a' is freed by the defer", 3),
        ])
        self.accepts(pre, [
            # The defer frees what the variable holds by then.
            'fn f() -> str { var s = concat("a")\ndefer free(s)\nlet old = s\ns = concat("b")\nreturn old }',
            'fn f(c bool) -> str { var s = concat("a")\ndefer free(s)\nlet old = s\nif c { s = concat("b") }\nreturn old }',
            'fn f() -> str { var s = concat("a")\ndefer free(s)\nlet old = s\nswap(&s)\nreturn old }',
            # Another variable, a defer in another block, a copy and a number.
            'fn f() -> str { let t = concat("b")\n' + make + "return t }",
            'fn f(c bool) -> str { let s = concat("a")\nif c { defer free(s)\nprintln(s)\nreturn "" }\nreturn s }',
            "fn f() -> str { " + make + "return concat(s[1..]) }",
            "fn f() -> int { " + make + "return len(s) + s[0] as int }",
            "fn f() -> bool { " + make + 'return s == "a" }',
            'fn f() -> str { let s = concat("a")\ndefer free(s)\nif true { let s = concat("b")\nreturn s }\nreturn "" }',
            # An own variable in the same record hands over all of the memory.
            'fn f() -> Two { own s = concat("a")\nreturn Two { s: s, t: s[1..] } }',
            # What the collection held is no longer in it, or may not be.
            "fn f() -> str { var b = Builder.new()\ndefer b.free()\nb.add(1)\nlet v = b.view()\nprintln(b.take())\nreturn v }",
            "fn f(to *List[int]) -> []int { " + items + "defer move(&xs, to)\nreturn xs[..] }",
            "fn f(to *List[int]) -> []int { " + items + "let v = xs[..]\nmove(&xs, to)\nreturn v }",
            # An empty list owns nothing, and the list itself may be empty.
            "fn f() -> List[int] { var xs List[int] = List.new()\ndefer xs.free()\nreturn xs }",
        ])

    def test_a_return_or_use_in_a_part_of_a_line_is_rejected(self):
        pre = "let c = argc() > 9\n"
        make = 'let s = concat("a", 1)\ndefer free(s)\n'
        freed = 'let s = concat("a", 1)\nfree(s)\n'
        self.rejects(pre, [
            ("fn f(t str, c bool) -> str { " + make + "return match c { true => s, false => t } }",
             "'s' is freed by the defer on line 3 before the caller gets it, so this returns freed memory whenever it runs", 3),
            ("fn g() -> ?str => none\nfn f() -> str { " + make + "return g() else s }", "so this returns freed memory whenever it runs", 4),
            # These may not evaluate the name. The memory is freed whenever they do.
            ("let a = alloc(int, 1)\nvar live = true\nfree(a)\nlive = false\nif live and a[0] == 1 { println(1) }",
             "'a' was freed on line 4, so this uses freed memory whenever it runs", 5),
            (freed + 'println(match c { true => s, false => "b" })', "so this uses freed memory whenever it runs", 3),
            ('fn maybe() -> ?str => none\n' + freed + "println(maybe() else s)", "so this uses freed memory whenever it runs", 4),
        ])

    def test_a_use_after_free_is_rejected(self):
        pre = """import "std/list"
import "std/text"
extern fn exit(code i32)
struct Row { s str, n int }
fn skip(s str) -> str => s[1..]
fn renew(s *str) { *s = "" }
fn stop() { println("bye"); exit(1) }
let c = arg(0) == "x"
"""
        make = 'let s = concat("a", 1)\n'
        freed = make + "free(s)\n"
        array = "let a = alloc(int, 2)\nfree(a)\n"
        last = "Move the free after the last use"
        self.rejects(pre, [
            (freed + "println(s)", "'s' was freed on line 10. " + last, 3),
            (array + "a[0] = 1", "'a' was freed on line 10", 3),
            (array + "for x in a { println(x) }", "'a' was freed on line 10", 3),
            (array + "println(a[1..][0])", "'a' was freed on line 10", 3),
            (freed + "if c {\nprintln(s) }", "'s' was freed on line 10", 4),
            (freed + 'let r = Row { s: s.trim(), n: 1 }', "'s' was freed on line 10", 3),
            (freed + "println(s.trim())", "'s' was freed on line 10", 3),
            ("let p = data(alloc(Row, 1))\nfree(p)\np.n = 1", "'p' was freed on line 10", 3),
            ("let p = data(alloc(int, 1))\nfree(p)\nprintln(*p)", "'p' was freed on line 10", 3),
            (make + "let t = s[1..]\nfree(s)\nprintln(t)", "'t' refers to 's', which was freed on line 11. " + last, 4),
            (make + "let t = skip(s)\nfree(s)\nprintln(t)", "'t' refers to 's', which was freed on line 11", 4),
            ("let a = alloc(int, 2)\nlet p = &a[1]\nfree(a)\n*p = 1", "'p' refers to 'a', which was freed on line 11", 4),
            (make + "let t = s\nfree(t)\nprintln(s)", "'s' was freed as 't' on line 11. " + last, 4),
            ("fn f() -> byte {\n" + freed + "return s[0] }", "'s' was freed on line 11. Read it before the free", 4),
            ("for i in 0..2 {\n" + freed + "println(s) }", "'s' was freed on line 11", 4),
            ("fn f[T](x T) {\n" + freed + "println(s, x) }\nf(1); f(true)", "'s' was freed on line 11", 4),
        ])
        self.accepts(pre, [
            # It has a new value, for certain or perhaps.
            'var s = concat("a")\nfree(s)\ns = concat("b")\nprintln(s)',
            'var s = concat("a")\nfree(s)\nif c { s = "b" }\nprintln(s)',
            'var s = concat("a")\nfree(s)\nrenew(&s)\nprintln(s)',
            'var s = concat("a")\nfree(s)\nfor i in 0..2 { if i > 0 { println(s) }\ns = "b" }',
            'var s = concat("a")\nlet t = s\ns = concat("b")\nfree(s)\nprintln(t)',
            'var s = concat("a")\nvar t = s\nfree(s)\nt = "b"\nprintln(t)',
            # The free may not have run, or was the last statement to.
            make + "if c { free(s) }\nprintln(s)",
            make + "if c { free(s)\nreturn }\nprintln(s)",
            make + "while true { free(s)\nbreak }",
            # Another variable with the same name.
            freed + 'if c { let s = "b"\nprintln(s) }',
            freed + 'for s in ["a", "b"] { println(s) }',
            # The length and the address are not the memory.
            freed + "println(len(s))",
            "let p = data(alloc(int, 1))\nlet q = p\nfree(p)\nprintln(p == null, p == q, p as int)",
            # A free of a collection leaves an empty one.
            "var xs List[int] = List.new()\nxs.push(1)\nxs.free()\nxs.push(2)\nxs.free()",
        ])

    def test_only_reading_or_writing_freed_memory_is_a_use(self):
        pre = """import "std/io"
import "std/json"
import "std/list"
import "std/map"
import "std/math"
import "std/sort"
import "std/text"
extern fn puts(s *byte) -> i32
struct Row { s str, n int }
fn unlink(live []*int, gone *int) { for i in 0..len(live) { if live[i] == gone { live[i] = null } } }
fn same(s str) -> str => s
fn keep(s str) -> str { return s }
fn older(x int, y int) -> bool => x < y
var b = Builder.new()
var m Map[str, int] = Map.new()
let s = concat("a,b")
let a = alloc(int, 3)
let p = data(alloc(Row, 1))
let q = data(alloc(List[int], 1))
free(s); free(a); free(p); free(q)
"""
        reads = {
            "s": ["print(s)", 'eprintln("x", s)', "println(pad(s, 9))", "panic(s)", "die(s)", "let t = concat(s, 1)", "println(hash_of(s))",
                  "println(s[0])", "println(s[1..])", 'println(s == "a")', 'println("b" < s)', 'match s { "a" => println(1), _ => println(2) }',
                  "for c in s { println(c as int) }", 'for w in s.split(",") { println(w) }', "for w in s.words() { println(w) }",
                  "println(s.trim())", "let n = s.to_int()", "let n = s.to_float()", 'println(s.starts_with("a"))', 'println(s.ends_with("a"))',
                  'println(s.find("a") else 0)', 'println(s.contains("a"))', 'let t = s.replace("a", "b")', "let d = json_parse(s)",
                  "b.add(s)", "b.add(1, s)", "m.set(s, 1)", "*m.at(s) = 1", "let t = io_read(s)", 'println(io_write(s, "x"))', "println(io_exists(s))",
                  "let _ = puts(data(s))", "println(same(s))", "println(s[0] == 'a' and argc() > 0)"],
            "a": ["a[0] = 1", "println(a[2])", "for x in a { println(x) }", "for x in a[1..] { println(x) }", "println(sum(a))", "fill(a, 1)", "let c = clone(a)",
                  "sort(a)", "reverse(a)", "sort_by(a, older)", "a[1] += 1"],
            "p": ["p.n = 1", "println(p.n)", "let r = *p", "*p = Row { s: \"\", n: 1 }", "println(p.s[0])", "let t = p.s"],
            "q": ["q.push(1)", "println(q[0])", "q.free()", "for x in q { println(x) }", "let v = q[..]"],
        }
        self.rejects(pre, [(use, "'" + name + "' was freed on line 20. ", 1) for name, uses in reads.items() for use in uses])
        self.rejects(pre, [
            # The caller gets what is freed already. See check_returned.
            ("fn f() -> str {\nlet x = concat(1)\nfree(x)\nreturn x }", "'x' was freed on line 23 before the caller gets it. Copy what it refers to before the free, and return the copy, or remove that free and let the caller free x", 4),
            ("fn f() -> str {\nlet x = concat(1)\nfree(x)\nreturn x[1..] }", "this refers to 'x', which was freed on line 23 before the caller gets it. Copy what it refers to before the free, and return the copy", 4),
            ("fn f() -> str {\nlet x = concat(1)\nlet y = x.trim()\nfree(x)\nreturn y }", "this refers to 'x', which was freed on line 24", 5),
            ("fn f() -> ?str {\nlet x = concat(1)\nfree(x)\nif len(x) > 9 {\nreturn same(x) }\nreturn none }", "this refers to 'x', which was freed on line 23", 5),
            ("fn f() -> Row {\nlet x = concat(1)\nfree(x)\nreturn Row { s: x, n: 1 } }", "'x' was freed on line 23", 4),
            ("fn f() -> *int {\nlet x = data(alloc(Row, 1))\nfree(x)\nreturn &x.n }", "this refers to 'x', which was freed on line 23", 4),
            ("fn f() -> []int {\nvar xs List[int] = List.new()\nxs.push(1)\nlet v = xs[..]\nxs.free()\nreturn v }", "this refers to 'xs', which was freed on line 25", 6),
            # A copy that is made later refers to the freed memory too.
            ("let t = s\nprintln(t)", "'t' refers to 's', which was freed on line 20", 2),
            ("let t = s[1..]\nlet u = t\nprintln(u)", "'u' refers to 's', which was freed on line 20", 3),
            ("var t = p\nt.n = 1", "'t' refers to 'p', which was freed on line 20", 2),
            ("let t = s\nfree(t)", "'t' was already freed as 's' on line 20", 2),
        ])
        # The value of a freed pointer may be copied, passed and compared. These also run.
        self.source.write_text(pre + """let old = p
var other = p
var r = Row { s: s, n: len(s) }
let all = [s, r.s]
var live [2]*int = [data(a), &r.n]
unlink(live[..], data(a))
println(old == p, other != null, live[0] == null, live[1] == null, len(all), len(s[1..]), len(a))
println(data(s) == null, len(keep(s)))
var rows List[str] = List.new()
rows.push(s)
rows.free(); b.free(); m.free()
other = null
""")
        self.check(self.source.read_text())
        self.assertEqual(self.invoke("run", "--leaks", "main.pylos").stdout, b"truetruetruefalse223\nfalse3\n")
        # Finding an address does not read it either, though a checked run stops there.
        self.check(pre + "let inside = &a[1]\nlet field = &p.n\nprintln(inside != field)")

    def test_a_use_counts_where_the_free_ran_before_it(self):
        pre = """import "std/list"
fn some() -> ?int => 1
fn missing() -> ?int => none
let no = argc() > 9
"""
        make = 'let s = concat("ab")\nvar xs List[int] = List.new()\nxs.push(1)\nlet v = xs[..]\n'
        end = "free(s)\nxs.push(2)\n"
        # The free ran before each of these, whenever the line or that part of it runs.
        s = "'s' was freed on line 9, so this uses freed memory whenever it runs. Move the free after the last use"
        v = "'v' refers to 'xs', which List.push changed on line 10, so this uses a stale view whenever it runs. A view lasts"
        self.rejects(pre + make + end, [
            ('assert(not no, "bad ", s)', s, 1),
            ("assert(not no or s[0] == 'x', s, v[0])", s, 1),
            ("assert(not (no and v[0] == 1))", v, 1),
            ("let n = some() else s[0] as int\nassert(n == 1)", s, 1),
            ("var n = 0\nn = some() else v[0]\nassert(n == 1)", v, 2),
            ("println(some() else s[0] as int)", s, 1),
            ("println(some() else missing() else v[0])", v, 1),
            ("let n = some() else die(s, v[0])\nassert(n == 1)", s, 1),
            ("var n = 0\nn = some() else panic(s)\nassert(n == 1)", s, 2),
            ("println(match no { true => panic(s), false => 1 })", s, 1),
            ("if no and s[0] == 'a' { println(1) }", s, 1),
            ("println(not no or v[0] == 1)", v, 1),
            ('println(match no { true => s, false => "b" })', s, 1),
            ("println(match no { true => v[0], false => 1 })", v, 1),
            ("println(if no { v[0] } else { 1 })", v, 1),
            ("println(if not no { 1 } else if v[0] == 1 { 2 } else { 3 })", v, 1),
            ("if not no { println(1) } else if no { println(2) } else if v[0] == 1 { println(3) }", v, 1),
            ("match 7 { 7 => println(1), v[0] => println(2), _ => println(3) }", v, 1),
            ("v[0] = missing() else return", v, 1),
            ("let n = some() else return\nprintln(n, v[0])", v, 2),
            ("defer assert(not no, s)", "'s' was freed on line 9, before this deferred call runs, so this uses freed memory whenever it runs", 1),
            # Every run evaluates these.
            ("println(v[0] == 1 and no)", "changed on line 10. A view lasts", 1),
            ("match v[0] { 1 => println(1), _ => println(2) }", "changed on line 10. A view lasts", 1),
            ("match 7 { v[0] => println(1), _ => println(2) }", "changed on line 10. A view lasts", 1),
            ("if v[0] == 1 { println(1) } else if no { println(2) }", "changed on line 10. A view lasts", 1),
            ("{\nprintln(v[0]) }", "changed on line 10. A view lasts", 2),
        ])
        # A change in a part that a run may skip does not count for what follows.
        for change in ("println(no and xs.remove(0) == 1)", "println(some() else xs.remove(0))", "assert(not no, xs.remove(0))",
                       "println(match no { true => xs.remove(0), false => 1 })", "println(if no { xs.remove(0) } else { 1 })",
                       "if not no { println(1) } else if xs.remove(0) == 1 { println(2) }", "let n = some() else { xs.push(3); return }\nprintln(n)"):
            with self.subTest(change=change):
                self.check(pre + make + "free(s)\n" + change + "\nprintln(v[0])\nxs.free()\n")
                self.invoke("run", "--leaks", "main.pylos")
        self.rejects(pre + make + end, [
            ("if no {\nprintln(s) }", s, 2),
            ("if no {\nprintln(v[0]) }", v, 2),
            ("if no { println(1) } else {\nprintln(s) }", s, 2),
            ("if not no { println(1) }\nelse if s == \"ab\" { println(2) }", s, 2),
            ("if let n = missing() {\nprintln(n, v[0]) }", v, 2),
            ("while no {\nprintln(s) }", s, 2),
            ("while let n = missing() {\nprintln(n, v[0]) }", v, 2),
            ("for i in 0..0 {\nprintln(i, s) }", s, 2),
            ("for x in xs {\nif x > 1 {\nprintln(s) } }", s, 3),
            ("match no {\ntrue => { println(s) },\nfalse => println(1) }", s, 2),
            ("match no {\ntrue => println(v[0]),\nfalse => println(1) }", v, 2),
            ("let n = some() else {\nprintln(s)\nreturn }\nprintln(n)", s, 2),
            ("let n = some() else {\npanic(v[0]) }\nprintln(n)", v, 2),
            ("if no {\nfree(s) }", "'s' was already freed on line 9", 2),
            ("if not no { return }\nprintln(s)", s, 2),
            ("for i in 0..2 {\nif i == 0 { continue }\nprintln(v[0]) }", v, 3),
            ("while true {\nif not no { break }\nprintln(s) }", s, 3),
        ])
        # Here the free or the change may not have run.
        maybe = [
            "if no { free(s) }\nprintln(s)\nif not no { free(s) }",
            "for i in 0..0 { free(s) }\nprintln(s)\nfree(s)",
            "while no { xs.push(2) }\nprintln(v[0])\nfree(s)",
            "match no {\ntrue => xs.push(2),\nfalse => println(1) }\nprintln(v[0])\nfree(s)",
            "let n = some() else {\nfree(s)\nreturn }\nprintln(s, n)\nfree(s)",
        ]
        for code in maybe:
            with self.subTest(code=code):
                self.source.write_text(pre + make + code + "\nxs.free()\n")
                self.check(self.source.read_text())
                self.invoke("run", "--leaks", "main.pylos")

    def test_a_free_in_a_block_of_its_own_counts_after_it(self):
        pre = """import "std/list"
struct Row { s str, n int }
fn make(n int) -> ?str { if n > 1 { return none }; return concat("m", n) }
let c = argc() > 9
"""
        make = 'let s = concat("ab")\n'
        change = 'var s = concat("ab")\n'
        view = "var xs List[int] = List.new()\nxs.push(1)\nlet v = xs[..]\n"
        self.rejects(pre, [
            (make + "{ free(s) }\nprintln(s)", "'s' was freed on line 6. Move the free after the last use", 3),
            (make + "{ { free(s) } }\nif c {\nprintln(s) }", "'s' was freed on line 6", 4),
            (make + "{ free(s) }\nfree(s)", "'s' was already freed on line 6", 3),
            (make + "{ defer free(s) }\nprintln(s)", "'s' was freed on line 6", 3),
            (make + "{ defer free(s) }\nfree(s)", "'s' was already freed on line 6", 3),
            (make + "{ defer free(s) }\ndefer free(s)", "'s' was already freed on line 6", 3),
            ("fn f() -> str {\n" + make + "{ defer free(s) }\nreturn s }", "'s' was freed on line 7 before the caller gets it", 4),
            (view + "{ xs.push(2) }\nprintln(v[0])", "'v' refers to 'xs', which List.push changed on line 8", 5),
            (view + "{ defer xs.free() }\nprintln(v[0])", "'v' refers to 'xs', which was freed on line 8", 5),
            # A value in the header of a block is freed at the end of that block.
            ("if own t = make(1) {\nvar u = t\nfree(u) }", "own frees 't' again at the end of its block. Remove this free", 3),
            ("var i = 0\nwhile own t = make(i) {\ni += 1\nvar u = t\nfree(u) }", "own frees 't' again", 5),
            ("fn f(out *str) {\nif own t = make(1) {\n*out = t[1..] } }", "this stores a reference to 't', which own frees at the end of its block. Store a copy, as in concat(t[1..])", 3),
            # Comparing two records reads both.
            ('let p = data(alloc(Row, 1))\nlet r = Row { s: "", n: 0 }\nfree(p)\nprintln(*p == r)', "'p' was freed on line 7", 4),
            ('let p = data(alloc(Row, 1))\nlet r = Row { s: "", n: 0 }\nfree(p)\nprintln(r != *p)', "'p' was freed on line 7", 4),
        ])
        for code in [
            make + "{ if c { free(s) } }\nprintln(s)\nif not c { free(s) }",
            make + 'if own t = make(1) { println(t) }\nprintln(s)\nfree(s)',
            make + "{ own t = concat(s)\nprintln(t) }\nprintln(s)\nfree(s)",
            make + '{ let s = concat("in")\nfree(s) }\nprintln(s)\nfree(s)',
            change + '{ defer free(s) }\ns = concat("z")\nprintln(s)\nfree(s)',
            change + '{ free(s)\ns = concat("z") }\nprintln(s)\nfree(s)',
            view + "println(v[0])\n{ defer xs.free() }\nxs.push(3)\nprintln(xs[0])\nxs.free()",
            'fn f(out *str) {\nif own t = make(1) {\n*out = t\nprintln(*out)\n*out = "" } }\nvar o = ""\nf(&o)',
        ]:
            with self.subTest(code=code):
                self.source.write_text(pre + code + "\n")
                self.check(self.source.read_text())
                self.invoke("run", "--leaks", "main.pylos")

    def test_a_block_in_a_loop_belongs_to_the_body_of_the_loop(self):
        pre = 'import "std/list"\nown xs List[int] = List.new()\nxs.push(1)\nxs.push(2)\n'
        way = "List.push changes 'xs' while this loop reads it, and a loop needs its collection unchanged"
        self.rejects(pre, [
            ("for x in xs {\n{ xs.push(x) } }", way, 2),
            ("for x in xs {\n{ {\nxs.push(x) } } }", way, 3),
            ("for x in xs {\narena { xs.push(x) } }", way, 2),
        ])
        for code in ["for x in xs { if x > 5 { xs.push(x) } }", "for x in xs { { if x > 5 { xs.push(x) } } }",
                     "for x in xs { if x > 5 { { xs.push(x) } } }", "for x in xs { { xs.push(x) }; break }",
                     "for x in xs { { xs.push(x); break } }", "for x in xs { { xs.push(x) }; if x > 0 { break } }",
                     "for x in xs { { own xs List[int] = List.new(); xs.push(x) } }"]:
            with self.subTest(code=code):
                self.source.write_text(pre + code + "\nprintln(len(xs))\n")
                self.check(self.source.read_text())
                self.invoke("run", "--leaks", "main.pylos")

    def test_a_free_counts_until_an_assignment_that_can_run_first(self):
        make = 'var s = concat("a")\n'
        freed = "'s' was freed on line "
        self.rejects("", [
            (make + 'free(s)\nfor i in 0..2 {\nprintln(s) }\ns = concat("b")\nfree(s)', freed + "2, so this uses freed memory whenever it runs", 4),
            (make + 'free(s)\nwhile argc() > 0 {\nfor i in 0..2 {\nprintln(s) } }\ns = concat("b")', freed + "2, so this uses", 5),
            (make + "for j in 0..2 {\nfree(s)\nfor i in 0..2 {\nprintln(s) }\ns = concat(\"b\") }", freed + "3, so this uses", 5),
            # A break leaves only the loop it is in.
            ('let s = concat("a")\ndefer println(s)\nwhile true { break }\nfree(s)', "the deferred call on line 2 uses 's' after this free, so this is a mistake whenever it runs. In place of this free, write defer free(s) above line 2", 4),
            ("var xs List[int] = List.new()\nlet v = xs[..]\nxs.insert(0, 1)\nfor i in 0..2 {\nprintln(v[0]) }\nxs = List.new()", "'v' refers to 'xs', which List.insert changed on line 3, so this uses a stale view whenever it runs", 5),
        ])
        self.accepts("", [
            make + 'free(s)\nfor i in 0..2 {\nif i > 0 { println(s) }\ns = concat("b") }',
            make + 'free(s)\nfor j in 0..2 {\nfor i in 0..j {\nprintln(s) }\ns = concat("b") }',
            make + 'for j in 0..2 {\nif j == 0 { free(s) }\nfor i in 0..j {\nprintln(s)\nfree(s)\ns = concat("b") }\ns = concat("b") }',
            'let s = concat("a")\ndefer println(s)\nwhile true { if argc() > 0 { return } }\nfree(s)',
        ])

    def test_a_block_runs_its_deferred_calls_from_the_last(self):
        for block in ("{\n@ }", "arena {\n@ }", "fn f() {\n{\n@ } }\nf()", "if argc() == 0 {\n{\n@ } }"):
            with self.subTest(block=block):
                self.source.write_text(block.replace("@", 'let s = concat("a")\ndefer free(s)\ndefer println(s)') + "\n")
                self.invoke("check", "main.pylos")
                self.assertEqual(self.invoke("run", "--leaks", "main.pylos").stdout, b"a\n")
                self.source.write_text(block.replace("@", "var xs = List.from([1])\ndefer xs.free()\ndefer println(xs[..])") + "\n")
                self.invoke("check", "main.pylos")
        # A block inside runs its own before that, whatever kind it is.
        for block in ("{\n@ }", "arena {\n@ }"):
            for inner in ("{\n@ }", "arena {\n@ }", "if argc() == 0 {\n@ }", "if argc() > 0 { println(1) } else {\n@ }", "for i in 0..1 {\n@ }", "while true {\n@\nbreak }", "match argc() {\n0 => {\n@ }\n_ => {} }", "{\nif argc() == 0 {\n@ } }"):
                with self.subTest(block=block, inner=inner):
                    self.source.write_text('let s = concat("a")\n' + block.replace("@", "defer free(s)\ndefer println(s)\n" + inner.replace("@", "defer println(s)")) + "\n")
                    self.assertEqual(self.invoke("run", "--leaks", "main.pylos").stdout, b"a\na\n")
        # The name in the advice is one that the line it names can use.
        self.rejects("", [
            ('let s = concat("a")\ndefer println(s)\nlet t = s\ndefer free(t)', "In place of this defer, write defer free(s) above line 2", 4),
            ('{\nlet s = concat("a")\ndefer println(s)\ndefer free(s) }', "the deferred call on line 3 uses 's' after this one has freed it", 4),
            ('let s = concat("a")\ndefer println(s)\nlet t = s\nfree(t)', "In place of this free, write defer free(s) above line 2", 4),
            ('let s = concat("a")\ndefer println(s)\n{\nlet t = s\nfree(t) }', "In place of this free, write defer free(s) above line 2", 5),
        ])

    def test_a_long_function_with_memory_reports_checks_quickly(self):
        n = 16000
        shapes = {
            "lends to a long function": "fn look(m *Map[str, int]) -> int {\n" + "println(m.get(\"a\") else 0)\n" * n + "return 1 }\nfn show(m Map[str, int], n int) { println(len(m), n) }\n"
            "fn f() {\nvar m Map[str, int] = Map.new()\n" + "show(m, look(&m))\n" * n + "}\n",
            "names of one text": "fn f() {\nlet s0 = concat(1)\n" + "".join(f"let s{i} = s{i - 1}\n" for i in range(1, n)) + "free(s0)\n" + "".join(f"if argc() > 0 {{ println(s{i}) }}\n" for i in range(n)) + "}\n",
        }
        for name, text in shapes.items():
            with self.subTest(shape=name):
                self.source.write_text(text)
                before = resource.getrusage(resource.RUSAGE_CHILDREN).ru_utime
                self.invoke("check", "main.pylos", status=int("names" in name))
                # Each took more than ten seconds when every line looked at all others.
                self.assertLess(resource.getrusage(resource.RUSAGE_CHILDREN).ru_utime - before, 5)

    def test_a_use_in_a_loop_does_not_see_what_another_branch_assigns(self):
        pre = 'var s = concat("a")\nfree(s)\n'
        use = "for i in 0..2 { println(s) }"
        self.rejects("", [
            (pre + f'if argc() == 1 {{\n{use}\n}} else {{ s = "b" }}', "'s' was freed on line 2, so this uses freed memory whenever it runs", 4),
            (pre + f'if argc() == 1 {{\n{use}\n}} else if argc() == 2 {{ s = "b" }}', "'s' was freed on line 2, so this uses freed memory whenever it runs", 4),
            (pre + f'match argc() {{\n1 => {{\n{use}\n}}\n_ => {{ s = "b" }}\n}}', "'s' was freed on line 2, so this uses freed memory whenever it runs", 5),
            ('if argc() == 1 { free("abc") }', "it was never allocated, so this is a mistake whenever it runs. Remove this free", 1),
            ("if argc() == 1 { free(arg(0)) }", "it was never allocated, so this is a mistake whenever it runs. Remove this free", 1),
            ('free("abc")', "it was never allocated. Remove this free", 1),
            ("fn second(n int, t []int) -> []int => t\nfn f() -> []int {\nvar a = [1, 2]\nif argc() == 1 { return second(1, a[..]) }\nreturn [] }",
             "cannot return a reference to local storage, so this is a mistake whenever it runs", 4),
        ])
        self.accepts("", [
            pre + f'for k in 0..2 {{\nif k == 1 {{\n{use}\n}} else {{ s = "b" }}\n}}',
            pre + f'if argc() == 1 {{ s = "b"\n{use}\n}} else {{ s = "c" }}',
            pre + f'if argc() == 2 {{\n{use}\n}}'.replace("println(s)", "println(1)"),
        ])

    def test_a_memory_report_is_certain_after_another_error(self):
        """A function has at most one, before any other error, and nothing broken makes it doubtful."""
        use = "let s = concat(1)\nfree(s)\nprintln(s)\n"
        loop = "fn g() {\nvar xs List[int] = List.new()\nxs.push(1)\nfor x in xs { xs.push(x); stop() }\n}\n"
        for code, expected in [
            ("fn f() {\n" + use + "free(s)\nlet z = missing\n}\n", [(4, "ownership"), (6, "unknown-name")]),
            ("fn f() {\nlet z = missing\n" + use + "}\n", [(2, "unknown-name")]),
            ("fn f() {\n" + use + "}\nfn g() {\n" + use + "}\n", [(4, "ownership"), (9, "ownership")]),
            ("let z = missing\n" + use, [(1, "unknown-name")]),
            # Without its body, stop looks as if it came back.
            ("fn stop() { die(\"x\" }\n" + loop, [(1, "unclosed")]),
            ("fn stop() { let y = nope; die(\"x\") }\n" + loop, [(1, "unknown-name")]),
            ("fn stop() { }\n" + loop, [(5, "ownership")]),
        ]:
            with self.subTest(code=code):
                self.source.write_text(code)
                found = json.loads(self.invoke("check", "--json", "main.pylos", status=1).stdout)["diagnostics"]
                self.assertEqual([(d["line"], d["code"]) for d in found], expected)

    def test_a_local_array_that_a_loop_or_slice_changes_may_be_returned(self):
        """Its pointers may lead somewhere else by then. A loop that only reads leaves them."""
        pre = "fn put(v []*int, q *int) { v[0] = q }\n"
        for change in ["let v = a[..]\nv[0] = q", "put(a[..], q)", "fill(a[..], q)", "for i, p in a { a[i] = q }"]:
            with self.subTest(change=change):
                self.script(f"{pre}fn f(q *int) -> [1]*int {{ var x = 1; var a = [&x]\n{change}\nreturn a }}\nvar y = 5\nprintln(*f(&y)[0])", b"5\n")
        self.rejects("", [("fn f() -> [1]*int { var x = 1; var a = [&x]\nfor p in a { println(*p) }\nreturn a }", "this refers to 'x', local storage that ends with the function", 3)])

    def test_writing_a_whole_value_reads_it(self):
        two = "let xs = alloc(int, 2)\n"
        view = "own xs List[int] = List.new()\nxs.push(1)\nlet v = xs[..]\nxs.push(2)\n"
        texts = "own xs = List.from([concat(1)])\nfree_all(xs[..])\n"
        counts = "own m Map[str, str] = Map.new()\nm.set(\"a\", concat(1))\nm.free_values()\n"
        for code, message, line in [
            (two + "free(xs)\nprintln(xs)", "'xs' was freed on line 2", 3),
            (two + "free(xs)\nown s = concat(xs)", "'xs' was freed on line 2", 3),
            (two + "free(xs)\npanic(\"x\", xs[..1])", "'xs' was freed on line 2", 3),
            (two + "free(xs)\nreturn xs[0]", "'xs' was freed on line 2", 3),
            (view + "println(v)", "'v' refers to 'xs', which List.push changed on line 4", 5),
            (texts + "println(xs)", "the items of 'xs' were freed by free_all on line 2. Move that call after the last use", 3),
            (counts + "println(m)", "the items of 'm' were freed by free_values on line 3. Move that call after the last use", 4),
        ]:
            self.rejects("", [(code, message, line)])
        for code, status in [
            (two + "let ys = alloc(int, 3)\nfree(xs)\nprintln(xs == ys)\nprintln(xs == [])\nfree(ys)", 0),
            (view + "println(xs == v, v == [1, 2])", 0),
            ("var xs = List.from([1, 2])\nxs.free()\nprintln(xs)", 0),
            ("let p = data(alloc(int, 1))\nfree(p)\nprintln(p == null)", 0),
            (texts + "xs.clear()\nprintln(xs)", 0),
            (texts + "for i in 0..len(xs) { xs[i] = \"b\" }\nprintln(xs)", 0),
            (counts + "m.clear()\nprintln(m)", 0),
            # return N leaves a script, after what defer and own free.
            ("let s = concat(12)\ndefer free(s)\nown t = concat(s)\nreturn len(t)", 2),
            ("own xs List[int] = List.new()\nxs.push(1)\nfor x in xs {\nxs.push(x)\nreturn 3\n}", 3),
            ("let s = concat(1)\nif argc() > 5 {\nfree(s)\nreturn 2\n}\nprintln(s)\nfree(s)", 0),
        ]:
            with self.subTest(code=code):
                self.check(code)
                self.assertEqual(self.invoke("run", "--leaks", "main.pylos", status=status).stderr, b"")

    def test_a_loop_frees_its_item(self):
        """The item is a copy, but what it leads to is that of the list."""
        self.rejects("own xs = List.from([concat(\"a\", 1)])\n", [
            ("for t in xs { free(t); println(t) }", "'t' was freed on line 2", 1),
            ("for t in xs { free(t); free(t) }", "'t' was already freed on line 2", 1)])

    def test_memory_rules_know_which_library_functions_run_the_program(self):
        """An order can ask a method of the program, which may stop it."""
        pre = """struct Row { n int }
struct By { n int }
fn By.before(o By, a int, b int) -> bool => a < b
own rows = List.from([Row { n: 9 }, Row { n: 1 }])
own h Heap[Row] = Heap.new()
own xs List[int] = List.new()
xs.push(1)
"""
        calm = "fn Row.before(a Row, b Row) -> bool => a.n < b.n\n"
        stops = 'fn Row.before(a Row, b Row) -> bool { if a.n > 5 { panic("stop") }; return a.n < b.n }\n'
        for call in ["sort(rows[..])", "println(min(Row { n: 9 }, Row { n: 9 }).n)", "h.push(Row { n: 9 })", "let r = h.pop()", "sort_with([1, 2], By { n: 1 })"]:
            with self.subTest(call=call):
                loop = "for x in xs {\nxs.push(x)\n" + call + " }"
                self.check(calm + pre + loop, "List.push changes 'xs' while this loop reads it")
                self.check(stops + pre + loop)
        self.rejects("", [
            ("let s = concat(\"a\", 1)\nfree(s)\nown t = s.to_upper()", "'s' was freed on line 2", 3),
            ("let p = alloc(str, 2)\nfree(p)\nown t = join(p, \",\")", "'p' was freed on line 2", 3),
            ("let p = alloc(int, 2)\nfree(p)\nown t = List.from(p)", "'p' was freed on line 2", 3),
            ("own xs = List.from([concat(\"a\", 1)])\nfree_all(xs[..])\nown s = join([\"q\"], \",\")\nprintln(s, xs[0])", "'xs[0]' was freed by free_all on line 2", 4),
            # A join of texts waits for no thread, so the view is still known.
            ("fn f(xs *List[int], p []str) {\nlet v = xs[..]\nxs.free()\nown s = join(p, \",\")\nprintln(s, v[0]) }", "'v' refers to 'xs', which was freed on line 3", 5),
        ])

    def test_a_use_of_an_item_after_free_all_is_rejected(self):
        pre = """import "std/list"
import "std/map"
import "std/text"
struct R { s str }
fn R.free(r *R) => free(r.s)
struct Q { s str }
fn Q.free(r *Q) => free(r.s)
fn show(s str) => println("[", s, "]")
fn touch(xs *List[str]) { xs.push("new") }
let c = argc() > 9
var xs List[str] = List.new()
xs.push(concat("ab"))
xs.push(concat("cd"))
var m Map[str, str] = Map.new()
m.set("k", concat("v"))
"""
        self.rejects(pre, [
            ("free_all(xs[..])\nprintln(xs[0])", "'xs[0]' was freed by free_all on line 16. Move that call after the last use", 2),
            ('free_all(xs[..])\nprintln("a", xs[1])', "'xs[1]' was freed by free_all on line 16. Move that call after the last use", 2),
            ("free_all(xs[..])\nprintln(xs[0][0] as int)", "'xs[0]' was freed by free_all on line 16. Move that call after the last use", 2),
            ("free_all(xs[..])\nprintln(xs[0].trim())", "'xs[0]' was freed by free_all on line 16. Move that call after the last use", 2),
            ("free_all(xs[..])\nfree(xs[0])", "'xs[0]' was already freed by free_all on line 16. Memory is freed once, so remove one of the two", 2),
            ("free_all(xs[..])\nfree_all(xs[..])", "the items of 'xs' were already freed by free_all on line 16. Memory is freed once, so remove one of the two", 2),
            ("let x = xs[0]\nfree_all(xs[..])\nprintln(x)", "'x' was freed by free_all on line 17. Move that call after the last use", 3),
            ("let x = xs[0]\nfree_all(xs[..])\nxs.free()\nprintln(x)", "'x' was freed by free_all on line 17. Move that call after the last use", 4),
            ("let x = xs[0]\nfree_all(xs[..])\nif c { println(x) }", "'x' was freed by free_all on line 17, so this uses freed memory whenever it runs. Move that call after the last use", 3),
            ("let x = xs[0]\nfree_all(xs[..])\nfree(x)", "'x' was already freed by free_all on line 17. Memory is freed once, so remove one of the two", 3),
            ("let x = xs[0]\nfree_all(xs[..])\ndefer free(x)", "'x' was already freed by free_all on line 17. Memory is freed once, so remove one of the two", 3),
            ("let x = xs[0]\n{ free_all(xs[..])\n}\nprintln(x)", "'x' was freed by free_all on line 17. Move that call after the last use", 4),
            ("let x = xs[0]\narena { free_all(xs[..])\n}\nprintln(x)", "'x' was freed by free_all on line 17. Move that call after the last use", 4),
            ('let x = xs[0]\nprintln(x)\nlet n = count(xs[..], "q")\nfree_all(xs[..])\nprintln(x)', "'x' was freed by free_all on line 19. Move that call after the last use", 5),
            ("fn f(xs []str) -> str {\nlet x = xs[0]\nfree_all(xs)\nreturn x }\nprintln(f(xs[..]))", "'x' was freed by free_all on line 18 before the caller gets it. Copy what it refers to before that call, and return the copy", 4),
            ("fn f(xs []str) -> str {\nfree_all(xs)\nreturn xs[0] }\nprintln(f(xs[..]))", "'xs[0]' was freed by free_all on line 17 before the caller gets it. Copy what it refers to before that call, and return the copy", 3),
            ("fn f(xs []str) {\nfree_all(xs)\nprintln(xs[0]) }\nf(xs[..])", "'xs[0]' was freed by free_all on line 17. Move that call after the last use", 3),
            ('var ys = [concat("a")]\nfree_all(ys[..])\nprintln(ys[0])', "'ys[0]' was freed by free_all on line 17. Move that call after the last use", 3),
            ("m.free_values()\nm.free_values()", "the items of 'm' were already freed by free_values on line 16. Memory is freed once, so remove one of the two", 2),
            ('let v = *m.at("k")\nm.free_values()\nprintln(v)', "'v' was freed by free_values on line 17. Move that call after the last use", 3),
            ('let v = *m.at("k")\nm.free_values()\nm.free()\nprintln(v)', "'v' was freed by free_values on line 17. Move that call after the last use", 4),
            ('free_all(xs[..])\nwhile xs[0] == "a" { println(1); break }', "'xs[0]' was freed by free_all on line 16. Move that call after the last use", 2),
            ('free_all(xs[..])\nif xs[0] == "a" { println(1) }', "'xs[0]' was freed by free_all on line 16. Move that call after the last use", 2),
            ('free_all(xs[..])\nmatch xs[0] { "a" => println(1), _ => println(2) }', "'xs[0]' was freed by free_all on line 16. Move that call after the last use", 2),
            ("free_all(xs[..])\nfor ch in xs[0] { println(ch as int) }", "'xs[0]' was freed by free_all on line 16. Move that call after the last use", 2),
            ("var ps = [data(alloc(int, 1))]\nfree_all(ps[..])\nprintln(*ps[0])", "'ps[0]' was freed by free_all on line 17. Move that call after the last use", 3),
        ])
        for code in [
            'free_all(xs[..])\nxs[0] = concat("n")\nprintln(xs[0])\nfree(xs[0])',
            'xs.push("q")\nlet x = "lit"\nxs[2] = concat("r")\nfree_all(xs[..])\nprintln(x)',
            'let x = xs.pop() else ""\nfree_all(xs[..])\nprintln(x)\nfree(x)',
            'let x = xs[1]\nlet y = xs.pop() else ""\nfree_all(xs[..])\nprintln(x, y)\nfree(x)',
            'let x = xs[0]\nxs[0] = concat("n")\nfree_all(xs[..])\nprintln(x)\nfree(x)',
            "let x = xs[0]\nlet y = xs.remove(0)\nfree_all(xs[..])\nprintln(x)\nfree(y)",
            'free_all(xs[..])\nif c { xs[0] = "" }\nprintln(len(xs))',
            "if c { free_all(xs[..])\n}\nprintln(xs[0])\nfree_all(xs[..])",
            "let x = xs[0]\nif c { free_all(xs[..])\n}\nprintln(x)\nfree_all(xs[..])",
            'free_all(xs[..])\nxs.clear()\nxs.push(concat("n"))\nprintln(xs[0])\nfree(xs[0])',
            'free_all(xs[..])\nfill(xs[..], "z")\nprintln(xs[0])',
            "free_all(xs[..])\ntouch(&xs)\nprintln(xs[2])",
            "let x = clone(xs[..])\nfree_all(xs[..])\nprintln(len(x))\nfree(x)",
            "own ys = clone(xs[..])\nfree_all(xs[..])\nprintln(len(ys))",
            "defer free_all(xs[..])\nprintln(xs[0])",
            "let x = xs[0]\nxs.clear()\nfree_all(xs[..])\nprintln(x)\nfree(x)\nm.free_values()\nm.clear()\nlet z = 0",
            "let x = xs[0]\nxs.free()\nfree_all(xs[..])\nprintln(x)\nfree(x)",
            'var x = xs[0]\nfree_all(xs[..])\nx = "n"\nprintln(x)',
            "var ys = xs[..]\nfree_all(xs[..])\nys = alloc(str, 1)\nprintln(ys[0])\nfree(ys)",
            'm.free_values()\nm.set("k", "n")\nprintln(*m.at("k"))',
            'm.free_values()\nprintln(*m.at("new"))',
            'let v = *m.at("k")\nm.set("k", concat("n"))\nm.free_values()\nprintln(v)\nfree(v)',
            "m.free_values()\nm.clear()\nm.free_values()",
            'var rs = [R { s: concat("a") }]\nfree_all(rs[..])\nprintln(len(rs))',
            "for x in xs { println(x) }\nfree_all(xs[..])\nxs.free()",
            'for i in 0..2 {\nif i == 1 { xs[0] = concat("n"); xs[1] = concat("n") }\nlet x = xs[0]\nprintln(x)\nfree_all(xs[..])\n}',
            'for i in 0..2 {\nprintln(xs[0])\nfree_all(xs[..])\nxs[0] = concat("n")\nxs[1] = concat("n") }\nfree_all(xs[..])',
            'let v = xs[..]\nfree_all(xs[..])\nv[0] = "n"\nprintln(xs[0])',
            'var ys = alloc(str, 1)\nys[0] = concat("a")\nlet x = ys[0]\nlet old = ys\nys = xs[..]\nfree_all(ys)\nprintln(x)\nfree(x)\nfree(old)',
        ]:
            with self.subTest(code=code):
                self.source.write_text(pre + code + "\n")
                self.check(self.source.read_text())
                self.invoke("main.pylos")

    def test_the_newer_functions_of_the_library_read_what_they_are_given(self):
        pre = 'import "std/list"\nimport "std/text"\nlet s = concat("A b")\nlet xs = alloc(int, 2)\nfree(s)\nfree(xs)\n'
        self.rejects(pre, [
            ("println(s.to_lower())", "'s' was freed on line 5", 1),
            ("println(count(xs, 1))", "'xs' was freed on line 6", 1),
            ('println(len(s.split(" ").to_list()))', "'s' was freed on line 5", 1),
            ("println(len(s.words().to_list()))", "'s' was freed on line 5", 1),
            ("println(len(s.lines().to_list()))", "'s' was freed on line 5", 1),
            ("let ys = alloc(str, 1)\nfree(ys)\nfree_all(ys)", "'ys' was freed on line 8", 3),
        ])

    def test_a_deferred_call_uses_what_is_there_at_the_end_of_its_block(self):
        text = 'let s = concat("ab")\n'
        view = "var xs List[int] = List.new()\nxs.push(1)\nlet v = xs[..]\n"
        self.rejects("let c = argc() > 9\n", [
            (text + "free(s)\ndefer println(s)", "'s' was freed on line 3, before this deferred call runs. In place of that free, write defer free(s) above this line", 3),
            (text + "defer println(s)\nfree(s)", "the deferred call on line 3 uses 's' after this free. In place of this free, write defer free(s) above line 3", 3),
            (text + "defer println(s)\ndefer free(s)", "the deferred call on line 3 uses 's' after this one has freed it, because deferred calls run in reverse order. Move this defer above line 3", 3),
            (text + "defer println(s[1..])\n{\nfree(s) }", "the deferred call on line 3 uses 's' after this free", 4),
            (view + "xs.push(2)\ndefer println(v)", "'v' refers to 'xs', which List.push changed on line 5. A view lasts until its collection changes, so take it again after that", 5),
            (view + "defer println(v)\nxs.push(2)", "the deferred call on line 5 uses 'v', which refers to 'xs', after this change. A view lasts until its collection changes, so take it after the change and defer the call there", 5),
            (view + "defer println(v)\nprintln(xs.remove(0))", "the deferred call on line 5 uses 'v', which refers to 'xs', after this change", 5),
            (view + "defer println(v)\nxs.free()", "the deferred call on line 5 uses 'v' after this free. In place of this free, write defer xs.free() above line 5", 5),
            (view + "defer println(v)\ndefer xs.free()", "Move this defer above line 5", 5),
        ])
        # The advice, and what is not certain.
        self.accepts("let c = argc() > 9\n", [
            text + "defer free(s)\ndefer println(s)",
            view + "defer xs.free()\ndefer println(v)",
            text + "defer println(s)\nif c { free(s) }",
            text + "defer println(s)\nif c { return }\nfree(s)",
            text + "defer println(s)\n{\nif c { return }\nfree(s) }",
            'var s = concat("ab")\ndefer println(s)\nfree(s)\ns = "b"',
            'var s = concat("ab")\nfree(s)\ndefer println(s)\ns = "b"',
            "var xs List[int] = List.new()\nxs.push(1)\nvar v = xs[..]\ndefer println(v)\nxs.push(2)\nv = xs[..]",
            text + "{\ndefer println(s) }\nfree(s)",
            "fn stop() { panic(1) }\n" + text + "defer println(s)\ndefer stop()\nfree(s)",
        ])
        # Whether the block comes to its end does not matter for the order of its deferred calls.
        reverse = "the deferred call on line 3 uses 's' after this one has freed it, because deferred calls run in reverse order, so this is a mistake whenever it runs. Move this defer above line 3"
        self.rejects("fn count() { var k = 0\nwhile k < 2 { k += 1 } }\n", [
            (text + "defer println(s)\ndefer free(s)\nwhile argc() > 0 {}", reverse.replace("3", "4"), 3),
            (text + "defer println(s)\ndefer free(s)\ncount()", reverse.replace("3", "4"), 3),
            (text + "defer println(s)\ndefer free(s)\nwhile true { if argc() == 0 { break } }", reverse.replace("3", "4"), 3),
            (text + "defer println(s)\ndefer free(s)\nif argc() > 9 { return }\npanic(1)", reverse.replace("3", "4"), 3),
            (text + "defer free(s)\ndefer free(s)\ncount()", "the defer on line 4 already frees 's', so this is a mistake whenever it runs. Remove one of the two", 3),
            (text + "defer free(s)\nif argc() == 0 {\ndefer free(s)\ncount() }\nprintln(1)", "the defer on line 4 already frees 's', so this is a mistake whenever it runs. Remove one of the two", 4),
            # The error is at the defer, not at the last line of its block.
            (text + "defer println(s)\n{\ndefer free(s)\nprintln(1)\nwhile argc() > 9 {\nprintln(2)\n} }\nprintln(3)", reverse.replace("3", "4"), 4),
        ])
        self.accepts("fn count() { var k = 0\nwhile k < 2 { k += 1 } }\nfn stop() { exit(0) }\n", [
            # None of these comes to the deferred calls.
            text + "defer println(s)\ndefer free(s)\nexit(0)",
            text + "defer free(s)\ndefer free(s)\ncount()\nstop()",
            text + "defer println(s)\ndefer free(s)\nwhile true { if argc() == 0 { exit(0) } }",
            text + "defer println(s)\ndefer free(s)\nif argc() == 0 { die(1) } else { while true { sleep(0.1) } }",
            "fn serve() { while true { println(1) } }\n" + text + "defer free(s)\ndefer free(s)\nserve()",
            "extern fn _exit(status i32)\n" + text + "defer free(s)\ndefer free(s)\n_exit(0)",
            text + "defer println(s)\ndefer free(s)\ndefer exit(0)",
            text + "defer println(s)\ndefer free(s)\nassert(false)",
            # Here the free runs, and maybe not what was deferred before it.
            text + "defer free(s)\nif argc() == 0 {\ndefer free(s) }\ncount()\nexit(0)",
            text + "defer println(s)\nif argc() == 0 {\ndefer free(s)\ncount() }",
            text + "defer println(s)\nfree(s)\ncount()\nstop()",
            'var s = concat("ab")\ndefer free(s)\ndefer free(s)\nwhile argc() > 9 { s = "b" }\nexit(0)',
        ])
        # A checked run stops at each kind.
        for code in (text + "free(s)\ndefer println(s)", text + "defer println(s)\ndefer free(s)", text + "defer println(s)\ndefer free(s)\nvar k = 0\nwhile k < 2 { k += 1 }"):
            self.source.write_text(code + "\n")
            self.invoke("run", "main.pylos", status=1)

    def test_two_deferred_calls_are_a_mistake_unless_no_way_comes_to_them(self):
        types = "struct Quit { n int }\nstruct Show { n int }\nstruct Box { q Quit, w Show }\nextern fn _exit(status i32)\nextern fn abort()\nextern fn abs(x i32) -> i32\n"
        functions = ["fn Quit.end(q Quit) { println(q.n); exit(0) }\n", "fn Show.end(w Show) { println(w.n) }\n", "fn Quit.far(q Quit) { q.end() }\n", "fn make() -> Quit => Quit { n: 1 }\n",
                     "fn few() -> bool => argc() == 0\n", "fn serve() { while true { sleep(0.1) } }\n", "fn code(n int) -> int { _exit(1); return n }\n", "fn work() {}\n",
                     "fn fact(n int) -> int { if n < 2 { return 1 }; return n * fact(n - 1) }\n", "fn even(n int) -> bool => n == 0 or odd(n - 1)\n", "fn odd(n int) -> bool => n != 0 and even(n - 1)\n"]
        body = 'let s = concat("ab")\ndefer free(s)\ndefer free(s)\nlet q = Quit { n: 1 }\nlet w = Show { n: 2 }\nlet box = Box { q: q, w: w }\nlet qs = [q]\nprintln(box.q.n, w.n, qs[0].n)\n'
        silent = ("exit(0)", "die(1)", "panic(1)", "_exit(0)", "abort()", "serve()", "println(code(1))", "println(code(1) > 0 and few())", "while true { sleep(0.1) }",
                  "if few() { exit(0) } else { serve() }", "match q.n { 1 => panic(1), _ => { println(1); die(1) } }", "while few() { println(1) }; exit(0)", "defer exit(0)", "{ serve() }",
                  # A method goes by the type of its receiver.
                  "q.end()", "q.far()", "make().end()", "box.q.end()")
        reported = ("if few() { exit(0) }", "if few() { die(1) }", "if few() { panic(1) }", "if few() { println(1) } else { exit(0) }", "println(abs(-3))", "join(spawn work())", "let t = spawn work(); join(t)",
                    "println(fact(4))", "println(even(4))", "while true { if few() { break } }", "while few() { sleep(0.1) }", "println(few() and code(1) > 0)", "if few() { defer exit(0) }",
                    "spawn serve(); sleep(0.1)",
                    # The type of an item takes more than the declarations to know, so this counts as returning.
                    "qs[0].end()", "w.end()", "box.w.end()")
        for start, end in (("fn go() {\n", "\n}\n"), ("", "\n"), ('test "t" {\n', "\n}\n")):
            for calls, error in ((silent, None), (reported, "already frees 's', so this is a mistake whenever it runs. Remove one of the two")):
                for call in calls:
                    code = start + body + call + end
                    for text in (types + "".join(functions) + code, code + "".join(reversed(functions)) + types):
                        with self.subTest(start=start, call=call, text=text):
                            self.check(text, error)

    # Two deferred calls of the same free, where a way to them may be missed.
    TWICE = """struct Inner { m int }
struct Pair { n int, sub Inner }
fn few() -> bool => argc() == 0
fn opt() -> ?int { if few() { return none }; return 1 }
fn word() -> ?str { if few() { return none }; return concat("w") }
"""
    PLACES = "var x = 1\nvar xs = [1, 2]\nvar p = Pair { n: 1, sub: Inner { m: 2 } }\nvar y = 3\nlet q = &y\nprintln(x, xs[0], p.n, p.sub.m, *q)\n"

    def ways_out(self, body, error, kinds=("fn", "test", "script")):
        start = self.PLACES + 'let s = concat("ab")\ndefer free(s)\ndefer free(s)\n'
        for kind in kinds:
            before, after = {"fn": ("fn go() {\n", "\n}\ngo()\n"), "test": ('test "t" {\n', "\n}\n"), "script": ("", "\n")}[kind]
            with self.subTest(kind=kind, body=body):
                self.check(self.TWICE + before + start + body + after, "already frees 's'" if error else None)

    def test_a_way_out_counts_in_the_else_of_each_statement(self):
        values = [f"x {op} opt()" for op in ("=", "+=", "-=", "*=", "/=", "%=", "&=", "|=", "^=", "<<=", ">>=")]
        values += [f"{place} = opt()" for place in ("p.n", "p.sub.m", "xs[0]", "xs[len(xs) - 1]", "*q")] + ["let v = opt()", "var v = opt()", "own v = word()"]
        for value in values:
            use = "; println(v)" if " v " in value else ""
            for leave in ("else return", "else { println(1); return }"):
                self.ways_out(f"{value} {leave}{use}\nexit(0)", True, ("fn", "test"))
            for leave in ("else break", "else { println(1); break }"):
                self.ways_out(f"while true {{ {value} {leave}{use} }}", True)
            self.ways_out(f"while true {{ {value} else continue{use}; exit(0) }}", False, ("fn",))
            self.ways_out(f"{value} else {{ exit(1) }}{use}\nexit(0)", False, ("fn",))
            # A function that leaves this way is not one that never returns.
            for leave, never in (("else return", False), ("else { exit(1) }", True)):
                with self.subTest(value=value, leave=leave):
                    self.check(self.TWICE + "fn last() {\n" + self.PLACES + f"{value} {leave}{use}\nexit(0)\n}}\n" + 'fn go() {\nlet s = concat("ab")\ndefer free(s)\ndefer free(s)\nlast()\n}\ngo()\n',
                               None if never else "already frees 's'")

    def test_a_way_out_counts_as_a_statement_in_each_block(self):
        blocks = ("{ %s }", "arena { %s }", "if few() { %s }", "if few() { println(1) } else { %s }", "if few() { println(1) } else if x == 1 { %s }", "if let v = opt() { println(v); %s }", "if own v = word() { println(v); %s }",
                  "match x { 1 => { %s }, _ => {} }", "match x { 1 => %s, _ => {} }", "x = opt() else { %s }", "if few() { arena { x += opt() else { %s } } }")
        for block in blocks:
            self.ways_out(block % "return" + "\nexit(0)", True, ("fn", "test"))
            self.ways_out("while true { " + block % "break" + "; println(2) }" if block[0] not in "{a" else "while true { " + block % "break" + " }", True)
            self.ways_out("while true { " + block % "continue" + ("; println(2) }" if block[0] not in "{a" else " }"), False)
        for loop in ("while few() { %s }", "while let v = opt() { println(v); %s }", "while own v = word() { println(v); %s }", "for i in 0..x { println(i); %s }", "for v in xs { println(v); %s }"):
            self.ways_out(loop % "return" + "\nexit(0)", True, ("fn", "test"))
            self.ways_out(loop % "break", True)
            self.ways_out("while true { " + loop % "break" + " }", False)
            self.ways_out("while true { " + loop % "continue" + " }", False)

    def test_a_leaving_statement_stands_in_no_expression(self):
        # So the values of a statement have no way out.
        for code in ("println(opt() else return)", "x = 1 + (opt() else return)", "if (opt() else return) > 0 {}", "for i in 0..(opt() else return) {}", "return opt() else return", "defer println(opt() else return)", "v := opt() else return"):
            with self.subTest(code=code):
                self.check(self.TWICE + "fn go() {\n" + self.PLACES + code + "\n}\n", "else return ends a let, var or assignment and stays on its line")
        self.check(self.TWICE + "fn go() {\n" + self.PLACES + "x = match x { 1 => return, _ => 2 }\n}\n", "every arm is a value. To return from an arm")
        self.check(self.TWICE + "fn go() {\n" + self.PLACES + "x = if few() { return } else { 1 }\n}\n", "a branch of an if that gives a value is one value")

    def test_a_change_counts_wherever_the_call_stands(self):
        pre = "fn two(a int, b int) -> int => a + b\nfn f() -> int {\nvar xs List[int] = List.new()\nxs.push(1)\nxs.push(2)\nvar ys = [0, 0]\nlet v = xs[..]\n"
        end = "\nreturn 0 }\nprintln(f())"
        stale = "'v' refers to 'xs', which List.remove changed on line 8. A view lasts until its collection changes, so take it again after that"
        self.rejects(pre, [
            ("println(xs.remove(0))\nprintln(v[0])" + end, stale, 2),
            ("println(two(1, xs.remove(0)) + 1)\nprintln(v[0])" + end, stale, 2),
            ("if xs.remove(0) == 5 { println(1) }\nprintln(v[0])" + end, stale, 2),
            ("ys[xs.remove(0) - 1] = 1\nprintln(v[0])" + end, stale, 2),
            ("ys[0] = xs.remove(0)\nprintln(v[0])" + end, stale, 2),
            ("match xs.remove(0) { 1 => println(1), _ => println(2) }\nprintln(v[0])" + end, stale, 2),
            # Also what the same line evaluates later.
            ("println(xs.remove(0), v[0])" + end, stale, 1),
            ("println(two(xs.remove(0), v[0]))" + end, stale, 1),
            ("return xs.remove(0) + v[0] }\nprintln(f())", stale, 1),
            ("for x in xs {\nprintln(x, xs.remove(0)) }" + end, "List.remove changes 'xs' while this loop reads it", 2),
        ])
        self.accepts(pre, [
            "println(v[0], xs.remove(0))" + end,
            "println(two(v[0], xs.remove(0)))" + end,
            "xs[0] = xs.remove(0)" + end,
        ])

    def test_an_argument_does_not_see_what_a_later_one_changes(self):
        pre = """import "std/heap"
fn show(h Heap[int], n int) { println(len(h), n) }
fn two(h Heap[int], n int) -> bool => len(h) > n
fn intern(ids *Map[str, int], name str) -> str { ids.set(name, 1); return name }
fn size(ids *Map[str, int]) -> str => concat(len(ids))
var m Map[str, int] = Map.new()
m.set("a", 1)
m.set("b", 2)
var xs List[int] = List.new()
xs.push(1)
xs.push(2)
var h Heap[int] = Heap.new()
h.push(1)
"""
        taken = "a later part of the same expression changes this "
        self.rejects(pre, [
            ("println(xs, xs.remove(0))", taken + "List after it was taken, in List.remove. Write let value = xs.remove(0) on the line before, and use value there", 1),
            ("if argc() > 9 { println(xs, xs.remove(0)) }", taken + "List after it was taken, in List.remove, so this is a mistake whenever it runs. Make that change in a statement of its own before this one", 1),
            ("while concat(xs, xs.remove(0)) == \"\" { println(1) }", taken + "List after it was taken, in List.remove. A line before the loop would run only once, so write while true, "
             "make that change in the first line of the loop, and test the condition after it", 1),
            ("println(argc() > 9 and concat(xs, xs.remove(0)) == \"\")", taken + "List after it was taken, in List.remove, so this is a mistake whenever it runs. A run may skip that part, "
             "so do not move it before this statement. Write an if around what needs it, and make that change in a line of its own there", 1),
        ])
        # These may find nothing to take out, and then nothing is wrong.
        may = "a later part of the same expression may change this "
        skips = "A run may skip that part, so do not move it before this statement. Write an if around what needs it, and make that change in a line of its own there"
        for code, message in (
            ('println(m, " ", m.remove("a") else 0)', may + 'Map after it was taken, in m.remove("a"). Write let value = m.remove("a") else 0 on the line before, and use value there'),
            ('println(m, " ", m.remove("zzz") else 0)', may + 'Map after it was taken, in m.remove("zzz"). Write let value = m.remove("zzz") else 0 on the line before, and use value there'),
            ("show(h, h.pop() else 0)", may + "Heap after it was taken, in h.pop(). Write let n = h.pop() else 0 on the line before, and use n there"),
            ("while two(h, h.pop() else 0) { println(1) }", may + "Heap after it was taken, in h.pop(). A line before the loop would run only once, so write while true, "
             "make that change in the first line of the loop, and test the condition after it"),
            ('println(m, if m.remove("a") != none { 1 } else { 0 })', may + 'Map after it was taken, in m.remove("a"). Write let value = if m.remove("a") != none { 1 } else { 0 } on the line before, and use value there'),
            ("defer show(h, h.pop() else 0)", may + "Heap after it was taken, in h.pop(). Both run at the end of the block, so write a function that makes that change in its first line, and defer a call of it"),
            ("println(argc() > 0 and two(h, h.pop() else 0))", may + "Heap after it was taken, in h.pop(). " + skips),
            ("if argc() > 9 { println(1) } else if two(h, h.pop() else 0) { println(2) }", may + "Heap after it was taken, in h.pop(). " + skips),
            ("println(xs.pop() else two(h, h.pop() else 0) as int)", may + "Heap after it was taken, in h.pop(). " + skips),
            ("println(match len(xs) { 9 => two(h, h.pop() else 0), _ => false })", may + "Heap after it was taken, in h.pop(). " + skips),
            ("assert(argc() > 0, concat(h, h.pop() else 0))", may + "Heap after it was taken, in h.pop(). " + skips),
        ):
            with self.subTest(code=code):
                self.source.write_text(pre + code + "\n")
                found = json.loads(self.invoke("check", "--json", "main.pylos").stdout)["warnings"]
                self.assertEqual([(w["code"], w["message"]) for w in found], [("stale-argument", message)])
        self.source.write_text(pre + 'println(m, " ", m.remove("zzz") else 0)\nh.pop()\nshow(h, h.pop() else 5)\n')
        self.assertEqual(self.invoke("run", "main.pylos").stdout, b'{"a": 1, "b": 2} 0\n05\n')
        self.accepts(pre, [
            "while true {\nlet n = h.pop() else 0\nif not two(h, n) { break }\nprintln(1) }",
            'let value = m.remove("a") else 0\nprintln(m, " ", value)',
            'println(m.remove("a") else 0, m)',
            "println(len(m), m.remove(\"a\") else 0)",
            "println(&xs == null, xs.remove(0))",
        ])
        for code, name in (("println(m.get(intern(&m, \"c\")) else 0)", "key"), ('println(m, intern(&m, "c"))', "value")):
            with self.subTest(code=code):
                self.source.write_text(pre + code + "\n")
                found = json.loads(self.invoke("check", "--json", "main.pylos").stdout)["warnings"]
                self.assertEqual([(w["code"], w["line"]) for w in found], [("stale-argument", 14)])
                self.assertEqual("a later part of the same expression may change this Map after it was taken, in intern(&m, \"c\"). "
                                 f"Write let {name} = intern(&m, \"c\") on the line before, and use {name} there", found[0]["message"])
                # A checked run stops there in the same words.
                run = self.invoke("run", "main.pylos", status=1).stderr.decode()
                self.assertIn("a later part of the same expression changed this Map after it was taken", run)
                self.assertIn(f"Write let {name} = intern(&m, \"c\") on the line before, and use {name} there", run)
        for code in ("println(m, size(&m))", 'let key = intern(&m, "c")\nprintln(m.get(key) else 0)'):
            with self.subTest(code=code):
                self.source.write_text(pre + code + "\n")
                self.assertEqual(json.loads(self.invoke("check", "--json", "main.pylos").stdout)["warnings"], [])

    def test_check_warns_of_a_collection_in_any_place_that_a_later_argument_may_change(self):
        """Through a pointer, in a field, wrapped, and by a method of the library."""
        pre = """import "std/heap"
struct Table { ids Map[str, int], xs List[int], other Map[str, int], text Builder }
fn Table.intern(t *Table, name str) -> str { return intern(&t.ids, name) }
fn Table.twice(t *Table, name str) -> str { return t.intern(name) }
fn Table.note(t *Table, name str) -> str { t.other.set(name, 1); t.xs.push(1); return name }
fn Table.start(t *Table, all *List[Map[str, int]]) -> str { all.push(t.ids); t.ids = Map.new(); t.ids.set("s", 1); return "s" }
fn intern(ids *Map[str, int], name str) -> str { if not ids.has(name) { ids.set(name, len(*ids)) }; return name }
fn known(ids *Map[str, int], name str) -> str { if ids.has(name) { return name }; return "" }
fn count(ids *Map[str, int], name str) -> str { *ids.at(name) += 1; return name }
fn room(xs *List[int]) -> int { xs.reserve(9); return 1 }
fn same(ids Map[str, int]) -> Map[str, int] => ids
fn copy(ids Map[str, int]) -> Map[str, int] { var m Map[str, int] = Map.new(); for k, v in ids { m.set(k, v) }; return m }
fn look(ids Map[str, int], name str) -> int => ids.get(name) else -1
fn size(xs List[int], n int) -> int => len(xs) + n
fn show(b Builder, s str) { println(len(b), s) }
fn f(t *Table, ids *Map[str, int], all *List[Map[str, int]]) {
var u = Table { .. }
let p = &u.ids
var m Map[str, int] = Map.new()
let q = &m
"""
        for value, later, name in (
            ('ids.get(@) else 0', 'intern(ids, "a")', "key"), ('look(*ids, @)', 'count(ids, "a")', "name"), ('t.ids.get(@) else 0', 'intern(&t.ids, "a")', "key"), ('t.ids.get(@) else 0', 't.intern("a")', "key"),
            ('u.ids.get(@) else 0', 'u.twice("a")', "key"), ('u.ids.has(@)', 'intern(&u.ids, "a")', "key"), ('look(m, @)', 'intern(q, "a")', "name"), ('look(*q, @)', 'intern(&m, "a")', "name"),
            ('look(same(t.ids), @)', 't.intern("a")', "name"), ('look(if len(m) > 0 { m } else { u.ids }, @)', 'u.intern("a")', "name"), ('look(match len(m) { 0 => *ids, _ => m }, @)', 'intern(ids, "a")', "name"),
            ('size(t.xs, @)', 't.xs.pop() else 0', "n"), ('size(u.xs, @)', 'room(&u.xs)', "n"), ('concat(u.xs, @)', 'u.xs.pop() else 0', "value"), ('concat(m, @)', '*m.at("a")', "value"),
            ('concat(t.ids, @)', 't.ids.remove("a") else 0', "value"),
        ):
            with self.subTest(value=value, later=later):
                self.source.write_text(pre + "println(" + value.replace("@", later) + ")\n}\n")
                found = json.loads(self.invoke("check", "--json", "main.pylos").stdout)["warnings"]
                self.assertEqual([(w["code"], w["line"]) for w in found], [("stale-argument", 21)])
                call = re.sub(r" else 0$|^\*", "", later)
                # What calls something before the change could show that it runs earlier.
                advice = f"Write let {name} = {later} on the line before, and use {name} there"
                if "same(" in value or "len(" in value:
                    advice = "An earlier part of this statement has an effect or reads what may change, so give each part a line of its own before it, in the order meant"
                self.assertRegex(found[0]["message"], rf"^a later part of the same expression may change this (Map|List) after it was taken, in {re.escape(call)}\. {re.escape(advice)}$")
                self.source.write_text(pre + f"let {name} = {later}\nprintln(" + value.replace("@", name) + ")\n}\n")
                self.assertEqual(json.loads(self.invoke("check", "--json", "main.pylos").stdout)["warnings"], [])
        self.source.write_text(pre + "show(t.text, t.text.take())\n}\n")
        self.assertIn(b"may change this Builder after it was taken, in t.text.take(). Write let s = t.text.take() on the line before", self.invoke("check", "main.pylos").stderr)
        quiet = ['look(t.ids, known(&t.ids, "a"))', 'look(t.ids, t.note("a"))', 'look(u.ids, t.intern("a"))', 'look(*ids, intern(&t.ids, "a"))', 'look(copy(m), intern(&m, "a"))', 'look(t.ids, t.start(all))',
                 't.ids.get(count(&t.other, "a")) else 0', 'size(t.xs, len(t.xs))', 'size(u.xs, t.xs.pop() else 0)', 'look(m, concat(ids.remove("a") else 0))', 'size(u.xs, u.xs.last() else 0)']
        self.source.write_text(pre + "".join(f"println({line})\n" for line in quiet) + "}\n")
        self.assertEqual(json.loads(self.invoke("check", "--json", "main.pylos").stdout)["warnings"], [])
        # How far apart the two arguments are does not matter.
        self.source.write_text(pre + "println(m, " + "1, " * 200 + 'intern(&m, "a"))\n}\n')
        self.assertIn(b"may change this Map", self.invoke("check", "main.pylos").stderr)

    def test_advice_about_a_later_argument_fits_where_it_stands(self):
        """The name is free in the whole function, there is a line before, and nothing sees that the call runs earlier."""
        pre = """enum Mode { Fast, Slow }
struct Point { x int, mode Mode }
const limit = 4
fn add(xs *List[int]) -> int { xs.push(1); return 1 }
fn both(xs *List[int], n *int) -> int { xs.push(1); *n += 1; return *n }
fn size(xs List[int], n int) -> int => len(xs) + n
fn show(a int, xs List[int], n int) -> int => a + len(xs) + n
fn slow(mode Mode, xs List[int], n int) { println(mode == Mode.Slow, len(xs), n) }
fn items(xs List[int], all []int) { println(len(xs), all) }
fn hidden(xs *List[int]) -> int { let n = len(*xs); { var xs List[int] = List.new(); xs.push(n); xs.free() }; return n }
fn looped(xs *List[int]) -> int { var ys List[int] = List.new(); for xs in [&ys] { xs.push(1) }; ys.free(); return len(*xs) }
fn other(xs *List[int], ys *List[int]) -> int { xs.push(1); *ys = List.new(); return 1 }
fn after(xs *List[int]) -> int { { var xs List[int] = List.new(); xs.push(1); xs.free() }; xs.push(1); return 1 }
"""
        start = "var xs List[int] = List.new()\nvar t = 1\nvar p = Point { x: 1, mode: Mode.Slow }\nlet k = [1, 2]\n"
        before = "Write let {0} = {1} on the line before, and use {0} there"
        order = "An earlier part of this statement has an effect or reads what may change, so give each part a line of its own before it, in the order meant"
        plain = "Make that change in a statement of its own before this one"
        for code, advice in (
            ("t = size(xs, add(&xs))", [before.format("n", "add(&xs)")]),
            ("let n = size(xs, add(&xs))\nprintln(n)", [before.format("result", "add(&xs)")]),
            ("t = size(xs, add(&xs))\nlet n = 2\nprintln(n)", [before.format("result", "add(&xs)")]),
            ("for n in 0..2 { println(n) }\nt = size(xs, add(&xs))", [before.format("result", "add(&xs)")]),
            ("t = size(xs, size(xs, add(&xs)))", [before.format("n", "size(xs, add(&xs))"), before.format("result", "add(&xs)")]),
            ("t = size(xs, add(&xs))\nt = size(xs, add(&xs))\nt = size(xs, add(&xs))", [before.format(name, "add(&xs)") for name in ("n", "result", "result2")]),
            ("t = size(\nxs, add(&xs))", ["Write let n = add(&xs) above line 18, and use n there"]),
            # Nothing before it can change.
            ("t = show(limit + 1, xs, add(&xs))", [before.format("n", "add(&xs)")]),
            ("t += show(p.x * -2 + k[1], xs, add(&xs))", [before.format("n", "add(&xs)")]),
            ("p.x = show(t, xs, add(&xs))", [before.format("n", "add(&xs)")]),
            ("slow(Mode.Slow, xs, add(&xs))", [before.format("n", "add(&xs)")]),
            ("println(xs, -t, \"a\", add(&xs))", [before.format("value", "add(&xs)")]),
            # Something may.
            ("t = show(size(xs, 1), xs, add(&xs))", [order]),
            ("t = show(t, xs, both(&xs, &t))", [order]),
            ("t += show(1, xs, both(&xs, &t))", [order]),
            ("t = show(p.x, xs, both(&xs, &p.x))", [order]),
            ("println(add(&xs), size(xs, add(&xs)))", [order]),
            ("var ys List[int] = List.new()\nprintln(ys, xs, other(&xs, &ys))", [order]),
            ("let q = &p\nt = show(q.x, xs, add(&xs))", [order]),
            ("while show(add(&xs), xs, add(&xs)) < 0 { break }", ["A line before the loop would run only once, so write while true, give each part of the condition a line of its own at the start of the loop, in the order meant, and test the condition after them"]),
            ("defer println(add(&xs), xs, add(&xs))", ["Both run at the end of the block, so write a function that gives each part a line of its own, in the order meant, and defer a call of it"]),
            # There is no line before.
            ("match t {\n1 => println(xs, add(&xs))\n_ => {}\n}", ["Put { } around this arm. " + plain]),
            ("match t {\n1 => println(add(&xs), xs, add(&xs))\n_ => {}\n}", ["Put { } around this arm. " + order]),
            ("match t {\n1 => {\nprintln(xs, add(&xs))\n}\n_ => {}\n}", [before.format("value", "add(&xs)")]),
            ("if t == 1 { println(xs, add(&xs)) }", [plain]),
            ("println(1); println(xs, add(&xs))", [plain]),
            ("println(xs, add(&xs) + add(&xs) + add(&xs) + add(&xs) + add(&xs) + add(&xs) + add(&xs))", [plain]),
            ("items(xs, [add(&xs)])", [plain]),
            ("println(xs, add(&xs), t, add(&xs))", [plain]),
            ("println(xs, max(add(&xs),\n1))", [plain]),
            # Another variable of that name is changed.
            ("t = size(xs, hidden(&xs))", []),
            ("t = size(xs, looped(&xs))", []),
            ("t = size(xs, after(&xs))", [before.format("n", "after(&xs)")]),
        ):
            with self.subTest(code=code):
                self.source.write_text(pre + start + code + "\n")
                found = json.loads(self.invoke("check", "--json", "main.pylos").stdout)
                self.assertEqual([], found["diagnostics"])
                self.assertEqual([w["code"] for w in found["warnings"]], ["stale-argument"] * len(advice))
                for item, words in zip(found["warnings"], advice):
                    self.assertRegex(item["message"], r"^a later part of the same expression may change this List after it was taken, in \w+\(&xs.*?\)\. " + re.escape(words) + "$")
        self.source.write_text(pre + "fn total(xs *List[int]) -> int => size(*xs, add(xs))\nvar xs List[int] = List.new()\nprintln(total(&xs))\nxs.free()\n")
        self.assertIn(b"in add(xs). Write this function with { } and return in the place of =>. Make that change in a statement of its own before this one", self.invoke("check", "main.pylos").stderr)

    def test_a_collection_that_a_call_took_stays_as_it_was(self):
        """A later argument may give the variable another one, or fill an empty one that has no storage."""
        for code, output, warned in (
            ("""fn rotate(open *List[int], done *List[List[int]]) -> int {
    done.push(*open)
    *open = List.new()
    return len(*done)
}
fn report(batch List[int], closed int) { println(len(batch), " items, batch ", closed) }
var open = List.from([1, 2])
var done List[List[int]] = List.new()
report(open, rotate(&open, &done))
for i in 0..len(done) { done[i].free() }
done.free()
open.free()
""", b"2 items, batch 1\n", 0),
            ("""fn rotate(open *Map[str, int], done *List[Map[str, int]]) -> int {
    done.push(*open)
    *open = Map.new()
    return len(*done)
}
fn report(batch Map[str, int], closed int) { println(batch, " ", closed) }
var open Map[str, int] = Map.new()
open.set("a", 1)
var done List[Map[str, int]] = List.new()
report(open, rotate(&open, &done))
for i in 0..len(done) { done[i].free() }
done.free()
open.free()
""", b'{"a": 1} 1\n', 0),
            ("""fn intern(ids *Map[str, int], name str) -> str { ids.set(name, 7); return name }
var ids Map[str, int] = Map.new()
println(ids.get(intern(&ids, "a")))
println(ids)
ids.free()
""", b'none\n{"a": 7}\n', 1),
            ("""import "std/heap"
fn put(h *Heap[int], n int) -> int { h.push(n); return n }
fn size(h Heap[int], n int) -> int => len(h) + n
var h Heap[int] = Heap.new()
println(size(h, put(&h, 5)))
h.free()
""", b"5\n", 1),
            ("""fn put(xs *List[int], n int) -> int { xs.push(n); return n }
fn size(xs List[int], n int) -> int => len(xs) + n
var xs List[int] = List.new()
println(size(xs, put(&xs, 5)), size(xs, put(&xs, 5)))
xs.free()
""", b"56\n", 1),
        ):
            self.source.write_text(code)
            for flags in ((), ("--leaks",), ("--checked",), ("--release",), ("--sanitize",)):
                with self.subTest(code=code, flags=flags):
                    self.assertEqual(self.invoke("run", *flags, "main.pylos").stdout, output)
            found = json.loads(self.invoke("check", "--json", "main.pylos").stdout)["warnings"]
            self.assertEqual({w["code"] for w in found}, {"stale-argument"} if warned else set())

    def test_a_loop_can_clear_the_places_it_goes_over(self):
        pre = "fn f(slots []*int, n int) {\nvar a = 1\nslots[0] = &a\n"
        end = "}\nvar s = [null as *int, null]\nf(s[..], 1)\n"
        self.check(pre + "for i in 0..len(slots) { slots[i] = null }" + end)
        for keep in ("for p in slots { println(p == null) }", "for p in slots { var q = p\nq = null\nprintln(q == null) }"):
            with self.subTest(keep=keep):
                self.check(pre + keep + end, "this stores a reference to 'a', local storage that ends with the function")

    def test_advice_about_borrowed_storage_leads_to_a_program(self):
        for code, message, repaired in (
                ('let x = "ab"\nlet y = x[1..]\nfree(y)', "'x' was never allocated either, so remove this free", 'let x = "ab"\nlet y = x[1..]\nprintln(y)'),
                ('let x = concat("ab")\nlet y = x[1..]\nfree(y)', "Free 'x' instead", 'let x = concat("ab")\nlet y = x[1..]\nprintln(y)\nfree(x)'),
                ("var xs List[int] = List.new()\nxs.push(1)\nlet p = &xs[0]\nfree(p)", "it belongs to 'xs'. Write xs.free()",
                 "var xs List[int] = List.new()\nxs.push(1)\nlet p = &xs[0]\nprintln(*p)\nxs.free()")):
            with self.subTest(code=code):
                self.check(code, message)
                self.source.write_text(repaired + "\n")
                self.invoke("run", "--leaks", "main.pylos")

    def test_one_constant_decides_about_a_path_that_a_run_may_skip(self):
        """Both settings, for mistakes that need a certain path and for one that does not."""
        skipped = {
            'fn f(c bool) { let s = concat("a")\nfree(s)\nif c { println(1) } else if s == "a" { println(2) } }\nf(true)': 3,
            'fn f(n ?int) -> str { let s = concat("a")\nfree(s)\nlet k = n else return s[..]\nreturn concat(k) }\nprintln(f(1))': 3,
            'fn f(n ?int) -> str { let s = concat("a")\ndefer free(s)\nlet k = n else return s\nreturn concat(k) }\nprintln(f(1))': 3,
            "fn g(p *int) { *p = 1 }\nfn f(n ?int) -> thread { var x = 1\nlet k = n else return spawn g(&x)\nprintln(k)\nreturn spawn g(null) }\njoin(f(1))": 3,
            'let s = concat("a")\nfree(s)\nif argc() > 9 { println(s)\nprintln(s) }': 3,
            'let s = concat("a")\nfree(s)\nif argc() > 9 { free(s) }': 3,
            'let s = concat("a")\nlet t = s.trim()\nif argc() > 9 { free(t) }': 3,
        }
        certain = 'let s = concat("a")\nfree(s)\nprintln(s)'
        for code, line in skipped.items():
            with self.subTest(code=code):
                self.assertEqual(self.check(code, "")["line"], line)
        self.check(certain, "'s' was freed on line 2. Move the free after the last use")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            shutil.copytree(ROOT / "compiler", root / "compiler")
            (root / "target/bootstrap").mkdir(parents=True)
            shutil.copy(ROOT / "target/bootstrap/embedded.pylos", root / "target/bootstrap")
            program = root / "compiler/program.pylos"
            text = program.read_text()
            self.assertEqual(text.count("const skipped_path_is_error = true"), 1)
            program.write_text(text.replace("const skipped_path_is_error = true", "const skipped_path_is_error = false"))
            soft = root / "soft"
            subprocess.run([PYLOS, "build", "--debug", program.parent / "main.pylos", "-o", soft], check=True, capture_output=True, timeout=300)
            for code, line in skipped.items():
                with self.subTest(code=code, setting=False):
                    self.source.write_text(code + "\n")
                    run = subprocess.run([soft, "check", "--json", self.source], capture_output=True, timeout=60)
                    found = json.loads(run.stdout)
                    self.assertEqual((run.returncode, found["diagnostics"]), (0, []))
                    self.assertEqual([(w["code"], w["line"]) for w in found["warnings"]], [("skipped-path", line)])
                    for w in found["warnings"]:
                        self.assertLess((w["line"], w["column"]), (w["end_line"], w["end_column"]), w)
                    self.assertEqual(subprocess.run([soft, "check", "--strict", self.source], capture_output=True, timeout=60).returncode, 1)
            self.source.write_text(certain + "\n")
            self.assertEqual(subprocess.run([soft, "check", self.source], capture_output=True, timeout=60).returncode, 1)

    def test_a_long_function_is_checked_in_a_moment(self):
        # Each of the first two took from 6 to 56 seconds when every line looked at all others.
        n = 16000
        head = "var xs List[int] = List.new()\nxs.push(1)\n"
        for code, error in ((head + "for x in xs {\n" + "if x > 9 { xs.push(x) }\n" * n + "}", None),
                            ("fn g(p *int) { *p = 1 }\nfn f(c bool) -> thread {\nvar x = 1\n" + "if c { return spawn g(&x) }\n" * n + "return spawn g(null) }", "the thread refers to 'x'"),
                            (head + "var v = xs[..]\n" + "defer println(v)\n" * n + "xs.push(1)\n" * n + "v = xs[..]", None),
                            ('let s = concat("a")\nfree(s)\n' + "if argc() > 9 { return }\n" * n + "println(s)", "'s' was freed on line 2")):
            with self.subTest(code=code[:120]):
                self.source.write_text(code + "\n")
                # The time of the processor, so that a busy machine does not count.
                began = os.times().children_user
                result = json.loads(self.invoke("check", "--json", "main.pylos", status=int(error is not None)).stdout)
                self.assertLess(os.times().children_user - began, 4)
                self.assertIn(error or "", str(result["diagnostics"]))

    def test_a_pattern_of_a_match_may_not_be_evaluated(self):
        # Every run compares the first pattern, and only some get to the others.
        for arms, line in (("0, xs[0] => println(0)\n_ => println(1)", 5), ("0 => println(0)\nxs[0] => println(1)\n_ => println(2)", 6),
                           ("0, 1 / (n + xs[0]), xs[0] => println(0)\n_ => println(1)", 5)):
            with self.subTest(arms=arms):
                code = "let xs = alloc(int, 1)\nlet n = 0\nfree(xs)\nmatch n {\n" + arms + "\n}\n"
                found = self.check(code, "'xs' was freed on line 3, so this uses freed memory whenever it runs")
                self.assertEqual(found["line"], line)

    def test_arena_blocks_follow_the_same_rules(self):
        """A checked run stops at each of these too: free ends a value also in an arena."""
        make = 'let s = concat("ab")\n'
        self.rejects('import "std/list"\nfn first(s str) -> str => s[..1]\n', [
            ("arena {\n" + make + "free(s)\nprintln(s) }", "'s' was freed on line 5. Move the free after the last use", 4),
            ("arena {\n" + make + "free(s)\nfree(s) }", "'s' was already freed on line 5", 4),
            ("arena {\n" + make + "defer free(s)\nfree(s) }", "the defer on line 5 frees 's' again", 4),
            ("arena {\nvar xs List[int] = List.new()\nxs.push(1)\nlet v = xs[..]\nxs.push(2)\nprintln(v[0]) }", "'v' refers to 'xs', which List.push changed on line 7", 6),
            # What lies outside the block. An arena block always runs.
            (make + "arena { free(s) }\nprintln(s)", "'s' was freed on line 4", 3),
            (make + "arena { defer free(s) }\nprintln(s)", "'s' was freed on line 4", 3),
            (make + "defer free(s)\narena { free(s) }", "the defer on line 4 frees 's' again", 3),
            ("own xs List[int] = List.new()\nxs.push(1)\nlet v = xs[..]\narena { xs.push(2) }\nprintln(v[0])", "'v' refers to 'xs', which List.push changed on line 6", 5),
            ("fn f() -> str {\n" + make + "arena { free(s) }\nreturn s }", "'s' was freed on line 5 before the caller gets it", 4),
            ("fn f() -> str {\n" + make + "defer free(s)\narena { return s } }", "'s' is freed by the defer on line 5 before the caller gets it", 4),
            ("fn f(out **int) {\nvar x = 1\narena { *out = &x } }", "this stores a reference to 'x', local storage that ends with the function", 3),
            # The memory of the arena leaves the block. One message says so.
            ('var s = ""\narena {\ns = concat("ab")\nfree(s) }\nprintln(s)', "cannot keep memory of the arena in s", 3),
            ("fn f() -> str {\narena {\n" + make + "free(s)\nreturn s } }", "cannot return memory of the arena", 5),
            ("fn f() -> str {\narena {\n" + make + "defer free(s)\nreturn s } }", "cannot return memory of the arena", 5),
            ("fn f(out *str) {\narena {\n" + make + "defer free(s)\n*out = s } }", "cannot keep memory of the arena in *out", 5),
        ])
        for code in [
            'arena {\nvar s = concat("ab")\nfree(s)\ns = concat("cd")\nprintln(s) }',
            "var i = 0\n" + make + "while i < 2 {\ni += 1\narena { if i == 2 { free(s); break } }\nprintln(s) }",
            "fn f(s str) {\narena { if len(s) > 1 { free(s); return } }\nprintln(s) }\nf(concat(1, 2))",
            "own xs List[int] = List.new()\narena {\nlet t = concat(1)\nxs.push(len(t))\nfree(t) }\nprintln(xs[0])",
            "own s = concat(1)\narena { println(s) }",
        ]:
            with self.subTest(code=code):
                self.source.write_text('import "std/list"\n' + code + "\n")
                self.check(self.source.read_text())
                self.invoke("run", "--leaks", "main.pylos")

    def test_a_certain_second_free_is_rejected(self):
        pre = """extern fn exit(code i32)
fn stop() { println("bye"); exit(1) }
fn maybe() -> ?int => none
let c = arg(0) == "x"
"""
        make = 'let s = concat("a", 1)\n'
        later = make + "defer free(s)\n"
        self.rejects(pre, [
            (make + "free(s)\nfree(s)", "'s' was already freed on line 6. Memory is freed once, so remove one of the two", 3),
            (make + "let t = s\nfree(s)\nfree(t)", "'t' was already freed as 's' on line 7. Memory is freed once, so remove one of the two", 4),
            (make + "free(s)\ndefer free(s)", "'s' was already freed on line 6", 3),
            (later + "println(s)\nfree(s)", "the defer on line 6 frees 's' again. Remove it or this free", 4),
            (later + "let t = s\nfree(t)", "the defer on line 6 frees 's' again", 4),
            (later + "defer free(s)", "the defer on line 6 already frees 's'. Remove one of the two", 3),
            (later + "if c {\nfree(s) }", "the defer on line 6 frees 's' again", 4),
            ('own s = concat("a", 1)\nvar p = s\nfree(p)', "own frees 's' again at the end of its block. Remove this free", 3),
        ])
        self.accepts(pre, [
            'var s = concat("a")\ndefer free(s)\nfree(s)\ns = concat("b")',
            'var s = concat("a")\ndefer free(s)\nfor i in 0..3 { s = concat(i)\nif c { break }\nfree(s) }',
            'var s = concat("a")\nfor i in 0..3 { free(s)\ns = concat(i) }\nfree(s)',
            make + "if c { free(s) } else { println(s)\nfree(s) }",
            make + 'let t = concat("b")\ndefer free(t)\nfree(s)',
            # The program ends before the deferred call.
            later + 'if c { free(s)\npanic("end") }',
            later + "if c { free(s)\nstop() }",
            later + 'if c { free(s)\ndie("end") }',
            later + 'if c { free(s)\nlet n = maybe() else die("end")\nprintln(n) }',
            later + "if c { free(s)\nexit(1) }",
            later + "while true { if c { free(s)\nsleep(1.0)\nexit(1) } }",
        ])

    def test_a_second_free_of_nothing_is_accepted(self):
        pre = "\nfn give(p *int) -> *int => p\nfn fresh() -> str => \"\"\n"
        # These also run, without a report.
        self.source.write_text("".join("if true {\n" + code + "\n}\n" for code in [
            "let p *int = null\nfree(p)\nfree(p)",
            "var p *int = null\nfree(p)\nlet q = p\nfree(q)\nprintln(p == q)",
            "let p = null as *int\nfree(p)\nfree(p)",
            "let a []int = []\nfree(a)\nfree(a)\nfor x in a { println(x) }",
            'var s = ""\nfree(s)\nfree(s)\nprintln(s, s == "")',
            'var s = ""\nlet t = s.trim()\nfree(s)\nprintln(t)',
            "let p *int = null\ndefer free(p)\nfree(p)",
            "let p *int = null\ndefer free(p)\ndefer free(p)",
        ]).join(['import "std/text"\n', "fn f() -> *int { let p *int = null\ndefer free(p)\nreturn p }\nassert(f() == null)\n"]))
        self.check(self.source.read_text())
        self.assertEqual(self.invoke("run", "--leaks", "main.pylos").stdout, b"true\ntrue\n\n")
        # A value from alloc, a call or a parameter may have memory, and so may a variable
        # that changes.
        self.rejects(pre, [
            ("let a = alloc(int, 0)\nfree(a)\nfree(a)", "'a' was already freed on line 5", 3),
            ("let s = fresh()\nlet t = concat(s)\nfree(t)\nfree(t)", "'t' was already freed on line 6", 4),
            ("fn f(p *int) {\nfree(p)\nfree(p) }", "'p' was already freed on line 5", 3),
            ("let p = give(null)\nfree(p)\nfree(p)", "'p' was already freed on line 5", 3),
            ("var p *int = null\np = data(alloc(int, 1))\nfree(p)\nfree(p)", "'p' was already freed on line 6", 4),
        ])

    def test_local_storage_that_outlives_its_function_is_rejected(self):
        pre = """import "std/list"
import "std/map"
struct Row { p *int, n int }
struct Table { rows List[[]int] }
enum Found { Items(xs []int), Nothing }
fn work(p *int) { *p = 1 }
fn fill(v *[]int) { *v = alloc(int, 1) }
"""
        array = "var a = [1, 2]\n"
        number = "var x = 1\n"
        ends = "this refers to 'a', local storage that ends with the function. Return a copy, or allocate its memory with alloc"
        stored = "this stores a reference to 'a', local storage that ends with the function. Store a copy, or allocate its memory with alloc. If only this function reads it there, clear the place before the return, or keep it in a local variable"
        thread = "the thread refers to 'x', local storage that ends with the function. Allocate what the thread gets with alloc, and free it after the join or at the end of the thread"
        self.rejects(pre, [
            ("fn f() -> []int {\n" + array + "var v = a[..]\nif v[0] > 1 { v = a[..1] }\nreturn v }", ends, 5),
            ("fn f() -> []int {\n" + array + "var v = a[..]\nreturn v[1..] }", ends, 4),
            ("fn f() -> ?[]int {\n" + array + "var v ?[]int = a[..]\nreturn v }", ends, 4),
            ("fn f() -> Row {\n" + number + "return Row { p: &x, n: 1 } }", "this refers to 'x', local storage", 3),
            ("fn f() -> Row {\n" + number + "let r = Row { p: &x, n: 1 }\nreturn r }", "this refers to 'x', local storage", 4),
            ("fn f() -> Found {\n" + array + "return Found.Items(a[..]) }", ends, 3),
            ("fn f() -> *int {\nvar r = Row { p: null, n: 1 }\nvar p = &r.n\nreturn p }", "this refers to 'r', local storage", 4),
            ("fn f(out *[]int) {\n" + array + "*out = a[..] }", stored, 3),
            ("fn f(out *Row) {\n" + number + "out.p = &x\nprintln(x) }", "this stores a reference to 'x'", 3),
            ("fn f(out *Row) {\n" + number + "*out = Row { p: &x, n: 1 } }", "this stores a reference to 'x'", 3),
            ("fn f(rows [][]int) {\n" + array + "rows[0] = a[..] }", stored, 3),
            ("fn f(rows *List[[]int]) {\n" + array + "if len(rows) == 0 { rows.push(a[..]) } }", stored.replace("function.", "function, so this is a mistake whenever it runs.", 1), 3),
            ("fn f(rows *List[[]int]) {\n" + array + "rows.insert(0, a[..]) }", stored, 3),
            ("fn f(t *Table) {\n" + array + "t.rows.push(a[..]) }", stored, 3),
            ("fn f(m *Map[int, []int]) {\n" + array + "m.set(1, a[..]) }", stored, 3),
            # A place that the caller lends as scratch storage still refers to x afterwards.
            ("fn f(slots []*int) -> int {\n" + number + "slots[0] = &x\nreturn *slots[0] }", "clear the place before the return, or keep it in a local variable", 3),
            ("fn f() -> thread {\n" + number + "return spawn work(&x) }", thread, 3),
            ("fn f() -> thread {\n" + number + "let t = spawn work(&x)\nprintln(1)\nreturn t }", thread, 5),
        ])
        self.accepts(pre, [
            # The variable may refer to something else by then.
            "fn f() -> []int { " + array + "var v = a[..]\nprintln(v[0])\nv = alloc(int, 1)\nreturn v }",
            "fn f(c bool) -> []int { " + array + "var v = a[..]\nif c { v = alloc(int, 1) }\nreturn v }",
            "fn f() -> []int { " + array + "var v = a[..]\nfill(&v)\nreturn v }",
            "fn f() -> []int { " + array + "var v = alloc(int, 1)\nfor i in 0..3 { if i == 1 { return v }\nv = alloc(int, 1) }\nprintln(a[0])\nreturn v }",
            "fn f(p *int) -> Row { " + number + "var r = Row { p: &x, n: 1 }\nr.p = p\nreturn r }",
            # A parameter and an allocation outlive the function. A copy does too.
            "fn f(p *int) -> Row { return Row { p: p, n: 1 } }",
            "fn f() -> Found { return Found.Items(alloc(int, 2)) }",
            "fn f() -> [2]int { " + array + "let v = a[..]\nv[0] = 2\nreturn a }",
            # The store may be undone before the function returns.
            "fn f(slots []*int) -> int { " + number + "slots[0] = &x\nlet n = *slots[0]\nslots[0] = null\nreturn n }",
            "fn f() -> int { " + number + "var slots [2]*int = [null; 2]\nslots[0] = &x\nreturn *slots[0] }",
            "fn f(out *[]int) { " + array + "let old = *out\n*out = a[..]\nprintln(len(*out))\n*out = old }",
            "fn f(rows *List[[]int]) { " + array + "defer rows.clear()\nrows.push(a[..]) }",
            "fn f(rows *List[[]int]) { " + array + "rows.push(a[..])\nprintln(rows[0][0])\nrows.pop() }",
            "fn f(out *[]int) { " + array + "*out = a[..]\ndie(1) }",
            "fn f() { " + array + "var rows List[[]int] = List.new()\nrows.push(a[..]) }",
            "fn walk(up *Row, d int) -> int { var me = Row { p: &up.n, n: d }\nif d > 3 { return me.n }\nreturn walk(&me, d + 1) }",
            # The thread may be done.
            "fn f() -> thread { " + number + "let t = spawn work(&x)\njoin(t)\nreturn t }",
            "fn f() -> thread { var x = 0\nlet t = spawn work(&x)\nwhile x == 0 { sleep(0.1) }\nreturn t }",
            "fn f(p *int) -> thread { return spawn work(p) }",
        ])

    def test_a_stale_view_of_a_collection_is_rejected(self):
        pre = """import "std/list"
import "std/map"
import "std/text"
struct Two { xs List[int], ys List[int] }
fn renew(xs *List[int]) { *xs = List.new() }
fn make() -> List[int] { var xs List[int] = List.new(); xs.reserve(9); return xs }
let empty = ""
let c = argc() > 9
var xs List[int] = List.new(); xs.push(1)
var b = Builder.new(); b.add("a")
var m Map[str, int] = Map.new()
"""
        again = "A view lasts until its collection changes, so take it again after that"
        self.rejects(pre, [
            ("let v = xs[..]\nxs.push(2)\nprintln(v[0])", "'v' refers to 'xs', which List.push changed on line 13. " + again, 3),
            ("let v = xs.view()\nxs.push(2)\nfor x in v { println(x) }", "'v' refers to 'xs', which List.push changed", 3),
            ("let p = &xs[0]\nxs.push(2)\nif c {\n*p = 1 }", "'p' refers to 'xs', which List.push changed", 4),
            ("let v = xs[..]\nlet w = v[..1]\nxs.push(2)\nprintln(w[0])", "'w' refers to 'xs', which List.push changed", 4),
            ("let p = &xs[0]\nlet _ = xs.remove(0)\nprintln(*p)", "'p' refers to 'xs', which List.remove changed", 3),
            ("xs.reserve(9)\nlet p = &xs[0]\nxs.insert(0, 1)\nprintln(*p)", "'p' refers to 'xs', which List.insert changed", 4),
            ("let v = xs[..]\nxs.free()\nprintln(v[0])", "'v' refers to 'xs', which was freed on line 13. Move the free after the last use", 3),
            ("fn f(ys *List[int]) {\nlet p = &ys[0]\nys.remove(0)\nprintln(*p) }", "'p' refers to 'ys', which List.remove changed", 4),
            ('let v = b.view()\nb.add("b")\nprintln(v)', "'v' refers to 'b', which Builder.add changed", 3),
            ("let v = b.view().trim()\nb.add_byte('b')\nprintln(v)", "'v' refers to 'b', which Builder.add_byte changed", 3),
            ('let p = m.at("a")\nm.remove("a")\nprintln(*p)', "'p' refers to 'm', which Map.remove changed", 3),
            ('let p = m.at("a")\nm.clear()\nprintln(*p)', "'p' refers to 'm', which Map.clear changed", 3),
            ("for x in xs {\nxs.push(x) }", "List.push changes 'xs' while this loop reads it, and a loop needs its collection unchanged, so this is a mistake whenever it runs. Change it after the loop, or leave the loop right after the change", 2),
            ("for x in xs {\nlet y = xs.remove(0)\nprintln(x, y) }", "List.remove changes 'xs' while this loop reads it", 2),
            ("var done = false\nfor x in xs { if done { break }\nxs.push(x)\ndone = true }", "List.push changes 'xs' while", 3),
            ("for e in m {\nm.clear() }", "Map.clear changes 'm' while this loop reads it", 2),
        ])
        # These also run, without a report.
        self.script(pre + "".join("if true {\n" + code + "\n}\n" for code in [
            "let v = xs[..]\nassert(v[0] == 1)\nxs.push(2)",
            "var v = xs[..]\nxs.push(2)\nv = xs[..]\nassert(v[0] == 1)",
            "let v = xs[..]\nif c { xs.push(2) }\nassert(v[0] == 1)",
            "let v = xs[..]\nvar ys List[int] = List.new()\nys.push(2)\nassert(v[0] == 1)",
            "let v = xs[..]\nxs.push(2)\nassert(len(v) > 0)",
            # Storage from reserve stays where it is.
            "var ys = make()\nys.push(1)\nlet p = &ys[0]\nys.push(2)\nassert(*p == 1)",
            "var ys List[int] = List.new()\nys.reserve(9)\nys.push(1)\nlet p = &ys[0]\nys.push(2)\nassert(*p == 1)",
            "var ys List[int] = List.new()\nys.reserve(9)\nys.push(1)\nfor y in ys { ys.push(y) }",
            # The variable holds another collection by then.
            "var ys List[int] = List.new()\nys.push(1)\nlet v = ys[..]\nys = List.new()\nys.push(2)\nassert(v[0] == 1)",
            "var ys List[int] = List.new()\nys.push(1)\nlet v = ys[..]\nrenew(&ys)\nys.push(2)\nassert(v[0] == 1)",
            "var ys List[int] = List.new()\nys.push(1)\nlet p = &ys\nlet v = p[..]\nys = List.new()\np.insert(0, 2)\nassert(v[0] == 1)",
            'let v = b.view()\nlet s = b.take()\nb.add("x")\nassert(len(v) + len(s) > 0 and v == s)',
            # Nothing was added, or another key was removed.
            'let v = b.view()\nb.add("", empty)\nassert(v[0] == \'x\')',
            'let p = m.at("a")\nm.set("a", 1)\nm.remove("b")\nm.remove(empty)\nassert(*p == 1)',
            "var t = Two { xs: List.new(), ys: List.new() }\nt.xs.push(1)\nlet v = t.xs[..]\nt.ys.push(1)\nassert(v[0] == 1)",
            # These loops end, or change something else.
            "for x in xs { xs.push(x)\nbreak }",
            "for x in xs { xs.push(x)\nif x == 1 { break } }",
            "for x in xs { if x == 7 { xs.push(x) } }",
            "for i in 0..len(xs) { xs.push(xs[i]) }",
            "for e in m { m.remove(e.key) }",
        ]) + "println(len(xs))\n", b"12\n")

    def test_a_library_call_may_exchange_a_collection_behind_a_pointer(self):
        pre = """import "std/list"
import "std/map"
import "std/sort"
fn two(n int) -> List[int] { var xs List[int] = List.new(); xs.push(n); xs.push(n + 1); return xs }
struct Row { xs List[int], n int }
fn before(a Row, b Row) -> bool => a.n < b.n
fn renew(xs *List[int]) { *xs = two(5) }
let c = argc() > 9
"""
        rows = "var rows List[List[int]] = List.new()\nrows.push(two(1))\nrows.push(two(3))\nlet p = &rows[0]\nlet v = p[..]\n"
        shelf = 'var m Map[str, List[int]] = Map.new()\nm.set("a", two(1))\nlet p = m.at("a")\nlet v = p[..]\n'
        # These run, without a report. Each call puts another list where p leads.
        self.script(pre + "".join("if true {\n" + code + "\nassert(v[0] == 1 and v[1] == 2)\n}\n" for code in [
            rows + "reverse(rows[..])\np.remove(0)",
            rows + "rows.insert(0, two(5))\nlet q = &rows[0]\nassert(q[0] == 5)",
            rows + "fill(rows[..], rows[1])\np.remove(0)",
            shelf + 'm.set("a", two(3))\np.remove(0)',
            shelf + 'let _ = m.remove("a")\n*m.at("b") = two(3)',
            "var rs = [Row { xs: two(1), n: 2 }, Row { xs: two(3), n: 1 }]\nlet p = &rs[0].xs\nlet v = p[..]\nsort_by(rs[..], before)\np.remove(0)",
            "var rs = [Row { xs: two(1), n: 2 }, Row { xs: two(3), n: 1 }]\nlet p = &rs[0].xs\nlet v = p[..]\nreverse(rs[..])\np.remove(0)",
            "var ps = [two(1)]\nlet p = &ps[0]\nlet v = p[..]\nlet t = spawn renew(&ps[0])\njoin(t)\np.remove(0)",
        ]) + """fn give(rows List[List[int]]) -> []int {
    let p = &rows[0]
    defer p.free()
    defer reverse(rows[..])
    return p[..]
}
var rows List[List[int]] = List.new()
rows.push(two(1))
rows.push(two(3))
println(give(rows)[1])
""", b"2\n")
        # A call that is given no collection inside another cannot do that.
        self.rejects(pre, [
            ("fn f(p *List[int], q *List[int]) {\nlet v = p[..]\nq.push(1)\nsort(q[..])\np.remove(0)\nprintln(v[0]) }", "'v' refers to 'p', which List.remove changed", 6),
            ("fn f(p *List[int], m *Map[str, int]) {\nlet v = p[..]\nm.set(\"a\", 1)\np.remove(0)\nprintln(v[0]) }", "'v' refers to 'p', which List.remove changed", 5),
        ])

    def test_a_free_of_borrowed_memory_is_rejected(self):
        pre = """import "std/list"
import "std/map"
import "std/text"
fn fixed_text() -> str => "abc"
fn renew(s *str) { *s = concat("z") }
let i = argc()
let s = concat(" abc")
var xs List[int] = List.new(); xs.push(1)
"""
        part = "cannot free borrowed storage, it is a view of 's', and free takes only a whole allocation. Free 's' instead"
        local = "cannot free borrowed storage, it is in the variable 'x', which needs no free"
        fixed = "cannot free borrowed storage, 'e' was never allocated. Remove this free"
        self.rejects(pre, [
            ("free(s.trim())", part, 1),
            ("let t = s.trim()\nfree(t)", part, 2),
            ("var t = s.trim()\nfree(t)", part, 2),
            ("defer free(s.trim())", part, 1),
            ("var t = s[1..]\nfree(t)", part, 2),
            ("own t = s.trim()", "own frees a value at the end of its block, and this one is borrowed", 1),
            ("let v = xs.view()\nfree(v)", "cannot free borrowed storage, it belongs to 'xs'. Write xs.free()", 2),
            ("free(&xs[0])", "cannot free borrowed storage, it belongs to 'xs'. Write xs.free()", 1),
            ("var b = Builder.new()\nvar v = b.view()\nfree(v)", "it belongs to 'b'. Write b.free()", 3),
            ("var m Map[int, int] = Map.new()\nfree(m.at(1))", "it belongs to 'm'. Write m.free()", 2),
            ("let a = alloc(int, 4)\nlet p = &a[2]\nfree(p)", "it is a view of 'a', and free takes only a whole allocation. Free 'a' instead", 3),
            ("var x = 1\nvar p = &x\nfree(p)", local, 3),
            ("var x = [1, 2]\nvar v = x[..]\nfree(v)", local, 3),
            ('var e = "text"\nfree(e)', fixed, 2),
            ("var e = arg(0)\nfree(e)", fixed, 2),
            ("var e = fixed_text()\nfree(e)", fixed, 2),
        ])
        # These also run, without a report.
        self.script(pre + "".join("if true {\n" + code + "\n}\n" for code in [
            # A slice from the start is the allocation, and an index may be 0.
            "var t = concat(s)[..2]\nfree(t)",
            "let a = alloc(int, 4)\nvar v = a[..2]\nfree(v)",
            "let a = alloc(int, 4)\nvar v = a[i..]\nfree(v)",
            "let a = alloc(int, 4)\nlet p = &a[0]\nfree(p)",
            "let a = alloc(int, 4)\nlet p = &a[i]\nfree(p)",
            # The variable has another value by then.
            "var t = s.trim()\nassert(len(t) == 3)\nt = concat(t)\nfree(t)",
            'var e = "text"\nif len(s) == 4 { e = concat(e) }\nif len(s) == 4 { free(e) }',
            'var e = "text"\nrenew(&e)\nfree(e)',
            # The list gives its storage away.
            "var ys List[int] = List.new()\nys.push(1)\nvar v = ys[..]\nys = List.new()\nfree(v)",
            "let rows = alloc([]int, 2)\nrows[1] = alloc(int, 2)\nfree(rows[1])\nfree(rows)",
        ]) + "println(s)\n", b" abc\n")

    def test_the_advice_of_a_memory_report_works(self):
        """Each program with a mistake, what its report says to do, and the program that does so."""
        pre = """import "std/list"
import "std/map"
import "std/text"
struct Row { p *int, n int }
fn show(s str) { println(s) }
fn last(s str) { println(s); free(s) }
fn work(p *int) { *p += 1 }
fn finish(p *int) { *p += 1; free(p) }
"""
        make = 'let s = concat("abc")\n'
        one = "var xs List[int] = List.new()\nxs.push(1)\n"
        entry = "var m Map[str, int] = Map.new()\ndefer m.free()\n"
        local = "var x = 1\n"
        cell = "let x = data(alloc(int, 1))\n"
        steps = [
            ("fn f() -> str {\n" + make + "defer free(s)\nreturn s }\nprintln(f())", "remove that defer and let the caller free s",
             "fn f() -> str {\n" + make + "return s }\nlet r = f()\nprintln(r)\nfree(r)"),
            ("fn f() -> str {\n" + make + "defer free(s)\nreturn s[1..] }\nprintln(f())", "caller gets it. Return a copy, as in concat(s[1..])",
             "fn f() -> str {\n" + make + "defer free(s)\nreturn concat(s[1..]) }\nlet r = f()\nprintln(r)\nfree(r)"),
            ("fn f() -> []int {\n" + one + "defer xs.free()\nreturn xs[..] }\nprintln(f()[0])", "caller gets it. Return a copy, as in clone(xs[..])",
             "fn f() -> []int {\n" + one + "defer xs.free()\nreturn clone(xs[..]) }\nlet r = f()\nprintln(r[0])\nfree(r)"),
            ("fn f() -> *int {\n" + entry + 'return m.at("a") }\nprintln(*f())', 'Return the value and not a pointer to it, as in *m.at("a")',
             "fn f() -> int {\n" + entry + 'return *m.at("a") }\nprintln(f())'),
            ("fn f() -> *int {\n" + one + "defer xs.free()\nreturn &xs[0] }\nprintln(*f())", "Return the value and not a pointer to it, as in xs[0]",
             "fn f() -> int {\n" + one + "defer xs.free()\nreturn xs[0] }\nprintln(f())"),
            ('fn f() -> str {\nown s = concat("abc")\nreturn s[1..] }\nprintln(f())', "which is freed here. Return a copy, as in concat(s[1..])",
             'fn f() -> str {\nown s = concat("abc")\nreturn concat(s[1..]) }\nlet r = f()\nprintln(r)\nfree(r)'),
            ('fn f() -> str {\nown s = concat("abc")\nlet t = s\nreturn t }\nprintln(f())', "Return s itself or a copy, or declare s with let",
             'fn f() -> str {\nlet s = concat("abc")\nlet t = s\nreturn t }\nlet r = f()\nprintln(r)\nfree(r)'),
            (make + "free(s)\nprintln(s)", "Move the free after the last use", make + "println(s)\nfree(s)"),
            ("fn f() -> byte {\n" + make + "free(s)\nreturn s[0] }\nprintln(f() as int)", "Read it before the free",
             "fn f() -> byte {\n" + make + "let c = s[0]\nfree(s)\nreturn c }\nprintln(f() as int)"),
            ("fn f() -> str {\n" + make + "free(s)\nreturn s }\nprintln(f())", "or remove that free and let the caller free s",
             "fn f() -> str {\n" + make + "return s }\nlet r = f()\nprintln(r)\nfree(r)"),
            ("fn f() -> str {\n" + make + "free(s)\nreturn s[1..] }\nprintln(f())", "Copy what it refers to before the free, and return the copy",
             "fn f() -> str {\n" + make + "let t = concat(s[1..])\nfree(s)\nreturn t }\nlet r = f()\nprintln(r)\nfree(r)"),
            (make + "free(s)\nfree(s)", "so remove one of the two", make + "free(s)"),
            (make + "defer free(s)\nfree(s)", "Remove it or this free", make + "defer free(s)"),
            (make + "defer free(s)\nif argc() > 0 { free(s) }", "frees 's' again, so this is a mistake whenever it runs. Remove it or this free", make + "defer free(s)"),
            (make + "defer println(s)\nlet t = s\nfree(t)", "In place of this free, write defer free(s) above line 10", make + "defer free(s)\ndefer println(s)\nlet t = s"),
            (make + "defer free(s)\ndefer free(s)", "Remove one of the two", make + "defer free(s)"),
            ('own s = concat("abc")\nvar t = s\nfree(t)', "Remove this free", 'own s = concat("abc")\nvar t = s\nprintln(t)'),
            ("fn f() -> []int {\nvar a = [1, 2]\nvar v = a[..]\nreturn v }\nprintln(f()[0])", "or allocate its memory with alloc",
             "fn f() -> []int {\nlet a = alloc(int, 2)\nvar v = a[..]\nreturn v }\nlet r = f()\nprintln(r[0])\nfree(r)"),
            ("fn f() -> thread {\n" + local + "return spawn work(&x) }\njoin(f())", "Allocate what the thread gets with alloc, and free it after the join or at the end of the thread",
             "fn f() -> thread {\n" + cell + "return spawn finish(x) }\njoin(f())"),
            ('fn f() -> thread {\nown s = concat("abc")\nreturn spawn show(s) }\njoin(f())', "and write join(t) before that",
             'fn f() {\nown s = concat("abc")\njoin(spawn show(s)) }\nf()'),
            ("fn f() -> thread {\n" + make + "defer free(s)\nreturn spawn show(s) }\njoin(f())", "Let the thread free it at its end, and remove the defer on line 11",
             "fn f() -> thread {\n" + make + "return spawn last(s) }\njoin(f())"),
            ("fn f() -> thread {\n" + make + "defer free(s)\nreturn spawn show(s[1..]) }\njoin(f())", "Give the thread memory of its own, and let it free that at its end",
             "fn f() -> thread {\n" + make + "defer free(s)\nreturn spawn last(concat(s[1..])) }\njoin(f())"),
            ("fn f(out *str) {\n" + make + "defer free(s)\n*out = s }\nvar r = \"\"\nf(&r)", "or remove that defer and free s when nothing refers to it",
             "fn f(out *str) {\n" + make + "*out = s }\nvar r = \"\"\nf(&r)\nprintln(r)\nfree(r)"),
            ('fn f(out *str) {\nown s = concat("abc")\n*out = s[1..] }\nvar r = ""\nf(&r)', "Store a copy, as in concat(s[1..])",
             'fn f(out *str) {\nown s = concat("abc")\n*out = concat(s[1..]) }\nvar r = ""\nf(&r)\nprintln(r)\nfree(r)'),
            ('fn f(out *str) {\nown s = concat("abc")\n*out = s }\nvar r = ""\nf(&r)', "or declare s with let and free it yourself",
             'fn f(out *str) {\nlet s = concat("abc")\n*out = s }\nvar r = ""\nf(&r)\nprintln(r)\nfree(r)'),
            ("fn f(out *Row) {\n" + local + "out.p = &x }\nvar r = Row { p: null, n: 1 }\nf(&r)", "or allocate its memory with alloc",
             "fn f(out *Row) {\n" + cell + "out.p = x }\nvar r = Row { p: null, n: 1 }\nf(&r)\nfree(r.p)"),
            ("fn f(slots []*int) -> int {\n" + local + "slots[0] = &x\nreturn *slots[0] }\nvar room [1]*int = [null]\nprintln(f(room[..]))", "clear the place before the return",
             "fn f(slots []*int) -> int {\n" + local + "slots[0] = &x\nlet n = *slots[0]\nslots[0] = null\nreturn n }\nvar room [1]*int = [null]\nprintln(f(room[..]))"),
            ("fn f(slots []*int) -> int {\n" + local + "slots[0] = &x\nreturn *slots[0] }\nvar room [1]*int = [null]\nprintln(f(room[..]))", "or keep it in a local variable",
             "fn f() -> int {\n" + local + "var slots [1]*int = [null]\nslots[0] = &x\nreturn *slots[0] }\nprintln(f())"),
            (one + "let v = xs[..]\nxs.push(2)\nprintln(v[0])\nxs.free()", "so take it again after that",
             one + "var v = xs[..]\nxs.push(2)\nv = xs[..]\nprintln(v[0])\nxs.free()"),
            (one + "let v = xs[..]\nxs.free()\nprintln(v[0])", "which was freed on line 12. Move the free after the last use",
             one + "let v = xs[..]\nprintln(v[0])\nxs.free()"),
            (one + "for x in xs {\nxs.push(x) }\nxs.free()", "Change it after the loop, or leave the loop right after the change",
             one + "for x in xs {\nxs.push(x)\nbreak }\nxs.free()"),
            (one + "for x in xs {\nprintln(x)\nxs.free() }", "Free it after the loop, or leave the loop right after the free",
             one + "for x in xs {\nprintln(x) }\nxs.free()"),
            (make + "var t = s[1..]\nfree(t)", "Free 's' instead", make + "var t = s[1..]\nfree(s)"),
            (one + "var v = xs[..]\nfree(v)", "Write xs.free()", one + "var v = xs[..]\nxs.free()"),
            ('var t = "abc"\nfree(t)', "Remove this free", 'var t = "abc"\nprintln(t)'),
            ("var x = 1\nvar p = &x\nfree(p)", "which needs no free", "var x = 1\nvar p = &x\nprintln(*p)"),
        ]
        for wrong, advice, right in steps:
            with self.subTest(wrong=wrong):
                self.check(pre + wrong, advice)
                self.check(pre + right)
                self.invoke("run", "--leaks", "main.pylos")
        # The library function needs no import, and what else gives has no text to copy from.
        found = self.check("fn f() -> []int {\nown a = alloc(int, 2)\nreturn a[1..] }", "which is freed here")
        self.assertTrue(found["message"].endswith("Return a copy, as in clone(a[1..])"), found)
        self.check("fn f() -> []int {\nown a = alloc(int, 2)\nreturn clone(a[1..]) }")
        found = self.check('fn g() -> ?str => concat("a")\nfn f() -> str {\nown s = g()\nreturn s else "d" }', "which is freed here")
        self.assertTrue(found["message"].endswith("Return a copy"), found)

    def test_a_long_function_is_checked_in_linear_time(self):
        # 20,000 lines in one function, with a free, a change and a view, a block or a
        # defer at each step. A search through the rest of the function at each of them
        # took several seconds.
        step = """let s{0} = concat("a")
let t{0} = s{0}[..]
println(t{0})
free(s{0})
xs.push({0})
let v{0} = xs[..]
if c {{
    let s = concat({0})
    println(s)
    free(s)
}}
let d{0} = concat({0})
defer free(d{0})
"""
        code = 'import "std/list"\nfn main() {\nlet c = argc() > 9\nvar xs List[int] = List.new()\n'
        code += "".join(step.format(i) for i in range(20000 // step.count("\n"))) + "xs.free()\n}\n"
        self.assertGreater(code.count("\n"), 19990)
        import resource
        before = resource.getrusage(resource.RUSAGE_CHILDREN).ru_utime
        self.check(code)
        # The time of its processor, which other programs on the machine do not change much.
        self.assertLess(resource.getrusage(resource.RUSAGE_CHILDREN).ru_utime - before, 2)

    def test_certain_mistakes_with_an_owned_value_are_rejected(self):
        pre = """import "std/list"
import "std/text"
struct Row { s str, n int }
struct Node { next *Node, n int }
fn Node.free(p *Node) { if p != null { p.next.free()
free(p) } }
fn show(s str) { println(s) }
let c = argc() > 9
"""
        make = 'own s = concat("abc", 1)\n'
        self.rejects(pre, [
            ("fn f() -> str {\n" + make + "return s.trim() }", "this refers to 's', which is freed here", 3),
            ("fn f() -> Row {\n" + make + "let t = s[1..]\nreturn Row { s: t, n: 1 } }", "this refers to 's', which is freed here. Store a copy of s instead, or declare s with let", 4),
            ("fn f() -> []int {\nown xs List[int] = List.new()\nlet v = xs[..]\nreturn v }", "this refers to 'xs', which is freed here", 4),
            ("fn f() -> *int {\nown p = data(alloc(int, 1))\nreturn p as *int }", "this refers to 'p', which is freed here", 3),
            (make + "var t = s\nfree(t)", "own frees 's' again at the end of its block. Remove this free", 3),
            (make + "if c {\nvar t = s\nfree(t) }", "own frees 's' again at the end of its block. Remove this free", 4),
            (make + "defer free(s)", "own already frees 's' at the end of its block", 2),
            ("fn f(out *str) {\n" + make + "*out = s[1..] }", "this stores a reference to 's', which own frees at the end of its block. Store a copy, as in concat(s[1..])", 3),
            ("fn f(out *Row) {\n" + make + "out.s = s }", "'s' is freed at the end of its block, and out.s lasts longer. Store a copy, or declare s with let and free it yourself", 3),
            ("fn f() -> thread {\n" + make + "return spawn show(s) }", "this thread uses 's', which is freed at the end of its block. Keep the thread in a variable t, and write join(t) before that", 3),
            ("own xs List[int] = List.new()\nxs.push(1)\nlet v = xs[..]\nxs.push(2)\nprintln(v[0])", "'v' refers to 'xs', which List.push changed", 5),
            ("own xs List[int] = List.new()\nxs.push(1)\nfor i, x in xs {\nxs.push(x + i) }", "List.push changes 'xs' while this loop reads it", 4),
            ("own b = Builder.new()\nb.add(1)\nlet v = b.view()\nb.add(2)\nprintln(v)", "'v' refers to 'b', which Builder.add changed", 5),
            (make + "var t = s[1..]\nfree(t)", "it is a view of 's', and free takes only a whole allocation", 3),
            ("own xs List[int] = List.new()\nvar v = xs[..]\nfree(v)", "it belongs to 'xs'", 3),
        ])
        # These also run, without a report.
        self.script(pre + """fn keep(out *str) { own s = concat("k"); *out = s; println(*out); *out = "" }
fn late(out *str) -> str { own s = concat("r"); *out = s; *out = ""; return s }
fn hand(out *str) -> str { own s = concat("h"); *out = s; return s }
fn joined() { own s = concat("j"); let t = spawn show(s); join(t) }
var out = ""
keep(&out)
own r = late(&out)
own h = hand(&out)
println(r, out)
joined()
own n = data(alloc(Node, 1))
println(n.n)
""", b"k\nrh\nj\n0\n")

    def test_elements_of_a_collection_are_not_in_its_record(self):
        source = """import "std/list"
struct Box { xs List[int] }
fn first(xs *List[int]) -> *int => &xs[0]
fn all(xs List[int]) -> []int => xs[..]
fn deep(b *Box) -> []int { let xs = &b.xs; return xs[..] }
fn front[C](c *C) -> *int => &c[0]
fn a() -> *int { var xs List[int] = List.new(); xs.push(1); return first(&xs) }
fn d() -> *int { var xs List[int] = List.new(); xs.push(4); return front(&xs) }
fn b() -> []int { var xs List[int] = List.new(); xs.push(2); return all(xs) }
fn c() -> []int { var b = Box { xs: List.new() }; b.xs.push(3); return deep(&b) }
println(*a(), b()[0], c()[0], *d())"""
        self.script(source, b"1234\n")
        self.check("fn id(p *int) -> *int => &p[0]\nfn f() -> *int { var x = 1; return id(&x) }", "local storage")

    def test_tracing_finds_the_binding_in_scope(self):
        # In each function the last xs, or r, is not the view a name also has elsewhere.
        pre = """import "std/text"
const r = "a constant"
struct Box { n int }
fn find(xs []int) -> ?[]int => alloc(int, len(xs))
fn Box.pick(b Box, xs []int) -> []int => alloc(int, b.n)
"""
        views = {
            "block": "if c { let got = xs[1..]; println(len(got)) }\n    return got",
            "sibling": "if c { let v = xs[1..]; println(len(v)) } else { let v = got; return v }\n    return got",
            "if let": "let v = xs[..]\n    if let v = find(xs) { return v }\n    println(len(v))\n    return got",
            "while let": "let v = xs[..]\n    while let v = find(xs) { return v }\n    println(len(v))\n    return got",
            "for": "let v = xs[..]\n    var rows = [got]\n    for v in rows { return v }\n    println(len(v))\n    return got",
            "arm": "match c { true => { let got = xs[1..]; println(len(got)) }, false => {} }\n    return got",
            "var": "let v = xs[..]\n    if c { var v = xs; v = got; return v }\n    println(len(v))\n    return got",
            "later": "if c { let v = got; return v }\n    let v = xs[1..]\n    println(len(v))\n    return got",
            "parameter": "if c { let xs = got; return xs }\n    return got",
            "else block": "let v = got\n    let w = find(xs) else { let v = xs[..]; println(len(v)); return got }\n    free(w)\n    return v",
            "method": "let b = Box { n: len(xs) }\n    if c { return b.pick(xs) }\n    return got",
        }
        for name, body in views.items():
            with self.subTest(name=name):
                self.check(pre + f"fn f(xs []int, got []int, c bool) -> []int {{\n    {body}\n}}\n"
                           "fn g(ys []int) -> []int => f([1, 2], ys, true)\nlet ys = alloc(int, 3)\nprintln(len(g(ys)))\nfree(ys)")
        for name, body in {
            "parameter": 'if c { let s = "note"; println(s) }\n    return s',
            "constant": 'if c { let s = r; println(s) }\n    return s',
        }.items():
            with self.subTest(name=name):
                self.script(pre + f'fn f(s str, c bool) -> str {{\n    {body}\n}}\nlet s = f(concat("a", "b"), true)\nprintln(s)\nfree(s)',
                            {"parameter": b"note\nab\n", "constant": b"a constant\nab\n"}[name])
        self.script(pre + """fn name(s str) -> str {
    if len(s) > 3 { let r = s[..3]; println(r) }
    return r
}
fn f() -> str {
    var bytes [4]byte = ['a', 'b', 'c', 'd']
    return name(text(bytes[..]))
}
println(f())""", b"abc\na constant\n")

    def test_long_else_if_chains(self):
        arms = "".join(f"else if n == {i} {{ return {i * 3} }} " for i in range(1, 3000))
        values = "".join(f"else if let x = same(n, {i}) {{ got = x }} " for i in range(1, 300))
        self.script(f"""fn same(a int, b int) -> ?int {{
    if a == b {{ return a }}
    return none
}}
fn f(n int) -> int {{
    if n == 0 {{ return 0 }} {arms}else {{ return -1 }}
}}
fn g(n int) -> int {{
    var got = -1
    if n == 0 {{ got = 0 }} {values}
    return got
}}
println(f(0), " ", f(2), " ", f(2999), " ", f(3000), " ", g(0), " ", g(299), " ", g(300))""", b"0 6 8997 -1 0 299 -1\n")
        # An if that gives a value is as flat, also where each path returns what it owns.
        arms = "".join(f"else if n == {i} {{ {i * 3} }} " for i in range(1, 3000))
        owners = "".join(f"else if n == {i} {{ concat(s, {i}) }} " for i in range(1, 300))
        self.script(f"""fn f(n int) -> int => if n == 0 {{ 0 }} {arms}else {{ -1 }}
fn g(n int) -> str {{
    own s = concat("s")
    return if n == 0 {{ s }} {owners}else {{ die("end") }}
}}
own a = g(0)
own b = g(299)
println(f(0), " ", f(2), " ", f(2999), " ", f(3000), " ", a, " ", b)""", b"0 6 8997 -1 s s299\n")

    def test_scripts_and_tests_recurse_deeply(self):
        # Without optimization every arm of a match adds to each call's stack.
        arms = "".join(f"        {i} => {{ let a = walk(n - 1, {i}); let b = a % {i + 2} + n; return a / 3 + b * 2 - {i} }}\n" for i in range(1, 20))
        self.source.write_text(f"""fn walk(n int, op int) -> int {{
    if n == 0 {{ return op }}
    match op {{
{arms}        _ => {{ return walk(n - 1, 1) }}
    }}
}}
fn start(n int) {{ assert(walk(n, 7) != 0) }}
start(30000)
join(spawn start(30000))
test "main thread" {{ start(30000) }}
test "other thread" {{ join(spawn start(30000)) }}
""")
        self.invoke("main.pylos")
        self.invoke("test", "main.pylos")

    def test_stack_overflow_is_reported_after_the_output(self):
        # The recursion ends by itself, so it cannot print forever. Using each
        # result twice keeps a C compiler from turning the recursion into a loop.
        deep = """fn deep(n int) -> int {
    if n == 10000000 { return 0 }
    println(n)
    let rest = deep(n + 1)
    return rest % 7 + rest / 3 + n
}
fn wide(n int) -> int {
    var a = [n; 30000]
    if n == 10000 { return 0 }
    return wide(n + 1) * 3 + a[n % 3]
}
fn start(kind str) {
    if kind == "deep" { println(deep(0)) } else { println(wide(0)) }
}
println("before")
if arg(1) == "thread" { join(spawn start(arg(0))) } else { start(arg(0)) }
"""
        fault = """extern fn raise(n i32) -> i32
fn start(kind str) {
    if kind == "raise" { raise(11) }
    println((4096 as *int)[0])
}
if arg(1) == "thread" { join(spawn start(arg(0))) } else { start(arg(0)) }
"""
        for mode in ("--debug", "--release"):
            self.source.write_text(deep)
            self.invoke("build", mode, "main.pylos")
            for kind in ("deep", "wide"):
                for where in ("main", "thread"):
                    with self.subTest(mode=mode, kind=kind, where=where):
                        # A hard limit also holds where the program would raise it.
                        result = self.invoke("-c", 'ulimit -s 8192 && exec "$0" "$@"', "build/main", kind, where,
                                             exe="/bin/sh", status=1)
                        self.assertIn(b"runtime error: stack overflow", result.stderr)
                        lines = result.stdout.decode().split("\n")
                        self.assertEqual(lines[0], "before")
                        self.assertEqual(lines[1:-1], [str(i) for i in range(len(lines) - 2)])
                        self.assertEqual(len(lines) > 100, kind == "deep")
            # Any other fault still ends the program with its own signal.
            self.source.write_text(fault)
            self.invoke("build", mode, "main.pylos")
            said = {"raise": "runtime error: stopped by signal 11", "read": "runtime error: invalid memory access at 0x1000. "}
            for kind in ("raise", "read"):
                for where in ("main", "thread"):
                    with self.subTest(mode=mode, kind=kind, where=where):
                        result = self.invoke(kind, where, exe=self.root / "build/main", status=-signal.SIGSEGV)
                        if mode == "--release":
                            self.assertEqual(result.stderr, b"")
                        else:
                            # A C library without frames can hide the line.
                            line = "(main.pylos:3: )?" if kind == "raise" else "main.pylos:4: "
                            self.assertRegex(result.stderr.decode(), "^" + line + said[kind])

    def test_checked_runs_stop_at_memory_errors(self):
        # Given a pointer that is not theirs, some C libraries abort and others crash.
        FOREIGN = {-signal.SIGABRT: "stopped by the C library", -signal.SIGSEGV: "invalid memory access at "}
        # The line that stops, the message, and what the report says of the memory.
        # A condition keeps the compiler from finding the mistake first.
        cases = [
            ("if op != \"\" { free(a) }; println(a[0])", "use of freed memory", "32 bytes allocated at main.pylos:25, freed at main.pylos:LINE"),
            ("if op != \"\" { free(a) }; a[1] = 2", "use of freed memory", "freed at main.pylos:LINE"),
            ("let p = &a[1]; if op != \"\" { free(a) }; *p += 1", "use of freed memory", "freed at main.pylos:LINE"),
            ("if op != \"\" { free(a) }; for x in a { println(x) }", "use of freed memory", ""),
            ("if op != \"\" { free(a) }; println(total(a))", "use of freed memory", "", 12),
            ("if op != \"\" { free(s) }; println(s)", "use of freed memory", ""),
            ("if op != \"\" { free(s) }; println(s == \"x\")", "use of freed memory", ""),
            ("if op != \"\" { free(s) }; println(s.find(\"x\") == none)", "use of freed memory", ""),
            ("if op != \"\" { free(s) }; println(puts(data(s)))", "use of freed memory", ""),
            ("if op != \"\" { free(a) }; join(spawn work(a))", "use of freed memory", "", 15),
            ("if op != \"\" { free(a) }; free(a)", "second free of the same memory", "freed at main.pylos:LINE"),
            ("drop(xs); drop(xs)", "second free of the same memory, in List.free (<std/list>:", "by List.free", 17),
            ("drop_part(a)", "free of a part of an allocation", "The pointer is 8 bytes into it", 21),
            ("var n = 1; var p = data(a); if op != \"\" { p = &n }; free(p)", FOREIGN, "for freeing or resizing memory that is not its own"),
            ("let p = data(a); println(p[4])", "access outside allocated memory", "The pointer is out of bounds, or its memory was freed long ago"),
            ("let p = data(a); println(p[10000000])", "access outside allocated memory", ""),
            ("let p = alloc(int, 100000); let q = data(p); println(q[100000])", "access outside allocated memory", ""),
            ("if op != \"\" { free(s) }; for i in 0..90 { free(alloc(byte, 1000000)); free(alloc(byte, 900000)) }; println(s)", "use of freed memory", ""),
            ("if op != \"\" { free(s) }; for i in 0..90000 { free(alloc(byte, 1000)) }; println(io_write(\"out\", s))", "access outside allocated memory, in _io_save (<std/io>:", ""),
            ("var size uint = 4; var p = data(alloc(byte, 4)); getline(&p, &size, fopen(data(\"main.pylos\\0\"), data(\"r\\0\")))", FOREIGN, "for freeing or resizing memory that is not its own"),
            ("println(b.view(), extend(&b))", "stale view", "changed at main.pylos:9 by Builder.add"),
            ("puts(4096 as *byte)", FOREIGN, " in C code, often for a wrong pointer"),
            ("let v = xs.view(); if op != \"\" { xs.push(9) }; println(v[0])", "stale view", "changed at main.pylos:LINE by List.push"),
            ("let v = xs[1..]; if op != \"\" { xs.push(9) }; println(v[0])", "stale view", "by List.push"),
            ("let p = &xs[0]; if op != \"\" { xs.push(9) }; println(*p)", "stale view", "by List.push"),
            ("let p = &xs[0]; if op != \"\" { xs.remove(1) }; println(*p)", "stale view", "by List.remove"),
            ("let v = xs.view(); if op != \"\" { xs.insert(0, 9) }; println(v[0])", "stale view", "by List.insert"),
            ("for x in xs { if op != \"\" { xs.push(x) } }", "stale view", "by List.push"),
            ("for e in m { m.set(\"c\", 3) }", "stale view", "by Map.set"),
            ("var it = m.view(); m.set(\"c\", 3); it.next()", "stale view, in MapView.next (<std/map>:", "by Map.set"),
            ("let p = m.at(\"a\"); if op != \"\" { m.remove(\"a\") }; println(*p)", "use of a removed entry", "Its key was removed from the map"),
            ("let p = m.at(\"a\"); if op != \"\" { m.clear() }; println(*p)", "stale view", "by Map.clear"),
            ("for e in m { if op != \"\" { m.clear() } }", "stale view", "by Map.clear"),
            ("let p = m.at(\"b\"); if op != \"\" { m.remove(\"b\") }; *p = 1", "use of a removed entry", ""),
            ("let p = &rows.at(\"a\").few[2]; if op != \"\" { rows.remove(\"a\") }; println(*p)", "use of a removed entry", ""),
            ("let p = m.at(\"a\"); m.set(\"c\", 3); println(*p)", "stale view", "by Map.set"),
            ("let p = &rows.at(\"a\").n; rows.at(\"b\").n = 7; *p = 9", "stale view", "by Map.at"),
            ("let v = rows.at(\"a\").few[..]; rows.at(\"b\").n = 7; v[0] = 9", "stale view", "by Map.at"),
            ("let p = &rows.at(\"a\").few[1]; rows.at(\"b\").n = 7; *p = 9", "stale view", "by Map.at"),
            ("let p = &(*rows.at(\"a\")); rows.at(\"b\").n = 7; p.n = 9", "stale view", "by Map.at"),
            ("let v = many[0].few[..]; if op != \"\" { many.push(many[0]) }; v[0] = 9", "stale view", "by List.push"),
            ("let v = b.view(); if op != \"\" { b.add(\"d\") }; println(v)", "stale view", "by Builder.add"),
            ("let v = b.view(); if op != \"\" { b.add_byte('d') }; println(v)", "stale view", "by Builder.add_byte"),
            ("m.set(s, 3); if op != \"\" { free(s) }; m.set(\"abc\", 4)", "use of freed memory, in Map._slot (<std/map>:", "This is a key of the map"),
        ]
        head = """import "std/io"
import "std/list"
import "std/map"
import "std/text"
struct Row { n int, few [4]int }
extern fn puts(s *byte) -> i32
extern fn fopen(path *byte, mode *byte) -> *byte
extern fn getline(to **byte, size *uint, file *byte) -> int
fn extend(b *Builder) -> int { b.add("d"); return 1 }
fn total(a []int) -> int {
    // The report names the line that reads.
    return a[0]
}
// Threads report their own line too.
fn work(a []int) { a[0] = 1 }
fn drop(xs List[int]) {
    var mine = xs; mine.free()
}
fn drop_part(a []int) {
    var part = a[len(a) / 4..]
    free(part)
}

let op = arg(0)
let a = alloc(int, 4)
let s = concat("abc", "")
var xs List[int] = List.new(); xs.push(1); xs.push(2)
var m Map[str, int] = Map.new(); m.set("a", 1); m.set("b", 2)
var b = Builder.new(); b.add("abc")
var rows Map[str, Row] = Map.new(); rows.at("a").n = 1
var many List[Row] = List.new(); many.push(*rows.at("a"))
println("before")
"""
        first = head.count("\n") + 1
        tests = [f'if op == "{i}" {{ {case[0]} }}' for i, case in enumerate(cases)]
        # An optimized program that keeps the checks says the same, without the callers. It
        # notes its line before it calls C, so it always has that.
        self.source.write_text(head + "\n".join(tests))
        self.invoke("build", "--checked", "main.pylos", timeout=200)
        for i, (code, message, detail, *other) in enumerate(cases):
            with self.subTest(code=code, build="--checked"):
                result = self.invoke(str(i), exe=self.root / "build/main", status=message if message is FOREIGN else 1)
                self.assertEqual(result.stdout.splitlines()[0], b"before")
                if message is FOREIGN:
                    message = FOREIGN[result.returncode]
                line = other[0] if other else first + i
                self.assertIn(f"main.pylos:{line}: runtime error: {message}", result.stderr.decode())
                self.assertIn(detail.replace("LINE", str(first + i)), result.stderr.decode())
                self.assertNotIn(b"called from", result.stderr)
        for i, (code, message, detail, *other) in enumerate(cases):
            with self.subTest(code=code):
                result = self.invoke("main.pylos", str(i), status=message if message is FOREIGN else 1)
                self.assertEqual(result.stdout.splitlines()[0], b"before")
                line = other[0] if other else first + i
                # A C library without frames can hide the line.
                place = f"main.pylos:{line}: "
                if message is FOREIGN:
                    place, message = "", FOREIGN[result.returncode]
                self.assertIn(f"{place}runtime error: {message}", result.stderr.decode())
                self.assertIn(detail.replace("LINE", str(first + i)), result.stderr.decode())
        # Nothing of this reaches the C of other builds.
        code = self.invoke("emit-c", "main.pylos").stdout
        for name in (b"py_live", b"py_lend", b"py_renew", b"py_here", b"mprotect", b"py_arena_begin"):
            self.assertNotIn(name, code)

    def test_optimized_checks_name_the_line(self):
        # What an optimizer moves, merges and looks at once: loops over one slice, memory
        # outside of the heap, and calls between the library and the program.
        head = """import "std/list"
import "std/map"
import "std/sort"
struct Row { n int, few [4]int }
extern fn raise(n i32) -> i32
extern fn strlen(s *byte) -> uint
fn drop(xs []int, i int, at int) {
    if i == at { free(xs) }
}
fn sum(xs []int, at int) -> int {
    var n = 0
    for i in 0..len(xs) {
        drop(xs, i, at)
        n = (n + xs[i]) % 9
    }
    return n
}
fn wild(p *Row, q *Row) -> int {
    q.n = 3
    q.few[1] = 4
    let n = p.n
    return n + q.n + p.few[1]
}
fn order(a int, b int) -> bool {
    var few List[int] = List.new()
    defer few.free()
    few.push(a)
    return few.view()[0] < b
}
let op = arg(0)
let many = alloc(int, 1000)
var row = Row { n: 1, .. }
"""
        cases = [
            ("println(sum(many, 700))", "use of freed memory", 14),
            ("println(sum(many, 0))", "use of freed memory", 14),
            ("println(sum(many, 999))", "use of freed memory", 14),
            ("for x in many { many[0] = x + 1; if many[0] == 1 { free(many) } }", "use of freed memory", 0),
            ("var i = 0; while i < 1000 { many[i] = i; i += 1; drop(many, i, 500) }", "use of freed memory", 0),
            ("println(wild(4096 as *Row, &row))", "invalid memory access at 0x1000", 21),
            ("var p = &row; for i in 0..99 { p.n += 1; if i == 50 { p = 4096 as *Row } }", "invalid memory access at 0x1000", 0),
            ("many[5] = 1; many[7] = strlen(8 as *byte) as int", "invalid memory access at 0x8 in C code", 0),
            ("var n = 9223372036854775707; for i in 0..1000 { n += many[i] + 1 }", str(2**63 - 1) + " + 1 overflows int", 0),
            ("sort_by(many, order); var none_left List[int] = List.new(); none_left.remove(3)", "assertion failed: at < len(xs) (3 < 0), in List.remove (<std/list>:", 0),
            ("var m Map[int, int] = Map.new(); for i in 0..99 { m.set(i, i) }; let p = m.at(70); for i in 0..99 { *p += 1; if i == 50 { m.remove(70) } }", "use of a removed entry", 0),
        ]
        first = head.count("\n") + 1
        self.source.write_text(head + "\n".join(
            f'if op == "{i}" {{ {case[0]} }}' for i, case in enumerate(cases)))
        self.invoke("build", "--checked", "main.pylos", timeout=200)
        for i, (code, message, line) in enumerate(cases):
            with self.subTest(code=code):
                status = -signal.SIGSEGV if "invalid" in message else 1
                line = line or first + i
                for command in ([PYLOS, "main.pylos"], [self.root / "build/main"]):
                    result = self.invoke(*command[1:], str(i), exe=command[0], status=status)
                    self.assertIn(f"main.pylos:{line}: runtime error: {message}", result.stderr.decode())

    def test_optimized_checks_look_again_after_a_free(self):
        # An optimized program looks once at what stays the same, and before a loop instead of
        # in it. Each case has a place where an earlier look does not count any more.
        head = """import "std/list"
import "std/map"
import "std/sort"
struct Box { items []int, n int }
fn total(xs []int) -> int {
    var n = 0
    for x in xs { n += x }
    return n
}
fn fields(b *Box) -> int {
    var n = 0
    for i in 0..len(b.items) { n += b.items[i] }
    return n
}
fn drop(xs []int, really bool) {
    if really { free(xs) }
}
fn deep(xs []int, n int) {
    if n > 0 { deep(xs, n - 1) } else { drop(xs, true) }
}
fn lookups(m Map[int, int], n int) -> int {
    var sum = 0
    for i in 0..n { sum += m.get(i) else 0 }
    return sum
}
fn change(m Map[int, int]) {
    var copy = m
    copy.set(-1, 1)
}
fn set(b *Box, xs []int) { b.items = xs }
struct Trader { id int, cash int }
fn pay(ts *List[Trader], k int) {
    for i in 0..len(ts) { ts[i].cash += k }
}
fn pay_most(ts *List[Trader], k int) {
    for i in 0..len(ts) {
        ts[i].cash += k
        if ts[i].id == 5 { ts.clear(); continue }
    }
}
fn pay_other(ts *List[Trader], k int) {
    for i in 0..len(ts) {
        ts[i].cash += k
        if ts[i].id == 5 { *ts = List.new(); continue }
    }
}
fn pay_values(m *Map[int, Trader], k int) {
    for e in m { m.at(e.key).cash += k }
}
fn drop_items(ts []Trader, really bool) {
    if really { free(ts) }
}
fn first(xs []int, below int) -> int {
    var n = 0
    for x in xs { n += 1; if x == below or n == 200 { break } }
    return n
}
let op = arg(0)
let yes = argc() > 0
let xs = alloc(int, 100)
let ys = alloc(int, 100)
xs[0] = 1
var box = Box { items: ys, n: 0 }
var m Map[int, int] = Map.new()
for i in 0..9 { m.set(i, i) }
var ts List[Trader] = List.new()
for i in 0..9 { ts.push(Trader { id: i, cash: 0 }) }
var tm Map[int, Trader] = Map.new()
for i in 0..9 { tm.set(i, Trader { id: i, cash: 0 }) }
"""
        freed = "use of freed memory"
        cases = [
            ("drop(xs, yes); println(total(xs))", freed, 7),
            ("drop(xs, yes); println(total(xs[..0]))", None, 0),
            ("println(xs[1]); drop(xs, yes); println(xs[1])", freed, 0),
            ("println(xs[1]); deep(xs, 3); println(xs[1])", freed, 0),
            ("println(xs[1]); if xs[0] == 1 { drop(xs, yes) }; println(xs[1])", freed, 0),
            ("println(xs[1]); if xs[0] == 2 { println() } else { drop(xs, yes) }; println(xs[1])", freed, 0),
            ("if xs[0] == 2 { println(ys[1]) } else { drop(ys, yes) }; println(ys[1])", freed, 0),
            ("var zs = xs; println(zs[1]); drop(ys, yes); zs = ys; println(zs[1])", freed, 0),
            ("var zs = xs; drop(ys, yes); for i in 0..9 { println(zs[1]); if i == 5 { zs = ys } }", freed, 0),
            ("drop(ys, yes); for i in 0..9 { let zs = if i == 5 { ys } else { xs }; println(zs[1]) }", freed, 0),
            ("for i in 0..9 { println(xs[i]); if i == 5 { drop(xs, yes) } }", freed, 0),
            ("for i in 0..9 { for j in 0..9 { ys[j] += xs[j] }; if i == 5 { drop(ys, yes) } }", freed, 0),
            ("var i = 0; while true { ys[i] = 1; i += 1; if i == 9 { break } }; drop(ys, yes); ys[0] = 1", freed, 0),
            ("drop(ys, yes); println(fields(&box))", freed, 12),
            ("drop(xs, yes); let b = &box; for i in 0..9 { println(b.items[1]); if i == 5 { b.items = xs } }", freed, 0),
            ("drop(xs, yes); for i in 0..9 { println(box.items[1]); if i == 5 { set(&box, xs) } }", freed, 0),
            ("let p = &xs[1]; *p = 1; drop(xs, yes); *p = 1", freed, 0),
            ("drop(ys, yes); var both = [xs, ys]; for zs in both { println(zs[1]) }", freed, 0),
            ("var both = [xs, xs]; println(both[1][1]); drop(ys, yes); both[1] = ys; println(both[1][1])", freed, 0),
            ("drop(xs, yes); sort(xs)", freed, 0),
            # The number of bytes of the view is 32 when it wraps, and only that would fit.
            ("let wide = view(data(xs), 2305843009213693956); println(first(wide, 9))", "access outside allocated memory|use of freed memory", 55),
            ("let wide = view(data(xs), 2305843009213693956); var n = 0; for i in 0..200 { n += wide[if i < 100 { i % 4 } else { 4096 + i }] }; println(n)", "access outside allocated memory|use of freed memory", 0),
            ("var few List[int] = List.new(); few.push(1); let old = few.view(); println(old[0]); for i in 0..99 { few.push(i) }; println(old[0])", "stale view", 0),
            ("var copy = m; for i in 0..9 { println(m.get(i) else 0, m.has(i)) }; copy.set(-1, 1); println(m.get(1) else 0)", "a copy of this Map", 0),
            ("change(m); println(lookups(m, 0)); println(lookups(m, 9))", "a copy of this Map", 23),
            ("for i in 0..9 { println(m.get(i) else 0); if i == 5 { change(m) } }", "a copy of this Map", 0),
            ("println(lookups(m, 9))", None, 0),
            ("pay(&ts, 3); pay(&ts, 4); println(ts[8].cash); for i in 0..9 { ts[i].cash += 1 }; println(ts[8].cash)", None, 0),
            ("pay(&ts, 9223372036854775807); pay(&ts, 1)", "9223372036854775807 \\+ 1 overflows int", 33),
            ("pay(&ts, 3); drop_items(ts[..], yes); pay(&ts, 3)", freed, 33),
            ("drop_items(ts[..], yes); for i in 0..9 { ts[i].cash += 1 }", freed, 0),
            ("pay_most(&ts, 1)", "index 6 is out of bounds for length 0", 37),
            ("pay_other(&ts, 1)", "index 6 is out of bounds for length 0", 43),
            ("pay_values(&tm, 3); pay_values(&tm, 4); println(tm.at(8).cash)", None, 0),
            ("pay_values(&tm, 9223372036854775807); pay_values(&tm, 1)", "9223372036854775807 \\+ 1 overflows int", 48),
        ]
        first = head.count("\n") + 1
        self.source.write_text(head + "\n".join(
            f'if op == "{i}" {{ {case[0]} }}' for i, case in enumerate(cases)))
        self.invoke("build", "--checked", "main.pylos", timeout=200)
        for i, (code, message, line) in enumerate(cases):
            with self.subTest(code=code):
                results = [self.invoke(*command, str(i), exe=exe, status=1 if message else 0)
                           for exe, command in ((PYLOS, ["main.pylos"]), (self.root / "build/main", []))]
                self.assertEqual(results[1].stdout, results[0].stdout)
                for result in results:
                    if message:
                        self.assertRegex(result.stderr.decode(), f"^main.pylos:{line or first + i}: runtime error: ({message})")
                    else:
                        self.assertEqual(result.stderr, b"")

    def test_optimized_checks_look_at_each_parameter_in_a_loop(self):
        # A loop looks at each slice again after some passes, and counts them for each slice.
        self.source.write_text("""fn sum(a []int, b []int, c []int, stop int) -> int {
    var t = 0
    for i in 0..100 {
        if i == stop {
            free(c)
        }
        t += a[i] + b[i] + c[i]
    }
    return t
}
let stop = arg(0).to_int() else 0
println(sum(alloc(int, 100), alloc(int, 100), alloc(int, 100), stop))
""")
        self.invoke("build", "--checked", "main.pylos")
        for stop in range(6):
            with self.subTest(stop=stop):
                result = self.invoke(str(stop), exe=self.root / "build/main", status=1)
                self.assertRegex(result.stderr.decode(), "^main.pylos:7: runtime error: use of freed memory")

    @unittest.skipUnless(sys.platform == "linux", "the size of the stack")
    def test_a_built_program_reports_a_stack_overflow_of_any_size(self):
        # The first function takes its memory in one step, which can pass the guard page
        # below the stack, and before the program does anything else.
        for size, status in ((9 << 20, 0), (1 << 30, 1)):
            self.source.write_text(f"""extern fn write(file i32, p *byte, n int) -> int
fn large(n int) -> int {{
    var big = [0 as byte; {size}]
    big[n] = 7
    return write(1, &big[0], 0) + big[n] as int
}}
fn work() {{
    println(large(argc()))
}}
if argc() > 0 {{
    let t = spawn work()
    join(t)
}} else {{
    println(large(argc()))
}}
""")
            for compiler in ["cc"] + ["clang"] * bool(shutil.which("clang")):
                for flags in ([], ["--checked"], ["--release"]):
                    self.invoke("build", *flags, "main.pylos", "-o", "main", timeout=200, CC=compiler)
                    for argument in ([], ["thread"]):
                        with self.subTest(size=size, compiler=compiler, flags=flags, argument=argument):
                            result = self.started(self.root / "main", *argument)
                            self.assertEqual(result.returncode, status, result.stderr)
                            if status:
                                self.assertRegex(result.stderr, b"^runtime error: stack overflow")
                            else:
                                self.assertEqual((result.stdout, result.stderr), (b"7\n", b""))

    @unittest.skipUnless(sys.platform == "linux", "the size of the stack")
    def test_a_built_program_makes_no_copy_of_a_large_record_on_the_stack(self):
        # The stack has room for one of these records and not for two.
        self.source.write_text("""struct Big { a [5242880]byte, n int }
struct Two { one Big, tag int }
enum Kind { Empty, Full(b Big) }
fn work(x []Big, y []Big, p *Big, q *Big) {
    println(x[0] == y[0], " ", *p != *q, " ", p.a == q.a, " ", x == y)
    assert(*p == y[0])
    view(p, 1)[0] = *q
    *p = *p
    let o = alloc(?Big, 2)
    o[0] = *q
    o[1] = y[1]
    println(o[0] == o[1], " ", o[0] == *q, " ", *q != o[1])
    let e = alloc(Kind, 2)
    println(e[0] == e[1])
    e[1] = Kind.Full(*q)
    println(e[0] == e[1], " ", e[1] == e[1])
    e[1] = Kind.Full(e[1].b)
    println(e[1].b == *q)
    let t = alloc(Two, 2)
    t[1].one = *q
    println(t[0] == t[1], " ", t[0].one == *p)
    free(o)
    free(e)
    free(t)
}
let x = alloc(Big, 2)
let y = alloc(Big, 2)
work(x, y, &x[0], &y[0])
y[0].n = 7
work(x, y, &y[0], &y[0])
free(x)
free(y)
""")
        same = b"true false true true\ntrue true false\ntrue\nfalse true\ntrue\ntrue true\n"
        other = b"false false true false\nfalse true true\ntrue\nfalse true\ntrue\nfalse false\n"
        self.assertEqual(self.invoke("main.pylos").stdout, same + other)
        for compiler in ["cc"] + ["clang"] * bool(shutil.which("clang")):
            for flags in ([], ["--checked"], ["--release"]):
                with self.subTest(compiler=compiler, flags=flags):
                    self.invoke("build", *flags, "main.pylos", "-o", "main", timeout=200, CC=compiler)
                    result = self.started("bash", "-c", 'ulimit -s 8192; exec "$0"', self.root / "main")
                    self.assertEqual((result.returncode, result.stdout, result.stderr), (0, same + other, b""))

    @unittest.skipUnless(sys.platform == "linux", "a limit on memory")
    def test_optimized_checks_name_no_wrong_line_at_the_end_of_the_memory(self):
        # The heap keeps some memory free behind the last block, so that a record that runs
        # past it does not fault unnoticed. Where the system gives no more, it uses that too.
        self.source.write_text("""extern fn getpid() -> i32
struct Wide { a [1000000]byte, n int }
fn main() {
    var high = 0
    for i in 0..(arg(0).to_int() else 0) {
        let a = alloc(byte, 1000)
        if data(a) as int > high {
            high = data(a) as int
        }
    }
    println(getpid() > 0)
    let p = high as *Wide
    p.n = 5
    println("ok")
}
""")
        self.invoke("build", "--checked", "main.pylos", "-o", "main")
        for count in range(6000, 24000, 3000):
            for limit in (20000, 31044, 40000):
                with self.subTest(count=count, limit=limit):
                    result = self.started("bash", "-c", f'ulimit -d {limit}; exec "$0" {count}', self.root / "main")
                    self.assertRegex(result.stderr, b"^(|main.pylos:6: runtime error: out of memory\n|(main.pylos:13: )?runtime error: invalid memory access at .*\n)$")

    def test_a_large_array_is_read_when_it_is_compared_with_itself(self):
        head = "struct Big { a [5000]byte, xs [3]int }\nfn main() {\n    let x = alloc(Big, 1)\n"
        for part, text in (("p.a", "[..., 0, 0, 0, 0, 0]"), ("p.xs", "[0, 0, 0]"), ("*p", "Big { a: [..., 0, 0, 0, 0, 0], xs: [0, 0, 0] }")):
            for place in ("&x[0]", "65536 as *Big"):
                self.source.write_text(f"{head}    let p = {place}\n    assert({part} != {part})\n    free(x)\n}}\n")
                self.invoke("build", "--checked", "main.pylos", "-o", "main")
                status = 1 if place == "&x[0]" else -signal.SIGSEGV
                for result in (self.invoke("main.pylos", status=status), self.started(self.root / "main")):
                    with self.subTest(part=part, place=place):
                        if place == "&x[0]":
                            self.assertIn(f"main.pylos:5: runtime error: assertion failed: {part} != {part} ({text} != {text})".encode(), result.stderr)
                        else:
                            self.assertIn(b"main.pylos:5: runtime error: invalid memory access at 0x1", result.stderr)

    def test_a_case_with_a_large_record_can_be_made_from_the_value_it_replaces(self):
        self.source.write_text("""struct Big { a [5000]byte, n int }
struct Wrap { k int, m int, b Big }
enum Kind { Empty, Full(b Big), Pair(b Big, c Big), In(t Wrap), Num(k int), Two(s str, z int) }
fn show(e *Kind) {
    match *e {
        Kind.Empty => println("empty")
        Kind.Full => println("full ", e.b.n, " ", e.b.a[0] as int, " ", e.b.a[4999] as int)
        Kind.Pair => println("pair ", e.b.n, " ", e.b.a[4999] as int, " ", e.c.n, " ", e.c.a[4999] as int)
        Kind.In => println("in ", e.t.k, " ", e.t.b.n, " ", e.t.b.a[0] as int, " ", e.t.b.a[4999] as int)
        Kind.Num => println("num ", e.k)
        Kind.Two => println("two ", e.s, e.z)
    }
}
fn give(p *Big) -> Kind { return Kind.Full(*p) }
fn may(p *Big, n int) -> ?Kind {
    if n == 0 { return none }
    return Kind.Pair(*p, *p)
}
fn main() {
    let x = alloc(Big, 3)
    for i in 0..3 {
        x[i].n = i + 1
        for j in 0..5000 { x[i].a[j] = ((j / 7 + i) % 256) as byte }
    }
    let e = alloc(Kind, 2)
    e[0] = Kind.In(Wrap { k: 4, m: 5, b: x[1] })
    show(&e[0])
    e[0] = Kind.Full(e[0].t.b)
    show(&e[0])
    e[0] = Kind.In(Wrap { k: 6, m: 5, b: e[0].b })
    show(&e[0])
    e[0] = Kind.Num(e[0].t.k)
    show(&e[0])
    e[0] = Kind.Pair(x[0], x[2])
    e[0] = Kind.Pair(e[0].c, e[0].b)
    show(&e[0])
    e[0] = Kind.Two("a", e[0].b.n)
    show(&e[0])
    e[1] = give(&x[2])
    show(&e[1])
    var o ?Kind = Kind.Full(x[1])
    println(o == e[1], " ", e[1] == Kind.Full(x[2]), " ", o == Kind.Full(x[1]))
    o = Kind.Pair(x[1], x[0])
    if let k = o {
        var z = k
        show(&z)
    }
    o = may(&x[2], 1)
    if let k = o {
        var z = k
        show(&z)
    }
    o = may(&x[2], 0)
    println(o == none)
    free(x)
    free(e)
}
""")
        expected = b"""in 4 2 1 203
full 2 1 203
in 6 2 1 203
num 6
pair 3 204 1 202
two a3
full 3 2 204
false true true
pair 2 203 1 202
pair 3 204 3 204
true
"""
        self.assertEqual(self.invoke("main.pylos").stdout, expected)
        for compiler in ["cc"] + ["clang"] * bool(shutil.which("clang")):
            for flags in ([], ["--checked"]):
                with self.subTest(compiler=compiler, flags=flags):
                    self.invoke("build", *flags, "main.pylos", "-o", "main", timeout=200, CC=compiler)
                    result = self.started(self.root / "main")
                    self.assertEqual((result.returncode, result.stdout, result.stderr), (0, expected, b""))

    def test_a_method_counts_its_own_parameter_the_same_with_every_flag(self):
        # len inside a len method counts the view. It is the method's own parameter that
        # decides, however it is written, and not another value of the type.
        self.source.write_text("""struct Stack { items []int, below *Stack }
fn Stack.view(s *Stack) -> []int => s.items
fn Stack.len(s *Stack) -> int {
    if s.below == null {
        return len(*s) + len((*s)) + len(s)
    }
    return 100 * len(*s) + len(*s.below)
}
struct Pile[T] { items []T }
fn Pile.view[T](s *Pile[T]) -> []T => s.items
fn Pile.len[T](s *Pile[T]) -> int => 10 * len(*s)
fn inside(low *Stack) {
    var one = [1]
    var s = Stack { items: one[..], below: low }
    println(len(s))
}
var three = [1, 2, 3]
var words = ["a", "b"]
var low = Stack { items: three[..], below: null }
var high = Stack { items: three[1..], below: &low }
var pile = Pile { items: words[..] }
println(len(low), " ", len(high), " ", len(&high), " ", len(pile))
inside(&low)
""")
        for flags in ([], ["--checked"], ["--release"], ["--debug"]):
            with self.subTest(flags=flags):
                self.assertEqual(self.invoke("run", *flags, "main.pylos").stdout, b"9 209 209 20\n109\n")

    def test_optimized_checks_leave_the_calls_of_a_loop(self):
        self.source.write_text("""fn count_of(l List[int]) -> int => len(l)
own l = List.from([1, 2, 3])
var sum = 0
for i in 0..3 {
    sum += l[i] + count_of(l) + (l.last() else 0)
}
println(sum)
""")
        for flags in ([], ["--checked"], ["--release"]):
            with self.subTest(flags=flags):
                self.assertEqual(self.invoke("run", *flags, "main.pylos").stdout, b"24\n")

    def test_optimized_checks_leave_the_text_in_a_loop(self):
        # A text can hold what the C code of the loop holds, such as the name of a variable.
        texts = [f"(v{n}) v{n} a{n} (*a{n}) list{n} sure{n} same{n} pyf_{n} " for n in range(12)]
        self.source.write_text("own l = List.from([1, 2, 3])\n" + "".join(f"""let word{n} = arg({n})
var sum{n} = 0
for i in 0..len(l) {{
    if word{n} == "{text}" {{ sum{n} += l[i] }}
}}
print(sum{n}, " ")
""" for n, text in enumerate(texts)))
        for flags in ([], ["--checked"], ["--release"]):
            with self.subTest(flags=flags):
                self.assertEqual(self.invoke("run", *flags, "main.pylos", *texts).stdout, b"6 " * 12)

    def test_optimized_checks_keep_a_wild_read_that_nothing_uses(self):
        # The C compiler would leave out a read without a use, and with it the report.
        cases = ["let p = data(alloc(int, 4)); let _ = p[far]",
                 "let p = data(alloc(int, 4)); for i in 0..3 { let x = p[far + i] }",
                 "let p = data(alloc(Pair, 1)); let r = p[far]; println(r.a * 0)",
                 "let p = null as *int; let _ = *p",
                 "let p = data(alloc(int, 4)); var x = p[far]; x = 3; println(x)",
                 "let p = low as *Rec; let x = p.b",
                 "let p = low as *Rec; println(p.few[2] * 0)",
                 "let p = low as *Rec; let _ = second(p)",
                 "let p = low as *Rec; ignore(p.b)",
                 "let p = low as *Rec; if p.b == 1 { }",
                 "let s = view(low as *int, 5); let x = s[1]",
                 "let s = view(low as *int, 5); for x in s { }",
                 "let s = text(view(low as *byte, 5)); let x = s[1]",
                 "let p = low as *Rec; let n = len(p.few)",
                 "let p = low as *Rec; let q = &p.b; println(q == null)",
                 "let p = low as *Rec; p.b = said()",
                 "let p = low as *Rec; println(p.few[said() + 5])"]
        self.source.write_text("""struct Pair { a int, b int }
struct Rec { a int, b int, few [4]int }
fn second(p *Rec) -> int => p.b
fn ignore(n int) { }
fn said() -> int {
    println("said")
    return 1
}
let far = 1000000000000000
let low = 64
""" + "".join(f'if arg(0) == "{i}" {{ {case} }}\n' for i, case in enumerate(cases)) + 'println("end")\n')
        self.invoke("fmt", "main.pylos")
        self.invoke("build", "--checked", "main.pylos", "-o", "main")
        for i, case in enumerate(cases):
            with self.subTest(case=case):
                plain = self.invoke("run", "main.pylos", str(i), status={0: "", 1: "", -signal.SIGSEGV: "", 128 + signal.SIGSEGV: ""})
                checked = self.started(self.root / "main", str(i))
                said, told = re.sub(rb"\n  called from .*", b"", plain.stderr), checked.stderr
                if "alloc(" in case:
                    # Where the heap is differs from run to run, and arm64 reports that address.
                    said, told = (re.sub(rb" at 0x[0-9a-f]+", b" at 0x", report) for report in (said, told))
                self.assertEqual((checked.returncode, checked.stdout, told), (plain.returncode, plain.stdout, said))
                self.assertEqual(plain.returncode == 0, case.startswith("let p = low as *Rec; let n") or "q = &" in case)

    def same_wild_reports(self, shapes):
        """Run each shape with p at a small address, far from a block and far from a constant. The
        default run stops each at its line, and so has to the optimized one."""
        origins = ["(63 + argc() - 1) as *S", "&data(alloc(S, 2))[1000000000000]", "&(data(\"some text\") as *S)[1000000000000]"]
        code = """extern fn memset(p *byte, c i32, n int) -> *byte
extern fn strlen(p *byte) -> int
struct S { x int, y int, few [4]int, name str }
struct W { o ?int }
enum E { No, Num(n ?int) }
fn both(a *S, b *S) {
    a.x = 1
    b.y = 2
}
fn take(n ?int) { }
fn give(p *S) -> ?int { return p.x }
"""
        for i, shape in enumerate(shapes):
            code += f"fn work{i}(p *S, k int) {{\nvar s = S {{ x: 1, y: 2, few: [1, 2, 3, 4], name: \"n\" }}\nvar acc = k\n{shape}\nprintln(acc, s.x)\n}}\n"
        code += 'let k = arg(1).to_int() else 0\nprintln("go", k)\n'
        code += "".join(f'if arg(0) == "{i}.{j}" {{ work{i}({origin}, k) }}\n' for i in range(len(shapes)) for j, origin in enumerate(origins))
        self.source.write_text(code)
        self.invoke("fmt", "main.pylos")
        self.invoke("build", "--checked", "main.pylos", "-o", "main")
        for i, shape in enumerate(shapes):
            for j, origin in enumerate(origins):
                with self.subTest(shape=shape, origin=origin):
                    args = [f"{i}.{j}", "3"]
                    plain = self.invoke("run", "main.pylos", *args, status=dict.fromkeys((-signal.SIGSEGV, -signal.SIGBUS), ""))
                    checked = self.started(self.root / "main", *args)
                    told, at = [], []
                    for report in (plain.stderr, checked.stderr):
                        # A copy or comparison can be a call into C in one and not in the other, and
                        # start with another part of the value.
                        report = re.sub(rb"\n  called from .*", b"", report)
                        report = re.sub(rb"( in C code, often for .* its own|\. Run it with --sanitize to find the cause)", b"", report)
                        address = re.search(rb" at 0x([0-9a-f]+)", report)
                        at.append(int(address[1], 16) if address else None)
                        told.append(re.sub(rb" at 0x[0-9a-f]+", b" at 0x", report))
                    self.assertIn(b"invalid memory access", told[0])
                    # For an address that no program can have, x86-64 gives one signal or the other,
                    # depending on the register that the C compiler took.
                    self.assertIn(checked.returncode, (-signal.SIGSEGV, -signal.SIGBUS))
                    self.assertEqual((checked.stdout, told[1]), (plain.stdout, told[0]))
                    if j == 0:
                        # At a small address both runs name a byte of the same value. Which byte is
                        # up to the C compiler: the hash of a short text reads three of its bytes in
                        # one expression, and GCC for arm64 reads the middle one first. No value here
                        # is larger than an S, which has 64 bytes.
                        self.assertNotIn(None, at, (plain.stderr, checked.stderr))
                        self.assertLess(abs(at[1] - at[0]), 64, (plain.stderr, checked.stderr))

    def test_optimized_checks_stop_a_copy_that_runs_past_a_variable(self):
        # Clang knows the variable, and would make the copy from what it knows of it.
        uses = ["let _ = memcpy(data(big), &x as *byte, 10000000)", "let _ = memmove(data(big), &r.b as *byte, 10000000)", "println(len(clone(view(&x, len(big)))))"]
        self.source.write_text("""extern fn memcpy(to *byte, from *byte, n int) -> *byte
extern fn memmove(to *byte, from *byte, n int) -> *byte
struct R { a int, b int }
fn main() {
    var x = 5
    var r = R { a: 1, b: 2 }
    let big = alloc(byte, 10000000)
    println("go")
    match arg(0) {
""" + "".join(f'        "{i}" => {{ {use} }}\n' for i, use in enumerate(uses)) + '        _ => println("none")\n    }\n    println("end")\n}\n')
        self.invoke("fmt", "main.pylos")
        for compiler in ["cc"] + ["clang"] * bool(shutil.which("clang")):
            self.invoke("build", "--checked", "main.pylos", "-o", "main", CC=compiler)
            for i, use in enumerate(uses):
                with self.subTest(use=use, compiler=compiler):
                    plain = self.invoke("run", "main.pylos", str(i), status=dict.fromkeys((-signal.SIGSEGV, -signal.SIGBUS), ""))
                    checked = self.started(self.root / "main", str(i))
                    said, told = (re.search(rb"main\.pylos:\d+: runtime error: invalid memory access", report) for report in (plain.stderr, checked.stderr))
                    self.assertTrue(said, plain)
                    self.assertEqual((checked.stdout, told and told[0]), (plain.stdout, said[0]))

    def test_optimized_checks_name_the_line_of_a_wild_access(self):
        # The C compiler may move an access away from the note of its line, if it is let.
        self.same_wild_reports([
            "p.x = p.y + 1", "p.y = p.y + k", "p.x = 1\np.y = 2", "p.x = 1\np.x = 2", "p.x = 1\nprintln(p.x)", "println(k)\nif p.x > 0 { println(1) }\nprintln(p.y)",
            "for i in 0..k { acc += p.y + i }\nprintln(acc)", "for i in 0..3 { p.y = p.y + i }", "for i in 0..3 { p.x = i }\np.x = 7", "both(p, &s)", "both(&s, p)", "acc += s.y\nlet v = view(p, 3)\nv[1].x = k\nv[1].y = k",
            "s.x = 5\nacc += p.x\ns.x = 6\nacc += p.y", "let _ = memset(p as *byte, 0 as i32, 8)\np.x = 1", "acc += strlen(p as *byte)", "let q = &p.y\n*q = 1\nacc += p.x"])

    def test_optimized_checks_name_the_line_that_a_statement_starts_on(self):
        self.same_wild_reports([
            "let w = S {\nx: 1,\ny: p.x,\nfew: [1, 2, 3, 4],\nname: \"n\" }\nprintln(w.y)", "*p =\ns", "s =\n*p", "acc +=\np.y", "println(k,\np.x)", "both(\np,\n&s)", "take(\np.x)", "acc += strlen(\np as *byte)",
            "println(text(\nview(p as *byte, 3)).trim()\n.to_int() else 1)", "if k > 0 and\np.x > 1 { println(1) }", "if k < 0 or\nk < 1 or\np.x > 1 { println(1) }", "while k > 0 and\np.x > 1 { println(1) }",
            "acc = match k {\n0 => 1,\n3 => p.x,\n_ => 2\n}", "acc += match k {\n0 => 1,\n_ => 2\n} + p.x", "match k {\n0 => println(0),\n_ => println(k,\np.x)\n}", "for x in\nview(p, 2) { acc += x.x }"])
        # The report of an error in the library names the call, and the one of an earlier free its own line.
        self.source.write_text("""fn both(a int, b int) -> int => a + b
own xs = List.from([1, 2])
let old = alloc(int, 2)
if argc() > 1 { free(old) }
match arg(0) {
    "0" => println(both(1,
        xs.remove(7))),
    "1" => println(both(1,
        old[1])),
    _ => println(both(
        2, both(3,
            old[0])))
}
""")
        self.invoke("build", "--checked", "main.pylos", "-o", "main")
        for args in (["0"], ["1", "x"], ["2", "x"]):
            plain, checked = self.invoke("run", "main.pylos", *args, status=1), self.started(self.root / "main", *args)
            self.assertEqual((checked.returncode, checked.stdout, checked.stderr), (1, plain.stdout, plain.stderr))

    def test_optimized_checks_name_the_line_of_a_record_that_runs_out_of_memory(self):
        # Such a record starts in memory that is in use, so the place of its first byte says little.
        self.source.write_text("""extern fn strlen(s *byte) -> int
extern fn mmap(at *byte, size int, prot i32, flags i32, fd i32, off int) -> *byte
extern fn munmap(at *byte, size int) -> i32
struct Huge { a [10000000]int }
struct Part { a int, b int, c int }
fn edge() -> *byte {
    let p = mmap(null, 1048576, 3 as i32, 34 as i32, -1 as i32, 0)
    let _ = munmap(&view(p, 1048576)[524288], 524288)
    return &view(p, 1048576)[524280]
}
let one = alloc(byte, 16)
let two = alloc(byte, 16)
let p = data(one[..]) as *Huge
let q = data(two[..]) as *Huge
match arg(0) {
    "0" => { *p = *q }
    "1" => {
        println(strlen(data("ab\\0")))
        *p = *q
    }
    "2" => { let _ = *(edge() as *Part) }
    _ => {
        for _ in view(edge() as *Part, 1) { println(1) }
    }
}
println("end")
""")
        self.invoke("fmt", "main.pylos")
        self.invoke("build", "--checked", "main.pylos", "-o", "main")
        for case in range(4 if sys.platform == "linux" else 2):
            with self.subTest(case=case):
                plain = self.invoke("run", "main.pylos", str(case), status=dict.fromkeys((-signal.SIGSEGV, -signal.SIGBUS), ""))
                checked = self.started(self.root / "main", str(case))
                said, told = (re.search(rb"main\.pylos:\d+: runtime error: invalid memory access", report) for report in (plain.stderr, checked.stderr))
                self.assertTrue(said, plain)
                self.assertEqual((checked.stdout, told and told[0]), (plain.stdout, said[0]))

    def test_optimized_checks_name_the_line_of_wild_text(self):
        self.same_wild_reports([f"let t = text(view(p as *byte, 3))\nprintln(k)\n{use}" for use in (
            "println(t.to_int() else 1)", "let _ = t.to_int()", "println(t.to_float() else 1.0)", 'println(t == "abc")', 'let e = t < "abc"\nprintln(e)', "println(t)", "println(char(t[1]))", "println(t.trim())", "println(hash_of(t))")])

    def test_optimized_checks_stop_at_a_wild_read_for_an_optional(self):
        self.same_wild_reports(["let o ?int = p.x", "take(p.x)", "let _ = give(p)", "let w = W { o: p.x }", "var o ?int = none\no = p.x", "let e = E.Num(p.x)", "let a [1]?int = [p.x]", "let o ?S = *p", "let v = view(p, 3)\nlet o ?int = v[1].y"])

    def test_optimized_checks_stop_at_a_wild_change_of_nothing(self):
        self.same_wild_reports([f"{place} {change}" for place in ("p.x", "*(p as *int)", "p.few[1]", "p.few[k]", "view(p as *int, 5)[2]") for change in ("+= 0", "*= 1", "|= 0", "&= -1", "-= 0", "^= 0")] + ["p.x = p.x"])

    def test_optimized_checks_stop_at_a_write_to_a_constant(self):
        # The memory can be read, so only the write itself stops the program.
        shapes = ["p[0] = 'x'\np[0] = 'y'", "p[0] = 'x'\nprintln(1)", "*q += 1", "*q += 1\n*q = 3"]
        self.source.write_text('let p = data("a constant")\nlet q = p as *i32\n' + "".join(f'if arg(0) == "{i}" {{\n{shape}\n}}\n' for i, shape in enumerate(shapes)) + 'println("end")\n')
        self.invoke("fmt", "main.pylos")
        self.invoke("build", "--checked", "main.pylos", "-o", "main")
        for i, shape in enumerate(shapes):
            with self.subTest(shape=shape):
                plain = self.invoke("run", "main.pylos", str(i), status={sign * number + base: "" for number in (signal.SIGSEGV, signal.SIGBUS) for sign, base in ((-1, 0), (1, 128))})
                checked = self.started(self.root / "main", str(i))
                said, told = (re.search(rb"main\.pylos:\d+: runtime error: invalid memory access", report) for report in (plain.stderr, checked.stderr))
                self.assertTrue(said, plain)
                self.assertEqual((checked.stdout, told and told[0]), (plain.stdout, said[0]))

    def test_optimized_checks_see_what_another_thread_frees(self):
        # The loop calls nothing, so only the other thread can free what it reads.
        self.source.write_text("""extern fn usleep(us u32) -> i32
fn read(xs []int, to []int) {
    while true {
        for i in 0..len(xs) {
            to[0] = (to[0] + xs[i]) % 7
        }
    }
}
let xs = alloc(int, 100000)
let to = alloc(int, 1)
let t = spawn read(xs, to)
usleep(50000)
free(xs)
join(t)
""")
        self.assertEqual(self.invoke("run", "--checked", "main.pylos", status=1).stderr,
                         b"main.pylos:5: runtime error: use of freed memory\n  800000 bytes allocated at main.pylos:9, freed at main.pylos:13\n")

    def test_checked_builds(self):
        for command in ("run", "build", "test"):
            for other in ("--release", "--debug", "--sanitize"):
                for flags in ((other, "--checked"), ("--checked", other)):
                    error = self.invoke(command, *flags, "main.pylos", status=1).stderr
                    self.assertIn(f"choose --checked or {other}\n".encode(), error)
        self.assertIn(b"unknown option '--checked'", self.invoke("check", "--checked", "main.pylos", status=1).stderr)
        self.source.write_text("""fn main() {
    let a = alloc(int, 3)
    println(a[0])
}
test "leaky" {
    let a = alloc(int, 3)
    a[0] = 1
}
test "stale" {
    let a = alloc(int, 3)
    if len(a) == 3 { free(a) }
    a[0] = 1
}
""")
        # check rejects a certain use after a free, so the free stands under a condition and only the run can tell.
        leak = b"main.pylos:2: leak: 24 bytes in 1 block, never freed\n"
        self.assertEqual(self.invoke("run", "--checked", "main.pylos").stderr, b"")
        self.assertEqual(self.invoke("run", "--checked", "--leaks", "main.pylos", status=1).stderr, leak)
        self.assertIn(b"use of freed memory", self.invoke("--checked", "-e", "let a = alloc(int, 1)", "-e", "if len(a) == 1 { free(a) }", "-e", "println(a[0])", status=1).stderr)
        # Each kind of program has its own place in the cache.
        self.assertEqual(self.invoke("run", "--release", "main.pylos").stderr, b"")
        self.assertEqual(self.invoke("run", "--leaks", "main.pylos", status=1).stderr, leak)
        self.assertEqual(self.invoke("test", "--checked", "main.pylos", status=1).stdout, b"""leaked: leaky
  main.pylos:6: leak: 24 bytes in 1 block, never freed
failed: stale
  main.pylos:12: use of freed memory
  24 bytes allocated at main.pylos:10, freed at main.pylos:11
0 passed, 1 failed, 1 leaked
""")

    def test_checked_runs_accept_correct_programs(self):
        self.source.write_text("""import "std/io"
import "std/list"
import "std/map"
import "std/text"
extern fn strdup(s *byte) -> *byte
extern fn realloc(p *byte, n uint) -> *byte
extern fn memcpy(to *byte, from *byte, n uint) -> *byte
extern fn byte.free(p *byte)
fn grow(xs *List[int]) -> int {
    xs.push(5)
    return len(xs)
}
var xs List[int] = List.new()
xs.push(1)
xs[0] = grow(&xs) // the target is evaluated after the value
xs.push(xs[0])
let kept = xs.view()
xs[1] = 7 // a change of an element moves nothing
xs.pop()
println(kept[0], " ", kept[1])
for x in xs { // a loop that ends with its change is fine
    if x == 7 {
        xs.push(x)
        break
    }
}
for i in 0..len(xs) {
    xs.push(xs[i])
}
println(len(xs))
var fixed List[int] = List.new() // reserved storage stays where it is
fixed.reserve(8)
fixed.push(1)
let first = &fixed[0]
fixed.push(2)
println(*first)
var b = Builder.new()
b.add("ab")
b.add(b.view(), b.view()[1..])
b.add_byte(b.view()[0])
println(b.view())
var m Map[str, int] = Map.new()
*m.at("a") += 1
*m.at("b") += *m.at("a")
println(*m.at("b"))
let kept_entry = m.at("b") // stays while other keys are removed
m.remove("a")
m.set("b", 5)
println(*kept_entry)
for i in 0..100 { m.set("abcdefghij"[i % 10..i % 10 + 1], i) }
for e in m { // a loop may remove keys
    if e.value % 2 == 0 { m.remove(e.key) }
}
var small Map[byte, bool] = Map.new()
for i in 0..200 { small.set(i as byte, true); small.remove((i / 2) as byte) }
println(len(m), " ", len(small))
m.clear()
m.set("a", 1)
m.free()
small.free()
let p = alloc(int, 4)
let end = &data(p)[4] // the address past the end, only to compare
var q = data(p)
var n = 0
while q != end {
    n += 1
    q = &q[1]
}
println(n)
let bytes = alloc(byte, 4)
memcpy(data(bytes[4..]), data(bytes), 0 as uint) // nothing to copy
let c = strdup(data("hello\\0")) // memory from C goes back to C
println(text(view(c, 5)))
free(c)
let larger = realloc(data(bytes), 100 as uint) // and Pylos memory never does
join(spawn byte.free(larger))
let big = alloc(byte, 1000000)
big[999999] = 'x'
println(big[999999] as int, " ", io_env("HOME") == none)
""")
        result = self.invoke("main.pylos")
        self.assertEqual(result.stdout, b"2 7\n6\n1\nababba\n1\n5\n5 100\n4\nhello\n120 false\n")
        self.assertEqual(result.stderr, b"")
        self.assertEqual(self.invoke("run", "--release", "main.pylos").stdout, result.stdout)

    def test_checked_runs_reuse_memory_beside_blocks_that_stay(self):
        self.source.write_text("""extern fn memset(p *byte, c i32, n uint) -> *byte
let n = 8000
let kept = alloc([]int, n)
for i in 0..n {
    let size = 60000 - i % 7 * 9000
    let passing = alloc(byte, size)
    for x in [passing[0], passing[size / 2], passing[size - 1]] { assert(x == 0) }
    memset(data(passing), 1, size as uint)
    kept[i] = alloc(int, i % 7 + 1)
    kept[i][i % 7] = i
    free(passing)
}
for i in 0..n { assert(kept[i][i % 7] == i) }
""")
        self.invoke("main.pylos")
        pid = os.posix_spawn(PYLOS, [PYLOS, str(self.source)], {**os.environ, "PYLOS_CACHE": str(self.cache.parent)})
        _, status, usage = os.wait4(pid, 0)
        self.assertEqual(status, 0)
        self.assertLess(usage.ru_maxrss * (1 if sys.platform == "darwin" else 1024), 160 << 20)

    def test_a_limit_on_memory_leaves_large_blocks_checked(self):
        self.source.write_text("""for i in 0..4000 { free(alloc(byte, 200000)) }
let late = alloc(byte, 200000)
if len(late) > 0 { free(late) }
println(late[0] as int)""")
        # Linux counts what a program may write, also after it is given back.
        limited = self.invoke("-c", 'ulimit -d 1000000; exec "$0" main.pylos', PYLOS, exe="/bin/sh", status=1)
        self.assertIn(b"main.pylos:4: runtime error: use of freed memory", limited.stderr)

    def test_checked_runs_find_writes_just_past_a_block(self):
        cases = [
            ("let s = alloc(int, 3)\ndata(s)[3] = 0", "access outside allocated memory", 2, "past the end of its memory\n  24 bytes allocated at main.pylos:1\n"),
            ("let s = alloc(byte, 1)\nprintln(data(s)[8] as int)", "access outside allocated memory", 2, "1 bytes allocated at main.pylos:1\n"),
            ("let s = alloc(byte, 13)\ndata(s)[13] = 7\nfree(s)", "write past the end of allocated memory", 3, "13 bytes allocated at main.pylos:1. The write came earlier"),
            ("let s = alloc(int, 0)\nprintln(data(s)[0])", "access outside allocated memory", 2, "0 bytes allocated"),
            ("let s = alloc(byte, 0)\nmemset(data(s), 0, 0)\nfree(s)", None, 0, ""),
            ("let s = alloc(byte, 0)\nmemset(data(s), 7, 1)\nfree(s)", "write past the end of allocated memory", 3, "0 bytes allocated"),
            ("let s = alloc(byte, 1000001)\ndata(s)[1000001] = 7\nfree(s)", "write past the end of allocated memory", 3, "1000001 bytes"),
            ('import "std/list"\nvar xs List[byte] = List.new()\nxs.reserve(5)\nxs.push(1)\nmemset(data(xs[..]), 1, 6)\nxs.reserve(50)',
             "write past the end of allocated memory", 6, "5 bytes allocated at main.pylos:3 by List.reserve"),
            ("let s = alloc(byte, 3)\nrealloc(data(s), 30)\n// a change without a write is fine", None, 0, ""),
            ("let s = alloc(byte, 3)\nmemset(data(s), 1, 4)\nrealloc(data(s), 30)", "write past the end of allocated memory", 3, "3 bytes allocated"),
            # Nothing frees this one, so the search for leaks finds it.
            ("let s = alloc(byte, 13)\ndata(s)[13] = 7", "write past the end of allocated memory", 1, "13 bytes allocated at main.pylos:1"),
            # A block without room to spare is found through the block after it, whatever was written.
            ("let s = alloc(byte, 16)\nlet t = alloc(byte, 16)\nmemset(data(s), 1, 17)\nfree(t)\nfree(s)",
             "write past the end of allocated memory", 4, "16 bytes allocated at main.pylos:1. The write came earlier"),
            ("let s = alloc(byte, 32)\nlet t = alloc(byte, 32)\nmemset(data(s), 0, 33)\nfree(s)\nfree(t)",
             "write past the end of allocated memory", 5, "32 bytes allocated at main.pylos:1, freed at main.pylos:4. The write came earlier"),
            ("let s = alloc(byte, 32)\nlet t = alloc(byte, 32)\nmemset(data(s), 9, 48)\nrealloc(data(t), 40)",
             "write past the end of allocated memory", 4, "32 bytes allocated at main.pylos:1. The write came earlier"),
        ]
        extern = "\nextern fn memset(p *byte, c i32, n uint) -> *byte\nextern fn realloc(p *byte, n uint) -> *byte"
        for code, message, line, detail in cases:
            with self.subTest(code=code):
                self.source.write_text(code + extern)
                result = self.invoke("run", *["--leaks"] * (line == 1), "main.pylos", status=int(message is not None))
                error = result.stderr.decode()
                if message is None:
                    self.assertEqual(error, "")
                    continue
                self.assertIn(f"main.pylos:{line}: runtime error: {message}", error)
                self.assertIn(detail, error)
        self.source.write_text('test "past" {\n    let s = alloc(byte, 13)\n    data(s)[13] = 7\n}')
        self.assertIn(b"main.pylos:2: write past the end of allocated memory", self.invoke("test", "main.pylos", status=1).stdout)

    @unittest.skipUnless(sys.platform == "linux", "macOS does not limit the address space")
    def test_threads_start_under_a_limit_on_addresses(self):
        import resource
        self.source.write_text("""fn wait_here(n int) { sleep(n as float) }
fn nothing() {}
fn begin(n int) -> thread {
    return spawn wait_here(n)
}
var count = 60
var seconds = 1
if arg(0) == "many" { count = 100000; seconds = 30 }
join(spawn nothing())
let threads = alloc(thread, count)
for i in 0..count {
    threads[i] = begin(seconds)
}
for t in threads { join(t) }
println("done")
""")
        limit = lambda: resource.setrlimit(resource.RLIMIT_AS, (2_000_000_000, 2_000_000_000))
        for mode in ("--debug", "--release"):
            self.invoke("build", mode, "main.pylos")
            # The few all run at once, which is when glibc gives each a heap of its own.
            for kind, status in (("few", 0), ("many", 1)):
                with self.subTest(mode=mode, kind=kind):
                    result = subprocess.run([self.root / "build/main", kind], capture_output=True, preexec_fn=limit, timeout=45)
                    self.assertEqual(result.returncode, status, result.stderr)
                    if status:
                        self.assertRegex(result.stderr, b"^main.pylos:4: runtime error: cannot start a thread: ")
                    else:
                        self.assertEqual(result.stdout, b"done\n")
        # A limit with room for many large stacks leaves a thread its deep calls.
        self.source.write_text("fn down(n int) -> int {\n    if n == 0 { return 0 }\n    return 1 + down(n - 1)\n}\n"
                               "fn work(out *int) { *out = down(400000) }\nvar got = 0\njoin(spawn work(&got))\nprintln(got)")
        self.invoke("build", "--debug", "main.pylos")
        roomy = lambda: resource.setrlimit(resource.RLIMIT_AS, (16_000_000_000, 16_000_000_000))
        result = subprocess.run([self.root / "build/main"], capture_output=True, preexec_fn=roomy, timeout=45)
        self.assertEqual((result.returncode, result.stdout), (0, b"400000\n"), result.stderr)

    def test_a_second_join_is_reported(self):
        self.source.write_text("fn f(n int) { sleep(n as float) }\nlet t = spawn f(0)\njoin(t)\njoin(t)")
        limits = ["true"] + ["ulimit -v 4000000"] * (sys.platform == "linux")
        for mode in ((), ("--debug",), ("--release",), ("--sanitize",)):
            for limit in limits[:1] if "--sanitize" in mode else limits:
                with self.subTest(mode=mode, limit=limit):
                    self.invoke("run", *mode, "main.pylos", status=1)
                    result = self.invoke("-c", limit + ' && exec "$0" "$@"', PYLOS, "run", *mode, "main.pylos", exe="/bin/sh", status=1)
                    self.assertIn(b"main.pylos:4: runtime error: the thread was joined before", result.stderr)

    def test_a_second_join_through_a_copy_is_reported_after_other_threads(self):
        # A sanitizer stops a second pthread_join in its own words, so the program must not get that far.
        self.source.write_text("fn f(n int) { sleep(n as float) }\nlet ts = alloc(thread, 40)\nfor i in 0..40 { ts[i] = spawn f(0) }\n"
                               "for i in 0..40 { join(ts[i]) }\nlet t = spawn f(0)\nlet copy = t\njoin(t)\njoin(copy)")
        for mode in ((), ("--sanitize",)):
            with self.subTest(mode=mode):
                result = self.invoke("run", *mode, "main.pylos", status=1)
                self.assertEqual(result.stderr, b"main.pylos:8: runtime error: the thread was joined before. Join each one once\n")

    @unittest.skipUnless(platform.libc_ver()[0] == "glibc", "only there join keeps threads")
    def test_a_second_join_is_reported_at_its_line_in_every_mode(self):
        work = "fn work(n int) { assert(n >= 0) }\n"
        slow = "fn slow() {\n    sleep(0.3)\n    println(\"slow thread ends\")\n}\n"
        joiner = "fn joiner(t thread) {\n    join(t)\n}\n"
        programs = {
            "twice": (5, "let t = spawn work(1)\njoin(t)\nprintln(\"once\")\njoin(t)\n"),
            # The system has given the handle of the first thread to the second by then.
            "reuse": (10, slow + "let t = spawn work(1)\njoin(t)\nlet u = spawn slow()\nprintln(\"once\")\njoin(t)\njoin(u)\n"),
            # Here it is the address of memory of the program.
            "remap": (8, "var ts List[thread] = List.new()\nfor i in 0..40 { ts.push(spawn work(i)) }\nfor t in ts { join(t) }\nvar keep List[[]int] = List.new()\n"
                         "for i in 0..64 { let block = alloc(int, 1 << 18); for j in 0..len(block) { block[j] = 7 }; keep.push(block) }\n"
                         "println(\"once\")\nfor t in ts { join(t) }\n"),
            "record": (6, "struct Job { t thread }\nlet t = spawn work(1)\nlet job = Job { t: t }\njoin(t); println(\"once\")\njoin(job.t)\n"),
            "list": (6, "var ts List[thread] = List.new()\nts.push(spawn work(1))\nlet t = ts[0]\njoin(ts[0]); println(\"once\")\njoin(t)\n"),
            "map": (6, "var m Map[int, thread] = Map.new()\nm.set(1, spawn work(1))\nlet t = m.get(1) else die(\"none\")\njoin(t); println(\"once\")\nif let again = m.get(1) { join(again) }\n"),
            "in a thread": (3, joiner + "let t = spawn work(1)\njoin(t)\nprintln(\"once\")\njoin(spawn joiner(t))\n"),
            "after a thread": (8, joiner + "let t = spawn work(1)\njoin(spawn joiner(t))\nprintln(\"once\")\njoin(t)\n"),
        }
        for name, (line, code) in programs.items():
            self.source.write_text(work + code)
            found = f"main.pylos:{line}: runtime error: the thread was joined before. Join each one once\n".encode()
            for mode in ((), ("run", "--checked"), ("run", "--release"), ("run", "--sanitize"), ("run", "--leaks"), ("build",), ("build", "--checked"), ("build", "--sanitize")):
                with self.subTest(name, mode=mode):
                    if mode[:1] == ("build",):
                        self.invoke(*mode, "main.pylos", "-o", "main")
                        result = subprocess.run([self.root / "main"], cwd=self.root, capture_output=True, timeout=45)
                        self.assertEqual(result.returncode, 1)
                    else:
                        result = self.invoke(*mode, "main.pylos", status=1)
                    self.assertEqual(result.stdout, b"once\n")
                    # A debug run also says what called a function.
                    self.assertEqual(result.stderr.split(b"  called from")[0], found)
        self.source.write_text(work + 'test "t" {\n    let t = spawn work(1)\n    join(t)\n    join(spawn work(2))\n    join(t)\n}\n')
        for mode in ((), ("--release",), ("--sanitize",), ("--checked",)):
            with self.subTest("test", mode=mode):
                result = self.invoke("test", *mode, "main.pylos", status=1)
                self.assertIn(b"main.pylos:6: the thread was joined before. Join each one once", result.stdout + result.stderr)

    @unittest.skipUnless(platform.libc_ver()[0] == "glibc", "only there join keeps threads")
    def test_joins_at_once_and_of_many_threads(self):
        # Of two joins at once one waits, and the other is told at once.
        self.source.write_text("fn work() { sleep(0.0001) }\nfn joiner(t thread) {\n    join(t)\n}\nlet t = spawn work()\nlet u = spawn joiner(t)\njoin(t)\njoin(u)\nprintln(\"end\")\n")
        self.invoke("build", "main.pylos", "-o", "main")
        for _ in range(200):
            result = subprocess.run([self.root / "main"], capture_output=True, text=True, timeout=45)
            self.assertEqual((result.returncode, result.stdout), (1, ""))
            self.assertRegex(result.stderr, r"^main.pylos:[37]: runtime error: the thread was joined before. Join each one once\n$")
        # One after another, and many that run together, joined in any order. Then the first again.
        self.source.write_text("""fn work(out *int) { *out += 1 }
fn wait(go *int, out *int) {
    while *go == 0 { sleep(0.02) }
    *out += 1
}
let count = arg(1).to_int() else 1
let out = alloc(int, count)
let ts = alloc(thread, count)
var at = 0
if arg(0) == "after" {
    for i in 0..count {
        ts[i] = spawn work(&out[i])
        join(ts[i])
        at = max(i - 60, 0)
    }
} else {
    var go = 0
    for i in 0..count { ts[i] = spawn wait(&go, &out[i]) }
    go = 1
    for i in 0..count {
        at = match arg(0) {
            "order" => i
            "reverse" => count - 1 - i
            _ => i * 1009 % count
        }
        join(ts[at])
    }
}
for n in out { assert(n == 1) }
println("joined")
join(ts[at])
""")
        together = (("order", 2000), ("reverse", 2000), ("random", 2000))
        for flags, runs in (((), (("after", 10000), *together)), (("--debug",), together[2:])):
            self.invoke("build", *flags, "main.pylos", "-o", "main")
            for order, count in runs:
                with self.subTest(order, flags=flags):
                    result = subprocess.run([self.root / "main", order, str(count)], capture_output=True, text=True, timeout=120)
                    self.assertEqual((result.returncode, result.stdout), (1, "joined\n"), result.stderr)
                    self.assertIn("main.pylos:31: runtime error: the thread was joined before", result.stderr)
        # A program from build keeps the last 64 joined threads, and so nobody gets their handles.
        self.source.write_text("""fn work() {}
let t = spawn work()
join(t)
for i in 0..63 {
    let u = spawn work()
    assert(not same(t, u))
    join(u)
}
println("joined")
let last = spawn work()
join(t)
join(last)
extern fn pthread_equal(t thread, u thread) -> i32
fn same(t thread, u thread) -> bool => pthread_equal(t, u) != 0
""")
        for flags in ((), ("--release",), ("--checked",), ("--sanitize",)):
            with self.subTest("kept", flags=flags):
                self.invoke("build", *flags, "main.pylos", "-o", "main")
                result = subprocess.run([self.root / "main"], cwd=self.root, capture_output=True, text=True, timeout=45)
                self.assertEqual((result.stdout, result.stderr), ("joined\n", "main.pylos:11: runtime error: the thread was joined before. Join each one once\n"))
        # Those in the way of a new thread are given back.
        self.source.write_text("fn work(n *int) { *n += 1 }\nvar n = 0\nfor i in 0..300 { join(spawn work(&n)) }\nprintln(n)\n")
        self.invoke("build", "main.pylos", "-o", "main")
        if sys.platform == "linux":
            for size in (400 << 20, 1 << 30, 20 << 30):
                with self.subTest("limit", size=size):
                    result = subprocess.run([self.root / "main"], capture_output=True, text=True, timeout=45,
                                            preexec_fn=lambda: resource.setrlimit(resource.RLIMIT_AS, (size, size)))
                    self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "300\n", ""))

    @unittest.skipUnless(platform.libc_ver()[0] == "glibc", "only there join keeps threads")
    def test_a_thread_is_the_pthread_t_of_c(self):
        (self.root / "helper.c").write_text("""#define _GNU_SOURCE
#include <pthread.h>
#include <stdint.h>
#include <stdlib.h>
#include <sys/wait.h>
#include <unistd.h>
static pthread_t last;
static long ended;
static int64_t show(pthread_t t) { return pthread_equal(t, last) ? 1 : 0; }
static void *work(void *p) { usleep(1000); return p; }
static void *slow(void *p) { usleep(100000); __atomic_add_fetch(&ended, 1, __ATOMIC_SEQ_CST); return p; }
pthread_t start_one(void) { pthread_create(&last, 0, work, 0); return last; }
pthread_t last_one(void) { return last; }
pthread_t no_one(void) { return 0; }
void keep(pthread_t t) { last = t; }
void fill(pthread_t *t) { pthread_create(t, 0, work, 0); }
struct pair { pthread_t t; int64_t n; };
struct pair make(void) { struct pair p = {0, 7}; pthread_create(&p.t, 0, work, 0); return p; }
int64_t same_direct(pthread_t t) { return show(t); }
int64_t same_pointer(pthread_t *t) { return show(*t); }
int64_t same_slice(pthread_t *t, int64_t n) { return n == 2 && show(t[0]) && show(t[1]); }
int64_t same_record(struct pair p) { return p.n == 3 && show(p.t); }
int64_t alive(pthread_t t) { return pthread_kill(t, 0); }
int64_t name(pthread_t t) {
#ifdef __linux__
    return pthread_setname_np(t, "w");
#else
    return t != pthread_self();
#endif
}
void c_join(pthread_t t) { pthread_join(t, 0); }
void quit(void) { pthread_exit(0); }
int64_t split(void) { return fork(); }
int64_t await(void) { int status; wait(&status); return status; }
// The end of a thread, as a library of C sees it. It takes a second round.
static pthread_key_t key;
static __thread int left;
static void bye(void *p) {
    if (left-- > 0) { pthread_setspecific(key, p); return; }
    usleep(20000);
    __atomic_add_fetch(&ended, 1, __ATOMIC_SEQ_CST);
}
void mark(void) { if (!key) pthread_key_create(&key, bye); left = 1; pthread_setspecific(key, &left); }
int64_t ends(void) { return __atomic_load_n(&ended, __ATOMIC_SEQ_CST); }
// A thread of C with the handle of an old one, where the system gives it out again.
pthread_t again(pthread_t old) {
    pthread_t t[8];
    pthread_attr_t a;
    pthread_attr_init(&a);
    pthread_attr_setstacksize(&a, (size_t)1 << 28);
    pthread_create(t, &a, slow, 0);
    return t[0];
}
""")
        cc = os.environ.get("CC", "cc")
        subprocess.run([*cc.split(), "-shared", "-fPIC", "helper.c", "-o", "helper.so", "-lpthread"], cwd=self.root, check=True)
        script = self.root / "cc-helper"
        script.write_text(f'#!/bin/sh\ncase " $* " in\n*" -c "* | *" --version "*) exec {cc} "$@" ;;\nesac\nexec {cc} "$@" {self.root}/helper.so\n')
        script.chmod(0o755)
        head = """struct Pair { t thread, n int }
extern fn start_one() -> thread
extern fn last_one() -> thread
extern fn no_one() -> thread
extern fn keep(t thread)
extern fn fill(t *thread)
extern fn make() -> Pair
extern fn same_direct(t thread) -> int
extern fn same_pointer(t *thread) -> int
extern fn same_slice(t []thread) -> int
extern fn same_record(p Pair) -> int
extern fn alive(t thread) -> int
extern fn name(t thread) -> int
extern fn c_join(t thread)
extern fn quit()
extern fn split() -> int
extern fn await() -> int
extern fn mark()
extern fn ends() -> int
extern fn again(old thread) -> thread
extern fn pthread_self() -> thread
fn quick(n *int) { *n += 1 }
fn later() { sleep(0.1) }
fn joiner(t thread) {
    join(t)
}
fn mine(t *thread) {
    *t = pthread_self()
    keep(*t)
    sleep(0.03)
    assert(name(pthread_self()) == 0 and alive(pthread_self()) == 0)
}
fn marked() { mark() }
fn leaves(n *int) {
    *n += 1
    quit()
    *n += 100
}
var n = 0
"""
        first = head.count("\n") + 1
        before = "the thread was joined before. Join each one once"
        programs = {
            "started by C": (None, "for i in 0..30 { join(start_one()) }\nlet t = start_one()\nassert(alive(t) == 0)\njoin(t)\n"),
            "written by C": (None, "var t = spawn quick(&n)\njoin(t)\nfill(&t)\njoin(t)\n"),
            "in a record of C": (None, "let p = make()\nassert(p.n == 7)\njoin(p.t)\n"),
            "read by C": (None, "var t = spawn later()\nkeep(t)\nvar two = [t, t]\nassert(same_direct(t) == 1)\nassert(same_pointer(&t) == 1)\nassert(same_slice(two[..]) == 1)\n"
                                "assert(same_record(Pair { t: t, n: 3 }) == 1)\njoin(t)\n"),
            "named in a join": (None, "var t = no_one()\nfor i in 0..5 { join(spawn mine(&t)) }\n"),
            "asked in a join": (None, "let t = spawn later()\nlet w = spawn joiner(t)\nsleep(0.03)\nassert(alive(t) == 0)\njoin(w)\n"),
            "ended by C": (None, "join(spawn leaves(&n))\nassert(n == 1)\n"),
            "the end in C": (None, "for i in 0..5 {\n    join(spawn marked())\n    assert(ends() == i + 1)\n}\n"),
            "joined by C, then of C": (None, "let t = spawn quick(&n)\nc_join(t)\njoin(again(t))\nassert(ends() == 1)\n"),
            "in a new process": (None, "for i in 0..20 { join(spawn quick(&n)) }\nlet t = spawn later()\nif split() == 0 {\n    for i in 0..80 { join(spawn quick(&n)) }\n    exit(if n == 100 { 0 } else { 3 })\n}\n"
                                       "assert(await() == 0)\njoin(t)\njoin(spawn quick(&n))\n"),
            "its name joined": ((3, before), "var t = no_one()\njoin(spawn mine(&t))\nprintln(0); join(t)\n"),
            "kept by C": ((5, before), "var t = no_one()\nlet s = spawn mine(&t)\nsleep(0.02)\njoin(last_one())\nprintln(0); join(s)\n"),
            "during a join": ((4, before), "let t = spawn later()\nlet w = spawn joiner(t)\nsleep(0.03)\nprintln(0); join(t)\njoin(w)\n"),
            "itself": ((1, "Resource deadlock avoided"), "println(0); join(pthread_self())\n"),
            "none": ((1, "this thread was never started. Join what spawn returned"), "println(0); join(no_one())\n"),
        }
        if sys.platform == "linux":
            programs["joined by C"] = ((3, before), "let t = spawn quick(&n)\nc_join(t)\nprintln(0); join(t)\n")
        for name, (report, code) in programs.items():
            self.source.write_text(head + code + ("" if report else "println(0)\n"))
            for mode in ((), ("run", "--release"), ("run", "--sanitize"), ("run", "--leaks"), ("run", "--checked"), ("build",)):
                with self.subTest(name, mode=mode):
                    if mode == ("build",):
                        self.invoke("build", "main.pylos", "-o", "main", CC=str(script))
                        result = subprocess.run([self.root / "main"], cwd=self.root, capture_output=True, timeout=45)
                    else:
                        result = self.invoke(*mode, "main.pylos", status=1 if report else 0, CC=str(script))
                    line, text = report or (0, "")
                    self.assertEqual((result.stdout, result.stderr.decode()), (b"0\n", f"main.pylos:{first + line - 1}: runtime error: {text}\n" if report else ""))

    def test_a_join_of_an_empty_handle_is_reported(self):
        self.source.write_text("fn f() {}\nlet ts = alloc(thread, 2)\nts[0] = spawn f()\njoin(ts[0])\njoin(ts[1])")
        for mode in ("--debug", "--release"):
            with self.subTest(mode=mode):
                error = self.invoke("run", mode, "main.pylos", status=1).stderr
                self.assertIn(b"main.pylos:5: runtime error: this thread was never started. Join what spawn returned", error)

    @unittest.skipUnless(sys.platform == "linux", "only the Linux linkers name the program's bounds")
    def test_checked_runs_name_a_free_of_static_text(self):
        self.source.write_text("""extern fn realloc(p *byte, n uint) -> *byte
struct Bad { message str }
fn bad() -> Bad => Bad { message: "odd" }
let b = bad()
if arg(0) == "free" {
    free(b.message)
} else {
    realloc(data(b.message), 9)
}""")
        for op, line in (("free", 6), ("realloc", 8)):
            with self.subTest(op=op):
                error = self.invoke("main.pylos", op, status=1).stderr.decode()
                self.assertIn(f"main.pylos:{line}: runtime error: free of memory that was not allocated, such as a string literal", error)

    def test_a_nan_prints_the_same_with_every_c_compiler(self):
        self.source.write_text('let z = 0.0\nprintln(z / z, " ", -(z / z), " ", fixed(z / z, 1), " ", fixed(-(z / z), 1))')
        for compiler in filter(shutil.which, ("cc", "gcc", "clang")):
            for mode in ("--debug", "--release"):
                with self.subTest(compiler=compiler, mode=mode):
                    self.assertEqual(self.invoke("run", mode, "main.pylos", CC=compiler).stdout, b"nan nan nan nan\n")

    def test_checked_runs_follow_memory_of_arenas(self):
        self.source.write_text("""struct Named { s str, xs []int }
fn make() -> Named {
    arena {
        let made = Named { s: concat("a", 1), xs: alloc(int, 3) }
        return made
    }
}
fn keep(out *[]int, xs []int) { *out = xs }
fn drop(xs []int) { free(xs) }
fn many(out *[]int) { arena { keep(out, alloc(int, 1000000)) } }
let op = arg(0)
if op == "read" { println(make().s) }
if op == "write" { let made = make(); made.xs[1] = 2 }
if op == "free" { let made = make(); free(made.xs) }
if op == "view" {
    var kept []int = []
    arena {
        let xs = alloc(int, 100)
        keep(&kept, xs[4..])
    }
    println(kept[1])
}
if op == "large" { var kept []int = []; many(&kept); println(kept[500000]) }
if op == "inside" { arena { let xs = alloc(int, 1); if op != "" { free(xs) }; println(xs[0]) } }
if op == "twice" { arena { let xs = alloc(int, 1); if op != "" { free(xs) }; free(xs) } }
if op == "inner" { arena { let xs = alloc(int, 1); if op != "" { arena { free(xs) } }; println(xs[0]) } }
if op == "thread" { arena { let xs = alloc(int, 1); join(spawn drop(xs)) } }
if op == "past" {
    arena {
        let bytes = alloc(byte, 5)
        data(bytes)[6] = 1 as byte
    }
}
""")
        ended = "use of memory from an arena that ended\n  {} bytes allocated at main.pylos:{}, released when the arena that began at main.pylos:{} ended\n"
        needless = "  It is memory of an arena, which releases it at the end, so it needs no free\n"
        cases = {
            "read": (12, ended.format(3, 4, 3)),
            "write": (13, ended.format(24, 4, 3)),
            "free": (14, ended.format(24, 4, 3).replace("use of", "free of")),
            "view": (21, ended.format(800, 18, 17)),
            "large": (23, ended.format(8000000, 10, 10)),
            "inside": (24, "use of freed memory\n  8 bytes allocated at main.pylos:24, freed at main.pylos:24\n" + needless),
            "twice": (25, "second free of the same memory\n  8 bytes allocated at main.pylos:25, freed at main.pylos:25\n" + needless),
            "inner": (26, "use of freed memory\n"),
            "thread": (9, "free of memory from an arena of another thread\n  8 bytes allocated at main.pylos:27\n  That arena began at main.pylos:27\n"),
            "past": (29, "write past the end of allocated memory\n  5 bytes allocated at main.pylos:30. The write came earlier\n"),
        }
        for op, (line, message) in cases.items():
            with self.subTest(op=op):
                self.assertIn(f"main.pylos:{line}: runtime error: {message}", self.invoke("main.pylos", op, status=1).stderr.decode())
                # The others only stay in the memory that they own.
                if op not in ("thread", "past"):
                    stopped = 134 if sys.platform == "darwin" else 1
                    error = self.invoke("run", "--sanitize", "main.pylos", op, status=stopped).stderr
                    self.assertIn(b"use-after-poison", error)
                    self.assertIn(b"main.pylos:%d" % line, error)

    def test_memory_that_a_resize_gives_back_to_an_arena_is_zeroed_again(self):
        self.source.write_text("""import "std/list"
extern fn realloc(p *byte, n uint) -> *byte
fn filled(n int) -> []byte { let a = alloc(byte, n); fill(a, 7 as byte); return a }
fn used(bytes []byte) -> int { var n = 0; for x in bytes { n += (x != 0) as int }; return n }
arena {
    let p = realloc(data(filled(1000)), 16)
    let b = alloc(byte, 1000)
    println(used(b), " ", p[0] as int)
}
arena { realloc(data(filled(1000)), 16) }
arena { println(used(alloc(byte, 40000))) }
arena {
    let p = realloc(data(filled(1000)), 16)
    arena { println(used(alloc(byte, 1000))) }
    println(used(alloc(byte, 2000)), " ", p[15] as int)
}
""")
        for mode in ([], ["run", "--release"], ["run", "--sanitize"]):
            with self.subTest(mode=mode):
                self.assertEqual(self.invoke(*mode, "main.pylos").stdout, b"0 7\n0\n0\n0 7\n")

    def test_a_resize_after_an_arena_ended_names_its_line(self):
        self.source.write_text("""extern fn realloc(p *byte, n uint) -> *byte
fn keep(out *[]byte, xs []byte) { *out = xs }
var kept []byte = []
arena { keep(&kept, alloc(byte, 10)) }
let p =
    realloc(data(kept), 20)
""")
        self.assertIn(b"main.pylos:6: runtime error: free of memory from an arena that ended", self.invoke("main.pylos", status=1).stderr)
        for mode in ("--release", "--sanitize"):
            with self.subTest(mode=mode):
                error = self.invoke("run", mode, "main.pylos", status=1).stderr
                self.assertIn(b"main.pylos:6: runtime error: resize of memory from an arena that ended, or that another thread runs\n", error)

    def test_a_collection_does_not_outgrow_its_arena(self):
        self.source.write_text("""import "std/list"
fn push(xs *List[int]) { xs.push(1) }
fn made(n int) -> List[int] {
    arena {
        var xs List[int] = List.new()
        for i in 0..n { push(&xs) }
        return xs
    }
}
let op = arg(0)
var xs List[int] = List.new()
if op == "full" { xs = made(8); xs.push(1) }
if op == "room" { xs = made(7); xs.push(1) }
if op == "items" { arena { let lists = alloc(List[int], 2); join(spawn push(&lists[1])) } }
if op == "thread" { arena { var ys = made(0); join(spawn push(&ys)) } }
if op == "lent" { arena { var ys List[int] = List.new(); ys.push(1); let v = ys[..]; join(spawn push(&ys)); println(v[0], len(ys), ys[1]) } }
""")
        # A change that fits in the storage is fine from any thread, also when a view was taken.
        for mode in (("run",), ("run", "--release"), ("run", "--sanitize")):
            with self.subTest(mode=mode):
                self.assertEqual(self.invoke(*mode, "main.pylos", "lent").stdout, b"121\n")
        ended = "growth of a collection whose arena ended, in _grow (<std/list>:53)\n  Make it outside of that arena, so that it can outlive it\n"
        thread = "growth of a collection in an arena of another thread, in _grow (<std/list>:53)\n  That arena began at main.pylos:{}. Only the thread that runs it can add to the collection\n  Fill one that this thread makes, or make this one outside of every arena\n"
        grown = (ended, thread.format(14), thread.format(15))
        for op, line, message in (("full", 12, grown[0]), ("items", 2, grown[1]), ("thread", 2, grown[2]),
                                  ("room", 13, "use of memory from an arena that ended")):
            with self.subTest(op=op):
                self.assertIn(f"main.pylos:{line}: runtime error: {message}", self.invoke("main.pylos", op, status=1).stderr.decode())
                if message in grown:
                    error = self.invoke("run", "--release", "main.pylos", op, status=1).stderr.decode()
                    self.assertRegex(error, r"^<std/list>:\d+: runtime error: growth of a List whose arena ended or runs on another thread\n"
                                            r"  It grew in List.push, insert or reserve, or Heap.push. pylos run without --release names the line\n"
                                            r"  If it ended, make the List outside of that arena, so that it can outlive it\n"
                                            r"  If another thread runs it, only that thread can add to the List\n$")
                    traced = self.invoke("run", "--sanitize", "main.pylos", op, status=1).stderr.decode()
                    self.assertIn(f"main.pylos:{line}: runtime error: growth of a List whose arena ended or runs on another thread, in _grow (<std/list>:53)\n  If it ended,", traced)

    def test_a_program_without_an_arena_does_not_pay_for_one(self):
        size = 'import "std/list"\nimport "std/map"\nimport "std/text"\nprintln(sizeof(List[int]), " ", sizeof(Map[int, int]), " ", sizeof(Builder))\n'
        self.source.write_text(size)
        self.assertEqual(self.invoke("main.pylos").stdout, b"24 56 24\n")
        code = self.invoke("emit-c", "main.pylos").stdout
        self.assertNotIn(b"f__home", code)
        self.assertNotIn(b"py_home_enter", code)
        self.source.write_text(size + "arena { alloc(int, 1)[0] = 1 }")
        self.assertEqual(self.invoke("main.pylos").stdout, b"32 64 32\n")

    def test_a_collection_grows_where_it_lies(self):
        self.source.write_text("""import "std/list"
import "std/map"
struct Group { name str, items List[int] }
var groups Map[int, List[int]] = Map.new()
let lists = alloc(List[int], 2)
let records = alloc(Group, 2)
var made List[Group] = List.new()
for round in 0..2 {
    arena {
        let scratch = alloc(int, 8)
        scratch[0] = round
        groups.at(round).push(scratch[0] + 100)
        lists[round].push(scratch[0] + 200)
        records[round].items.push(scratch[0] + 300)
        made.push(Group { name: "a", .. })
        made[round].items.push(scratch[0] + 400)
    }
    arena { fill(alloc(int, 1000), -5) }
}
for e in groups { println(e.key, " ", e.value[0]) }
for i in 0..2 { println(lists[i][0], " ", records[i].items[0], " ", made[i].items[0]) }
for i in 0..2 { groups.at(i).free(); lists[i].free(); records[i].items.free(); made[i].items.free() }
groups.free(); free(lists); free(records); made.free()
""")
        for mode in ([], ["run", "--leaks"], ["run", "--release"], ["run", "--sanitize"]):
            with self.subTest(mode=mode):
                self.assertEqual(self.invoke(*mode, "main.pylos").stdout, b"0 100\n1 101\n200 300 400\n201 301 401\n")
        self.invoke("build", "main.pylos", "-o", "main")
        self.assertEqual(self.invoke(exe=self.root / "main").stdout, b"0 100\n1 101\n200 300 400\n201 301 401\n")

    def test_memory_known_to_leave_an_arena_is_rejected(self):
        head = """import "std/io"
import "std/json"
import "std/list"
import "std/map"
import "std/text"
struct Node { value int, next *Node, name str, names List[str] }
enum Part { Number(value int), Text(at int, text str) }
fn node() -> *Node => data(alloc(Node, 1))
fn use(xs []int) {}
fn both(xs []int, ys []int) {}
fn look(n Node) {}
fn Node.show(n Node, title str) {}
fn wait(ts *List[thread]) {}
fn point(p **Node, q *Node) { *p = q }
fn reset(xs *[]int) { *xs = [] }
"""
        returned = "cannot return memory of the arena, which is released when the block ends. Put the arena in the caller"
        def kept(place):
            return f"cannot keep memory of the arena in {place}, which outlives it. It is released when the block ends. "
        def stored(place):
            return kept(place).replace("keep", "store")
        def key(place):
            return (f"cannot store memory of the arena as a key of {place}, which outlives it. It is released when the block ends, "
                    f"and a new key stays in the map. Make the key before the arena, or make {place} in the arena")
        text = "Collect numbers in a List or text in a Builder that is made before the arena, or move the arena"
        rejected = [
            # Every way to make memory, and every view of it.
            ("fn f() -> []int { arena { return alloc(int, 1) } }", returned),
            ("fn f() -> str { arena { return concat(1) } }", returned),
            ("fn f() -> str { arena { return stdin() } }", returned),
            ("fn f() -> ?str { arena { return io_read(\"x\") } }", returned),
            ("fn f() -> ?str { arena { return io_read_line() } }", returned),
            ("fn f() -> ?[]str { arena { return io_list(\"x\") } }", returned),
            ("fn f() -> JsonDoc { arena { return json_parse(\"1\") } }", returned),
            ("fn f() -> str { arena { return \"a\".replace(\"a\", \"b\") } }", returned),
            ("fn f(m Map[int, int]) -> []MapEntry[int, int] { arena { return m.entries() } }", returned),
            ("fn f() -> Map[int, int] { arena { var m Map[int, int] = Map.new(); m.set(1, 2); return m } }", returned),
            ("fn f() -> Builder { arena { var b = Builder.new(); b.add(1); return b } }", returned),
            ("fn f() -> JsonWriter { arena { var w = JsonWriter.pretty(); w.add(1); return w } }", returned),
            ("fn f() -> List[int] { arena { var xs List[int] = List.new(); xs.push(1); return xs } }", returned),
            ("fn f() -> []int { arena { var xs List[int] = List.new(); xs.push(1); return xs[..] } }", returned),
            ("fn f() -> []int { arena { var xs List[int] = List.new(); xs.push(1); return xs.view() } }", returned),
            ("fn f() -> str { arena { var b = Builder.new(); b.add(1); return b.take() } }", returned),
            ("fn f() -> str { arena { var b = Builder.new(); b.add(1); return b.view().trim() } }", returned),
            ("fn f() -> str { arena { var w = JsonWriter.new(); w.add(1); return w.take() } }", returned),
            ("fn f() -> str { arena { let s = concat(1); let t = s[1..]; return t } }", returned),
            ("fn f() -> str { arena { return text(alloc(byte, 1)) } }", returned),
            ("fn f() -> *int { arena { let xs = alloc(int, 4); return &xs[1] } }", returned),
            ("fn f() -> *int { arena { let p = data(alloc(Node, 1)); return &p.value } }", returned),
            ("fn f() -> *byte { arena { return data(alloc(int, 4)) as *byte } }", returned),
            ("fn f() -> str { arena { let s = io_read(\"x\") else return \"\"; return s } }", returned),
            ("fn f() -> str { arena { if let s = io_read(\"x\") { return s }; return \"\" } }", returned),
            ("fn f() -> str { arena { let s = concat(1); arena { return s } } }", returned),
            ("fn f(xs []int) -> []int { arena { return clone(xs) } }", returned),
            # Each value that a match or an else can give.
            ("fn f(n int) -> str { arena { let s = concat(n); return match n { 1 => s, _ => \"\" } } }", returned),
            ("fn f(s str) -> str { arena { return match len(s) { 0 => s, _ => concat(1) } } }", returned),
            ("fn f(s str) -> str { arena { return match len(s) { 0 => s, _ => match s[0] { 'a' => \"\", _ => concat(s) } } } }", returned),
            ("fn f() -> str { arena { return io_read(\"x\") else \"\" } }", returned),
            ("fn f(s ?str) -> str { arena { return s else concat(1) } }", returned),
            ("fn f(s ?str) -> Node { arena { return Node { name: s else concat(1), .. } } }", returned),
            ("var s = \"\"\narena { s = io_read(\"x\") else \"\" }", kept("s") + text),
            ("var s = \"\"\narena { s = match argc() { 1 => \"\", _ => concat(1) } }", kept("s") + text),
            ("var xs List[str] = List.new()\narena { xs.push(io_read(\"x\") else \"\") }", stored("xs") + text),
            # What a literal takes along.
            ("var xs List[Node] = List.new()\narena { xs.push(Node { name: concat(1), .. }) }", stored("xs") + text),
            ("fn Node.before(a Node, b Node) -> bool => a.name < b.name\nvar h Heap[Node] = Heap.new()\narena { h.push(Node { name: concat(1), .. }) }", stored("h") + text),
            ("var h Heap[str] = Heap.new()\narena { h.push(match argc() { 1 => \"\", _ => concat(1) }) }", stored("h") + text),
            ("var xs List[Node] = List.new()\narena { let s = concat(1); xs.insert(0, Node { name: s[1..], .. }) }", stored("xs") + text),
            ("var n = Node { .. }\narena { n = Node { name: concat(1), .. } }", kept("n") + text),
            ("fn f(n *Node) { arena { *n = Node { name: concat(1), .. } } }", kept("*n") + text),
            ("var p = Part.Number(1)\narena { p = Part.Text(1, concat(1)) }", kept("p") + text),
            ("var m Map[int, Node] = Map.new()\narena { m.set(1, Node { name: concat(1), .. }) }", stored("m") + text),
            ("var xs List[[2]str] = List.new()\narena { xs.push([\"\", concat(1)]) }", stored("xs") + text),
            # The keys of a map.
            ("var m Map[str, int] = Map.new()\narena { m.set(concat(1), 2) }", key("m")),
            ("var m Map[str, int] = Map.new()\narena { *m.at(concat(1)) += 1 }", key("m")),
            ("var m Map[str, List[int]] = Map.new()\narena { m.at(concat(1)).push(1) }", key("m")),
            ("var m Map[str, int] = Map.new()\narena { let s = concat(1); for w in [s, \"b\"] { println(w) }; let p = m.at(s[..1]); *p = 1 }", key("m")),
            ("fn f(m *Map[str, int], s ?str) { arena { *m.at(s else concat(1)) = 1 } }", key("m")),
            ("arena { var m Map[str, int] = Map.new(); arena { m.set(concat(1), 2) } }", key("m")),
            # An owned value is handed to the caller, and so is what a record or a case takes.
            ("fn f() -> str { arena { own s = concat(1); return s } }", returned),
            ("fn f() -> str { arena { own s = concat(1); return s[1..] } }", returned),
            ("fn f() -> str { arena { own s = io_read(\"x\") else return \"\"; return s } }", returned),
            ("fn f() -> List[int] { arena { own xs List[int] = List.new(); xs.push(1); return xs } }", returned),
            ("fn f() -> Node { arena { own s = concat(1); return Node { name: s, .. } } }", returned),
            ("fn f() -> Node { arena { let name = concat(1); return Node { name, .. } } }", returned),
            ("fn f() -> Part { arena { own s = concat(1); return Part.Text(1, s) } }", returned),
            ("fn f() -> str { arena { own s = concat(1); arena { return s } } }", returned),
            # Assigned to a place from outside.
            ("var s = \"\"\narena { s = concat(1) }", kept("s") + text),
            ("var xs List[int] = List.new()\narena { var ys List[int] = List.new(); ys.push(1); xs = ys }", kept("xs") + "Make the List before the arena and fill it inside"),
            # The copy is empty, so filling it there would be right. The store is rejected all the same.
            ("var grid List[List[int]] = List.new()\ngrid.push(List.new())\narena { var row List[int] = List.new(); grid[0] = row; grid[0].push(1) }",
             kept("grid[0]") + "Make the List before the arena and fill it inside, or write grid[0] = List.new() and fill grid[0]"),
            ("var m Map[int, int] = Map.new()\narena { var n Map[int, int] = Map.new(); n.set(1, 2); m = n }", "Make the Map before"),
            ("var b = Builder.new()\narena { var c = Builder.new(); c.add(1); b = c }", "Make the Builder before"),
            ("var w = JsonWriter.new()\narena { var v = JsonWriter.new(); v.add(1); w = v }", "Make the JsonWriter before"),
            ("var s = \"\"\narena { s = io_read(\"x\") else { panic(\"x\") } }", kept("s")),
            ("var pair = [\"\"; 2]\narena { pair[1] = concat(1) }", kept("pair[1]")),
            ("let xs = alloc(str, 2)\narena { xs[1] = concat(1) }", kept("xs[1]")),
            ("let n = node()\narena { n.next = data(alloc(Node, 1)) }", kept("n.next")),
            ("let n = node()\narena { (*n).name = concat(1) }", kept("(*n).name")),
            ("own n = node()\narena { n.next = data(alloc(Node, 1)) }", kept("n.next")),
            ("var n = node()\narena { n.next = data(alloc(Node, 1)); n.name = \"a\" }", kept("n.next")),
            ("own xs = alloc(str, 2)\narena { xs[1] = concat(1) }", kept("xs[1]")),
            ("own xs List[str] = List.new()\narena { own s = concat(1); xs.push(s) }", "'s' is freed at the end of its block, and xs lasts longer"),
            ("own xs List[int] = List.new()\narena { xs = List.new() }", "keeps its first value"),
            ("fn f(out *str) { arena { *out = concat(1) } }", kept("*out")),
            ("fn f(n *Node) { arena { var xs List[str] = List.new(); n.names = xs } }", kept("n.names")),
            ("arena { var s = \"\"; arena { s = concat(1) } }", kept("s")),
            ("var m Map[int, str] = Map.new()\narena { *m.at(1) = concat(1) }", kept("*m.at(1)")),
            # Stored in a collection from outside.
            ("var xs List[str] = List.new()\narena { xs.push(concat(1)) }", stored("xs") + text),
            ("var xs List[str] = List.new()\narena { xs.insert(0, concat(1)) }", stored("xs")),
            ("var xs List[str] = List.new()\nxs.push(\"\")\narena { let s = concat(1); xs[0] = s[1..] }", kept("xs[0]")),
            ("var m Map[int, []int] = Map.new()\narena { m.set(1, alloc(int, 1)) }", stored("m")),
            ("var xs List[List[int]] = List.new()\narena { var ys List[int] = List.new(); ys.push(1); xs.push(ys) }", stored("xs") + "Make the List before"),
            ("fn f(xs *List[str]) { arena { xs.push(concat(1)) } }", stored("xs")),
            ("fn f(n *Node) { arena { n.names.push(concat(1)) } }", stored("n.names")),
            ("var m Map[int, List[str]] = Map.new()\narena { m.at(1).push(concat(1)) }", stored("m.at(1)")),
        ]
        for code, message in rejected:
            with self.subTest(code=code):
                self.check(head + code, message)
        accepted = [
            # Plain values, and an item or field, which can refer to anything.
            "fn f() -> int { arena { let xs = alloc(int, 1); return xs[0] } }",
            "fn f() -> int { arena { return len(concat(1)) } }",
            "fn f() -> bool { arena { let s = concat(1); return s == \"1\" } }",
            "fn f(s str) -> str { arena { let xs = alloc(str, 1); xs[0] = s; return xs[0] } }",
            "fn f(n *Node) -> *Node { arena { let p = data(alloc(Node, 1)); p.next = n; return p.next } }",
            "fn f() -> [2]int { arena { let xs = alloc([2]int, 1); return xs[0] } }",
            "fn f(name str) -> Node { arena { let s = concat(name); return Node { value: len(s), name, .. } } }",
            "fn f(s str) -> Part { arena { own t = concat(s); return Part.Text(len(t), s) } }",
            # An owned value from outside that is filled inside, and handed over there.
            "own xs List[int] = List.new()\narena { own ys = alloc(int, 1); xs.push(ys[0]) }",
            "fn f() -> List[int] { own xs List[int] = List.new(); arena { xs.push(1); return xs } }",
            "fn f() -> str { own s = concat(1); arena { own t = concat(2); return s } }",
            # A new collection has no memory yet. It gets that of the place it is stored in.
            "fn f() -> List[int] { arena { return List.new() } }",
            "var xs List[int] = List.new()\narena { xs = List.new(); xs.push(1) }",
            "fn f(n *Node) { arena { n.names = List.new() } }",
            "var xs List[List[int]] = List.new()\narena { xs.push(List.new()); xs[0].push(1) }",
            "var m Map[int, List[int]] = Map.new()\narena { m.set(1, List.new()); m.at(1).push(1) }",
            # Memory from outside.
            "fn f(s str) -> str { arena { let t = s[..]; return t.trim() } }",
            "fn f(b *Builder) -> str { arena { b.add(concat(1)); return b.take() } }",
            "fn f() -> str { let s = concat(1); arena { return s } }",
            "fn f() -> str { var b = Builder.new(); arena { b.add(1); return b.take() } }",
            "fn f() -> str { var b = Builder.new(); arena { b.add(1) }; return b.take() }",
            "fn f() -> List[int] { var xs List[int] = List.new(); arena { xs.push(1); return xs } }",
            # A variable that may have another value by then.
            "fn f(s str) -> str { arena { var t = concat(1); t = s; return t } }",
            "fn f(xs []int) -> []int { arena { var ys = alloc(int, 1); if len(xs) > 0 { ys = xs }; return ys } }",
            "fn f(xs []int) -> []int { arena { var ys = alloc(int, 1); reset(&ys); return ys } }",
            "fn f(a *Node) { var p = a; arena { p = node(); p.next = data(alloc(Node, 1)) } }",
            "fn f(a *Node) { var p = a; arena { point(&p, node()); p.next = data(alloc(Node, 1)) } }",
            "fn f(a *Node) { arena { a.next.next = data(alloc(Node, 1)) } }",
            # Places inside the block, or inside an outer one.
            "arena { var s = \"\"; s = concat(1); println(s) }",
            "arena { var xs List[str] = List.new(); xs.push(concat(1)); println(xs[0]) }",
            "arena { let s = concat(1); var t = \"\"; arena { t = s }; println(t) }",
            "arena { let s = concat(1); var xs List[str] = List.new(); arena { xs.push(s) }; println(xs[0]) }",
            "var s = \"\"\narena { let t = concat(1); s = \"a\"; println(s, t) }",
            "var xs List[int] = List.new()\narena { let ys = alloc(int, 1); xs.push(ys[0]) }",
            "let n = node()\narena { let s = concat(1); n.value = len(s) }",
            # A key that is only looked up, or that is not known to be new memory.
            "var m Map[str, int] = Map.new()\narena { println(m.get(concat(1)) else 0, m.has(concat(1))); m.remove(concat(1)) }",
            "var m Map[str, int] = Map.new()\narena { let s = concat(1); *m.at(\"a\") += len(s); m.set(\"b\", len(s)) }",
            "arena { var m Map[str, int] = Map.new(); m.set(concat(1), 2); *m.at(concat(1)) += 1 }",
            "fn f(s str) -> str { arena { let t = concat(1); return match len(t) { 0 => s, _ => \"\" } } }",
            "fn f(n Node) -> Node { arena { return Node { name: n.name, names: List.new(), .. } } }",
            # Another block says nothing about this one.
            "fn f(a *Node) { var p = a; arena { println(p.value) }; arena { p = node(); p.next = data(alloc(Node, 1)) } }",
        ]
        for code in accepted:
            with self.subTest(code=code):
                self.check(head + code)

    def test_a_mistake_with_an_owned_value_in_an_arena_has_one_message(self):
        head = """import "std/io"
fn show(s str) {}
fn made() -> ?str => concat(1)
"""
        returned = "cannot return memory of the arena"
        for code, message in (
            ("fn f() { arena { own s = concat(1); let t = spawn show(s) } }", "this thread uses 's'"),
            ("fn f() { arena { own s = concat(1); let t = spawn show(s); return } }", "this thread uses 's'"),
            ("fn f() { arena { if own s = made() { spawn show(s) } } }", "this thread uses 's'"),
            ("fn f() -> str { arena { if own s = io_read(\"x\") { return s } }; return \"\" }", returned),
            ("fn f() -> str { arena { own s = concat(1); return s } }", returned),
            ("fn f(n int) -> str { arena { own s = concat(1); return match n { 0 => \"\", _ => s } } }", returned),
            ("fn f() -> str { arena { own s = concat(1); return made() else s } }", returned),
            ("fn f() -> str { arena { { return concat(1) } } }", returned),
            ("fn f() { arena { own s = made() else \"none\" } }", "Write concat(\"none\")"),
        ):
            with self.subTest(code=code):
                self.source.write_text(head + code)
                result = self.invoke("check", "--json", "main.pylos", status=1)
                found = [d["message"] for d in json.loads(result.stdout)["diagnostics"]]
                self.assertEqual(len(found), 1)
                self.assertIn(message, found[0])

    def test_a_program_that_ends_in_an_arena_leaks_nothing(self):
        self.source.write_text("""import "std/text"
fn main() {
    {
        arena {
            own s = concat("x", argc())
            let n = match argc() { 1 => s.to_int() else panic("not a number"), _ => 5 }
            println(alloc(int, 9)[8] + n)
            arena { println(s.to_int() else die("no number: ", s)) }
        }
    }
}
""")
        for mode in (["--leaks"], ["--release"], ["--sanitize"]):
            with self.subTest(mode=mode):
                result = self.invoke("run", *mode, "main.pylos", status=1)
                self.assertEqual((result.stdout, result.stderr), (b"5\n", b"no number: x0\n"))
                result = self.invoke("run", *mode, "main.pylos", "a", status=1)
                self.assertIn(b"main.pylos:6: panic: not a number", result.stderr)
                self.assertNotIn(b"leak", result.stderr)

    def test_owned_library_results_are_known_to_arenas(self):
        # The comment before each public function says who frees its result.
        root = Path(__file__).resolve().parents[1]
        owned = set()
        for path in (root / "std").glob("*.pylos"):
            for comment, name in re.findall(r"((?://.*\n)+)fn ([\w.]+)", path.read_text()):
                if re.search(r"owned, so free|[Rr]elease it with free|free\(\) on the result", " ".join(comment.split("\n// "))):
                    owned.add(name)
        self.assertGreaterEqual(owned, {"clone", "io_read", "List.new", "json_parse", "Builder.take"})
        known = (root / "compiler/arena.pylos").read_text().split("fn allocates(")[1]
        self.assertLessEqual(owned, set(re.findall(r'"([\w.]+)"', known)))

    def test_owned_values_and_arenas_end_in_order(self):
        self.source.write_text("""import "std/list"
struct Tree { name str, parts List[str] }
fn Tree.free(t *Tree) { free(t.name); t.parts.free() }
fn name(t *Tree) { t.name = concat("late") }
let op = arg(0)
if op == "in" {
    arena {
        own t = Tree { name: concat("a"), parts: List.new() }
        t.parts.push(concat("b"))
        own s = concat("c")
        println(t.parts[0], s)
    }
}
if op == "out" {
    own t = Tree { name: concat("a"), parts: List.new() }
    arena {
        for i in 0..100 { t.parts.push("b") }
    }
    println(len(t.parts))
}
if op == "late" {
    own t = Tree { name: "", parts: List.new() }
    arena { name(&t) }
}
""")
        for mode in (["--leaks"], ["--release"], ["--sanitize"]):
            for op, printed in (("in", b"bc\n"), ("out", b"100\n")):
                with self.subTest(mode=mode, op=op):
                    self.assertEqual(self.invoke("run", *mode, "main.pylos", op).stdout, printed)
        # The value outlives the arena, but the text that a function put into it does not.
        error = self.invoke("main.pylos", "late", status=1).stderr.decode()
        self.assertIn("free of memory from an arena that ended\n  5 bytes allocated at main.pylos:4, released when the arena that began at main.pylos:23 ended", error)

    def test_arena_memory_is_never_a_leak(self):
        self.source.write_text("""extern fn realloc(p *byte, n uint) -> *byte
struct C {}
extern fn C.free(p *byte)
fn fill(n int) -> int {
    arena {
        let xs = alloc(int, n)
        var bytes = data(alloc(byte, 100))
        bytes[99] = 7
        alloc(byte, 100)[0] = 1
        bytes = realloc(bytes, 50000)
        let more = bytes[99] as int
        C.free(bytes)
        return len(xs) + more
    }
}
fn work() { println(fill(2)) }
test "kept" { assert(fill(5) == 12) }
test "leaky" { arena { join(spawn leak()) } }
fn leak() { alloc(int, 1)[0] = 1 }
fn main() {
    println(fill(1))
    arena { join(spawn work()) }
    arena {
        let outside = realloc(null, 8)
        C.free(outside)
    }
}
""")
        self.assertEqual(self.invoke("run", "--leaks", "main.pylos").stdout, b"8\n9\n")
        for mode in ("--debug", "--release", "--sanitize"):
            self.assertEqual(self.invoke("run", mode, "main.pylos", ASAN_OPTIONS="detect_leaks=1" if sys.platform == "linux" else "").stdout, b"8\n9\n")
        self.assertEqual(self.invoke("test", "main.pylos", status=1).stdout,
                         b"leaked: leaky\n  main.pylos:19: leak: 8 bytes in 1 block, never freed\n1 passed, 1 leaked\n")

    @unittest.skipUnless(sys.platform == "linux", "macOS does not limit the address space")
    def test_arenas_in_a_loop_keep_their_size(self):
        import resource
        self.source.write_text("""fn fill(i int) -> int {
    arena {
        let xs = alloc(int, 100)
        let large = alloc(byte, 30000 * (1 + i % 2))
        xs[99] = 1
        return xs[99] + large[29999] as int
    }
}
fn down(n int) -> int {
    if n == 0 { return 0 }
    arena { alloc(int, 1)[0] = n; return 1 + down(n - 1) }
}
var sum = 0
for i in 0..100000 { sum += fill(i) }
println(sum + down(1000))
arena {
    let large = alloc(int, 4000000)
    large[3999999] = 1
    println(large[3999999])
    if argc() > 0 { alloc(int, 300000000)[0] = 1 }
}
""")
        self.invoke("build", "main.pylos")
        for limit in (300_000_000, 2_000_000_000):
            with self.subTest(limit=limit):
                limited = lambda: resource.setrlimit(resource.RLIMIT_AS, (limit, limit))
                result = subprocess.run([self.root / "build/main"], capture_output=True, preexec_fn=limited, timeout=45)
                self.assertEqual((result.returncode, result.stdout), (0, b"101000\n1\n"), result.stderr)
                result = subprocess.run([self.root / "build/main", "x"], capture_output=True, preexec_fn=limited, timeout=45)
                self.assertEqual(result.returncode, 1)
                self.assertIn(b"main.pylos:20: runtime error: out of memory\n", result.stderr)
        # A checked run cannot reserve its range here, so it leaves the memory to C.
        limited = self.invoke("-c", 'ulimit -v 900000; exec "$0" main.pylos', PYLOS, exe="/bin/sh")
        self.assertEqual(limited.stdout, b"101000\n1\n")
        self.assertIn(b"does not check memory", limited.stderr)

    @unittest.skipUnless(sys.platform == "linux", "a limit on addresses")
    def test_a_collection_can_grow_in_an_arena_that_a_limit_sends_to_ordinary_memory(self):
        import resource
        limited = lambda: resource.setrlimit(resource.RLIMIT_AS, (200_000_000, 200_000_000))
        self.source.write_text("""import "std/list"
import "std/map"
import "std/text"
for _ in 0..2 {
    arena {
        var xs List[int] = List.new()
        for i in 0..2000000 { xs.push(i) }
        var sum = 0
        for x in xs { sum += x }
        println(sum)
    }
    arena {
        var b = Builder.new()
        for i in 0..2000000 { b.add("0123456789") }
        println(len(b))
    }
    arena {
        var m Map[int, int] = Map.new()
        for i in 0..500000 { m.set(i, i) }
        println(m.get(499999) else -1)
    }
}
""")
        self.invoke("build", "main.pylos")
        result = subprocess.run([self.root / "build/main"], capture_output=True, preexec_fn=limited, timeout=45)
        self.assertEqual((result.returncode, result.stdout), (0, b"1999999000000\n20000000\n499999\n" * 2), result.stderr)

    def test_a_copy_of_an_empty_collection_stays_where_the_first_one_is(self):
        # Declare one, read it, store the copy, free it.
        places = (
            ("var s List[int] = List.new()", "s", "s = t", "s.free()"),
            ("let base List[int] = List.new(); var s = base", "base", "s = t", "s.free()"),
            ("var r = R { .. }; let p = &r", "p.xs", "p.xs = t", "r.xs.free()"),
            ("let rs = alloc(R, 2)", "rs[1].xs", "rs[1].xs = t", "rs[1].xs.free(); free(rs)"),
            ("var a [2]List[int] = [List.new(); 2]", "a[1]", "a[1] = t", "a[1].free()"),
            ("let e = alloc(E, 1)", "e[0].xs", "e[0] = E.A(t)", "e[0].xs.free(); free(e)"),
            ("let o = alloc(O, 1); o[0].maybe = List.new()", "(o[0].maybe else panic(\"no\"))", "o[0].maybe = t",
             "var l = o[0].maybe else return; l.free(); free(o)"),
            ("var m Map[int, List[int]] = Map.new(); m.set(1, List.new())", "(m.get(1) else panic(\"no\"))", "m.set(1, t)", "m.at(1).free(); m.free()"),
            ("var ls List[List[int]] = List.new(); ls.push(List.new())", "ls.remove(0)", "ls.push(t)", "ls[0].free(); ls.free()"),
            ("let rs = alloc(R, 1)", "rs[0].xs", "for i in 0..len(rs) { rs[i].xs = t }", "rs[0].xs.free(); free(rs)"),
            ("var a = [R { .. }]", "a[0].xs", "for i in 0..len(a) { a[i].xs = t }", "a[0].xs.free()"),
            ("let k List[int] = List.new(); var ls = List.from([k])", "(ls.last() else panic(\"no\"))", "ls[0] = t", "ls[0].free(); ls.free()"),
            ("var h Heap[R] = Heap.new(); h.push(R { .. })", "(h.peek() else panic(\"no\")).xs", "h.pop(); h.push(R { n: 1, xs: t })",
             "var l = h.pop() else return; l.xs.free(); h.free()"),
        )
        ways = ("let k = #; let t = twice(k, v)", "var w = R { xs: #, .. }; w.xs.push(v); let t = w.xs", "let t = into(R { xs: #, .. }, v).xs", "var t = match v { 5 => #, _ => List.new() }; t.push(v)", "let t = nested(#, v)", "var t = if v == 5 { # } else { List.new() }; t.push(v)",
                "var t List[int] = List.new(); for k in [#] { t = add(k, v) }")
        code = """import "std/list"
import "std/map"
struct R { n int, xs List[int] }
fn R.before(a R, b R) -> bool => a.n < b.n
struct O { n int, maybe ?List[int] }
enum E { A(xs List[int]), B }
fn add(xs List[int], x int) -> List[int] { var c = xs; c.push(x); return c }
fn twice(xs List[int], x int) -> List[int] => add(xs, x)
fn into(r R, x int) -> R { var c = r; c.xs.push(x); return c }
fn nested(xs List[int], x int) -> List[int] { var out = xs; arena { var c = xs; let t = alloc(int, 2); t[0] = x; c.push(t[0]); out = c }; return out }
fn scribble() { arena { let z = alloc(int, 4000); for i in 0..4000 { z[i] = -7 } } }
"""
        # Optimizing them all takes the C compiler long, so that is a seventh of them, with
        # every place and every way.
        for mode, step in ((("run", "--leaks"), 1), (("run", "--release"), 7)):
            body = calls = ""
            for i, (make, read, store, free) in enumerate(places):
                for j, way in enumerate(ways):
                    if (i + j) % step:
                        continue
                    use = "let v = 5; " + way.replace("#", read) + "; " + store
                    check = f"var t = {read if i != 1 else 's'}; t.push(6); assert(len(t) == 2 and t[0] == 5 and t[1] == 6); {store}"
                    # Around the arena, where it needs a free, and in one around another.
                    body += f"fn out{i}_{j}() {{ {make}; arena {{ {use} }}; scribble(); {check}; {free} }}\n"
                    body += f"fn in{i}_{j}() {{ arena {{ {make}; arena {{ {use} }}; scribble(); {check} }} }}\n"
                    calls += f"out{i}_{j}(); in{i}_{j}()\n"
            self.source.write_text(code + body + "fn main() {\n" + calls + "println(1) }")
            with self.subTest(mode=mode):
                self.assertEqual(self.invoke(*mode, "main.pylos").stdout, b"1\n")

    def test_an_empty_collection_from_an_arena_does_not_tie_another_to_it(self):
        # Without storage, the place that lasts longer decides.
        self.source.write_text("""import "std/list"
struct R { n int, xs List[int] }
var out List[int] = List.new()
var rows List[R] = List.new()
arena {
    var none_yet R = R { .. }
    out = none_yet.xs
    rows.push(none_yet)
}
arena {
    out.push(1)
    rows[0].xs.push(2)
}
println(out[0], rows[0].xs[0])
out.free()
rows[0].xs.free()
rows.free()
""")
        for mode in (("run", "--leaks"), ("run", "--release"), ("run", "--sanitize")):
            with self.subTest(mode=mode):
                self.assertEqual(self.invoke(*mode, "main.pylos").stdout, b"12\n")

    @unittest.skipUnless(sys.platform == "linux", "a limit on the address space")
    def test_a_run_without_checks_reports_a_free_by_another_thread(self):
        # Under the limit, the memory comes from C. The arena would free it a second time.
        self.source.write_text("""extern fn realloc(p *byte, n uint) -> *byte
fn drop(xs []int) { free(xs) }
fn more(p *byte) { realloc(p, 100000) }
arena {
    let xs = alloc(int, 100)
    let ys = alloc(int, 100)
    free(ys)
    if arg(0) == "free" { join(spawn drop(xs)) }
    if arg(0) == "resize" { join(spawn more(data(xs) as *byte)) }
    if arg(0) == "own" { println(realloc(data(xs) as *byte, 100000)[99999] as int) }
}
""")
        for op, line in (("free", 2), ("resize", 3), ("own", 0)):
            for limit in ("unlimited", 900000):
                with self.subTest(op=op, limit=limit):
                    result = self.invoke("-c", f'ulimit -v {limit}; exec "$0" main.pylos {op}', PYLOS, exe="/bin/sh", status=int(line > 0))
                    self.assertEqual(b"does not check memory" in result.stderr, limit != "unlimited")
                    if line:
                        self.assertIn(f"main.pylos:{line}: runtime error: {op} of memory from an arena of another thread\n".encode(), result.stderr)
                        self.assertIn(b"  That arena began at main.pylos:4\n", result.stderr)

    def test_a_list_without_memory_in_an_arena_names_the_library(self):
        # The first storage of a list takes another way than a larger one.
        for code in ("xs.reserve(4000000000000)", "xs.push(1); xs.reserve(4000000000000)"):
            self.source.write_text("""import "std/list"
arena {
    var xs List[int] = List.new()
    """ + code + """
    println(len(xs))
}
""")
            for mode in ((), ("--release",)):
                with self.subTest(code=code, mode=mode):
                    result = self.invoke("run", *mode, "main.pylos", status=1)
                    self.assertRegex(result.stderr, rb"runtime error: out of memory")
                    self.assertRegex(result.stderr, rb"<std/list>:[1-9]")

    def test_an_arena_block_always_expands(self):
        for line, expected in (
            ("arena { println(1) }", "arena {\n    println(1)\n}\n"),
            ("arena\n{ println(1) }", "arena\n{\n    println(1)\n}\n"),
            ("arena { { println(1) } }", "arena {\n    {\n        println(1)\n    }\n}\n"),
            ("{ arena { println(1) } }", "{\n    arena {\n        println(1)\n    }\n}\n"),
            ("fn f() -> int { arena { return 1 } }", "fn f() -> int {\n    arena {\n        return 1\n    }\n}\n"),
            ("for i in 0..2 { arena { println(1) } }", "for i in 0..2 {\n    arena {\n        println(1)\n    }\n}\n"),
            ("if 1 < 2 { println(2) } else { arena { println(1) } }",
             "if 1 < 2 {\n    println(2)\n} else {\n    arena {\n        println(1)\n    }\n}\n"),
            ("match 1 { 1 => arena { println(1) }, _ => { arena { println(2) } }, }",
             "match 1 {\n    1 => arena {\n        println(1)\n    },\n    _ => {\n        arena {\n            println(2)\n        }\n    },\n}\n"),
            ("arena { if 1 < 2 { println(1) } }", "arena {\n    if 1 < 2 { println(1) }\n}\n"),
            # A record with that name stays as it was.
            ("struct arena { x int }\nfn f() -> arena { return arena { x: 1 } }", "struct arena { x int }\nfn f() -> arena { return arena { x: 1 } }\n"),
        ):
            with self.subTest(line=line):
                self.source.write_text(line)
                self.invoke("fmt", "main.pylos")
                self.assertEqual(self.source.read_text(), expected)
                self.invoke("check", "main.pylos")

    def test_many_arenas_that_run_at_once_share_their_memory(self):
        import resource
        self.source.write_text("""import "std/list"
fn down(n int) -> int {
    if n == 0 { return 0 }
    arena {
        let before = alloc(int, 3)
        before[0] = n
        let rest = down(n - 1)
        let after = alloc(int, 3)
        assert(before[0] == n and after[0] == 0)
        after[0] = rest
        return after[0] + 1
    }
}
println(down(100000) + down(100000))
arena {
    // The outer arena needs memory while an inner one runs, a little in each round.
    let lists = alloc(List[int], 20000)
    for round in 0..20000 {
        arena {
            let scratch = alloc(int, 100)
            scratch[99] = round
            for i in 0..9 { lists[round].push(scratch[99] + i) }
        }
    }
    for round in 0..20000 { assert(lists[round][8] == round + 8) }
}
""")
        self.invoke("build", "main.pylos")
        # Each arena once took 64 KiB of addresses and at least a page of memory.
        limited = lambda: resource.setrlimit(resource.RLIMIT_AS, (300_000_000, 300_000_000))
        result = subprocess.run([self.root / "build/main"], capture_output=True, preexec_fn=limited, timeout=45)
        self.assertEqual((result.returncode, result.stdout), (0, b"200000\n"), result.stderr)
        # A program that starts another passes its own peak on, and that of these tests grows with their number.
        start = "import os, sys; _, status, usage = os.wait4(os.posix_spawn(sys.argv[1], ['main'], os.environ), 0); print(status, usage.ru_maxrss)"
        result = subprocess.run([sys.executable, "-S", "-c", start, self.root / "build/main"], capture_output=True, text=True, timeout=45)
        status, peak = map(int, result.stdout.splitlines()[-1].split())
        self.assertEqual(status, 0)
        self.assertLess(peak * (1 if sys.platform == "darwin" else 1024), 60 << 20)

    def test_a_limit_on_addresses_leaves_room_beside_and_in_arenas(self):
        import resource
        limited = lambda: resource.setrlimit(resource.RLIMIT_AS, (1_000_000_000, 1_000_000_000))
        self.source.write_text("""import "std/list"
extern fn realloc(p *byte, n uint) -> *byte
fn fill_blocks(n int) -> int {
    arena {
        // More than the range of the arenas has room for, in small blocks and in large ones.
        var xs List[[]int] = List.new()
        var sum = 0
        for i in 0..n {
            let ys = alloc(int, 1 + i % 100 * (i % 100))
            ys[len(ys) - 1] = i
            xs.push(ys)
        }
        for i, ys in xs { sum += (ys[len(ys) - 1] == i and (i % 100 == 0 or ys[0] == 0 or len(ys) == 1)) as int }
        return sum
    }
}
arena { println(alloc(byte, 1)[0] as int) }
for _ in 0..3 {
    let b = alloc(byte, 800000000)
    println(b[len(b) - 1] as int)
    free(b)
    arena {
        let c = alloc(byte, 700000000)
        println(c[len(c) - 1] as int)
    }
    let lists = alloc(List[int], 1)
    arena {
        let d = alloc(byte, 300000000)
        d[7] = 1
        for i in 0..100 { lists[0].push(i) }
        println(realloc(data(d), 400000000)[7] as int)
        free(d)
    }
    assert(lists[0][99] == 99)
    lists[0].free()
    free(lists)
    println(fill_blocks(12000))
}
""")
        self.invoke("build", "main.pylos")
        result = subprocess.run([self.root / "build/main"], capture_output=True, preexec_fn=limited, timeout=45)
        self.assertEqual((result.returncode, result.stdout), (0, b"0\n" + b"0\n0\n1\n12000\n" * 3), result.stderr)

    def test_arena_is_only_a_word_before_a_block(self):
        self.script("""fn arena(n int) -> int => n
fn go(arena []int) -> int {
    arena[0] = 4
    return arena[0]
}
println(arena(1), go([1]))
arena(2)
arena { println(arena(3)) }
""", b"14\n3\n")
        self.check("enum arena { One, Two }\nlet x = arena.One\nif x == arena.Two { println(1) }")
        self.check("struct A { arena int }\nvar a = A { arena: 1 }\na.arena += 1\nprintln(a.arena)")
        self.check("var arena = 1\narena = 2\narena += 1\nif arena > 2 { println(arena) }\nfor arena in 0..2 { println(arena) }")
        self.check("struct arena[T] { x T }\nlet a = arena { x: 1 }\nprintln(a.x)")
        self.check("arena\n\n// Later.\n{ println(1) }")
        self.check("arena {\n    println(1)\n", "never closed")
        self.check("arena { println(1) } else { }", "expected")
        self.check("fn f() -> int {\n    arena { println(1) }\n}", "must return int on every path")
        self.check("fn f() -> int {\n    arena { return 1 }\n    println(1)\n}", "unreachable statement")
        self.check("arena { break }", "loop control outside a loop")
        self.check("arena { let x = 1 }\nprintln(x)", "unknown name 'x'")

    def test_checked_memory_is_shared_by_threads(self):
        self.source.write_text("""struct Job {
    slots [][]int,
    out []int,
    at int
}
fn churn(job *Job) {
    for i in 0..60000 {
        let old = job.slots[i % 16]
        free(old)
        let fresh = alloc(int, 1 + i % 300)
        fresh[i % 300] = i
        job.slots[i % 16] = fresh
    }
    job.out[job.at] = job.slots[0][59984 % 300]
}
fn forever() {
    while true { sleep(1.0) }
}
fn drop(a []int, go []int) {
    while go[0] == 0 {}
    free(a)
}
fn show(s str, long str, go []int) {
    while go[0] == 0 {}
    println(long, s)
}
let op = arg(0)
let slots = alloc([]int, 16 * 4)
let out = alloc(int, 4)
let jobs = alloc(Job, 4)
let threads = alloc(thread, 4)
if op == "churn" {
    for i in 0..4 {
        jobs[i] = Job { slots: slots[i * 16..][..16], out: out, at: i }
        threads[i] = spawn churn(&jobs[i])
    }
    for t in threads {
        join(t)
    }
    for s in slots {
        free(s)
    }
}
if op == "race" {
    let shared = alloc(int, 1)
    threads[0] = spawn drop(shared, out)
    threads[1] = spawn drop(shared, out)
    sleep(0.001); out[0] = 1
    join(threads[0]); join(threads[1])
}
if op == "print" { // the report must not wait for a thread that prints
    let s = concat("a", "b")
    let long = text(alloc(byte, 400))
    if len(s) > 0 { free(s) }
    threads[0] = spawn show(s, long, out)
    threads[1] = spawn show(s, long, out)
    sleep(0.001); out[0] = 1
    join(threads[0]); join(threads[1])
}
if op == "loose" {
    let lost = alloc(int, 1)
    let t = spawn forever()
}
free(threads); free(jobs)
println(out[0], out[3])
free(slots); free(out)
""")
        # Memory freed by another thread is no leak, and neither is anything while one still runs.
        self.assertEqual(self.invoke("run", "--leaks", "main.pylos", "churn").stdout, b"5998459984\n")
        self.assertEqual(self.invoke("run", "--leaks", "main.pylos", "loose").stdout, b"00\n")
        for op, line, problem in (("race", 21, "second free of the same memory"), ("print", 25, "use of freed memory")) * 10:
            err = self.invoke("main.pylos", op, status=1).stderr.decode()
            self.assertEqual(err.count("runtime error"), 1)
            self.assertIn(f"main.pylos:{line}: runtime error: {problem}", err)

    def test_leaks_fail_tests_and_runs_that_ask(self):
        self.source.write_text("""import "std/list"
fn make() -> []int => alloc(int, 5)
fn main() -> int {
    let kept = make()
    if argc() > 0 {
        free(kept)
    }
    return argc() / 2
}
test "clean" {
    free(make())
}
test "leaky" {
    var xs List[int] = List.new()
    xs.push(1)
    make()
    make()
}
test "after" {
    free(make())
}
""")
        result = self.invoke("test", "main.pylos", status=1)
        self.assertEqual(result.stdout, b"""leaked: leaky
  main.pylos:15: leak: 64 bytes in 1 block allocated by List.push, never freed
  main.pylos:2: leak: 80 bytes in 2 blocks, never freed
2 passed, 1 leaked
""")
        self.assertEqual(self.invoke("test", "--release", "main.pylos").stdout.splitlines()[-1], b"3 passed")
        # A script may leave its memory to the exit.
        self.assertEqual(self.invoke("main.pylos").stderr, b"")
        self.assertEqual(self.invoke("run", "--leaks", "main.pylos", status=1).stderr,
                         b"main.pylos:2: leak: 40 bytes in 1 block, never freed\n")
        self.invoke("run", "--leaks", "main.pylos", "x")
        self.assertEqual(self.invoke("run", "--leaks", "main.pylos", "x", "y", status=1).stderr, b"")
        for mode in ("--release", "--sanitize"):
            self.assertIn(b"--leaks needs an ordinary run", self.invoke("run", "--leaks", mode, "main.pylos", status=1).stderr)
        # A status of its own does not hide a leak.
        self.source.write_text("fn main() -> int {\n    let kept = alloc(int, 5)\n    return 2\n}\n")
        self.invoke("main.pylos", status=2)
        self.assertEqual(self.invoke("run", "--leaks", "main.pylos", status=1).stderr,
                         b"main.pylos:2: leak: 40 bytes in 1 block, never freed\n")

    def test_only_reached_code_is_compiled(self):
        self.source.write_text("""extern fn nowhere_at_all(n int) -> int
enum Shape { Dot, Box(w int) }
enum Color { Red, Green }
struct Row { n int, s str }
struct Lost { a [3]Row }
const LIMIT = 10
const UNUSED = "never"
const TABLE = [Row { n: 1, s: "x" }, Row { n: LIMIT, s: "y" }]
fn unused() -> int => nowhere_at_all(1)
fn also_unused(x Lost) -> int => unused() + len(UNUSED)
fn older(a Row, b Row) -> bool => rank(a) > rank(b)
fn rank(r Row) -> int => r.n
fn work(n *int) { *n = helper(*n) }
fn helper(n int) -> int => n + LIMIT
struct Held { p []int }
fn Held.free(h *Held) { released() ; free(h.p) }
fn released() { println("freed") }
fn main() {
    var rows = TABLE
    sort_by(rows[..], older)
    var n = 1
    join(spawn work(&n))
    own h = Held { p: alloc(int, 2) }
    println(rows[0].n, " ", n, " ", Shape.Dot == Shape.Dot, " ", Color.Red)
}
test "one" { assert(helper(1) == 11) }
""")
        modes = (["run"], ["run", "--release"], ["run", "--sanitize"])
        for mode in modes:
            # Nothing calls nowhere_at_all, so the linker does not look for it. The compiler
            # reaches the others through sort_by, spawn, own and a print.
            self.assertEqual(self.invoke(*mode, "main.pylos").stdout, b"10 11 true Red\nfreed\n")
        self.assertEqual(self.invoke("test", "main.pylos").stdout, b"1 passed\n")
        found = self.invoke("emit-c", "main.pylos").stdout.decode()
        for name in ("older", "rank", "work", "helper", "released", "TABLE", "Held_free"):
            self.assertRegex(found, rf"py[fc]_(\d+_)?{name}\b")
        for name in ("nowhere_at_all", "unused", "also_unused", "UNUSED", "Builder_add", "List_push"):
            self.assertNotRegex(found, rf"py[fc]_(\d+_)?{name}\b")
        # The checker still reads all of it.
        self.check("fn unused() -> int => \"a\"\nprintln(1)", "expected int, found str")
        # Working out a constant can stop the program, so it stays.
        self.source.write_text("const N = 7 % 0\nprintln(1)")
        self.assertEqual(self.invoke("main.pylos", status=1).stderr, b"main.pylos:1: runtime error: division by zero\n")

    def test_a_search_for_leaks_runs_the_same_program(self):
        entries = lambda: [x for x in self.cache.glob("run-*")]
        self.source.write_text("""extern fn getenv(name *byte) -> *byte
extern fn fork() -> i32
extern fn waitpid(child i32, status *i32, options i32) -> i32
extern fn getpid() -> i32
fn main() -> int {
    let kept = alloc(int, 5)
    println(getenv(data("PYLOS_RUN_LEAKS\\0")) == null)
    return 3
}
""")
        self.assertEqual(self.invoke("main.pylos", status=3).stdout, b"true\n")
        made = entries()
        self.assertEqual(len(made), 1)
        for args in (["--leaks"], []):
            result = self.invoke("run", *args, "main.pylos", status=1 if args else 3)
            # The program cannot see how it was asked.
            self.assertEqual(result.stdout, b"true\n")
            self.assertEqual(result.stderr, b"main.pylos:6: leak: 40 bytes in 1 block, never freed\n" if args else b"")
            self.assertEqual(entries(), made)
        # Only the driver can ask, and never a program from build.
        self.assertEqual(self.invoke("main.pylos", status=3, PYLOS_RUN_LEAKS="1").stderr, b"")
        self.assertEqual(self.invoke("run", "--leaks", "main.pylos", status=1, PYLOS_CACHE="off").stderr,
                         b"main.pylos:6: leak: 40 bytes in 1 block, never freed\n")
        for mode in ([], ["--debug"], ["--sanitize"]):
            self.invoke("build", *mode, "main.pylos", "-o", "made")
            result = subprocess.run([self.root / "made"], capture_output=True, env={**os.environ, "PYLOS_RUN_LEAKS": "1"})
            self.assertEqual((result.returncode, result.stdout, result.stderr), (3, b"false\n", b""))

    def test_the_sanitizer_finds_expired_locals(self):
        self.source.write_text("""struct Kept {
    s str
}
fn name() -> Kept {
    var room = ['x' as byte; 40]
    var kept = Kept { s: "" }
    kept.s = text(room[..])
    return kept
}
let kept = name()
println(kept.s)
""")
        err = self.invoke("run", "--sanitize", "main.pylos", status=134 if sys.platform == "darwin" else 1).stderr
        self.assertIn(b"stack-use-after-return", err)
        self.source.write_text("""fn late() -> int {
    var p = data(alloc(int, 1))
    if true {
        var x = 5
        p = &x
    }
    return *p
}
println(late())
""")
        err = self.invoke("run", "--sanitize", "main.pylos", status=134 if sys.platform == "darwin" else 1).stderr
        self.assertIn(b"stack-use-after-scope", err)

    def test_sanitizer_reports_and_symbols_name_source_lines(self):
        (self.root / "helper.pylos").write_text("fn poke(p *int, n int) {\n    // Nothing\n\n    p[n] = n\n}\n")
        self.source.write_text("""import "helper"
import "std/list"
fn stale(xs *List[int]) -> int {
    let p = data(xs[..])
    xs.reserve(100)
    return match argc() {
        0 => 0,
        _ => p[0]
    }
}
let a = alloc(int, 2)
if argc() == 2 {
    poke(data(a),
        2)
}
var xs List[int] = List.new()
xs.push(1)
println(stale(&xs))
""")
        stopped = 134 if sys.platform == "darwin" else 1
        for mode in ("--debug", "--release"):
            err = self.invoke("run", "--sanitize", mode, "main.pylos", "x", "y", status=stopped).stderr.decode()
            self.assertIn("helper.pylos:4", err)
            if mode == "--debug":
                self.assertIn("main.pylos:13", err)
            err = self.invoke("run", "--sanitize", mode, "main.pylos", "x", status=stopped).stderr.decode()
            for place in ("main.pylos:8", "main.pylos:18", "list.pylos:"):
                self.assertIn(place, err)
        for name in ("<", "<x.pylos", "<>"):
            (self.root / name).write_text("let p = alloc(int, 1)\nfree(p)\nprintln(p[0])")
            self.assertIn(name + ":3", self.invoke("run", "--sanitize", name, status=stopped).stderr.decode())
            (self.root / name).unlink()
        # Only builds that keep symbols pay for the names of the lines.
        self.assertNotIn(b"\n#line", self.invoke("emit-c", "main.pylos").stdout)
        self.invoke("build", "--debug", "main.pylos", "-o", "app")
        self.invoke("build", "--debug", "main.pylos", "-o", "app")
        left = {"app", "helper.pylos", "main.pylos"} | ({"app.dSYM"} if sys.platform == "darwin" else set())
        self.assertEqual({path.name for path in self.root.iterdir()}, left)

    def test_an_unknown_command_is_not_taken_for_a_file(self):
        self.source.write_text("println(1)")
        self.assertIn(b"unknown command 'buld', did you mean 'build'?", self.invoke("buld", "main.pylos", status=1).stderr)
        self.assertIn(b"unknown command 'zebra'\n", self.invoke("zebra", status=1).stderr)
        self.assertIn(b"No such file", self.invoke("buld.pylos", status=1).stderr)
        (self.root / "buld").write_text("println(2)")
        self.assertEqual(self.invoke("buld", "main.pylos").stdout, b"2\n")

    def doc(self, *args, **env):
        return self.invoke("doc", *args, CC="pylos-does-not-need-a-c-compiler-for-doc", **env).stdout.decode()

    def test_doc_of_a_method_names_the_page_of_its_type(self):
        for asked, end in (("Map.get", "pylos doc Map"), ("trim", "pylos doc str"), ("Map get", "pylos doc Map"),
                           ("get", "pylos doc Map, pylos doc Json"), ("words", "pylos doc str"), ("JsonWriter.pretty", "pylos doc JsonWriter")):
            with self.subTest(asked=asked):
                self.assertTrue(self.doc(*asked.split()).endswith(f"\n\nAll methods: {end}\n"))
        for asked in ("Map", "str", "io_read", "die", "std/text", "MapEntry", "MapView.next"):
            self.assertNotIn("All methods", self.doc(asked))
        self.source.write_text("struct P {}\nfn P.a(p P) {}\nfn P.b(p P) {}\nfn one() {}\n")
        self.assertEqual(self.doc("main.pylos", "a"), "main.pylos:2\nfn P.a(p P)\n\nAll methods: pylos doc main.pylos P\n")
        self.assertEqual(self.doc("main.pylos", "one"), "main.pylos:4\nfn one()\n")

    def test_doc_looks_up_the_library_and_built_ins(self):
        trim = self.doc("str.trim")
        self.assertRegex(trim, r'\Aimport "std/text"\n// s without .*\n(//.*\n)*fn str\.trim\(s str\) -> str\n\nAll methods: pylos doc str\n\Z')
        self.assertIn("borrows s", trim)
        self.assertEqual(self.doc("trim"), trim)
        self.assertRegex(self.doc("io_read"), r"owned(.|\n)*fn io_read\(path str\) -> \?str\n\Z")
        # A method name alone lists every type that has it.
        every = self.doc("free")
        self.assertTrue(every.startswith("built in\n// Release an owned"), every)
        for owner in ("List", "Map", "Builder"):
            self.assertIn(f"fn {owner}.free", every)
        builder = self.doc("Builder")
        self.assertIn("\nstruct Builder\nfn Builder.new() -> Builder  // ", builder)
        self.assertIn('\nimport "std/time"\nfn Builder.add_date(b *Builder, d Date)  // ', builder)
        self.assertRegex(self.doc("str"), r'(?s)\A// Types: .*\nimport "std/text"\n.*fn str\.trim.*\nimport "std/time"\nfn str\.to_date')
        module = self.doc("std/sort")
        self.assertRegex(module, r'\Aimport "std/sort"\n// Stable sorting.*\nfn sort\[T\]\(xs \[\]T\)  // ')
        # A module's C imports and helpers are not listed.
        self.assertNotIn("SortSpan", module)
        self.assertNotIn("memchr", self.doc("std/text"))
        self.assertEqual(self.doc("sort_by").count("\nfn "), 1)
        self.assertEqual(self.doc("map"), self.doc("std/map"))
        self.assertRegex(self.doc("println"), r"\Abuilt in\n// .*\nprintln\(\.\.\.\)\n\Z")
        for name, line in (("alloc", "alloc(T, n) -> []T"), ("spawn", "spawn f(...) -> thread")):
            self.assertIn(line, self.doc(name))
        # What split, lines and words give has methods, but no name of its own.
        lists = self.doc("to_list")
        for owner, call in (("_Split", 's.split(",").to_list()'), ("_Words", "s.words().to_list()"), ("_Lines", "s.lines().to_list()")):
            self.assertRegex(lists, rf"(?m)as in {re.escape(call)}\.\n// The list is owned, so free it\. .*\nfn {owner}\.to_list\(it {owner}\) -> List\[str\]$")
            self.assertIn(f"fn {owner}.to_list(it {owner}) -> List[str]  // ", self.doc("std/text"))
        self.assertNotIn("struct _Split", self.doc("std/text"))
        for name in ("str.split", "str.words", "str.lines"):
            self.assertIn("for a for loop, to_list or next", self.doc(name))
        overview = self.doc()
        for part in ("pylos doc FILE NAME", "std/io", "std/time", " println "):
            self.assertIn(part, overview)

    def test_doc_states_the_edge_cases(self):
        for name, fact in (("free", "A null pointer is allowed."), ("Map.at", "Adding a key can move the value"),
                           ("sort", "NaN"), ("sort_by", "NaN"), ("concat", "rejects a byte, which")):
            with self.subTest(name=name):
                self.assertIn(fact, self.doc(name))
        self.check("let p *int = null\nfree(p)")
        self.check("free(null)", "null needs a pointer type")

    def test_doc_reads_the_declarations_of_a_file(self):
        (self.root / "helper.pylos").write_text("fn helper() {}\n")
        code = (
            '#!/usr/bin/env pylos\nimport "helper"\n\n// A point.\n// In pixels.\nstruct Point {\n    x int // across\n    y int\n}\n\n'
            '// Not about Color.\n\nenum Color { Red, Green }\nconst sizes [2]int = [1,\n    2]\n'
            '/* Squared length. */\nfn Point.norm(p Point) -> int => p.x * p.x\n'
            'fn pick[T](\n    a T,\n    b []T\n) -> ?T {\n    return none\n}\n'
            'extern fn abs(x i32) -> i32\nlet top = 1\ntest "a { point" {}\n')
        self.source.write_text(code)
        self.assertEqual(self.doc("main.pylos"), (
            "6: struct Point { ...  // A point.\n13: enum Color { Red, Green }\n"
            "14: const sizes [2]int = [1, ...\n17: fn Point.norm(p Point) -> int  // Squared length.\n"
            '18: fn pick[T]( ...\n24: extern fn abs(x i32) -> i32\n26: test "a { point"\n'))
        # A full entry is the declaration as written, with the comments inside it.
        self.assertEqual(self.doc("main.pylos", "pick"),
                         "main.pylos:18\nfn pick[T](\n    a T,\n    b []T\n) -> ?T\n")
        point = ("main.pylos:6\n// A point.\n// In pixels.\nstruct Point {\n    x int // across\n    y int\n}\n"
                 "17: fn Point.norm(p Point) -> int  // Squared length.\n")
        self.assertEqual(self.doc("main.pylos", "Point"), point)
        self.assertEqual(self.doc("main.pylos", "norm"), "main.pylos:17\n/* Squared length. */\nfn Point.norm(p Point) -> int\n")
        self.assertEqual(self.invoke("doc", "-", data=b"fn f() {}\n").stdout, b"1: fn f()\n")
        # A script need not have an extension, and it need not type check.
        (self.root / "script").write_text("fn f() -> Missing { return 1 }\n")
        self.assertEqual(self.doc("script"), "1: fn f() -> Missing\n")
        (self.root / "empty.pylos").write_text("println(1)\n")
        self.assertEqual(self.doc("empty.pylos"), "no declarations\n")

    def test_doc_takes_a_type_and_its_method_as_two_words(self):
        self.assertEqual(self.doc("Map", "get"), self.doc("Map.get"))
        # A directory is not a file, and a file wins over a type.
        (self.root / "List").mkdir()
        self.assertEqual(self.doc("List", "push"), self.doc("List.push"))
        (self.root / "Map").write_text("fn get() {}\n")
        self.assertEqual(self.doc("Map", "get"), "Map:1\nfn get()\n")

    def test_doc_puts_the_commonest_module_first(self):
        for name, owners in (("to_int", ["str", "Json"]), ("get", ["Map", "Json"]), ("add", ["Builder", "JsonWriter"])):
            self.assertEqual(re.findall(r"^fn (\w+)\.", self.doc(name), re.M), owners)

    def test_io_env_takes_only_names(self):
        self.source.write_text('import "std/io"\nfor name in ["SETV", "SETV=a", "SETV=", "=", ""] {\n'
                               '    println(io_env(name) else "none")\n}\n')
        self.assertEqual(self.invoke("main.pylos", SETV="val").stdout, b"val\nnone\nnone\nnone\nnone\n")

    def test_doc_searches_for_an_unknown_name(self):
        def found(*args):
            head, *lines = self.doc(*args).splitlines()
            self.assertLessEqual(len(lines), 12)
            for line in lines:
                self.assertRegex(line, r"^[^/]+  (built in|std/[a-z]+)  // .+\.$")
            return head, [re.sub(r"^(?:fn |struct )?([\w.]+).*", r"\1", line) for line in lines]

        # The name without case, _ and points, then a part of it, then the comments, then a misspelling.
        self.assertEqual(found("toInt"), ("no 'toInt'. Close:", ["str.to_int", "Json.to_int"]))
        self.assertIn("io_read", found("io.read")[1])
        self.assertEqual(found("month"), ("no 'month'. Close:", ["Date"]))
        self.assertEqual(found("trimm"), ("no 'trimm'. Close:", ["str.trim"]))
        self.assertEqual(found("List.pusj"), ("no 'List.pusj'. Close:", ["List.push"]))
        self.assertEqual(len(found("the")[1]), 12)
        # Names of other languages get the answer that the compiler gives in a program, then what it names.
        for name, answer, first in (
            ("List.append", "Use push", ["List.push"]),
            ("append", "On a List: Use push. On a Builder: Use add", ["Builder.add", "Builder.add_byte", "List.push"]),
            # Only the type that the question names, in any spelling, answers.
            ("Vec.append", "Use push", ["List.push"]),
            ("List.at", "Write xs[i]", []),
            ("str.len", "Write len(x)", []),
            ("short", "The type is i16", []),
            ("os.Exit", 'Write exit(status), or die("reason") for status 1 with a message', ["die", "exit"]),
            ("sys.exit", "Write exit(status)", ["die", "exit"]),
            ("runes", "On a str: Use char_count", ["str.char_count"]),
            ("chars", "Write s.char_count() for the number of characters", ["str.char_count"]),
            ("utf8.RuneCountInString", "Write s.char_count()", ["str.char_count"]),
            ("utf8.ValidString", "Write s.utf8_error()", ["str.utf8_error"]),
            ("strings.FieldsFunc", 'Write s.fields(" ', ["str.words", "str.fields"]),
            ("upper", "On a str: Write own t = s.to_upper()", ["byte.to_upper", "str.to_upper"]),
            ("toUpperCase", "On a str: Write own t = s.to_upper()", ["byte.to_upper", "str.to_upper"]),
            ("strings.Join", 'Write own s = join(parts, ", ")', ["join", "join"]),
            ("repeat", 'For a character n times, write pad("", n, ', ["pad"]),
            ("strlen", "Write len(s)", ["len"]),
            ("toString", "Write println(x), which takes any value", ["println"]),
            ("equals", "Write a == b, which compares any two values of a type", []),
            ("substr", "Write s[start..end]", []),
            ("HashMap", "Use Map", ["Map"]),
            ("PriorityQueue", "The type is Heap", ["Heap"]),
            ("heapq", "Use Heap", ["Heap"]),
            ("priority queue", "Use Heap", ["Heap"]),
            ("format", "Write own s = concat(", ["concat"]),
            ("fopen", "Write own s = io_read(path) else", ["io_read"]),
            ("sorted", "Write sort(xs)", ["sort", "sort_by"]),
        ):
            with self.subTest(name=name):
                head, names = found(name)
                self.assertTrue(head.startswith(f"no '{name}'. {answer}"), head)
                self.assertEqual(names[:len(first)], first)
        self.assertEqual(found("chr"), ("no 'chr'. Write char(c), where c is a byte. Close:", ["char"]))
        self.assertIn("Write s[0] as int", found("ord")[0])
        for name, method in (("list.push", "List.push"), ("Vec.push", "List.push"), ("map.get", "Map.get"), ("STR.Trim", "str.trim")):
            self.assertEqual(found(name), (f"no '{name}'. Close:", [method]))
        self.assertEqual(found("arr.push"), ("no 'arr.push'. Close:", ["List.push", "Heap.push"]))
        self.assertEqual(found("List.contains")[0], "no 'List.contains'. Write count(xs[..], x) > 0")
        self.check("fn main() { own xs List[int] = List.new()\nprintln(xs.contains(1)) }", "List[int] has no method 'contains'. Write count(xs[..], 1) > 0")
        self.check("fn main() { own xs List[int] = List.new()\nprintln(count(xs[..], 1) > 0) }")
        self.assertEqual(found("NULL")[0], "no 'NULL'. Write none, or null for a pointer")
        # A word of the language in capitals is that word.
        for name in ("TRUE", "For", "IF", "Match"):
            self.assertEqual(self.doc(name), self.doc(name.lower()))
        # A type that has methods here also says what it is.
        self.assertIn("// Types: `int` (i64)", self.doc("int"))
        self.assertIn("fn int.abs", self.doc("int"))
        self.assertIn(", functions are not values", found("lambda")[0])
        self.assertIn(", there are no generators", found("yield")[0])

    def test_doc_reports_unknown_names_and_bad_input(self):
        self.source.write_text("struct Point { x int }\nfn Point.norm(p Point) {}\n")
        self.assertRegex(self.doc("own"), r"\Abuilt in\n(// .+\n)+own x = value\n\Z")
        # A word of the language gets the guide's lines on it.
        self.assertRegex(self.doc("and"), r"\A// Logic is .* stop at the side that decides, .*\nif .* and not .*\{\n    println\(\"yes\"\)\n\}\n\Z")
        self.assertIn("} else if ", self.doc("else"))
        self.assertIn("{ continue }", self.doc("break"))
        self.assertIn("Widths never mix", self.doc("i32"))
        self.assertRegex(self.doc("arena"), r"^// Release everything .*\n(// .*\n)+arena \{ \.\.\. \}\n$")
        for alias, name in (("u8", "byte"), ("f64", "float")):
            self.assertEqual(self.doc(alias), self.doc(name))
        self.assertEqual(self.doc("std/text", "trim"), self.doc("trim"))
        self.assertEqual(self.doc("u8.is_digit"), self.doc("byte.is_digit"))
        self.assertIn(b"std/nope", self.invoke("doc", "std/nope", "trim", status=1).stderr)
        # The short names stand for library types only.
        (self.root / "own.pylos").write_text("fn i64.dbl(n i64) -> i64 => 2 * n\n")
        self.assertIn("fn i64.dbl", self.doc("own.pylos", "i64"))
        # Only an import line is named once before the methods it covers.
        (self.root / "items.pylos").write_text("struct P { x int }\nfn P.a(p P) {}\nfn P.b(p P) {}\n")
        self.assertEqual(self.doc("items.pylos", "P"),
                         "items.pylos:1\nstruct P { x int }\n2: fn P.a(p P)\n3: fn P.b(p P)\n")
        for args, error in (
            (["std/txt"], b"did you mean 'std/text'?"),
            (["List.sizes"], b"unknown name 'List.sizes'. List the methods with pylos doc List"),
            (["zzzzzz"], b"Run pylos doc for the modules and built-ins"),
            # A name in a file is not searched for, and without a match nothing is printed.
            (["main.pylos", "nrom"], b"unknown name 'nrom' in main.pylos, did you mean 'norm'?"),
            (["main.pylos", "Point.zzz"], b"pylos doc main.pylos Point"),
            (["main.pylos", "println"], b"unknown name 'println' in main.pylos"),
            (["absent.pylos"], b"absent.pylos: No such file"),
            (["--json", "trim"], b"unknown option '--json'"),
            (["a", "b", "c"], b"unexpected argument 'c'"),
        ):
            with self.subTest(args=args):
                result = self.invoke("doc", *args, status=1)
                self.assertIn(error, result.stderr)
                self.assertEqual(result.stdout, b"")
        self.source.write_text("fn (")
        self.assertIn(b"main.pylos:1:4: error", self.invoke("doc", "main.pylos", status=1).stderr)

    def test_errors_go_to_stderr(self):
        self.source.write_text('print("out")\neprintln("bad ", 1, " ", 0.5, " ", true)\neprint("x")\nprintln("!")')
        result = self.invoke("main.pylos")
        self.assertEqual((result.stdout, result.stderr), (b"out!\n", b"bad 1 0.5 true\nx"))

    def test_diagnostics_suggest_a_repair(self):
        cases = [
            ("let count = 1\nprintln(coutn)", "did you mean 'count'?"),
            ("struct P { width int }\nlet p = P { width: 1 }\nprintln(p.widht)", "did you mean 'width'?"),
            ("let a = aloc(int, 2)", "did you mean 'alloc'?"),
            ("pritnln(1)", "did you mean 'println'?"),
            ("fn total() -> int => 1\nprintln(totl())", "did you mean 'total'?"),
            ('println("a" + "b")', 'Write "a", "b"'),
            ("println(\"a\" == 'a')", "double quotes"),
            ("var total = 0\nfn f() { total += 1 }", "top-level variable"),
            ("fn f() {}\nlet g = f", "functions are not values"),
            ("exit()", "Write exit(0) when all went well"),
            ("fn f() -> int { match 1 { 1 => 2, _ => 3 } }", "Write return before"),
            ("fn f() { for i in 0..3 { match i { 0 => return, _ => {}, 1 => {} } } }", "unreachable arm"),
            ("enum E { A, B }\nfn f(e E) { match e { E.A => {} } }", "non-exhaustive"),
            ('import "std/list"\nvar rows List[[]int] = List.new()\nrows.push([1])', "use alloc if the slice is kept"),
            ("fn f(xs []int) {}\njoin(spawn f([1]))", "a thread can outlive"),
            ("fn f() -> int { 3 }", "return before"),
            ("let x = if true { 1 }", "as in if n < 0 { -1 } else { 1 }"),
            ("let x = 1\nx.push(2)", "int has no method 'push'"),
            ("let xs = [1]\nprintln(xs.len())", "Write len(xs)"),
            ('println("a".len())', 'Write len("a")'),
            ('println("a".sizes())', "str has no method 'sizes'"),
            ('println("a".trimm())', "str has no method 'trimm', did you mean 'trim'?"),
            ("println(clmp(1, 2, 3))", "unknown function 'clmp', did you mean 'clamp'?"),
            ("import \"std/list\"\nvar x List[int] = new()", "Call it as List.new(...)"),
            ("struct P { x int }\nfn P.shift(p *P) {}\nvar p = P { x: 1 }\np.shfit()", "did you mean 'shift'"),
            ("struct P { x int }\nfn P.shift(p *P) {}\nlet p = P { x: 1 }\np.shift()", "Declare it with var"),
            ("struct P { x int }\nfn P.shift(p *P) {}\nvar p = P { x: 1 }\nshift(&p)", "method of P"),
            ('println(f"x")', "interpolation"),
            ("fn f() -> ?int => 1\nprintln(f() + 1)", "Unwrap it"),
            ("let a i32 = 1\nlet b int = a", "as int"),
            ("fn f() -> ?int => 1\nlet x int = f()", "Unwrap it"),
            ("struct P { x int }\nfn f() -> ?P => none\nprintln(f().x)", "may be none"),
            ('import "std/map"\nfn f(m Map[str, int]) { m.set("a", 1) }', "Take a *Map[str, int]"),
            ("fn f(n int) { n += 1 }", "'n' is a parameter"),
            ("struct P { x int }\nfn f(ps []P) { for p in ps { p.x = 1 } }", "a copy of the element"),
            ('import "std/map"\nfn f(m Map[int, int]) { for e in m { e.value = 1 } }', "a copy of the entry. First take m as a *Map[int, int]. Change its value with m.set(e.key, value) or through the pointer m.at(e.key)"),
            ("for i in 0..3 { i = 4 }", "a loop variable"),
            ("fn f(o ?int) {\n    var x = 0\n    x = o else { println(1) }\n}", "must return, break, continue, panic, die or exit"),
            ("fn f(o ?int) -> int {\n    let x = o else {\n        0\n    }\n    return x\n}", "write value else other on one line"),
            ("fn f(p *int) { free(view(p, 1)) }", "write free(p)"),
            ("for i in range(3) {}", "Write 0..3, as in for i in 0..3"),
            ("for i, x in 0..3 {}", "a range gives one number at a time, so it has one name. Write for i in 0..3"),
            ("for i, x in 5..=0 by -1 {}", "so it has one name. Write for i in 5..=0 by -1"),
            ("for _, x in (1 + 1)..3 {}", "Write for x in (1 + 1)..3"),
            ("for i, x, y in [1] {}", "for has one name or two. Write for i, x in xs"),
            ("for x, x in [1] {}", "both names of this loop are 'x'"),
            ("for i, in [1] {}", "found keyword 'in'"),
            ("let xs = [1]\nfor i, x in enumerate(xs) {}", "Write for i, x in xs"),
            ("for i, x in [1] { i = 2 }", "'i' is a loop variable. Copy it into a var"),
            ("var xs = [1]\nfor i, x in xs { x = 2 }", "'x' is a copy of the element. Change xs[i]"),
            ('let s = "ab"\nfor i, c in s { c = 0 }', "'c' is a copy of a byte, and a str is read-only. Copy it into bytes from alloc"),
            ('for c in "ab" { c = 0 }', "a str is read-only"),
            ("var xs = [1]\nfor _, x in xs { x = 2 }", "Loop over the indexes with for i in 0..len(xs) and change xs[i]"),
            ("for i, x in [1] { let i = 2 }", "duplicate local 'i'"),
            ("for _, x in [1] { println(_) }", "_ drops a value"),
            ('import "std/map"\nfn f(m Map[int, int]) { for k, v in m { v = 1 } }', "'v' is a copy of the value. First take m as a *Map[int, int]. Change it with m.set(k, value) or through the pointer m.at(k)"),
            ('import "std/map"\nfn f(m Map[int, int]) { for _, v in m { v = 1 } }',
             "'v' is a copy of the value. First take m as a *Map[int, int]. Name its key, as in for key, v in m. Then change it with m.set(key, value) or through the pointer m.at(key)"),
            ('import "std/map"\nfn f(m Map[int, int]) { for k, v in m.view() { v = 1 } }', "Change it with m.set(k, value)"),
            ('import "std/map"\nfn f(m Map[int, int]) { for i, e in m.view() { println(i, e.key) } }',
             "int has no field 'key'. The two names of a loop over a Map are already the key and the value"),
            ('import "std/map"\nstruct It { vale int }\nfn f(m Map[str, It]) { for _, item in m { println(item.value) } }', "It has no field 'value', did you mean 'vale'?"),
            ('import "std/map"\nstruct It { x int }\nfn f(m Map[str, It]) { for _, item in m { println(item.value) } }', "It has no field 'value'. The two names of a loop"),
            ('import "std/map"\nstruct P { x int }\nfn f(m Map[str, P]) { for i, e in m { println(i.value) } }', "str has no field 'value'. The two names of a loop over a Map"),
            ('import "std/map"\nfn f(m Map[int, int]) { for _, key in m.view() { key = 1 } }', "as in for k, key in m.view(). Then change it with m.set(k, value)"),
            ("for i := 0; i < 3; i += 1 {}", "write for i in 0..3"),
            ("for (int i = 0; i < 3; i++) {}", "write for i in 0..3"),
            ("for true {}", "or while for a loop with a condition"),
            ("for {}", "write while true { } for a loop without a condition"),
            ("do { } while true", "with a break at the end"),
            ("if 3 in [3] {}", "in belongs to for"),
            ("var x = 1\nif x = 2 {}", "write == to compare"),
            ("struct P { x int }\nlet p = P { 1 }", "name every field"),
            ("struct P { x int }\nlet x = 1\nlet p = P { x + 1 }", "Point { x, y } takes the variables x and y"),
            ("struct P { x int }\nlet p = P { true }", "name every field"),
            ("struct P { x int }\nlet p = P { x }", "unknown name 'x'. A field without a value takes the variable of its name. Write x: and the value"),
            ("struct P { x int }\nfn x() -> int => 1\nlet p = P { x }", "unknown name 'x', functions are not values. Write x: and the value"),
            ("struct P { x int }\nlet n = 1\nlet p = P { n }", "P has no field 'n'. For a variable of another name, write the field too, as in x: n"),
            ("struct P { x int }\nconst n = 1\nfn f() -> P => P { n }", "as in x: n"),
            ("struct P { x int; y int }\nlet p = P { x: 1, q }",
             "P has no field 'q', and no variable has that name. A field without a value takes the variable of its name. For y, write y: and the value"),
            ("struct P { x int }\nlet p = P { print }", "For x, write x: and the value"),
            ("struct P { count int }\nlet p = P { coutn }", "P has no field 'coutn', did you mean 'count'?"),
            ("struct P { x int }\nlet x = 1\nlet y = 1\nlet p = P { x, y }", "P has no field 'y'"),
            ("struct P { x int }\nlet x = 1\nlet p = P { x, x: 2 }", "duplicate field 'x'"),
            ("struct P { x int }\nlet x = 1.5\nlet p = P { x }", "expected int, found float"),
            ("struct P { x int }\nlet x = 1\nlet p = P { x", "is never closed"),
            ("struct P { x int }\nlet p = P { ..", "is never closed"),
            ("struct P { x int }\nlet p = P { .., x: 1 }", ".. stands alone at the end of a record, as in Point { x: 1, .. }"),
            ("struct P { x int }\nlet q = P { x: 1 }\nlet p = P { ..q }", "stands alone at the end of a record"),
            ("struct P { x int }\nlet p = P { y: 1, .. }", "P has no field 'y'"),
            ("struct P[T] { x T }\nlet p = P { .. }", "cannot infer"),
            ('import "std/list"\nlet xs List[int] = List { .. }', "Use List.new()"),
            ("fn f() -> (int, int) { return 1 }", "no tuples"),
            ("let a, b = 1", "a value has one name"),
            ("fn id[T](x T) -> T => x\nprintln(id[int](3))", "a call names no types"),
            ("fn f() { fn g() {} }", "not inside another"),
            ("defer { }", "defer takes one call"),
            ("int x = 3", "the type follows the name"),
            ("type P struct { x int }", "write struct Name"),
            ("# note", "A comment starts with //"),
            ("println('hello')", "Use double quotes"),
            ("let x = str(3)", "Write own x = concat(3)"),
            ('mkdir("a")', "std/io has io_make_dir and io_list"),
            ('printf("%d", 3)', "no placeholders"),
            ("fn f(s string) {}", "Write str"),
            ("fn f(n usize) {}", "Write int"),
            ("fn f(e Entry[str, int]) {}", "Write MapEntry"),
            ('import "std/text"\nprintln(len("a".split(",")))', "one item after the other"),
            ('import "std/text"\nlet s = "a".split(",")[0]', "one item after the other"),
            ('import "std/text"\nfor s in "a".split(\',\') {}', 'Use double quotes, as in ","'),
            ('let c = "a"[0]\nif c == "a" {}', "A byte has single quotes"),
            ('import "std/text"\nlet s = "a".upper()', 'Write own s = "a".to_upper()'),
            ('import "std/text"\nlet s = "a".toLowerCase()', 'Write own s = "a".to_lower()'),
            ('import "std/text"\nvar b = Builder.new()\nb.append("a")', "Use add"),
            ("var xs = [1]\nxs.push(2)", "An array keeps its size"),
            ('import "std/list"\nimport "std/sort"\nvar xs List[int] = List.new()\nxs.sort()', "Write sort(xs[..])"),
            ("fn text(xs []str) {}", "is a built-in name. Choose another"),
            ("let x = 3\nif x {}", "Write x != 0"),
            ("let x = 3\nif x & 4 {}", "Write (x & 4) != 0"),
            ("let x ?bool = true\nif not x {}", "Write not (x else false)"),
            ("let s str = '\"'", 'as in "\\""'),
            ('import "std/list"\nfn total(xs List[int]) -> int => len(xs)\nvar xs List[int] = List.new()\nprintln(xs.total())', "as total(xs)"),
            ('import "std/list"\nfn fill(xs *List[int]) {}\nvar xs List[int] = List.new()\nxs.fill()', "as fill(&xs)"),
            ('let s = "a"\nif s {}', 'Write s != ""'),
            ("fn f(p *int) { if p {} }", "Write p != null"),
            ("let x ?int = 3\nif x {}", "Write x != none"),
            ('let s = "a"\nif not s {}', 'Write s == "", or not (s == other)'),
            ("let x = 5\nif x & 1 == 1 {}", "== binds tighter than &. Write (x & 1) == 1"),
            ('import "std/list"\nimport "std/map"\nvar m Map[str, List[int]] = Map.new()\nif let xs = m.get("a") { xs.push(1) }',
             "'xs' is a copy of the value in the map, which shares its items. Write m.at(\"a\")"),
            ("fn f(x int) int { return x }", "result type after ->"),
            ("fn f() -> ?[]int => none\nfor x in f() else [] {}", "a default in a header needs parentheses"),
            ('let s = "one\ntwo"', "A string ends on its line. Write \\n"),
            ("fn f(x int): int { return x }", "result type after ->"),
            ("enum Shape { Circle(float) }", "expected a name and then a type"),
            ("let t = (1, 2)", "no tuples"),
            ("var x = 1\nx++", "Write += 1"),
            ("var x = 1\nif true { x-- }", "Write -= 1"),
            ('println("a".length)', "Use len(value)"),
            ('import "std/list"\nvar xs List[int] = []', "List.new()"),
            ('import "std/list"\nvar xs List[int] = List.new()\nprintln(xs.len())', "Write len(xs)"),
            ('import "std/list"\nstruct H { xs List[int] }\nvar h = H { xs: List.new() }\nprintln(h.xs.length)', "Use len(h.xs)"),
            ('import "std/list"\nimport "std/sort"\nvar xs List[int] = List.new()\nsort(xs)', "Slice it with xs[..]"),
            ('import "std/list"\nfn f(xs []int) {}\nvar xs List[int] = List.new()\nf(xs)', "Slice it with [..]"),
            ('import "std/list"\nvar xs List[int] = List.new()\nxs.append(1)', "Use push"),
            ('import "std/list"\nvar xs List[int] = List.new()\nxs[0] = "a"', "expected int"),
            ('import "std/list"\nvar xs List[int] = List.new()\nprintln(xs["a"])', "expected int"),
            ('import "std/list"\nvar xs List[int] = List.new()\nfree(xs[..])', "borrowed"),
            ('import "std/list"\nfn f(xs List[int]) { xs.push(1) }', "Take a *List[int]"),
            ('import "std/map"\nvar m Map[str, int] = Map.new()\nprintln(m["a"])', "Read with m.get(key)"),
            ('import "std/map"\nvar m Map[str, int] = Map.new()\nm["a"] = 1', "write with m.set(key, value)"),
            ('import "std/map"\nvar m Map[int, int] = Map.new()\nprintln(m[0])', "a Map has no index"),
            ('import "std/map"\nfn f(m *Map[str, int]) { m["a"] += 1 }', "*m.at(key) += 1"),
            ("struct S { a [2]int }\nfn S.view(s *S) -> []int => s.a[..]\nlet s = S { a: [1, 2] }\nprintln(s[0])", "Declare it with var"),
            ("struct S { a int }\nfn S.view(s S) -> int => s.a\nlet s = S { a: 1 }\nprintln(s[0])", "cannot index S"),
            ("struct S { a int }\nfn S.next(s *S) -> int => s.a\nfor x in (S { a: 1 }) {}", "cannot iterate over S"),
            ("struct S { a int }\nfn S.next(s S) -> ?int => s.a\nfor x in (S { a: 1 }) {}", "must take a *S"),
            ("struct S { a *S }\nfn S.next(s *S) -> ?*S => s.a\nvar s = S { a: null }\nfor x in &s {}", "other than ?*S"),
            ('struct W[T] { x T }\nfn W.view(w W[int]) -> []int => alloc(int, w.x)\nprintln(len(W { x: "a" }))', "cannot apply 'len' to W[str]"),
            ('struct W[A, B] { a A, b B }\nfn W.view[T](w W[T, int]) -> []T => alloc(T, w.b)\nfor x in (W { a: 1, b: "x" }) {}', "cannot iterate over W[int, str]"),
            ('import "std/text"\nfor w in "a b".words() { w = "c" }', "a loop variable"),
            ('println("n = {}", 1)', "no placeholders"),
            ('println("n = %d", 1)', "no placeholders"),
            ('let s = concat("%s: %05.2f%%", "a", 2.0)', "no placeholders"),
            ('eprint("%ld of {}", 1, 2)', "no placeholders"),
            ('eprintln("{} of {:.2}!", 1, 2.0)', "no placeholders"),
            ('let s = concat("hi {}", 1)', "split the text"),
            ('import "std/text"\nvar b = Builder.new()\nb.add("{:5.1f}", 1.0)', "no placeholders"),
            ('import "std/text"\nvar b = Builder.new()\nb.add("x", "x"[0])', 'Write char("x"[0]) for the character, or "x"[0] as int for the number'),
            ('import "std/text"\nvar b = Builder.new()\nb.add(\'x\')', "Write char('x') for the character"),
            ("let s = fixed(1.5, 2)", "concat(fixed(x, 2))"),
            ("println(pad(1))", "as in pad(n, 8)"),
            ("println(fixed(1, 2))", "as float"),
            ("println(concat())", "at least one value"),
            ("extern fn getenv(name *byte) -> ?*byte", "C has no optionals"),
            ("extern fn strlen(s ?*byte) -> uint", "C has no optionals"),
            ("extern fn snprintf(b *byte, n uint, f *byte, v float) -> i32", "variable arguments"),
            ("let p *int = none", "Use null"),
            ('var s = "a"\ns[0] = \'b\'', "a str is read-only"),
            ('import "std/list"\nvar xs = List[int].new()', "var x List[int] = List.new()"),
            ("struct P { x int }\nlet p = P", "P { ... }"),
            ("let mut x = 3", "write var"),
            ("fn a() {}\nfn a() {}", "first declared at main.pylos:1"),
        ]
        for code, hint in cases:
            with self.subTest(code=code):
                self.check(code, hint)
        for code in ("println(zebra)", "let a = b\nlet b = 1", "println(" + "x" * 500 + ")"):
            self.assertNotIn("did you mean", self.check(code, "unknown name")["message"])

    def test_a_suggested_repair_compiles(self):
        text = 'import "std/text"\n'
        parse = text + 'fn f(s str) -> int {\n    REPAIR\n}\nprintln(f("1"))'
        total = 'fn total(v []int) -> int => v[0]\n'
        cases = [
            ("let n = 3\nlet x = n * 0.5", "Write n as float",
             "let n = 3\nlet x = n as float * 0.5"),
            ("let n = 3\nlet x = 2 * 0.5", "Write 2.0", "let n = 3\nlet x = 2.0 * 0.5"),
            ("let n = 3\nprintln(n == 1.5)", "'==' cannot mix int and float", "let n = 3\nprintln(n as float == 1.5)"),
            ("let n = 3\nlet x float = n / 2", "Write n as float / 2.0", "let n = 3\nlet x float = n as float / 2.0"),
            ("let x float = 1 / 2", "Write 1.0 / 2.0", "let x float = 1.0 / 2.0"),
            ("let n = 3\nlet x float = n", "Convert with n as float", "let n = 3\nlet x float = n as float"),
            ("let a byte = 1\nlet b byte = 2\nlet x int = a - b", "Convert with a as int", "let a byte = 1\nlet b byte = 2\nlet x int = a as int - b as int"),
            ("let a = 1\nlet x = 1.5 * ((a & 3) | a)", "Write ((a & 3) | a) as float", "let a = 1\nlet x = 1.5 * ((a & 3) | a) as float"),
            ("var a = [1, 2]\nlet p = &a\nlet b = *p\nb[0] = 5", "let b = (*p)[..] to change *p", "var a = [1, 2]\nlet p = &a\nlet b = (*p)[..]\nb[0] = 5"),
            ("let o ?byte = 3\nlet x int = o else 0", "Convert with (o else 0) as int", "let o ?byte = 3\nlet x int = (o else 0) as int"),
            ("enum V { N(n int), T }\nlet vs = [V.N(1)]\nlet v = vs[0]\nv.n = 5", "is a copy of vs[0]. Write var v = vs[0] to change only the copy",
             "enum V { N(n int), T }\nlet vs = [V.N(1)]\nvar v = vs[0]\nv.n = 5"),
            ("var n = 1\nn += 0.5", "Keep the target a float", "var n = 1.0\nn += 0.5"),
            ("var n = 10\nn *= 0.9", "or assign the converted result with =", "var n = 10\nn = (n as float * 0.9) as int"),
            ("println(7 % 1.5)", "Write a whole number", "println(7 % 2)"),
            ("let n = 7\nlet x float = n % 3", "Convert with (n % 3) as float", "let n = 7\nlet x float = (n % 3) as float"),
            (parse.replace("REPAIR", "return s.to_int()"), "let x = value else { return ... }",
             parse.replace("REPAIR", "return s.to_int() else 0")),
            (parse.replace("REPAIR", "let n int = 0\n    return s.to_int()"), "value else default",
             parse.replace("REPAIR", "let x = s.to_int() else {\n        return 0\n    }\n    return x")),
            (text + 'let x int = "1".to_int()', "let x = value else { return }",
             text + 'let v = "1".to_int()\nlet x = v else {\n    return\n}'),
            (total + "let xs = [1]\nprintln(total(xs))", "Slicing it with xs[..] requires a mutable place. Declare it with var",
             total + "var xs = [1]\nprintln(total(xs[..]))"),
            (total + "var xs = [1]\nprintln(total(xs))", "Slice it with xs[..]", total + "var xs = [1]\nprintln(total(xs[..]))"),
            ("const A [1]int = [1]\nA[0] = 2", "'A' is a const. Copy it into a var",
             "const A [1]int = [1]\nvar a = A\na[0] = 2"),
            (text + 'let s = ",".join(["a"])', 'Write own s = join(["a"], ",")', text + 'own s = join(["a"], ",")\nassert(s == "a")'),
            ('let s = "a"\ns.push("b", 1)', "str has no method 'push'", 'let s = "a"'),
            ("fn f(x int) -> ?int {\n    return Some(x)\n}", "write x instead of Some(x)",
             "fn f(x int) -> ?int {\n    return x\n}"),
            ("fn f() -> ?int => nil", "write none", "fn f() -> ?int => none"),
            ("fn f() -> ?int => None", "write none", "fn f() -> ?int => none"),
            ("fn f() -> ?int => null", "For a missing optional, write none", "fn f() -> ?int => none"),
            ('let f = open("x")', "Write s = io_read(path) else { ... }", 'own s = io_read("x") else { die("no") }'),
            ("let p = malloc(8)\nfree(p)", "Use alloc(T, count)", "let p = alloc(byte, 8)\nfree(p)"),
            ('fn f() {\n    raise "bad"\n}', "panic(message)", 'fn f() {\n    panic("bad")\n}'),
            ('raise("bad")', "panic(message)", 'panic("bad")'),
            ('from "std/text" import trim', 'and the quoted path of a file alone', 'import "std/text"'),
            ("use std::text", "names of the library need no import", 'import "std/text"'),
            ("def f(x int) -> int {\n    return x\n}", "fn name(x int) -> int", "fn f(x int) -> int {\n    return x\n}"),
            ("func f(x int) -> int {\n    return x\n}", "fn name(x int) -> int", "fn f(x int) -> int {\n    return x\n}"),
            ("function f() {}", "fn name(x int) -> int", "fn f() {}"),
            ("class P {\n    x int\n}", "Use struct", "struct P {\n    x int\n}"),
            ("struct P { x int }\nimpl P {\n}", "fn Name.method(value Name)", "struct P { x int }\nfn P.get(p P) -> int => p.x"),
            ("let n = 1\nswitch n {\n}", "Use match x", "let n = 1\nmatch n {\n    _ => {}\n}"),
            ("let n = 1\nswitch (n) {\n}", "Use match x", "let n = 1\nmatch n {\n    _ => {}\n}"),
            ("match 1 {\n    case 1 => {}\n}", "has no case", "match 1 {\n    1 => {},\n    _ => {}\n}"),
            ("if true {\n} elif false {\n}", "write else if", "if true {\n} else if false {\n}"),
            ("if true {\n}\nelif false {\n}", "write else if", "if true {\n}\nelse if false {\n}"),
            ("try {\n} catch e {\n}", "no exceptions", "fn f() {}"),
            ("pub fn f() {}", "remove pub", "fn f() {}"),
            ("async fn f() {}", "Use spawn and join", "fn f() {}"),
            (text + 'let s = "7"\nlet n = s - 1', "operator '-' is not defined for str. For its number, write (s.to_int() else 0)",
             text + 'let s = "7"\nlet n = (s.to_int() else 0) - 1'),
            ("loop {\n    break\n}", "write while true", "while true {\n    break\n}"),
            ("let n = 1\nlet s = n > 0 ? 1 : 2", "Write if n > 0 { 1 } else { 2 }",
             "let n = 1\nlet s = if n > 0 { 1 } else { 2 }"),
            ("println(true ? 1 : 2)", "Write if true { 1 } else { 2 }", "println(if true { 1 } else { 2 })"),
            (text + 'let n = "1".to_int() ?? 0', 'Write ("1".to_int() else 0)', text + 'let n = "1".to_int() else 0'),
            (text + 'let n = "1".to_int()?', "let x = value else return none to pass none on", text + 'let n = "1".to_int() else 0'),
            ("fn f(x int?) {}", "write ?int", "fn f(x ?int) {}"),
            ("match 1 {\n    1 | 2 => {},\n    _ => {}\n}", "Separate them with a comma",
             "match 1 {\n    1, 2 => {},\n    _ => {}\n}"),
            ("enum E { A, B }\nlet n = match E.A {\n    E.A or E.B => 1\n}", "Separate them with a comma",
             "enum E { A, B }\nlet n = match E.A {\n    E.A, E.B => 1\n}"),
            ('concat("a", "b")', "Write s = concat(...). Put own before it if", 'own s = concat("a", "b")'),
            ("println(7 // 2)", "is never closed", "println(7 / 2)"),
            ("let n = 010", "Leave it out, or write 0o for octal", "assert(10 != 0o10)"),
            ("let n = 0_08", "an extra 0", "let n = 8"),
            ("let x = 00.5e1", "an extra 0", "let x = 0.5e1 + 0.0 + 1e05"),
            (text + "let x = -7.5.abs().sqrt()", "Write (-7.5).abs().sqrt() or -(7.5.abs().sqrt())",
             text + 'import "std/math"\nlet n = 7.5\nassert((-7.5).abs().sqrt() == -(-(7.5.abs().sqrt())) and -n.abs() == -7.5)'),
            ("let none = 1", "found keyword 'none'", "let n = 1"),
            ("println('a')", "Write char('a') for the character, or 'a' as int for the number",
             """assert(concat(char('a'), 'a' as int) == "a97")"""),
            ('let c = "ab"[1]\nassert(false, c | 1)', 'Write char(c | 1) for the character, or (c | 1) as int',
             'let c = "ab"[1]\nassert(concat(char(c | 1), (c | 1) as int) == "c99")'),
            ('let c = "ab"[1]\nprintln(pad(c, 3))',
             'Write char(c) for the character, or c as int for the number',
             'let c = "ab"[1]\nassert(concat(pad(char(c), 3), pad(c as int, 3)) == "  b 98")'),
            ("let c = 'a'\nlet n int = c", "Convert with c as int", "let c = 'a'\nlet n int = c as int"),
            ("let n = 1 << 1.5", "a shift count must be an integer, found float", "let n = 1 << 1"),
            ("var n = 1\nn <<= \"a\"", "a shift count must be an integer, found str", "var n = 1\nn <<= 'a' - '`'"),
            # A repair must mean what was meant when it is pasted in.
            ('import "std/map"\nvar m Map[str, int] = Map.new()\nm.set("a", m.get("a") + 1)',
             "Unwrap it with (value else default)",
             'import "std/map"\nvar m Map[str, int] = Map.new()\nm.set("a", (m.get("a") else 0) + 1)'),
            ("let c = 37\nlet f = c * 9 / 5 + 32.0", "Write each int x in it as (x as float)",
             "let c = 37\nlet f = c as float * 9.0 / 5.0 + 32.0"),
            ("let c = 37\nlet f = 1.5 * (c / 3)", "Write c as float / 3.0",
             "let c = 37\nlet f = 1.5 * (c as float / 3.0)"),
            ("let n = 3\nlet x = n * -0.5", "Write n as float", "let n = 3\nlet x = n as float * -0.5"),
            ("let n = 3\nlet x = n * (0.5 + 0.25)", "Write n as float",
             "let n = 3\nlet x = n as float * (0.5 + 0.25)"),
            ("let n = 3\nlet x f32 = n * 0.5", "Write n as f32", "let n = 3\nlet x f32 = n as f32 * 0.5"),
            ("let xs = [3]\nlet x = xs[0] * 0.5", "Write xs[0] as float", "let xs = [3]\nlet x = (xs[0]) as float * 0.5"),
            (total + "var a = [1]\nlet p = &a\nprintln(total(*p))", "Slice it with (*p)[..]",
             total + "var a = [1]\nlet p = &a\nprintln(total((*p)[..]))"),
            ("fn f(n int) -> ?float {\n    return n\n}", "expected float, found int. Convert with n as float",
             "fn f(n int) -> ?float {\n    return n as float\n}"),
            ("fn f(n int, m int) -> ?float {\n    return n / m\n}", "Write n as float / m as float",
             "fn f(n int, m int) -> ?float {\n    return n as float / m as float\n}"),
            ("let n = 3\nlet small i32 = 1\nlet x = n + small", "Write small as int",
             "let n = 3\nlet small i32 = 1\nlet x = n + small as int"),
            ("let n = 3\nlet small i32 = 1\nlet x = small % (n + 1)", "Write small as int",
             "let n = 3\nlet small i32 = 1\nlet x = small as int % (n + 1)"),
            ("let n = 3\nlet x i32 = n * 2", "i32 cannot hold every int", "let n = 3\nlet x = n * 2"),
            ("fn f(x ?int) {\n    let n int = x else 0\n    let y uint = n + 1\n}", "uint cannot hold every int",
             "fn f(x ?int) {\n    let n int = x else 0\n    let y = n + 1\n}"),
        ]
        for wrong, message, repaired in cases:
            with self.subTest(code=wrong):
                self.check(wrong, message)
                self.check(repaired)

    def follow(self, source, out):
        # What a hint leads to compiles, warns about nothing and leaks nothing.
        self.source.write_text(source)
        self.invoke("check", "--strict", "main.pylos")
        self.assertEqual(self.invoke("run", "--leaks", "main.pylos").stdout.decode(), out)

    def test_a_missing_function_names_the_code_to_write(self):
        head = 'import "std/io"\nimport "std/text"\nvar b = Builder.new()\n'
        unknown = "unknown function '{}'. Write {}".format
        method = "Builder has no method '{}'. Write {}".format
        cases = [
            # What does not exist, the message, the advice followed and what that prints.
            ('write_file("f", "hi")', unknown("write_file", 'if not io_write(path, s) { ... }'),
             'if not io_write("f", "hi") { panic("no") }', ""),
            ('print(read_file("f"))', unknown("read_file", 's = io_read(path) else { ... }. Put own before it if nothing needs it after this block, or let if something keeps it and has to free it later'),
             'own s = io_read("f") else { panic("no") }\nprint(s)', "hi"),
            ('print(parse_int("+07"))', unknown("parse_int", 'let n = s.to_int() else { ... }'),
             'let n = "+07".to_int() else { panic("no") }\nprint(n)', "7"),
            ("print(format_int(-5))", unknown("format_int", "-5").replace("Write", "print, concat and add take it as it is. Write"), "print(-5)", "-5"),
            ("print(format_float(0.5, 2))", unknown("format_float", "fixed(0.5, 2)"),
             "print(fixed(0.5, 2))", "0.50"),
            ("b.add_int(-7)", method("add_int", "b.add(n)"), "b.add(-7)", "-7"),
            ("b.add_float(2.5, 0)", method("add_float", "b.add(fixed(x, places))"), "b.add(fixed(2.5, 0))", "2"),
        ]
        for wrong, message, repaired, output in cases:
            with self.subTest(code=wrong):
                self.assertEqual(self.check(head + wrong, "Write")["message"], message)
                self.script(head + repaired + "\nprint(b.view())", output.encode())
        self.script(head + 'fn format_int(n int) -> int => n + 1\nfn Builder.add_int(b *Builder, n int) { b.add("own ", n) }\n'
                    'b.add_int(format_int(1))\nprint(b.view())', b"own 2")

    def test_a_repair_for_a_copy_changes_the_original(self):
        head = ('import "std/list"\nstruct Item { stock int }\nfn Item.add(i *Item) { i.stock += 1 }\n'
                'struct Shop { item Item }\nfn fill() -> List[Item] {\n    var xs List[Item] = List.new()\n'
                '    xs.push(Item { stock: 5 })\n    return xs\n}\nlet items = fill()\nvar shop = Shop { item: Item { stock: 5 } }\n'
                'let at = &shop.item\n')
        for place in ("items[0]", "items[1 - 1]", "shop.item", "*at"):
            for change, result in (("item.stock -= 3", b"2\n"), ("item.add()", b"6\n")):
                with self.subTest(place=place, change=change):
                    body = f"{change}\nprintln(({place}).stock)"
                    self.check(f"{head}let item = {place} // one\n{body}",
                               f"'item' is a copy of {place}. Write var item = {place} to change only the copy, "
                               f"or let item = &{place} to change {place}")
                    for repair, printed in ((f"var item = {place}", b"5\n"), (f"let item = &{place}", result)):
                        self.source.write_text(f"{head}{repair}\n{body}")
                        self.assertEqual(self.invoke("main.pylos").stdout, printed)
        # A pointer to an array does not index its items, so an array is sliced.
        grid = "var grid = [[1, 2], [3, 4]]\n"
        self.check(grid + "let row = grid[1]\nrow[0] = 9",
                   "Write var row = grid[1] to change only the copy, or let row = grid[1][..] to change grid[1]")
        for repair, printed in (("var row = grid[1]", b"3\n"), ("let row = grid[1][..]", b"9\n")):
            self.source.write_text(f"{grid}{repair}\nrow[0] = 9\nprintln(grid[1][0])")
            self.assertEqual(self.invoke("main.pylos").stdout, printed)
        # Nothing else was read from a place, so var is the repair.
        for code in ("let item = 1\nitem = 2", "struct P { x int }\nlet a = P { x: 1 }\nlet item = a\nitem.x = 2"):
            self.check(code, "Declare it with var")

    def test_a_repair_keeps_the_value(self):
        head = "let a byte = 200\nlet b byte = 100\nlet c byte = 1\nlet d byte = 2\nlet n = 57\n"
        # Converting a result is too late once narrow arithmetic has wrapped.
        for wrong, message, repaired, printed in (
            ("println((a + b) / 2.0)", "Write each byte x in it as (x as float)",
             "println((a as float + b as float) / 2.0)", b"150\n"),
            ("println(10.0 + (c - d))", "Write each byte x in it", "println(10.0 + (c as float - d as float))", b"9\n"),
            ("println(a + b + n)", "Write each byte x in it as (x as int)", "println(a as int + b as int + n)", b"357\n"),
            ("let x float = -c\nprintln(x)", "Write each byte x in it", "let x float = -(c as float)\nprintln(x)", b"-1\n"),
            ("let x int = -c\nprintln(x)", "Write each byte x in it", "let x int = -(c as int)\nprintln(x)", b"-1\n"),
            ("let x float = n / 10 % 10\nprintln(x)", "Convert with (n / 10 % 10) as float",
             "let x float = (n / 10 % 10) as float\nprintln(x)", b"5\n"),
            ("let s i8 = -1\nprintln(c > s)", "Write c as int > s as int",
             "let s i8 = -1\nprintln(c as int > s as int)", b"true\n"),
        ):
            with self.subTest(code=wrong):
                self.check(head + wrong, message)
                self.source.write_text(head + repaired)
                self.assertEqual(self.invoke("main.pylos").stdout, printed)
        # A float has no bit operators, and ~ depends on the width, so there is no rewrite to name.
        for code in ("println((a & 3) + c + 0.5)", "let x float = ~a + c"):
            self.assertNotIn("(x as", self.check(head + code, "")["message"])
        # A mix further in is reported first.
        self.check(head + "println((a >> 1) * (b / 2.5))", "Write b as float")
        self.check("let x ?i32 = 2.5", "expected i32, found float. Write a whole number")
        # No type holds both, so there is no conversion to name.
        for code in ("let u uint = 1\nlet i = -1\nprintln(u > i)", "let u uint = 1\nlet i i32 = -1\nprintln(u == i)"):
            found = self.check(code, "Neither holds every value of the other")
            self.assertNotIn(" as ", found["message"])

    def test_a_missing_value_names_the_empty_one(self):
        for wrong, name, head in (("var xs List[int]", "xs List[int]", "List"), ("let m Map[str, int]", "m Map[str, int]", "Map"),
                                  ("var b Builder", "b Builder", "Builder")):
            with self.subTest(code=wrong):
                imports = f'import "std/{dict(List="list", Map="map", Builder="text")[head]}"\n'
                repair = f"own {name} = {head}.new()"
                self.check(imports + wrong, f"a variable needs a value. Write {repair}")
                self.check(imports + repair)
        for wrong in ("var n", "const N int"):
            self.check(wrong, "a variable needs a value. Add = and the value")
        self.check("var g Far", "a variable needs a value. If Far is a struct, write var g = Far { .. }")
        head = "struct P { x int, s str }\nstruct Q[T] { v T }\nenum C { A(n int), Red }\nfn f() {\n    "
        for wrong, right in (("var g P", "var g = P { .. }"), ("let g P", "var g = P { .. }"), ("var n int", "var n = 0"), ("var n: u16", "var n u16 = 0"),
                             ("var x float", "var x = 0.0"), ("var s str", 'var s = ""'), ("var b bool", "var b = false"), ("var p *P", "var p *P = null"),
                             ("var q Q[int]", "var q Q[int] = Q { .. }"), ("var c C", "var c C = C.Red"), ("var a [3]P", "var a [3]P = [P { .. }; 3]"),
                             ("var m [2][4]byte", "var m [2][4]byte = [[0; 4]; 2]"), ("var v []int", "var v []int = []"), ("let o ?int", "var o ?int = none")):
            with self.subTest(code=wrong):
                self.source.write_text(head + wrong + "\n}\nf()\n")
                item = json.loads(self.invoke("check", "--json", "main.pylos", status=1).stdout)["diagnostics"][0]
                self.assertIn(f"a variable needs a value. Write {right}", item["message"])
                self.assertEqual(self.edited(head + wrong + "\n}\nf()\n", item["suggest"]), head + right + "\n}\nf()\n")
                self.check(head + right + "\n}\nf()\n")
        # An optional without a value can only be none.
        self.assertEqual(self.fixed("var o ?int\nprintln(o == none)")[0], "var o ?int = none\nprintln(o == none)")

    def test_var_in_a_header_names_both_ways_to_hold_the_value(self):
        head = "fn next(n int) -> ?int => if n > 0 { n } else { none }\nvar n = 3\n"
        for wrong, own, right in (
            ("if var x = next(n) {\n    x += 1\n    println(x)\n}\n", "if own x = next(n)", "if let x = next(n)"),
            ("while var x = next(n) { x -= 1; n = x }\n", "while own x = next(n)", "while let x = next(n)"),
            ("let found = 1\nif n > found { n = 0 } else if var x = next(n) {\n    x += 1\n}\n", "if own x = next(n)", "if let x = next(n)")):
            with self.subTest(code=wrong):
                item = self.check(head + wrong, f"takes the value of an optional with let or own, not with var. Write {own} if this block has to free the value, or else {right}. "
                                  "To change it, declare a var with another name inside")
                # Which of the two is right depends on the function, and so there is no edit.
                self.assertNotIn("suggest", item)

    def test_a_keyword_is_a_name_only_where_a_name_belongs(self):
        for code, message in (
            ("struct Node { test ?*Node }", "expected an identifier, found keyword 'test'. Choose another name"),
            ("let match = 3", "expected an identifier, found keyword 'match'. Choose another name"),
            ("fn f(for int) {}", "expected an identifier, found keyword 'for'. Choose another name"),
            ("let x = test", "expected a value, found keyword 'test'. If it is meant as a name, choose another name"),
            ("return let x = 1", "expected a value, found keyword 'let'. Declare the variable on a line of its own and use its name here"),
            ("match var {}", "expected a value, found keyword 'var'. Declare the variable on a line of its own and use its name here"),
            ("let x = while true {}", "expected a value, found keyword 'while'. A loop has no value. Let it change a var that stands before it"),
            ("let x = return 1", "expected a value, found keyword 'return'. return is a statement and has no value"),
            ("let x = and 1", "expected a value, found keyword 'and', which stands after a value"),
            ("let x = struct { a int }", "expected a value, found keyword 'struct'. Declare it at the top of the file and use its name here"),
            ("let x =\nlet y = 2", "the line before ends in '=', so a value has to follow"),
            ("let x if = 1", "expected a type, found keyword 'if'"),
            ("let var x = 1", "expected an identifier, found keyword 'var'. One word declares a variable. Write let x or var x"),
            ("struct S {\n    a int\n    fn f(s *S) {}\n}", "A method stands outside the braces of its type, as in fn S.f(x *S)"),
            ("struct S[T] {\n    a T\n    fn f(self) {}\n}", "A method stands outside the braces of its type, as in fn S.f[T](x *S[T])"),
        ):
            with self.subTest(code=code):
                item = self.check(code, message)
                self.assertTrue(item["message"].endswith(message), item["message"])
        for code, right in (("struct S { a int, var x int }", "struct S { a int, x int }"), ("fn f(let x int) {}", "fn f(x int) {}"),
                            ("for i, let x in [1] {}", "for i, x in [1] {}"), ("let let x = 1", "let x = 1")):
            with self.subTest(code=code):
                self.assertEqual(self.edited(code, self.check(code, "found keyword")["suggest"]), right)
                self.check(right)

    def test_str_and_bytes_name_the_way_across(self):
        head = "fn size(b []byte) -> int => len(b)\nfn show(s str) { println(s) }\nstruct M { body str }\nlet m = M { body: \"a b\" }\n"
        item = self.check(head + "println(size(m.body))", "A str has functions of its own, which pylos doc str lists. For its bytes, only to read, write view(data(m.body), len(m.body))")
        self.assertNotIn("suggest", item)
        self.check(head + "println(size(view(data(m.body), len(m.body))))")
        self.check(head + 'println(size("ab"))', 'write let s2 = "ab" and then view(data(s2), len(s2))')
        self.check(head + "fn f(b []int) {}\nf(m.body)", "expected []int, found str")
        self.check('let s = "aa"\nprintln(count(s, "a"))', "expected []str, found str. For how often a text is in it, write s.count(text)")
        code = head + "fn f(b []byte) { show(b[1..]) }"
        item = self.check(code, "expected str, found []byte. Write text(b[1..]), which borrows the bytes")
        self.assertEqual(self.edited(code, item["suggest"]), head + "fn f(b []byte) { show(text(b[1..])) }")

    def test_a_suggestion_does_not_break_the_syntax(self):
        for code in ("struct R { a int?[], b int }", "enum Shape {\n    Circle ?? (radius float),\n    Dot\n}",
                     "let x = { 1 } ?? 2", "for y of R { 1 } {}"):
            with self.subTest(code=code):
                self.source.write_text(code)
                item = json.loads(self.invoke("check", "--json", "main.pylos", status=1).stdout)["diagnostics"][0]
                self.assertNotIn("fix", item)
                if "suggest" in item:
                    self.source.write_text(self.edited(code, item["suggest"]))
                    self.invoke("check", "main.pylos")
        # The same mistake once more on the line is not its fault.
        item = self.check("let o ?int = 1\nlet p ?int = 2\nprintln(o ?? 1, p ?? 2)", "there is no ??. Write (o else 1)")
        self.assertEqual(item["suggest"]["edits"][0]["text"], "(o else 1)")
        self.check("var n = 3\nif n > 0 {\n    --n  is the count\n}", "there is no --. A comment starts with //")

    def check_places(self, cases):
        for code, line, column, message in cases:
            with self.subTest(code=code):
                error = self.check(code, message)
                self.assertEqual((error["line"], error["column"]), (line, column))

    def test_type_errors_say_what_to_write(self):
        def text(values, name="s"):
            return f"is not defined for str. Write own {name} = concat({values}), or pass several values to print"
        self.check_places((
            ('let x = "a" + 5', 1, 9, "operator '+' " + text('"a", 5', "x")),
            ('let x = 5 + "a"', 1, 9, "operator '+' " + text('5, "a"', "x")),
            ('let s = "a b"\nprintln(s.words() == s.words())', 2, 9, "operator '==' is not defined for a type that only the library uses"),
            ('let n = 5\nprintln("n=%d" % n)', 2, 9, "operator '%' is not defined for str. Pass several values to print, or write s = concat(a, b). Put own before it if"),
            ("enum C { Red, Green }\nlet c = C.Gren", 2, 9, "unknown case 'C.Gren', did you mean 'Green'?"),
            ("struct P { name int }\nlet p = P { nam: 1 }", 2, 13, "P has no field 'nam', did you mean 'name'?"),
            ("struct P { x int }\nlet p = P { x: 1, x: 2 }", 2, 19, "duplicate field 'x'"),
            ("struct Point { x int }\nlet p = Pont { x: 1 }", 2, 9, "unknown struct 'Pont', did you mean 'Point'?"),
            ("struct P[T] { a T }\nlet p ?P[int, int] = none", 2, 8, "'P' takes 1 type argument, found 2"),
            ("struct Q[A, B] { a A, b B }\nlet q ?Q[int] = none", 2, 8, "'Q' takes 2 type arguments, found 1"),
            ("for i in 5 {}", 1, 10, "cannot iterate over int. Write for i in 0..5"),
            ("for i in 2.5 {}", 1, 10, "cannot iterate over float"),
            ('let s = "5"\nlet n = s as int', 2, 9, 'cannot cast str to int. Write s.to_int(), which gives a ?int'),
            ('let s = "5"\nlet n = s as f32', 2, 9, 'cannot cast str to f32. Write s.to_float(), which gives a ?float'),
            ("let n = 5\nlet s = n as str", 2, 9, "cannot cast int to str. Write own s = concat(n)"),
            ("struct P { x int }\nlet p = P { x: 1 }\nlet b = p < p", 3, 9, "operator '<' is not defined for P. Compare its fields"),
            ("struct P { x int, y thread }\nstruct Q { p P }\nlet q = Q { .. }\nlet b = q == q", 4, 9,
             "operator '==' is not defined for Q. Its field 'p.y' has type thread, which has none. Compare the fields that matter"),
            ("struct P { h ?Heap[int] }\nlet p = P { .. }\nlet b = p != p", 3, 9, "Its field 'h' has type Heap[int], which has fields that only std/heap can see, because they start with _"),
            ("fn f(a []thread, b []thread) -> bool => a == b", 1, 41, "operator '==' is not defined for []thread. Its item has type thread, which has none"),
            ("struct W { t thread }\nfn f(a List[W]) -> bool => a == a", 2, 28, "Its part '[].t' has type thread, which has none"),
            ("fn f(a thread, b thread) -> bool => a == b", 1, 37, "operator '==' is not defined for thread. A thread has none. Keep a number with it and compare that"),
            ("println([1, 2] < [1, 3])", 1, 9, "operator '<' is not defined for [2]int. Compare the items in a loop"),
            ("own xs = List.from([1])\nlet b = xs < xs", 2, 9, "is not defined for List[int]. Compare the items in a loop"),
            ("let a ?int = 1\nlet b = a < a", 2, 9, "operator '<' is not defined for ?int. Unwrap it"),
            ('own xs = List.from([1])\nlet b = xs == ["a"]', 2, 16, "expected int, found str"),
            ('var xs = [1]\nvar ys = ["a"]\nlet b = xs[..] == ys[..]', 3, 9, "expected []int, found []str"),
            ("let xs = [1, 2]\nlet b = xs == [1, 2, 3]", 2, 15, "expected [2]int, found [3]int"),
            ("own xs = List.from([1])\nlet b = xs == 1", 2, 9, "expected List[int], found int"),
            ("enum E { A, B, A }", 1, 16, "duplicate case 'A'"),
            ("enum E { }", 1, 1, "an enum needs at least one case"),
        ))

    def test_syntax_errors_say_what_to_write(self):
        types = "types go in [ ], as in fn f[T](x T) and List[int]"
        name = "expected an identifier, found keyword 'in'. Choose another name"
        self.check_places((
            ("let x = 1.", 1, 10, "a float needs a digit after the point. Write 1.0"),
            ("let x = 1.\nlet y = 2", 1, 10, "a float needs a digit after the point. Write 1.0"),
            ("let x = (1. + 2.0)", 1, 11, "a float needs a digit after the point. Write 1.0"),
            ("let x = .5", 1, 9, "a float needs a digit before the point. Write 0.5"),
            ("struct S {\n    in int\n}", 2, 5, name),
            ("let in = 1", 1, 5, name),
            ("if 1 in [1] {}", 1, 6, "in belongs to for"),
            ("let x = \u201chi\u201d", 1, 9, "quotes are straight, as in \"text\" or 'a'"),
            ("let caf\u00e9 = 1", 1, 8, "names use ASCII letters, digits and '_'"),
            ("fn f<T>(x T) -> T => x", 1, 5, types),
            ("struct P<T> { x T }", 1, 9, types),
            ("fn f(x List<int>) {}", 1, 12, types),
            ("var xs List<int> = List.new()", 1, 12, types),
        ))
        # A method can follow the point on the next line.
        self.check("fn int.half(n int) -> int => n / 2\nlet x = 8.\n    half()")
        error = self.invoke("fmt", "-", data=b"(" * 300, status=1).stderr
        self.assertIn(b"-:1:257: error: brackets nest more than 256 levels deep. Split the expression", error)

    def test_habits_from_other_languages_name_the_repair(self):
        values = ("functions are not values. Name one for sort_by, as in sort_by(users, older). "
                  "Elsewhere, match on an enum, or pass a record with a method to a generic function")
        places = [(code, 1, column, values) for code, column in (
            ("let f = |x| x + 1", 9), ("let f = || 1", 9), ("f(1, |x| x + 1)", 6), ("let f = fn(x int) -> int => x", 9),
            ("sort_by(xs, fn(a int, b int) -> bool => a > b)", 13), ("fn f(g fn(int) -> int) {}", 8),
            ("let f = func(x int) int { return x }", 16), ("let f = function(x) { return x }", 21), ("let f = lambda x: x + 1", 16),
            ("let f = x => x + 1", 11), ("let f = (x) => x + 1", 13), ("let f = () => 1", 10), ("let f = (a, b) => a", 11),
            ("let f = (a int, b int) => a", 12), ("xs.map(x => x + 1)", 10), ("xs.map((a, b) => a)", 10))]
        text = "str has no method "
        self.check_places((
            *places,
            # What looks similar keeps its own message.
            ("let t = (1, 2)", 1, 11, "there are no tuples"),
            ("fn f(x int => x", 1, 5, "this '(' is never closed"),
            ("match v { Value.Text(text str) => 1 }", 1, 27, "expected ',' or ')'"),
            ("x => 3", 1, 3, "expected a newline or ';'"),
            ("let x = 2 ** 8", 1, 11, 'there is no **. Multiply in a loop, or write x.pow(y) for a float'),
            ("let n = 3\nlet x = n**n", 2, 10, "there is no **"),
            ("var x = 1\n++x", 2, 1, "there is no ++. Write x += 1"),
            ("var x = 1\n--x", 2, 1, "there is no --. Write x -= 1"),
            ("let x = 1\nif x > 0:\n    println(x)", 2, 9, "a body needs { }, as in if x > 0 { ... }"),
            ("let x = 1\nif (x > 0) println(x)", 2, 12, "a body needs { }, as in if x > 0 { ... }"),
            ("let x = 1\nif (x) = 1 {}", 2, 8, "write == to compare"),
            ('println!("a")', 1, 8, "there are no macros. Write println(...)"),
            ("var x = 1\nlet p = &mut x", 2, 14, "there is no mut. Write &x, with x declared by var"),
            ("switch 1 { }", 1, 8, "there is no switch. Use match"),
            ("let p = new P", 1, 13, "there is no new. Write Point { x: 1, y: 2 }, or List.new() for a type with that function"),
            ("let r = await f()", 1, 15, "there is no async. Use spawn and join"),
            ("let b = 1 === 1", 1, 13, "write == to compare"),
            ("let b = 1 !== 1", 1, 13, "write != to compare"),
            ("let x ?int = 1\nif x is none {}", 2, 6, "write == to compare"),
            ("var xs []int = []int{1, 2}", 1, 18, "write only the items of an array, as in [1, 2]"),
            ("let s = input()", 1, 9, "unknown function 'input'. Write line = io_read_line() else { ... }. Put own before it if"),
            ('let n = parseInt("1")', 1, 9, "unknown function 'parseInt'. Write let n = s.to_int() else { ... }"),
            ('let n = parseFloat("1")', 1, 9, "unknown function 'parseFloat'. Write let x = s.to_float() else { ... }"),
            ("let x = float64(1)", 1, 9, "unknown function 'float64'. Write x as int or x as float"),
            ("let s = String(1)", 1, 9, "unknown function 'String'. Write own s = concat(1)"),
            ('let s = "a".strip()', 1, 9, text + "'strip'. Use trim"),
            ('let b = "a".startsWith("a")', 1, 9, text + "'startsWith'. Use starts_with"),
            ('let b = "a".endswith("a")', 1, 9, text + "'endswith'. Use ends_with"),
            ('let b = "a".includes("a")', 1, 9, text + "'includes'. Use contains"),
            ('let i = "a".indexOf("a")', 1, 9, text + "'indexOf'. Use find"),
            ('let c = "a".charAt(0)', 1, 9, text + "'charAt'. Write \"a\"[0], which is a byte"),
            ('let n = "a".length()', 1, 9, text + "'length'. Write len(\"a\")"),
            ('let s = "a".toUpperCase()', 1, 9, text + "'toUpperCase'. Write own s = \"a\".to_upper()"),
            ('import "std/list"\nlet xs List[int] = List.new()\nprintln(xs.size())', 3, 9, "has no method 'size'. Write len(xs)"),
            ('import "std/map"\nlet m Map[int, int] = Map.new()\nprintln(m.containsKey(1))', 3, 9, "has no method 'containsKey'. Use has"),
            ('import "std/map"\nvar m Map[int, int] = Map.new()\nm.put(1, 2)', 3, 1, "has no method 'put'. Use set"),
            ('import "std/map"\nvar m Map[int, int] = Map.new()\nprintln(m.size())', 3, 9, "has no method 'size'. Write len(m)"),
        ))
        # Two signs and two stars are operators here.
        self.check("var n = 3\nvar p = &n\nlet x = 2 **p\nlet y = ++n\nlet z = --n")

    def test_an_error_gives_the_code_to_write(self):
        lib = 'import "std/list"\nimport "std/map"\nimport "std/text"\nstruct P { x int, y int }\n'
        lib += 'enum Shape { Circle(r float), Square }\nfn find(s str) -> ?int => s.to_int()\nfn change(c *P) {}\n'
        cases = (
            # Messages that pointed the wrong way.
            ("let m Map[str, int] = Map.new()\nprintln(m.get(\"a\", 0))", 'get takes only the key. Write (m.get("a") else 0)'),
            ('let s = format!("{} {}", 1, 2)', 'there are no macros. Write s = concat("n = ", n)'),
            ('if let Some(v) = find("1") { println(v) }', 'An optional holds a plain value. Write if let v = find("1")'),
            ('while let Ok(v) = find("1") { println(v) }', 'there is no Ok. An optional holds a plain value. Write while let v = find("1")'),
            ("fn f() {\n    const x = 1\n}", "const belongs at the top level of a file. In a function write let x = 1"),
            ("let p = P(1, 2)", "it is a struct. Write P { x: 1, y: 2 }"),
            ("let p = P(1)", "Write P { x: ..., y: ... }"),
            ("let s = Shape(1)", "it is a type. Name a case, as in Shape.Circle"),
            ("let xs List[int] = List()", "it is a type. Write own xs List[int] = List.new()"),
            ("println(7 // 2)", "this '(' is never closed, because // starts a comment. Integer division is /, as in total / 2"),
            ('let c = "a"[0]\nprintln(string(c))', "For the character write char(c), for its number write c as int"),
            ("println(string(3))", "print, concat and add take it as it is. Write 3"),
            ('for line in "a\\nb" { println(line) }', "line is a byte, because a for over a str gives bytes. Write for line in s.lines()"),
            ('for line in "a\\nb" { println(line.trim()) }', "Write for line in s.lines()"),
            ('for word in "a b" { println(word) }', "Write for word in s.words()"),
            # The receiver of a method is not one of its arguments.
            ("let p = P { x: 1, y: 2 }\nlet b = Builder.new()\nb.add()", "'Builder.add' expects 1 argument, got 0. It takes (s str)"),
            ("find()", "'find' expects 1 argument, got 0. It takes (s str)"),
            ('import "std/math"\nlet n = max([1, 2])', "'max' expects 2 arguments, got 1. For a whole slice, start with var best = xs[0] and write best = max(best, x) in a loop"),
            # Messages that named no repair.
            ('println("-" * 3)', '''str has no *. Write pad("", 3, '-')'''),
            ('println("n" + 3)', 'print takes several values. Write "n", 3'),
            ("fn f() { return 1 }", "expected void, found int. For a result, write -> int after the parameters of f"),
            ("let x = match 1 { 1 => { 2 }, _ => 3 }", "use match as a statement and assign to a var declared before it"),
            ("let a = 1 if true else 2", "write if true { 1 } else { 2 }"),
            ("let a = true ? 1 : 2", "there is no ?:. Write if true { 1 } else { 2 }"),
            ('let a = find("1") ?? 2', 'there is no ??. Write (find("1") else 2)'),
            ('fn f() -> ?int {\n    let a = find("1")?\n    return a\n}', 'To pass none on, write find("1") else return none'),
            ("let a int? = 1", "write ?int, with the ? first"),
            ('let a = find("1") or 2', 'or takes two bools. For a default write (find("1") else 2)'),
            ('let a = find("1").unwrap()', '?int may be none. Write (find("1") else die("why"))'),
            ('let a = find("1").unwrap_or(2)', '?int may be none. Write (find("1") else 2)'),
            ('println(find("1").is_none())', '?int may be none. Write find("1") == none'),
            ('println(find("1").is_some())', '?int may be none. Write find("1") != none'),
            ("let p ?P = none\nprintln(p?.x)", "there is no ?. for an optional. Unwrap it first, as in if let x = p { ... x.x ... }"),
            ("for i in 0..10 step 2 {}", "write 0..10 by 2"),
            ("for i in (0..10).step_by(2) {}", "write 0..10 by 2"),
            ("for i in (0..10).rev() {}", "to count down, write 9..=0 by -1"),
            ("let n = 3\nfor i in (0..n).rev() {}", "to count down, write n - 1..=0 by -1"),
            ("for i in (0..=3).rev() {}", "to count down, write 3..=0 by -1"),
            ("let r = (0..3)", "a range is not a value. It stands alone after in, as in for i in 0..3"),
            ("let xs = [1]\nfor i, x := range xs {}", "write for i, x in xs"),
            ("let xs = [1]\nfor i := range xs {}", "Write for i in 0..xs to count up to a number, or for i, _ in xs for each index of a collection"),
            ("for i := range 3 {}", "write for i in 0..3"),
            ("let xs = [1]\nfor i, x in enumerate(xs) {}", "Write for i, x in xs"),
            ("let xs = [1]\nfor (i, x) in xs.iter().enumerate() {}", "write for i, x in xs"),
            ("let xs = [1]\nfor (const x of xs) {}", "write for x in xs"),
            ("for (int i = 0; i < 9; i += 2) {}", "write for i in 0..9 by 2"),
            ("for i := 1; i <= 9; i++ {}", "write for i in 1..=9"),
            ("for {}", "write while true { }"),
            ("for x {}", "write for i in 0..n, for item in items, or while for a loop with a condition"),
            ("var x = 1\nlet x = 2", "duplicate local 'x'. Assign with x = 2 and declare the first with var, or choose another name"),
            ('let x = "1"\nlet x = 2', "duplicate local 'x'. The first is str and keeps its type, so choose another name"),
            ("let xs List[int] = List.new()\nprintln(xs.is_empty())", "Write len(xs) == 0"),
            ("let n = 1\nprintln(n.to_string())", "print, concat and add take it as it is. Write n"),
            ("let m Map[str, int] = Map.new()\nlet k = m.keys()", "Write for key, value in m"),
            ('var m Map[str, int] = Map.new()\ndelete(m, "a")', 'Write m.remove("a")'),
            ('var m Map[str, int] = Map.new()\ndel m["a"]', 'write m.remove("a")'),
            ('var m Map[str, int] = Map.new()\nm.entry("a").or_insert(0)', 'Write *m.at("a") += 1'),
            ('let m = {"a": 1}', 'a Map has no literal. Declare it, as in m Map[str, int] = Map.new(), then write m.set("a", 1) for each entry. Put own before'),
            ("let p P = { x: 1, y: 2 }", "a record starts with its type. Write P { x: 1, y: 2 }"),
            ("let p = P(x=1, y=2)", "write P { x: 1, y: 2 }"),
            ("find(s=1)", "arguments have no names. Pass them in order"),
            ("let xs = [2, 1]\nsort(xs, key=1)", "a sort takes the name of a function that says what comes first"),
            ("fn f(x int = 1) {}", "a parameter has no default value"),
            ("fn f(xs ...int) {}", "Take a slice, as in xs []int, and pass it [1, 2, 3]"),
            ("fn (c *P) add(n int) {}", "a method starts with the name of its type. Write fn P.add(c *P, n int)"),
            ("var a = 1\nvar b = 2\na, b = b, a", "there are no tuples. To swap, write let old = a, then a = b and b = old"),
            ('v, err := find("1")', 'a function gives one value. Return a struct, or ?T for one that can be missing, and write let v = find("1") else return'),
            ("let (a, b) = f()", "there are no tuples. Declare each name with a let of its own"),
            ("total = 1", "unknown name 'total'. To declare it, write let total = 1, or var total = 1 where it changes"),
            ("let x number = 1", "unknown type 'number'. Write int for a whole number or float for one with a fraction"),
            ("let xs int[] = f()", "write []int, with the brackets first"),
            ("let xs int[] = []", "write xs List[int] = List.new(). Put own before it if nothing needs it after this block, or var if something keeps it"),
            ("let s = Shape::Square", "names are joined by a point. Write Shape.Square"),
            ("struct Cell { x int }\nvar p = Cell { x: 1 }\nlet c = &p\nprintln(c->x)", "a point reaches through a pointer too. Write c.x"),
            ('println(arg(0) else "x")', 'arg gives a str, not an optional. Write arg(0, "x") for a default'),
            ("var xs = [1]\nprintln(xs[1] else 0)", "Test it, as in if 1 < len(xs) { xs[1] } else { 0 }"),
            ("go find(1)", "a thread starts with let t = spawn f(x) and ends with join(t)"),
            ("os.Exit(1)", "unknown name 'os'. Write exit(status), or die(\"reason\") for status 1 with a message"),
            ("exit()", "'exit' expects a status. Write exit(0)"),
            ('exit("no")', 'exit takes a status from 0 to 255. Write die("no")'),
            ("exit(256)", "exit status 256 is outside 0..=255"),
            ('for w in "a b".fields() {}', """the bytes to split on. Write "a b".words() to split on any whitespace"""),
            ('println(strings.Count("ab", "a"))', "unknown name 'strings'. Write s.count(part)"),
            ('println(utf8.RuneCountInString("a"))', "unknown name 'utf8'. Write s.char_count()"),
            ("println(sys.argv[1])", "Write arg(i) for an argument and argc() for their number"),
            ('println(fmt.Sprintf("a"))', "unknown name 'fmt'. Write s = concat("),
            ('println(strings.Contains("ab", "a"))', "unknown name 'strings'. A str has methods, as in s.contains(part)"),
            ("let t = time.now()", "unknown name 'time'. Write time() for seconds as a float"),
            ("assert_eq(1, 2)", "Write assert(1 == 2)"),
            ("assert_eq!(1, 2)", "there are no macros. Write assert(1 == 2)"),
            ("var xs List[int] = List.new()\nxs = append(xs, 1)", "Write xs.push(1) as a statement of its own"),
            ("var xs List[int] = [1, 2]", "expected List[int], found [2]int. A List has a copy of the items. Write own xs List[int] = List.from([1, 2])"),
            ('for c in "ab".chars() {}', 'Write for c in "ab", which gives each byte. "ab".char_count() is the number of characters'),
            ("var xs = [1, 2]\nprintln(xs.contains(2))", "Write count(xs[..], 2) > 0"),
            ("let xs = [1, 2]\nprintln(xs.contains(2))", "Only an array in a var can be sliced. Declare one, then write count(xs[..], 2) > 0"),
            ('println(chr(65))', "unknown function 'chr'. Write char(65)"),
            ('println(ord("a"[0]))', """A character is a number already. Write "a"[0] as int"""),
            ('let s = "ab"\nlet t str = s[0]', "expected str, found byte. Write char(s[0])"),
            ("let t str = 3", "expected str, found int. Write own t str = concat(3)"),
            ('let n int = "3"', 'expected int, found str. Write 3 without quotes'),
            ("match 3 { 1..=5 => {}, _ => {} }", "a pattern is a single value"),
            ("let xs = [x * 2 for x in ys]", "there are no comprehensions. Fill a List in a loop"),
            ('let n = "3".parse::<int>()', "a call names no types. To read a number, write s.to_int() or s.to_float()"),
            ("println(`a`)", "Text stands in double quotes and holds no values"),
            ("import math", "names of the library need no import. Remove the line"),
            ('import "fmt"', "Remove the import. print, println and concat are built in"),
            ('import "strings"', 'Remove the import. Names of the library need none'),
        )
        for code, message in cases:
            with self.subTest(code=code):
                self.check((lib if not code.startswith("import") else "") + code, message)

    def test_a_message_names_what_the_program_wrote(self):
        key = "a Map key must be a string, integer, bool or enum, found "
        start = 'import "std/map"\nstruct Point { x int }\n'
        arm = "this match gives a value, so every arm is a value. To {} from an arm, use match as a statement".format
        count = "fn count_by[T, F](xs []T, wanted F) -> int => len(xs)\n"
        self.check_places((
            (start + "var m Map[Point, int] = Map.new()\n*m.at(Point { x: 1 }) = 2", 4, 2, key + "Point"),
            (start + "fn f(m *Map[float, int]) -> bool => m.has(1.0)", 3, 37, key + "float"),
            (start + "fn f[K](k K) {\n    var m Map[K, int] = Map.new()\n    m.set(k, 1)\n}\nf(Point { x: 1 })", 5, 5, key + "Point, in f[Point] needed at main.pylos:7"),
            ("fn f(x int) -> int {\n    let y = match x { 1 => 2, _ => return 0 }\n    return y\n}", 2, 36, arm("return")),
            ("while true { let y = match 1 { 1 => 2, _ => break } }", 1, 45, arm("break")),
            ("for i in 0..2 { let y = match 1 { 1 => 2, _ => continue } }", 1, 48, arm("continue")),
            (count + "fn even(n int) -> bool => n % 2 == 0\nprintln(count_by([1, 2], even))", 3, 26, "unknown name 'even', functions are not values"),
            (count + "println(count_by([1, 2], evn))", 2, 26, "unknown name 'evn'"),
        ))
        # A map that finds no key by its hash can have any.
        self.check(start + "let m Map[Point, int] = Map.new()\nfor e in m { println(e.key.x) }\nprintln(len(m))")

    def test_the_item_of_a_loop_is_a_copy(self):
        """No body can change it, and the message says how to change what it was copied from."""
        head = """struct C { v int }
struct R { n int, a [2]int, h List[int], c C, m Map[int, int] }
fn R.up(r *R) { r.n += 1 }
fn C.up(c *C) { c.v += 1 }
fn put(n *int) { *n = 1 }
fn made() -> List[R] => List.new()
struct H { rs []R }
fn H.view(h H) -> []R => h.rs
fn H.at(h H, i int) -> R => h.rs[i]
const items = [1, 2]
fn f(xs List[R], ps *List[R], sl []R, h H, mr *Map[int, R], one [2]R) {
    var ar = [R { n: 1, .. }]
    let fixed = [R { n: 1, .. }]
    """
        line = head.count("\n") + 1
        over = "'x' is a copy of the element. Loop over the indexes with for i in 0..len({0}) and change {0}[i]"
        first = "'x' is a copy of the element. First write {} before the loop. Loop over the indexes with for i in 0..len(items2) and change items2[i]"
        lists = [
            ("for x in ar", over.format("ar")),
            ("for x in xs", over.format("xs")),
            ("for x in ps", over.format("ps")),
            ("for x in *ps", "'x' is a copy of the element. Loop over the indexes with for i in 0..len(*ps) and change (*ps)[i]"),
            ("for x in sl", over.format("sl")),
            ("for x in h", over.format("h")),
            ("for x in h.rs", over.format("h.rs")),
            ("for j, x in ar", "'x' is a copy of the element. Change ar[j]"),
            ("for _, x in xs", over.format("xs")),
            ("for x in fixed", "'x' is a copy of the element. First declare fixed with var. Loop over the indexes with for i in 0..len(fixed) and change fixed[i]"),
            # These have no name or cannot change. The program has other items.
            ("for x in one", first.format("var items2 = one")),
            ("for x in made()", "'x' is a copy of the element. First give made() a variable items2 before the loop, with own if this block has to free it and with let if not. Loop over the indexes with for i in 0..len(items2) and change items2[i]"),
            ("for x in ar[..]", first.format("let items2 = ar[..]")),
        ]
        entry = "'e' is a copy of the entry. Change its value with mr.set(e.key, value) or through the pointer mr.at(e.key)"
        value = "'x' is a copy of the value. Change it with mr.set(k, value) or through the pointer mr.at(k)"
        assigns, address = "assignment requires", "taking an address requires"
        # What the body does to the item, which is @, and where the message points in it.
        changes = [
            ("@ = R { n: 1, .. }", 0, assigns), ("@.n = 2", 0, assigns), ("@.n += 2", 0, assigns), ("@.a[0] = 2", 0, assigns), ("@.c.v -= 1", 0, assigns),
            ("let p = &@; put(&p.n)", 8, address), ("put(&@.n)", 4, address), ("put(&@.a[1])", 4, address),
            ("let s = @.a[..]; println(len(s))", 8, "slicing an array requires"),
            ("@.up()", 0, address), ("@.c.up()", 0, address), ("@.h.push(1)", 0, address), ("println(@.h.pop() else 0)", 8, address), ("@.m.set(1, 2)", 0, address),
        ]
        cases = []
        for loop, message in lists + [("for k, x in mr", value), ("for e in mr", entry), ("for e in *mr", entry), ("for e in mr.view()", None)]:
            item = "e.value" if loop.startswith("for e") else "x"
            for change, at, what in changes:
                if message is None:
                    message = "'e' is a loop variable and a copy, which shares its items. Change the value where it is stored"
                cases.append((f"{head}{loop} {{ {change.replace('@', item)} }}\n}}", line, 4 + len(loop) + 4 + at, f"{what} a mutable place. {message}"))
        # A loop inside, over a part of the item, has a copy as well.
        for loop, message in [lists[0], ("for k, x in mr", value)]:
            inner = message.replace("'x' is", "'y' is a part of 'x', which is")
            cases.append((f"{head}{loop} {{ for y in x.a {{ y += 1 }} }}\n}}", line, 4 + len(loop) + 19, f"{assigns} a mutable place. {inner}"))
        cases.append((head + "for e in mr { e.key = 1 }\n}", line, 19, f"{assigns} a mutable place. {entry}"))
        # The index is one that nothing else has.
        cases.append((head + "for i in 0..2 { for x in xs { let j = i; x.n = j } }\n}", line, 46, "with for k in 0..len(xs) and change xs[k]"))
        self.check_places(cases)

    def test_a_loop_reads_its_items(self):
        """What the item points to is not a part of the copy."""
        self.script("""struct R { n int, a [2]int, h List[int], p *int }
var n = 1
var rs = [R { n: 1, a: [1, 2], h: List.from([3]), p: &n }]
for r in rs { *r.p += r.n; r.h[0] += 1; for x in r.a { println(x) } }
for i, r in rs { println(i, r.h, n) }
own m Map[str, R] = Map.new()
m.set("a", rs[0])
for k, v in m { v.h[0] += 1; println(k, v.h) }
for e in m { e.value.h[0] += 1; println(e.key, e.value.a) }
for i in 0..len(rs) { rs[i].n += 5; rs[i].h.push(i) }
for k, _ in m { m.at(k).n += 7 }
for e in m { m.set(e.key, R { n: e.value.n + 1, .. }) }
println(rs[0].n, rs[0].h, (*m.at("a")).n)
rs[0].h.free()
""", b"1\n2\n0[4]2\na[5]\na[1, 2]\n6[6, 0]9\n")

    def test_an_if_that_gives_a_value(self):
        start = "struct P { x int }\nfn owned() -> str => concat(\"a\")\nfn f(a bool, v ?int, s str) -> int {\n    "
        branch = "a branch of an if that gives a value is one value. Declare a var before the if and assign in the branches"
        missing = "an if that gives a value needs an else, as in if n < 0 { -1 } else { 1 }"
        plain = "an if that gives a value has a plain condition. For a default write (v else b), or declare a var before the if and assign in the branches"
        braces = "both values of an if stand in { }, as in if n < 0 { -1 } else { 1 }"
        record = "a record in the header of if, while, for or match needs parentheses, as in (P { ... }). Without them its brace starts the body"
        guard = "a pattern is only the name of a case. Put the condition inside the arm"
        places = []
        for line, column, message in (
            ("let x = if a { 1 }", 13, missing),
            ("let x = if a { 1 }; else { 2 }", 23, "this ends the if before its else. Remove the ';'"),
            ("return if a { 1 } else if a { 2 }", 28, missing),
            ("let x = if a { return 1 } else { 2 }", 20, branch),
            ("let x = if a { 1 } else { }", 31, branch),
            ("let x = if a { let y = 1; y } else { 2 }", 20, branch),
            ("let x = if a { { 1 } } else { 2 }", 20, branch),
            ("let x = if a { f(a, v, s); 1 } else { 2 }", 32, branch),
            ("let x = if a { own y = owned(); 1 } else { 2 }", 24, branch),
            ("var x = 1; x = if a { x = 2 } else { 3 }", 29, branch),
            ("let x = if a { 1 2 } else { 3 }", 22, "expected '}'"),
            ("let x = if a { 1 } else 2", 29, braces),
            ("let x = if a { 1 } else return", 29, braces),
            ("let x = if a { 1 } elif a { 2 } else { 3 }", 24, "write else if"),
            ("let x = if a { 1 } else { \"s\" }", 20, "expected str, found int"),
            ("let x = if v { 1 } else { 2 }", 16, "expected bool, found ?int. Write v != none"),
            ("let x = if 3 { 1 } else { 2 }", 16, "expected bool, found int"),
            ("let x = if let y = v { y } else { 2 }", 16, plain),
            ("let x = if own y = v { y } else { 2 }", 20, plain),
            ("let p = P { x: 1 }; let x = if p == P { x: 1 } { 1 } else { 2 }", 43, record),
            ("let x = if a { die(s) } else { panic(s) }", 13, "no branch of this if gives a value. Write it as a statement"),
            ("own x = if a { owned() } else { s }", 37, "own frees a value at the end of its block, and this one is borrowed. Write concat(s)"),
            ("let x = match 3 { if a => 1, _ => 2 }", 23, guard),
            ("defer if a { f(a, v, s) } else { f(a, v, s) }", 11, "defer expects a call"),
            # A statement that starts with if stays one.
            ("if a { 1 } else { 2 }", 12, "expected a call or assignment"),
        ):
            places.append((start + line + "\n    return 0\n}", 4, column, message))
        self.check_places(places)
        # own frees the value of either branch, and a path can end the program.
        source = """fn upper(s str, wanted bool) -> str {
    own t = if wanted { concat(s, "!") } else { concat(s) }
    println(t)
    return if len(t) > 2 { concat(t) } else { "" }
}
own a = upper("ab", true)
let n = if len(a) == 3 { 3 } else { die("no") }
println(a, n)
println(if n == 4 { "four" } else { die("end ", n) })
"""
        self.source.write_text(source)
        result = self.invoke("run", "main.pylos", status=1)
        self.assertEqual((result.stdout, result.stderr), (b"ab!\nab!3\n", b"end 3\n"))

    def test_a_bool_match_takes_any_condition(self):
        self.check('let x = 7\nprintln(match true { x > 5 or x < 1 => "out", _ => "in" })')

    def test_an_unclosed_bracket_is_reported_where_it_opens(self):
        cases = [
            ("fn f(a int) -> int {\n    if a > 0 {\n        return 1\n    return 0\n}\nprintln(f(1))\n",
             (2, 14, "this '{' is never closed. The '}' on line 5 is indented for an outer block")),
            ("fn f() {\n    if true {\n    }\n\nfn g() {\n}\n", (1, 8, "this '{' is never closed")),
            ("struct P {\n    x int\n\nfn g() {\n}\n", (1, 10, "this '{' is never closed")),
            # An odd indent in an earlier block is not the missing brace.
            ("fn f() {\n    if true {\n}\n}\nfn g() {\n    f()\n\nfn h() {\n}\n", (5, 8, "this '{' is never closed")),
            ('fn main() {\n    println("a"\n    println("b")\n}\n', (2, 12, "this '(' is never closed")),
            ("var xs = [1, 2\nprintln(1)\n", (1, 10, "this '[' is never closed")),
            # Balanced brackets keep the plain message.
            ("fn f(a int, b int) {}\nf(1\n    2)\n", (3, 5, "expected ',' or ')'")),
        ]
        for code, expected in cases:
            with self.subTest(code=code):
                found = self.check(code, expected[2])
                self.assertEqual((found["line"], found["column"], found["message"]), expected)

    def test_messages_use_the_short_type_names(self):
        for alias, name in (("i64", "int"), ("f64", "float"), ("u64", "uint"), ("u8", "byte")):
            for spelled in (alias, name):
                with self.subTest(spelled=spelled):
                    found = self.check(f"fn f(x {spelled}) {{}}\nf(true)", "expected")
                    self.assertEqual(found["message"], f"expected {name}, found bool")

    def test_words_from_other_languages_stay_usable_names(self):
        self.check("""
fn open(from int) -> int => from
fn loop(def int) -> int => def
let use = open(1) + loop(2)
var switch = use
switch += 1
let pub = switch as float
const A = 1
const B = 2
const BOTH = A | B
match switch {
    BOTH => println(pub),
    A => {},
    _ => {}
}
""")

    def test_repeated_signs_are_two_operators(self):
        # Repeated signs with a space between them are still two operators.
        self.check("let x = 1\nlet y = 3 - -\n    x\nprintln(y, 1 - -1)")

    def test_a_c_compiler_writes_only_in_a_private_directory(self):
        # Some compilers delete the file they write first. Run as root with one of those, a
        # check that writes to /dev/null would take that from the whole system.
        log, cc, _ = self.compilers()
        self.source.write_text('println(1)\ntest "a" { assert(true) }\n')
        plain = {name: value for name, value in os.environ.items() if name != "CC"}
        env = {**plain, "PATH": f"{cc.parent}:{os.environ['PATH']}"}
        for more in ({}, {"CC": str(cc)}, {"PYLOS_CACHE": "off"}):
            for command in (["run"], ["run", "--release"], ["run", "--sanitize"], ["test"], ["build", "-o", "made"], ["build", "--debug", "-o", "made"]):
                with self.subTest(command=command, more=more):
                    log.write_text("")
                    subprocess.run([PYLOS, *command, "main.pylos"], cwd=self.root, capture_output=True, timeout=45, check=True,
                                   env={**env, "PYLOS_CACHE": str(self.cache.parent), **more})
                    for line in log.read_text().splitlines():
                        words = line.split()
                        self.assertRegex(words[words.index("-o") + 1], r"^/.*/\.pylos-\w{6}/(program|heap\.o)$")
                        self.assertNotIn("/dev/", line)

    def test_output_never_replaces_a_special_file(self):
        self.source.write_text("println(1)")
        pipe = self.root / "pipe"
        os.mkfifo(pipe)
        for command in ("build", "emit-c"):
            result = self.invoke(command, "main.pylos", "-o", "pipe", status=1)
            self.assertIn(b"not a regular file", result.stderr)
            self.assertTrue(pipe.is_fifo())
        # A link to an open pipe has no path of its own to resolve.
        (self.root / "stdout").symlink_to("/dev/fd/1")
        self.invoke("emit-c", "main.pylos", "-o", "stdout", status=1)
        self.assertTrue((self.root / "stdout").is_symlink())
        (self.root / "real").mkdir()
        (self.root / "real/out").write_text("old")
        (self.root / "link").symlink_to("real/out")
        self.invoke("build", "main.pylos", "-o", "link")
        self.assertTrue((self.root / "link").is_symlink())
        self.assertEqual(self.invoke(exe=self.root / "real/out").stdout, b"1\n")
        self.assertEqual(sorted(p.name for p in (self.root / "real").iterdir()), ["out"])

    def test_a_failed_format_keeps_the_source(self):
        text = "fn   f(){}\n" + "// filler\n" * 2000
        self.source.write_text(text)
        os.chmod(self.source, 0o750)
        command = 'trap "" XFSZ; ulimit -f 4; exec "$0" fmt main.pylos'
        result = subprocess.run(["bash", "-c", command, PYLOS], cwd=self.root, capture_output=True)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(self.source.read_text(), text)
        (self.root / "link.pylos").symlink_to("main.pylos")
        self.invoke("fmt", "link.pylos")
        self.assertTrue((self.root / "link.pylos").is_symlink())
        self.assertTrue(self.source.read_text().startswith("fn f() {"))
        self.assertEqual(self.source.stat().st_mode & 0o777, 0o750)
        self.assertEqual(sorted(p.name for p in self.root.iterdir()), ["link.pylos", "main.pylos"])

    def test_the_c_compiler_setting_and_its_warnings(self):
        self.source.write_text("""fn hide(flags byte, mask u16) -> int {
    return ((flags & ~4) as int) + ((mask & ~1) as int)
}
let p = alloc(int, 1)
println(hide(7, 3), " ", data(p) as i32 == 0, " ", arg(0) > "")
free(p)
let x f32 = 1.000000059604644775390625000000001
println(x)
let s i32 = 4
for i in 0..9 by s { print(i, " ") }
""")
        for mode in ("--debug", "--release"):
            for cc in ("", "cc", "cc -O1", "env  cc"):
                result = self.invoke("run", mode, "main.pylos", "a", CC=cc)
                self.assertEqual(result.stderr, b"")
                self.assertEqual(result.stdout, b"5 false true\n1.0000001\n0 4 8 ")
        # The generated C is also clean for someone who compiles it separately.
        code = self.invoke("emit-c", "main.pylos").stdout
        self.source.with_suffix(".c").write_bytes(code)
        flags = ["-std=c11", "-pthread", "-Werror=overflow", "-Werror=pointer-to-int-cast", "-c", "-o", "main.o"]
        subprocess.run(["cc", *flags, "main.c"], cwd=self.root, check=True)

    def test_writes_are_called_where_they_run_once(self):
        # Inlining thousands of writes into one function takes quadratic time.
        self.script("""import "std/text"
fn often(b *Builder, n int) { b.add("often ", n) }
var b = Builder.new()
defer b.free()
b.add("once ", 1)
often(&b, 2)
let s = concat("join ", 3)
defer free(s)
println("top ", b.view(), s)
for i in 0..2 { println("loop ", i) }
fn long(n int) {
""" + "\n".join(f'    println("row ", n + {i})' for i in range(260)) + "\n}\nlong(0)",
                    b"top once 1often 2join 3\nloop 0\nloop 1\n" + b"".join(b"row %d\n" % i for i in range(260)))
        code = self.invoke("emit-c", "main.pylos").stdout.decode().splitlines()
        for text, expected in (('"once ", 5}', [True]), ('"join ", 5}', [True]), ('"top ", 4}', [True]), ('"often ", 6}', [False]),
                               ('"loop ", 5}', [False]), ('"row ", 4}', [False] * 256 + [True] * 4)):
            with self.subTest(text=text):
                self.assertEqual([line.startswith("PY_CALL ") for line in code if text in line], expected)

    def test_sanitized_programs_keep_their_status(self):
        self.source.write_text('fn main() -> int {\n    println(concat("a", "b"))\n    return 3\n}')
        env = {"ASAN_OPTIONS": ""}
        self.assertEqual(self.invoke("run", "--sanitize", "main.pylos", status=3, **env).stdout, b"ab\n")

    def test_output_failures_are_command_failures(self):
        # An unwritable descriptor is portable. Linux /dev/full also accepts
        # open() and fails with ENOSPC when the buffered data is flushed.
        destinations = [(os.devnull, "rb")]
        if Path("/dev/full").is_char_device():
            destinations.append(("/dev/full", "wb"))
        self.source.write_text('fn main() -> int { print(arg(0)); return 0 }')
        self.invoke("build", "main.pylos")
        program = self.root / "build/main"
        commands = [
            [PYLOS, "check", "--json", "-"],
            [PYLOS, "fmt", "-"],
            [PYLOS, "emit-c", ROOT / "compiler/main.pylos"],
            [program, "a"],
            [program, "x" * 32000],
        ]
        for name, mode in destinations:
            with open(name, mode) as sink:
                for cmd in commands:
                    with self.subTest(command=cmd[:2], sink=name):
                        out = subprocess.run(cmd, input=b"let x = 1", stdout=sink, stderr=subprocess.PIPE,
                                             cwd=self.root, timeout=30)
                        self.assertEqual(out.returncode, 1, out.stderr)
                        self.assertIn(b"cannot write standard output", out.stderr)

    def test_syntax_errors_have_exact_positions(self):
        cases = [
            ('let x 4', 1, 7, "expected '='"),
            ('let if = 1', 1, 5, "expected an identifier, found keyword 'if'. Choose another name"),
            ('fn f(a int b int) {}', 1, 12, "expected ',' or ')'"),
            ('fn f() {', 1, 8, "this '{' is never closed"),
            ('import 1', 1, 8, 'expected a quoted import path'),
            ('x[1..=2]', 1, 4, "slices use an exclusive '..' upper bound"),
            ('x[0:2]', 1, 4, "write a slice with .., as in xs[0..2]"),
            ('let y = match 3 { 1 => { 5 }, _ => 2 }', 1, 24, "this match gives a value, so write the value alone, without { }. For statements in an arm, use match as a statement and assign to a var declared before it"),
            ('\ufefflet x = 1', 1, 1, 'the file starts with a byte order mark. Save it as UTF-8 without one'),
            ('spawn task', 1, 11, "expected '('"),
            ('/* outer /* nested */', 1, 1, 'unterminated block comment'),
            ('0x_ff', 1, 3, 'numeric separators must be between digits'),
            ('1e+_1', 1, 4, 'numeric separators must be between digits'),
            ('0b12', 1, 4, 'invalid digit or suffix in numeric literal'),
            ('18446744073709551616', 1, 1, 'integer literal is out of range'),
            ('let a = "π"\r\n\tlet y = )', 2, 10, 'expected an expression'),
            ('"\\xg"', 1, 4, 'expected a hexadecimal digit'),
            ('let y = (1', 1, 9, "this '(' is never closed"),
            ('struct X x int', 1, 10, "expected '{'"),
            ('import "\\xff"', 1, 8, 'import path must be valid UTF-8'),
            ('if 1 > 0 { let y = 2 z() }', 1, 22, "expected a newline or ';'"),
            ('extern fn f() {}', 1, 15, 'extern functions cannot have bodies'),
            ('match n { 1 = 2 }', 1, 13, "expected '=>'"),
            ('f()()', 1, 4, "expected a newline or ';'"),
            ('0xff_', 1, 5, 'numeric separators must be between digits'),
            ('0b10_', 1, 5, 'numeric separators must be between digits'),
            ('12.3_', 1, 5, 'numeric separators must be between digits'),
            ('1e3_', 1, 4, 'numeric separators must be between digits'),
            ('1__2', 1, 2, 'numeric separators must be between digits'),
            ('1e_3', 1, 3, 'numeric separators must be between digits'),
            ('1.2__0', 1, 4, 'numeric separators must be between digits'),
            ('f(' * 1000, 1, 127, 'this nests more than 64 levels deep. Split the expression, or move a block to a function'),
            ('if true {' * 1000, 1, 571, 'this nests more than 64 levels deep. Split the expression, or move a block to a function'),
            ('if true {} else { ' * 1000, 1, 1138, 'this nests more than 64 levels deep. Split the expression, or move a block to a function'),
            ('let a ?int = 1\nlet x = ' + 'a else ' * 40000 + '0', 2, 450, 'this nests more than 64 levels deep. Split the expression, or move a block to a function'),
            ('match 1 { 1 => ' * 1000, 1, 952, 'this nests more than 64 levels deep. Split the expression, or move a block to a function'),
            ('Q { x: ' * 1000, 1, 442, 'this nests more than 64 levels deep. Split the expression, or move a block to a function'),
            ('!' * 1000, 1, 64, 'this nests more than 64 levels deep. Split the expression, or move a block to a function'),
            ('1+' * 1000 + '0', 1, 130, 'this expression nests more than 64 levels deep. Split the expression, or add to a var'),
        ]
        for code, *expected in cases:
            with self.subTest(code=code[:40]):
                result = self.invoke("check", "--json", "-", data=code.encode(), status=1)
                error, = json.loads(result.stdout)["diagnostics"]
                self.assertEqual([error["line"], error["column"], error["message"]], expected)

    def test_type_errors_point_at_the_type(self):
        cases = [
            ('fn f(\n    a int,\n    b int\n) -> Foo {\n    return 1\n}', 4, 6, "unknown type 'Foo'"),
            ('fn f(p Foo) {}', 1, 8, "unknown type 'Foo'"),
            ('let x ??int = none', 1, 7, 'an optional cannot hold another optional'),
            ('struct S {\n    a []*Foo\n}', 2, 10, "unknown type 'Foo'"),
            ('struct Box[T] { a T }\nlet x *Box[Foo] = null', 2, 12, "unknown type 'Foo'"),
            ('enum E {\n    A(x Foo)\n}', 2, 9, "unknown type 'Foo'"),
            ('println(1 as Foo)', 1, 14, "unknown type 'Foo'"),
            ('let x *[0]int = null', 1, 8, 'array length must be in 1..=2147483647'),
        ]
        for code, *expected in cases:
            with self.subTest(code=code):
                error = self.check(code, "")
                self.assertEqual([error["line"], error["column"], error["message"]], expected)

    def test_deep_generic_types_are_not_endless(self):
        head = "struct Box[T] { a T }\nstruct P[A, B] { a A, b B }\n"
        rows = [f"let x{i + 1} = P {{ a: x{i}, b: x{i} }}" for i in range(40)]
        self.script(head + "let x0 = 7\n" + "\n".join(rows[:9]) + "\nlet y ?" + "Box[" * 40 + "int" + "]" * 40 + " = none\n"
                    "println(x9.a.b.a.b.a.b.a.b.a, y == none)", b"7true\n")
        self.check(head + "fn f[T](x0 T) {\n" + "\n".join(rows[:9]) + "\n}\nf(1)")
        error = self.check(head + "let x0 = 7\n" + "\n".join(rows), "the type arguments of 'P' are too long")
        self.assertEqual((error["line"], error["column"]), (17, 11))

    def test_endless_generic_types_are_reported_where_they_grow(self):
        head = "struct Box[T] { a T }\nstruct P[A, B] { a A, b B }\n"
        cases = [
            ("fn f[T](x T) { f(Box { a: x }) }\nf(1)", 3, 16, "needed at main.pylos:4"),
            ("fn f[T](x T) { f(P { a: x, b: x }) }\nf(1)", 3, 16, "needed at main.pylos:4"),
            ("fn f[T](x T) { g([x]) }\nfn g[T](x T) { f(Box { a: x }) }\nf(1)", 4, 16, "needed at main.pylos:5"),
            ("struct S[T] { a *S[[2]T], b *S[[3]T] }\nvar s ?S[int] = none", 3, 18, "needed at main.pylos:4"),
        ]
        for code, line, column, reason in cases:
            with self.subTest(code=code):
                error = self.check(head + code, "keeps creating larger generic types")
                self.assertIn(reason, error["message"])
                self.assertEqual((error["line"], error["column"]), (line, column))

    def test_formatting_indents_a_block_in_a_call_once(self):
        cases = [
            ("fn f() -> P {\nreturn wrap(P {\na: 1\n})\n}", "fn f() -> P {\n    return wrap(P {\n        a: 1\n    })\n}\n"),
            ("f(1, g(P {\na: h(match x {1=>2\n_=>3})\n}))",
             "f(1, g(P {\n    a: h(match x {\n        1 => 2\n        _ => 3\n    })\n}))\n"),
            ("assert(match x {1=>2\n_=>3} == 3\nand y)", "assert(match x {\n    1 => 2\n    _ => 3\n} == 3\n    and y)\n"),
            # Other blocks keep the indent of the brackets around them.
            ("f(P {\na: 1\n}, 3)", "f(P {\n        a: 1\n    }, 3)\n"),
            ("f(1,\nP {\na: 1\n})", "f(1,\n    P {\n        a: 1\n    })\n"),
        ]
        for source, expected in cases:
            with self.subTest(source=source):
                self.assertEqual(self.invoke("fmt", "-", data=source.encode()).stdout.decode(), expected)
                self.assertEqual(self.invoke("fmt", "-", data=expected.encode()).stdout.decode(), expected)

    def test_a_stale_view_names_the_add_of_one_integer(self):
        self.source.write_text('import "std/text"\nvar b = Builder.new()\nb.add("hello")\nlet v = b.view()\nif len(v) > 0 { b.add(5) }\nprintln(v)\n')
        error = self.invoke("main.pylos", status=1).stderr.decode()
        self.assertIn("main.pylos:6: runtime error: stale view\n  the collection changed at main.pylos:5 by Builder.add,", error)

    def test_each_result_is_traced_on_its_own(self):
        element = "let q = view(r as *int, 2); return &q[1]"
        for first, last in ((element, "return &r.n"), ("return &r.n", element)):
            error = self.check("struct Rec { n int, m int }\nfn pick(c bool, r *Rec) -> *int { if c { " + first + " }; " + last + " }\n"
                               "fn bad() -> *int { var r = Rec { n: 1, m: 2 }; return pick(true, &r) }", "local storage")
            self.assertEqual(error["line"], 3)
        arms = ["true => &view(r as *int, 2)[1]", "false => &r.n"]
        for first, last in (arms, arms[::-1]):
            error = self.check("struct Rec { n int, m int }\nfn pick(c bool, r *Rec) -> *int => match c { " + first + ", " + last + " }\n"
                               "fn bad() -> *int { var r = Rec { n: 1, m: 2 }; return pick(true, &r) }", "local storage")
            self.assertEqual(error["line"], 3)

    def test_formatting_keeps_meaning_and_layout(self):
        cases = [
            ("fn f(){arena{defer g();h()}}", "fn f() {\n    arena {\n        defer g()\n        h()\n    }\n}\n"),
            ("arena {}\nmatch n{0=>arena{f()},_=>g()}", "arena {}\nmatch n {\n    0 => arena {\n        f()\n    },\n    _ => g()\n}\n"),
            # An arena block never stays on one line, also not inside a block that could.
            ("arena { f() }", "arena {\n    f()\n}\n"),
            ("if x { arena { f() } }", "if x {\n    arena {\n        f()\n    }\n}\n"),
            ("if x { f() }; arena { g() }", "if x { f() }\narena {\n    g()\n}\n"),
            ("for i in 0..2 { arena {} }", "for i in 0..2 {\n    arena {}\n}\n"),
            # As a name it does not spread anything.
            ("if x { arena.f() }", "if x { arena.f() }\n"),
            ("if arena { f() }", "if arena { f() }\n"),
            ("while x { p = arena { a: 1 } }", "while x { p = arena { a: 1 } }\n"),
            ("struct arena { x int }", "struct arena { x int }\n"),
            ("arena{ // all\nf()}", "arena { // all\n    f()\n}\n"),
            # A type can have the name.
            ("let v=match n{0=>arena{x:1},_=>arena{x:2}}", "let v = match n {\n    0 => arena { x: 1 },\n    _ => arena { x: 2 }\n}\n"),
            ("let v =\narena{x:1}\nf(\narena{x:1})", "let v =\narena { x: 1 }\nf(\n    arena { x: 1 })\n"),
            ("fn main(){var x=add(1,2);if x>0{x+=1}else{x=0}}",
             "fn main() {\n    var x = add(1, 2)\n    if x > 0 { x += 1 } else { x = 0 }\n}\n"),
            ('#! /usr/bin/env pylos\r\nfn main(){let s="a  b"// keep\n/* nested /* c */ */return}\n',
             '#! /usr/bin/env pylos\nfn main() {\n    let s = "a  b" // keep\n    /* nested /* c */ */ return\n}\n'),
            ("f(1e-9,// hi\n2.4E+7,\n'\\n')", "f(1e-9, // hi\n    2.4E+7,\n    '\\n')\n"),
            ("x = & &p\nreturn\n-1", "x = & &p\nreturn\n-1\n"),
            ("fn f(p * * int,a [3] * int)->[]int{return a[0..2]}", "fn f(p **int, a [3]*int) -> []int { return a[0..2] }\n"),
            ("let xs [4]int=[-2;4]\nx:=xs[1]* *p+(-3)\ny:=alloc(*int,4) as **int",
             "let xs [4]int = [-2; 4]\nvar x = xs[1] * *p + (-3)\nvar y = alloc(*int, 4) as **int\n"),
            ('fn f(x int)->int=>match x{0=>-1,_=>x}\np:=Person{name:"Jo",age:2}',
             'fn f(x int) -> int => match x {\n    0 => -1,\n    _ => x\n}\nvar p = Person { name: "Jo", age: 2 }\n'),
            ("fn f(x int){match x{0=>{g();h()},1=>return\n_=>{for i in 0..x{g()}}}}",
             "fn f(x int) {\n    match x {\n        0 => {\n            g()\n            h()\n        },\n        1 => return\n"
             "        _ => {\n            for i in 0..x { g() }\n        }\n    }\n}\n"),
            ('struct Node{\nnext *Node,items []int}\nenum Flag{On,Off\n}\ntest "empty"{}',
             'struct Node {\n    next *Node,\n    items []int\n}\nenum Flag {\n    On,\n    Off\n}\ntest "empty" {}\n'),
            ("enum V[T]{\nNone,Text(s str,items []T,next *V[T]),Add(op Op)}",
             "enum V[T] {\n    None,\n    Text(s str, items []T, next *V[T]),\n    Add(op Op)\n}\n"),
            ("match v{V.A,V.B=>{f()}\nV.C , V.D=>g(1,2),V.E,\nV.F=>return\nV.G,V.H=>x=1;V.I,V.J=>{}}",
             "match v {\n    V.A, V.B => { f() }\n    V.C, V.D => g(1, 2),\n    V.E,\n    V.F => return\n"
             "    V.G, V.H => x = 1\n    V.I, V.J => {}\n}\n"),
            ("fn f(){let a=g()else return P{x:-1}\nvar b=g()else   break\nb+=g()else continue// c\nlet c=g()else{return}}",
             "fn f() {\n    let a = g() else return P { x: -1 }\n    var b = g() else break\n    b += g() else continue // c\n    let c = g() else { return }\n}\n"),
            ("match v{1=>x=g()else return,2=>x=g()else return -1\n3=>x=g()else break\n_=>{}}",
             "match v {\n    1 => x = g() else return,\n    2 => x = g() else return -1\n    3 => x = g() else break\n    _ => {}\n}\n"),
            ("if match true {true=>true,false=>false}{println(1)}",
             "if match true {\n    true => true,\n    false => false\n} {\n    println(1)\n}\n"),
            ("fn f(){own a[]int=g()\nown  b *List[str]=g()else   return\nown c:?str=x else{return}\nown=[1]\nown[0]=2\nif own and xs[a*b]{own(1)}\nx=own\ny[0]=1}",
             "fn f() {\n    own a []int = g()\n    own b *List[str] = g() else return\n    own c ?str = x else { return }\n"
             "    own = [1]\n    own[0] = 2\n    if own and xs[a * b] { own(1) }\n    x = own\n    y[0] = 1\n}\n"),
            ("struct S{own List[int],own2 own}\nfn f(own List[int])->own{}", "struct S { own List[int], own2 own }\nfn f(own List[int]) -> own {}\n"),
            # A block of one plain statement and a declaration stay on the line they were written on.
            ("if x==none{return none}\nwhile let q=it.next(){*p=1}\nfor i in 0..3 by 2{(f)(i)}// c",
             "if x == none { return none }\nwhile let q = it.next() { *p = 1 }\nfor i in 0..3 by 2 { (f)(i) } // c\n"),
            ("struct R[T]{a T,b []int,}\nenum E{A,B(x int,y str)}\nif x{y=P{x:1,y:[0;4]}}",
             "struct R[T] { a T, b []int, }\nenum E { A, B(x int, y str) }\nif x { y = P { x: 1, y: [0; 4] } }\n"),
            ("match v{1=>if x{return},2=>{if x{return}}}",
             "match v {\n    1 => if x { return },\n    2 => {\n        if x { return }\n    }\n}\n"),
            ("p=P{x,y:y,z}\nq=P{\nx\ny,}", "p = P { x, y: y, z }\nq = P {\n    x\n    y, }\n"),
            ("p=P{x:1,..}\nq=P{..}\nr=P{x,\n..\n}\ns=xs[..]\nt=xs[f(1,2)..]",
             "p = P { x: 1, .. }\nq = P { .. }\nr = P { x,\n    ..\n}\ns = xs[..]\nt = xs[f(1, 2)..]\n"),
            ("for i,x in xs{f(i)}\nfor k , v in m{\ng()}", "for i, x in xs { f(i) }\nfor k, v in m {\n    g()\n}\n"),
            # So do the blocks of an if with its else, if each is short, and those of an arm, a let, a function and a test.
            ("if a{b()}else if f(P{x:1}){c()}else{d()}// c\nif a{}else{b()}\nx=f(1,\n2)else{return P{x:1}}\nlet y=match z{1=>2,_=>none}else{return}",
             "if a { b() } else if f(P { x: 1 }) { c() } else { d() } // c\nif a {} else { b() }\nx = f(1,\n    2) else { return P { x: 1 } }\n"
             "let y = match z {\n    1 => 2,\n    _ => none\n} else { return }\n"),
            ("match v{1=>{n+=1},2=>{return}// c\n3=>if x{f()}else{g()}\n4=>\n{f()}\n5=>{if x{f()}else{g()}}}\nfn P.f[T](x T)->P{return P{x:1}}\ntest \"a\"{f()}",
             "match v {\n    1 => { n += 1 },\n    2 => { return } // c\n    3 => if x { f() } else { g() }\n    4 =>\n    {\n        f()\n    }\n"
             "    5 => {\n        if x { f() } else { g() }\n    }\n}\nfn P.f[T](x T) -> P { return P { x: 1 } }\ntest \"a\" { f() }\n"),
            # One of them that is not short spreads them all.
            ("if a{b()}else if c{d();e()}else{f()}\nif a{b()}else{\nc()}\nif a{b()}else{c()// c\n}\nif a{b()}/* c */else{c()}",
             "if a {\n    b()\n} else if c {\n    d()\n    e()\n} else {\n    f()\n}\nif a {\n    b()\n} else {\n    c()\n}\n"
             "if a {\n    b()\n} else {\n    c() // c\n}\nif a {\n    b()\n} /* c */ else {\n    c()\n}\n"),
            ("match v{1=>{f();g()},2=>{f()/* c */}\n}\nlet a=f()else{g();return}\nfn f(x int,\ny int){g()}\ntest \"a\"{f()// c\n}\nfn g(){if x{return}}",
             "match v {\n    1 => {\n        f()\n        g()\n    },\n    2 => {\n        f() /* c */\n    }\n}\nlet a = f() else {\n    g()\n    return\n}\n"
             "fn f(x int,\n    y int) {\n    g()\n}\ntest \"a\" {\n    f() // c\n}\nfn g() {\n    if x { return }\n}\n"),
            # A block that is a statement is always spread out.
            ("{own a=f();{g()}}\nx=1;{}\n// c\n{b()}\nfn f(){{c()}\nd=P{x:1}\n/* c */{ }}\nif x\n{e()}\nq=[P{x}]\na=1/* c\n */{b()}",
             "{\n    own a = f()\n    {\n        g()\n    }\n}\nx = 1\n{}\n// c\n{\n    b()\n}\nfn f() {\n    {\n        c()\n    }\n"
             "    d = P { x: 1 }\n    /* c */ {}\n}\nif x\n{\n    e()\n}\nq = [P { x }]\na = 1 /* c\n */ {\n    b()\n}\n"),
            # Everything else is spread out: a second statement, a comment, an inner block or a line break.
            ("if x{f();g()}\nif x{f()/* c */}", "if x {\n    f()\n    g()\n}\nif x {\n    f() /* c */\n}\n"),
            ("if x{f()}\nelse{g()}\nif x{f()}else if y{g()}",
             "if x {\n    f()\n}\nelse {\n    g()\n}\nif x { f() } else if y { g() }\n"),
            ("if x{while y{z()}}\nif x{let a=f()else{return}}",
             "if x {\n    while y { z() }\n}\nif x {\n    let a = f() else { return }\n}\n"),
            ("if x{return match y{true=>1,_=>2}}", "if x {\n    return match y {\n        true => 1,\n        _ => 2\n    }\n}\n"),
            ("if x{return\n}\nif f(1,\n2){return}\nstruct P{x int\ny int}\nstruct S{a int;b int}",
             "if x {\n    return\n}\nif f(1,\n    2) {\n    return\n}\nstruct P {\n    x int\n    y int\n}\n"
             "struct S {\n    a int\n    b int\n}\n"),
            # An if that gives a value is like the statement. After it, the header or the value goes on.
            ("let x=if n<0{-1}else if n==0{0}else{1}+f(if a{b}else{c},[if a{1}else{2}])\nreturn if a{P{x:1}}else{g(2)}\nfn f(n int)->int=>if n<0{-n}else{n}",
             "let x = if n < 0 { -1 } else if n == 0 { 0 } else { 1 } + f(if a { b } else { c }, [if a { 1 } else { 2 }])\n"
             "return if a { P { x: 1 } } else { g(2) }\nfn f(n int) -> int => if n < 0 { -n } else { n }\n"),
            ("let x=if a{\n1}else{2}\nf(1,if a{2}else if b{// c\n3}else{4})\ng(\nif a{\n1}\nelse{2},\n3)",
             "let x = if a {\n    1\n} else {\n    2\n}\nf(1, if a {\n    2\n} else if b { // c\n    3\n} else {\n    4\n})\n"
             "g(\n    if a {\n        1\n    }\n    else {\n        2\n    },\n    3)\n"),
            ("let x=if a{if b{1}else{2}}else{3}\nif a{return if b{1}else{2}}\nmatch v{1=>if a{1}else{2},_=>3}",
             "let x = if a {\n    if b { 1 } else { 2 }\n} else {\n    3\n}\nif a {\n    return if b { 1 } else { 2 }\n}\n"
             "match v {\n    1 => if a { 1 } else { 2 },\n    _ => 3\n}\n"),
            ("for x in if a{b}else{c}{f(x);g(x)}\nwhile if a{b}else{c}{f()}\nif if a{b}else{c}{\nf()}else if (if a{b}else{c}){g()}\nlet y=(o else if a{1}else{2})",
             "for x in if a { b } else { c } {\n    f(x)\n    g(x)\n}\nwhile if a { b } else { c } { f() }\nif if a { b } else { c } {\n    f()\n"
             "} else if (if a { b } else { c }) {\n    g()\n}\nlet y = (o else if a { 1 } else { 2 })\n"),
            # A line break stands for a semicolon, so none ends a line.
            ("a=1 ;;; // d\nb=2;;\nif x{;;f()}\n;;c()\n;\n;", "a = 1 // d\nb = 2\nif x {\n    f()\n}\nc()\n"),
            ("var a=0;var b=0\na=1;;-b;\nb=2;// c\nif x{f();}",
             "var a = 0\nvar b = 0\na = 1\n-b\nb = 2 // c\nif x { f() }\n"),
        ]
        cases += [
            # One spelling for what the parser takes in two.
            ("if a&&b||!c{f()}\nlet x=!(a&&!b)\nwhile a&&\nb{}", "if a and b or not c { f() }\nlet x = not (a and not b)\nwhile a and\nb {}\n"),
            ('println("a && !b; x := 1") // a: int;', 'println("a && !b; x := 1") // a: int;\n'),
            ("x:=1;\nmatch x{1=>y:=2;_=>{}}\nfor i in 0..2{z:=i}",
             "var x = 1\nmatch x {\n    1 => var y = 2\n    _ => {}\n}\nfor i in 0..2 { var z = i }\n"),
            ("let a:int=1\nvar b: ?int=none\nconst C:[2]int=[1,2]\nlet own:int=1\nown d:[]int=f()",
             "let a int = 1\nvar b ?int = none\nconst C [2]int = [1, 2]\nlet own int = 1\nown d []int = f()\n"),
            ("struct P{x:int,\n// c: d\ny:*P}\nstruct Q[T]{x:T;y:int;}\nenum S{A(x:int,y:[]str),B}",
             "struct P {\n    x int,\n    // c: d\n    y *P\n}\nstruct Q[T] {\n    x T\n    y int\n}\nenum S { A(x int, y []str), B }\n"),
            ("fn P.f[T](p:*P,\nx:T)->bool{return p.x==P{x:1,y:none}.x}\nextern fn g(c:i32)->i32;\nfn h(own:int,let_:int)->int=>own",
             "fn P.f[T](p *P,\n    x T) -> bool {\n    return p.x == P { x: 1, y: none }.x\n}\nextern fn g(c i32) -> i32\nfn h(own int, let_ int) -> int => own\n"),
            ("if(a){f()}else if((b)){g()}\nwhile (a or b) {}\nfor x in (xs) {}\nlet y=match (a){_=>1}\nmatch(a)\n{_=>{}}",
             "if a { f() } else if b { g() }\nwhile a or b {}\nfor x in xs {}\nlet y = match a {\n    _ => 1\n}\nmatch a\n{\n    _ => {}\n}\n"),
            # Parentheses that a header needs, or that hold only a part of it, stay.
            ("if (P{x:1}==p){}\nfor x in (xs else []){}\nif (a) or (b){}\nif (a)==b{}\nif (a and\nb){}\nif (a/* c */){}\nfor i in (a)..(b){}\nif f(a){}",
             "if (P { x: 1 } == p) {}\nfor x in (xs else []) {}\nif (a) or (b) {}\nif (a) == b {}\nif (a and\n    b) {}\nif (a /* c */) {}\nfor i in (a)..(b) {}\nif f(a) {}\n"),
            ("a=1; /* c */ b=2\nc=3; /* d */", "a = 1; /* c */\nb = 2\nc = 3; /* d */\n"),
            # Dropping one of these would join two statements or belongs to an array.
            ("let p=P;\n{x: 1}\nlet a=[0;\n4]\nif a{b();}", "let p = P;\n{\n    x: 1\n}\nlet a = [0;\n    4]\nif a { b() }\n"),
        ]
        for source, expected in cases:
            with self.subTest(source=source[:40]):
                self.assertEqual(self.invoke("fmt", "-", data=source.encode()).stdout.decode(), expected)
                self.assertEqual(self.invoke("fmt", "-", data=expected.encode()).stdout.decode(), expected)
        for bad, column in (("f(]", 3), ("/*", 1)):
            result = self.invoke("fmt", "-", data=bad.encode(), status=1)
            self.assertIn(f"-:1:{column}: error".encode(), result.stderr)

    def test_a_fix_writes_what_the_message_names(self):
        # Each means the same in the language it comes from, whatever stands around it.
        for before, after in (
            ("for (int i = 0; i < 3; i++) { print(i) }",
             "for i in 0..3 { print(i) }"),
            ("for i := 0; i <= 3; i += 2 { print(i) }",
             "for i in 0..=3 by 2 { print(i) }"),
            ("for { break }",
             "while true { break }"),
            ("let n = if true { 1 }; else { 2 }",
             "let n = if true { 1 } else { 2 }"),
            ("let o ?int = 1\nif let Some(v) = o { print(v) }",
             "let o ?int = 1\nif let v = o { print(v) }"),
            ("let o ?int = 1\nwhile let Some(v) = o { print(v)\nbreak }",
             "let o ?int = 1\nwhile let v = o { print(v)\nbreak }"),
            ("fn f() { const x = 1\nprint(x) }\nf()",
             "fn f() { let x = 1\nprint(x) }\nf()"),
            ("enum C { Red, Blue }\nprintln(C::Red)",
             "enum C { Red, Blue }\nprintln(C.Red)"),
            ("fn f(xs int[]) { print(len(xs)) }\nf([1])",
             "fn f(xs []int) { print(len(xs)) }\nf([1])"),
            ("fn f(x int?) { print(x else 0) }\nf(1)",
             "fn f(x ?int) { print(x else 0) }\nf(1)"),
            ('println!("a")',
             'println("a")'),
            ("assert_eq(1, 1)",
             "assert(1 == 1)"),
            ("let x = 1\nif x == 1 { } elif x == 2 { }",
             "let x = 1\nif x == 1 { } else if x == 2 { }"),
            ("let x = .5\nprint(x)",
             "let x = 0.5\nprint(x)"),
            ("pub fn f() {}\nf()",
             "fn f() {}\nf()"),
            ("def f(x int) {}\nf(1)",
             "fn f(x int) {}\nf(1)"),
            ("func f(x int) int { return x }\nprint(f(1))",
             "fn f(x int) -> int { return x }\nprint(f(1))"),
            ("fn f(x int): int { return x }\nprint(f(1))",
             "fn f(x int) -> int { return x }\nprint(f(1))"),
            ("loop { break }",
             "while true { break }"),
            ("let mut x = 1\nx = 2\nprint(x)",
             "var x = 1\nx = 2\nprint(x)"),
            ("fn f(p *int) { *p = 1 }\nvar x = 1\nf(&mut x)",
             "fn f(p *int) { *p = 1 }\nvar x = 1\nf(&x)"),
            ("var i = 0\ni++\nprint(i)",
             "var i = 0\ni += 1\nprint(i)"),
            ("var i = 0\n++i\nprint(i)",
             "var i = 0\ni += 1\nprint(i)"),
            ("match 1 { case 1 => {}, _ => {} }",
             "match 1 { 1 => {}, _ => {} }"),
            ("match 1 { 1 -> {}, _ -> {} }",
             "match 1 { 1 => {}, _ => {} }"),
            ("# hi\nprintln(1)",
             "// hi\nprintln(1)"),
            ("println('abc')",
             'println("abc")'),
            ("let c byte = 65\nprint(ord(c))",
             "let c byte = 65\nprint(c as int)"),
            ("let n = 1\nprint(float(n))",
             "let n = 1\nprint(n as float)"),
            ("for i in range(3) { print(i) }",
             "for i in 0..3 { print(i) }"),
            ("for i in range(1, 3) { print(i) }",
             "for i in 1..3 { print(i) }"),
            ("let xs = [1]\nfor i, x in enumerate(xs) { print(i, x) }",
             "let xs = [1]\nfor i, x in xs { print(i, x) }"),
            ("let o ?int = 1\nif o.is_none() { print(1) }",
             "let o ?int = 1\nif o == none { print(1) }"),
            ("var xs List[int] = List.new()\nif xs.is_empty() and true { print(xs.len(), xs.length(), xs.size) }",
             "var xs List[int] = List.new()\nif len(xs) == 0 and true { print(len(xs), len(xs), len(xs)) }"),
            ("let s str = 'a'",
             'let s str = "a"'),
            ('let c byte = "a"',
             "let c byte = 'a'"),
            ("let x = 1\nlet y = 2.5\nprint(x * y)",
             "let x = 1\nlet y = 2.5\nprint(x as float * y)"),
            ('let s string = "a"\nprint(s)',
             'let s str = "a"\nprint(s)'),
            ("let b = True\nprint(b)",
             "let b = true\nprint(b)"),
            ("enum C { Red }\nprintln(C.Red())",
             "enum C { Red }\nprintln(C.Red)"),
            ('fn f(b byte, n int) {\n    print(-ord(b), " ", ~ord(b), " ", -float(n), " ", float(n).sqrt())\n}\nf(5, 4)',
             'fn f(b byte, n int) {\n    print(-(b as int), " ", ~(b as int), " ", -(n as float), " ", (n as float).sqrt())\n}\nf(5, 4)'),
            ("own xs List[int] = List.new()\nxs.append(1)\nprint(not xs.is_empty(), !xs.is_empty(), xs.is_empty() == false)",
             "own xs List[int] = List.new()\nxs.push(1)\nprint(not (len(xs) == 0), !(len(xs) == 0), (len(xs) == 0) == false)"),
            ('own m Map[str, int] = Map.new()\nm.put("a", 1)\nprint(m.contains_key("a"))',
             'own m Map[str, int] = Map.new()\nm.set("a", 1)\nprint(m.has("a"))'),
            ('let s = "ab"\nprint(s.startsWith("a"), s.hasSuffix("b"), s.includes("c"))',
             'let s = "ab"\nprint(s.starts_with("a"), s.ends_with("b"), s.contains("c"))'),
            ("fn f(xs []int) { print(len(xs)) }\nown xs List[int] = List.new()\nf(xs)",
             "fn f(xs []int) { print(len(xs)) }\nown xs List[int] = List.new()\nf(xs[..])"),
            ("let a = 1\nlet b = 2\nassert_eq(a == 1 and b == 1, false)\nassert_eq(a + b, 3)",
             "let a = 1\nlet b = 2\nassert((a == 1 and b == 1) == false)\nassert((a + b) == 3)"),
            ("struct P { x int }\nvar p = P { x: 1 }\nlet q = &p\nif q->x == 1 { q->x = 2 }\nprint(p.x)",
             "struct P { x int }\nvar p = P { x: 1 }\nlet q = &p\nif q.x == 1 { q.x = 2 }\nprint(p.x)"),
            ("let n = 3\nfor i := 0; i < n; i++ { print(i) }",
             "let n = 3\nfor i in 0..n { print(i) }"),
        ):
            with self.subTest(before=before):
                self.assertEqual(self.repaired(before, ("fix",)), after)
                self.source.write_text(before)
                self.assertTrue(json.loads(self.invoke("check", "--fix", "--json", "main.pylos").stdout)["ok"])
                self.assertEqual(self.source.read_text(), after)

    def test_a_suggestion_writes_what_the_message_names(self):
        for before, after in (
            ("let n = 1\nfor i in (0..n).rev() { print(i) }",
             "let n = 1\nfor i in n - 1..=0 by -1 { print(i) }"),
            ("for i in (0..10).rev() { print(i) }",
             "for i in 9..=0 by -1 { print(i) }"),
            ("for i in (0..10).step_by(2) { print(i) }",
             "for i in 0..10 by 2 { print(i) }"),
            ("let xs = [1]\nfor (const x of xs) { print(x) }",
             "let xs = [1]\nfor x in xs { print(x) }"),
            ("let xs = [1]\nfor (i, x) in xs.iter().enumerate() { print(i, x) }",
             "let xs = [1]\nfor i, x in xs { print(i, x) }"),
            ("for i := range 3 { print(i) }", "for i in 0..3 { print(i) }"),
            ("let xs = [1]\nfor i, x := range xs { print(i, x) }",
             "let xs = [1]\nfor i, x in xs { print(i, x) }"),
            ("fn f() -> ?[]int => none\nfor x in f() else [] { print(x) }",
             "fn f() -> ?[]int => none\nfor x in (f() else []) { print(x) }"),
            ("struct C { n int }\nfn (c *C) add(k int) { c.n += k }\nvar c = C { n: 1 }\nc.add(2)",
             "struct C { n int }\nfn C.add(c *C, k int) { c.n += k }\nvar c = C { n: 1 }\nc.add(2)"),
            ('var m Map[str, int] = Map.new()\nm.set("a", 1)\ndel m["a"]',
             'var m Map[str, int] = Map.new()\nm.set("a", 1)\nm.remove("a")'),
            ("for i in 0..10 step 2 { print(i) }",
             "for i in 0..10 by 2 { print(i) }"),
            ("struct P { x int }\nvar p = P { x: 1 }\nlet q = &p\nprint(q->x)",
             "struct P { x int }\nvar p = P { x: 1 }\nlet q = &p\nprint(q.x)"),
            ("import list\nprintln(1)",
             "\nprintln(1)"),
            ('let n = "1".to_int() ?? 0\nprint(n)',
             'let n = ("1".to_int() else 0)\nprint(n)'),
            ('fn f(s str) -> ?int {\n    let n = s.to_int()?\n    return n + 1\n}\nprint(f("1") else 0)',
             'fn f(s str) -> ?int {\n    let n = s.to_int() else return none\n    return n + 1\n}\nprint(f("1") else 0)'),
            ("struct P { x int, y int }\nlet p = P(x=1, y=2)\nprint(p.x)",
             "struct P { x int, y int }\nlet p = P { x: 1, y: 2 }\nprint(p.x)"),
            ("struct P { x int, y int }\nlet p = P(1, 2)\nprint(p.x)",
             "struct P { x int, y int }\nlet p = P { x: 1, y: 2 }\nprint(p.x)"),
            ("assert_eq!(1, 1)",
             "assert(1 == 1)"),
            ("let x = 1\nif x = 1 { }",
             "let x = 1\nif x == 1 { }"),
            ("let x = 1\nif x is 1 { }",
             "let x = 1\nif x == 1 { }"),
            ("let x = 1\nif x is not 1 { }",
             "let x = 1\nif x != 1 { }"),
            ("let x = 1\nif x === 1 { }",
             "let x = 1\nif x == 1 { }"),
            ("let x = 1\nif x !== 1 { }",
             "let x = 1\nif x != 1 { }"),
            ('let s = "abc"\nprint(s[0:2])',
             'let s = "abc"\nprint(s[0..2])'),
            ('var m Map[str, int] = Map.new()\nprint(m.get("a", 0))',
             'var m Map[str, int] = Map.new()\nprint((m.get("a") else 0))'),
            ("var xs List[int] = List()\nxs.push(1)",
             "own xs List[int] = List.new()\nxs.push(1)"),
            ("print(int(2.5))",
             "print(2.5 as int)"),
            ('var m Map[str, int] = Map.new()\nm.set("a", 1)\ndelete(m, "a")',
             'var m Map[str, int] = Map.new()\nm.set("a", 1)\nm.remove("a")'),
            ("let o ?int = 1\nprint(o.unwrap_or(2))",
             "let o ?int = 1\nprint((o else 2))"),
            ("let n = 5\nlet s str = n\nprint(s)",
             "let n = 5\nown s str = concat(n)\nprint(s)"),
            ("let n = 5\nprint(n.to_string())",
             "let n = 5\nprint(n)"),
            ("var xs List[int] = List.new()\nxs.push(1)\nif xs.contains(1) { print(xs.get(0)) }\nfor x in xs.iter() { print(x) }",
             "var xs List[int] = List.new()\nxs.push(1)\nif count(xs[..], 1) > 0 { print(xs[0]) }\nfor x in xs { print(x) }"),
            ("let n = 1\nif n { print(n) }",
             "let n = 1\nif n != 0 { print(n) }"),
            ("let a = 1\nlet b = 2\nlet x float = a / b\nprint(x)",
             "let a = 1\nlet b = 2\nlet x float = a as float / b as float\nprint(x)"),
            ("let a i32 = 1\nlet b int = a\nprint(b)",
             "let a i32 = 1\nlet b int = a as int\nprint(b)"),
            ('let s = "a"\nfor i in len(s) { print(i) }',
             'let s = "a"\nfor i in 0..len(s) { print(i) }'),
            ("fn f() -> int { 5 }\nprint(f())",
             "fn f() -> int { return 5 }\nprint(f())"),
            ("fn f() -> ?int => None\nprint(f() else 1)",
             "fn f() -> ?int => none\nprint(f() else 1)"),
            ("enum C { Red, Blue }\nlet c C = Red\nprintln(c)",
             "enum C { Red, Blue }\nlet c C = C.Red\nprintln(c)"),
            ("print(sqrt(4.0))",
             "print(4.0.sqrt())"),
            ("let o ?int = 1\nlet n = o || 2\nprint(n)",
             "let o ?int = 1\nlet n = (o else 2)\nprint(n)"),
        ):
            with self.subTest(before=before):
                self.assertEqual(self.repaired(before, ("fix", "suggest")), after)
                self.source.write_text(before)
                self.assertFalse(json.loads(self.invoke("check", "--fix", "--json", "main.pylos", status=1).stdout)["ok"])

    def repaired(self, code, kinds):
        """Apply the edits of --json until the program passes, as a tool would."""
        for _ in range(12):
            self.source.write_text(code)
            report = json.loads(self.invoke("check", "--json", "main.pylos", status={0: "ok", 1: "error"}).stdout)
            if report["ok"]:
                return code
            item = report["diagnostics"][0]
            kind = next((kind for kind in kinds if kind in item), None)
            self.assertIsNotNone(kind, (code, item))
            code = self.edited(code, item[kind])
        self.fail(code)

    def test_what_can_change_the_program_is_only_suggested(self):
        account = "struct C { n int }\nfn C.reset(c *C) -> bool {\n"
        for code, error in (
            ("let n = 8\nfor i in (0..n >> 1).rev() { print(i) }", "write (n >> 1) - 1..=0 by -1"),
            ("for i in (0..9).step_by(3).rev() { print(i) }", "a range has no methods"),
            ("for i in (0..9).rev().step_by(3) { print(i) }", "a range has no methods"),
            ("let xs = [1]\nfor i, x in enumerate(xs, 1) { print(i, x) }", "where i starts at 0, and i + 1 in the body"),
            ('let s = "ab"\nfor i, c in enumerate(s) { print(i) }', "Write for i, x in s"),
            ("own m Map[int, int] = Map.new()\nfor i, k in enumerate(m) { print(i) }", "Write for i, x in m"),
            ('own m Map[str, int] = Map.new()\nm.add("a", 1)', "To count, write *m.at(key) += 1"),
            ('own m Map[str, int] = Map.new()\nm.insert("a", 1)', "which replaces the value of a key that is there"),
            # A range reads its bound once, and its variable cannot be set.
            ("var n = 3\nfor i := 0; i < n; i++ { if i == 0 { n = 5 } }", "the body changes n, which a range cannot follow. Write var i = 0 before while i < n { ... }, with i += 1 at"),
            ("own xs List[int] = List.new()\nfor i := 0; i < len(xs); i++ { xs.push(1) }", "the body changes xs"),
            ("for (int i = 0; i < 6; i += 2) { i += 1 }", "the body changes i, which a range cannot follow. Write var i = 0 before while i < 6 { ... }, with i += 2 at"),
            ("var n = 3\nlet p = &n\nfor i := 0; i < n; i++ { *p = 5 }", "write for i in 0..n"),
            ("struct C { n int }\nvar c = C { n: 1 }\nfor i := 0; i < c.n; i++ { print(i) }", "write for i in 0..c.n"),
            ("for (i = 0; i < 3; i++) { print(i) }", "write for i in 0..3"),
            ("let k = 2\nfor i := 0; i < 3; i += k { print(i) }", "write for i in 0..3 by k"),
            # A == can stand for a =, and only the last statement of a function is its result.
            (account + "    c.n == 0\n}", "== compares. To assign, write c.n = 0, or return c.n == 0"),
            (account + "    if c.n > 1 { c.n == 0 }\n    return true\n}", "== compares. To assign, write c.n = 0"),
            ("fn f() -> bool {\n    for i in 0..3 { i < 5 }\n    return true\n}", "expected a call or assignment"),
            # Lua counts with #, and Rust marks what follows with it.
            ("let total = [1]\nlet xs = [1, #total\n]", "For a length write len(total)"),
            ("let total = [1]\nlet xs = [1, # total\n]", "A comment starts with //"),
            ("#[test]\nfn f() {}", "A comment starts with //"),
            # What a macro prints has places for its values.
            ('println!("n is {}", 1)', 'Write println("n = ", n), which takes the values in order and no places for them'),
            ("let xs = [1]\nxs.map(x->x+1)", "a point reaches through a pointer too"),
            ("const max = 3\nmax::int", "names are joined by a point"),
            ("let c byte = 1\nif c == 'é' {}", "Use double quotes for a string"),
            ("let o ?int = 1\nif let Some(None) = o {}", "there is no Some"),
            ("let o ?int = 1\nif let Ok(v) = o {}", "there is no Ok"),
            ("fn f() throws {}", "write the result type after ->"),
            ("let n u64 = 1\nprint(int(n))", "Write n as int"),
            ("let x = 2.5\nprint(int(x))", "Write x as int"),
            ("var xs int[] = [1]", "Write var xs = [1]"),
        ):
            with self.subTest(code=code):
                self.assertNotIn('"fix"', json.dumps(self.check(code, error)))
                self.assertEqual(json.loads(self.invoke("check", "--fix", "--json", "main.pylos", status=1).stdout)["fixed"], 0)
                self.assertEqual(self.source.read_text(), code)

    def test_a_repair_that_owns_memory_says_so(self):
        # What these write has to be freed, so it is not a fix, and following it does not leak.
        for before, after in (
            ("let n = 5\nlet s = n.to_string()\nprint(s)", "let n = 5\nown s = concat(n)\nprint(s)"),
            ("let n = 5\nlet s str = n\nprint(s)", "let n = 5\nown s str = concat(n)\nprint(s)"),
            ("let n = 5\nlet s = n as str\nprint(s)", "let n = 5\nown s = concat(n)\nprint(s)"),
            ("let n = 5\nprint(str(n))", "let n = 5\nprint(n)"),
            ('let s = "ab".toUpperCase()\nprint(s)', 'own s = "ab".to_upper()\nprint(s)'),
            ('let s = "ab".clone()\nprint(s)', 'own s = concat("ab")\nprint(s)'),
            ('let s = "ab".repeat(2)\nprint(s)', None),
            ('let s = "-" * 9\nprint(s)', 'own s = concat(pad("", 9, \'-\'))\nprint(s)'),
            ("var xs List[int] = [1, 2]\nprint(len(xs))", "own xs List[int] = List.from([1, 2])\nprint(len(xs))"),
            ("var xs List[int] = List()\nprint(len(xs))", "own xs List[int] = List.new()\nprint(len(xs))"),
            ("own xs List[int]\nprint(len(xs))", "own xs List[int] = List.new()\nprint(len(xs))"),
            ('own xs = List.from(["a", "b"])\nlet s = ", ".join(xs)\nprint(s)', 'own xs = List.from(["a", "b"])\nown s = join(xs[..], ", ")\nprint(s)'),
        ):
            with self.subTest(before=before):
                if after is None:
                    self.assertNotIn("fix", self.check(before, "Add it to a Builder in a loop"))
                    continue
                self.source.write_text(before)
                item = json.loads(self.invoke("check", "--json", "main.pylos", status=1).stdout)["diagnostics"][0]
                self.assertNotIn("fix", item)
                self.assertEqual(self.edited(before, item["suggest"]), after)
                self.source.write_text(after)
                self.invoke("run", "--leaks", "main.pylos")
        for code, error in (
            ("fn f(s str) {}\nf(5)", "Write s2 = concat(5) in a line before this one, and s2 here. Put own before it if"),
            ("fn f(n int) -> str => n", "Write concat(n), which the caller has to free"),
            ('let s = read_file("a")', "Write s = io_read(path) else { ... }. Put own before it if"),
            ("let s = input()", "Write line = io_read_line() else { ... }. Put own before it if"),
            ('let s = "a" + 1', 'Write own s = concat("a", 1), or pass several values to print'),
            ('let s = format("{}", 1)', 'Write s = concat("n = ", n)'),
            ('let s = strings.Join(xs, ",")', "Write s = join(parts, sep)"),
        ):
            with self.subTest(code=code):
                self.assertNotIn("fix", self.check(code, error))

    def test_a_check_that_cannot_finish_still_reports_in_json(self):
        # The text after a broken test once ended before the statement whose names were read.
        self.source.write_text('fn f() {\n}\ntest "t {" {\n    assert(true)\n}\n+ g0(0)\n')
        for flags in ((), ("--json",)):
            result = self.invoke("check", *flags, "main.pylos", status=1)
            self.assertNotIn(b"runtime error", result.stderr)
            self.assertIn(b"expected a call or assignment", result.stdout + result.stderr)
        if sys.platform != "linux":
            return
        import resource
        self.source.write_text("".join(f"fn f{i}(x int) -> int => x + {i}\n" for i in range(30000)))
        small = lambda: resource.setrlimit(resource.RLIMIT_AS, (40_000_000, 40_000_000))
        result = subprocess.run([PYLOS, "check", "--json", self.source], capture_output=True, timeout=30, preexec_fn=small)
        report = json.loads(result.stdout)
        self.assertEqual((result.returncode, report["ok"], report["warnings"]), (1, False, []))
        self.assertEqual((report["diagnostics"][0]["code"], report["diagnostics"][0]["message"]),
                         ("tool", "the compiler could not finish this check. Standard error says why"))
        self.assertIn(b"out of memory", result.stderr)

    def test_a_guessed_name_is_only_suggested(self):
        account = "struct Account { balance int, is_locked bool }\nfn Account.deposit(a *Account, n int) { a.balance += n }\n"
        for before, wrong, right in (
            ("fn lock_account(n int) { println(n) }\nunlock_account(1)", "unlock_account", "lock_account"),
            (account + "var a = Account { balance: 1, is_locked: true }\na.undeposit(1)", "undeposit", "deposit"),
            (account + "let a = Account { balance: 1, is_locked: true }\nprintln(a.is_unlocked)", "is_unlocked", "is_locked"),
            (account + "let a = Account { balance: 1, is_unlocked: true }\nprintln(a.balance)", "is_unlocked", "is_locked"),
            (account + "let a = Acount { balance: 1, is_locked: true }\nprintln(a.balance)", "Acount", "Account"),
            ("fn is_valid(n int) -> bool => n > 0\nprintln(is_invalid(5))", "is_invalid", "is_valid"),
            ("fn far() {}\nfra()", "fra", "far"),
            ("fn step_1() {}\nstep_2()", "step_2", "step_1"),
            ("let count = 1\nprint(cuont)", "cuont", "count"),
            ("enum Color { Green }\nprintln(Color.Gren)", "Gren", "Green"),
            ("pritnln(1)", "pritnln", "println"),
        ):
            with self.subTest(before=before):
                self.source.write_text(before)
                item, = json.loads(self.invoke("check", "--json", "main.pylos", status=1).stdout)["diagnostics"]
                self.assertIn(f"did you mean '{right}'?", item["message"])
                self.assertNotIn("fix", item)
                self.assertEqual(self.edited(before, item["suggest"]), before.replace(wrong, right))
                report = json.loads(self.invoke("check", "--fix", "--json", "main.pylos", status=1).stdout)
                self.assertEqual((report["fixed"], self.source.read_text()), (0, before))
        # No message with a guess makes a fix, wherever it is written.
        for file in (ROOT / "compiler").glob("*.pylos"):
            code = re.sub(r"fn suggest_name\(.*?\n}\n", "", file.read_text(), flags=re.S)
            for call in re.finditer(r"(?:offer|offer_word|rewrite)\([^\n]*\b\w+\.best\b", code):
                self.fail(f"{file.name}: {call.group()}")

    def edited(self, code, repair):
        edit, = repair["edits"]
        self.assertEqual(set(edit), {"line", "column", "end_line", "end_column", "text"})
        lines = code.split("\n")
        start, end = (sum(len(line) + 1 for line in lines[:edit[line] - 1]) + edit[column] - 1
                      for line, column in (("line", "column"), ("end_line", "end_column")))
        return code[:start] + edit["text"] + code[end:]

    def test_no_fix_where_the_program_must_decide(self):
        for code, error in (("let x = 2.5\nlet n int = x", "which drops the fraction"),
                            ("fn f() -> ?int => nil", "write none, or null for a pointer"),
                            ("let x = 1 /* why */ ? 2 : 3", "there is no ?:"),
                            ("let x = (1 +\n2) ? 2 : 3", "there is no ?:"),
                            ("fn f[T](x T) -> int => x + 0.5\nf(1)", "cannot mix")):
            with self.subTest(code=code):
                self.assertNotIn("fix", self.check(code, error))
                self.assertIn(b'"fixed":0', self.invoke("check", "--fix", "--json", "main.pylos", status=1).stdout)
                self.assertEqual(self.source.read_text(), code)

    def test_a_syntax_error_ends_its_declaration(self):
        wrong = "fn last() { let n int = true }\n"
        for code, places in (
            # The header of a function still counts, and its body is not checked.
            ("fn f(x int) -> int {\n    let y = (x\n    return zz\n}\nfn g() { print(f(true)) }\n", [(2, 13), (5, 18)]),
            ("fn f(x int) -> int => x +\nfn g() { print(f(true)) }\n", [(2, 1), (2, 18)]),
            # Nothing is said about names that the broken part would have declared.
            ("fn f(x int, y = 3) -> int { return x }\nfn g() { print(f(1, true)) }\n", [(1, 15)]),
            ("struct P { x int; y = 3 }\nfn P.sum(p P) -> int => p.x\nfn g(p P) -> int => p.sum()\n", [(1, 21)]),
            ("enum C { Red | Blue }\nstruct S { c C }\nfn g(s S) -> bool => s.c == C.Red\n", [(1, 14)]),
            ("extern fn] puts(s *byte) -> i32\nfn g() { puts(null) }\n", [(1, 10)]),
            ("let x = (1 + 2]\nlet y = x + 1\nprintln(y)\n", [(1, 9)]),
            ("def add(a, b):\n    return a + b\n\nprintln(add(1, 2))\n", [(1, 1)]),
            ("class P:\n    def go(self):\n        return 1\n\nlet p = P()\nprintln(p.go())\n", [(1, 1)]),
            ("fn none() -> int => 1\nprintln(none())\n", [(1, 4)]),
            # A message that needs an earlier line belongs to it, also when that one is fine.
            ("let o ?int = 1\nlet v = o\nelse { die(1) }\nprintln(v)\n", [(3, 1)]),
            # A brace that closes too much is reported once, and what follows can belong to it.
            ("fn f() {\n    if true {\n    }\n    }\n    let k = zz\n}\n", [(6, 1)]),
            ("fn f() {\n    if true {\n    println(1)\n}\n\n", [(2, 13)]),
            # The words of the scanner and an import are no different.
            ("fn f() {\n    let c = 'ab'\n    println(c)\n}\nfn g() { println(`x`) }\n", [(2, 13), (5, 18)]),
            ("import \"nothing\"\nfn f() { helper(1) }\n", [(1, 1)]),
            # The => can stand for the -> of a result, and a statement left out can have joined a thread.
            ("fn f(v int) => int {\n    return v\n}\nprintln(f(1))\n", [(2, 5)]),
            ("fn use(xs []int) -> int => len(xs)\nown xs = alloc(int, 1)\nlet t = spawn use(xs)\nprintln(join t)\n", [(4, 14)]),
            # So are errors in the types of a header.
            ("struct A { x Foo }\nstruct B { a A }\nfn g(b B) -> int { return b.a.x }\n", [(1, 14)]),
            ("fn g(x Foo) {}\nfn h() { g(1) }\nfn i(x Bar) {}\n", [(1, 8), (3, 8)]),
        ):
            with self.subTest(code=code):
                self.source.write_text(code)
                found = json.loads(self.invoke("check", "--json", "main.pylos", status=1).stdout)["diagnostics"]
                self.assertEqual([(x["line"], x["column"]) for x in found], places, found)
                at = code.count("\n") + 1
                self.source.write_text(code + wrong)
                found = json.loads(self.invoke("check", "--json", "main.pylos", status=1).stdout)["diagnostics"]
                self.assertEqual([(x["line"], x["column"]) for x in found], places + [(at, 25)], found)
        # Each file has its own, and a run ends after 20.
        (self.root / "lib.pylos").write_text("fn twice(x int) -> int {\n    return x * * 2\n}\nfn broke(x) {}\n")
        self.source.write_text('import "lib"\nfn f() { println(twice(true), broke(1)) }\nfn g() { println(twice(true)) }\n')
        found = json.loads(self.invoke("check", "--json", "main.pylos", status=1).stdout)["diagnostics"]
        self.assertEqual([(x["file"], x["line"]) for x in found], [("lib.pylos", 2), ("lib.pylos", 4), ("main.pylos", 3)])
        self.source.write_text("".join(f"fn f{i}() {{ let x = = }}\n" for i in range(30)))
        report = self.invoke("check", "main.pylos", status=1).stderr.decode()
        self.assertEqual(report.count("error: "), 20)
        # A program with an error does not run, and its first part does not either.
        self.source.write_text("println(1)\nfn f() { ( }\n")
        self.assertEqual(self.invoke("main.pylos", status=1).stdout, b"")

    def test_a_function_reports_up_to_three_errors(self):
        for code, places in (
            ("fn f(a int, s str) -> int {\n    let x int = true\n    println(zz)\n    s.lenn()\n    println(yy)\n    return a\n}\n",
             [(2, 17), (3, 13), (4, 5)]),
            ('test "t" {\n    let n int = true\n    assert(zz); assert(yy)\n}\n', [(2, 17), (3, 12), (3, 24)]),
            ('let n int = true; println(zz)\nfn f() { println(yy) }\nprintln(xx, 1)\n', [(1, 13), (1, 27), (2, 18), (3, 9)]),
            # A name that a wrong statement declares or gives a value of another type, and the unknown one, are not used again.
            ("fn f() -> int {\n    let x int = true\n    println(zz)\n    println(zz)\n    return x + 1\n}\n", [(2, 17), (3, 13)]),
            ("fn f() {\n    var x = 1\n    x = true\n    let y str = x\n}\n", [(3, 9)]),
            ("fn f(o ?int) -> int {\n    if o == none and zz {\n        return 1\n    }\n    return o\n}\n", [(2, 22), (5, 12)]),
            ("struct P { x int }\nfn f(p P) -> int {\n    println(p.y)\n    println(p.y)\n    return p.x\n}\n", [(3, 13)]),
            # Only errors that no earlier statement can cause follow the first.
            ("fn f(s str) -> int {\n    println(zz)\n    own t = s\n}\n", [(2, 13)]),
            # A function that is one expression has one error.
            ("fn f() -> int => zz + yy\n", [(1, 18)]),
        ):
            with self.subTest(code=code):
                self.source.write_text(code)
                found = json.loads(self.invoke("check", "--json", "main.pylos", status=1).stdout)["diagnostics"]
                self.assertEqual([(x["line"], x["column"]) for x in found], places, found)
                text = self.invoke("check", "main.pylos", status=1).stderr.decode()
                self.assertEqual(text.count("error: "), len(places))

    def test_a_break_in_a_program_gives_one_report(self):
        # Every error that follows from another would show here.
        code = (ROOT / "examples" / "words.pylos").read_text()
        code += "\n".join(["", "struct Box { side int, name str }", "fn Box.area(b Box) -> int => b.side * b.side",
                           "enum Kind { Small, Large(n int) }", "fn kind(b Box) -> Kind {", "    if b.area() > 10 {",
                           "        return Kind.Large(b.side)", "    }", "    return Kind.Small", "}",
                           'test "kind" {', '    let b = Box { side: 4, name: "b" }', "    assert(b.area() == 16)", "}", ""])
        self.source.write_text(code)
        self.invoke("check", "main.pylos")
        tokens = [t for t in re.finditer(r'//[^\n]*|"(?:\\.|[^"\\\n])*"|\w+|[^\w\s]', code) if not t.group().startswith("//")]
        for i, token in enumerate(tokens):
            start, end = token.span()
            for text in ("@", token.group() + " ]") + ("",) * (token.group() in "(){}[]") if i % 3 == 0 else ("= =",):
                broken = code[:start] + text + code[end:]
                self.source.write_text(broken)
                run = subprocess.run([PYLOS, "check", "--json", "main.pylos"], cwd=self.root, capture_output=True, timeout=10)
                found = json.loads(run.stdout)["diagnostics"]
                self.assertLessEqual(len(found), 1, (broken[max(0, start - 40):start + 40], found))

    def test_check_fix_repairs_what_it_can(self):
        self.source.write_text("fn f() -> int {\n    let x = pub\n    5\n}\nfn g() { println(True); missing(2) }\nfn h() {\n    # é\n    assert_eq(1, 1)\n}\n")
        run = self.invoke("check", "--fix", "main.pylos", status=1)
        self.assertEqual(run.stdout, b"")
        text = run.stderr.decode()
        self.assertIn("unknown function 'missing'", text)
        self.assertIn("unknown name 'pub'", text)
        self.assertTrue(text.endswith("main.pylos:5: True -> true\nmain.pylos:7: # é -> // é\nmain.pylos:8: assert_eq(1, 1) -> assert(1 == 1)\n"
                                      "repaired 3 errors in main.pylos\n"), text)
        self.assertIn("fn g() { println(true); missing(2) }\nfn h() {\n    // é\n    assert(1 == 1)\n}\n", self.source.read_text())
        # Without an error it says nothing and leaves the file.
        good = "let x = 1;\n"
        self.source.write_text(good)
        run = self.invoke("check", "main.pylos", "--fix")
        self.assertEqual((run.stdout, run.stderr, self.source.read_text()), (b"", b"", good))
        self.assertEqual(json.loads(self.invoke("check", "--fix", "--json", "main.pylos").stdout), {"ok": True, "diagnostics": [], "warnings": [], "fixed": 0, "edits": [], "undone": [], "stopped_at_limit": False})
        # An imported file is reported and not changed.
        (self.root / "other.pylos").write_text("fn f() { println(True) }\n")
        self.source.write_text('import "other"\nprintln(1)\n')
        self.invoke("check", "--fix", "main.pylos", status=1)
        self.assertEqual((self.root / "other.pylos").read_text(), "fn f() { println(True) }\n")
        error = self.invoke("check", "--fix", "-", data=b"x", status=1).stderr
        self.assertIn(b"--fix changes a file, so it cannot take standard input", error)

    def test_a_habit_message_needs_the_whole_habit(self):
        # A missing or stray sign can look like the start of another language.
        for code, line, column, message in (
            ("fn main() {\n    let n = max(1, 2\n    if n == 1 {\n        println(n)\n    }\n}", 2, 16, "this '(' is never closed"),
            ("fn main() {\n    let n = max(1, 2\n    if n == 1 { print(n) } else { print(2) }\n}", 2, 16, "this '(' is never closed"),
            ("fn main() {\n    println(1\n    for i in 0..3 { println(i) }\n}", 2, 12, "this '(' is never closed"),
            ("fn f(a int, b int -> int {\n    return a\n}\nprintln(f(1, 2))", 1, 5, "this '(' is never closed"),
            ("fn f(a int, b [2]int-> int => a\nprintln(f(1, 2))", 1, 5, "this '(' is never closed"),
            ("fn f(x int) -> int => x\nfn g(c bool) {\n    let a = f(f(1) if c { println(1) }\n}", 3, 14, "this '(' is never closed"),
            ("let xs = [1, 2\nlet a = xs[0] if true else 2", 1, 10, "this '[' is never closed"),
            ("fn f() -> int {\n    return 1\n\nconst A = 1\nprintln(f() + A)", 1, 15, "this '{' is never closed"),
            ("fn f(x int) -> int {\n    var y = x\n+\n\nfn g() {}\ng()", 1, 20, "this '{' is never closed"),
            ("println(1 if true)", 1, 11, "expected ',' or ')'"),
            ("println(1 for 2)", 1, 11, "expected ',' or ')'"),
            ("println(:: 2)", 1, 9, "expected an expression"),
            ("let a = 1\nprintln(a=)", 2, 10, "expected ',' or ')'"),
            ("go f(x int) {\n    println(x)\n}", 1, 4, "expected a newline or ';'"),
            ("fn f() {\n    go x = 1\n}", 2, 8, "expected a newline or ';'"),
            ("del a, b in [1] {\n}", 1, 5, "expected a newline or ';'"),
            ("del f(x int) -> int {\n    return x\n}", 1, 5, "expected a newline or ';'"),
            ("fn f() {\n    delete n = 1\n}", 2, 12, "expected a newline or ';'"),
        ):
            with self.subTest(code=code):
                found = self.check(code, message)
                self.assertEqual((found["line"], found["column"], found["message"]), (line, column, message))
        self.check("let c = true\nprintln(1 if c else 2)", "write if c { 1 } else { 2 }")
        for code in ("go f(1)", "go p.run([1, 2], (3))", "go func() { println(1) }()"):
            self.check(code, "a thread starts with let t = spawn f(x)")
        for code in ("del xs", "delete p.xs; f()", "fn f() { del a[0].b }"):
            self.check(code, "write free(x) for memory you own")
        self.check("del m.sizes[f(1)]", "write m.sizes.remove(f(1))")
        self.check("let ys = [x * 2 for x in [1, 2]]", "there are no comprehensions")

    def test_a_header_can_end_anywhere(self):
        # Each file ends after some byte of a declaration, with and without a line break.
        for code in ("fn main[T](x []T) -> [2]int", "struct B[T] { a [3]T, b ?int }", "enum E[T] { A(x []T), B }", "extern fn puts(s *byte) -> i32",
                     'test "a[0]" { assert(1 < 2) }', "const n [2]int = [1, 2]", "own m Map[str, []int] = Map.new()", "pub fn f() {}"):
            for end in range(1, len(code) + 1):
                for tail in ("", "\n"):
                    run = self.invoke("check", "--json", "-", data=(code[:end] + tail).encode(), status={0: "", 1: ""})
                    with self.subTest(code=code[:end] + tail):
                        self.assertNotIn(b"runtime error", run.stderr)
                        self.assertNotIn(b'"code":"tool"', run.stdout)
        self.check("fn main[", "this '[' is never closed")

    def test_a_message_shows_the_whole_expression(self):
        # Every kind of expression, as what a repair moves.
        pre = "struct R { a int }\nfn h() -> ?int => 1\nfn g(a int) -> int => a\nfn main() {\n    let c = argc() > 0\n    let n = argc()\n    let xs = [1, 2]\n    let s = \"a\\\"b\"\n"
        post = "\n    println(c, n, xs, s)\n}\n"
        for value, plain in (("if c { 1 } else { 2 }", False), ("h() else 0", False), ("match n { 1 => 2, _ => 3 }", False), ("R { a: 2 }.a", True), ("g(g(n) + 1)", True),
                             ("n + 1", False), ("-n", False), ("n as int", False), ("xs[n - 1]", True), ("len(s)", True), ('len("q\\"\\n")', True), ("if c { n } else { 0 } + 1", False)):
            given = value if plain else f"({value})"
            for wrong, right in ((f"println(int({value}))", f"println({given} as int)"), (f"println(ord({value}) * 2)", None),
                                 (f"println(float({value}) * 2.0)", f"println(({given} as float) * 2.0)"),
                                 (f"for i in range({value}) {{ println(i) }}", "for i in 0.." + (f"({value})" if "{" in value or "else" in value else value) + " { println(i) }")):
                if right is None:
                    continue
                with self.subTest(code=wrong):
                    found = self.check(pre + "    " + wrong + post, "")
                    self.assertEqual(hints.repaired(pre + "    " + wrong + post, found["fix"]["edits"]), pre + "    " + right + post)
                    self.check(pre + "    " + right + post)

    def test_a_type_with_its_brackets_behind_is_repaired(self):
        for before, after in (("struct S { a int[], b int }", "struct S { a []int, b int }"), ("struct S {\n    a int[]\n    b int\n}", "struct S {\n    a []int\n    b int\n}"),
                              ("fn f(x []int) -> int[] => x", "fn f(x []int) -> []int => x"), ("enum E { A(x int[]), B }", "enum E { A(x []int), B }"),
                              ("let m Map[str, int[]] = Map.new()", "let m Map[str, []int] = Map.new()"), ("fn f(x int[][]) {}", "fn f(x [][]int) {}"),
                              ("struct S { a int? }", "struct S { a ?int }")):
            with self.subTest(code=before):
                found = self.check(before, " first")
                self.assertEqual(hints.repaired(before, found["fix"]["edits"]), after)
        self.assertIn("suggest", self.check("struct S { a int[2] }", "write [2]int, with the brackets first"))
        self.check("enum E { A(int[]), B }", "expected a name and then a type, as in items []int")

    def test_a_habit_message_names_the_habit_that_stands_there(self):
        for code, message in (("#include <stdio.h>", "another file is named as in import"), ("#define N 3", "There is no preprocessor. Write const size = 10"),
                              ("fn f(xs []int) -> int => #xs", "For a length write len(xs)"), ("for  in 2..5 {}", "a loop names what it goes over"),
                              ("struct R { x int }\nfn f(a R) { let dx  a.x - 1 }", "a value needs = before it, as in let dx = a.x"), ("struct P { x int }\nlet p = P { x = 1 }", "a field takes ':', as in x: 1"),
                              ("struct P { s str }\nfn mk(s str) -> P => { s: s }", "Write P { s: s }"), ('fn f() { print "x" }', 'a call needs parentheses, as in print("x")'),
                              ('importz "std/map"', "unknown word 'importz', did you mean 'import'?"), ('import import "std/text"', "expected a quoted import path"),
                              ("int add(int a, int b) { return a + b; }", "a function starts with fn"), ("fn f(int a) {}", "The type follows the name. Write a int"),
                              ('println(f"x")', "strings have no prefixes"),
                              ("var xs = [1]\nfor x in xs.iter_mut() { println(x) }", "write for i in 0..len(xs) and change xs[i]")):
            with self.subTest(code=code):
                self.check(code, message)
        found = self.check("fn f(n int) { if n > 1 ? true : false { println(1) } }", "there is no ?:")
        self.assertEqual(found["suggest"]["edits"][0]["text"], "(if n > 1 { true } else { false })")

    def test_an_unknown_name_is_one_report(self):
        def places(code):
            self.source.write_text(code)
            run = self.invoke("check", "--json", "main.pylos", status=1)
            return [(item["line"], item["code"]) for item in json.loads(run.stdout)["diagnostics"]]
        # What cannot be read can be what declares a name.
        for code in ("fn save(n int) { println(n) }\n delete_all(n int) { println(n) }\nfn main() {\n    save(1)\n    delete_all(2)\n}\n",
                     "fn f() -> int => 1\nstrct R { x int }\nfn g(r *R) -> int { return r.x }\nfn h(r R) -> int => r.x\nprintln(f())\n",
                     "fn f() {\n    let = 3\n    println(n)\n}\n",
                     "enum Color Red, Blue }\nfn f(c Color) -> bool => c == Color.Red\n",
                     "fn main() {\n    own  = concat(\"a\", \"b\")\n    println(s)\n}\n"):
            with self.subTest(code=code):
                found = places(code)
                self.assertEqual([kind for _, kind in found if kind.startswith("unknown-")], [])
                self.assertEqual(len(found), 1, found)
        # But not in another function.
        self.assertEqual(places("fn f() {\n    let = 3\n    println(n)\n}\nfn g() { println(n) }\n"), [(2, "syntax"), (5, "unknown-name")])
        self.check('own  = concat("a", "b")', 'own needs a name, as in own s = concat("a", "b")')
        # Each name once, whether it is a type, a function or a field.
        self.assertEqual(places("struct Q { x int }\nfn a(r *R) -> int => 1\nfn b(r *R) -> int => 2\nfn c(q Q) -> int => q.y\n"
                                "fn d(q Q) -> int => q.y\nfn e() -> int => gone(1)\nfn g() -> int => gone(2)\nfn h() -> int => lost\n"),
                         [(2, "unknown-type"), (4, "unknown-field"), (6, "unknown-function"), (8, "unknown-name")])

    def test_check_fix_makes_every_certain_repair(self):
        # An error that a repair uncovers is reported, and the repair stays.
        for line, after, reason in (("def f(a int) -> int { return a.nope }", "fn f(a int) -> int { return a.nope }", "int has no field 'nope'"),
                                    ("fn f(a string) -> int => a + 1", "fn f(a str) -> int => a + 1", "operator '+'"),
                                    ("def f(a string) -> bool => True", "fn f(a str) -> bool => true", None),
                                    ("fn f(n int, x float) -> float => x * int(n)", "fn f(n int, x float) -> float => x * ((n as int) as float)", None)):
            with self.subTest(code=line):
                source = "fn g() -> bool {{ let mut x = true; return x }}\n{}\nprintln(g())\n"
                self.source.write_text(source.format(line))
                offered = json.loads(self.invoke("check", "--json", "main.pylos", status=1).stdout)["diagnostics"]
                report = json.loads(self.invoke("check", "--fix", "--json", "main.pylos", status=int(reason is not None)).stdout)
                self.assertEqual(self.source.read_text(), source.format(after).replace("let mut", "var"))
                self.assertEqual(report["edits"][0], {"line": 1, "old": "let mut", "new": "var"})
                self.assertEqual((len(report["edits"]), report["undone"]), (report["fixed"], []))
                self.assertGreaterEqual(report["fixed"], sum("fix" in item for item in offered))
                self.assertEqual(any("fix" in item for item in report["diagnostics"]), False)
                if reason:
                    self.assertIn(reason, report["diagnostics"][0]["message"])
        # No more than 100 repairs, also when one gives the next.
        self.source.write_text("println(True)\n" * 130)
        report = json.loads(self.invoke("check", "--fix", "--json", "main.pylos", status=1).stdout)
        self.assertEqual((report["fixed"], len(report["edits"]), self.source.read_text().count("true")), (100, 100, 100))
        self.assertEqual([edit["line"] for edit in report["edits"]], list(range(1, 101)))
        # Places are those of the file as it is written.
        self.source.write_text("println(\"a\");println(True)\nlet mut x = 1\nfor (int i = 0; i < 3; i++) { x += i }\nprintln(x)\n")
        run = self.invoke("check", "--fix", "main.pylos")
        self.assertEqual(run.stderr.decode().splitlines(), ["main.pylos:1: True -> true", "main.pylos:2: let mut -> var",
                         "main.pylos:3: for (int i = 0; i < 3; i++) -> for i in 0..3", "repaired 3 errors in main.pylos"])
        # A warning is printed once, and another name of the file stays one.
        self.source.write_text("def f() {}\nfor i in 5..0 { print(i) }\nf()\n")
        os.link(self.source, self.root / "other.pylos")
        self.assertEqual(self.invoke("check", "--fix", "main.pylos").stderr.count(b"warning: "), 1)
        self.assertEqual((self.root / "other.pylos").read_bytes(), self.source.read_bytes())
        self.assertIn(b"fn f() {}", self.source.read_bytes())
        # The repairs of one check are made at once, so many broken functions take a few checks.
        self.source.write_text("".join(f"def f{i}(a int) -> int {{ return a }}\n" for i in range(5000)))
        import resource
        before = resource.getrusage(resource.RUSAGE_CHILDREN).ru_utime
        self.assertEqual(self.invoke("check", "--fix", "main.pylos", status=1).stderr.count(b": def -> fn\n"), 100)
        # The time of its processor, which other programs on the machine do not change much.
        self.assertLess(resource.getrusage(resource.RUSAGE_CHILDREN).ru_utime - before, 9)

    def fixed(self, code):
        """What --fix leaves of a program, and its report."""
        self.source.write_text(code)
        report = json.loads(self.invoke("check", "--fix", "--json", "main.pylos", status={0: "ok", 1: "error"}).stdout)
        return self.source.read_text(), report

    def test_check_fix_never_changes_what_a_program_does(self):
        # Each of these has a likely repair that passes the check and can mean something else.
        for code, suggested in (
            ("fn f(n uint) {\n    for (int i = 0; i < n; i++) { println(i - 1) }\n}\nf(1)", None),
            ("let n = 'c'\nfor (int i = 0; i < n; i++) { println(i) }", None),
            ("var n = 3\nfor i := 0; i < n; i++ { println(i) }", "for i in 0..n"),
            ("for (var i = 0; i < 3; i++) { println(i) }", "for i in 0..3"),
            ("fn f(n int) {\n    let a = 0\n    for (int i = a; i < n; i++) { println(i) }\n}\nf(1)", "for i in a..n"),
            ("var total = 3\n-- total\nprintln(total)", "//"),
            ("var total = 3\n--total\nprintln(total)", "total -= 1"),
            ("var total = 3\n++ total\nprintln(total)", "total += 1"),
            ("fn f() -> int[]? => none\nprintln(f() == none)", "?[]int"),
            ("fn f(p *int[]) => println((*p)[0])\nlet xs = [1]\nlet ys = xs[..]\nf(&ys)", "[]int"),
            ("fn f(p []int?) => println(len(p))\nf([1])", "?int"),
            ("let c = 'c'\nlet n = 1000\nprintln(n + ~c)", "(~c) as int"),
            ('println!("a }} b")', None),
            ("let c = '7'\nprintln(int(c))", "c as int"),
            ("var o ?int = 3\nlet p = &o\nprintln(p.is_none())", "*p == none")):
            with self.subTest(code=code):
                self.source.write_text(code)
                offered = json.loads(self.invoke("check", "--json", "main.pylos", status=1).stdout)["diagnostics"]
                self.assertEqual([item for item in offered if "fix" in item], [])
                if suggested:
                    self.assertEqual(offered[0]["suggest"]["edits"][0]["text"], suggested)
                else:
                    self.assertNotIn("suggest", offered[0])
                self.assertEqual(self.fixed(code)[0], code)
        for code, after in (
            ("let n = 4\nfor (int i = 1; i < n; i += 2) { println(i) }", "let n = 4\nfor i in 1..n by 2 { println(i) }"),
            ("fn f(a int) {\n    let n int = a\n    for i := 0; i < n; i++ { println(i) }\n}\nf(2)", "fn f(a int) {\n    let n int = a\n    for i in 0..n { println(i) }\n}\nf(2)"),
            ("var i = 1\n++i\nprintln(i)", "var i = 1\ni += 1\nprintln(i)"),
            ("var i = 1\ni ++\nprintln(i)", "var i = 1\ni += 1\nprintln(i)"),
            ("let v = 1.\nprintln(v)", "let v = 1.0\nprintln(v)"),
            ("struct P { x int }\npub fn P.f(p P) => println(p.x)\nP { x: 1 }.f()", "struct P { x int }\nfn P.f(p P) => println(p.x)\nP { x: 1 }.f()")):
            with self.subTest(code=code):
                text, report = self.fixed(code)
                self.assertEqual((text, report["ok"]), (after, True))
        # A private name keeps its pub, which says that something may be wrong.
        hidden = "struct P { x int }\npub fn P._f(p P) => println(p.x)\nP { x: 1 }._f()"
        self.assertEqual(self.fixed(hidden)[0], hidden)

    def test_check_fix_never_breaks_the_syntax(self):
        syntax = {"syntax", "unclosed", "character"}
        for code, undone in (
            ("fn f(c bool) {\n    if c { return # done }\n    println(1)\n}\nf(true)", 0),
            ("fn f(c bool) {\n    if c # first {}\n    println(1)\n}\nf(true)", 1),
            ("fn f() -> int { return 1 # always }\nprintln(f())", 0),
            ("var xs = List.from([1])\nxs.length -= 1", 0),
            ("var xs = List.from([1])\nxs.length++", 0)):
            with self.subTest(code=code):
                text, report = self.fixed(code)
                self.assertEqual((text, report["fixed"], len(report["undone"])), (code, 0, undone))
        self.assertEqual((report["ok"], "fix" in report["diagnostics"][0], "suggest" in report["diagnostics"][0]), (False, False, False))
        # The others of the same check stay.
        text, report = self.fixed("let mut a = True\nif a # first {}\nprintln(a)")
        self.assertEqual(text, "var a = true\nif a # first {}\nprintln(a)")
        self.assertEqual([item["message"] for item in report["undone"]], ["a body needs { }, as in if x > 0 { ... }"])
        # An error on another line was hidden by the first.
        text, report = self.fixed("fn f() {\n    let mut a = 1\n    println(a)\n    let = 2\n}\nf()")
        self.assertEqual((text.splitlines()[1], report["undone"]), ("    var a = 1", []))
        self.assertIn(report["diagnostics"][0]["code"], syntax)

    def test_check_fix_looks_past_the_report(self):
        # The report has room for three errors of a function and 20 in all.
        broken = "".join(f"fn f{i}() -> bool {{\n    println(a{i})\n    println(b{i})\n    println(c{i})\n    println(d{i})\n    return True\n}}\n" for i in range(30))
        text, report = self.fixed(broken)
        self.assertEqual((text.count("return true"), report["fixed"], len(report["diagnostics"])), (30, 30, 20))
        self.assertEqual(report["stopped_at_limit"], False)
        text, report = self.fixed("println(True)\n" * 101)
        self.assertEqual((report["fixed"], report["stopped_at_limit"]), (100, True))
        self.source.write_text("println(True)\n" * 101)
        run = self.invoke("check", "--fix", "main.pylos", status=1)
        self.assertIn(b"stopped after 100 repairs, and there are more to make. Run it again", run.stderr)
        text, report = self.fixed("println(True)\n" * 100)
        self.assertEqual((report["ok"], report["fixed"], report["stopped_at_limit"]), (True, 100, False))

    def test_an_edit_that_check_drops_is_dropped_by_fix_too(self):
        # The rest of the line would still not parse.
        for code in ("println(1 ? 2 : 3) )\n", "fn f() {\n    if var x = 1 ? 2 : 3 ] {}\n}\n"):
            self.source.write_text(code)
            plain = json.loads(self.invoke("check", "--json", "main.pylos", status=1).stdout)
            text, report = self.fixed(code)
            self.assertEqual((text, report["diagnostics"]), (code, plain["diagnostics"]))

    def test_check_fix_keeps_a_repair_beside_another_mistake(self):
        text, report = self.fixed("fn main() {\n    let s = 'ab' # hi\n    println(s)\n}\n")
        self.assertEqual((text, report["ok"], report["fixed"]), ('fn main() {\n    let s = "ab" # hi\n    println(s)\n}\n', False, 1))
        self.assertIn("unexpected character '#'", report["diagnostics"][0]["message"])

    def test_an_edit_beside_a_repair_waits_for_the_next_check(self):
        # The second error is found in text where the first is repaired, and has its places.
        head = 'let x = 2.5\nlet s = "abc"\n'
        for before, after in (("println((s.len()) - x)", "println((len(s) as float) - x)"), ("println(s.len() - x)", "println(len(s) as float - x)")):
            with self.subTest(code=before):
                self.source.write_text(head + before + "\n")
                found = json.loads(self.invoke("check", "--json", "main.pylos", status=1).stdout)["diagnostics"]
                self.assertEqual([item["fix"]["edits"][0]["text"] for item in found if "fix" in item], ["len(s)"])
                self.assertEqual(self.fixed(head + before + "\n")[0], head + after + "\n")

    def test_check_fix_asks_which_declaration_a_loop_means(self):
        # A function does not see the variable of a script, so n is the uint and i - 1 stops.
        code = "let n = 5\nfn show() {\n    for (int i = 0; i < n; i++) { println(i - 1) }\n}\nshow()\nprintln(n)\nconst n uint = 3\n"
        text, report = self.fixed(code)
        self.assertEqual((text, report["fixed"], report["ok"]), (code, 0, False))
        text, report = self.fixed("let n = 5\nfor (int i = 0; i < n; i++) { println(i - 1) }\n")
        self.assertEqual((text.splitlines()[1], report["ok"]), ("for i in 0..n { println(i - 1) }", True))

    def test_check_names_the_command_that_repairs(self):
        def last(code, name="main.pylos", *args):
            (self.root / name).write_text(code)
            return self.invoke("check", *args, name, status=1).stderr.decode().splitlines()[-1]
        self.assertEqual(last("println(True)\n"), "pylos check --fix main.pylos makes each certain repair that works. It has one")
        self.assertEqual(last("println(True)\nprintln(False)\n"), "pylos check --fix main.pylos makes each certain repair that works. Both have one")
        self.assertEqual(last("println(True)\nprintln(False)\nassert_eq(1, 1)\n"), "pylos check --fix main.pylos makes each certain repair that works. All of them have one")
        self.assertEqual(last("println(True)\nprintln(qq)\n"), "pylos check --fix main.pylos makes each certain repair that works. 1 of 2 has one")
        self.assertEqual(last("println(True)\n", "a b.pylos"), "pylos check --fix 'a b.pylos' makes each certain repair that works. It has one")
        # Nothing to repair, a repair in another file, and output for programs.
        self.assertIn("^", last("println(qq)\n"))
        self.source.write_text("println(True)\n")
        self.assertIn("^", last('import "main"\nprintln(1)\n', "user.pylos"))
        self.source.write_text("println(True)\n")
        self.assertNotIn(b"--fix", self.invoke("check", "--json", "main.pylos", status=1).stdout)
        self.assertNotIn(b"--fix", self.invoke("check", "-", data=b"println(True)\n", status=1).stderr)
        self.assertNotIn(b"--fix", self.invoke("main.pylos", status=1).stderr)

    def test_one_round_names_the_mistakes_of_a_program(self):
        code = """struct Entry {
    minutes int,
    mut person str,
    project str
}

func Entry.show(e Entry) {
    println(e.persn, " ", e.minutes)
}

fn parse(s str) -> int? {
    let n = s.to_int() else return none
    if n > 100 { n = 100 }
    return n
}

fn count(xs []Entry) -> int {
    var total = 0
    for i in range(len(xs)) {
        if xs[i].minutes > limit && xs[i].person == "a"
            and xs[i].project != "" {
            total += xs[i].minuts
        } elif xs[i].minutes == 0 {
            total++
        }
    }
    return totl
}

fn main() {
    own xs List[Entry] = List::new()
    let n = parse("12") else return
    xs.append(Entry { minutes: n, person: "a", project: "b" })
    println(count(xs[..]), missing(n))
}
"""
        self.source.write_text(code)
        found = [x["line"] for x in json.loads(self.invoke("check", "--json", "main.pylos", status=1).stdout)["diagnostics"]]
        # Lines 20, 22 and 24 wait for the next round.
        self.assertEqual(found, [3, 7, 8, 11, 13, 19, 21, 23, 27, 31, 33, 34])

    def test_a_mistake_is_not_reported_again_as_another(self):
        for code, lines in (
            # The header of an if or a loop is wrong, and its block is still checked.
            ("fn f(b int) {\n    if b {\n        println(qq)\n    }\n    for i in true { println(i, zz) }\n}\n", [2, 3, 5]),
            # What a wrong header declares is known to exist.
            ("fn f() {\n    if let x = 3 { println(x) }\n    while let y = 4 { println(y) }\n}\n", [2, 3]),
            # A block that always leaves goes with its header, so what follows can be reached.
            ("fn f(a int) -> int {\n    if a { return 1 } else { return 2 }\n}\n", [2]),
            # A name that a broken let declares.
            ("fn f() {\n    let x = 1 ? 2 : 3\n    println(x)\n    println(qq)\n}\n", [2, 4]),
            ("fn f() {\n    let = 3\n    println(x)\n}\nfn g() { println(qq) }\n", [2, 5]),
            # Braces that belong to a value say nothing about the rest.
            ("struct P { x int }\nfn f(p P) {\n    if p == P { x: 1 } { println(1) }\n}\n", [3]),
            ("fn f(p int) {\n    if p == 1\n        println(1)\n    println(2)\n}\n", [3])):
            with self.subTest(code=code):
                self.source.write_text(code)
                found = json.loads(self.invoke("check", "--json", "main.pylos", status=1).stdout)["diagnostics"]
                self.assertEqual([x["line"] for x in found], lines, found)

    def test_check_with_errors_reads_long_files_quickly(self):
        n = 16000
        shapes = {
            "a chain with one error": "fn f(a bool) {\n if a {}" + " else if a {}" * n + "\n b()\n}\n",
            "a chain of errors": "fn main() {\n if a {}" + " else if a {}" * n + "\n}\n",
            "a function for each error": "".join(f"fn go{i}(a int) {{ println(aa) }}\n" for i in range(n)),
            "an error in every statement": "fn f(a int) {\n" + "".join(f"  let v{i} = b{i}\n  println(v{i})\n" for i in range(n)) + "}\n",
        }
        for name, text in shapes.items():
            with self.subTest(shape=name):
                self.source.write_text(text)
                before = resource.getrusage(resource.RUSAGE_CHILDREN).ru_utime
                self.invoke("check", "main.pylos", status=1)
                # The first two took more than twenty seconds, and each takes less than one.
                self.assertLess(resource.getrusage(resource.RUSAGE_CHILDREN).ru_utime - before, 5)

    def test_what_newcomers_write_gets_its_rule(self):
        for code, message in (
            ("fn f(a int, b int) -> bool {\n    return a > 1\n        and b > 1\n}", "a statement ends with its line, unless that ends in an operator. Move and to the end of the line above"),
            ("fn f(a int, b int) -> int {\n    let c = a\n        + b\n    return c\n}", "Move + to the end of the line above"),
            ("fn f(a int) {\n    if a > 1\n        or a < 0 { println(a) }\n}", "Move or to the end of the line above"),
            ('fn f(s str) -> str {\n    return s\n        .trim()\n}', "a statement ends with its line, so this one cannot start with a point. End the line above with it, or put the whole value in ( )"),
            ("fn f() {\n    own let x = concat(1)\n}", "own declares a variable by itself. Write own x without let"),
            ("struct S { mut x int }", "a field takes no mut"), ("fn f(mut x int) {}", "a parameter takes no mut"), ("fn f(own x []int) {}", "takes no own. Write x and its type alone"),
            ("fn f(s &str) {}", "a str refers to its memory by itself. Leave the & out"), ("fn f() { let x := 5 }", "a declaration has = and no :="),
            ('println("a" "b")', "Put a comma between values"), ("fn f() { pass }", "There is no pass, and an empty body is { }"),
            ("raise 1", "there are no exceptions"), ("unless true {}", "there is no unless. Write if not (...) { ... }"),
            ("if true then { println(1) }", "there is no then. A body needs { }"), ("fn f(x int) int { return x }", "->"),
            ("fn f() -> int { return none }", "none needs an optional type, and f returns int. Declare it with -> ?int, or give a value of int here"),
            ('fn f(n str) -> str { return f"no {n}" }', 'concat("no ", n) makes the text in new memory, which something has to free after the last use'),
            ('fn f(n str) { println(f"no {n}!") }', 'Pass the parts as values of their own, as in println("no ", n, "!")'),
            ('let s = f"plain"', "Leave the f out"), ('fn f(n int) {}\nf("12")', "expected int, found str. Write 12 without quotes"),
            ('fn f(b []byte) -> bool => b == "ab"', "Write text(b), which borrows the bytes"),
            ("const t = [1, 2, 3]\nfn f(xs []int) {}\nf(t[..])", "Write var copy = t in a line before this one, and slice copy here"),
            ("struct R { a int, b int }\nlet r = R { .. }\nprintln(r.zz)", "R has no field 'zz'. It has a, b"),
            ('own m Map[str, int] = Map.new()\nfn f(m *Map[str, int]) { m.at("a") += 1 }', 'requires a mutable place, and this is a pointer to one. Write *m.at("a") to change what it points to')):
            with self.subTest(code=code):
                self.check(code, message)

    def test_advice_about_new_memory_leaves_the_choice_open(self):
        """Neither own nor let is right without knowing who keeps the value, so the message names both."""
        choice = ". Put own before it if nothing needs it after this block, or let if something keeps it and has to free it later"
        keep = 'struct R { line str }\nfn f(words []str) -> R {\n    let line = words.join(" ")\n    return R { line, .. }\n}'
        self.assertTrue(self.check(keep, 'Write line = join(words, " ")')["message"].endswith(choice))
        found = self.check('fn find(n int) -> ?str => concat(n)\nfn f() {\n    if var x = find(1) {\n        println(x)\n    }\n}', "")
        self.assertIn("Write if own x = find(1) if this block has to free the value, or else if let x = find(1)", found["message"])
        self.assertNotIn("suggest", found)
        # Where every later use only reads it, own is right.
        found = self.check('fn f(words []str) {\n    let line = words.join(" ")\n    println(line)\n}', 'Write own line = join(words, " ")')
        self.assertEqual(found["suggest"]["edits"][0]["text"], 'own line = join(words, " ")')

    def test_a_variable_without_a_value_gets_one_that_compiles(self):
        own = "struct P { x int, l List[int] }\nenum F { A(x int), B(y int) }\nenum E { A(x int), B }\n"
        library = ["Json", "JsonDoc", "JsonEntry", "JsonWriter", "MapView[str, int]", "MapEntry[str, int]", "Date", "FileLines", "Arena", "Thread", "Mutex", "Atomic"]
        # A new type of the library belongs in the list above or among those with a value.
        types = {name for path in (ROOT / "std").glob("*.pylos") for name in re.findall(r"^(?:struct|enum) ([A-Z]\w*)", path.read_text(), re.M)}
        self.assertEqual(types - {ty.split("[")[0] for ty in library}, {"List", "Map", "Heap", "Builder"})
        cases = [(own, ty, True) for ty in ("int", "float", "bool", "str", "byte", "u8", "?int", "*int", "[]int", "[3]int", "[2]P", "[2]E", "P", "E", "?P", "List[int]", "Map[str, int]", "Heap[int]", "Builder")]
        cases += [(own, "F", False)] + [("", ty, False) for ty in library]
        for name in ("List", "Map", "Builder", "Heap", "Json", "Date"):
            cases += [(f"struct {name} {{ n int }}\n", name, True), (f"enum {name} {{ A, B }}\n", name, True)]
        for before, ty, known in cases:
            with self.subTest(before=before, ty=ty):
                found = self.check(f"{before}fn main() {{\n    var g {ty}\n    println(1)\n}}", "a variable needs a value")
                self.assertEqual("suggest" in found or "fix" in found, known, found)
                self.assertEqual("rite " in found["message"], known, found)
                if known:
                    text, = [edit["text"] for edit in (found.get("fix") or found["suggest"])["edits"]]
                    self.check(f"{before}fn main() {{\n    {text}\n    println(1)\n}}")
        # Where the block frees it, it stays a var. Where something can keep it, the reader has to choose.
        for after, wanted in (("g.push(1)\n    println(g)", "own g List[int] = List.new()"), ("g.push(1)\n    println(g)\n    g.free()", "var g List[int] = List.new()"), ("let k = g\n    println(k)", None), ("g = List.from([1])\n    println(g)\n    g.free()", None)):
            found = self.first(f"fn main() {{\n    var g List[int]\n    {after}\n}}")
            self.assertEqual("suggest" in found, wanted is not None)
            if wanted:
                self.assertEqual(found["suggest"]["edits"][0]["text"], wanted)
                self.check(f"fn main() {{\n    {wanted}\n    {after}\n}}")

    def test_a_syntax_error_hides_only_the_names_it_can_declare(self):
        self.source.write_text("fn bad() {\n    let = 1\n}\nfn good() {\n    println(lost)\n    println(True)\n}\ngood()\nbad()\n")
        report = json.loads(self.invoke("check", "--json", "main.pylos", status=1).stdout)["diagnostics"]
        self.assertEqual([(item["line"], item["code"]) for item in report], [(2, "syntax"), (5, "unknown-name"), (6, "unknown-name")])
        # The header of twice is gone, and with it what would declare the name.
        self.source.write_text("fn twice(a int -> int {\n    return a * 2\n}\nprintln(twice(2))\n")
        report = json.loads(self.invoke("check", "--json", "main.pylos", status=1).stdout)["diagnostics"]
        self.assertEqual([item["line"] for item in report], [1])

    def test_fmt_of_a_broken_program_is_stable(self):
        self.source.write_text("[]for ();+{e}")
        self.invoke("fmt", "main.pylos")
        self.invoke("fmt", "--check", "main.pylos")

    def test_advice_in_the_head_of_a_statement_ends_before_the_body(self):
        for code, text in (("let o ?int = 3\nif o ?? 2 > 1 { println(1) }", "(o else 2)"),
                           ("let o ?int = 3\nwhile o ?? 2 == 1 { println(1) }", "(o else 2)"),
                           ("let o ?int = 3\nfor i in 0..o ?? 2 { println(i) }", "(o else 2)"),
                           ("let c = true\nfor i in 0..c ? 1 : 2 { println(i) }", "(if c { 1 } else { 2 })"),
                           ("var xs = [1]\nfor x in &xs { println(x) }", "xs")):
            with self.subTest(code=code):
                self.source.write_text(code)
                item = json.loads(self.invoke("check", "--json", "main.pylos", status=1).stdout)["diagnostics"][0]
                self.assertTrue(item["suggest"]["edits"][0]["text"].endswith(text), item)
                self.source.write_text(self.edited(code, item["suggest"]))
                self.invoke("check", "main.pylos")

    def test_a_diagnostic_has_a_code_and_an_end(self):
        root = Path(__file__).resolve().parents[1]
        written = set(re.findall(r'return "([a-z-]+)"', (root / "compiler/families.pylos").read_text())) | {"tool"}
        text = (root / "docs/tooling.md").read_text()
        listed = re.findall(r"^\| `([a-z-]+)` \|", text[text.index("| `code` |"):text.index("### Warnings")], re.M)
        self.assertEqual(sorted(listed), sorted({"code"} | written))
        for code, family, end in (("let x = name", "unknown-name", (1, 13)), ("f(1", "unclosed", (1, 3)), ("let x = 1 +", "syntax", (1, 12)),
                                  ("let s = 1\nlet t str = s", "wrong-type", (2, 14)), ('let é = 1', "character", (1, 6)),
                                  ("match 1 { 1 => {} }", "match", (1, 6)), ("fn f(a int) {}\nf(1, 2)", "argument-count", (2, 2)),
                                  ("let n byte = 256", "out-of-range", (1, 17)), ('let x = "ab" * 2', "wrong-operator", (1, 13)),
                                  ("fn f() -> int {}", "return", (1, 3)), ('import "nothing"', "import", (1, 7))):
            with self.subTest(code=code):
                found = self.check(code, "")
                self.assertEqual((found["code"], found["end_line"], found["end_column"]), (family, *end))
        report = json.loads(self.invoke("check", "--json", "missing.pylos", status=1).stdout)
        found, = report["diagnostics"]
        self.assertEqual((found["code"], found["line"], found["end_line"], found["end_column"]), ("tool", None, None, None))

    def test_formatting_to_one_spelling_keeps_the_program(self):
        source = """struct P { x: int; y: ?str; }
enum S { Text(text: str, more: int), None_ }
const LIMIT: int = 3;
fn f(a: int, b: *P, c: [2]int) -> bool { return !(a > 1) && b.x == 1 || c[0] == 9; }
fn main() {
    let a: int = 1; // note
    n := 3;;
    p := P { x: 1, y: "z" };
    if ((n == 3)) { println("a && b; x := 1"); }
    else if (n) == 1 && (n == 2) { n = 2; }
    while (!(n > 9)) { n += 1; }
    for i in ([1, 2]) { print(i); print(!true); }
    match (n) {
        10 => { println(f(a, &p, [1, 2])); }
        2 => k := 2;
        _ => {};
    }
    return;
}
"""
        self.script(source, b"a && b; x := 1\n1false2falsetrue\n")
        written = self.invoke("fmt", "-", data=source.encode()).stdout.decode()
        for sign in ("&&", "||", "!", ":=", ": int", ";", "(("):
            self.assertNotIn(sign, written.replace('"a && b; x := 1"', ""))
        self.script(written, b"a && b; x := 1\n1false2falsetrue\n")
        # A sign that starts a continued line, or follows a variable named by, is an operator too.
        source = "let a = true\nlet by = (a\n    && !a\n    || a)\nif (a\n    && by) { println(by && !a, by || a) }\n"
        self.script(source, b"falsetrue\n")
        written = self.invoke("fmt", "-", data=source.encode()).stdout
        self.assertEqual(written, b"""let a = true
let by = (a
    and not a
    or a)
if (a
    and by) {
    println(by and not a, by or a)
}
""")
        self.script(written.decode(), b"falsetrue\n")
        # A function without a name keeps the signs that the message about it is for.
        closure = b'let t = spawn (|| f("x"))\n'
        self.assertEqual(self.invoke("fmt", "-", data=closure).stdout, closure)
        # Formatting twice is formatting once, also where the program is wrong.
        for source in (written, b"a :: int\n", b"let b :: int = 3\n", b"x ::= 4\n", b"let c: : int = 3\n", b"const d ::int = 3\n",
                       b"fn f(a :: int, b:::int, c : :int) {}\n", b"struct P { x :: int; y::int }\n", b"let x = &&y || && z\n", b"&& a\n|| b\n"):
            with self.subTest(source=source):
                once = self.invoke("fmt", "-", data=source).stdout
                self.assertEqual(self.invoke("fmt", "-", data=once).stdout, once)

    def test_formatted_sources_stay_as_they_are(self):
        root = Path(__file__).resolve().parents[1]
        files = [path for folder in ("bench", "bootstrap", "compiler", "examples", "std", "tests")
                 for path in sorted((root / folder).rglob("*.pylos"))]
        self.assertGreater(len(files), 40)
        self.invoke("fmt", "--check", *files)

    def test_a_statement_in_a_one_line_block_keeps_its_line(self):
        self.assertEqual(self.check("let n = 1\nif n == 1 { println(m) }", "unknown name 'm'")["line"], 2)
        for call, reason in (('panic("no")', "panic: no"), ("println(xs[1])", "out of bounds"), ("println(ys[0])", "use of freed memory")):
            self.source.write_text(f"let xs = alloc(int, 1)\nlet ys = xs[..]\nif len(xs) == 1 {{ free(xs) }}\nif len(xs) == 1 {{ {call} }}\nprintln(2)\n")
            error = self.invoke("main.pylos", status=1).stderr.decode()
            self.assertTrue(error.startswith("main.pylos:4: "), error)
            self.assertIn(reason, error)

    def test_flags_and_formatting(self):
        for cmd in ("run", "check", "build", "test", "fmt", "emit-c", "guide", "doc"):
            self.assertEqual(self.invoke(cmd, "--help").stdout, self.invoke("help", cmd).stdout)
        for flags in ("run --debug --release", "build -o a -o b", "check --release", "fmt --unknown"):
            self.invoke(*flags.split(), "main.pylos", status=1)
        src = b'fn f(x int)->int{return x+1}\n'
        expected = b'fn f(x int) -> int { return x + 1 }\n'
        self.assertEqual(self.invoke("fmt", "-", data=src).stdout, expected)
        self.source.write_bytes(src)
        error = ("would reformat main.pylos, first at line 1\n- fn f(x int)->int{return x+1}\n"
                 "+ fn f(x int) -> int { return x + 1 }\nRun pylos fmt main.pylos\n")
        self.assertEqual(self.invoke("fmt", "--check", "main.pylos", status=1).stderr.decode(), error)
        self.assertEqual(self.invoke("fmt", "main.pylos", "--check", status=1).stderr.decode(), error)
        for code, line, change in (
            ("let a = 1\nlet b = [1,2]\n", "2", "- let b = [1,2]\n+ let b = [1, 2]"),
            ("let a = 1 \n", "1, which has spaces, tabs or \\r at its end", "- let a = 1 \n+ let a = 1"),
            ("let a = 1", "1, which has no line break at its end", "- let a = 1\n+ let a = 1"),
            ("let a = 1\n\n\nlet b = 2\n", "3, an empty line to remove", "- \n+ let b = 2"),
            ("let a = 1\n\n", "2, an empty line to remove", "- \n+ "),
            # What a terminal would not show, or would obey.
            ("\tlet x = 1\n", "1, with \\t for a tab and \\x for another character that does not show", "- \\tlet x = 1\n+ let x = 1"),
            ('let a="\x1b[31m"\n', "1, with \\t for a tab and \\x for another character that does not show",
             '- let a="\\x1b[31m"\n+ let a = "\\x1b[31m"'),
            # Of a long line, the part around the change.
            (f'let a = "{"é" * 1000}"+1\n', "1", f'- ...{"é" * 40}"+1\n+ ...{"é" * 40}" + 1'),
            (f'let a="{"é" * 1000}"\n', "1", f'- let a="{"é" * 97}...\n+ let a = "{"é" * 96}...'),
        ):
            with self.subTest(code=code):
                error = self.invoke("fmt", "--check", "-", data=code.encode(), status=1).stderr.decode()
                self.assertEqual(error, f"would reformat -, first at line {line}\n{change}\n")
        (self.root / "it's a.pylos").write_bytes(src)
        error = self.invoke("fmt", "--check", "it's a.pylos", status=1).stderr.decode()
        self.assertTrue(error.endswith("\nRun pylos fmt 'it'\\''s a.pylos'\n"), error)
        # A file that cannot be formatted does not keep the others from it.
        for name in ("a", "z"):
            (self.root / f"{name}.pylos").write_bytes(src)
        self.source.write_text("println(\n")
        broken = ("a.pylos", "main.pylos", "missing.pylos", "z.pylos")
        error = self.invoke("fmt", "--check", *broken, status=1).stderr.decode()
        for part in ("would reformat a.pylos", "main.pylos:", "missing.pylos: No such file", "would reformat z.pylos"):
            self.assertIn(part, error)
        self.invoke("fmt", *broken, status=1)
        self.assertEqual({(self.root / f"{name}.pylos").read_bytes() for name in ("a", "z")}, {expected})
        self.source.write_bytes(src)
        self.assertEqual(self.source.read_bytes(), src)
        self.invoke("fmt", "main.pylos")
        self.invoke("fmt", "--check", "main.pylos")
        self.assertEqual(self.source.read_bytes(), expected)

        types = b"fn f(m Map[str,[]int],p Pair[[2]int,?List[*T]]){}\nlet a=P{x:y[1],z:b[c*d]}\nlet n=f()else -1"
        expected = b"fn f(m Map[str, []int], p Pair[[2]int, ?List[*T]]) {}\nlet a = P { x: y[1], z: b[c * d] }\nlet n = f() else -1\n"
        self.assertEqual(self.invoke("fmt", "-", data=types).stdout, expected)
        self.assertEqual(self.invoke("fmt", "-", data=expected).stdout, expected)

    def test_long_constant_chain_and_shared_edges(self):
        rows = ["const result = c500 + c250 + c250"]
        rows += [f"const c{i} = c{i-1} + 1" for i in range(500, 0, -1)]
        self.script("\n".join(rows + ["const c0 = 0", "println(result)"]), b"1000\n")

    def test_snapshots_cleanup_and_lazy_evaluation(self):
        self.script('''fn next(p *int) -> int { *p += 1; return *p }
var n = 3
println(n, "-", next(&n), "-", n)
enum Mode { High, Low }
struct Config { High int }
fn edit(b []byte) -> int { b[0] = 'B'; return 0 }
var bytes [1]byte = ['A']
let s = text(bytes[..])
let Mode = Config { High: 42 }
println(Mode.High, " ", s[0] as int, " ", edit(bytes[..]), " ", s[0] as int)
var x = 4
let y = x
var z = y + 1
z += 10
x += 1
assert(y == 4 and x == 5 and z == 15)''', b"3-4-4\n42 65 0 66\n")
        self.script('''fn change(p *int) { *p = 99 }
fn read(p *int) -> int { defer change(p); return *p }
fn loop_test(exit bool) {
    defer print(match exit { true => "R", false => "F" })
    for i in 0..4 {
        defer print(i)
        if i == 0 { continue }
        if i == 1 and exit { return }
        if i == 2 { break }
        defer print("x")
    }
}
var x = 7
println(read(&x), "/", x)
loop_test(true)
loop_test(false)''', b"7/99\n01R0x12F")
        self.script('''fn positive(n int) -> int {
    if n > 0 { return n }
    panic("expected a positive number")
}
println(positive(3))''', b"3\n")

    def test_runtime_failures_identify_the_original_line(self):
        cases = [
            ("negative", "println(a[-1])", "index -1 is out of bounds for length 2"),
            ("high", "println(a[2])", "index 2 is out of bounds for length 2"),
            ("slice", 'println("hi"[2..1])', "slice 2..1 ends before it starts"),
            ("end", 'println("hi"[1..4])', "slice 1..4 is out of bounds for length 2"),
            ("argument", "println(arg(3))", "argument 3 is out of bounds for length 1"),
            ("pointer", "println(*p)", "null"),
            ("shift", "println(1 << 64)", "shift"),
            ("below", "println((b << 2 - a[1] - a[1]) as int)", "shift"),
            ("narrow", "b <<= 1 as uint + 7", "shift"),
            ("zero", "println(42 / 0)", "zero"),
            ("overflow", "println(-9223372036854775808 / -1)", "overflow"),
            ("step", "for i in 0..10 by 0 { println(i) }", "zero range step"),
            ("cast", "println(1e200 as int)", "float outside integer range"),
            ("places", "println(concat(fixed(1.0, 101)))", "decimal places"),
            ("fixed", "println(fixed(1.0, -1))", "decimal places"),
            ("width", "println(pad(1, 1000001))", "width outside"),
            ("popped", "println(xs[1])", "index 1 is out of bounds for length 1"),
            ("popping", "println(xs[(xs.pop() else 0) - 1])", "index"),
            ("list", "xs[-1] = 2", "index"),
            ("part", "println(len(xs[..2]))", "slice"),
            ("missing", "println(len(gone))", "null"),
            ("alloc", "println(len(alloc(int, argc() - 9)))", "invalid allocation size"),
        ]
        lines = ['import "std/list"', "let op = arg(0)", "let a = [1,2]", "let p *int = null",
                 "let gone *List[int] = null", "var xs List[int] = List.new()", "xs.push(1); xs.push(2); let _ = xs.pop()", "var b u8 = 1"]
        lines += [f'if op == "{op}" {{ {code} }}' for op, code, _ in cases]
        self.source.write_text("\n".join(lines))
        self.invoke("build", "main.pylos")
        for line, (op, _, msg) in enumerate(cases, len(lines) - len(cases) + 1):
            err = self.invoke(op, exe=self.root / "build/main", status=1).stderr.decode()
            self.assertIn(f"main.pylos:{line}:", err)
            self.assertIn(msg, err)

    def test_signed_overflow_stops_unless_optimized(self):
        cases = [
            ("i8", "byte", "a += b", 127, "+", 1, -128),
            ("i16", "u16", "a = a - b", -32768, "-", 1, 32767),
            ("i32", "u32", "a *= b", 65536, "*", 65536, 0),
            ("int", "uint", "a = -b", 0, "-", -2**63, -2**63),
        ]
        lines, messages = [], []
        for ty, wide, code, a, op, b, _ in cases:
            repair = f"(a as {wide} {op} b as {wide}) as {ty}"
            messages.append(f"{a} {op} {b} overflows {ty}. If it should wrap, as in a hash, compute in {wide}: {repair}")
            lines.append(f'if arg(0) == "{ty}" {{ var a {ty} = {a}; let b {ty} = {b}; print({repair}, " "); {code}; print(a) }}')
            self.check(f"const a {ty} = {a}\nconst b {ty} = {b}\nprintln(a {op} b)", messages[-1])
        self.source.write_text("\n".join(lines))
        for *flags, stops in (("--debug", 1), ("--debug", "--sanitize", 1), ("--release", 0), ("--release", "--sanitize", 0)):
            self.invoke("build", *flags, "main.pylos", "-o", "app")
            for line, ((ty, *_, wrapped), message) in enumerate(zip(cases, messages), 1):
                result = self.invoke(ty, exe=self.root / "app", status=stops)
                self.assertEqual(result.stdout.decode(), f"{wrapped} " if stops else f"{wrapped} {wrapped}")
                self.assertEqual(result.stderr.decode(), f"main.pylos:{line}: runtime error: {message}\n" if stops else "")
        self.check("const a uint = 18446744073709551615\nconst b = (a + 1) as int - 9223372036854775807 - 1\nprintln(b, 1 << 63)")

    def test_an_overflow_in_the_library_does_not_say_to_change_it(self):
        for call, reason in (("sum([127 as i8, 1])", "127 + 1 overflows i8, in sum (<std/math>:"),
                             ("(-9223372036854775807 - 1).abs()", "0 - -9223372036854775808 overflows int, in int.abs (<std/math>:")):
            with self.subTest(call=call):
                self.source.write_text(f'import "std/math"\nprintln({call})')
                error = self.invoke("main.pylos", status=1).stderr.decode()
                self.assertTrue(error.startswith(f"main.pylos:2: runtime error: {reason}"), error)

    def test_unused_functions_are_not_compiled(self):
        self.source.write_text('fn idle() { println("from idle") }\nfn busy() { println("from busy") }\nbusy()')
        for mode in ("--debug", "--release"):
            self.invoke("build", mode, "main.pylos", "-o", "app")
            code = (self.root / "app").read_bytes()
            self.assertEqual(self.invoke(exe=self.root / "app").stdout, b"from busy\n")
            if mode == "--debug":
                # An optimizer may write a short text into the instructions in pieces.
                self.assertIn(b"from busy", code)
            self.assertNotIn(b"from idle", code)

    def test_constants_in_every_form(self):
        (self.root / "lib.pylos").write_text("enum Tone { Low, High }\nconst shared = 12\nconst tone = Tone.High\nconst scale = -2.5")
        self.script('''import "lib"
const late = early + 1
const early = shared * 3
const low = -9223372036854775808
const top uint = 18446744073709551615
const small i8 = -128
const wide u8 = 255
const inverse = ~wide
const minus = -1.5
const plus = +scale
const zero = -0.0
const tenth f32 = -0.1
const half = minus / 3.0
const cut = 3.99 as int
const yes = true
const no = not yes
const same = tone
const maybe ?int = 5
const perhaps ?float = -1.5
const sure ?bool = true
const heard ?Tone = Tone.Low
const list = [early, late, cut]
println(late, " ", early, " ", low, " ", low / shared, " ", top, " ", top % 1000, " ", small, " ", wide as int, " ", inverse as int)
println(minus, " ", plus, " ", 1.0 / zero, " ", tenth, " ", half, " ", cut, " ", yes, " ", no)
println(same, " ", tone, " ", maybe else 0, " ", perhaps else 0.0, " ", sure else false, " ", heard else Tone.High, " ", list[2])''',
                    b"""37 36 -9223372036854775808 -768614336404564650 18446744073709551615 615 -128 255 0
-1.5 -2.5 -inf -0.1 -0.5 3 true false
High High 5 -1.5 true Low 3
""")
        self.source.write_text('const none_of_it = 0\nconst bad = 7 / none_of_it\nconst fine = 2\nprintln("not reached", fine)')
        for mode in ("--debug", "--release"):
            result = self.invoke("run", mode, "main.pylos", status=1)
            self.assertEqual((result.stdout, result.stderr), (b"", b"main.pylos:2: runtime error: division by zero\n"))
        self.source.write_text("const modulus = 1000000007\nprintln(modulus)")
        self.assertIn(b"static const int64_t pyc_modulus = 1000000007;", self.invoke("emit-c", "main.pylos").stdout)

    def test_indexes_checked_before_a_loop_stop_at_the_same_pass(self):
        # An optimized loop that only stores values tests its indexes before it starts. An if keeps
        # each check inside, so the second copy of every loop shows what has to happen.
        loops = ["xs[i + k] += 1", "xs[2 * k + i - k] += ys[i - k]", "sum += s[i + k] as int + xs[k + 1 + i - 1]",
                 "let y = ys[i + k]\n        xs[i] = y"]
        code = ['import "std/text"']
        for number, body in enumerate(loops):
            for name, guard in (("f", ""), ("g", "\n        if sum == -1 { break }")):
                code.append(f"fn {name}{number}(xs []int, ys []int, s str, low int, high int, k int) -> int {{\n    var sum = 0\n"
                            f"    for i in low..high {{\n        {body}{guard}\n    }}\n    return sum\n}}")
        code.append('fn number(i int) -> int => arg(i).to_int() else 0\nlet xs = alloc(int, 20)\nlet ys = alloc(int, 18)\n'
                    'ys[3] = 7\nvar sum = 0\nlet s = "abcdefghijklmnopqrst"')
        code += [f'if arg(0) == "{name}{n}" {{ sum = {name}{n}(xs, ys, s, number(1), number(2), number(3)) }}'
                 for n in range(len(loops)) for name in "fg"]
        code.append('for x in xs { print(x, " ") }\nprintln(sum)')
        self.source.write_text("\n".join(code))
        self.assertEqual(self.invoke("emit-c", "main.pylos").stdout.count(b"if (py_fits("), len(loops))
        self.invoke("build", "main.pylos", "-o", "app")
        least, most = -2**63, 2**63 - 1
        stops = 0
        for number in range(len(loops)):
            for bounds in itertools.product((least, -1, 0, 3, 19, most), (least, 0, 1, 20, 21, most), (least, -3, 0, 2, most)):
                with self.subTest(loop=number, bounds=bounds):
                    before, inside = [self.invoke(f"{name}{number}", *map(str, bounds), exe=self.root / "app", status={0: "", 1: ""}) for name in "fg"]
                    self.assertEqual((before.returncode, before.stdout), (inside.returncode, inside.stdout))
                    self.assertEqual(before.stderr.partition(b" ")[2], inside.stderr.partition(b" ")[2])
                    stops += before.returncode
        self.assertGreater(stops, 100)

    def test_loops_that_keep_their_checks(self):
        cases = [
            ("for i in 0..9 { if i == 4 { break }\n sum += xs[i] }", None),
            ("for i in 0..9 { if i >= 4 { continue }\n sum += xs[i] }", None),
            ("for i in 0..9 { sum += xs[i]\n if i == 3 { break } }", None),
            ("for i in 0..9 { sum += xs[i]\n if i == 4 { break } }", "index 4 is out of bounds for length 4"),
            ("for i in 0..9 { sum += 6 / (2 - i)\n sum += xs[i] }", "division by zero"),
            ("for i in 0..9 { let j = xs[i]\n sum += j / (j - 40) }", "division by zero"),
            ("for i in 0..4 { if true { let i = i + 4\n sum += xs[i - 4] } }", None),
            ("for i in 0..4 { let k = i + 1\n sum += xs[i + k] }", "index 5 is out of bounds for length 4"),
            ("for i in 0..4 { let xs = xs[..2]\n sum += xs[i] }", "index 2 is out of bounds for length 2"),
            ("var ys = xs[..]\nfor i in 0..4 { ys = ys[..3]\n sum += ys[i] }", "index 3 is out of bounds for length 3"),
            ("var ys = xs[..]\nfor i in 0..len(ys) { ys = ys[..4 - i]\n sum += ys[0] }", None),
            ("var k = 0\nfor i in 0..4 { sum += xs[i + k]\n k += 1 }", "index 4 is out of bounds for length 4"),
            ("for i in 0..2 { for j in 0..3 { sum += xs[i * 2 + j] } }", "index 4 is out of bounds for length 4"),
            ("for i in 0..2 { for i in 0..4 { sum += xs[i] } }", None),
            ("for i in 0..5 { let q = xs[i]\n for j in 0..2 { sum += xs[j] + q } }", "index 4 is out of bounds for length 4"),
            ("for i in 0..9 { let n = first(i) else break\n sum += xs[i] + n }", None),
            ("for i in 0..5 { sum += match i { 4 => 0, _ => xs[i] } }", None),
            ("for i in 0..5 { let ok = i < 4 and xs[i] > 0\n sum += ok as int }", None),
            ("for i in 4..0 { sum += xs[i] }\nfor i in 9..9 { sum += xs[i] }", None),
            ("for i in 0..=3 { sum += xs[i] }", None),
            ("for i in 0..=4 { sum += xs[i] }", "index 4 is out of bounds for length 4"),
        ]
        code = ['import "std/text"\nfn first(i int) -> ?int {\n    if i < 4 { return i }\n    return none\n}',
                "let xs = alloc(int, 4)\nfor i in 0..4 { xs[i] = 10 * (i + 1) }\nlet which = arg(0).to_int() else 0\nvar sum = 0"]
        code += [f"if which == {n} {{\n{body}\n}}" for n, (body, _) in enumerate(cases)]
        self.source.write_text("\n".join(code) + '\nprintln("sum ", sum)')
        for mode in ("--debug", "--release"):
            self.invoke("build", mode, "main.pylos", "-o", mode[2:])
        for number, (body, error) in enumerate(cases):
            with self.subTest(body=body):
                slow, fast = [self.invoke(str(number), exe=self.root / name, status=int(error is not None)) for name in ("debug", "release")]
                self.assertEqual(slow.stdout, fast.stdout)
                self.assertEqual(slow.stderr.splitlines()[:1], fast.stderr.splitlines()[:1])
                self.assertIn((error or "").encode(), fast.stderr)

    def test_stepped_ranges_and_live_slice_bounds(self):
        self.script('''var step = 3
for i in -4..6 by step {
    step = 1
    if i == -1 { continue }
    print(i, " ")
}
for i in 6..=0 by -2 { print(i, " ") }
for i in 0..=6 by -2 { panic("wrong direction") }
for i in 0..0 by 5 { panic("empty") }
for i in -1..=-1 by -1 { print(i, " ") }
for i in 9223372036854775807..=-9223372036854775808 by -9223372036854775808 {
    print(i, " ")
}
let a byte = 249
for i in a..=255 by 3 { print(i as int, " ") }
println()
fn show(from byte, to byte, by int) {
    for i in from..to by by { print(i as int, " ") }
    print("|")
    for i in from..=to by by { print(i as int, " ") }
    println()
}
show(255, 0, -100)
show(0, 255, 100)
show(255, 0, -255)
show(0, 255, 255)
show(3, 0, -1)
show(0, 0, -1)
show(0, 255, -1)
show(255, 0, -9223372036854775808)
for c in 'e'..='a' by -2 { print(char(c)) }
let top uint = 18446744073709551615
let back i8 = -128
for i in top..top - 256 by back { print(" ", top - i) }
let odd u16 = 40000
for i in 65535 as u16..=0 by 0 - odd as int { print(" ", i) }
let wide uint = 3
for i in 0..7 by wide { print(" ", [i][0] - 1) }''', b"""-4 2 5 6 4 2 0 -1 9223372036854775807 -1 249 252 255 
255 155 55 |255 155 55 
0 100 200 |0 100 200 
255 |255 0 
0 |0 255 
3 2 1 |3 2 1 0 
|0 
|
255 |255 
eca 0 128 65535 25535 -1 2 5""")
        self.check("for i in 0..5 by 1.5 {}", "a range step must be an integer, found float")
        self.source.write_text('''var a = [1, 2, 3, 4]
var xs = a[..]
let mode = arg(0)
for i in 0..4 by 2 {
    if i == 2 and mode == "shrink" { xs = a[..1] }
    if mode == "offset" { print(xs[i + 2]) }
    print(xs[i])
}
for j in 3..-1 by -1 { print(xs[j]) }
if mode == "low" { for i in 1..-3 by -2 { print(xs[i]) } }
for i in 1..100 by 101 { print(xs[i]) }''')
        self.invoke("build", "main.pylos")
        exe = self.root / "build/main"
        self.assertEqual(self.invoke("ok", exe=exe).stdout, b"1343212")
        for arg in ("shrink", "offset", "low"):
            self.assertRegex(self.invoke(arg, status=1, exe=exe).stderr, rb"index -?\d is out of bounds for length \d")

    def test_debug_errors_name_the_callers(self):
        self.source.write_text("""import "std/list"
fn drop(xs *List[int], at int) {
    xs.remove(at)
}
fn even(n int) -> int => odd(n + 1) + 1
fn odd(n int) -> int => even(n + 1) + 1
fn late(p *int) { println(p[0]) }
fn first(xs []int) -> int {
    defer drop(null, 1)
    return xs[
        9]
}
fn main() {
    var xs List[int] = List.new()
    xs.push(4)
    if arg(0) == "library" {
        drop(&xs, 9)
    } else if arg(0) == "round" {
        println(even(1))
    } else if arg(0) == "thread" {
        join(spawn late(4096 as *int))
    } else if arg(0) == "twice" {
        var p = data(xs[..])
        free(p)
        free(p)
    } else {
        println(first(xs.view()))
    }
}
""")
        library = (ROOT / "std/list.pylos").read_text().splitlines()
        inside = next(i for i, text in enumerate(library, 1) if text.startswith("fn List.remove")) + 1
        cases = [
            ("library", 1, f"main.pylos:3: runtime error: assertion failed: at < len(xs) (9 < 1), in List.remove (<std/list>:{inside})\n"
                           "  called from main.pylos:17 in main\n"),
            ("index", 1, "main.pylos:10: runtime error: index 9 is out of bounds for length 1\n  called from main.pylos:27 in main\n"),
            ("twice", 1, "main.pylos:25: runtime error: second free of the same memory\n"
                         "  64 bytes allocated at main.pylos:15 by List.push, freed at main.pylos:24\n"),
            ("thread", -signal.SIGSEGV, "main.pylos:7: runtime error: invalid memory access at 0x1000. Run it with --sanitize to find the cause\n"),
        ]
        for name, status, expected in cases:
            with self.subTest(name=name):
                self.assertEqual(self.invoke("main.pylos", name, status=status).stderr.decode(), expected)
        err = self.invoke("-c", 'ulimit -s 8192 && exec "$0" "$@"', PYLOS, "main.pylos", "round", exe="/bin/sh", status=1).stderr.decode()
        self.assertRegex(err, r"^main.pylos:[56]: runtime error: stack overflow\. .*\n  called from main.pylos:[56] in \w+(, main.pylos:[56] in \w+)?, main.pylos:19 in main\n$")
        # An optimized program has no table of lines.
        err = self.invoke("run", "--release", "main.pylos", "library", status=1).stderr.decode()
        self.assertEqual(err, f"<std/list>:{inside}: runtime error: assertion failed: at < len(xs) (9 < 1)\n")
        self.assertNotIn(b"PY_LINE", self.invoke("emit-c", "main.pylos").stdout)

    def test_positions_in_an_interrupted_context_match_the_headers(self):
        trace = (ROOT / "runtime/trace.h").read_text()
        darwin, arm = sys.platform == "darwin", os.uname().machine in ("arm64", "aarch64")
        index = trace.index("#if defined(__APPLE__) && defined(__aarch64__)") if darwin else trace.index("#elif defined(__linux__) && defined(__aarch64__)")
        places = [dict(re.findall(r"PY_(\w+) = (\d+)", row)) for row in re.findall(r"enum \{ (.*) \};", trace[index:])]
        place = places[0 if arm else 1]
        if darwin:
            base, prefix = "struct __darwin_mcontext64", "__ss.__"
            names = {"FRAME": "fp" if arm else "rbp", "STACK": "sp" if arm else "rsp", "PC": "pc" if arm else "rip"}
            code = f"_Static_assert(offsetof(ucontext_t, uc_mcontext) == {place['MACHINE']} * 8, \"machine\");\n"
        else:
            base, prefix = "ucontext_t", "uc_mcontext."
            names = {"FRAME": "regs[29]" if arm else "gregs[REG_RBP]", "STACK": "sp" if arm else "gregs[REG_RSP]", "PC": "pc" if arm else "gregs[REG_RIP]"}
            code = ""
        for name, field in names.items():
            code += f'_Static_assert(offsetof({base}, {prefix}{field}) == {place[name]} * 8, "{name}");\n'
        head = "#define _GNU_SOURCE\n#define _XOPEN_SOURCE 700\n#define _DARWIN_C_SOURCE\n#include <signal.h>\n#include <stddef.h>\n#include <ucontext.h>\n"
        cc = ["xcrun", "--sdk", "macosx", "cc"] if darwin else ["cc"]
        result = subprocess.run([*cc, "-std=gnu11", "-fsyntax-only", "-x", "c", "-"], input=(head + code).encode(), capture_output=True)
        self.assertEqual((result.returncode, result.stderr), (0, b""))

    def test_flushed_output_leaves_a_running_program(self):
        self.source.write_text('import "std/io"\nprintln("ready")\nassert(io_flush())\nfree(stdin())\n')
        run = subprocess.Popen([PYLOS, self.source], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        with run:
            ready = select.select([run.stdout], [], [], 30)[0]
            line = run.stdout.readline() if ready else b""
            run.stdin.close()
        self.assertEqual((line, run.returncode), (b"ready\n", 0))

    def test_bytes_roundtrip_across_buffer_boundaries(self):
        payload = b"\xcf\x80\x00" + bytes(range(256)) * 256
        self.source.write_text('''import "std/io"
let bytes = stdin()
defer free(bytes)
assert(io_write("payload.bin", bytes))
let payload = io_read("payload.bin") else { panic("cannot read") }
defer free(payload)
assert(payload == bytes)
print(payload)''')
        self.assertEqual(self.invoke("main.pylos", data=payload).stdout, payload)
        self.assertEqual((self.root / "payload.bin").read_bytes(), payload)

    def test_files_and_folders(self):
        self.source.write_text("""import "std/io"

// The program's own names, and its own use of the same C functions, do not clash.
extern fn rename(from *byte, to *byte) -> int
fn exists(path str) -> str => path

fn show(path str) {
    let names = io_list(path) else {
        println(path, ": none")
        return
    }
    defer free(names)
    print(path, ":")
    for name in names {
        print(" ", name)
    }
    println()
}

fn main() {
    println(io_make_dir("d"), io_make_dir("d"), io_make_dir("d/"), io_make_dir("main.pylos"), io_make_dir("x/y"))
    show("d")
    for name in ["b", "a", "é", "Z", ".hidden", "two\\nlines"] {
        let path = concat("d/", name)
        defer free(path)
        assert(io_append(path, "1") and io_append(path, name) and io_exists(path))
        let s = io_read(path) else panic("missing")
        defer free(s)
        assert(s[..1] == "1" and s[1..] == name)
    }
    show("d")
    // A full folder is neither removed nor replaced, and a file cannot replace a folder.
    println(io_remove("d"), io_rename("d/a", "d"), io_make_dir("e"), io_rename("e", "d"), io_rename("d/a", "e"))
    println(io_rename("d/a", "d/b"), io_exists("d/a"), io_rename("d/a", "d/c"), io_remove("d/a"))
    let b = io_read("d/b") else panic("missing")
    defer free(b)
    println(b, " ", io_remove("d/b"), io_remove("e"), io_exists("e"))
    println(io_exists("lost"), io_remove("lost"), io_exists("lost"))
    show("main.pylos")
    println(exists("mine"))
    let rest = io_list("d") else panic("missing")
    defer free(rest)
    for name in rest {
        let path = concat("d/", name)
        defer free(path)
        assert(io_remove(path))
    }
    println(len(rest), io_remove("d"))
}
""")
        expected = """truetruetruefalsefalse
d:
d: .hidden Z a b two
lines é
falsefalsetruefalsefalse
truefalsefalsefalse
1a truetruefalse
falsetruefalse
main.pylos: none
mine
4true
"""
        for mode in (["run", "--leaks"], ["run", "--release"]):
            with self.subTest(mode=mode):
                (self.root / "lost").symlink_to("nowhere")
                self.assertEqual(self.invoke(*mode, "main.pylos").stdout.decode(), expected)

    @unittest.skipIf(os.geteuid() == 0, "root may write anywhere")
    def test_file_calls_report_missing_permission(self):
        folder = self.root / "locked"
        folder.mkdir()
        (folder / "f").write_text("kept")
        (folder / "f").chmod(0o400)
        self.addCleanup(folder.chmod, 0o700)
        self.source.write_text("""import "std/io"
println(io_append("locked/f", "x"), io_append("locked/g", "x"), io_make_dir("locked/d"), io_remove("locked/f"))
println(io_rename("locked/f", "f"), io_rename("main.pylos", "locked/f"), io_exists("locked/f"), io_list("locked") == none)
""")
        folder.chmod(0o500)
        self.assertEqual(self.invoke("main.pylos").stdout, b"falsefalsefalsefalse\nfalsefalsetruefalse\n")
        folder.chmod(0o000)
        self.assertEqual(self.invoke("main.pylos").stdout, b"falsefalsefalsefalse\nfalsefalsefalsetrue\n")

    def test_a_program_can_have_its_own_join(self):
        (self.root / "strings.pylos").write_text("""import "std/text"

fn join(items []str, separator str) -> str {
    var b = Builder.new()
    for i in 0..len(items) {
        if i > 0 {
            b.add(separator)
        }
        b.add(items[i])
    }
    return b.take()
}
""")
        # A file that does not import it still joins threads.
        (self.root / "work.pylos").write_text("""fn double(p *int) {
    *p *= 2
}

fn doubled(n int) -> int {
    var x = n
    let t = spawn double(&x)
    join(t)
    return x
}
""")
        self.script("""import "strings"
import "work"
let s = join(["a", "b", "c"], ", ")
defer free(s)
println(s, " ", len(join(["x"], "")), " ", doubled(4))
""", b"a, b, c 1 8\n")
        self.check('import "strings"\nvar xs = ["a"]\nlet s = xs.join("")', "Call the function as join(xs[..], \"\")")
        self.check("const join = 3", "'join' is a built-in name")

    def test_die_writes_to_stderr_and_ends_the_program(self):
        self.source.write_text("""import "std/text"

fn port(s str) -> int {
    let n = s.to_int() else die("not a port: ", s, " ", 1.5, true)
    if n > 0 {
        return n
    }
    die()
}

fn first(s str) -> ?int => match s {
    "one" => 1,
    _ => none
}

fn main() {
    defer println("deferred")
    println("held")
    var n = first(arg(0)) else die("no default")
    n += port(arg(1))
    if n == 2 { die("two") }
    match n {
        3 => n = arg(2).to_int() else die("not a number")
        _ => {}
    }
    println(n)
}
""")
        for args, out, error, status in (
                ("one x", "held\n", "not a port: x 1.5true\n", 1), ("one 0", "held\n", "\n", 1), ("x 1", "held\n", "no default\n", 1),
                ("one 1", "held\n", "two\n", 1), ("one 2 x", "held\n", "not a number\n", 1), ("one 2 7", "held\n7\ndeferred\n", "", 0)):
            for mode in ([], ["run", "--release"]):
                with self.subTest(args=args, mode=mode):
                    result = self.invoke(*mode, "main.pylos", *args.split(), status=status)
                    self.assertEqual((result.stdout.decode(), result.stderr.decode()), (out, error))
        self.source.write_text('test "dies" { die("bad ", 1) }\ntest "lives" {}')
        result = self.invoke("test", "main.pylos", status=1)
        out = (result.stdout + result.stderr).decode()
        self.assertIn("the test ended the program with status 1", out)
        self.assertIn("bad 1\n", out)
        self.assertIn("1 passed, 1 failed", out)
        text = 'import "std/text"\n'
        for call in ("die", "panic"):
            for code, rule in (('let x = "1".to_int()\nelse die("no")', "ends a let, var or assignment and stays on its line"),
                               ('if let x = "1".to_int() else die("no") {}', "a default in a header needs parentheses"),
                               ('for i in "1".to_int() else die("no") {}', "a default in a header needs parentheses"),
                               ('"1".to_int() else die("no")', "needs a use for the value, as in let x = value else die(...)"),
                               ("let x int = match 1 { 1 => die(\"a\"), _ => die(\"b\") }", "no arm of this match gives a value. Write it as a statement, which needs { } after an else"),
                               ("let x = match 1 { 1 => die(\"a\"), 2 => 1, _ => true }", "expected bool, found int"),
                               ('let x = die("no")', "expected a value, found void")):
                with self.subTest(code=code, call=call):
                    self.check(text + code.replace("die", call), rule.replace("die", call))
        self.check('die("no")\nprintln(1)', "unreachable statement")
        self.check('let x = 1 else die("no")', "Only optionals need unwrapping")
        self.check("die('a')", "Write char('a')")
        self.check('spawn die("no")', "spawn expects a named function")

    def test_a_call_that_ends_the_program_stands_for_any_value(self):
        source = """import "std/text"
enum K { A, B, C }
fn number(k K, s str) -> int => match k { K.A => 1, K.B => die("bad ", s), _ => panic("no") }
fn word(k K) -> str => match k { K.C => panic("word"), K.A => "a", _ => "b" }
fn maybe(n int) -> ?int => match n { 0 => none, 1 => die("one"), _ => n }
fn whole(s str) -> int => s.to_int() else panic("whole")
fn more(s str) -> int { return (s.to_int() else (die("more ", s))) + 1 }
fn last(s str) -> int { return s.to_int() else "9".to_int() else die("last") }
let step = arg(0)
own s = match step { "own" => die("own"), _ => concat("s", number(K.A, "")) }
println(s, word(K.B), maybe(2) else die("no"), whole("7"), more("8"), last("q"))
let x = "q".to_int() else (step.to_int() else die("z"))
for c in ("a,b".find(",") else panic("p"))..3 { print(c) }
if (maybe(x) else die("none ", s)) == 3 { println() }
match x {
    3 => println(word(K.C))
    4 => println(number(K.B, "four"))
    5 => println(number(K.C, ""))
    6 => println(maybe(1) else 0)
    7 => println(whole("x"))
    8 => println(more("y"))
    _ => println("end")
}
"""
        self.source.write_text(source)
        line = "s1b2799\n"
        for modes in (["run"], ["run", "--release"], ["run", "--sanitize"], ["run", "--leaks"]):
            for step, out, error in (("own", "", "own\n"), ("q", line, "z\n"), ("0", line + "12", "none s1\n"), ("4", line + "12", "bad four\n"),
                                     ("3", line + "12\n", "word"), ("5", line + "12", "no"), ("6", line + "12", "one\n"),
                                     ("7", line + "12", "whole"), ("8", line + "12", "more y\n"), ("9", line + "12end\n", None)):
                with self.subTest(modes=modes, step=step):
                    result = self.invoke(*modes, "main.pylos", step, status=int(error is not None))
                    self.assertEqual(result.stdout.decode(), out)
                    self.assertIn(error or "", result.stderr.decode())
        self.invoke("emit-c", "main.pylos", "-o", "main.c")
        for level in ("-O0", "-O2"):
            command = [*os.environ.get("CC", "cc").split(), "-std=gnu11", level, "-Werror=uninitialized", "-Werror=return-type", "-Wall", "-c", "main.c", "-o", "main.o"]
            result = subprocess.run(command, cwd=self.root, capture_output=True, text=True, check=True)
            self.assertNotIn("uninitialized", result.stderr)

    def test_a_failed_assert_shows_the_records_it_compared(self):
        self.source.write_text("""enum C { Red, Green }
struct In { f float, s str }
struct No {}
struct P[T] { a T, b In, c C, ok bool, n No }
fn make(a int, s str) -> P[int] => P { a, b: In { f: 1.5, s }, c: C.Green, ok: true, n: No {} }
let maybe ?In = none
let x = make(1, "q\\n")
if argc() == 0 { assert(x == make(2, "w")) }
if argc() == 1 { assert(maybe == x.b, "note ", 3) }
if argc() == 2 { assert(No {} != No {}) }
let s = concat("a", argc())
let y = make(2, s)
free(s)
assert(x == y)
""")
        # The first field decides, so the message leaves out the rest, whose string can be gone.
        shown, other = "P { a: 1, ... }", "P { a: 2, ... }"
        for count, report in ((0, f':8: runtime error: assertion failed: x == make(2, "w") ({shown} == {other})'),
                              (1, ':9: runtime error: assertion failed: note 3: maybe == x.b (none == In { f: 1.5, s: ... })'),
                              (2, ":10: runtime error: assertion failed: No {} != No {} (No {} != No {})"),
                              (3, f":14: runtime error: assertion failed: x == y ({shown} == {other})")):
            for mode in ([], ["run", "--sanitize"], ["run", "--release"]):
                with self.subTest(count=count, mode=mode):
                    self.assertIn(report + "\n", self.invoke(*mode, "main.pylos", *"abc"[:count], status=1).stderr.decode())

    def test_a_failed_assert_shows_an_optional_record_if_it_can(self):
        for fields, value, shown in (("y ?str", 'y: "a"', ' (P { x: 1, y: ... } == none)'), ("y ?str", "y: none", " (P { x: 1, y: none } == none)"),
                                     ("y []int", "y: []", " (P { x: 1, y: [] } == none)"),
                                     ("y List[int]", "y: List.new()", " (P { x: 1, y: [] } == none)"), ("y [1]int", "y: [2]", " (P { x: 1, y: [2] } == none)"),
                                     ("y ?thread", "y: none", "")):
            with self.subTest(fields=fields, value=value):
                self.source.write_text(f'import "std/list"\nstruct P {{ x int, {fields} }}\nlet o ?P = P {{ x: 1, {value} }}\nassert(o == none)\n')
                self.assertEqual(self.invoke("main.pylos", status=1).stderr.decode(), f"main.pylos:4: runtime error: assertion failed: o == none{shown}\n")
        self.source.write_text('struct P { y ?str }\nlet s = concat("a", 1)\nlet o ?P = P { y: s }\nfree(s)\nassert(o == none)\n')
        self.assertIn("assertion failed: o == none (P { y: ... } == none)", self.invoke("main.pylos", status=1).stderr.decode())

    def test_a_failed_assert_shows_the_collections_it_compared(self):
        self.source.write_text("""enum E { A(x int), B }
struct P { e E, at *int }
own a = List.from([1, 2])
var m Map[str, int] = Map.new()
own long = List.from([0; 50])
own other = List.from(long[..])
other[30] = 1
let part ?E = E.A(1)
var x = 1
match arg(0) {
    "0" => assert(a == [1], "n ", 3),
    "1" => assert([1, 2] != a),
    "2" => assert(part == none),
    "3" => assert(E.A(1) == E.B or a == [2]),
    "4" => assert(long == other),
    "5" => assert(E.A(1) == E.A(2)),
    "6" => assert(P { e: E.B, at: null } == P { e: E.B, at: &x }),
    _ => {
        m.set("k", 1)
        let old = m
        m.free()
        assert(m == Map.new())
        assert(old == old)
    }
}
""")
        zeros = ", ".join("0" * 5)
        for case, shown in enumerate((
            ":11: runtime error: assertion failed: n 3: a == [1] ([2 items] == [1])\n",
            ":12: runtime error: assertion failed: [1, 2] != a ([1, 2] != [1, 2])\n",
            ":13: runtime error: assertion failed: part == none (E.A(1) == none)\n",
            ":14: runtime error: assertion failed: E.A(1) == E.B or a == [2]\n",
            f":15: runtime error: assertion failed: long == other ([..., {zeros}, 0, ...] == [..., {zeros}, 1, ...]). They differ from item 30 on, and have 50 items\n",
            ":16: runtime error: assertion failed: E.A(1) == E.A(2) (E.A(1) == E.A(2))\n",
            ":17: runtime error: assertion failed: P { e: E.B, at: null } == P { e: E.B, at: &x } (P { e: E.B, at: ")):
            for mode in ([], ["--sanitize"], ["--release"]):
                with self.subTest(case=case, mode=mode):
                    self.assertIn(shown, self.invoke("run", *mode, "main.pylos", str(case), status=1).stderr.decode())
        self.assertIn(b":23: runtime error: use of freed memory", self.invoke("main.pylos", "7", status=1).stderr)

    def test_a_failed_assert_reads_nothing_that_its_condition_did_not(self):
        # Large blocks leave the program when it frees them, so a look at them would crash.
        pre = """struct Row { name str, cells []int, more ?str }
enum E { A(n int, xs []int), B(s str) }
fn words() -> str { return concat(pad("", 300000, 'a')) }
fn row(name str) -> Row => Row { name, cells: alloc(int, 100000), more: words() }
fn drop(r Row) { free(r.cells); free(r.more else "") }
fn bad(s str, n int) -> bool => n > 9
let p = row("p")
let q = row("q")
let s = words()
var m Map[str, Row] = Map.new()
var k Map[str, Row] = Map.new()
m.set("a", p)
k.set("a", q)
let maybe ?Row = p
var rows = [p]
let n = 1
drop(p); drop(q); free(s)
"""
        for condition, shown in (("p == q", '(Row { name: "p", ... } == Row { name: "q", ... })'),
                                 ("[p, p] == [q, q]", '([Row { name: "p", ... }, ...] == [Row { name: "q", ... }, ...])'),
                                 ("rows[..] == rows[..0]", "([1 item] == [])"), ("m == k", '({"a": Row { name: "p", ... }} == {"a": Row { name: "q", ... }})'),
                                 ("maybe == none", "(Row { name: ..., cells: [100000 items], more: ... } == none)"),
                                 ("maybe == q", '(Row { name: "p", ... } == Row { name: "q", ... })'),
                                 ("E.A(1, p.cells) == E.A(2, q.cells)", "(E.A(1, ...) == E.A(2, ...))"),
                                 ("E.A(1, p.cells) == E.B(s)", "(E.A(1, [100000 items]) == E.B(...))"),
                                 ("[1, 2, 3] == [1, 5, 3]", "([1, 2, ...] == [1, 5, ...])"), ("bad(s, n)", "(n = 1)")):
            for mode in ("--debug", "--checked", "--release"):
                with self.subTest(condition=condition, mode=mode):
                    self.source.write_text(f"{pre}assert({condition})\n")
                    result = self.invoke("run", mode, "main.pylos", status=1)
                    self.assertEqual(result.stderr.decode(), f"main.pylos:18: runtime error: assertion failed: {condition} {shown}\n")

    def test_the_depth_of_a_program_is_not_that_of_a_value(self):
        self.source.write_text("""struct Node { id int, kids []Node }
fn dive(depth int, a []Node, b []Node) -> int {
    if depth == 0 { return match a == b { true => 1, _ => 0 } }
    return dive(depth - 1, a, b) + 1
}
fn run(depth int, out *int) {
    own a = alloc(Node, 1)
    own b = alloc(Node, 1)
    if a == b { *out += 1 }
    *out += dive(depth, a, b)
}
fn chain(depth int, ends bool) -> []Node {
    let all = alloc(Node, depth)
    for i in 0..depth - 1 { all[i].kids = all[i + 1..i + 2] }
    if not ends { all[depth - 1].kids = all[..1] }
    return all[..1]
}
var n = 0
run(1000, &n)
join(spawn run(arg(0).to_int() else 0, &n))
println(n)
// Printing takes time in proportion to the depth, and still finds what is in itself.
own deep = concat(chain(arg(1).to_int() else 0, true))
own ring = concat(chain(1000, false))
var i = 0
for c in ring { i += match c { 'i' => 1, _ => 0 } }
println(len(deep), " ", i, " ", ring.contains("kids: ...") and not ring.contains("kids: []"))
""")
        for mode, depth, nested in (("--debug", 1200000, 100000), ("--release", 1200000, 100000), ("--sanitize", 60000, 1000)):
            with self.subTest(mode=mode):
                self.assertEqual(self.invoke("run", mode, "main.pylos", str(depth), str(nested)).stdout.decode(), f"{depth + 1004}\n{24 * nested + 2} 2000 true\n")

    def test_only_a_checked_run_counts_the_changes_of_a_map(self):
        self.source.write_text("own m Map[int, int] = Map.new()\nm.set(1, 2)\nlet x = m.remove(1)\nm.clear()\nvar h Heap[int] = Heap.new()\nh.push(1)\nlet y = h.pop()\nh.free()\nprintln(sizeof(Map[int, int]), sizeof(Heap[int]))\n")
        self.assertNotRegex(self.invoke("emit-c", "main.pylos").stdout.decode(), r"\+\+[^;]*f__changes|f__changes\)? \+?=")
        for mode in ("--checked", "--release"):
            self.assertEqual(self.invoke("run", mode, "main.pylos").stdout, b"5632\n")
        # Every number of changes has a mark of its own, and none of them is nothing.
        header = (ROOT / "runtime/checked.h").read_text()
        macros = "\n".join(line for line in header.split("\n") if line.startswith(("#define PY_COUNTED", "#define PY_EXPIRED")))
        (self.root / "count.c").write_text(f"#include <stdint.h>\n{macros}\nint main(void) {{\n    for (int64_t near = 1; near < (int64_t)1 << 34; near *= 2)\n"
                                           "        for (int64_t n = near - 1; n < near + 3; ++n)\n            if (!PY_COUNTED(n) || PY_COUNTED(n) & (PY_EXPIRED | 1) || PY_COUNTED(n) == PY_COUNTED(n + 1)) return 1;\n    return 0;\n}\n")
        subprocess.run([*os.environ.get("CC", "cc").split(), "count.c", "-o", "count"], cwd=self.root, check=True)
        subprocess.run([self.root / "count"], check=True)

    def test_check_and_build_refuse_the_same_programs(self):
        # The compiler calls library functions that the program did not write, for a type that
        # check has seen. An error that only a build finds has no line of the program.
        before = """struct P { x int, s str }
struct Q { p *int }
struct U { rank int }
fn U.before(a U, b U) -> bool => a.rank < b.rank
struct F { s str }
fn F.free(f *F) { free(f.s) }
struct N { v int, kids Map[str, N] }
enum E { A, B }
enum S { Num(n int), Opt(m Map[E, ?str]), No }
fn same[T](a T, b T) -> bool => a == b
"""
        held = ("int", "?int", "?str", "?P", "Q", "?Q", "U", "F", "N", "?E", "S", "[]?int", "Map[str, ?int]", "List[?P]")
        types = ["{}[{}]".format(name, item) for name in ("List", "Heap", "Map[str,", "Map[E,") for item in held]
        types = [ty.replace(",[", ", ") for ty in types] + [f"Map[{key}, int]" for key in ("?int", "float", "P", "U", "[]int", "S")]
        uses = ("println(*c)", "println(*c == *d)", "assert(*c != *d)", "println(same([*c], [*d]))", "for k, v in *c { println(k, v) }", "own x = *c", "c.free_values()",
                "own e = clone((*c)[..])", "own e = c.entries_by_value()", "arena { *c = *d }")

        def run(case):
            number, (ty, use) = case
            folder = self.root / f"case{number}"
            folder.mkdir()
            (folder / "main.pylos").write_text(f"{before}fn use(c *{ty}, d *{ty}) {{\n{use}\n}}\n")
            return ty, use, *(subprocess.run([PYLOS, command, "main.pylos"], cwd=folder, capture_output=True, text=True) for command in ("check", "emit-c"))

        accepted = 0
        with concurrent.futures.ThreadPoolExecutor(4) as pool:
            for ty, use, check, build in pool.map(run, enumerate(itertools.product(types, uses))):
                with self.subTest(ty=ty, use=use):
                    self.assertIn(check.returncode, (0, 1))
                    self.assertEqual(build.returncode, check.returncode, build.stderr)
                    if check.returncode:
                        self.assertRegex(check.stderr, r"^main\.pylos:1[012]:")
                        self.assertEqual(build.stderr.split("\n")[0], check.stderr.split("\n")[0])
                    accepted += not check.returncode
        self.assertGreater(accepted, 200)

    def test_maps_of_optional_values_compare(self):
        self.source.write_text("""struct R { n int, m Map[str, ?int] }
fn made(key str, x ?int) -> Map[str, ?int] {
    var m Map[str, ?int] = Map.new()
    m.set("x", 1)
    m.set(key, x)
    return m
}
fn main() {
    own a = made("y", none)
    own b = made("y", none)
    own c = made("y", 2)
    own d = made("z", none)
    own e Map[str, ?int] = Map.new()
    println(a == b, " ", a != b, " ", a == c, " ", a == d, " ", d != a, " ", a == e)
    println(R { n: 1, m: a } == R { n: 1, m: b }, " ", R { n: 1, m: a } == R { n: 1, m: c })
    own xs = List.from([a, c])
    own ys = List.from([b, c])
    println(xs == ys)
    ys[1] = a
    println(xs == ys)
    own n Map[int, Map[str, ?int]] = Map.new()
    own o Map[int, Map[str, ?int]] = Map.new()
    n.set(1, a)
    o.set(1, b)
    println(n == o)
    o.set(1, d)
    println(n == o)
    match arg(0) { "1" => assert(a == c), "2" => assert(a == d), "3" => assert(xs == ys), _ => assert(a == e) }
}
""")
        shown = {"1": '({"x": 1, "y": none} == {"x": 1, "y": 2})', "2": '({"x": 1, "y": none} == {"x": 1, ...})',
                 "3": '([{"x": 1, "y": none}, {"x": 1, "y": 2}] == [{"x": 1, "y": none}, {"x": 1, "y": none}])', "4": "({2 keys} == {})"}
        for mode in ("--debug", "--checked", "--release", "--sanitize"):
            for number, message in shown.items():
                with self.subTest(mode=mode, number=number):
                    result = self.invoke("run", mode, "main.pylos", number, status=1)
                    self.assertEqual(result.stdout, b"true false false false true false\ntrue false\ntrue\nfalse\ntrue\nfalse\n")
                    self.assertIn(message + "\n", result.stderr.decode())

    def test_a_script_returns_its_status(self):
        self.source.write_text("""struct T { n int }
fn T.free(t *T) { println("free ", t.n) }
fn say(s str) { println(s) }
fn code(n int) -> ?int => match n < 6 { true => n, _ => none }
defer say("deferred")
own t = T { n: 1 }
if argc() == 0 { return }
let n = arg(0).to_int() else return 9
for i in 0..3 {
    own u = T { n: 10 + i }
    if i == n { return n + 3 }
    arena {
        let xs = alloc(int, 10)
        if n == 5 { return len(xs) }
    }
}
match n {
    6 => return code(n) else 44,
    7 => return match arg(1) { "a" => 5, _ => die("no") },
    8 => return say("void"),
    9 => return 0 - n,
    10 => return panic("stop"),
    _ => {}
}
println("end")
""")
        end, loop = "free 1\ndeferred\n", "free 10\nfree 11\nfree 12\n"
        for args, status, out in (((), 0, end), (("x",), 9, end), (("1",), 4, "free 10\nfree 11\n" + end), (("5",), 10, "free 10\n" + end),
                                  (("6",), 44, loop + end), (("7", "a"), 5, loop + end), (("8",), 0, f"{loop}void\n{end}"), (("9",), 1, loop),
                                  (("10",), 1, loop), (("11",), 0, f"{loop}end\n{end}")):
            for mode in (["--leaks"], ["--release"], ["--sanitize"]):
                with self.subTest(args=args, mode=mode):
                    result = self.invoke("run", *mode, "main.pylos", *args, status=status)
                    self.assertEqual(result.stdout.decode(), out)
                    if args == ("9",):
                        self.assertIn(b"main.pylos:21: runtime error: exit status -9 is outside 0..=255", result.stderr)
        for code, message in (("return 256", "exit status 256 is outside 0..=255. Return 1 for a failure"), ('return "a"', "expected int, found str"),
                              ("let n ?int = 1\nreturn n", "expected int, found ?int. Unwrap it"), ("fn f() { return 1 }", "expected void, found int"),
                              ('test "t" { return 1 }', "expected void, found int"), ("return 0\nprintln(1)", "unreachable")):
            with self.subTest(code=code):
                self.check(code, message)

    def test_code_from_the_command_line(self):
        self.assertEqual(self.invoke("-e", "println(1 + 1)").stdout, b"2\n")
        self.assertEqual(self.invoke("-e", "own s = stdin()", "-e", "println(s, argc(), arg(0), arg(2))", "x", "-e", "--help", data=b"in ").stdout, b"in 3x--help\n")
        self.assertEqual(self.invoke("run", "--leaks", "-e", "return arg(0).to_int() else 1", "7", status=7).stdout, b"")
        (self.root / "b.pylos").write_text("fn two() -> int => 2\n")
        self.assertEqual(self.invoke("-e", 'import "b"', "-e", "println(two())\nprintln([two()])").stdout, b"2\n[2]\n")
        self.assertEqual(self.invoke("test", "-e", 'test "t" { assert(1 == 1) }').stdout, b"1 passed\n")
        self.assertIn(b"int main", self.invoke("emit-c", "-e", "println(1)").stdout)
        error = self.invoke("-e", "let a = 1", "-e", "let b = a +  c", status=1).stderr
        self.assertTrue(error.startswith(b"-e:2:14: error: "), error)
        self.assertTrue(self.invoke("-e", 'panic("no")', status=1).stderr.startswith(b"-e:1: panic: no\n"))
        self.assertEqual(json.loads(self.invoke("check", "--json", "-e", "x", status=1).stdout)["diagnostics"][0]["file"], "-e")
        for args, message in ((("-e",), b"expected code after -e"), (("run", "main.pylos", "-e"), None), (("check", "main.pylos", "-e", "1"), b"unknown option '-e'"),
                              (("check", "-e", "let a = 1", "main.pylos"), b"unexpected argument 'main.pylos'"), (("fmt", "-e", "1"), b"-e")):
            with self.subTest(args=args):
                self.source.write_text("println(arg(0))\n")
                if message is None:
                    self.assertEqual(self.invoke(*args).stdout, b"-e\n")
                else:
                    self.assertIn(message, self.invoke(*args, status=1).stderr)

    def test_a_heap_whose_copy_changed_is_noticed(self):
        self.source.write_text("""fn two_smallest(h Heap[int]) -> int {
    var g = h
    let a = g.pop() else 0
    let b = g.pop() else 0
    return a + b
}
var h Heap[int] = Heap.new()
defer h.free()
for x in [4, 1, 3, 2, 5] { h.push(x) }
println(two_smallest(h))
match arg(0) {
    "pop" => { while let x = h.pop() { print(x, " ") } },
    "peek" => println(h.peek()),
    _ => h.push(1)
}
""")
        for use, *flags in (("pop",), ("peek",), ("push",), ("pop", "--checked"), ("peek", "--checked"), ("push", "--checked")):
            with self.subTest(use=use, flags=flags):
                result = self.invoke("run", *flags, "main.pylos", use, status=1)
                self.assertEqual(result.stdout, b"3\n")
                self.assertIn(b"runtime error: a copy of this Heap changed the items that they share", result.stderr)
                self.assertIn(b"\n  The copy changed at main.pylos:4 by Heap.pop\n", result.stderr)
        # A copy that has as many items again did change them.
        self.source.write_text("""var h Heap[int] = Heap.new()
defer h.free()
h.push(1)
h.push(2)
var g = h
g.pop()
g.push(3)
println(h.pop())
""")
        self.assertIn(b"main.pylos:8: runtime error: a copy of this Heap changed", self.invoke("main.pylos", status=1).stderr)
        # A heap that moves from one variable to another is not a copy in use.
        self.script("""fn add(h Heap[int], x int) -> Heap[int] {
    var g = h
    g.push(x)
    return g
}
var h Heap[int] = Heap.new()
for i in 0..40 { h = add(h, 40 - i) }
var g = h
println(g.pop(), len(g))
h = g
println(h.pop(), h.peek())
h.free()""", b"139\n23\n")

    def test_a_collection_that_a_later_argument_changes_is_noticed(self):
        program = """struct Names { ids Map[str, int], n int }
fn Names.intern(t *Names, name str) -> str => intern(&t.ids, name)
fn intern(ids *Map[str, int], name str) -> str {
    if not ids.has(name) { ids.set(name, len(*ids)) }
    return name
}
fn grown(ids *Map[str, int], n int) -> int {
    for i in 0..n { ids.set("abcdefghijklmnopqrstuvwxyz"[i..i + 2], i) }
    return n
}
fn lookup(m Map[str, int], key str) -> int => m.get(key) else -1
fn count(m Map[str, int], n int) -> int {
    var sum = n
    for k, v in m { sum += v }
    return sum
}
fn next(h Heap[int], taken int) -> int => taken + (h.peek() else 0)
fn kept(t Names, key str) -> int => t.ids.get(key) else -1
fn same(m *Map[str, int]) -> Map[str, int] {
    m.set("b", 2)
    return *m
}
var ids Map[str, int] = Map.new()
defer ids.free()
ids.set("a", 0)
var t = Names { ids: Map.new(), n: 1 }
defer t.ids.free()
t.ids.set("a", 0)
var h Heap[int] = Heap.new()
defer h.free()
h.push(1)
h.push(2)
CALL
fn drop(ids *Map[str, int]) -> int => ids.remove("a") else 0
fn first(h *Heap[int]) -> int => h.pop() else 0
"""
        # The call, the name in the advice, the part that made the change and the place of it.
        for call, name, part, change in (
            ('println(ids.get(intern(&ids, "b")) else -1)', "key", 'intern(&ids, "b")', "4 by Map.set"),
            ('println(ids.has(intern(&ids, "b")))', "key", 'intern(&ids, "b")', "4 by Map.set"),
            ('println(t.ids.get(t.intern("b")) else -1)', "key", 't.intern("b")', "4 by Map.set"),
            ('println(lookup(ids, intern(&ids, "b")))', "key", 'intern(&ids, "b")', "4 by Map.set"),
            ('println(kept(t, t.intern("b")))', "key", 't.intern("b")', "4 by Map.set"),
            ('println(ids, " ", drop(&ids))', "value", "drop(&ids)", "34 by Map.remove"),
            ("println(next(h, first(&h)))", "taken", "first(&h)", "35 by Heap.pop"),
            ('println(ids, " ", ids.remove("a") else 0)', "value", 'ids.remove("a") else 0', "33 by Map.remove"),
            ("println(next(h, h.pop() else 0))", "taken", "h.pop() else 0", "33 by Heap.pop"),
            ('println(ids == same(&ids))', "value", "same(&ids)", "20 by Map.set"),
            # The map grows, so the storage that the call took is gone.
            ('println(count(ids, grown(&ids, 20)))', "n", "grown(&ids, 20)", "8 by Map.set"),
            ('println(ids, grown(&ids, 20))', "value", "grown(&ids, 20)", "8 by Map.set"),
        ):
            self.source.write_text(program.replace("CALL", call))
            kind = "Heap" if "(h, " in call else "Map"
            for flags in ((), ("--checked",)):
                with self.subTest(call=call, flags=flags):
                    result = self.invoke("run", *flags, "main.pylos", status=1)
                    self.assertEqual(result.stdout, b"")
                    self.assertIn(f"runtime error: a later part of the same expression changed this {kind} after it was taken".encode(), result.stderr)
                    self.assertIn(f"\n  That part is at main.pylos:33, and the change at main.pylos:{change}\n  Write let {name} = {part} on the line before, and use {name} there\n".encode(), result.stderr)
            # The advice holds, in every build.
            head, tail = call.split(part)
            self.source.write_text(program.replace("CALL", f"let {name} = {part}\n{head}{name}{tail}"))
            shown = {self.invoke("run", *flags, "main.pylos").stdout for flags in ((), ("--leaks",), ("--checked",), ("--sanitize",))}
            self.assertEqual(len(shown), 1, call)
        # A change before the call, by another variable, is one of a copy.
        self.source.write_text(program.replace("CALL", 'var c = ids\nc.set("c", 3)\nprintln(lookup(ids, intern(&t.ids, "b")))'))
        self.assertIn(b"runtime error: a copy of this Map changed", self.invoke("main.pylos", status=1).stderr)
        # A call that does not look at the value is fine, and so is an argument that changes nothing.
        self.source.write_text(program.replace("CALL", 'println(len(ids), lookup(ids, intern(&ids, "a")))\nfn n(m Map[str, int], k str) -> int => len(m)\nprintln(n(ids, intern(&ids, "b")))'))
        self.assertEqual(self.invoke("main.pylos").stdout, b"10\n1\n")

    def test_a_map_whose_copy_changed_is_noticed(self):
        self.source.write_text("""var m Map[int, int] = Map.new()
defer m.free()
m.set(1, 10)
m.set(2, 20)
var c = m
match arg(0) {
    "grow" => { for i in 3..20 { c.set(i, i) } },
    "clear" => c.clear(),
    "swap" => {
        c.set(7, 7)
        c.remove(1)
    },
    _ => {
        c.remove(1)
        c.set(3, 30)
    }
}
match arg(1) {
    "get" => println(m.get(1)),
    "has" => println(m.has(1)),
    "at" => println(*m.at(1)),
    "remove" => println(m.remove(1)),
    "for" => { for k, v in m { println(k, v) } },
    "entries" => { own e = m.entries_by_key(); println(e) },
    "==" => println(m == c),
    "print" => println(m),
    _ => println(c, len(m))
}
""")
        for way, changed in (("other", "15 by Map.set"), ("swap", "11 by Map.remove"), ("clear", "8 by Map.clear")):
            for line, use in enumerate(("get", "has", "at", "remove", "for", "entries", "==", "print"), 19):
                with self.subTest(way=way, use=use):
                    result = self.invoke("main.pylos", way, use, status=1)
                    self.assertEqual(result.stdout, b"")
                    self.assertTrue(result.stderr.startswith(f"main.pylos:{line}: runtime error: a copy of this Map changed the entries that they share".encode()), result.stderr)
                    # A loop minds only what the copy added, since it skips the removed keys.
                    place = "10 by Map.set" if (way, use) == ("swap", "for") else changed
                    self.assertIn(f"\n  The copy changed at main.pylos:{place}\n  Change a Map through one variable, ".encode(), result.stderr)
        # A copy that has as many keys again did change them, and clear is a use.
        for changes, use, by in (("c.clear()\nc.set(8, 8)\nc.set(9, 9)", "println(m.get(1))", "9 by Map.set"),
                                 ("c.clear()\nc.set(8, 8)\nc.set(9, 9)", "for k, v in m { println(k, v) }", "9 by Map.set"),
                                 ("c.remove(1)\nc.clear()\nc.set(8, 8)", "println(m)", "9 by Map.set"),
                                 ("c.remove(1)\nc.clear()\n", "for k, v in m { println(k, v) }", "8 by Map.clear"),
                                 ("c.remove(1)\n\n", "m.clear()", "7 by Map.remove")):
            for flags in ((), ("--checked",)):
                with self.subTest(changes=changes, use=use, flags=flags):
                    self.source.write_text(f"var m Map[int, int] = Map.new()\ndefer m.free()\nm.set(1, 1)\nm.set(2, 2)\nprintln(m)\nvar c = m\n{changes}\n{use}\n")
                    result = self.invoke("run", *flags, "main.pylos", status=1)
                    self.assertEqual(result.stdout, b"{1: 1, 2: 2}\n")
                    self.assertIn(b"main.pylos:10: runtime error: a copy of this Map changed the entries that they share", result.stderr)
                    self.assertIn(f"\n  The copy changed at main.pylos:{by}\n".encode(), result.stderr)
        # A loop goes on after a key is removed, and stops after any other change, whatever was removed before.
        for gone in ("", "k.remove(1)", "k.remove(2)", "k.remove(3)"):
            for change, by in (("m.clear()", "Map.clear"), ("m.set(9, 9)", "Map.set"), ("m.remove(3)", "")):
                for flags in ((), ("--checked",)):
                    with self.subTest(gone=gone, change=change, flags=flags):
                        self.source.write_text(f"fn change(m *Map[int, int]) {{ {change} }}\nvar k Map[int, int] = Map.new()\ndefer k.free()\nfor i in 1..5 {{ k.set(i, i) }}\n{gone}\nfor a in k {{\n    print(a.value)\n    change(&k)\n}}\n")
                        result = self.invoke("run", *flags, "main.pylos", status=1 if by else 0)
                        left = [i for i in range(1, 5) if f"({i})" not in gone]
                        if by:
                            self.assertEqual(result.stdout.decode(), str(left[0]))
                            self.assertTrue(result.stderr.startswith(f"main.pylos:6: runtime error: stale view\n  the collection changed at main.pylos:1 by {by}".encode()), result.stderr)
                        else:
                            self.assertEqual(result.stdout.decode(), "".join(str(i) for i in left if i != 3 or i == left[0]))
        # Copies that only read, that take the place of the first or that go to a thread are fine.
        self.script("""struct Counts { by Map[str, int], n int }
fn add(m Map[int, int], k int) -> Map[int, int] {
    var c = m
    c.set(k, k * k)
    if k > 2 { c.remove(k - 2) }
    return c
}
fn total(m Map[int, int]) -> int {
    let c = m
    var n = 0
    for k, v in c { n += v + (m.get(k) else 0) }
    return n
}
fn read(m Map[int, int], out *int) { *out = total(m) }
fn Counts.add(c *Counts, name str) { *c.by.at(name) += 1 }
var m Map[int, int] = Map.new()
for i in 0..40 { m = add(m, i) }
println(total(m), " ", m)
var sums = [0, 0]
let a = spawn read(m, &sums[0])
let b = spawn read(m, &sums[1])
join(a)
join(b)
println(sums)
for k, v in m { if k % 2 == 0 { m.remove(k) } }
println(m, m == m)
m.clear()
m.set(5, 5)
println(m)
m.free()
var c = Counts { by: Map.new(), n: 0 }
c.add("a")
let old = c
c.add("a")
println(old.by, c.by == old.by)
c.by.free()
""", b"5930 {0: 0, 38: 1444, 39: 1521}\n[5930, 5930]\n{39: 1521}true\n{5: 5}\n{\"a\": 2}true\n")

    def test_no_hint_says_to_change_a_copy_of_a_collection(self):
        for ty, call in (("Heap[int]", "pop()"), ("Heap[int]", "push(1)"), ("List[int]", "push(1)"), ("List[int]", "pop()"), ("Map[int, int]", "set(1, 2)"), ("Builder", 'add("x")')):
            with self.subTest(ty=ty):
                code = f"fn change(c {ty}) {{ c.{call} }}\nvar c {ty} = {ty.split('[')[0]}.new()\nchange(c)\nc.free()"
                self.check(code, f"'c' is a parameter. Take a *{ty} to change the caller's value. A copy would share its items")
                self.check(code.replace("(c " + ty, "(c *" + ty).replace("change(c)", "change(&c)"))
        self.check("struct S { h Heap[int] }\nfn change(s S) { s.h.push(1) }", "Take a *S to change the caller's value. A copy would share its items")
        code = "fn change(hs *List[Heap[int]]) {\n    let h = hs[0]\n    h.push(1)\n}"
        self.check(code, "'h' is a copy of hs[0], which shares its items. Write let h = &hs[0] to change hs[0]")
        self.check(code.replace("= hs", "= &hs"))
        code = "fn change(hs *Map[int, Heap[int]]) {\n    let h = hs.get(0) else return\n    h.push(1)\n}"
        self.check(code, "Write hs.at(0) for a pointer to the value itself")
        self.check(code.replace("hs.get(0) else return", "hs.at(0)"))

    def test_types_that_hold_themselves_are_rejected(self):
        # Nothing may walk through such a type before it is rejected, or the compiler never ends.
        uses = ("fn f(x A) {}", "fn f(x *A) { println(*x) }", "fn f(x *A, y *A) -> bool => *x == *y", "fn f(x *A, y *A) { assert(*x == *y) }",
                "fn f(x *A) { var y = *x; y.v += 1; println(y.v) }", "fn f(xs []A) { for x in xs { println(x.v) } }", "fn f(m *Map[int, A]) { let x = m.get(1); println(x) }",
                "fn f(xs *List[A]) { for x in xs { x.v = 1 } }", "fn f(x A) { x.v = 1 }", 'println("hi")')
        for types, line in (("struct A { v int, next ?A }", "?A"), ("struct A { v int, b B }\nstruct B { a A }", "B"), ("struct A { v int, next [2]A }", "[2]A"),
                            ("struct A { v int, b B }\nenum B { Leaf, Pair(a ?A) }", "?A"), ("struct G[T] { v int, next ?G[T], t T }\nstruct A { v int, g G[int] }", "?G[int]")):
            for use in uses:
                with self.subTest(types=types, use=use):
                    found = self.check(types + "\n" + use, f"recursive or excessively nested value type '{line}', use a pointer to break cycles")
                    self.assertEqual((found["file"], found["line"]), ("main.pylos", 2 if types.endswith("A }") and "B {" in types or "enum" in types else 1))
        # An instance that only bodies have is reported once, and the rest is still checked.
        self.source.write_text("struct G[T] { v int, next ?G[T], t T }\nfn f() { let p = null as *G[int]; println(p) }\n"
                               "fn g(n int) { let p = null as *G[int]; println(*p, n + true) }\nfn h() -> int => true\n")
        found = json.loads(self.invoke("check", "--json", "main.pylos", status=1).stdout)["diagnostics"]
        self.assertEqual([(item["line"], item["message"][:9]) for item in found], [(1, "recursive"), (4, "expected ")])
        # Memory between the two makes an end possible. Each of these prints, compares and copies.
        for types, value, shown in (
            ("struct A { v int, next *A }", "A { v: 1, next: null }", "A { v: 1, next: null }"),
            ("struct A { v int, next ?*A }", "A { v: 1, next: none }", "A { v: 1, next: none }"),
            ("struct A { v int, kids []A }", "A { v: 1, kids: [] }", "A { v: 1, kids: [] }"),
            ("struct A { v int, kids List[A] }", "A { v: 1, kids: List.new() }", "A { v: 1, kids: [] }"),
            ("struct A { v int, kids Map[int, A] }", "A { v: 1, kids: Map.new() }", "A { v: 1, kids: {} }"),
            ("struct A { v int, b []B }\nstruct B { a A }", "A { v: 1, b: [] }", "A { v: 1, b: [] }"),
            ("struct A { v int, b List[B] }\nstruct B { a ?A }", "A { v: 1, b: List.new() }", "A { v: 1, b: [] }"),
            ("struct A { v int, b B }\nenum B { Leaf, Pair(a []A, b []B) }", "A { v: 1, b: B.Pair([], []) }", "A { v: 1, b: B.Pair([], []) }"),
            ("struct G[T] { v int, next []G[T], t T }\nstruct A { v int, g G[int] }", "A { v: 1, g: G { v: 2, next: [], t: 3 } }", "A { v: 1, g: G { v: 2, next: [], t: 3 } }"),
        ):
            with self.subTest(types=types):
                self.script(types + "\nfn same(x A, y A) -> bool {\n    let copy = x\n    return copy == y\n}\n"
                            f"var x = {value}\nvar y = {value}\nprintln(x, same(x, y))\ny.v = 2\nvar xs = [x]\nvar ys = [y]\nprintln(xs[..] == ys[..], x == y)", f"{shown}true\nfalsefalse\n".encode())

    def test_values_in_themselves_compare_and_print(self):
        import resource
        code = """struct N { v int, kids List[N] }
struct S { v float, kids []S }
struct M { v int, kids Map[int, M] }
enum E { Leaf, Pair(a []E, b int) }

fn cyclic(v int) -> List[N] {
    var a List[N] = List.new()
    a.push(N { v: v, kids: List.new() })
    a[0].kids = a
    return a
}

fn chain(depth int) -> []S {
    var kids []S = []
    for i in 0..depth {
        let one = alloc(S, 1)
        one[0] = S { v: 1.5, kids: kids }
        kids = one
    }
    return kids
}

let a = cyclic(1)
println(a, a == a, a[0] == a[0], a != a, a == cyclic(2))
var m Map[int, M] = Map.new()
m.set(1, M { v: 1, kids: m })
m.set(1, M { v: 1, kids: m })
println(m, m == m)
let one = alloc(E, 1)
one[0] = E.Pair(one, 3)
println(one, one == one)
let s = chain(1)
s[0] = S { v: 0.0 / 0.0, kids: s }
println(s == s, [0.0 / 0.0] == [0.0 / 0.0])
var floats = [0.0 / 0.0]
println(floats == floats, chain(1000) == chain(1000), chain(1000) == chain(1001))
"""
        self.script(code, b"[N { v: 1, kids: ... }]truetruefalsefalse\n{1: M { v: 1, kids: ... }}true\n[E.Pair(..., 3)]true\ntruefalse\nfalsetruefalse\n")
        # A slice of the same storage is another value if it has another length.
        self.script("struct N { v int, seen []N }\nvar all = alloc(N, 2)\nall[0].v = 10\nall[1] = N { v: 11, seen: all[..1] }\nprintln(all[..])\n"
                    "all[0].seen = all[..1]\nprintln(all[1])\nfree(all)\n",
                    b"[N { v: 10, seen: [] }, N { v: 11, seen: [N { v: 10, seen: [] }] }]\nN { v: 11, seen: [N { v: 10, seen: ... }] }\n")
        compare, show = "these values are nested too deeply to compare", "this value is nested too deeply to print"
        for name, use, reason in (("==", "println(cyclic(1) == cyclic(1))", compare), ("assert", "assert(cyclic(1) == cyclic(1))", compare),
                                  ("thread", "fn f() { println(cyclic(1)[0] == cyclic(1)[0]) }\nlet t = spawn f(); join(t)", compare),
                                  ("deep", "println(chain(30000) == chain(30000))", compare), ("print", "println(chain(30000))", show)):
            for mode in ("--debug", "--release", "--sanitize"):
                if mode == "--sanitize" and name not in ("==", "thread"):
                    continue
                with self.subTest(name=name, mode=mode):
                    self.source.write_text(code + use + "\n")
                    # On a small stack, 30000 levels are too many.
                    small = lambda: resource.setrlimit(resource.RLIMIT_STACK, (1 << 20, 1 << 20)) if name in ("deep", "print") else None
                    self.invoke("build", *([] if mode == "--release" else [mode]), "main.pylos", "-o", "main")
                    result = subprocess.run([self.root / "main"], capture_output=True, timeout=45, preexec_fn=small)
                    self.assertEqual(result.returncode, 1, result.stderr)
                    self.assertIn(f"main.pylos:37: runtime error: {reason}\n".encode(), result.stderr)

    def test_printing_and_equality_use_the_library_s_own_methods(self):
        code = """fn List.view[T](l List[T]) -> str => "mine"
fn List.len[T](l List[T]) -> int => 0
fn Map.get[K, V](m Map[K, V], k K) -> ?V => none
fn Map.has[K, V](m Map[K, V], k K) -> bool => false
fn Map.view[K, V](m Map[K, V]) -> []K => []
fn Map.len[K, V](m Map[K, V]) -> int => 0
fn Map.entries[K, V](m Map[K, V]) -> []K => []
fn Map._slot[K, V](m Map[K, V], k K) -> int => 0
fn Builder.view(b Builder) -> str => "mine"
fn Heap.view[T](h Heap[T]) -> []T => []
struct R { h Heap[int] }
struct P { v int }
fn P.before(a P, b P) -> bool => true
fn P.free(p P) { println("freed") }
own l List[int] = List.from([1, 2, 3])
println(l, l == [1, 2, 3], l == l, l.view(), l.len())
own a Map[str, int] = Map.new()
a.set("k", 2)
own c Map[str, int] = Map.new()
c.set("k", 2)
println(a, a == c, a.get("k"), a.has("k"), a.len())
own b = Builder.new()
b.add("text")
println(b, b == "text", b.view())
println(P { v: 1 } == P { v: 1 }, [P { v: 1 }] == [P { v: 2 }])
var h Heap[int] = Heap.new()
h.push(3)
println(R { h })
h.free()
"""
        self.script(code, b"[1, 2, 3]truetruemine0\n{\"k\": 2}truenonefalse0\ntexttruemine\ntruefalse\nR { h: Heap { .. } }\n")

    def test_what_a_program_cannot_see_prints_the_same_everywhere(self):
        code = """extern fn tmpfile() -> *FILE
struct FILE {}
struct Unit {}
struct R { h Heap[int], n int }
struct F { f *FILE, none_yet *FILE, u Unit }
struct Box[T] { item T }
struct _Own { _x int }

own h Heap[int] = Heap.new()
h.push(1)
println(h, [h], R { h: h, n: 1 }, Box { item: &h })
var some ?Heap[int] = h
own m Map[str, Heap[int]] = Map.new()
m.set("a", h)
own xs = List.from([h])
println(some, m, xs, Shown.One(h))
let s = "a b"
println(s.words(), Box { item: s.words() }, [s.split(" ")])
println(F { f: tmpfile(), none_yet: null, u: Unit {} }, _Own { _x: 1 })
own doc = json_parse("[1]")
println(doc, Box { item: doc })
own b = Builder.new()
b.add(h, s.words())
println(b)
enum Shown { None, One(h Heap[int]) }
"""
        heap = "Heap { .. }"
        self.script(code, (f"{heap}[{heap}]R {{ h: {heap}, n: 1 }}Box {{ item: {heap} }}\n{heap}{{\"a\": {heap}}}[{heap}]Shown.One({heap})\n"
                           "{ .. }Box { item: { .. } }[{ .. }]\nF { f: FILE { .. }, none_yet: null, u: Unit {} }_Own { _x: 1 }\n"
                           f"JsonDoc.Ok([1], ..)Box {{ item: JsonDoc.Ok([1], ..) }}\n{heap}{{ .. }}\n").encode())
        # Pointers alone are addresses, and an assertion names what it can.
        self.source.write_text("struct R { h *Heap[int], n int }\nvar h Heap[int] = Heap.new()\nlet a = R { h: &h, n: 1 }\nlet b = R { h: &h, n: 2 }\nassert(a == b)\n")
        self.assertRegex(self.invoke("main.pylos", status=1).stderr, rb"R \{ h: 0x\w+, n: 1 \}")

    def test_an_optimized_checked_program_follows_whole_values(self):
        # The checks in its own code need constant places, and those functions have none.
        self.source.write_text("""struct P { x int, tags []str }
enum E { None, Some(p P, more []E) }
struct N { v int, next *N, kids List[N] }
struct R { p *P }

fn sum(xs []int) -> int {
    var n = 0
    for r in 0..10 { for i in 0..len(xs) { n += xs[i] } }
    return n
}
var xs = [1, 2, 3]
let ys = xs[..]
own m Map[str, P] = Map.new()
let tags = alloc(str, 2)
tags[0] = concat("a")
tags[1] = "b"
m.set("k", P { x: 1, tags })
own copy Map[str, P] = Map.new()
copy.set("k", P { x: 1, tags })
let e = E.Some(P { x: 2, tags }, [])
var n = N { v: 1, next: null, kids: List.new() }
n.next = &n
println(xs, sum(ys), m, m == copy, [e], e == e, n)
assert(m == copy and ys == [1, 2, 3])
var c = m
match arg(0, "") {
    "print" => {
        free(tags[0])
        println(m)
    },
    "equal" => {
        free(tags)
        println(m == copy)
    },
    "assert" => assert(ys == [1, 2, 4]),
    "map" => {
        c.set("l", P { x: 2, tags })
        println(m)
    },
    "deep" => println(cyclic() == cyclic()),
    "wild" => println(R { p: 4096 as *P }),
    _ => {}
}
free(tags[0])
free(tags)

fn cyclic() -> List[N] {
    var a List[N] = List.new()
    a.push(N { v: 1, .. })
    a[0].kids = a
    return a
}
""")
        shown = b'[1, 2, 3]60{"k": P { x: 1, tags: ["a", "b"] }}true[E.Some(P { x: 2, tags: ["a", "b"] }, [])]trueN { v: 1, next: N { v: 1, next: ..., kids: [] }, kids: [] }\n'
        self.assertEqual(self.invoke("run", "--checked", "--leaks", "main.pylos").stdout, shown)
        for use, line, message in (("print", 29, "use of freed memory"), ("equal", 33, "use of freed memory"), ("assert", 35, "assertion failed"),
                                   ("map", 38, "a copy of this Map changed the entries that they share\n  The copy changed at main.pylos:37 by Map.set"),
                                   ("deep", 40, "these values are nested too deeply to compare"),
                                   # Which field of the record an optimized program reads first is the C compiler's choice.
                                   ("wild", 41, "invalid memory access at 0x10[01][0-9a-f]\\b")):
            for mode in ("--checked", "--debug"):
                with self.subTest(use=use, mode=mode):
                    result = self.invoke("run", mode, "main.pylos", use, status=-signal.SIGSEGV if use == "wild" else 1)
                    self.assertEqual(result.stdout, shown)
                    self.assertRegex(result.stderr.decode(), f"^main.pylos:{line}: (runtime error: )?{message}")

    def test_followed_hints_work(self):
        # Each program gets the hint. The second one follows it to the letter.
        own_char = 'fn char(n int) -> str => "x"\n'
        words = 'fn make() -> [2]str => ["a", "b"]\nvar ws = ["a", "b"]\n'
        order = "struct O { n int }\nfn O.before(o *O, a int, b int) -> bool {\n    o.n += 1\n    return a < b\n}\nvar xs = [3, 1, 2]\n"
        joined = "join(parts, separator) takes only str items, and these are int. Add them to a Builder in a loop"
        for before, wrong, hint, right, out in (
            ('fn char(n int) -> str => "x"\nlet s = "abc"\n', "println(s[0])", "Write s[0..1] for the character", "println(s[0..1])", "a\n"),
            ('var char = 3\nlet s = "abc"\n', "println(s[0], char)", "Write s[0..1] for the character", "println(s[0..1], char)", "a3\n"),
            ('let char = "abc"[0]\n', "println(char)", 'Write pad("", 1, char) for the character', 'println(pad("", 1, char))', "a\n"),
            ('fn char(n int) -> str => "x"\nfn pad(n int) -> int => n\nlet c = "abc"[0]\n', "println(c)", "c is a character or a number. Write c as int for", "println(c as int)", "97\n"),
            (own_char + 'let s = "abc"\n', "let x str = s[0]\nprintln(x)", "expected str, found byte. Write s[0..1]", "let x str = s[0..1]\nprintln(x)", "a\n"),
            (own_char + 'let s = "abc"\nlet i = 1\n', "println(str(s[i + 1]))", "For the character write s[i + 1..(i + 1) + 1]", "println(s[i + 1..(i + 1) + 1])", "c\n"),
            (own_char + 'let s = "abc"\n', "own x str = s[0]\nprintln(x)", 'Write concat(s[0..1])', 'own x str = concat(s[0..1])\nprintln(x)', "a\n"),
            (own_char + 'let c = "abc"[0]\n', "let x str = c\nprintln(x)", 'Write own x str = concat(pad("", 1, c))', 'own x str = concat(pad("", 1, c))\nprintln(x)', "a\n"),
            (own_char + 'let letter = "abc"[0]\n', "println(len(chr(letter)))", 'Write own letter2 = concat(pad("", 1, letter)) in a line before this one, and letter2 here',
             'own letter2 = concat(pad("", 1, letter))\nprintln(len(letter2))', "1\n"),
            ("fn make() -> []int {\n    var a = [1, 2]\n    return clone(a[..])\n}\n", "own xs List[int] = make()\nprintln(xs)", "Give make() a variable in a line before this one, with own if this block has to free it and with let if not. List.from then makes the new value from it, in new memory",
             "own parts = make()\nown xs List[int] = List.from(parts[..])\nprintln(xs)", "[1, 2]\n"),
            ("fn front(xs []int) -> []int => xs[..1]\nvar a = [1, 2]\n", "own xs List[int] = front(a[..])\nprintln(xs)", "Write own xs List[int] = List.from(front(a[..]))",
             "own xs List[int] = List.from(front(a[..]))\nprintln(xs)", "[1]\n"),
            ("let parts = 1\nlet copied = 2\nfn make() -> [2]int => [1, 2]\n", "own xs List[int] = make()\nprintln(xs)", "Write var parts2 = make() and own xs List[int] = List.from(parts2[..])",
             "var parts2 = make()\nown xs List[int] = List.from(parts2[..])\nprintln(xs, parts + copied)", "[1, 2]3\n"),
            (order + "let order = 1\nlet ordering = 2\nlet o = O { n: 0 }\n", "sort_with(xs[..], o)", "Write var order2 = o and sort_with(xs[..], &order2)",
             "var order2 = o\nsort_with(xs[..], &order2)\nprintln(xs, order + ordering)", "[1, 2, 3]3\n"),
            (words + "let line = 1\nlet joined = 2\nlet joined2 = 3\n", "println(ws.join())", 'Write own line2 = join(ws[..], ", ") in a line before this one, and line2 here',
             'own line2 = join(ws[..], ", ")\nprintln(line2, line + joined + joined2)', "a, b6\n"),
            ('fn many() -> []str {\n    var a = ["a", "b"]\n    return clone(a[..])\n}\n',
             'println(many().join("-"))', "Give many() a variable in a line before this one, with own if this block has to free it and with let if not. join(parts, separator) then makes the new value from it, in new memory",
             'own parts = many()\nown line = join(parts[..], "-")\nprintln(line)', "a-b\n"),
            ('let s = "abc"\n', "println(s[0])", "Write char(s[0]) for the character", "println(char(s[0]))", "a\n"),
            ("fn make() -> [2]int => [1, 2]\n", "own xs List[int] = make()\nprintln(xs)", "Write var parts = make() and own xs List[int] = List.from(parts[..])",
             "var parts = make()\nown xs List[int] = List.from(parts[..])\nprintln(xs)", "[1, 2]\n"),
            ("let parts = [1, 2]\n", "own xs List[int] = parts\nprintln(xs)", "Write var parts2 = parts and own xs List[int] = List.from(parts2[..])",
             "var parts2 = parts\nown xs List[int] = List.from(parts2[..])\nprintln(xs)", "[1, 2]\n"),
            ("var a = [1, 2]\n", "own xs List[float] = a\nprintln(xs)", "List.from copies items as they are, and these are int, so add each as float in a loop",
             "own xs List[float] = List.new()\nfor x in a { xs.push(x as float) }\nprintln(xs)", "[1, 2]\n"),
            (words, "println(ws.join())", 'Write own line = join(ws[..], ", ") in a line before this one, and line here', 'own line = join(ws[..], ", ")\nprintln(line)', "a, b\n"),
            (words, "println(ws.join(','))", 'Write own line = join(ws[..], ",") in a line before this one, and line here', 'own line = join(ws[..], ",")\nprintln(line)', "a,b\n"),
            (words, 'println(",".join(make()))', 'Write var parts = make() and own line = join(parts[..], ",")',
             'var parts = make()\nown line = join(parts[..], ",")\nprintln(line)', "a,b\n"),
            ("var ns = [1, 2]\n", 'println(ns.join("-"))', joined, 'own b = Builder.new()\nfor i, n in ns {\n    if i > 0 { b.add("-") }\n    b.add(n)\n}\nprintln(b)', "1-2\n"),
            (order + "var o = O { n: 0 }\n", "sort_with(xs[..], o)", "O.before changes its order, so it takes a pointer. Write sort_with(xs[..], &o)", "sort_with(xs[..], &o)\nprintln(xs, o.n > 0)", "[1, 2, 3]true\n"),
            (order, "sort_with(xs[..], O { n: 0 })", "Write var order = O { n: 0 } and sort_with(xs[..], &order)", "var order = O { n: 0 }\nsort_with(xs[..], &order)\nprintln(xs)", "[1, 2, 3]\n"),
            ("struct O { k int }\nfn older(a int, b int) -> bool => a > b\nvar xs = [1, 3]\n", "sort_with(xs[..], older)", "To sort by a function, write sort_by(xs[..], older)", "sort_by(xs[..], older)\nprintln(xs)", "[3, 1]\n"),
            ("struct O { k int }\nfn older(o O, a int, b int) -> bool => a * o.k > b * o.k\nvar xs = [1, 3]\n", "sort_with(xs[..], older)",
             "takes a record with a method before, not a function. Declare the method, as in fn ByTotal.before(order ByTotal, a str, b str) -> bool, and pass the record",
             "fn O.before(order O, a int, b int) -> bool => older(order, a, b)\nsort_with(xs[..], O { k: 1 })\nprintln(xs)", "[3, 1]\n"),
            # print takes any value, and == compares any two of a type.
            ("own xs = List.from([1, 2])\n", "println(xs.to_string())", "print, concat and add take it as it is. Write xs", "println(xs)", "[1, 2]\n"),
            ("struct P { x int }\nlet p = P { x: 1 }\n", "println(repr(p), str(p))", "print, concat and add take it as it is. Write p", "println(p, p)", "P { x: 1 }P { x: 1 }\n"),
            ("let o ?int = 1\n", "println(o.toString())", "print, concat and add take it as it is. Write o", "println(o)", "1\n"),
            ("let n = 3\n", 'println("n = " + str(n))', "Write a comma in place of +, and n here", 'println("n = ", n)', "n = 3\n"),
            ("let n = 3\n", 'println("n = " + n)', 'print takes several values. Write "n = ", n', 'println("n = ", n)', "n = 3\n"),
            ("let n = 3\n", 'println("n = " + n + ", " + (n + 1) + "!")', 'Write "n = ", n, ", ", n + 1, "!"', 'println("n = ", n, ", ", n + 1, "!")', "n = 3, 4!\n"),
            ('let a = "x"\nlet n = 1\n', "let s = a + a + n\nprintln(s)", "Write own s = concat(a, a, n)", "own s = concat(a, a, n)\nprintln(s)", "xx1\n"),
            ("", "println(1)\nexit()", "Write exit(0)", "println(1)\nexit(0)", "1\n"),
            ("let n = 3\n", "let s = str(n)\nprintln(len(s))", "Write own s = concat(n)", "own s = concat(n)\nprintln(len(s))", "1\n"),
            ("let n = 13\n", "println(n.to_string().len())", "Write s = concat(n) in a line before this one, and s here. Put own before it if", "own s = concat(n)\nprintln(len(s))", "2\n"),
            ("let x = 2.5\n", "println(x.toFixed(2))", "Write fixed(x, 2)", "println(fixed(x, 2))", "2.50\n"),
            ("", "println(format_float(2.5, 2))", "Write fixed(2.5, 2)", "println(fixed(2.5, 2))", "2.50\n"),
            ("", "dbg([1, 2])", "Write println([1, 2])", "println([1, 2])", "[1, 2]\n"),
            ("own xs = List.from([1])\n", "if xs.equals([1]) { println(1) }", "Write xs == [1]", "if xs == [1] { println(1) }", "1\n"),
            ("own xs = List.from([1])\n", "if !xs.equals([1]) { println(1) }\nprintln(2)", "Write (xs == [1])", "if !(xs == [1]) { println(1) }\nprintln(2)", "2\n"),
            ("", "println(1)\nsys.exit(0)", "Write exit(status), or die(", "println(1)\nexit(0)", "1\n"),
            # at makes a new value of zeros, which is a number or an empty List.
            ("own m Map[str, int] = Map.new()\n", 'm.entry("a", 0) += 1', 'Write *m.at("a") += 1', '*m.at("a") += 1\nprintln(m)', '{"a": 1}\n'),
            ("own m Map[str, List[int]] = Map.new()\n", 'm.setdefault("a", List.new())', 'Write m.at("a").push(x)', 'm.at("a").push(1)\nprintln(m)\nm.at("a").free()', '{"a": [1]}\n'),
            ("own m Map[str, str] = Map.new()\n", 'm.setdefault("a", "x")', 'Write if not m.has("a") { m.set("a", "x") }', 'if not m.has("a") { m.set("a", "x") }\nprintln(m)', '{"a": "x"}\n'),
            # Only a function with an optional result passes none on.
            ("", 'fn f(s str) -> int {\n    let n = s.to_int()?\n    return n\n}\nprintln(f("4"))', 'write (s.to_int() else other) for a default, or let x = s.to_int() else die("why")',
             'fn f(s str) -> int {\n    let x = s.to_int() else die("why")\n    return x + (s.to_int() else 0)\n}\nprintln(f("4"))', "8\n"),
            ("", 'fn f(s str) -> ?int {\n    let n = s.to_int()?\n    return n\n}\nprintln(f("4"))', "write s.to_int() else return none",
             'fn f(s str) -> ?int {\n    let n = s.to_int() else return none\n    return n\n}\nprintln(f("4"))', "4\n"),
            ("", "let xs int[] = [1, 2]\nprintln(xs)", "Write let xs = [1, 2]", "let xs = [1, 2]\nprintln(xs)", "[1, 2]\n"),
            ("", "var xs int[] = []\nprintln(xs)", "write xs List[int] = List.new(). Put own before it if", "own xs List[int] = List.new()\nprintln(xs)", "[]\n"),
            ("", "println(arg())", "'arg' expects 1 or 2 arguments, got 0. Write arg(i), or arg(i, default)", 'println(arg(0, "none"))', "none\n"),
        ):
            with self.subTest(wrong=wrong, before=before):
                self.check(before + wrong, hint)
                self.follow(before + right, out)
        # A hint with one edit suggests it, and check --fix does not make it.
        for wrong, right, out in (
            (words + 'own s = ws.join(",")\nprintln(s)', words + 'own s = join(ws[..], ",")\nprintln(s)', "a,b\n"),
            (words + "own s = '-'.join(ws)\nprintln(s)", None, None),
            (words + "fn f(ws []str) -> str => ws.join('-')\nown s = f(ws[..])\nprintln(s)", words + 'fn f(ws []str) -> str => join(ws, "-")\nown s = f(ws[..])\nprintln(s)', "a-b\n"),
            (words + "println(ws.join())", None, None),
            (words + 'own s = make().join("")\nprintln(s)', None, None),
            ("var a = [1, 2]\nown xs List[int] = a\nprintln(xs)", "var a = [1, 2]\nown xs List[int] = List.from(a[..])\nprintln(xs)", "[1, 2]\n"),
            ("let a = [1, 2]\nown xs List[int] = a\nprintln(xs)", None, None),
            ("var a = [1, 2]\nown xs List[float] = a\nprintln(xs)", None, None),
            (order + "var o = O { n: 0 }\nsort_with(xs[..], o)\nprintln(xs)", order + "var o = O { n: 0 }\nsort_with(xs[..], &o)\nprintln(xs)", "[1, 2, 3]\n"),
            (order + "sort_with(xs[..], O { n: 0 })", None, None),
            ('fn char(n int) -> str => "x"\nlet s = "abc"\nown t str = s[0]\nprintln(t)', 'fn char(n int) -> str => "x"\nlet s = "abc"\nown t str = concat(s[0..1])\nprintln(t)', "a\n"),
            ('fn char(n int) -> str => "x"\nprintln(chr(97))', 'fn char(n int) -> str => "x"\nprintln(pad("", 1, 97))', "a\n"),
        ):
            with self.subTest(wrong=wrong):
                self.source.write_text(wrong)
                found = json.loads(self.invoke("check", "--json", "main.pylos", status={1: "error"}).stdout)["diagnostics"][0]
                self.assertNotIn("fix", found)
                self.assertEqual("suggest" in found, right is not None, found)
                if right is not None:
                    self.invoke("check", "--fix", "main.pylos", status=1)
                    self.assertEqual(self.source.read_text(), wrong)
                    edit, = found["suggest"]["edits"]
                    lines = wrong.split("\n")
                    at, end = (sum(len(line) + 1 for line in lines[:edit[line] - 1]) + edit[column] - 1
                               for line, column in (("line", "column"), ("end_line", "end_column")))
                    self.assertEqual(wrong[:at] + edit["text"] + wrong[end:], right)
                    self.follow(right, out)

    def test_hints_hold_wherever_an_expression_stands(self):
        with tempfile.TemporaryDirectory() as folder:
            bad, seen = hints.failures(str(PYLOS), folder, short=True)
        self.assertEqual(bad, [])
        self.assertGreater(seen["followed"], 400)

    def test_repairs_hold_wherever_an_expression_stands(self):
        with tempfile.TemporaryDirectory() as folder:
            bad, seen = hints.edited(str(PYLOS), folder, short=True)
        self.assertEqual(bad, [])
        self.assertGreater(seen["followed"], 400)

    def test_a_hint_names_who_frees_a_value_only_where_it_is_certain(self):
        with tempfile.TemporaryDirectory() as folder:
            bad, seen = hints.owner_file_failures(str(PYLOS), folder)
            self.assertEqual(bad, [])
            self.assertEqual((seen["followed"], seen["choice"]), (10, 17))
            bad, seen = hints.owner_failures(str(PYLOS), folder, step=331)
        self.assertEqual(bad, [])
        self.assertGreater(seen["followed"], 10)
        self.assertGreater(seen["choice"], 30)

    def test_a_hint_says_own_or_let_or_names_both(self):
        both = "s = name.to_upper(). Put own before it if nothing needs it after this block, or let if something keeps it and has to free it later"
        start = 'let name = "bob"\nlet n = argc()\nlet s = name.toUpperCase()\n'
        # Nothing here can keep s.
        for use in ("", "println(s)", "println(len(s), s[0] as int, s == name)", 'if s == "A" and not s.contains("x") { println(1) }', "for c in s { println(c as int) }", "own t = concat(s)\nprintln(t)",
                    "println(s[1..], s.trim())", "defer println(s)", "// free(s)", 'println(" free(s) ")', "fn done(s str) {\n    free(s)\n}", 'let _ = io_write(name, s)'):
            found = self.first(start + use + "\n")
            self.assertEqual((found["message"], found["suggest"]["edits"][0]["text"]), ("str has no method 'toUpperCase'. Write own s = name.to_upper()", "own s = name.to_upper()"), use)
        # The same block frees it, whatever else it does.
        for use in ("free(s)", "println(s)\nfree(s)", "defer free(s)\nprintln(s)", "println(s.trim()) // s\nfree(s)"):
            self.assertEqual(self.first(start + use + "\n")["suggest"]["edits"][0]["text"], "let s = name.to_upper()", use)
        # Something can keep it, or a free is not sure to come.
        for use in ("f(s)", "println(f(s))", "let t = s", "let t = s[1..]", "let p = &s", "st.name = s", "xs.push(s)", "let r = R { s: s }", "match s { _ => {} }", "let t = if n > 0 { s } else { name }", "spawn f(s)", 'for t in s.split(",") { println(t) }',
                    # A statement with an error in syntax counts too.
                    "println(1) f(s)", "println(1)\\f(s)", "if n > 5 { return 1 2 }\nfree(s)",
                    "assert(f(s) > 0)", "if n > 5 { free(s) }", "println(s)\nif n > 5 { exit(1) }\nlet t = s\nfree(t)", "free(s)\nprintln(s)", "for i in 0..n {\n    if i > 0 { return }\n}\nfree(s)", "let k = min(s, name)", "s.keep()"):
            found = self.first("fn f(s str) -> int => 1\nfn str.keep(s str) {}\n" + start + use + "\n")
            self.assertEqual(found["message"], "str has no method 'toUpperCase'. Write " + both, use)
            self.assertNotIn("suggest", found)
            self.assertNotIn("fix", found)

    def first(self, code):
        """The first error of a program."""
        self.source.write_text(code)
        return json.loads(self.invoke("check", "--json", "main.pylos", status=1).stdout)["diagnostics"][0]

    def test_a_hint_about_an_empty_collection_asks_for_methods_of_the_program(self):
        # The program's List.add keeps the list, and own would free it too early.
        def program(method, use, ty="List[int]"):
            return f"struct Box {{ all [][]int }}\n{method}\nfn main() {{\n    var xs {ty}\n    {use}\n}}\n"
        kept = "a variable needs a value. Write xs List[int] = List.new(). Put own before it if nothing needs it after this block, or var if something keeps it and has to free it later"
        for method in ("fn List.add(xs List[int], b Box) { b.all[0] = xs[..] }", "fn List.add[T](xs List[T], b Box) {}", "fn List.add(xs List[int], b Box) { b.all[0] = xs[..] 1 }", "func List.add(xs List[int], b Box) {}", "func (xs List[int]) add(b Box) {}",
                       'import "boxes"'):
            for use in ("xs.push(7)\n    xs.add(b)", "xs.push(7); println(1); xs.add(b)"):
                found = [item for item in self.errors(program(method, use)) if item["message"].startswith("a variable")]
                self.assertEqual([(item["message"], "suggest" in item) for item in found], [(kept, False)], method)
        # The name in any header counts, whatever stands around it.
        for method in ("fn List.add /* c */ (xs List[int], b Box) { b.all[0] = xs[..] }", "fn List.add // c\n(xs List[int], b Box) { b.all[0] = xs[..] }", "fn List[T].add(xs List[T], b Box) {}", "fn List<T>.add(xs List[int], b Box) {}", "fn List::add(xs List[int], b Box) {}",
                       "fn list.add(xs List[int], b Box) {}", "fn\nList\n.\nadd\n(xs List[int], b Box) {}", "fn List{T}.add(xs List[int], b Box) {}", "fn Box.add(b Box, n int) {}", "fn (m {}) add(b Box) {}", "fn (s Map[struct{}]) add(b Box) {}", "fn (f () => int) add(b Box) {}",
                       "int List.add(List xs, Box b) {}", "override List.add(xs List[int], b Box) {}"):
            self.assertIn((kept, False), [(item["message"], "suggest" in item) for item in self.errors(program(method, "xs.push(7)\n    xs.add(b)"))], method)
        # Another name, and the name in a string, a comment or a body, change nothing.
        for method in ("", "struct Bag { n int }\nfn Bag.free(b *Bag, n int) {}", "fn List.keep(xs List[int]) {}", "// fn List.add(", 'import "std/list"', "fn List.Push(xs List[int]) {}", 'fn f() { println("fn List.push(") }', "fn f(ys *List[int]) { ys.push(1) }",
                       *(f"fn f(ys *List[int]) {{\n    let {word} = 1\n    ys.push({word})\n}}" for word in ("method", "def", "void", "func", "fun", "function")), "struct S {\n    method int\n    push int\n}", "enum E {\n    One\n    push(n int)\n}"):
            self.assertEqual(self.first(program(method, "xs.push(7)\n    println(xs)"))["suggest"]["edits"][0]["text"], "own xs List[int] = List.new()", method)
        self.assertIn("Write own set Map[str, int] = Map.new()", self.first('own set Map[str, int]\nset.set("Ada", 36)\nprintln(set)\n')["message"])
        # A free of the program can free nothing.
        for use in ("s.free()", "free(s)", "println(s)"):
            self.assertNotIn("suggest", self.first('fn str.free(x str) {}\nlet name = "bob"\nlet s = name.toUpperCase()\n' + use + "\n"))
        with tempfile.TemporaryDirectory() as folder:
            bad, seen = hints.claim_failures(str(PYLOS), folder, step=59)
            wrong, headers = hints.header_failures(str(PYLOS), folder, step=149)
        self.assertEqual(bad + wrong, [])
        self.assertGreater(seen["choice"], 100)
        self.assertGreater(headers["choice"], 50)

    def errors(self, code):
        """Every error that check reports for a program."""
        self.source.write_text(code)
        return json.loads(self.invoke("check", "--json", "main.pylos", status=1).stdout)["diagnostics"]

    def test_a_hint_names_a_place_only_where_the_same_condition_holds(self):
        without = "str has no method 'toUpperCase'. ws[0].to_upper makes it in new memory, which something has to free after the last use"
        for code in ("let yes = len(ws) > 0 and\n    len(ws[0].toUpperCase()) > 0\n", "let yes = len(ws) == 0 or\n    len(ws[0].toUpperCase()) > 0\n", "let yes = len(ws) > 1 and\n    len(ws) > 0 and\n    len(ws[0].toUpperCase()) > 0\n",
                     "let n = if len(ws) > 0 {\n    len(ws[0].toUpperCase())\n} else { 0 }\n", "let n = match len(ws) {\n    0 => 0,\n    _ => len(ws[0].toUpperCase())\n}\n", "match len(ws) {\n    0 => {},\n    _ => println(ws[0].toUpperCase())\n}\n",
                     "fn f(ws []str) -> int => len(ws[0].toUpperCase())\n", "fn f(ws []str) -> int =>\n    len(ws[0].toUpperCase())\n"):
            self.assertEqual(self.first("let ws []str = []\n" + code)["message"], without, code)
        # A statement over several lines has one place, before its first line.
        self.assertTrue(self.first('let s = "a"\nlet n = 1 +\n    2 +\n    len(s.toUpperCase())\n')["message"].endswith("Write own t = s.to_upper() in a line before this statement, and t here"))
        # A line would run before a call that stands before the value.
        for code in ("println(rename(&s), s.toUpperCase())", "let n = len(s) + len(s.toUpperCase())", "println(s, again(&s).toUpperCase())"):
            message = self.first('fn rename(p *str) -> int { *p = "b"; return 1 }\nfn again(p *str) -> str => *p\nvar s = "a"\n' + code + "\n")["message"]
            self.assertNotIn("Write own", message)
            self.assertTrue(message.endswith("in new memory, which something has to free after the last use"), message)
        with tempfile.TemporaryDirectory() as folder:
            bad, seen = hints.place_failures(str(PYLOS), folder, step=9)
            wrong, many = hints.many_place_failures(str(PYLOS), folder, step=11)
        self.assertEqual(bad + wrong, [])
        self.assertGreater(seen["followed"], 8)
        self.assertGreater(many["followed"], 40)

    def test_messages_after_the_first_name_a_place_and_a_name_of_their_own(self):
        def messages(body):
            return [item["message"].split("'. ")[1] for item in self.errors("fn main() {\n    var name = \"bob\"\n    " + body + "\n}\n")]
        without = "name.to_lower makes it in new memory, which something has to free after the last use"
        first = "Write own t = name.to_upper() in a line before this one, and t here"
        # The first statement was taken out of the text that is checked, and still stands there.
        self.assertEqual(messages("println(name.toUpperCase()); println(name.toLowerCase())"), [first, "Write own t2 = name.to_lower() before this statement, and t2 here"])
        self.assertEqual(messages("if len(name.toUpperCase()) > 9 {\n    } else if len(name.toLowerCase()) > 0 { println(1) }"), [first, without])
        # The name is one that the function does not have, before or after.
        self.assertEqual(messages("println(name.toUpperCase())\n    let t = 1\n    println(t)"), [first.replace("own t", "own t2").replace("and t ", "and t2 ")])
        self.assertEqual(messages("println(name.toUpperCase())\n}\nfn f(t str) {\n    println(t.toUpperCase())"), [first, "Write own t2 = t.to_upper() in a line before this one, and t2 here"])

    def test_new_memory_on_the_way_gets_a_name_of_its_own(self):
        for code, message, right in (
            ("println(concat(v).toUpperCase())", "Write own made = concat(v) and own t = made.to_upper() in a line before this one, and t here", "own made = concat(v)\nown t = made.to_upper()\nprintln(t)"),
            ("let x = concat(v).toUpperCase()\nprintln(x)", "Write own made = concat(v) and own x = made.to_upper()", "own made = concat(v)\nown x = made.to_upper()\nprintln(x)"),
            ("println(again(name).toUpperCase())", "again(name) can be new memory too. Then it needs a name of its own and a free. again(name).to_upper makes it in new memory, which something has to free after the last use", "own a = again(name)\nown t = a.to_upper()\nprintln(t)"),
            # This one surely gives a part of what it takes.
            ("println(part(name).toUpperCase())", "Write own t = part(name).to_upper() in a line before this one, and t here", "own t = part(name).to_upper()\nprintln(t)"),
            ("let x = concat(v) + concat(v)\nprintln(x)", "concat(v) is new memory too, and needs a name of its own and a free. concat makes it in new memory, which something has to free after the last use", "own a = concat(v)\nown x = concat(a, a)\nprintln(x)")):
            start = 'fn again(s str) -> str => concat(s)\nfn part(s str) -> str => s\nlet v = 5\nlet name = "a"\n'
            found = self.first(start + code + "\n")
            self.assertTrue(found["message"].endswith(". " + message), found["message"])
            self.assertNotIn("suggest", found)
            self.source.write_text(start + right + "\n")
            self.assertEqual(self.invoke("run", "--leaks", "main.pylos").stderr, b"")

    def test_new_memory_that_a_value_keeps_gets_no_own(self):
        # The list keeps what concat made, so an own for it would free it twice or too early.
        for start, message, after in (
            ("fn main() {\n    var xs List[str] = [concat(\"a\", \"b\")]\n    defer xs.free()\n    defer free_all(xs[..])\n    println(xs[0])\n}\n", "Write var xs List[str] = List.from([concat(\"a\", \"b\")])", "var xs List[str] = List.from([concat(\"a\", \"b\")])"),
            ("fn main() {\n    own xs = made()\n    defer free_all(xs[..])\n    println(xs[0])\n}\nfn made() -> List[str] {\n    var xs List[str] = [concat(\"a\", \"b\")]\n    return xs\n}\n",
             "Write xs List[str] = List.from([concat(\"a\", \"b\")]). Put own before it if nothing needs it after this block, or var if something keeps it and has to free it later", "var xs List[str] = List.from([concat(\"a\", \"b\")])")):
            self.assertTrue(self.first(start)["message"].endswith(". " + message))
            self.source.write_text(start.replace('var xs List[str] = [concat("a", "b")]', after))
            result = self.invoke("run", "--leaks", "main.pylos")
            self.assertEqual((result.stdout, result.stderr), (b"ab\n", b""))
        # Only a function of the library that writes a new str surely keeps nothing.
        for code in ("concat(v).toUpperCase()", "concat(v).toLowerCase()", 'concat(v) + "a"', '[concat(v), "a"].join(",")', "concat(v)[0..1].toUpperCase()"):
            self.assertIn("own made = concat(v) and ", self.first(f"let v = 5\nlet x = {code}\nprintln(x)\n")["message"])
        with tempfile.TemporaryDirectory() as folder:
            bad, seen = hints.inner_failures(str(PYLOS), folder, step=29)
        self.assertEqual(bad, [])
        self.assertGreater(seen["two lines"], 5)

    def test_a_hint_says_where_a_line_belongs(self):
        for code, place in (
            ('let s = "a"\nprintln(s.upper())\n', "in a line before this one"),
            ('let xs []str = []\nif len(xs) > 0 { println(xs[0].upper()) }\n', "before this statement, inside the same { }"),
            ('let o ?str = "a"\nif let v = o { println(v.upper()) }\n', "before this statement, inside the same { }"),
            ('fn f(s str) { println(s.upper()) }\nf("a")\n', "before this statement, inside the same { }"),
            ('let s = "a"\nprintln(1); println(s.upper())\n', "before this statement"),
            ('let s = "a"\nif s == "a" { println(1) }; println(s.upper())\n', "before this statement"),
            ('let s = "a"\n/* it\'s\n   don\'t */\nprintln(s.upper())\n', "in a line before this one")):
            self.assertRegex(self.first(code)["message"], r"Write own t = \S+\.to_upper\(\) " + re.escape(place) + ", and t here$")
        # A program function can give what is its own, or a part of something else.
        self.assertIn("Give get(r) a variable in a line before this one, with own if this block has to free it and with let if not. ",
                      self.first('struct R { parts []str }\nfn get(r R) -> []str => r.parts\nlet r = R { parts: [] }\nprintln(",".join(get(r)))\n')["message"])

    def test_a_method_of_the_program_counts_in_every_file(self):
        helper = "struct Box { all []List[int] }\nfn fill(b Box) {\n    var xs List[int]\n    xs.push(7)\n    xs.add(b)\n}\n"
        kept = "a variable needs a value. Write xs List[int] = List.new(). Put own before it if nothing needs it after this block, or var if something keeps it and has to free it later"
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "helper.pylos").write_text(helper)
            (root / "other.pylos").write_text("")
            # The last one is not read before the message.
            for start, method, message in (('import "helper"\n', "fn List.add(xs List[int], b Box) { b.all[0] = xs }\n", kept), ('import "helper"\n', "fn List.push(xs List[int] {}\n", kept),
                                           ('import "helper"\n', "fn List.other(xs List[int]) {}\n", "a variable needs a value. Write own xs List[int] = List.new()"), ('import "helper"\nimport "other"\n', "", kept)):
                (root / "main.pylos").write_text(start + method + "fn main() {}\n")
                result = subprocess.run([str(PYLOS), "check", "--json", str(root / "main.pylos")], capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=600)
                self.assertIn(message, [item["message"] for item in json.loads(result.stdout)["diagnostics"]])
            bad, seen = hints.file_failures(str(PYLOS), folder, step=17)
        self.assertEqual(bad, [])
        self.assertGreater(seen["choice"], 50)

    def test_nothing_with_an_effect_moves_over_what_is_read(self):
        start = """struct P { n int }
fn P.name(p *P) -> int { p.n += 10; return p.n }
fn bump(n *int) -> int { *n += 10; return *n }
fn mk(n *int) -> []int { *n += 10; let v = alloc(int, 1); v[0] = *n; return v }
fn text_of(a int, given str) -> int { println(a, " ", given); return 1 }
fn list_of(a int, v List[int]) {}
fn items_of(a int, v []int) {}
const LIMIT = 5
const SOME = [7, 8]
var count = 1
var p = P { n: 1 }
var xs = [3, 1, 2]
let words = ["a", "b"]
"""
        here = "in a line before this one"
        for earlier, value, message in (
            ("count", "bump(&count)", None), ("p.n", "p.name()", None), ("bump(&count)", "count", None), ("LIMIT", "bump(&count)", f"Write s = concat(bump(&count)) {here}, and s here"), ("1", "p.name()", f"Write s = concat(p.name()) {here}, and s here"),
            # What only reads can run before another read.
            ("count", "count", f"Write s = concat(count) {here}, and s here"), ("count", "words[len(words) - 1].toUpperCase()", f"Write t = words[len(words) - 1].to_upper() {here}, and t here")):
            said = self.first(f"{start}let j = text_of({earlier}, {value})\nprintln(j)\n")["message"]
            self.assertIn(message or "makes it in new memory, which something has to free after the last use", said)
            self.assertEqual("before this" in said, message is not None, said)
        for code, message in (
            ("list_of(count, mk(&count))", "Give mk(&count) a variable, with own"), ("list_of(LIMIT, mk(&count))", f"Give mk(&count) a variable {here}, with own"),
            ("items_of(xs[0], xs.sort())", "Write sort(xs[..]) as a statement of its own, and use xs after it"), ("items_of(1, xs.sort())", f"Write sort(xs[..]) {here}, and use xs here"),
            ("items_of(1, [2, 1].reverse())", "Give [2, 1] a variable xs, write reverse(xs[..]) as a statement of its own, and use xs after it"),
            ("items_of(bump(&count), SOME[..])", "'SOME' is a const. Copy it into a var"), ("println(1); items_of(count, SOME[..])", "Write var copy = SOME before this statement, and slice copy here")):
            self.assertIn(message, self.first(start + code + "\n")["message"])
        # The body of an arm has no line before it.
        for body, first in (("for x in ps() { x.n = 1 }", "First put { } around the loop and write var items = ps() before the loop. "), ("{ for x in ps() { x.n = 1 } }", "First write var items = ps() before the loop. ")):
            self.assertIn(first, self.first(f"struct P {{ n int }}\nfn ps() -> [1]P => [P {{ n: 1 }}]\nlet k = 1\nmatch k {{\n    1 => {body}\n    _ => {{}}\n}}\n")["message"])
        with tempfile.TemporaryDirectory() as folder:
            bad, seen = hints.order_failures(str(PYLOS), folder, step=149)
        self.assertEqual(bad, [])
        self.assertGreater(sum(count for outcome, count in seen.items() if outcome.endswith("followed")), 3)

    def test_hints_say_how_a_loop_can_change_what_it_is_over(self):
        with tempfile.TemporaryDirectory() as folder:
            bad, count = hints.loop_failures(str(PYLOS), folder, short=True)
        self.assertEqual(bad, [])
        self.assertGreater(count, 70)

    def test_hints_about_memory_can_be_followed(self):
        with tempfile.TemporaryDirectory() as folder:
            bad, seen, _ = hints.memory_failures(str(PYLOS), folder)
        self.assertEqual(bad, [])
        self.assertGreater(seen["followed"], 80)

    def test_an_optional_with_new_memory_names_who_frees_it(self):
        with tempfile.TemporaryDirectory() as folder:
            bad, count = hints.unwrap_failures(str(PYLOS), folder)
        self.assertEqual(bad, [])
        self.assertGreater(count, 9)

    def test_the_advice_of_pylos_doc_for_a_heap_works(self):
        shown = self.invoke("doc", "before").stdout.decode()
        for part in ("fn Task.before(a Task, b Task) -> bool => a.cost < b.cost", "sort, min, max, clamp and Heap ask it", "false for equal items"):
            self.assertIn(part, shown)
        self.assertIn(b"fn Largest.before(a Largest, b Largest) -> bool => a.n > b.n", self.invoke("doc", "std/heap", "Heap").stdout)
        self.assertIn(b"as in while own x = h.pop() {}.", self.invoke("doc", "Heap.free").stdout)
        self.script(shown + """struct Task { cost int }
struct ByTotal { totals Map[str, int] }
struct Largest { n uint }
fn Largest.before(a Largest, b Largest) -> bool => a.n > b.n
struct Named { cost int, name str }
fn Named.before(a Named, b Named) -> bool => a.cost < b.cost
fn Named.free(t *Named) { free(t.name) }
own totals Map[str, int] = Map.new()
totals.set("a", 2)
totals.set("b", 1)
var names = ["a", "b"]
sort_with(names[..], ByTotal { totals })
println(names, min(Task { cost: 2 }, Task { cost: 1 }))
own big Heap[Largest] = Heap.new()
for n in [5, 0, 9] { big.push(Largest { n: n as uint }) }
while let x = big.pop() { print(x.n, " ") }
own owners Heap[Named] = Heap.new()
owners.push(Named { cost: 1, name: concat("x") })
while own x = owners.pop() {}
own texts Heap[str] = Heap.new()
texts.push(concat("y"))
while own x = texts.pop() {}
""", b'["b", "a"]Task { cost: 1 }\n9 5 0 ')
        self.assertEqual(self.invoke("run", "--leaks", "main.pylos").stderr, b"")

    def test_whole_values_reach_every_stream(self):
        self.source.write_text("""struct P { x int, tags []str }
fn stop(p P) -> int { panic("bad ", p, [1]) }
var tags = ["a", "b"]
let p = P { x: 1, tags: tags[..] }
print(p, " ")
println([p], "x".find("y"))
eprintln(p)
let many = alloc(int, 300)
println(many)
if len(many) > 0 { free(many) }
match argc() {
    0 => die(p),
    1 => println(stop(p)),
    _ => println(p.tags, many)
}
""")
        shown = 'P { x: 1, tags: ["a", "b"] }'
        out = f"{shown} [{shown}]none\n[{', '.join('0' * 300)}]\n"
        for count, report in ((0, f"{shown}\n"), (1, f"main.pylos:2: panic: bad {shown}[1]\n"), (2, "main.pylos:14: runtime error: use of freed memory\n")):
            for mode in ([], ["run", "--sanitize"], ["run", "--release"]):
                if count < 2 or not mode:
                    with self.subTest(count=count, mode=mode):
                        result = self.invoke(*mode, "main.pylos", *"ab"[:count], status=1)
                        self.assertEqual(result.stdout.decode(), out)
                        self.assertTrue(result.stderr.decode().startswith(f"{shown}\n{report}"), result.stderr)

    def test_values_without_text_cannot_be_printed(self):
        for code, message in (
            ("fn f() {}\nlet t = spawn f()\nprintln(t)", "cannot print thread. It has no text. Wait for it with join"),
            ("struct J { id int, w []thread }\nfn f(j ?J) { println(j) }", "cannot print ?J. Its part 'w' is a thread, which has no text"),
            ("let c ?byte = none\nprintln(c)", "a byte is a character or a number, and this one may be none. Unwrap it first"),
            ("panic()", "'panic' expects at least one value"),
            ("let c = \"a\"[0]\npanic(c)", "c is a character or a number"),
        ):
            with self.subTest(code=code):
                self.check(code, message)

    def test_only_a_program_that_prints_whole_values_has_code_for_them(self):
        self.source.write_text('struct P { x int }\nenum E { A(x int), B }\nlet p = P { x: 1 }\nlet e = E.B\nprintln(p.x, e == E.B)\nassert(p == p)\n')
        self.assertNotIn(b"py_around", self.invoke("emit-c", "main.pylos").stdout)

    def test_a_record_pattern_written_twice_is_rejected(self):
        text = "enum C { R, G }\nstruct In { s str, f float }\nstruct P { a int, b bool, c C, i In, p *int }\nvar n = 1\nlet p = P { a: 1, .. }\n"
        for one, two in (("P { a: 1, .. }", 'P { i: In { s: "", f: 0.0 }, p: null, c: C.R, b: false, a: 1 }'), ("P { a: -1, .. }", "P { a: -1, i: In { .. }, .. }"),
                         ('P { i: In { s: "x\\n", .. }, .. }', '(P { i: In { s: "x\\x0a", .. }, .. })'), ("P { c: C.G, .. }", "P { c: C.G, b: false, .. }")):
            for code in (f"match p {{ {one} => {{}}, {two} => {{}}, _ => {{}} }}", f"println(match p {{ {one}, {two} => 1, _ => 2 }})"):
                with self.subTest(code=code):
                    self.check(text + code, "duplicate match pattern")
        for two in ("P { a: 2, .. }", "P { a: -1, .. }", "P { a: 1, b: true, .. }", "P { a: 1, c: C.G, .. }", 'P { a: 1, i: In { s: "x", .. }, .. }',
                    "P { a: n, .. }", "P { a: 1, p: &n, .. }", "P { a: 1, i: In { f: -0.0, .. }, .. }", "p"):
            with self.subTest(two=two):
                self.check(text + f"match p {{ P {{ a: 1, .. }} => {{}}, {two} => {{}}, _ => {{}} }}")
        self.check(text + "match p { P { a: n, .. } => {}, P { a: n, .. } => {}, _ => {} }")

    def test_a_record_in_a_header_needs_parentheses(self):
        text = "struct P { x int, y int }\nstruct Bag[T] { c T }\nlet x = 1\nlet y = 2\nlet p = P { x, y }\n"
        for code, name in (("for i, e in Bag { c } {\n}", "Bag"), ("if P { x: 1 } == p {\n}", "P"), ("if p == P { x: 1, y: 2 } {}", "P"),
                           ("if p == P { x, y } {}", "P"), ("if p == P { x, .. } {}", "P"), ("while P { .. } == p {}", "P"), ("if P { x }.x == 1 {}", "P"),
                           ("match P { x: 1 } { _ => {} }", "P"), ("let z = match P { x, y }.x { _ => 1 }", "P"), ("match P { x }.x { _ => {} }", "P"),
                           ("if x == 1 {} else if P {\n    x: 1\n} == p {}", "P"), ("for i in 0..P { x: 1 }.x {}", "P"), ("if Bag[int] { c: 1 }.c == 1 {}", "Bag")):
            with self.subTest(code=code):
                self.check(text + code, f"a record in the header of if, while, for or match needs parentheses, as in ({name} {{ ... }})")
        for code, error in (("const N = 1\nif x == N { return } x", "expected a newline"), ("enum K { A }\nif K.A == K.A { x: 1 }", "expected a newline"),
                            ("if x == y { x: 1 }", "expected a newline")):
            self.check(text + code, error)
        # A constant before the body is no record, whatever the body starts with.
        head = "const MAX = 3\nvar a = 1\nvar b = 2\n"
        for start in ("if a < MAX", "if a == 1 {} else if a < MAX", "while a < MAX", "for i in 0..MAX", "match MAX"):
            for line, column in (("a, b = b, a", 6), ("a: int = 1", 6), ("a: 1", 6), ("a: b = 1", 6), ("..", 5), ("a, b", 6), ("a: println(1)", 6)):
                for end in ("}", "} == 1", "}\nif a == 1 {}"):
                    with self.subTest(start=start, line=line, end=end):
                        found = self.check(f"{head}{start} {{\n    {line}\n{end}",
                                           "there are no tuples" if " = b, a" in line and start != "match MAX" else "expected")
                        self.assertNotIn("record", found["message"])
                        self.assertEqual(found["line"], 5)
                        if start != "match MAX":
                            self.assertEqual(found["column"], column)

    def test_char_gives_the_text_of_a_byte(self):
        self.source.write_text("""import "std/text"
struct Name { first str }
fn initial(s str) -> str => char(s[0])
fn mark(good bool) -> str => match good { true => char('+'), _ => "none" }
var all = Builder.new()
for i in 0..256 { all.add(char(i as byte)) }
assert(len(all) == 256)
for i, c in all.view() { assert(c as int == i and len(char(c)) == 1) }
all.free()
let n = Name { first: initial("Ada") }
var last = ""
for c in "a-\\xcf\\x80" { last = char(c) }
arena { last = char('z') }
println(n.first, initial("Bo"), pad(char('c'), 3), char(65), mark(true), last, char(' ') == " ")
""")
        for modes in ([], ["run", "--release"], ["run", "--sanitize"], ["run", "--leaks"]):
            with self.subTest(modes=modes):
                self.assertEqual(self.invoke(*modes, "main.pylos").stdout, b"AB  cA+ztrue\n")
        for code, rule in (("free(char('a'))", "cannot free borrowed storage"), ('char("a")', "expected byte, found str"),
                           ("let n = 65\nlet s = char(n)", "expected byte, found int"), ("let s = char(300)", "out of range for byte"),
                           ("own s = char('a')", "char('a')"), ("fn f() -> str => char('a')\nown s = f()", "f()"),
                           ("let s = char()", "'char' expects 1 argument, got 0"), ("let s = chr(65)", "Write char(65)"),
                           ('let n = ord("a")', 'Write "a"[0] as int')):
            with self.subTest(code=code):
                self.check(code, rule)
        # Every one of these ran in 1.0.
        for code, out in (("fn char(n int) -> int => n + 1\nprintln(char(1))", b"2\n"), ("struct char { n int }\nprintln(char { n: 2 }.n)", b"2\n"),
                          ("let char = \"ab\"[0]\nfor char in 0..1 { print(char) }\nprintln(char as int)", b"097\n"),
                          ("fn char(c byte) -> str => concat(c as int)\nown s = char('a')\nprintln(s)", b"97\n")):
            with self.subTest(code=code):
                self.script(code, out)
        (self.root / "chars.pylos").write_text("fn char(n int) -> int => n * 2\n")
        self.script('import "chars"\nprintln(char(4))', b"8\n")

    def test_arg_takes_a_default(self):
        self.source.write_text("""fn mode(fallback str) -> str => arg(1, fallback)
own word = concat("w", 1)
let first = arg(0, word)
println(first, " ", mode("fast"), " ", arg(-1, "no"), " ", len(arg(2, "")))
""")
        for modes in ([], ["run", "--release"], ["run", "--sanitize"], ["run", "--leaks"]):
            for args, out in (([], b"w1 fast no 0\n"), (["a"], b"a fast no 0\n"), (["", "\u03c0", "xyz"], b" \xcf\x80 no 3\n")):
                with self.subTest(modes=modes, args=args):
                    self.assertEqual(self.invoke(*modes, "main.pylos", *args).stdout, out)
        for code, rule in (("let s = arg()", "'arg' expects 1 or 2 arguments, got 0"), ('let s = arg(0, "a", "b")', "'arg' expects 1 or 2 arguments, got 3"),
                           ("let n = arg(0, 5)", "expected str, found int"), ('let s = arg("a", "b")', "expected int, found str"),
                           ('own s = arg(0, "a")', "this one is borrowed"), ('own s = arg(0, concat("a"))', "this one is borrowed"),
                           ('free(arg(0, "a"))', "cannot free borrowed storage"),
                           ('fn f() -> str {\n    own s = concat("a")\n    return arg(0, s)\n}', "this refers to 's', which is freed here"),
                           ('fn f() -> str { arena { return arg(0, concat("a")) } }', "cannot return memory of the arena"),
                           ('fn f(s str) -> str => arg(0, s)\nfn g() -> str {\n    own s = concat("a")\n    return f(s)\n}', "this refers to 's', which is freed here"),
                           ("fn f() -> str {\n    var a = [65 as byte]\n    return arg(0, text(a[..]))\n}", "local")):
            with self.subTest(code=code):
                self.check(code, rule)
        # With a default, the result is that or an argument, so nothing about it is certain.
        for code in ('let s = arg(1, concat("ab"))\nprintln(s)\nfree(s)', 'free(arg(1, concat("ab")))',
                     'fn f(s str) -> str => arg(1, s)\nlet s = concat("ab")\nlet t = f(s)\nfree(s)\nif argc() > 1 { println(t) }',
                     'fn f(s str) -> str => arg(1, s)\nlet s = f(concat("ab"))\nfree(s)'):
            with self.subTest(code=code):
                self.check(code)
        self.source.write_text('let s = arg(1, concat("ab"))\nprintln(s)\nfree(s)\n')
        self.assertEqual(self.invoke("run", "--leaks", "main.pylos").stdout, b"ab\n")

    def test_exit_ends_the_program_with_a_status(self):
        self.source.write_text("""fn main() -> int {
    defer println("deferred")
    own s = concat("held", argc())
    print(s)
    let n = arg(0).to_int() else exit(9)
    if n == 1 { return 1 }
    println(match n { 2 => "two", _ => exit(n) })
    exit(0)
}
""")
        outside = "main.pylos:7: runtime error: exit status 256 is outside 0..=255"
        for mode in ([], ["run", "--release"], ["run", "--checked"], ["run", "--sanitize"], ["run", "--leaks"]):
            for given, out, error, status in (("x", "held1", "", 9), ("1", "held1deferred\n", "", 1), ("2", "held1two\n", "", 0),
                                              ("255", "held1", "", 255), ("256", "held1", outside, 1), ("-1", "held1", "exit status -1 is outside", 1)):
                with self.subTest(mode=mode, given=given):
                    result = self.invoke(*mode, "main.pylos", given, status=status)
                    self.assertEqual(result.stdout.decode(), out)
                    self.assertIn(error, result.stderr.decode())
                    self.assertEqual(error == "", result.stderr == b"")
        # What it wrote counts, as at the end of main.
        if os.path.exists("/dev/full"):
            self.source.write_text('print("x")\nexit(0)')
            with open("/dev/full", "wb") as full:
                result = subprocess.run([PYLOS, "main.pylos"], cwd=self.root, stdout=full, stderr=subprocess.PIPE,
                                        env={**os.environ, "PYLOS_CACHE": str(self.cache.parent)}, timeout=45)
            self.assertEqual((result.returncode, result.stderr), (1, b"cannot write standard output\n"))
        self.check("exit(1)\nprintln(1)", "unreachable statement")
        self.check("let x = exit(1)", "expected a value, found void")
        self.check('let x = "1".to_int()\nx else exit(1)', "needs a use for the value, as in let x = value else exit(...)")
        # C's own function has another parameter, and a program that declares it keeps it.
        self.source.write_text("""extern fn exit(status i32)
fn fail(code int) -> int {
    exit(code as i32)
    return 0
}
let x = if argc() == 0 { fail(300) } else { 1 }
println(x)
""")
        self.assertEqual(self.invoke("main.pylos", status=300 % 256).stdout, b"")

    def test_a_call_of_a_function_that_never_returns_needs_no_return(self):
        self.source.write_text("""struct P { at int }
fn fail(code int, line int, msg str) {
    eprintln(line, ": ", msg)
    exit(code)
}
fn P.lex_error(p *P, msg str) {
    if p.at > 3 {
        fail(4, p.at, msg)
    } else {
        match msg {
            "x" => panic("x")
            _ => { fail(3, p.at, msg) }
        }
    }
}
fn P.short(p *P) => p.lex_error("short")
fn stop[T](x T) { die("stop ", x) }
fn kind(p *P, c int) -> int {
    if c == 1 { return 10 }
    p.short()
}
fn pick(p *P, c int) -> str => match c { 1 => "one", _ => p.lex_error("pick") }
fn need(p *P, x ?int) -> int {
    let a = x else fail(9, 1, "none")
    let b = x else { p.short() }
    return a + b
}
fn either(x ?int) -> int => x else stop(x)
// 1.0 needed a return after such a call, so it can stay.
fn old(p *P, c int) -> int {
    if c == 1 { return 1 }
    if p.at == 0 { p.short() } else { fail(1, 1, "old") }
    return 0
}
var p = P { at: 0 }
print(kind(&p, 1), pick(&p, 1), need(&p, 1), either(1), old(&p, 1))
match arg(0) {
    "kind" => println(kind(&p, 2))
    "pick" => println(pick(&p, 2))
    "need" => println(need(&p, none))
    "either" => println(either(none))
    "old" => println(old(&p, 2))
    _ => println(if argc() == 1 { "" } else { fail(1, 1, "many") })
}
""")
        for mode in ([], ["run", "--release"], ["run", "--sanitize"], ["run", "--leaks"]):
            for given, error, status in (("kind", "0: short\n", 3), ("pick", "0: pick\n", 3), ("need", "1: none\n", 9),
                                         ("either", "stop none\n", 1), ("old", "0: short\n", 3), ("end", "", 0)):
                with self.subTest(mode=mode, given=given):
                    result = self.invoke(*mode, "main.pylos", given, status=status)
                    self.assertEqual((result.stdout.decode(), result.stderr.decode()), ("10one211" + "\n" * (status == 0), error))
        self.invoke("emit-c", "main.pylos", "-o", "main.c")
        for level in ("-O0", "-O2"):
            command = [*os.environ.get("CC", "cc").split(), "-std=gnu11", level, "-Werror=uninitialized", "-Werror=return-type", "-Wall", "-c", "main.c", "-o", "main.o"]
            result = subprocess.run(command, cwd=self.root, capture_output=True, text=True, check=True)
            self.assertNotIn("uninitialized", result.stderr)
        self.check(self.source.read_text())
        for body in ("println(n)", "if n > 0 { return }\n    exit(1)", "if n > 0 { exit(1) }", "while true { exit(1) }", "f(n - 1)",
                     "for _ in 0..n { exit(1) }", "match n { 1 => exit(1), _ => println(n) }", "spawn g(n)", "defer exit(1)",
                     "if n > 0 { exit(1) } else { return }"):
            with self.subTest(body=body):
                self.check(f"fn g(n int) {{ exit(n) }}\nfn f(n int) {{\n    {body}\n}}\nfn h() -> int {{\n    f(1)\n}}", "'h' must return int on every path")
        # A method counts by its type, and one with a result does not count at all.
        self.check("struct A {}\nstruct B {}\nfn A.fail(a A) { exit(1) }\nfn B.fail(b B) {}\nfn h() -> int {\n    A {}.fail()\n}")
        self.check("struct A {}\nstruct B {}\nfn A.fail(a A) { exit(1) }\nfn B.fail(b B) {}\nfn h() -> int {\n    B {}.fail()\n}", "'h' must return int")
        self.check("fn f() -> int { exit(1) }\nfn h() -> int {\n    let _ = f()\n}", "'h' must return int")
        # So it does inside such a function, whatever else has a method of that name, also in the library.
        types = "struct L { n int }\nstruct Log { l L, p *L }\nfn L.add(l *L) { exit(3) }\nfn L.new() -> L => L { n: 1 }\nfn L.stop(code int) { exit(code) }\n"
        user = "\nfn h(x int) -> int {\n    if x > 0 { return x }\n    var log Log = Log { l: L.new(), .. }\n    f(&log)\n}\n"
        others = "struct M { n int }\nfn M.add(m M) { println(m.n) }\nfn M.stop(code int) {}\nvar b = Builder.new()\nb.add(\"x\")\nb.free()\nlet xs List[int] = List.new()\n"
        for body, ends in (("log.l.add()", True), ("log.p.add()", True), ("var l = L.new()\nl.add()", True), ("var l = L { n: 2 }\nl.add()", True),
                           ("L.stop(2)", True), ("let p = &log.l\np.add()", True), ("var l L = L { n: 2 }\n{ l.add() }", True),
                           # Which of the two it is takes more than the declarations.
                           ("{\nlet log = M { n: 1 }\nlog.add()\n}", False), ("for log in [M { n: 1 }] { log.add() }\nlog.l.add()", True)):
            source = f"{types}fn f(log *Log) {{\n{body}\n}}{user}"
            if "M {" in body:
                source += "struct M { n int }\nfn M.add(m M) {}\n"
            for extra in ("", others.replace("struct M { n int }\nfn M.add(m M) { println(m.n) }\n", "") if "M {" in body else others):
                with self.subTest(body=body, extra=extra):
                    if ends:
                        self.check(source + extra)
                    else:
                        self.check(source + extra, "'h' must return int")
        # The receiver is what the name means at the call, not what it means elsewhere in the function.
        types = """struct Q { n int }
struct R { n int }
struct HQ { m Q }
struct HR { m R }
fn Q.stop(q Q) { exit(3) }
fn R.stop(r R) { println("returns") }
fn Q.free(q *Q) {}
fn R.free(r *R) {}
fn q() -> Q => Q { n: 1 }
fn r() -> R => R { n: 1 }
fn some_q() -> ?Q => q()
fn some_r() -> ?R => r()
"""
        const, h, param = "const x = R { n: 0 }\n", "const x = HR { m: R { n: 0 } }\n", "fn outer(x R)"
        for before, head, body, ends in (
                (const, "", "x.stop()\nif argc() > 9 {\nlet x = q()\nprintln(x.n)\n}", False),
                (const, "", "for i in 0..0 {\nvar x Q = q()\nprintln(x.n)\n}\nx.stop()", False),
                (const, "", "let y = x\ny.stop()\nif argc() > 9 {\nlet x = q()\nprintln(x.n)\n}", False),
                (const, "", "x.stop()\nlet x = q()\nprintln(x.n)", False),
                (const, "", "if let x = some_q() {\nprintln(x.n)\n}\nx.stop()", False),
                (const, "", "if own x = some_q() {\nprintln(x.n)\n} else {\nprintln(1)\n}\nx.stop()", False),
                (const, "", "while let x = some_q() {\nprintln(x.n)\nbreak\n}\nx.stop()", False),
                (const, "", "for x in [q()] {\nprintln(x.n)\n}\nx.stop()", False),
                (const, "", "for i, x in [q()] {\nprintln(x.n)\n}\nx.stop()", False),
                (const, "", "arena {\nlet x = q()\nprintln(x.n)\n}\nx.stop()", False),
                (const, "", "match argc() {\n0 => println(0)\n_ => {\nlet x = q()\nprintln(x.n)\n}\n}\nx.stop()", False),
                (h, "", "x.m.stop()\nif argc() > 9 {\nlet x = HQ { m: q() }\nprintln(x.m.n)\n}", False),
                ("struct x { n int }\nfn x.stop() { println(1) }\n", "", "x.stop()\nif argc() > 9 {\nlet x = q()\nprintln(x.n)\n}", False),
                ("struct x { n int }\nfn x.stop() { exit(3) }\n", "", "if argc() > 9 {\nlet x = r()\nprintln(x.n)\n}\nx.stop()", True),
                (const, "", "let x = q()\nx.stop()", True),
                ("", param, "x.stop()\nif argc() > 9 {\nlet x = q()\nprintln(x.n)\n}", False),
                ("", param, "if argc() < 9 {\nlet x = q()\nx.stop()\n} else {\nx.stop()\n}", False),
                ("", param, "{\nlet x = q()\nx.stop()\n}", True),
                ("", param, "if let x = some_q() { x.stop() } else { die(1) }", False),
                ("", "fn outer(x Q)", "x.stop()\nif argc() > 9 {\nlet x = r()\nx.stop()\n}", True),
                ("", "fn outer(x Q)", "{\nlet x = r()\nx.stop()\n}", False),
                ("", "fn outer(x Q)", "if let x = some_r() { x.stop() } else { x.stop() }", False),
                ("", "fn outer(x Q)", "while let x = some_r() {\nx.stop()\nbreak\n}\nx.stop()", True),
                ("", "", "if argc() > 9 {\nlet x = q()\nx.stop()\n} else {\nown x = q()\nx.stop()\n}", True),
                ("", "", "if argc() > 9 {\nlet x = q()\nx.stop()\n} else {\nlet x = r()\nx.stop()\n}", False),
                ("", "", "let x = some_q() else q()\nx.stop()", False)):
            call = {"": "outer()", param: "outer(r())"}.get(head, "outer(q())")
            source = f"{types}{before}{head or 'fn outer()'} {{\n{body}\n}}\nfn f() -> int {{\n{call}\n}}\nprintln(\"got \", f())\n"
            with self.subTest(before=before, head=head, body=body):
                if not ends:
                    self.check(source, "'f' must return int on every path")
                    continue
                self.source.write_text(source)
                self.assertEqual(self.invoke("main.pylos", status=3).stderr, b"")
        # A type has its methods under each of its names, and a chain of variables can be long.
        for name, other, one in (("int", "i64", "1"), ("byte", "u8", "1"), ("uint", "u64", "1"), ("float", "f64", "1.0")):
            for declared, used in ((name, other), (other, name), (other, other)):
                for body in (f"let x {used} = {one}\nx.stop()", f"var x {used} = {one}\nlet y = &x\ny.stop()", f"{used}.stop({one})"):
                    self.check(f"fn {declared}.stop(v {declared}) {{ exit(3) }}\nfn outer() {{\n{body}\n}}\nfn f() -> int {{ outer() }}")
                self.check(f"fn {declared}.stop(v {declared}) {{ println(\"returns\") }}\nfn outer() {{\nlet x {used} = {one}\nx.stop()\n}}\nfn f() -> int {{ outer() }}", "'f' must return int")
            self.source.write_text(f"fn {other}.stop(v {other}) {{ exit(3) }}\nfn outer(x {other}) {{ x.stop() }}\nfn f() -> int {{ outer({one}) }}\nprintln(\"got \", f())\n")
            self.invoke("main.pylos", status=3)
        self.check("fn u8.stop(v u8) { exit(3) }\nfn i64.stop(v i64) { println(v) }\nfn outer() {\nlet x i64 = 1\nx.stop()\n}\nfn f() -> int { outer() }", "'f' must return int")
        for first, ends in (("q()", True), ("r()", False), ("some_q() else q()", False)):
            chain = f"let v0 = {first}\n" + "".join(f"let v{i + 1} = v{i}\n" for i in range(3000))
            self.check(f"{types}fn outer() {{\n{chain}v3000.stop()\n}}\nfn f() -> int {{ outer() }}", None if ends else "'f' must return int")
        # Functions that call each other end or not in any order. Without a way to the end, they do not.
        circle = ["fn f(x int) -> int {\n    if x > 0 { return x }\n    a(0)\n}", "fn g(x int) -> int {\n    if x > 0 { return x }\n    b(0)\n}",
                  "fn a(n int) {\n    if n > 0 { b(n - 1) } else { die(\"a\") }\n    die(\"end\")\n}", "fn b(n int) { c(n) }", "fn c(n int) { a(n) }"]
        for order in itertools.permutations(circle):
            self.check("\n".join(order))
        for order in itertools.permutations(circle[:1] + ["fn a(n int) { b(n) }", "fn b(n int) { if n > 0 { a(n) } else { b(n + 1) } }"]):
            self.check("\n".join(order), "must return int on every path")
        # An error in the function that never returns does not make its calls wrong.
        self.check('fn fail(m str) { die(m, oops) }\nfn g() -> int { fail("a") }\nlet x = "1".to_int() else fail("b")\nprintln(x)', "unknown name 'oops'")
        # What it does before it ends still counts, as in 1.0.
        self.check("fn fail() { exit(1) }\nfn f(s str, c bool) -> int {\n    if c { fail() } else { fail() }\n    return len(s)\n}\nprintln(f(\"\", true))")

    def test_a_call_that_returns_against_what_was_found_stops_the_program(self):
        # Make the last function return in the C code, as if the compiler had been wrong about it.
        # Whatever way the function before it is left, the program stops there and says so.
        source = "struct Q { n int }\nfn Q.stop(q Q) {\n    exit(3)\n}\nfn q() -> Q => Q { n: 1 }\n"
        bodies = {
            "call": "{\nq().stop()\n}",
            "return": "{\nreturn q().stop()\n}",
            "body": "=> q().stop()",
            "if": "{\nif argc() > 9 { return q().stop() } else { return q().stop() }\n}",
            "else if": "{\nif argc() > 9 {\nq().stop()\n} else if argc() > 8 {\nreturn q().stop()\n} else {\nreturn q().stop()\n}\n}",
            "match": "{\nmatch argc() {\n0 => return q().stop()\n_ => q().stop()\n}\n}",
            "arm": "{\nmatch argc() {\n9 => q().stop()\n_ => return q().stop()\n}\n}",
            "arena": "{\narena {\nreturn q().stop()\n}\n}",
            "block": "{\n{\nreturn q().stop()\n}\n}",
            "defer": "{\ndefer println(\"deferred\")\nreturn q().stop()\n}",
            "own": "{\nown s = concat(\"a\", argc())\nprintln(len(s))\nreturn q().stop()\n}",
            "after a loop": "{\nfor i in 0..2 {\nif i > 5 { break }\n}\nreturn q().stop()\n}",
        }
        compilers = [cc for cc in ("gcc", "clang") if shutil.which(cc)] or os.environ.get("CC", "cc").split()[:1]
        for name, body in bodies.items():
            self.source.write_text(f"{source}fn w() {body}\nfn f() -> int {{\nw()\n}}\nprintln(\"got \", f())\n")
            self.invoke("main.pylos", status=3)
            self.invoke("emit-c", "main.pylos", "-o", "main.c")
            code = (self.root / "main.c").read_text()
            for never in re.findall(r"^_Noreturn static (void pyf_\w+\(.*?\));$", code, flags=re.M):
                start = code.index(f"static {never} {{\n")
                self.assertNotRegex(code[start:code.index("\n}\n\n", start)], r"\breturn\b")
            code, ends = re.subn(r"^exit\(.*\n(#line .*\n)*py_returned\(.*\n", "", code, flags=re.M)
            code, never = re.subn(r"^_Noreturn (static void pyf_\w*Q_stop\()", r"\1", code, flags=re.M)
            self.assertEqual((ends, never), (1, 1), code[-3000:])
            (self.root / "main.c").write_text(code)
            for cc in compilers:
                for level in ("-O0", "-O3"):
                    with self.subTest(name, cc=cc, level=level):
                        subprocess.run([cc, "-std=gnu11", level, "-w", "main.c", "-o", "wrong", "-lm", "-lpthread"], cwd=self.root, check=True)
                        result = subprocess.run([self.root / "wrong"], capture_output=True, text=True, timeout=20)
                        self.assertEqual(result.returncode, 1)
                        self.assertRegex(result.stderr, r"^main.pylos:\d+: runtime error: a call that never returns has returned\n$")

    def test_many_calls_and_variables_in_one_function_are_checked_in_time(self):
        # What a receiver means is found once for the whole function, not again for each call.
        types = "struct A { n int }\nstruct B { n int }\nfn A.stop(a A) { exit(3) }\nfn B.stop(b B) { println(b.n) }\n"
        count = 16000
        calls = "b.stop()\n" * count
        names = "".join(f"let x{i} = B {{ n: {i} }}\n" for i in range(count))
        both = "".join(f"let x{i} = b\nx{i}.stop()\n" for i in range(count))
        for name, body in (("calls", calls), ("names", names + "x0.stop()\n"), ("both", both)):
            with self.subTest(name):
                self.source.write_text(f"{types}fn f(b B) {{\n{body}}}\nf(B {{ n: 1 }})\n")
                before = resource.getrusage(resource.RUSAGE_CHILDREN).ru_utime
                self.invoke("check", "main.pylos")
                self.assertLess(resource.getrusage(resource.RUSAGE_CHILDREN).ru_utime - before, 3)

    def test_lines_of_a_file_are_read_one_at_a_time(self):
        self.source.write_text("""own lines = io_lines(arg(0)) else die("cannot read ", arg(0))
var bytes = 0
var count = 0
for line in lines {
    bytes += len(line)
    count += 1
    if count < 3 { println(line) }
    let _ = io_flush()
}
println(count, " ", bytes, " ", lines.failed())
""")
        self.assertEqual(self.invoke("run", "--leaks", "main.pylos", ".", status=1).stderr, b"cannot read .\n")
        self.invoke("build", "main.pylos", "-o", "build/main")
        # A pipe gives each line when it is there, and not when a buffer is full.
        with subprocess.Popen([self.root / "build/main", "/dev/stdin"], stdin=subprocess.PIPE, stdout=subprocess.PIPE) as run:
            for line in (b"one\n", b"two\n"):
                run.stdin.write(line)
                run.stdin.flush()
                self.assertEqual(run.stdout.readline(), line)
            run.stdin.close()
            self.assertEqual(run.stdout.read(), b"2 6 false\n")
        # The program takes less memory than its file. macOS has no such limit.
        if sys.platform == "linux":
            big = self.root / "big.txt"
            big.write_bytes(b"a line of text\n" * 5_000_000)
            limit = lambda: resource.setrlimit(resource.RLIMIT_AS, (40 << 20, 40 << 20))
            run = subprocess.run([self.root / "build/main", big], stdout=subprocess.PIPE, preexec_fn=limit)
            self.assertTrue(run.stdout.endswith(b"5000000 70000000 false\n"), run)
            big.unlink()
            # Reading this file fails after it opened.
            self.assertEqual(self.invoke("main.pylos", "/proc/self/mem").stdout, b"0 0 true\n")
        # A run stops at a line that was kept too long, also inside another value.
        (self.root / "two.txt").write_text("one\ntwo\n")
        for keep, use in (("var kept = \"\"", "kept = line"), ("own kept List[str] = List.new()", "kept.push(line)")):
            self.source.write_text(f"own lines = io_lines(arg(0)) else return\n{keep}\nfor line in lines {{ if len(kept) == 0 {{ {use} }} }}\nprintln(kept)")
            self.assertIn(b"runtime error: ", self.invoke("main.pylos", "two.txt", status=1).stderr)
        # The storage is not in an arena that ends before the reader.
        (self.root / "long.txt").write_text("a\n" * 9 + "b" * 200_000 + "\nc\n")
        self.source.write_text("""own lines = io_lines(arg(0)) else return
var bytes = 0
while true {
    arena {
        let line = lines.next() else break
        own shown = concat("<", line, ">")
        bytes += len(shown)
    }
}
arena {
    own inner = io_lines(arg(0)) else return
    for line in inner { bytes += len(line) }
}
println(bytes)
""")
        for flags in ((), ("--leaks",), ("--checked",), ("--release",), ("--sanitize",)):
            self.assertEqual(self.invoke("run", *flags, "main.pylos", "long.txt").stdout, b"400042\n")
        # A program that has these names keeps them.
        self.source.write_text("struct FileLines { n int }\nfn io_lines(n int) -> FileLines => FileLines { n: n }\nprintln(io_lines(3))")
        self.assertEqual(self.invoke("main.pylos").stdout, b"FileLines { n: 3 }\n")

    def test_a_program_can_have_its_own_text_functions(self):
        # Every one of these ran in 1.0.
        self.script("""import "std/text"
fn str.char_count(s str) -> str => "mine"
fn str.utf8_error(s str) -> int => 7
fn str.count(s str, part str) -> str => part
fn str.fields(s str) -> int => 3
fn fields(s str) -> int => 4
fn char_count(s str) -> int => 5
println("ab".count("b"), "a".char_count(), "x".utf8_error(), "a b".fields(), fields("x"), char_count("x"))
""", b"bmine7345\n")

    def test_a_program_can_have_its_own_die(self):
        # Every one of these ran in 1.0.
        for name in ("die", "exit"):
            self.script("""import "std/text"
struct Game { die int }
fn Game.die(g Game) -> int => g.die + 1
fn roll(die int) -> int => die * 2
let die = 3
let g = Game { die: 4 }
for die in 0..1 { print(die) }
println(roll(die), g.die, g.die())
""".replace("die", name), b"0645\n")
            self.script("""fn die(sides int) -> int => sides + 1
let n = "x".to_int() else die(5)
die(1)
println(n, match 2 { 1 => 0, _ => die(2) })
""".replace("die", name), b"63\n")
            self.check(f"fn {name}(n int) {{ println(n) }}\nfn f() -> int {{\n    {name}(1)\n}}", "'f' must return int on every path")
        own = 'import "std/text"\nfn die(sides int) -> int => sides + 1\n'
        self.script(own + 'let n = "x".to_int() else die(5)\nvar m = 0\nm = "x".to_int() else die(n)\n'
                    'die(1)\nprintln(n, m, "x".to_int() else die(1))', b"672\n")
        self.check(own + "fn f() -> int {\n    die(1)\n}", "return")
        for code, out in (("struct die { n int }\nlet d = die { n: 2 }\nprintln(d.n)", b"2\n"),
                          ("enum die { One, Two }\nprintln(die.Two)", b"Two\n"), ("const die = 6\nprintln(die)", b"6\n"),
                          ("fn die() -> int => 4\nlet a ?int = none\nlet x = (a else die())\nlet y = a else (a else die())\n"
                           "if (a else (die())) == 4 { println(x, y) }", b"44\n"),
                          ("fn die(n int) -> int => n + 1\nlet x = match 2 { 1 => 0, _ => die(2) }\nprintln(x)", b"3\n"),
                          ("fn die[T](x T) -> T => x\nprintln(die(8))", b"8\n")):
            self.script(code, out)
        # Its result is a default, so the advice for one holds in a header.
        for code in ("fn die() -> int => 4\n", 'import "dice"\n'):
            (self.root / "dice.pylos").write_text("fn die() -> int => 4\n")
            self.check(code + "let a ?int = none\nif a else die() == 4 {}", "parentheses")
        # An imported one comes first too, and a file that does not import it has the built-in.
        (self.root / "dice.pylos").write_text("fn die() -> int => 4\n")
        (self.root / "stop.pylos").write_text('fn stop() {\n    die("stopped")\n}\n')
        self.source.write_text('import "dice"\nimport "stop"\nprintln(die())\nstop()')
        result = self.invoke("main.pylos", status=1)
        self.assertEqual((result.stdout, result.stderr), (b"4\n", b"stopped\n"))

    def test_split_and_replace_need_a_text_to_look_for(self):
        for call, reason in (('for x in "ab".split("") {}', "panic: split needs a separator that is not empty"),
                             ('println("ab".count(""))', "panic: count needs a text to look for that is not empty"),
                             ('free("ab".replace("", "-"))', "panic: replace needs a text to look for that is not empty")):
            self.source.write_text('import "std/text"\n' + call)
            error = self.invoke("main.pylos", status=1).stderr.decode()
            self.assertTrue(error.startswith("main.pylos:2: " + reason), error)

    def test_json_calls_in_the_wrong_place_stop_the_program(self):
        for calls, reason in (
                ("w.object()\nw.add(1)", "a value in an object needs w.key() first"),
                ('w.object()\nw.key("a").array()\nw.key("b")', "w.key() belongs in an object"),
                ('w.object()\nw.key("a")\nw.end()', "w.end() after a key without a value"),
                ("w.end()", "w.end() without an open array or object"),
                ("w.add(1)\nw.add(2)", "the JSON already has its one value"),
                ("w.array()\nprintln(w.view())", "the JSON is not finished"),
                ("println(w.view())", "the JSON is not finished"),
                ("w.array()\nw.sort_keys()", "w.sort_keys() belongs before the first value"),
                ('let doc = json_parse("[")\nprintln(doc.root == Json.Null)', "JsonDoc.Error has no field 'root'")):
            with self.subTest(calls=calls):
                self.source.write_text('import "std/json"\nvar w = JsonWriter.new()\n' + calls)
                error = self.invoke("main.pylos", status=1).stderr.decode()
                self.assertRegex(error, rf"\Amain\.pylos:{2 + len(calls.splitlines())}: .*{re.escape(reason)}")
        self.check('import "std/json"\nlet n int = json_parse("1").root.to_int()', "store this value with let")
        for value, kind in (("'a'", "byte"), ("Color.Red", "Color"), ('json_parse("1")', "JsonDoc")):
            self.check(f'import "std/json"\nenum Color {{ Red }}\nvar w = JsonWriter.new()\nw.add({value})',
                       f"w.add takes a str, number, bool or Json, not {kind}")

    def test_examples_in_the_book_and_guide(self):
        count = 0
        for chapter in sorted((ROOT / "docs/book").glob("[0-9]*.md")):
            text = chapter.read_text()
            listings = re.findall(r"```pylos\n(.*?)```\n\n```text\n(.*?)```", text, re.S)
            self.assertGreater(len(listings), 0, chapter)
            self.assertEqual(len(listings), text.count("```pylos\n"), chapter)
            for code, output in listings:
                self.source.write_text(code)
                self.assertEqual(self.invoke("main.pylos").stdout, output.encode(), chapter)
                if 'test "' in code:
                    self.invoke("test", "main.pylos")
                count += 1
        self.assertGreaterEqual(count, 19)
        guide = self.invoke("guide").stdout
        self.assertEqual(guide, (ROOT / "docs/guide.md").read_bytes())
        outputs = []
        for code in re.findall(r"```pylos\n(.*?)```", guide.decode(), re.S):
            self.source.write_text(code)
            words = "fn count_words(" in code
            (self.root / "words.txt").write_text("b a\nc b\n")
            args = ["words.txt"] if words else []
            outputs.append(self.invoke("run", "--sanitize", "main.pylos", *args).stdout)
            if words:
                self.assertEqual(outputs[-1], b"b                2\na                1\nc                1\n")
                self.assertEqual(self.invoke("main.pylos", "missing", status=2).stderr, b"cannot read missing\n")
            if 'test "' in code:
                self.invoke("test", "main.pylos")
        self.assertEqual(outputs[1:], [b"yes\n-2 -1 1 2 0 9 0 0 0:go 1:on true 5\nPylos\nlong\n", b"3 9\n", b"4\n5\n", b"no port: cannot read /none/port\n", b"4\n",
                                       b'{"name":"Ada","points":[3,4]}\n'])
        for folder in ("bench", "examples", "std"):
            for file in (ROOT / folder).glob("*.pylos"):
                self.invoke("check", file)


class Runner(Commands):
    def run_tests(self, code, *args, status=1, **env):
        self.source.write_text(code)
        return self.invoke("test", *args, "main.pylos", status=status, **env).stdout.decode()

    def report(self, code, *args, status=1):
        result = json.loads(self.run_tests(code, "--json", *args, status=status))
        return result, {test["name"]: test for test in result["failures"]}

    MIXED = """import "std/list"
test "passes" { println("hidden"); assert(1 + 1 == 2) }
test "fails" {
    println("shown")
    eprintln("in order")
    assert(1 + 1 == 3)
}
fn pick(xs List[int]) -> int => xs[1]
test "stops" { var xs List[int] = List.new(); println(pick(xs)) }
test "crashes" { println((4096 as *int)[0]) }
test "hangs" {
    println("waiting")
    while true {
    }
}
test "passes again" {}
"""

    def test_every_kind_of_failure_leaves_the_others_running(self):
        out = self.run_tests(self.MIXED, "--timeout", "0.3")
        self.assertEqual(out, """failed: fails
  main.pylos:6: assertion failed: 1 + 1 == 3 (2 == 3)
  output:
    shown
    in order
failed: stops
  main.pylos:8: index 1 is out of bounds for length 0
  called from main.pylos:9
crashed: crashes
  main.pylos:10: invalid memory access at 0x1000. Run it with --sanitize to find the cause
timed out: hangs
  main.pylos:13: still running after 0.3 seconds
  output:
    waiting
2 passed, 2 failed, 1 crashed, 1 timed out
""")
        # An optimized test has no lines to name, but finds the same failures.
        out = self.run_tests(self.MIXED, "--release", "--timeout", "0.3")
        self.assertIn("timed out: hangs\n  in the test at main.pylos:11: still running after 0.3 seconds\n", out)
        self.assertTrue(out.endswith("\n2 passed, 2 failed, 1 crashed, 1 timed out\n"), out)

    def test_json_is_exact(self):
        out = self.run_tests(self.MIXED, "--json", "--timeout", "0.3")
        self.assertEqual(re.sub(r'"ms":\d+\.\d', '"ms":0', out), '{"ok":false,"diagnostics":[],"passed":2,"left_out":0,"failures":['
            '{"name":"fails","test_line":3,"status":"failed","file":"main.pylos","line":6,"message":"assertion failed: 1 + 1 == 3 (2 == 3)",'
            '"callers":[],"output":"shown\\nin order\\n","output_dropped":0,"ms":0},'
            '{"name":"stops","test_line":9,"status":"failed","file":"main.pylos","line":8,"message":"index 1 is out of bounds for length 0",'
            '"callers":[{"file":"main.pylos","line":9,"function":null}],"output":"","output_dropped":0,"ms":0},'
            '{"name":"crashes","test_line":10,"status":"crashed","file":"main.pylos","line":10,'
            '"message":"invalid memory access at 0x1000. Run it with --sanitize to find the cause","callers":[],"output":"","output_dropped":0,"ms":0},'
            '{"name":"hangs","test_line":11,"status":"timed out","file":"main.pylos","line":13,"message":"still running after 0.3 seconds",'
            '"callers":[],"output":"waiting\\n","output_dropped":0,"ms":0}]}\n')
        self.assertEqual(self.run_tests('test "a" {}', "--json", status=0), '{"ok":true,"diagnostics":[],"passed":1,"left_out":0,"failures":[]}\n')
        odd = self.run_tests('test "a\\"\\n" { print("\\xff\\x01\\\\é"); panic("one\\ntwo") }', "--json")
        test, = json.loads(odd)["failures"]
        self.assertEqual((test["name"], test["output"], test["message"]), ('a"\n', "\ufffd\x01\\é", "panic: one\ntwo"))
        # A program that does not compile gets the answer of check --json.
        broken = self.run_tests('test "a" { assert(1) }', "--json")
        self.assertEqual(broken, '{"ok":false,"diagnostics":[{"file":"main.pylos","line":1,"column":19,"message":"expected bool, found int","code":"wrong-type","end_line":1,"end_column":20}],"warnings":[]}\n')

    def test_no_tests_and_no_match_are_failures(self):
        self.source.write_text("println(1)")
        message = 'main.pylos has no tests. Add one, as in test "adds" { assert(1 + 1 == 2) }'
        result = self.invoke("test", "main.pylos", status=1, CC="must-not-run")
        self.assertEqual((result.stdout, result.stderr.decode()), (b"", message + "\n"))
        result = self.invoke("test", "--json", "main.pylos", status=1, CC="must-not-run")
        self.assertEqual(json.loads(result.stdout), {"ok": False, "diagnostics": [{"file": None, "line": None, "column": None, "message": message, "code": "tool", "end_line": None, "end_column": None}], "warnings": []})
        code = 'test "one" {}\ntest "two" {}\ntest "twofold" {}'
        self.assertEqual(self.run_tests(code, "--filter", "two", status=0), "2 passed, 1 left out by --filter\n")
        self.assertEqual(self.report(code, "--filter", "one", status=0)[0]["left_out"], 2)
        self.assertEqual(self.run_tests(code, "--filter", "six"), "")
        message = "no test has a name containing 'six'. The names are 'one', 'two', 'twofold'"
        self.assertEqual(self.invoke("test", "--filter", "six", "main.pylos", status=1).stderr.decode(), message + "\n")
        self.assertEqual(json.loads(self.run_tests(code, "--filter", "six", "--json"))["diagnostics"][0]["message"], message)
        for args in (["--timeout", "0"], ["--timeout", "-1"], ["--timeout", "soon"], ["--timeout", "1.2.3"], ["--timeout"], ["--filter"]):
            result = self.invoke("test", "main.pylos", *args, status=1)
            self.assertEqual(result.stdout, b"")
            self.assertIn(b"expect", result.stderr)

    def test_endless_output_ends_early_and_touches_no_disk(self):
        code = """extern fn write(fd i32, bytes *byte, count uint) -> int
fn spam() { while true { println("spam ", 12345) } }
test "prints" { spam() }
test "writes" { let xs = alloc(byte, 65536); while true { write(2, data(xs), 65536) } }
test "says much" { for i in 0..5000 { println("line ", i) }; assert(false) }
test "fine" {}
"""
        start = time.monotonic()
        result, tests = self.report(code, "--timeout", "30")
        self.assertLess(time.monotonic() - start, 25)
        for name in ("prints", "writes"):
            self.assertEqual((tests[name]["status"], tests[name]["message"]), ("failed", "printed more than 64 MB"))
            self.assertLess(len(tests[name]["output"]), 2200)
        lines = tests["says much"]["output"].splitlines()
        self.assertEqual((len(lines), lines[0], lines[-1], tests["says much"]["output_dropped"]), (20, "line 4980", "line 4999", 48690))
        self.assertEqual(result["passed"], 1)
        self.assertEqual({path.name for path in self.root.iterdir()}, {"main.pylos", "a"})
        self.assertLess(sum(path.stat().st_size for path in self.root.rglob("*") if path.is_file()), 1 << 20)

    def test_a_file_cannot_grow_without_end(self):
        code = """extern fn creat(path *byte, mode u32) -> i32
extern fn lseek(fd i32, at int, from i32) -> int
extern fn write(fd i32, bytes *byte, count uint) -> int
test "large file" {
    let fd = creat(data("big\\0"), 384)
    lseek(fd, 268435456, 0)
    write(fd, data("x"), 1)
}"""
        _, tests = self.report(code)
        self.assertEqual((tests["large file"]["status"], tests["large file"]["message"]), ("failed", "wrote more than 256 MB to one file"))

    def test_threads_exits_and_other_processes(self):
        code = """extern fn exit(code i32)
extern fn abort()
extern fn fork() -> i32
fn boom(n int) { let xs = alloc(int, n); println(xs[n]) }
fn wait() { sleep(60.0) }
fn deep(n int) -> int { if n == -1 { return 0 }; return deep(n + 1) + 1 }
test "thread fails" { join(spawn boom(3)) }
test "thread outlives the test" { spawn wait() }
test "thread hangs" { join(spawn wait()) }
test "exits well" { print("bye"); exit(0) }
test "exits" { exit(3) }
test "aborts" { abort() }
test "overflows" { println(deep(0)) }
test "leaves a process" { if fork() == 0 { sleep(2.0) } }
test "reads nothing" { let s = stdin(); assert(s == "" and argc() == 0); free(s) }
test "panics" { panic("no luck") }
"""
        _, tests = self.report(code, "--timeout", "0.5")
        # Filling 256 MB of stack can take longer than that on a busy machine.
        tests |= self.report(code, "--filter", "overflows")[1]
        found = {name: (test["status"], test["line"], test["message"]) for name, test in tests.items()}
        # An older C library keeps no frame while it waits, which hides the line.
        waits = found["thread hangs"][1]
        self.assertIn(waits, [9] if sys.platform == "darwin" else [9, None])
        self.assertEqual(found, {
            "thread fails": ("failed", 4, "index 3 is out of bounds for length 3"),
            "thread hangs": ("timed out", waits, "still running after 0.5 seconds"),
            "exits well": ("failed", None, "the test ended the program with status 0"),
            "exits": ("failed", None, "the test ended the program with status 3"),
            "aborts": ("crashed", tests["aborts"]["line"], "stopped by the C library, often for freeing or resizing memory that is not its own, such as memory from alloc"),
            "overflows": ("crashed", 6, "stack overflow. Look for a function that keeps calling itself or holds a large array"),
            "panics": ("failed", 16, "panic: no luck"),
        })
        self.assertEqual(tests["exits well"]["output"], "bye")
        self.assertEqual(tests["overflows"]["callers"], [{"file": "main.pylos", "line": 13, "function": None}])

    def test_a_crash_names_the_statement_that_ran(self):
        code = """extern fn strlen(p *byte) -> uint
extern fn atoi(p *byte) -> i32
struct P { x int, y int }
fn bad() -> *P => 4096 as *P
fn later() -> ?P => P { x: 1, y: 2 }
fn freed() -> []int { let xs = alloc(int, 1); if len(xs) > 0 { free(xs) }; return xs }
"""
        # A loop can be in its first or second line. Code of a C library that
        # keeps no frames can hide the line, which is None then.
        cases = [("let q = *bad()", [0]), ("*bad() = P { x: 1, y: 2 }", [0]), ("println(strlen(4096 as *byte))", [0]),
                 ("*bad() = later() else {\n        println(1)\n        return\n    }", [0]),
                 ("for x in view(4096 as *int, 3) {\n        println(x)\n    }", [0]),
                 ("for i in 0..4000000000000 {\n        s += i ^ 3\n    }", [0, 1]),
                 ("println(atoi(4096 as *byte))", [0, None]), ("free(freed())", [0, None]), ("defer free(freed())", [0, None])]
        lines = {}
        for i, (statement, allowed) in enumerate(cases):
            code += f'test "{i}" {{\n    var s = 0\n    println("before")\n    {statement}\n    println("after", s)\n}}\n'
            first = code.count("\n") - statement.count("\n") - 2
            lines[str(i)] = [None if at is None else first + at for at in allowed]
        _, tests = self.report(code, "--timeout", "0.4")
        self.assertEqual(set(tests), set(lines))
        for name, test in tests.items():
            with self.subTest(statement=cases[int(name)][0]):
                self.assertIn(test["line"], lines[name])

    def test_c_code_without_frames_does_not_mislead(self):
        cc = "xcrun --sdk macosx cc" if sys.platform == "darwin" else "cc"
        (self.root / "leaf.c").write_text("""int leaf(const char *p) { return p[0]; }
static __attribute__((noinline)) int inner(const char *p) { __asm__ volatile("" ::: "memory"); return p[0]; }
int outer(const char *p) { return inner(p + 1) + inner(p) + 1; }
""")
        subprocess.run([*cc.split(), "-O2", "-fomit-frame-pointer", "-c", "leaf.c"], cwd=self.root, check=True)
        self.source.write_text("""extern fn leaf(p *byte) -> i32
extern fn outer(p *byte) -> i32
fn first() {
    println("before")
    println(leaf(4096 as *byte))
}
fn second() {
    println("before")
    println(outer(4096 as *byte))
}
test "leaf" {
    println("x")
    first()
}
test "outer" {
    println("x")
    second()
}
""")
        out = self.invoke("test", "--json", "main.pylos", status=1, CC=f"{cc} {self.root / 'leaf.o'}").stdout
        leaf, outer = json.loads(out)["failures"]
        self.assertEqual((leaf["line"], [place["line"] for place in leaf["callers"]]), (5, [13]))
        self.assertIn(outer["line"], (9, None))
        self.assertEqual([place["line"] for place in outer["callers"]], [17])

    def test_a_process_of_one_test_answers_for_no_other(self):
        out = self.run_tests("""extern fn fork() -> i32
extern fn exit(code i32)
test "leaves a process" {
    if fork() == 0 {
        sleep(0.2)
        assert(1 == 2, "from the process left behind")
    }
}
test "innocent" { sleep(0.6) }
test "leaves early" {
    if fork() == 0 { return }
    sleep(0.1)
    exit(0)
}
""")
        self.assertEqual(out, "failed: leaves early\n  in the test at main.pylos:10: the test ended the program with status 0\n2 passed, 1 failed\n")

    def test_threads_that_fail_together_leave_one_whole_message(self):
        code = "import \"std/text\"\nfn wait(go *bool, i int) { while not *go {}; assert(i < 0, pad(\"\", 3000, 'x')) }\n"
        code += "".join(f'test "t{i}" {{ var go = false; for i in 0..6 {{ spawn wait(&go, i) }}; sleep(0.001); go = true; sleep(1.0) }}\n' for i in range(40))
        result, tests = self.report(code)
        self.assertEqual(len(tests), 40)
        for test in tests.values():
            self.assertRegex(test["message"], r"^assertion failed: x{3000}: i < 0 \(\d < 0\)$")

    def test_messages_keep_literals_and_the_exact_limit(self):
        out = self.run_tests("""fn same(s str) -> str => s
test "spaces" { assert(same("a b")   ==  "a  b") }
test "comments" {
    let n = 1
    assert(n /* one */ + 1 // the "count
        == 3)
}
test "slow" { sleep(9.0) }
test "long" { let b = alloc(byte, 6000); b[0] = 'x'; panic(text(b)) }
test "says summary" { println("ERROR: AddressSanitizer\\nx\\nSUMMARY: y"); assert(false) }
""", "--timeout", "0.125")
        self.assertIn('assertion failed: same("a b") == "a  b" ("a b" == "a  b")\n', out)
        self.assertIn("assertion failed: n + 1 == 3 (2 == 3)\n", out)
        self.assertIn("still running after 0.125 seconds\n", out)
        self.assertIn("\0... (cut)\n", out)
        self.assertIn("    ERROR: AddressSanitizer\n    x\n    SUMMARY: y\n", out)

    @unittest.skipIf(os.geteuid() == 0, "root can always start a process")
    def test_json_stays_valid_when_no_process_can_start(self):
        self.source.write_text('test "a" { println("x") }')
        self.invoke("test", "main.pylos")
        # Not every sh can set this limit.
        limited = "import os, resource, sys; resource.setrlimit(resource.RLIMIT_NPROC, (1, 1)); os.execv(sys.argv[1], sys.argv[1:])"
        out = self.invoke("-c", limited, PYLOS, "test", "--json", "main.pylos", exe=sys.executable, status=1).stdout
        test, = json.loads(out)["failures"]
        self.assertRegex(test["message"], "^cannot start a process: ")

    def test_a_sanitized_test_reports_leaks_only_on_request(self):
        self.source.write_text('fn lose() { let p = alloc(int, 100) }\ntest "leaks" { lose() }')
        self.assertEqual(self.invoke("test", "main.pylos", status=1).stdout.splitlines()[-1], b"0 passed, 1 leaked")
        self.assertEqual(self.invoke("test", "--sanitize", "main.pylos", ASAN_OPTIONS="").stdout, b"1 passed\n")
        self.assertIn(b"\n--sanitize looks for wrong uses of memory with the C compiler's sanitizers, but not for leaks.\n",
                      self.invoke("help", "test").stdout)

    def test_json_reports_a_build_that_failed(self):
        def message(**env):
            result = self.invoke("test", "--json", *more, "main.pylos", status=1, **env)
            report = json.loads(result.stdout)
            diagnostic, = report.pop("diagnostics")
            self.assertEqual(report, {"ok": False, "warnings": []})
            self.assertEqual([diagnostic.pop(key) for key in ("file", "line", "column")], [None] * 3)
            return diagnostic["message"], result.stderr
        for more in ((), ("--sanitize",), ("--release",)):
            with self.subTest(more=more):
                self.source.write_text('test "heap" { let a = alloc(int, 1); free(a) }')
                self.assertEqual(message(CC="nosuchcc"), ("could not start the C compiler 'nosuchcc'. Install one, or set CC to the command to use", b""))
                self.source.write_text('extern fn pylos_missing()\ntest "x" { pylos_missing() }')
                why, err = message()
                self.assertIn("native compilation failed", why)
                self.assertIn(b"pylos_missing", err)
        more = ()
        self.assertEqual(message(PYLOS_CACHE="off", TMPDIR="absent")[0], "cannot stage output in 'absent'")

    def test_a_stopped_runner_leaves_no_test_behind(self):
        self.source.write_text("""import "std/io"
extern fn getpid() -> i32
test "spins" {
    assert(io_write("pid", concat(getpid())))
    while true {}
}""")
        self.invoke("test", "--filter", "none of them", "main.pylos", status=1)
        env = {**os.environ, "PYLOS_CACHE": str(self.cache.parent)}
        run = subprocess.Popen([PYLOS, "test", "--timeout", "1", "main.pylos"], cwd=self.root, env=env)
        file, deadline = self.root / "pid", time.monotonic() + 20
        while (not file.exists() or not file.read_text()) and time.monotonic() < deadline:
            time.sleep(0.01)
        child = int(file.read_text())
        run.kill()
        run.wait()
        os.kill(child, 0)
        while time.monotonic() < deadline:
            try:
                os.kill(child, 0)
            except ProcessLookupError:
                return
            time.sleep(0.05)
        os.kill(child, signal.SIGKILL)
        self.fail("the test outlived its time limit")

    def test_a_failure_shows_output_only_for_the_first_ones(self):
        code = "".join(f'test "t{i}" {{ println("said {i}"); assert({i} < 0) }}\n' for i in range(12))
        out = self.run_tests(code)
        self.assertIn("failed: t9\n  main.pylos:10: assertion failed: 9 < 0 (9 < 0)\n  output:\n    said 9\n", out)
        self.assertIn("failed: t10\n  main.pylos:11: assertion failed: 10 < 0 (10 < 0)\n  output: 8 bytes. Use --filter to see it\n", out)
        self.assertTrue(out.endswith("0 passed, 12 failed\n"))

    def test_sanitizer_reports_are_failures_with_a_line(self):
        code = """fn read(p *int) -> int {
    return p[0]
}
test "stale" {
    let p = data(alloc(int, 1))
    if *p == 0 { free(p) }
    println(read(p))
}
fn keeps(s str) -> bool { free(s); return false }
test "shows no freed text" { assert(keeps(concat("a", "b"))) ; }
test "shows no text that its function may free" { let s = concat("a", "b"); assert(keeps(s)) }
test "shifts" {
    let p = data(alloc(int, 2)) as *byte
    println((&p[1] as *int)[0])
}
test "fine" {}
"""
        result, tests = self.report(code, "--sanitize")
        stale = tests["stale"]
        self.assertEqual((stale["status"], stale["line"], stale["message"]), ("crashed", 2, "heap-use-after-free"))
        self.assertEqual(stale["callers"], [{"file": "main.pylos", "line": 7, "function": None}])
        self.assertIn("freed by thread", stale["output"])
        self.assertNotIn("Shadow bytes", stale["output"])
        self.assertRegex(tests["shifts"]["output"], r"main\.pylos:14:\d+: runtime error: load of misaligned address")
        self.assertEqual(tests["shows no text that its function may free"]["message"], "assertion failed: keeps(s)")
        self.assertEqual(result["passed"], 1)

    def test_memory_errors_and_leaks_fail_like_any_other(self):
        code = """import "std/list"
extern fn fork() -> i32
fn last(xs *List[int]) -> int {
    let v = xs[..]
    xs.push(2)
    return v[0]
}
fn keeps(s str) -> bool { free(s); return false }
test "view" { println("said"); var xs List[int] = List.new(); xs.push(1); println(last(&xs)) }
test "twice" { var xs List[int] = List.new(); xs.push(1); var ys = xs; xs.free(); ys.free() }
test "freed text" { assert(keeps(concat("a", "b"))) }
test "leaks" { println("said"); let a = alloc(int, 2) }
test "leaks in a process it started" { if fork() == 0 { let a = alloc(int, 1); return }; sleep(0.1) }
test "leaves a thread that can still free" { let a = alloc(int, 1); spawn wait() }
test "leaks after one that left a thread" { let a = alloc(int, 3) }
test "fine" { let a = alloc(int, 1); free(a) }
fn wait() { sleep(9.0) }
"""
        # What the runner keeps for a long list of failures is no leak of a later test.
        code += "".join(f'test "long {i}" {{ println("{"x" * 900}"); assert(false) }}\ntest "clean {i}" {{}}\n' for i in range(3))
        result, tests = self.report(code)
        self.assertEqual((result["passed"], len(tests)), (6, 8))
        def seen(name):
            test = tests[name]
            return test["status"], test["line"], test["message"], [place["line"] for place in test["callers"]], test["output"]
        self.assertEqual(seen("view"), ("failed", 6, "stale view\n  the collection changed at main.pylos:5 by List.push, which can move its contents\n"
                                        "  Take a view or pointer again after a change, or use an index", [9], "said\n"))
        status, line, message, *_ = seen("twice")
        self.assertRegex(message, r"^second free of the same memory, in List.free \(<std/list>:\d+\)\n  64 bytes allocated at main.pylos:10 by List.push")
        self.assertEqual((status, line), ("failed", 10))
        self.assertEqual(tests["freed text"]["message"], 'assertion failed: keeps(concat("a", "b"))')
        self.assertEqual(seen("leaks"), ("leaked", 12, "leak: 16 bytes in 1 block, never freed", [], "said\n"))
        self.assertEqual(seen("leaks after one that left a thread")[:2], ("leaked", 15))

    @unittest.skipUnless(sys.platform == "linux", "Apple's sanitizer cannot look for leaks")
    def test_leaks_fail_the_test_that_made_them(self):
        code = 'fn lose() { let p = alloc(int, 100) }\ntest "leaks" { lose() }\ntest "fine" {}'
        self.source.write_text(code)
        out = self.invoke("test", "--sanitize", "main.pylos", status=1, ASAN_OPTIONS="detect_leaks=1").stdout.decode()
        self.assertTrue(out.startswith("failed: leaks\n"), out)
        self.assertIn("Direct leak of 800 byte(s) in 1 object(s) allocated from:", out)
        self.assertTrue(out.endswith("1 passed, 1 failed\n"))
        # Calls that have returned leave the pointer on the stack, where the search took it for a use.
        self.source.write_text("fn keep(p []int, depth int) -> int {\n    if depth > 0 { return keep(p, depth - 1) + 1 }\n    return len(p)\n}\n"
                               "fn lose() {\n    let p = alloc(int, 100)\n    keep(p, 300)\n}\n" 'test "leaks" { lose() }\ntest "fine" {}')
        out = self.invoke("test", "--sanitize", "main.pylos", status=1, ASAN_OPTIONS="detect_leaks=1").stdout.decode()
        self.assertIn("Direct leak of 800 byte(s) in 1 object(s) allocated from:", out)


class Warnings(Commands):
    def warned(self, code, *lines, message=""):
        """The lines that check warns about, with nothing else said and no other effect."""
        self.source.write_text(code)
        self.assertEqual(self.invoke("check", "main.pylos").stdout, b"")
        report = json.loads(self.invoke("check", "--json", "main.pylos").stdout)
        self.assertEqual((report["ok"], report["diagnostics"]), (True, []))
        self.assertEqual([(w["code"], w["line"]) for w in report["warnings"]], [(self.code, n) for n in lines], report)
        for w in report["warnings"]:
            self.assertIn(message, w["message"])
            self.assertLess((w["line"], w["column"]), (w["end_line"], w["end_column"]), w)
        strict = self.invoke("check", "--strict", "--json", "main.pylos", status=int(bool(lines)))
        self.assertEqual(json.loads(strict.stdout), {**report, "ok": not lines})
        return report["warnings"]

    def test_a_check_without_warnings(self):
        for args in ([], ["--strict"]):
            result = self.invoke("check", *args, "--json", "-", data=b"println(1)")
            self.assertEqual((result.stdout, result.stderr), (b'{"ok":true,"diagnostics":[],"warnings":[]}\n', b""))
            result = self.invoke("check", *args, "--json", "-", data=b"let x int = true", status=1)
            self.assertEqual(result.stdout, b'{"ok":false,"diagnostics":[{"file":"-","line":1,"column":13,"message":"expected int, found bool","code":"wrong-type","end_line":1,"end_column":17}],"warnings":[]}\n')
            result = self.invoke("check", *args, "--json", "missing.pylos", status=1)
            self.assertEqual(json.loads(result.stdout)["warnings"], [])
            self.assertEqual(self.invoke("check", *args, "-", data=b"println(1)").stderr, b"")
        self.source.write_text("println(1)\n")
        for cmd in ("run", "test", "build", "emit-c"):
            self.assertIn(b"unknown option '--strict'", self.invoke(cmd, "--strict", "main.pylos", status=1).stderr)

    def test_the_channel(self):
        code = 'let xs = [1, 2]\nprintln("é", xs[2])\n'
        self.source.write_text(code)
        text = ("main.pylos:2:17: warning: xs has the indexes 0 to 1, so this one stops the program\n"
                '  |\n2 | println("é", xs[2])\n  |                 ^\n')
        self.assertEqual(self.invoke("check", "main.pylos").stderr.decode(), text)
        self.assertEqual(self.invoke("check", "--strict", "main.pylos", status=1).stderr.decode(), text)
        result = self.invoke("check", "--json", "main.pylos")
        self.assertEqual(result.stderr, b"")
        entry, = json.loads(result.stdout)["warnings"]
        self.assertEqual(entry, {"file": "main.pylos", "line": 2, "column": 17, "message": entry["message"],
                                 "code": "const-index", "end_line": 2, "end_column": 18})
        # Nothing but check looks for them.
        self.source.write_text('for i in 5..0 { println(i) }\ntest "t" {\n    for i in 5..0 { println(i) }\n}\n')
        for args in (["run"], ["test"], ["build"], ["emit-c"]):
            self.assertEqual(self.invoke(*args, "main.pylos").stderr, b"", args)
        self.assertEqual(self.invoke("test", "--json", "main.pylos").stdout[:29], b'{"ok":true,"diagnostics":[],"')
        # They come after the errors, in the order of the lines, once for each place.
        self.source.write_text('import "part"\nfn show[T](x T) {\n    for i in 5..0 { println(x) }\n}\nfn f() {\n    let n = [1]\n'
                               '    println(n[1], q)\n}\nfn g() -> int => "a"\nshow(1)\nshow("a")\n')
        (self.root / "part.pylos").write_text('fn part(x int) {\n    for i in 5..0 { println(x) }\n}\n')
        result = self.invoke("check", "main.pylos", status=1).stderr.decode()
        self.assertEqual(re.findall(r"^(\S+): (error|warning)", result, re.M), [
            ("main.pylos:7:19", "error"), ("main.pylos:9:18", "error"),
            ("main.pylos:3:14", "warning"), ("main.pylos:7:15", "warning"), ("part.pylos:2:14", "warning")])
        report = json.loads(self.invoke("check", "--json", "main.pylos", status=1).stdout)
        self.assertEqual((report["ok"], len(report["diagnostics"]), len(report["warnings"])), (False, 2, 3))
        # The reload for a name of the library neither loses nor repeats one.
        self.source.write_text(code + "own ys List[int] = List.new()\nys.push(4)\n")
        self.assertEqual(len(json.loads(self.invoke("check", "--json", "main.pylos").stdout)["warnings"]), 1)

    def test_a_run_shows_twenty_warnings(self):
        for count, last in ((20, []), (21, ["1 more warning is not shown"]), (25, ["5 more warnings are not shown"])):
            with self.subTest(count=count):
                self.source.write_text("for i in 5..0 {}\n" * count)
                shown = self.invoke("check", "main.pylos").stderr.decode()
                self.assertEqual((shown.count(": warning: "), re.findall("^.*more warning.*$", shown, re.M)), (20, last))
                report = json.loads(self.invoke("check", "--strict", "--json", "main.pylos", status=1).stdout)
                self.assertEqual((len(report["warnings"]), report.get("warnings_left_out", 0)), (20, count - 20))

    def test_what_holds_warnings_back(self):
        loop = "    for i in 5..0 {}\n"
        for code, count in (("fn f() {\n" + loop + "}\nfn g() {\n    nope()\n}\n", 1), ("fn f() {\n" + loop + "}\nfn g(x Nope) {}\n", 0),
                            ("fn f() {\n" + loop + "}\nfn f() {}\n", 0), ('import "gone"\nfn f() {\n' + loop + "}\n", 0), ("fn f() {\n" + loop + "}\nfn g() { ( }\n", 0)):
            with self.subTest(code=code):
                self.source.write_text(code)
                report = json.loads(self.invoke("check", "--json", "main.pylos", status=1).stdout)
                self.assertEqual(len(report["warnings"]), count)
        self.source.write_text("fn f[T](x T) {\n" + loop + "}\n")
        self.assertEqual(json.loads(self.invoke("check", "--json", "main.pylos").stdout)["warnings"], [])

    def test_every_code_is_explained(self):
        codes = re.findall(r'^    "([a-z-]+)" => "// A warning', (ROOT / "compiler/warn.pylos").read_text(), re.M)
        used = re.findall(r'"([a-z]+(?:-[a-z]+)+)", (?:cat|msg)', (ROOT / "compiler/warn.pylos").read_text())
        self.assertEqual(sorted(set(used)), sorted(codes))
        errors = re.findall(r"^\| `([a-z-]+)` \|", (ROOT / "docs/tooling.md").read_text().split("### Warnings")[0], re.M)
        self.assertTrue(errors and not set(errors) & set(codes))
        for code in codes:
            self.assertTrue(self.invoke("doc", code).stdout.startswith(b"// A warning of pylos check: "))
            for page in ("tooling", "language"):
                self.assertIn(f"`{code}`", (ROOT / f"docs/{page}.md").read_text())

    def test_unused_result(self):
        self.code = "unused-result"
        self.warned('let s = " a "\ns.trim()\ns.to_lower()\nprintln(s)\n', 2, 3)
        self.warned('let s = " a "\nlet short = s.trim()\nown low = s.to_lower()\nprintln(s, short, low)\nlet _ = s.trim()\n')
        own = """struct P { n int }
fn twice(n int) -> int => n * 2
fn sum(xs []int) -> int {
    var t = 0
    for x in xs { t += twice(x) }
    return t
}
fn squares(n int) -> []int {
    let xs = alloc(int, n)
    for i in 0..n { xs[i] = i * i }
    return xs
}
fn shown(n int) -> str {
    var b = Builder.new()
    b.add(n)
    return b.take()
}
fn P.next(p P) -> P => P { n: p.n + 1 }
fn middle(xs []int) -> int {
    let ys = clone(xs)
    defer free(ys)
    sort(ys)
    var grid = [[0; 2]; 2]
    grid[1][0] = ys[0]
    var ps = [P { n: 1 }, P { n: 2 }]
    ps[1].n += grid[1][0]
    return ys[len(ys) / 2]
}
fn tally(xs []int) -> List[int] {
    var m Map[int, int] = Map.new()
    defer m.free()
    for x in xs { *m.at(x) += 1 }
    var out List[int] = List.new()
    for k, v in m { out.push(k * v) }
    return out
}
"""
        calls = ["twice(3)", "sum(ys[..])", "squares(3)", "shown(3)", "p.next()", "middle(ys[..])", "tally(ys[..])", "p.n.abs()", "max(p.n, 3)", "clone(ys[..])"]
        owned = {"squares(3)", "shown(3)", "tally(ys[..])", "clone(ys[..])"}
        head = own + "var ys = [1, 2]\nlet p = P { n: 1 }\n"
        n = head.count("\n")
        found = self.warned(head + "\n".join(calls) + "\n", *range(n + 1, n + 1 + len(calls)), message="and it does nothing else")
        for i, (call, w) in enumerate(zip(calls, found), 1):
            # Each gets a name of its own, so that every hint can be followed.
            name = f"result{i}" if i > 1 else "result"
            self.assertIn(f"Write {'' if call in owned else 'let '}{name} = {call} and use {name}", w["message"])
            self.assertEqual("let _ = " in w["message"], call not in owned)
            self.assertEqual("Put own before it if nothing needs it after this block, or let if something keeps it" in w["message"], call in owned)
        # The advice ends the warning, and nothing leaks.
        self.warned(head + "".join(f"{'own' if c in owned else 'let'} r{i} = {c}\n" for i, c in enumerate(calls)))
        self.assertEqual(self.invoke("run", "--leaks", "main.pylos").stderr, b"")
        self.warned(head + "".join(f"let _ = {c}\n" for c in calls if c not in owned))
        # The bool tells whether the file was written.
        save = 'fn save(s str) -> bool => io_write("f", s)\nfn log(s str) -> bool {\n    if not save(s) { return false }\n    return true\n}\n'
        self.warned(save + 'save("a")\nlog("a")\n', 6, 7, message="Write if not ")
        self.warned(save + 'if not save("a") { println("no") }\nlet _ = log("a")\n')
        # This bool says something else, because a failure ends the program.
        self.warned("""fn record(path str, score int, best *int) -> bool {
    if not io_append(path, "x") { die("cannot write ", path) }
    if score <= *best { return false }
    *best = score
    return true
}
var best = 0
record("f", 3, &best)
""")
        # What the caller has changes, although no parameter is a pointer.
        for body in ("fill(xs, P { n: 0 })", "reverse(xs)", "for i in 0..len(xs) { xs[i].n = 1 }", "let ys = xs\n    ys[0].n = 1",
                     "var v = V { xs: xs }\n    v.xs[0].n = 1", "var pair = [&xs[0], &xs[1]]\n    pair[0].n = 1",
                     "var ys = clone(xs)\n    free(ys)\n    ys = xs\n    ys[0].n = 1", "var l = List.from([&xs[0]])\n    l[0].n = 1\n    l.free()",
                     "if len(xs) > 9 {\n        var ys = [P { n: 1 }]\n        ys[0].n = 2\n    } else {\n        let ys = xs\n        ys[0].n = 2\n    }",
                     "for i in 0..1 {\n        let p = &xs[i]\n        p.n = 0\n    }", "if false { free_all([concat(1)]) }", "let t = spawn idle()\n    join(t)"):
            with self.subTest(body=body):
                self.warned("struct P { n int }\nstruct V { xs []P }\nfn idle() {}\nfn f(xs []P) -> int {\n    " + body
                            + "\n    return len(xs)\n}\nvar ps = [P { n: 1 }, P { n: 2 }]\nf(ps[..])\nidle()\n")
        # Each of these does something else, so its result may not matter.
        self.warned("""struct P { n int, xs List[int] }
extern fn abs(n i32) -> i32
fn P.add(p *P) -> int {
    p.n += 1
    return p.n
}
fn P.keep(p *P, n int) -> *P {
    p.xs.push(n)
    return p
}
fn loud(n int) -> int {
    println(n)
    return n
}
fn checked(n int) -> int {
    assert(n > 0)
    return n
}
fn fill(xs []int) -> int {
    xs[0] = 1
    return len(xs)
}
fn again(n int) -> int => loud(n)
fn eat(n *int) -> bool {
    *n += 1
    return true
}
var p = P { n: 1, xs: List.new() }
p.add()
p.keep(1).keep(2)
loud(1)
checked(1)
again(1)
var xs = [1, 2]
fill(xs[..])
var n = 0
eat(&n)
abs(1)
p.xs.pop()
defer loud(2)
p.xs.free()
""")

    def test_collection_copy(self):
        self.code = "collection-copy"
        # Each program, the line of the change, what the message says about it, and the same
        # program after its advice, with what that prints.
        lists = "own xs List[int] = List.from([1, 2])\n"
        bags = "struct Bag { n int, items List[int] }\nown bags List[Bag] = List.new()\nbags.push(Bag { n: 1, items: List.new() })\n"
        items = "own m Map[str, List[int]] = Map.new()\ndefer m.free_values()\nm.set(\"a\", List.new())\n"
        for before, wrong, line, message, right, out in (
            (lists, "var ys = xs\nys.push(3)\nprintln(len(xs))", 3, "a length of its own, so the original does not get what this push adds. To change the original, write let ys = &xs",
             "let ys = &xs\nys.push(3)\nprintln(len(xs))", "3"),
            (lists, "var ys = xs\nys.insert(0, 3)\nprintln(len(ys))", 3, "For a list of its own, write ys = List.from(xs[..]). Put own before it if",
             "own ys = List.from(xs[..])\nys.insert(0, 3)\nprintln(len(ys), len(xs))", "32"),
            (lists, "var ys = xs\nlet _ = ys.remove(0)\nprintln(xs)", 3, "shares its items, so this remove changes them and leaves the length of the original as it was",
             "let ys = &xs\nlet _ = ys.remove(0)\nprintln(xs)", "[2]"),
            ("", "fn add(xs List[int]) {\n    var ys = xs\n    ys.push(3)\n}\n" + lists + "add(xs)\nprintln(len(xs))", 3, "declare xs *List[int] and pass &xs, and use xs itself here",
             "fn add(xs *List[int]) {\n    xs.push(3)\n}\n" + lists + "add(&xs)\nprintln(len(xs))", "3"),
            ("struct R { xs List[int] }\n", "fn add(r R) {\n    var ys = r.xs\n    ys.push(3)\n}\nvar r = R { xs: List.new() }\nadd(r)\nr.xs.free()", 4, "declare r *R and pass &r, and write let ys = &r.xs here",
             "fn add(r *R) {\n    let ys = &r.xs\n    ys.push(3)\n}\nvar r = R { xs: List.new() }\nadd(&r)\nprintln(r.xs)\nr.xs.free()", "[3]"),
            ("struct R { xs List[int] }\n", "fn add(r *R) {\n    var ys = r.xs\n    ys.push(3)\n}\nvar r = R { xs: List.new() }\nadd(&r)\nr.xs.free()", 4, "To change the original, write let ys = &r.xs",
             "fn add(r *R) {\n    let ys = &r.xs\n    ys.push(3)\n}\nvar r = R { xs: List.new() }\nadd(&r)\nprintln(r.xs)\nr.xs.free()", "[3]"),
            (bags, "var b = bags[0]\nb.items.push(7)\nbags[0].items.free()", 5, "write let b = &bags[0], or store the copy back with bags[0] = b",
             "let b = &bags[0]\nb.items.push(7)\nprintln(bags[0].items)\nbags[0].items.free()", "[7]"),
            (bags, "var b = bags.last() else return\nb.items.push(7)\nbags[0].items.free()", 5, "write let b = &bags[len(bags) - 1]",
             "let b = &bags[len(bags) - 1]\nb.items.push(7)\nprintln(bags[0].items)\nbags[0].items.free()", "[7]"),
            (bags, "for i in 0..len(bags) {\n    var b = bags[i]\n    b.items.push(i)\n    bags[0].items.free()\n}", 6, "or store the copy back with bags[i] = b",
             "for i in 0..len(bags) {\n    var b = bags[i]\n    b.items.push(i)\n    bags[i] = b\n}\nprintln(bags[0].items)\nbags[0].items.free()", "[0]"),
            (items, 'var l = m.get("a") else return\nl.push(1)', 5, 'write let l = m.at("a"), or store the copy back with m.set("a", l)',
             'let l = m.at("a")\nl.push(1)\nprintln(m)', '{"a": [1]}'),
            (items, 'var l = m.get("a") else List.new()\nl.push(1)\nprintln(m)', 5, 'write let l = m.at("a"), or store the copy back with m.set("a", l)',
             'var l = m.get("a") else List.new()\nl.push(1)\nm.set("a", l)\nprintln(m)', '{"a": [1]}'),
            ("own m Map[int, int] = Map.new()\n", "var c = m\nc.set(1, 1)\nprintln(len(m))", 3, "c is a copy of m that shares its entries. If this set adds a key, the original does not count it. To change the original, write let c = &m", "let c = &m\nc.set(1, 1)\nprintln(len(m))", "1"),
            ("own m Map[int, int] = Map.new()\nm.set(1, 1)\n", "var c = m\nlet _ = c.remove(1)\nprintln(len(m))", 4, "shares its entries, so this remove changes them", "let c = &m\nlet _ = c.remove(1)\nprintln(len(m))", "0"),
            ("own h Heap[int] = Heap.new()\nh.push(1)\n", "var g = h\nlet _ = g.pop()\nprintln(len(h))", 4, "shares its items, so this pop changes them", "let g = &h\nlet _ = g.pop()\nprintln(len(h))", "0"),
            ("own b = Builder.new()\n", 'var c = b\nc.add("x")\nprintln(b.view())', 3, "does not get what this add adds", 'let c = &b\nc.add("x")\nprintln(b.view())', "x"),
        ):
            with self.subTest(wrong=wrong):
                self.warned(before + wrong, line, message=message)
                self.warned(before + right)
                self.assertEqual(self.invoke("run", "--leaks", "main.pylos").stdout.decode(), out + "\n")
                self.assertEqual(self.invoke("run", "--leaks", "main.pylos").stderr, b"")
        self.warned("""struct Bag { n int, items List[int] }
fn more(xs List[int], x int) -> List[int] {
    var ys = xs
    ys.push(x)
    return ys
}
fn drain(xs List[int]) {
    var ys = xs
    while let y = ys.pop() {
        println(y)
    }
    ys.free()
}
fn total(xs List[int]) -> int {
    var ys = xs
    var sum = 0
    while let y = ys.pop() { sum += y }
    ys = xs
    ys.truncate(1)
    ys.clear()
    return sum + len(xs)
}
fn grow(w *Bag) {
    var items = w.items
    items.push(1)
    w.items = items
}
fn main() {
    var xs List[int] = List.new()
    let ys = &xs
    ys.push(1)
    var zs = xs
    println(len(xs), len(zs), total(xs))
    zs.push(2)
    xs = zs
    var bags List[Bag] = List.new()
    var b = bags[0]
    b.items.push(7)
    bags[0] = b
    let c = &bags[0]
    c.items.push(7)
    println(len(xs), len(bags[0].items))
    drain(more(xs, 1))
    grow(&bags[0])
    // Taken out for good.
    var last = bags.pop() else return
    last.items.push(1)
    var found = bags[0]
    found.items.push(3)
    println(len(found.items))
}
""")

    def test_a_loop_warns_like_the_loop_over_its_indexes(self):
        start = ("struct Bag { items List[int], a [3]int, n byte, m byte }\nfn work(n int) { println(n) }\nfn twice(n int) -> int => n * 2\n"
                 "var bags = [Bag { items: List.from([1]), a: [1, 2, 3], n: 1, m: 2 }]\n")
        for body, code in (
                ("println(b.a[3])", "const-index"),
                ("println(b.items[len(b.items)])", "const-index"),
                ("println((b.n + b.m) as int)", "byte-widen"),
                ("for k in len(b.items)..0 { println(k) }", "empty-range"),
                ("twice(b.n as int)", "unused-result"),
                ("spawn work(b.n as int)", "spawn-dropped")):
            with self.subTest(body=body):
                self.code, found = code, []
                for head, item in (("for b in bags", "b"), ("for i in 0..len(bags)", "bags[i]")):
                    text = f"{start}{head} {{\n" + re.sub(r"\bb\b", item, body) + "\n}\n"
                    w, = self.warned(text, 6)
                    source = text.split("\n")[5]
                    at = source[w["column"] - 1:w["end_column"] - 1]
                    found.append([x.replace("bags[i]", "b") for x in (w["message"], at)])
                self.assertEqual(*found)

    def test_a_copy_of_a_collection_in_the_item_of_a_loop(self):
        """The warning says how to change the original. Followed to the letter, that compiles, does it and leaks nothing."""
        self.code = "collection-copy"
        # The original is there after the loop only if the loop is over a place.
        self.warned("fn make() -> List[List[int]] => List.new()\nfor b in make() {\n    var l = b\n    l.push(1)\n    l.free()\n}\n")
        table = 'own m Map[str, List[int]] = Map.new()\nm.set("a", List.new())\n'
        shown = "for k, _ in m { println(*m.at(k)); m.at(k).free() }\n"
        bags = "struct Bag {{ items List[int], n int }}\n{} bs = [Bag {{ n: 1, .. }}]\n"
        bag = "for i in 0..len(bs) { println(bs[i].items) }\nfor _, r in bs { var held = r.items; held.free() }\n"
        for wrong, message, right in (
                (table + "for k, v in m {\n    var l = v\n    l.push(1)\n}\n" + shown, "write let l = m.at(k)", [("var l = v", "let l = m.at(k)")]),
                (table + "for e in m {\n    var l = e.value\n    l.push(1)\n}\n" + shown, "write let l = m.at(e.key)", [("var l = e.value", "let l = m.at(e.key)")]),
                (table + "for e in m {\n    var l = e\n    l.value.push(1)\n}\n" + shown, "use what m.at(e.key) points to here", [("    var l = e\n    l.value", "    m.at(e.key)")]),
                (bags.format("var") + "for b in bs {\n    var l = b.items\n    l.push(1)\n}\n" + bag,
                 "loop with for i in 0..len(bs) and write let l = &bs[i].items. For", [("for b in bs", "for i in 0..len(bs)"), ("var l = b.items", "let l = &bs[i].items")]),
                (bags.format("var") + "for j, b in bs {\n    var l = b.items\n    l.push(1)\n}\n" + bag,
                 "original, write let l = &bs[j].items. For", [("var l = b.items", "let l = &bs[j].items")]),
                (bags.format("let") + "for b in bs {\n    var l = b.items\n    l.push(1)\n}\n" + bag, "declare bs with var, then loop with for i in 0..len(bs) and write let l = &bs[i].items",
                 [("let bs", "var bs"), ("for b in bs", "for i in 0..len(bs)"), ("var l = b.items", "let l = &bs[i].items")])):
            with self.subTest(wrong=wrong):
                self.warned(wrong, 5, message=message)
                for change in right:
                    self.assertIn(change[0], wrong)
                    wrong = wrong.replace(*change)
                self.warned(wrong)
                result = self.invoke("run", "--leaks", "main.pylos")
                self.assertEqual((result.stdout, result.stderr), (b"[1]\n", b""))
        # What is in an item of a loop inside another one.
        self.warned("struct Row { ls [1]List[int] }\nvar rows = [Row { .. }]\nfor r in rows {\n    for x in r.ls {\n        var l = x\n        l.push(1)\n    }\n}\nprintln(rows)\n", 6,
                    message="Change the original where it is stored. For a list of its own")

    def test_spawn_dropped(self):
        self.code = "spawn-dropped"
        work = "fn work(n int) {\n    println(n)\n}\n"
        self.warned(work + "spawn work(1)\nlet t = spawn work(1)\nvar u = spawn work(2)\nsleep(0.01)\n", 4, 5, 6, message="so the end of the program stops it, finished or not")
        # Threads in a list or an array that nothing joins, and the same after the advice.
        for keep in ("own ts List[thread] = List.new()\nfor i in 0..2 {\n    ts.push(spawn work(i))\n}\nprintln(len(ts))\n",
                     "let ts = alloc(thread, 2)\nfor i in 0..2 {\n    ts[i] = spawn work(i)\n}\ndefer free(ts)\n",
                     "var n = 1\nn += 1\nlet ts = [spawn work(1), spawn work(n)]\n"):
            with self.subTest(keep=keep):
                self.warned(work + keep, 6, message="Write for t in ts { join(t) }")
                self.warned(work + keep + "for t in ts { join(t) }\n")
                self.assertEqual(self.invoke("run", "--leaks", "main.pylos").stderr, b"")
        # Another list of the same name is another list.
        self.warned(work + "let ts = [spawn work(1)]\nfor t in ts { join(t) }\nif len(ts) == 1 {\n    let ts = [spawn work(2)]\n    println(len(ts))\n}\n", 7, message="Write for t in ts { join(t) }")
        self.warned(work + "let ts = [spawn work(1)]\nif len(ts) == 1 {\n    let ts = [spawn work(2)]\n    for t in ts { join(t) }\n}\n", 4, message="Write for t in ts { join(t) }")
        # A server lets its threads run on their own.
        self.warned(work + "for i in 0..3 {\n    spawn work(i)\n}\nsleep(0.05)\n")
        self.warned(work + "fn serve() {\n    var i = 0\n    while true {\n        i += 1\n        if i > 2 { spawn work(i) }\n    }\n}\n")
        self.warned(work + "for i in 0..3 {\n    spawn work(i)\n}\n", 5, message="or let _ = spawn work(i) if it may be stopped")
        self.warned(work + """fn wait(t thread) { join(t) }
fn all(ts []thread) {
    for t in ts { join(t) }
}
fn thread.free(t thread) { join(t) }
fn start() -> thread {
    let t = spawn work(1)
    return t
}
fn starts() -> List[thread] {
    var ts List[thread] = List.new()
    ts.push(spawn work(1))
    return ts
}
struct Pool { ts List[thread] }
fn fill_pool(p *Pool) {
    p.ts.push(spawn work(1))
}
let a = spawn work(1)
join(a)
let b = spawn work(1)
wait(b)
let c = spawn work(1)
defer join(c)
own d = spawn work(1)
let e = spawn work(1)
let some = [e, spawn work(1)]
for t in some { join(t) }
join(start())
own more = starts()
all(more[..])
var two = [spawn work(1), spawn work(2)]
join(two[0])
join(two[1])
own pool List[thread] = List.new()
pool.push(spawn work(1))
let p = Pool { ts: pool }
all(p.ts[..])
own last List[thread] = List.new()
last.push(spawn work(1))
while let t = last.pop() { join(t) }
own none_yet List[thread] = List.new()
let _ = spawn work(3)
""")

    def test_change_of_a_list_in_its_loop(self):
        self.code = "loop-change"
        head = "own xs = List.from([1, 12, 3])\n"
        index = "write for i in 0..len(xs)"
        for body, message in [("if x > 9 { xs.push(x - 9) }", index), ("xs.push(x)", index), ("for i in 0..2 { xs.push(i) }", index),
                              ("match x { 12 => xs.push(1), _ => {} }", index), ("if x > 9 { { xs.insert(0, x) } }", "after the loop, or leave"),
                              ("if x > 9 { xs.remove(0) }", "after the loop, or leave")]:
            with self.subTest(body=body):
                warning, = self.warned(head + "for x in xs { " + body + " }\n", 2, message=message)
                self.assertEqual("0..len" in warning["message"], message == index)
                self.assertIn(b"stale view", self.invoke("main.pylos", status=1).stderr)
        # What the message says to write.
        for code in ["for x in xs { if x > 9 { xs.push(x - 9); break } }", "for i in 0..len(xs) { if xs[i] > 9 { xs.push(xs[i] - 9) } }",
                     "own more List[int] = List.new()\nfor x in xs { if x > 9 { more.push(x - 9) } }\nfor x in more { xs.push(x) }",
                     "for x in xs {\nif x > 9 { xs.remove(1) }\nif x > 9 { break }\n}",
                     "xs.reserve(9)\nfor x in xs { if x > 9 { xs.push(x) } }", "for x in xs { own xs List[int] = List.new(); if x > 9 { xs.push(x) } }"]:
            with self.subTest(code=code):
                self.warned(head + code + "\n")
                self.assertEqual(self.invoke("main.pylos").stderr, b"")
        # The certain form is an error, and has no warning too.
        self.source.write_text("own xs List[int] = List.new()\nxs.push(1)\nfor x in xs { xs.push(x) }\n")
        report = json.loads(self.invoke("check", "--json", "main.pylos", status=1).stdout)
        self.assertEqual(([d["code"] for d in report["diagnostics"]], report["warnings"]), (["ownership"], []))

    def test_empty_range(self):
        self.code = "empty-range"
        # The repair changes what the program does, so only the report has it.
        warning, = self.warned("for i in 5..0 { println(i) }\n", 1)
        self.assertEqual(warning["suggest"], {"edits": [{"line": 1, "column": 14, "end_line": 1, "end_column": 14, "text": " by -1"}]})
        fixed = json.loads(self.invoke("check", "--fix", "--json", "main.pylos").stdout)
        self.assertNotIn("fix", warning)
        self.assertEqual((fixed["fixed"], fixed["warnings"]), (0, [warning]))
        self.assertEqual(self.source.read_text(), "for i in 5..0 { println(i) }\n")
        self.warned("const top = 9\nfor i in 5..0 {}\nfor i in 5..=-1 {}\nfor i in top..0 {}\n", 2, 3, 4)
        self.warned("const none_yet = 0\nvar n = 0\nfor i in 5..0 by -1 {}\nfor i in 0..0 {}\nfor i in 1..none_yet {}\nfor i in 1..n {}\nfor i in n..0 {}\nfor i in n - 2..=0 {}\n")
        entry = self.warned("for i in 5..=0 {}\n", 1)[0]
        self.assertTrue(entry["message"].endswith("write 5..=0 by -1"))
        # From a length, or a number that cannot be negative, down to 0.
        for wrong, right, out in (("len(xs) - 1..=0", "len(xs) - 1..=0 by -1", "210"), ("len(xs)..0", "len(xs) - 1..=0 by -1", "210"),
                                  ("len(xs) - 1..0", "len(xs) - 1..=0 by -1", "210"), ("n..=0", "n..=0 by -1", "3210"), ("(n)..=(0)", "n..=0 by -1", "3210"), ("(6)..(3)", "(6)..(3) by -1", "654"), ("n..0", "n..0 by -1", "321")):
            with self.subTest(wrong=wrong):
                code = "fn f(xs []int, n uint) {\n    for i in %s { print(i) }\n    println()\n}\nvar a = [7, 8, 9]\nf(a[..], 3)\n"
                w, = self.warned(code % wrong, 2)
                edit, = w["suggest"]["edits"]
                line = "    for i in " + wrong + " { print(i) }"
                self.assertEqual(line[:edit["column"] - 1] + edit["text"] + line[edit["end_column"] - 1:], "    for i in " + right + " { print(i) }")
                self.warned(code % right)
                self.assertEqual(self.invoke("run", "main.pylos").stdout.decode(), out + "\n")
        self.warned("fn f(xs []int, n uint, low int) {\n    for i in 0..len(xs) {}\n    for i in len(xs)..9 {}\n    for i in n..1 {}\n    for i in low..=0 {}\n    for i in low..0 {}\n    for i in len(xs) - low..=0 {}\n}\n")

    def test_const_index(self):
        self.code = "const-index"
        self.warned("const size = 3\nvar xs = [1, 2, 3]\nprintln(xs[3])\nxs[size] = 1\nlet n = 5\nprintln(xs[n])\n", 3, 4, 6, message="xs has the indexes 0 to 2")
        self.warned("const size = 3\nvar xs = [1, 2, 3]\nprintln(xs[2], xs[size - 1], xs[len(xs) - 1], xs[..3], xs[..len(xs)])\nlet ys = xs[..]\nprintln(ys[0])\n")
        self.warned("var xs = [1, 2, 3]\nprintln(xs[..4])\n", 2, message="xs has a length of 3, so a slice to 4 stops the program")
        # Counting from the end, and the index after the last one. The repair works.
        for make, name in (("var xs = [1, 2, 3]\n", "xs"), ("var a = [1, 2, 3]\nlet xs = a[..]\n", "xs"), ("own xs List[int] = List.from([1, 2, 3])\n", "xs"),
                           ('let s = "123"\n', "s"), ("struct R { xs List[int] }\nvar r = R { xs: List.from([1, 2, 3]) }\ndefer r.xs.free()\n", "r.xs")):
            for index, right, out in (("-1", f"len({name}) - 1", 3), ("-2", f"len({name}) - 2", 2), (f"len({name})", f"len({name}) - 1", 3)):
                with self.subTest(make=make, index=index):
                    shown = f"println(({name}[{index}] as int) % 48)"
                    n = make.count("\n") + 1
                    w, = self.warned(make + shown, n, message=f"Write {name}[{right}] ")
                    edit, = w["suggest"]["edits"]
                    self.assertEqual(edit["text"], right)
                    self.warned(make + shown[:edit["column"] - 1] + right + shown[edit["end_column"] - 1:])
                    self.assertEqual(self.invoke("run", "main.pylos").stdout, b"%d\n" % out)
        self.warned("fn f(xs []int, ys []int, n int) -> int => xs[len(ys)] + xs[n] + xs[len(xs) - n]\nvar a = [1, 2]\nprintln(f(a[..], a[..1], 1))\n")

    def test_const_overflow(self):
        self.code = "const-overflow"
        for wrong, message, wider, kept, out in (
            ("let b byte = 200 + 100", "byte cannot hold the result 300, so it wraps to 44", "let b int = 200 + 100", "let b byte = (200 + 100) as byte", (300, 44)),
            ("const p u32 = 3000000000\nconst b = p * 5", "u32 cannot hold the result 15000000000, so it wraps to 2115098112",
             "const p uint = 3000000000\nconst b = p * 5", "const p u32 = 3000000000\nconst b = (p as uint * 5 as uint) as u32", (15000000000, 2115098112)),
        ):
            with self.subTest(wrong=wrong):
                w, = self.warned(wrong + "\nprintln(b as int)\n", wrong.count("\n") + 1, message=message)
                self.assertIn(f"Use a wider type, or write {kept.split(' = ')[-1]} if it has to wrap", w["message"])
                for right, printed in ((wider, out[0]), (kept, out[1])):
                    self.warned(right + "\nprintln(b as int)\n")
                    self.assertEqual(self.invoke("run", "main.pylos").stdout, b"%d\n" % printed)
        self.warned("""const top byte = 255
let all u32 = 0 - 1
let shift byte = 'A' - 'a'
let c = 'b' + shift
let n = 200 + 100
let big uint = 18446744073709551615
var h u32 = 2166136261
h = (h ^ 5) * 16777619
println(top + 0 == 255, all, c == 'B', n, big + 1, h, 4000000000 * 2)
""")

    def test_code_that_constants_keep_from_running(self):
        head = ("const n = 3\nconst off = false\nconst wide = n > 8\nconst full byte = 200\nenum Mode { A, B }\nconst mode = Mode.A\nfn work() {}\n"
                "fn f(x byte, y byte) {\n    var a = [1, 2, 3]\n    own xs List[int] = List.from([1, 2])\n    a[0] = xs[0]\n    ")
        end = "\n}\nf(1, 2)\n"
        line = head.count("\n") + 1
        for self.code, wrong in (("const-index", "println(a[9])"), ("const-overflow", "println((full * 2) as int)"), ("byte-widen", "println((x + y) as int)"),
                                 ("empty-range", "for i in 5..0 { println(i) }"), ("unused-result", '"a".trim()'), ("spawn-dropped", "spawn work()"),
                                 ("collection-copy", "var l = xs; l.push(1); println(len(xs))"), ("loop-change", "for v in xs { if v > 1 { xs.push(v) } }")):
            with self.subTest(wrong=wrong):
                dead = ("if off { @ }", "if n > 4 { @ }", "if wide { @ }", "if n == 3 { println(1) } else { @ }", "if len(a) > 3 { @ }", "if x > 2 and off { @ }",
                        "if n == 1 { @ } else if n == 3 { println(2) } else if x > 1 { @ } else { @ }", "let k = 0; if k > 0 { @ }", "while off { @ }",
                        "match n { 1, 2 => { @ }, 3 => { println(5) }, _ => { @ } }", "match mode { Mode.B => { @ }, Mode.A => {} }", "if full + 50 > 255 { @ }")
                for shape in dead:
                    # A block of its own, for the names in it.
                    self.warned(head + "{ " + shape.replace("@", wrong) + " }" + end)
                for shape in ("if n > 2 { @ }", "if x > 4 { @ }", "if off { println(1) } else { @ }", "match n { 3 => { @ }, _ => {} }", "match x { 3 => { @ }, _ => {} }",
                              "var k = 0; if k == 0 { k = 1; @ }", "let n = x; if n > 4 { @ }"):
                    self.warned(head + "{ " + shape.replace("@", wrong) + " }" + end, line)
        self.code = "const-index"
        for shape in ("println(if n > 4 { a[3] } else { a[0] })", "println(match n { 5 => a[5], 3 => a[0], _ => a[9] })", "println(n > 4 and a[9] > 1)",
                      "println(n == 3 or a[9] > 1)", "println(if n > 0 { a[n - 1] } else { a[n - 4] })"):
            self.warned(head + shape + end)
        for shape in ("println(if n > 2 { a[3] } else { a[0] })", "println(x > 2 and a[9] > 1)", "println(off and a[0] > 1, a[9])"):
            self.warned(head + shape + end, line)

    def test_byte_widen(self):
        self.code = "byte-widen"
        head = "struct C { r byte, g byte }\nfn f(a byte, b byte, c C, s str) {\n    println("
        for wrong, first, out in (
            ("(a + b) as int", "a as int + b as int", "300"),
            ("(a * 2) as u32", "a as u32 * 2", "400"),
            ("(a << 2) as uint", "a as uint << 2", "800"),
            ("(a + b + c.r) as i32", "a as i32 + b as i32 + c.r as i32", "400"),
            ("((a + b) * 2) as int", "(a as int + b as int) * 2", "600"),
            ("(a * (b + 200)) as int", "a as int * (b as int + 200)", "60000"),
            ("(s[0] + s[1]) as int + 1", "s[0] as int + s[1] as int", "196"),
            ("(a + b) as float", "(a as int + b as int) as float", "300"),
        ):
            with self.subTest(wrong=wrong):
                call = ")\n}\nf(200, 100, C { r: 100, g: 1 }, \"ab\")\n"
                w, = self.warned(head + wrong + call, 3)
                self.assertIn("Convert first, as in " + first + ", or write ", w["message"])
                # Both of the forms that the message names, and the suggested edit.
                edit, = w["suggest"]["edits"]
                line = "    println(" + wrong
                line = line[:edit["column"] - 1] + edit["text"] + line[edit["end_column"] - 1:]
                kept = w["message"].split(", or write ")[1].split(" if it has")[0]
                after = " + 1" if wrong.endswith("+ 1") else ""
                for right in (line[12:], first + after, kept):
                    self.warned(head + right + call)
                    self.assertEqual(self.invoke("run", "main.pylos").stdout.decode() == out + "\n", right != kept, right)
        # The advice gives the whole result also where a part of it wraps before a / or a %.
        given = {"a": 200, "b": 100, "c": 3}
        for x in ("a + b * b / 2", "(a + b) / 3 + a", "a * b % 7 + a", "(c - a) * 2 + a + b", "c - a + b * 2", "a - (b - a) + b",
                  "(a >> 1) * 3", "(a + b) * (a + b) * (a + b)", "(a + b) % 7 * b", "-c + a * 2", "(a * b & 0xf0) + a"):
            for ty in ("int", "u32", "i32", "uint", "u16", "float"):
                value = eval(x.replace("/", "//"), {}, given)
                if not 0 <= value < 1 << (15 if ty == "u16" else 31):
                    continue
                with self.subTest(x=x, ty=ty):
                    code = "fn f(a byte, b byte, c byte) {\n    println(%s)\n}\nf(200, 100, 3)\n"
                    w, = self.warned(code % f"({x}) as {ty}", 2)
                    self.warned(code % w["message"].split("Convert first, as in ")[1].split(", or write ")[0])
                    self.assertEqual(self.invoke("run", "main.pylos").stdout.decode(), f"{value}\n")
        # A letter that changes case, digits, and a rotation, of which the lost bits are meant.
        self.warned("""const capital byte = 'A'
const small byte = 'a'
fn f(s str, c byte, b byte) {
    println((c + ('a' - 'A')) as int, (c + (small - capital)) as int, (c + 'a' - 'A') as int, (c - 'a' + 'A') as int, (c + ('A' - 'a')) as int)
    println((c - '0') as int, ((c - 'a' + 13) % 26 + 'a') as int, (c | 0x20) as int, (c ^ 0x20) as int, (b >> 4) as int)
    println((capital + (c - small)) as int, ((b << 1 | b >> 7) + 1) as int, ((b << 3 | b >> 5) + c) as int)
    var n = 0
    for d in s { n = n * 10 + (d - '0') as int }
    println(n)
}
f("12", 'q', 17)
""")
        self.warned("""fn hex(c byte) -> byte => if c.is_digit() { c - '0' } else { c - 'a' + 10 }
fn f(s str, a byte, b byte) {
    let digit = s[0] - '0'
    let high = (len(s) & 15) as byte
    println((high * 16 + (len(s) % 16) as byte) as int)
    println((255 - a) as int, (a - b) as int, (s[0] - '0') as int, (s[0] - 'a') as int, (s[0] + 1) as int)
    println(((s[0] - '0') * 10 + s[1] - '0') as int, (digit * 10) as int, (hex(a) * 16 + hex(b)) as int)
    println((a >> 4) as int, (a / 2) as int, (a & 15) as int, ((a & 15) * 16) as int, ((a >> 4) + (b >> 4)) as int)
    println((a % 10 + '0') as int, char('a' + digit), a + b == 3, (a + b) as byte as int)
    // A checksum and a changed letter.
    var sum byte = 0
    for c in s { sum += c }
    println(sum as int)
    var c = 'a'
    c += 'A' - 'a'
    println(c as int)
}
""")


class Parallel(unittest.TestSuite):
    """Run tests on every core. Each has its own directory and run cache.

    They run in processes and not in threads. A thread that starts a program can hold open
    a file that another thread just wrote, and the system then refuses to execute that file.
    """

    # No test takes this long, also not on a busy machine. When no test has finished for this
    # many seconds, those that began are named with what they wait for. A process that is lost
    # would otherwise keep the run waiting until someone stops it, and nothing would say why.
    patience = 420

    def run(self, result, debug=False):
        def flatten(suite):
            for test in suite:
                yield from flatten(test) if isinstance(test, unittest.TestSuite) else [test]
        Parallel.tests = list(flatten(self))
        if debug or len(self.tests) < 2:
            return super().run(result, debug)
        result.getDescription = str  # A failure comes back as text, not as a test.
        context = multiprocessing.get_context("fork")
        Parallel.began = context.SimpleQueue()
        began = {}
        with context.Pool(min(os.cpu_count() or 1, len(self.tests))) as pool:
            outcomes = pool.imap_unordered(self.one, range(len(self.tests)))
            for left in range(len(self.tests), 0, -1):
                try:
                    index, name, seconds, outcome = outcomes.next(self.patience)
                except multiprocessing.TimeoutError:
                    outcome = None
                while not self.began.empty():
                    began.update([self.began.get()])
                if outcome is None:
                    result.errors.extend(self.stuck(began))
                    if left > len(began):
                        result.errors.append((f"{left - len(began)} tests", "did not run, because the run stopped at the tests that did not finish"))
                    break
                del began[index]
                result.testsRun += 1
                for kind, found in outcome.items():
                    getattr(result, kind).extend(found)
                word = next((kind for kind, found in outcome.items() if found), "ok")
                if result.showAll:
                    result.stream.writeln(f"{name} ... {word} in {seconds:.1f} s")
                elif result.dots:
                    result.stream.write("." if word == "ok" else word[0] if word == "skipped" else word[0].upper())
                result.stream.flush()
        return result

    @staticmethod
    def one(index):
        Parallel.began.put((index, os.getpid()))
        test, outcome, start = Parallel.tests[index], unittest.TestResult(), time.monotonic()
        test.run(outcome)
        kinds = ("failures", "errors", "skipped", "expectedFailures", "unexpectedSuccesses")
        return index, str(test), time.monotonic() - start, {
            kind: [(str(found[0]), found[1]) if isinstance(found, tuple) else str(found) for found in getattr(outcome, kind)]
            for kind in kinds}

    @classmethod
    def stuck(cls, began):
        """An error for each test that began and did not finish, with its process and the
        programs under it: state, processor time, time since the start, and the command."""
        listed = subprocess.run(["ps", "-A", "-o", "pid=,ppid=,stat=,time=,etime=,args="], capture_output=True, text=True).stdout
        rows = {int(row.split()[0]): row.split(None, 5) for row in listed.splitlines() if len(row.split(None, 5)) == 6}
        errors = []
        for index, worker in sorted(began.items()):
            lines, level = [], [worker] if worker in rows else []
            while level:
                lines += [" ".join(rows[pid][2:])[:400] for pid in level]
                level = [pid for pid, row in rows.items() if int(row[1]) in level]
                for pid in level:
                    os.kill(pid, signal.SIGKILL)
            doing = "\n".join(lines) if worker in rows else f"Its process {worker} is gone, so something ended it from outside."
            errors.append((str(cls.tests[index]), f"did not finish. No test finished in {cls.patience} s.\n{doing}\n"))
        return errors


if __name__ == "__main__":
    unittest.TestLoader.suiteClass = Parallel
    unittest.main()
