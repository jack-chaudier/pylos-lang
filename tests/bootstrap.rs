//! Differential checks for the Pylos front end against the Rust seed.
use pylos::lex::{TokenKind, lex};
use std::{
    fs,
    io::Write,
    path::{Path, PathBuf},
    process::{Command, Output, Stdio},
};

struct Scratch(PathBuf);

impl Drop for Scratch {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}

const NEWER: [&str; 8] = [
    "bench/sort.pylos",
    "bench/wordfreq.pylos",
    "std/io.pylos",
    "std/list.pylos",
    "std/map.pylos",
    "std/sort.pylos",
    "std/text.pylos",
    "tests/std.pylos",
];

fn collect(dir: &Path, sources: &mut Vec<PathBuf>) {
    for entry in fs::read_dir(dir).unwrap() {
        let entry = entry.unwrap();
        let path = entry.path();
        let kind = entry.file_type().unwrap();
        if kind.is_dir() {
            if !matches!(
                entry.file_name().to_str(),
                Some(".git" | "target" | "build" | "node_modules")
            ) {
                collect(&path, sources);
            }
        } else if NEWER.iter().any(|name| path.ends_with(name)) {
            // The seed does not read optionals or generics.
        } else if kind.is_file() && path.extension().is_some_and(|ext| ext == "pylos") {
            sources.push(path);
        }
    }
}

fn success(output: Output) -> String {
    assert!(
        output.status.success(),
        "{}\n{}",
        output.status,
        String::from_utf8_lossy(&output.stderr)
    );
    String::from_utf8(output.stdout).unwrap()
}

fn compare(label: &str, source: &str, output: Output) -> usize {
    let actual = success(output);
    let mut lines = actual.lines();
    let tokens = lex(source).unwrap_or_else(|err| panic!("{label}: {err:?}"));
    for (i, token) in tokens.iter().enumerate() {
        let kind = match token.kind {
            TokenKind::Ident(_) => "Ident",
            TokenKind::Int(_) => "Int",
            TokenKind::Float(_) => "Float",
            TokenKind::Str(_) => "Str",
            TokenKind::Symbol(_) => "Symbol",
            TokenKind::Newline => "Newline",
            TokenKind::LineComment => "LineComment",
            TokenKind::BlockComment => "BlockComment",
            TokenKind::Eof => "Eof",
        };
        let expected = format!("{kind} {} {}", token.start, token.end);
        assert_eq!(
            lines.next(),
            Some(expected.as_str()),
            "{label}, token {i}, text {:?}",
            &source[token.start..token.end]
        );
    }
    assert_eq!(lines.next(), None, "extra output for {label}");
    tokens.len()
}

