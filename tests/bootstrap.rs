//! Compare a scanner written in Pylos with the production Rust lexer.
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
fn pylos_scanner_matches_rust_token_spans() {
    let root = Path::new(env!("CARGO_MANIFEST_DIR"));
    let mut sources = Vec::new();
    collect(root, &mut sources);
    sources.sort();
    let scanner = root.join("bootstrap/lexer.pylos");
    for required in [
        "bootstrap/lexer.pylos",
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
