//! Pylos command-line driver. No shell expansion or installation-time paths.
use pylos::{compiler, fmt, source};
use std::env;
use std::fs;
use std::io::{self, Read};
use std::os::unix::fs::DirBuilderExt;
use std::os::unix::process::ExitStatusExt;
use std::path::{Path, PathBuf};
use std::process::{Command, ExitCode};

const HELP: &str = "Pylos — compile native programs and run scripts

  pylos [run] [--release] FILE [--] [ARGS...]   Compile and run a script
  pylos build [--debug] FILE [-o OUTPUT]        Build an optimized executable
  pylos check FILE                              Parse and type-check without cc
  pylos test [--release] FILE                   Run test blocks, including imports
  pylos emit-c FILE [-o OUTPUT]                 Write self-contained C11
  pylos fmt [--check] FILE...                   Format in place or check formatting
  pylos --version

Use - as the source to read from stdin. Set CC to a C compiler executable.
Build outputs default to build/<file stem>. Run and test default to debug.
Add --sanitize before FILE to run, build or test with AddressSanitizer and UBSan.";

fn main() -> ExitCode {
    match driver() {
        Ok(code) => ExitCode::from(code),
        Err(msg) => {
            eprintln!("{msg}");
            ExitCode::FAILURE
        }
    }
}

fn read(path: &Path) -> Result<String, String> {
    if path == Path::new("-") {
        let mut text = String::new();
        io::stdin()
            .read_to_string(&mut text)
            .map_err(|e| e.to_string())?;
        Ok(text)
    } else {
        fs::read_to_string(path).map_err(|e| format!("{}: {e}", path.display()))
    }
}

fn format_files(mut args: Vec<String>) -> Result<u8, String> {
    let check = args.first().is_some_and(|s| s == "--check");
    if check {
        args.remove(0);
    }
    if args.is_empty() {
        return Err("usage: pylos fmt [--check] FILE...".into());
    }
    let mut changed = false;
    for file in args {
        let path = Path::new(&file);
        let text = read(path)?;
        let formatted = fmt::format(&text).map_err(|e| source::diagnostic(path, &text, e))?;
        if check {
            if formatted != text {
                eprintln!("would reformat {file}");
                changed = true
            }
        } else if file == "-" {
            print!("{formatted}")
        } else if formatted != text {
            fs::write(path, formatted).map_err(|e| format!("{file}: {e}"))?;
        }
    }
    Ok(u8::from(changed))
}

