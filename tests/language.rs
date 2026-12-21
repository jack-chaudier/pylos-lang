//! Exercise the public compiler and real native executables in isolated directories.
use pylos::{compiler, source};
use std::{
    fs,
    path::{Path, PathBuf},
    process::{Command, Output},
    sync::atomic::{AtomicUsize, Ordering},
};

struct Case(PathBuf);
impl Case {
    fn new(code: &str) -> Self {
        static NEXT: AtomicUsize = AtomicUsize::new(0);
        let path = std::env::temp_dir().join(format!(
            "pylos-test-{}-{}",
            std::process::id(),
            NEXT.fetch_add(1, Ordering::Relaxed)
        ));
        fs::create_dir(&path).unwrap();
        fs::write(path.join("main.pylos"), code).unwrap();
        Self(path)
    }
    fn cli(&self, args: &[&str]) -> Output {
        Command::new(env!("CARGO_BIN_EXE_pylos"))
            .current_dir(&self.0)
            .args(args)
            .output()
            .unwrap()
    }
}
impl Drop for Case {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}
fn success(out: Output) -> String {
    assert!(
        out.status.success(),
        "{:?}\n{}\n{}",
        out.status,
        String::from_utf8_lossy(&out.stdout),
        String::from_utf8_lossy(&out.stderr)
    );
    String::from_utf8(out.stdout).unwrap()
}
fn run(code: &str) -> String {
    success(Case::new(code).cli(&["run", "main.pylos"]))
}

#[test]
fn script_and_native_exit_status() {
    let case = Case::new(
        r#"fn main() -> int {
        println(argc(), ":", arg(0), "-", arg(1))
        return 37
    }"#,
    );
    let out = case.cli(&["main.pylos", "--", "--flag", "with spaces"]);
    assert_eq!(out.status.code(), Some(37));
    assert_eq!(out.stdout, b"2:--flag-with spaces\n");
    success(case.cli(&["build", "main.pylos", "-o", "dir with spaces/prog"]));
    let built = Command::new(case.0.join("dir with spaces/prog"))
        .args(["a", "b"])
        .output()
        .unwrap();
    assert_eq!(built.status.code(), Some(37));
    assert_eq!(built.stdout, b"2:a-b\n");
    assert!(
        !case
            .cli(&["build", "main.pylos", "-o", "main.pylos"])
            .status
            .success()
    );
    success(case.cli(&["check", "main.pylos"]));
}

#[test]
fn scripts_tests_and_imports_are_distinct() {
    let case = Case::new(
        r#"import "lib"
import "./lib.pylos"
import "std/math"
test "constants" { assert(answer() == 42) }
println(gcd(answer(), 21))"#,
    );
    fs::write(
        case.0.join("lib.pylos"),
        r#"const A = B + 1
const B = 41
fn answer() -> int => A
test "imported" { assert(B == 41) }"#,
    )
    .unwrap();
    assert_eq!(success(case.cli(&["main.pylos"])), "21\n");
    let tests = success(case.cli(&["test", "main.pylos"]));
    assert!(tests.contains("test imported ... ok"));
    assert!(tests.ends_with("3 passed\n"));
    assert!(!tests.contains("21\n"));
    fs::write(case.0.join("lib.pylos"), "import \"main\"").unwrap();
    let out = case.cli(&["check", "main.pylos"]);
    assert!(!out.status.success());
    assert!(String::from_utf8_lossy(&out.stderr).contains("import cycle"));
}

#[test]
fn value_order_and_short_circuit() {
    let code = r#"
fn next(p *int) -> int {
    *p += 1
    return *p
}
fn pair(a int, b int) -> int => a * 10 + b
var n = 1
assert(pair(n, next(&n)) == 12)
assert(n + next(&n) == 5)
assert(not (false and next(&n) > 0))
assert(true or next(&n) > 0)
var xs = [10, 20]
var i = 0
xs[i] += next(&i)
assert(xs[0] == 11 and xs[1] == 20)
assert(match n { 3 => true, next(&n) => false, _ => false })
println(n, "-", next(&n), "-", n)
"#;
    let case = Case::new(code);
    for mode in ["--debug", "--release"] {
        assert_eq!(success(case.cli(&["run", mode, "main.pylos"])), "3-4-4\n");
    }
}