#[test]
fn pylos_front_end_matches_rust() {
    let root = Path::new(env!("CARGO_MANIFEST_DIR"));
    let mut sources = Vec::new();
    collect(root, &mut sources);
    sources.sort();
    let scanner = root.join("bootstrap/lexer.pylos");
    for required in [
        "bootstrap/lexer.pylos",
        "compiler/parse.pylos",
        "compiler/fmt.pylos",
        "bench/agents/lines.pylos",
        "bench/agents/runs.pylos",
        "bench/mix.pylos",
        "bench/orbit.pylos",
        "bench/pointer.pylos",
        "bench/sieve.pylos",
        "bench/stride.pylos",
        "examples/hello.pylos",
        "examples/parallel.pylos",
        "examples/robot.pylos",
        "examples/words.pylos",
        "std/math.pylos",
        "std/strings.pylos",
    ] {
        assert!(
            sources.contains(&root.join(required)),
            "missing scanner fixture {required}"
        );
    }

    let path = std::env::temp_dir().join(format!("pylos-bootstrap-{}", std::process::id()));
    fs::create_dir(&path).unwrap();
    let scratch = Scratch(path);
    let exe = scratch.0.join("scanner");
    success(
        Command::new(env!("CARGO_BIN_EXE_pylos"))
            .arg("build")
            .arg(&scanner)
            .arg("-o")
            .arg(&exe)
            .output()
            .unwrap(),
    );

    let mut count = 0;
    for path in &sources {
        let source = fs::read_to_string(path).unwrap();
        assert!(
            !source.trim().is_empty(),
            "empty fixture {}",
            path.display()
        );
        success(Command::new(&exe).arg(path).arg("parse").output().unwrap());
        let formatted = success(Command::new(&exe).arg(path).arg("fmt").output().unwrap());
        assert_eq!(
            formatted,
            pylos::fmt::format(&source).unwrap(),
            "{}",
            path.display()
        );
        count += compare(
            &path.display().to_string(),
            &source,
            Command::new(&exe).arg(path).output().unwrap(),
        );
    }
    eprintln!(
        "{} repository sources, {count} tokens including EOF",
        sources.len()
    );

    // The seed and the new parser should point at exactly the same location,
    // including when earlier text contains multi-byte characters or CRLF.
    let broken = scratch.0.join("broken.pylos");
    for source in [
        "let x 4",
        "let if = 1",
        "fn f(a int b int) {}",
        "fn f() {",
        "import 1",
        "x[1..=2]",
        "spawn task",
        "/* outer /* nested */",
        "0x_ff",
        "1e+_1",
        "0b12",
        "18446744073709551616",
        "let a = \"π\"\r\n\tlet y = )",
        r#""\xg""#,
        &"f(".repeat(1000),
        &"if true {".repeat(1000),
        &"!".repeat(1000),
    ] {
        fs::write(&broken, source).unwrap();
        let reference = Command::new(env!("CARGO_BIN_EXE_pylos"))
            .args(["check", "--json"])
            .arg(&broken)
            .output()
            .unwrap();
        let candidate = Command::new(&exe)
            .arg(&broken)
            .arg("parse")
            .output()
            .unwrap();
        assert_eq!(reference.status.code(), Some(1));
        assert_eq!(candidate.status.code(), Some(1));
        assert_eq!(
            String::from_utf8(candidate.stdout).unwrap(),
            String::from_utf8(reference.stdout).unwrap(),
            "{source:?}"
        );
        assert!(candidate.stderr.is_empty());
    }

    for raw in [b"// \xff\n".as_slice(), b"println(\"\xff\")", b"\xe2\x82"] {
        fs::write(&broken, raw).unwrap();
        let reference = Command::new(env!("CARGO_BIN_EXE_pylos"))
            .args(["check", "--json"])
            .arg(&broken)
            .output()
            .unwrap();
        for mode in ["parse", "fmt"] {
            let candidate = Command::new(&exe).arg(&broken).arg(mode).output().unwrap();
            assert_eq!(candidate.status.code(), Some(1));
            assert_eq!(candidate.stdout, reference.stdout);
            assert!(candidate.stderr.is_empty());
        }
    }

    for (label, source) in [
        ("empty", ""),
        (
            "layout",
            "#! /usr/bin/env pylos\r\n\t\x0b\x0c\r\n\n\r_42 // π",
        ),
        ("comments", "/**//* outer\r\n/* nested */ ☃ */x//tail"),
        ("quotes", r#""\\\"π\x00" '\'' '\\' '\xFF' "" "/*" "//""#),
        (
            "numbers",
            "0 0xFe_F0 0X1 0B10 0b1_1 0o7 0O1 1..2 0..=3 4.foo 1_0.2_5e+1_0 1E-3 3.0 42.",
        ),
        (
            "symbols",
            "<<= >>= ..= -> => := == != <= >= && || << >> += -= *= /= %= &= |= ^= .. (){}[],;:.+-*/%!~&|^<>=?@",
        ),
    ] {
        let mut cmd = Command::new(&exe);
        if label != "empty" {
            cmd.arg("-");
        }
        let mut child = cmd
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .spawn()
            .unwrap();
        child
            .stdin
            .take()
            .unwrap()
            .write_all(source.as_bytes())
            .unwrap();
        compare(label, source, child.wait_with_output().unwrap());
    }
}