fn driver() -> Result<u8, String> {
    let mut args = env::args().skip(1).peekable();
    let cmd = match args.peek().map(String::as_str) {
        None | Some("-h" | "--help" | "help") => {
            println!("{HELP}");
            return Ok(0);
        }
        Some("-V" | "--version" | "version") => {
            println!("pylos {}", env!("CARGO_PKG_VERSION"));
            return Ok(0);
        }
        Some("fmt") => return format_files(args.skip(1).collect()),
        Some("build" | "run" | "check" | "test" | "emit-c") => args.next().unwrap(),
        _ => "run".into(),
    };
    let mut release = cmd == "build";
    let mut sanitize = false;
    let mut output = None;
    let mut input = None;
    while let Some(a) = args.next() {
        match a.as_str() {
            "--sanitize" if matches!(cmd.as_str(), "build" | "run" | "test") => sanitize = true,
            "--release" | "--debug" if matches!(cmd.as_str(), "build" | "run" | "test") => {
                release = a == "--release"
            }
            "-o" if cmd == "build" || cmd == "emit-c" => {
                output = Some(PathBuf::from(
                    args.next().ok_or("expected a path after -o")?,
                ));
            }
            _ if a.starts_with('-') && a != "-" => {
                return Err(format!("unknown option '{a}'\n{HELP}"));
            }
            _ if input.is_some() => return Err(format!("unexpected argument '{a}'\n{HELP}")),
            _ => {
                input = Some(PathBuf::from(a));
                if cmd == "run" {
                    break;
                }
            }
        }
    }
    let input = input.ok_or_else(|| format!("expected a source file\n{HELP}"))?;
    let files = source::load(&input, read(&input)?)?;
    let code = compiler::compile(&files, cmd == "test")?;
    if cmd == "check" {
        return Ok(0);
    }
    if cmd == "build" && output.is_none() {
        let stem = if input == Path::new("-") {
            "out".as_ref()
        } else {
            input.file_stem().ok_or("invalid file name")?
        };
        output = Some(Path::new("build").join(stem));
    }
    if let Some(out) = &output {
        if let Ok(dest) = out.canonicalize()
            && files
                .iter()
                .any(|s| s.path.canonicalize().as_ref().ok() == Some(&dest))
        {
            return Err(format!("refusing to overwrite source '{}'", out.display()));
        }
        if let Some(dir) = out.parent() {
            fs::create_dir_all(dir).map_err(|e| format!("{}: {e}", dir.display()))?
        }
    }
    if cmd == "emit-c" && output.is_none() {
        print!("{code}");
        return Ok(0);
    }
    // Place staged outputs on the destination filesystem for atomic rename.
    let parent = if let Some(p) = &output {
        p.parent().unwrap_or(Path::new(".")).to_owned()
    } else {
        env::temp_dir()
    };
    let stage = Stage::new(&parent)?;
    let c = stage.0.join("program.c");
    fs::write(&c, code).map_err(|e| format!("cannot write temporary source: {e}"))?;
    if cmd == "emit-c" {
        return stage.publish(&c, output.unwrap());
    }
    let exe = stage.0.join("program");
    let cc = env::var_os("CC").unwrap_or_else(|| "cc".into());
    // Ask xcrun for a matched SDK and toolchain. macOS can have a
    // different SDK installed for the standalone command line tools.
    let mut job = if cfg!(target_os = "macos")
        && env::var_os("CC").is_none()
        && env::var_os("SDKROOT").is_none()
    {
        let mut cmd = Command::new("xcrun");
        // Prefer the standalone tools when installed. The Xcode app can
        // predate the host OS and ship an incompatible sanitizer runtime.
        let tools = Path::new("/Library/Developer/CommandLineTools");
        if env::var_os("DEVELOPER_DIR").is_none() && tools.join("usr/bin/clang").is_file() {
            cmd.env("DEVELOPER_DIR", tools);
        }
        cmd.args(["--sdk", "macosx", "cc"]);
        cmd
    } else {
        Command::new(&cc)
    };
    job.args([
        "-std=c11",
        "-pthread",
        "-fno-strict-aliasing",
        "-ffp-contract=off",
    ]);
    if release {
        job.arg("-O3");
    } else {
        job.args(["-O0", "-g"]);
    }
    if sanitize {
        job.args([
            "-fsanitize=address,undefined",
            "-fno-sanitize-recover=all",
            "-fno-omit-frame-pointer",
        ]);
    }
    let status = job
        .arg(&c)
        .arg("-lm")
        .arg("-o")
        .arg(&exe)
        .status()
        .map_err(|e| format!("could not run {cc:?}: {e}. Install a C11 compiler or set CC."))?;
    if !status.success() {
        return Err(format!("native compilation failed ({status})"));
    }
    if let Some(out) = output {
        return stage.publish(&exe, out);
    }
    if args.peek().is_some_and(|a| a == "--") {
        args.next();
    }
    let status = Command::new(&exe)
        .args(args)
        .status()
        .map_err(|e| format!("cannot run program: {e}"))?;
    Ok(status
        .code()
        .unwrap_or_else(|| 128 + status.signal().unwrap_or(1)) as u8)
}

struct Stage(PathBuf);
impl Stage {
    fn new(parent: &Path) -> Result<Self, String> {
        // Absolute paths also prevent cc from interpreting a path as an option.
        let dir = std::path::absolute(parent.join(".")).map_err(|e| e.to_string())?;
        for i in 0..1000 {
            let name = dir.join(format!(".pylos-{}-{i}", std::process::id()));
            match fs::DirBuilder::new().mode(0o700).create(&name) {
                Ok(()) => return Ok(Self(name)),
                Err(e) if e.kind() == io::ErrorKind::AlreadyExists => continue,
                Err(e) => return Err(format!("cannot stage output in '{}': {e}", dir.display())),
            }
        }
        Err("cannot create a temporary directory".into())
    }
    fn publish(&self, file: &Path, dest: PathBuf) -> Result<u8, String> {
        fs::rename(file, &dest).map_err(|e| format!("cannot write '{}': {e}", dest.display()))?;
        Ok(0)
    }
}
impl Drop for Stage {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}