#[test]
fn defer_on_nested_exits_and_frozen_returns() {
    assert_eq!(
        run(r#"
fn change(p *int) { *p = 99 }
fn read(p *int) -> int {
    defer change(p)
    return *p
}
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
loop_test(false)
"#),
        "7/99\n01R0x12F"
    );
}

#[test]
fn aggregates_heap_and_threads() {
    assert_eq!(
        run(r#"
struct Task { items []int, factor int }
fn scale(job Task) {
    for i in 0..len(job.items) {
        job.items[i] *= job.factor
    }
}
fn copy(a [3]int) -> [3]int => a
var a = [1, 2, 3]
let b = copy(a)
let worker = spawn scale(Task { items: a[..], factor: 4 })
join(worker)
assert(b[1] == 2 and a[1] == 8)
let buf = alloc(byte, 3)
defer free(buf)
let ptr = data(buf)
ptr[0] = 'o'
view(ptr, 2)[1] = 'k'
assert(buf[2] == 0)
println(text(buf[..2]))
"#),
        "ok\n"
    )
}

#[test]
fn numeric_edges_and_ffi() {
    assert_eq!(
        run(r#"
extern fn sqrt(x float) -> float
let lo int = -9223372036854775808
let high uint = 18446744073709551615
assert(lo - 1 == 9223372036854775807)
assert(high + 1 == 0)
var n byte = 255
n += 2
assert(n == 1)
var count = 0
for i in high - 1..=high { count += 1; continue }
assert(count == 2)
assert(sizeof([3]u32) == 12)
assert(sqrt(81.0) == 9.0)
let digits = format_int(lo)
defer free(digits)
assert(parse_int(digits) == lo)
println(0b1010 + 0o10 + 0x2, " ", high)
"#),
        "20 18446744073709551615\n"
    )
}

#[test]
fn data_with_nul_and_unicode() {
    assert_eq!(
        run(r#"
import "std/strings"
let s = concat("π\0", "test")
defer free(s)
write_file("bytes", s)
let loaded = read_file("bytes")
defer free(loaded)
assert(s == loaded and len(s) == 7)
assert(contains(s, "\0t"))
println(trim(" \t abc\n"))
"#),
        "abc\n"
    )
}

#[test]
fn type_errors_have_source_locations() {
    for (bad, msg) in [
        ("let x = 1\nx += 2", "mutable place"),
        ("var x u8 = 256", "out of range"),
        ("let x = false + true", "operator"),
        ("fn f() -> int { if true { return 1 } }", "every path"),
        ("fn f(x int) {}\nf(true)", "expected i64"),
        ("fn f() -> int { return }", "expected a return value"),
        ("struct Bad { next Bad }", "recursive"),
        ("struct Pair { x int }\nlet p = Pair {}", "missing field"),
        ("let x = match true { true => 2 }", "non-exhaustive"),
        (
            "enum D { A, B }\nlet v = match D.A { D.A => 1, D.A => 2, _ => 0 }",
            "duplicate match",
        ),
        ("const a = b\nconst b = a", "cyclic"),
        ("const x = time()", "constant expression"),
        ("let a = [1,2]\nlet s = a[..]", "var array"),
        ("break", "outside a loop"),
        ("fn main() {}\nprintln(1)", "top-level"),
        ("let t = spawn println(1)", "named function"),
        ("let p = null", "pointer type"),
        ("var arr = [1,2]\narr[true] = 1", "expected i64"),
    ] {
        let files = source::load(Path::new("bad.pylos"), bad.into()).unwrap();
        let err = compiler::compile(&files, false).unwrap_err();
        assert!(
            err.contains(msg) && err.contains("bad.pylos:") && err.contains('^'),
            "{bad}: {err}"
        );
    }
}

#[test]
fn checked_failures_report_pylos_location() {
    let case = Case::new(
        r#"let op = arg(0)
let a = [1,2]
let p *int = null
if op == "negative" { println(a[-1]) }
if op == "high" { println(a[2]) }
if op == "slice" { println("hi"[2..1]) }
if op == "pointer" { println(*p) }
if op == "shift" { println(1 << 64) }
if op == "zero" { println(42 / 0) }
if op == "overflow" { println(-9223372036854775808 / -1) }
if op == "decimal" { println(parse_int("9223372036854775808")) }
"#,
    );
    success(case.cli(&["build", "main.pylos"]));
    for (i, (arg, msg)) in [
        ("negative", "index"),
        ("high", "index"),
        ("slice", "slice"),
        ("pointer", "null"),
        ("shift", "shift"),
        ("zero", "zero"),
        ("overflow", "overflow"),
        ("decimal", "decimal"),
    ]
    .iter()
    .enumerate()
    {
        let out = Command::new(case.0.join("build/main"))
            .arg(arg)
            .output()
            .unwrap();
        let err = String::from_utf8_lossy(&out.stderr);
        assert!(
            !out.status.success()
                && err.contains(msg)
                && err.contains(&format!("main.pylos:{}:", i + 4)),
            "{arg}: {err}"
        )
    }
}

#[test]
fn examples_stay_formatted_and_type_checked() {
    for folder in ["examples", "bench", "std"] {
        for entry in fs::read_dir(folder).unwrap() {
            let p = entry.unwrap().path();
            if p.extension().is_some_and(|s| s == "pylos") {
                let src = fs::read_to_string(&p).unwrap();
                assert_eq!(pylos::fmt::format(&src).unwrap(), src, "{}", p.display());
                let files = source::load(&p, src).unwrap();
                compiler::compile(&files, false).unwrap();
            }
        }
    }
}

#[test]
fn strides_cover_both_directions_and_extremes() {
    assert_eq!(
        run(r#"
var step = 3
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
for i in a..=255 by 3 { print(i, " ") }
"#),
        "-4 2 5 6 4 2 0 -1 9223372036854775807 -1 249 252 255 "
    );
    let bad = Case::new("for i in 0..10 by 0 { println(i) }").cli(&["main.pylos"]);
    assert!(
        !bad.status.success() && String::from_utf8_lossy(&bad.stderr).contains("zero range step")
    );
}

#[test]
fn stride_checks_follow_the_live_slice_and_exact_index() {
    let case = Case::new(
        r#"
var a = [1, 2, 3, 4]
var xs = a[..]
let mode = arg(0)
for i in 0..4 by 2 {
    if i == 2 and mode == "shrink" { xs = a[..1] }
    if mode == "offset" { print(xs[i + 2]) }
    print(xs[i])
}
for j in 3..-1 by -1 { print(xs[j]) }
if mode == "low" {
    for i in 1..-3 by -2 { print(xs[i]) }
}
// The interval extends beyond xs, but the only visited index is valid.
for i in 1..100 by 101 { print(xs[i]) }
"#,
    );
    success(case.cli(&["build", "main.pylos"]));
    let run = |arg: &str| {
        Command::new(case.0.join("build/main"))
            .arg(arg)
            .output()
            .unwrap()
    };
    assert_eq!(success(run("ok")), "1343212");
    for arg in ["shrink", "offset", "low"] {
        let output = run(arg);
        assert!(
            !output.status.success()
                && String::from_utf8_lossy(&output.stderr).contains("index out of bounds"),
            "{arg}"
        );
    }
}

#[test]
fn documentation_examples_compile() {
    for (path, text) in [
        ("README.md", include_str!("../README.md")),
        ("docs/language.md", include_str!("../docs/language.md")),
    ] {
        for section in text.split("```pylos\n").skip(1) {
            let (code, _) = section.split_once("```").expect("unclosed code block");
            let files = source::load(Path::new(path), code.to_string()).unwrap();
            compiler::compile(&files, false).unwrap();
        }
    }
}

#[test]
fn optimized_stepped_indexing_matches_scalar_iteration() {
    let case = Case::new(
        r#"
let xs = alloc(int, 12)
defer free(xs)
for i in 0..len(xs) { xs[i] = i + 1 }
for a in 0..12 {
    for b in 0..12 {
        for d in -13..=13 {
            if d == 0 { continue }
            var total = 0
            for j in a..b by d { total += xs[j] }
            var inclusive = 0
            for j in a..=b by d { inclusive += xs[j] }
            println(total, " ", inclusive)
        }
    }
}
"#,
    );
    let out = success(case.cli(&["run", "--release", "main.pylos"]));
    let mut values = out.split_whitespace().map(|s| s.parse::<i32>().unwrap());
    for start in 0..12 {
        for stop in 0..12 {
            for step in (-13i32..=13).filter(|&d| d != 0) {
                for inclusive in [false, true] {
                    let mut i = start;
                    let mut sum = 0;
                    while (stop - i) * step > 0 || (inclusive && i == stop) {
                        sum += i + 1;
                        i += step;
                    }
                    assert_eq!(
                        values.next(),
                        Some(sum),
                        "start={start} stop={stop} step={step} inclusive={inclusive}"
                    );
                }
            }
        }
    }
    assert!(values.next().is_none());
}

#[test]
fn literal_context_is_symmetric_without_implicit_width_conversions() {
    let source = r#"
struct Options { retries i32, p *int }
fn count(p *int) -> i32 {
    *p += 1
    return 3
}
let opt = Options { retries: 2, p: null }
let bytes [2]byte = [9, 10]
let small i8 = 5
let fraction f32 = 1.0
assert(null == opt.p and opt.p == null)
assert(-1 < opt.retries and 0 < bytes[0] and 'x' == "xy"[0])
assert(-0.5 < fraction and -1 < small)
let xs = [-1, small, 2]
assert(xs[0] == -1 and sizeof([3]i8) == 3)
let m = match true { true => 0, false => small }
assert(m + small == 5)
var total = 0
for i in 0..opt.retries { total += i as int }
var calls = 0
assert(-1 < count(&calls))
assert(calls == 1)
println(total)
"#;
    let case = Case::new(source);
    for mode in ["--debug", "--release"] {
        assert_eq!(success(case.cli(&["run", mode, "main.pylos"])), "1\n");
    }
}

#[test]
fn lexical_fields_and_snapshots_survive_optimization() {
    let case = Case::new(
        r#"
enum Mode { High, Low }
struct Config { High int }
fn edit(b []byte) -> int { b[0] = 'B'; return 0 }
var bytes [1]byte = ['A']
let s = text(bytes[..])
let Mode = Config { High: 42 }
println(Mode.High, " ", s[0], " ", edit(bytes[..]), " ", s[0])
var x = 4
let y = x
var z = y + 1
z += 10
x += 1
assert(y == 4 and x == 5 and z == 15)
"#,
    );
    for mode in ["--debug", "--release"] {
        assert_eq!(
            success(case.cli(&["run", mode, "main.pylos"])),
            "42 65 0 66\n"
        );
    }
}

#[test]
fn check_and_build_reject_the_same_invalid_programs() {
    for (bad, reason) in [
        ("println(sizeof([1073741824][134217728]int))", "too large"),
        (
            r#"var bytes = ['a' as byte]
let borrowed = match true { true => "literal", false => text(bytes[..]) }
free(borrowed)"#,
            "borrowed",
        ),
        (
            r#"fn invalid(flag bool) -> *int {
    var n = 1
    return match flag { true => &n, false => null }
}"#,
            "local storage",
        ),
        ("let a i8 = 0\nlet b i16 = 1\nprintln(a + b)", "expected i8"),
        ("let a byte = 3\nprintln(-1 < a)", "out of range"),
        ("let a i32 = 0\nlet xs = [2147483648, a]", "out of range"),
        (
            "struct S { a int }\nconst p *S = null\nconst bad = p.a",
            "dereference",
        ),
        (
            "println(match -1 { -1 => 1, -1 => 2, _ => 3 })",
            "duplicate match",
        ),
        ("println(sizeof([2147483647][2147483647]int))", "too large"),
        (
            "struct T { a [2147483647]int }\nprintln(sizeof([2147483647]T))",
            "too large",
        ),
        ("test \"invalid\" { let x int = true }", "expected i64"),
        ("struct Bad { a [2]Bad }", "recursive"),
        ("const a = b + b\nconst b = a", "cyclic"),
        (
            "fn leak() -> *int { var x = 2; return &x }",
            "local storage",
        ),
        (
            "fn leak() -> []int { var x = [2]; let v = x[..]; return v }",
            "local storage",
        ),
        (
            "fn leak() -> str { var x [1]byte = [2]; return text(x[..]) }",
            "local storage",
        ),
        ("let s = \"literal\"\ndefer free(s)", "borrowed"),
        ("free(arg(0))", "borrowed"),
        (
            "let a = alloc(byte, 2)\nlet s = a[1..]\nfree(s)",
            "borrowed",
        ),
        ("var a = 0\nfree(&a)", "borrowed"),
    ] {
        let files = source::load(Path::new("bad.pylos"), bad.to_owned()).unwrap();
        let err = compiler::check(&files).unwrap_err().to_string();
        assert!(err.contains(reason), "{bad}: {err}");
        for tests in [true, false] {
            assert_eq!(compiler::compile(&files, tests).unwrap_err(), err);
        }
    }
}

#[test]
fn caller_storage_and_owned_results_can_escape() {
    let code = r#"
struct Holder { field int }
fn field(p *Holder) -> *int => &p.field
fn tail(items []int) -> []int => items[1..]
fn make() -> []int => alloc(int, 3)
var record = Holder { field: 7 }
let items = make()
defer free(items)
tail(items)[0] = *field(&record)
let view = "borrowed"
if true {
    let view = concat("a", "b")
    defer free(view)
}
println(items[1], " ", view)
"#;
    assert_eq!(run(code), "7 borrowed\n");
}

#[test]
fn forward_constants_include_shared_and_repeated_dependencies() {
    let mut code = String::from("const result = c500 + c250 + c250\n");
    for i in (1..=500).rev() {
        code.push_str(&format!("const c{i} = c{} + 1\n", i - 1));
    }
    code.push_str("const c0 = 0\nprintln(result)");
    assert_eq!(run(&code), "1000\n");
}

#[test]
fn short_and_legacy_imports_require_an_unambiguous_target() {
    let case = Case::new("import \"helpers\"\nprintln(value)");
    for ext in ["pylos", "pls", "pyl"] {
        let file = case.0.join(format!("helpers.{ext}"));
        fs::write(&file, "const value = 42").unwrap();
        success(case.cli(&["check", "main.pylos"]));
        fs::remove_file(file).unwrap();
    }
    fs::write(case.0.join("helpers.pylos"), "const value = 4").unwrap();
    fs::write(case.0.join("helpers.pyl"), "const value = 5").unwrap();
    let out = case.cli(&["check", "main.pylos"]);
    assert!(!out.status.success());
    assert!(String::from_utf8_lossy(&out.stderr).contains("ambiguous import"));
    fs::write(
        case.0.join("a.pls"),
        "import \"helpers.pyl\"\nprintln(value)",
    )
    .unwrap();
    assert_eq!(success(case.cli(&["a.pls"])), "5\n");
}

#[test]
fn machine_diagnostics_use_import_paths_and_source_positions() {
    let case = Case::new("import \"lib\"\n");
    fs::write(case.0.join("lib.pls"), "const x = 0\rconst y = missing\r").unwrap();
    let out = case.cli(&["check", "--json", "main.pylos"]);
    assert_eq!(out.status.code(), Some(1));
    assert!(out.stderr.is_empty());
    assert_eq!(
        String::from_utf8(out.stdout).unwrap().trim(),
        r#"{"ok":false,"diagnostics":[{"file":"lib.pls","line":2,"column":11,"message":"unknown name 'missing'"}]}"#
    );
    fs::write(case.0.join("lib.pls"), "const x = 0").unwrap();
    assert_eq!(
        success(case.cli(&["check", "--json", "main.pylos"])).trim(),
        r#"{"ok":true,"diagnostics":[]}"#
    );
    fs::write(case.0.join("a\"b.pylos"), "println(\"🌊\", bad)").unwrap();
    let err = case.cli(&["check", "a\"b.pylos", "--json"]);
    let text = String::from_utf8(err.stdout).unwrap();
    assert!(
        text.contains(r#""file":"a\"b.pylos","line":1,"column":14"#),
        "{text}"
    );
}

#[test]
fn cli_help_flags_and_script_arguments_are_distinct() {
    let case = Case::new("println(arg(0))");
    for cmd in ["run", "check", "build", "test", "fmt", "emit-c"] {
        let help = success(case.cli(&[cmd, "--help"]));
        assert_eq!(help, success(case.cli(&["help", cmd])));
        assert!(help.contains("FILE"));
    }
    assert_eq!(success(case.cli(&["main.pylos", "--help"])), "--help\n");
    for args in [
        &["run", "--debug", "--release", "main.pylos"][..],
        &["build", "main.pylos", "-o", "a", "-o", "b"],
        &["check", "--release", "main.pylos"],
        &["fmt", "--unknown", "main.pylos"],
    ] {
        assert!(!case.cli(args).status.success(), "{args:?}");
    }
    let out = Command::new(env!("CARGO_BIN_EXE_pylos"))
        .current_dir(&case.0)
        .env("CC", "this-compiler-does-not-exist")
        .args(["check", "main.pylos"])
        .output()
        .unwrap();
    success(out);
}

#[test]
fn file_io_grows_across_multiple_buffer_boundaries() {
    let code = r#"
let bytes = alloc(byte, 40000)
defer free(bytes)
for i in 0..len(bytes) { bytes[i] = i as byte }
write_file("payload.bin", text(bytes))
let payload = read_file("payload.bin")
defer free(payload)
assert(payload == text(bytes))
println(len(payload))
"#;
    assert_eq!(run(code), "40000\n");
}

#[test]
fn panic_terminates_a_path_without_a_dummy_return() {
    assert_eq!(
        run(r#"
fn positive(n int) -> int {
    if n > 0 { return n }
    panic("expected a positive number")
}
println(positive(3))"#),
        "3\n"
    );
    let files = source::load(Path::new("bad.pylos"), "panic(\"stop\")\nprintln(2)".into()).unwrap();
    assert!(
        compiler::check(&files)
            .unwrap_err()
            .message
            .contains("unreachable")
    );
}

#[test]
fn every_book_listing_runs_and_matches_its_output() {
    let mut chapters = 0;
    for entry in fs::read_dir("docs/book").unwrap() {
        let path = entry.unwrap().path();
        if path.extension().is_none_or(|s| s != "md") || path.ends_with("README.md") {
            continue;
        }
        let text = fs::read_to_string(&path).unwrap();
        let mut examples = 0;
        for section in text.split("```pylos\n").skip(1) {
            let (code, output) = section
                .split_once("```\n\n```text\n")
                .expect("expected an output block");
            let (expected, _) = output.split_once("```").expect("unclosed output block");
            let case = Case::new(code);
            assert_eq!(
                success(case.cli(&["main.pylos"])),
                expected,
                "{}",
                path.display()
            );
            if code.contains("test \"") {
                success(case.cli(&["test", "main.pylos"]));
            }
            examples += 1;
        }
        assert!(examples > 0, "missing examples in {}", path.display());
        chapters += 1;
    }
    assert!(chapters >= 8, "missing book chapters");
}
