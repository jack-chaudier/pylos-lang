//! Source loading, local imports, and byte-offset diagnostics.
use crate::ast::{Error, Module};
use std::{
    collections::HashSet,
    fmt, fs,
    path::{Path, PathBuf},
};

pub struct Source {
    pub path: PathBuf,
    pub text: String,
    pub module: Module,
    lines: Vec<usize>,
}

impl Source {
    pub fn line(&self, at: usize) -> usize {
        self.lines.partition_point(|&offset| offset <= at)
    }

    pub fn report(&self, err: Error) -> String {
        self.issue(err).to_string()
    }

    pub(crate) fn issue(&self, err: Error) -> Diagnostic {
        Diagnostic::at(&self.path, &self.text, err)
    }
}

// The scanner treats CR, LF and CRLF as one logical newline each.
fn line_starts(text: &str) -> impl Iterator<Item = usize> + '_ {
    let bytes = text.as_bytes();
    std::iter::once(0).chain(bytes.iter().enumerate().filter_map(|(i, &b)| {
        (b == b'\n' || (b == b'\r' && bytes.get(i + 1) != Some(&b'\n'))).then_some(i + 1)
    }))
}

#[derive(Debug)]
pub struct Location {
    pub file: PathBuf,
    pub line: usize,
    pub column: usize,
}

#[derive(Debug)]
pub struct Diagnostic {
    pub location: Option<Location>,
    pub message: String,
    excerpt: String,
}

impl From<String> for Diagnostic {
    fn from(message: String) -> Self {
        Self {
            location: None,
            message,
            excerpt: String::new(),
        }
    }
}

impl fmt::Display for Diagnostic {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        if let Some(loc) = &self.location {
            write!(
                f,
                "{}:{}:{}: error: ",
                loc.file.display(),
                loc.line,
                loc.column
            )?;
        }
        write!(f, "{}{}", self.message, self.excerpt)
    }
}

pub fn diagnostic(path: &Path, text: &str, err: Error) -> String {
    Diagnostic::at(path, text, err).to_string()
}

impl Diagnostic {
    fn at(path: &Path, text: &str, err: Error) -> Self {
        let pos = text.floor_char_boundary(err.at.min(text.len()));
        let (number, start) = line_starts(text)
            .take_while(|&i| i <= pos)
            .enumerate()
            .last()
            .unwrap();
        let row = number + 1;
        let before = &text[start..pos];
        let col = before.chars().count() + 1;
        let line = text[start..].split(['\n', '\r']).next().unwrap();
        let width = row.to_string().len();
        let indent = before
            .chars()
            .map(|c| if c == '\t' { '\t' } else { ' ' })
            .collect::<String>();
        Self {
            location: Some(Location {
                file: path.to_owned(),
                line: row,
                column: col,
            }),
            message: err.message,
            excerpt: format!(
                "\n{:width$} |\n{row} | {line}\n{:width$} | {indent}^",
                "", ""
            ),
        }
    }
}

// Never silently switch modules when two spellings coexist during migration.
fn import_path(base: &Path, name: &str) -> Result<PathBuf, String> {
    if name.is_empty() || name.ends_with('/') || matches!(name, "." | "..") {
        return Err("expected a module name or file path".into());
    }
    // Linux rejects a trailing `/.` after a file name. Darwin accepts it.
    let path: PathBuf = base.join(name).components().collect();
    if path.extension().is_some() {
        return Ok(path);
    }
    let mut found = None;
    for ext in ["pylos", "pls", "pyl"] {
        let candidate = path.with_extension(ext);
        let meta = match candidate.symlink_metadata() {
            Ok(meta) => meta,
            Err(e)
                if matches!(
                    e.kind(),
                    std::io::ErrorKind::NotFound | std::io::ErrorKind::NotADirectory
                ) =>
            {
                continue;
            }
            Err(e) => return Err(format!("cannot import '{}': {e}", candidate.display())),
        };
        if meta.is_symlink() && candidate.metadata().is_err() {
            return Err(format!(
                "cannot import '{}': unresolved symbolic link",
                candidate.display()
            ));
        }
        if found.is_some() {
            return Err(format!(
                "ambiguous import '{name}', include the file extension"
            ));
        }
        found = Some(candidate);
    }
    found.ok_or_else(|| format!("cannot import '{name}' (tried .pylos, .pls and .pyl)"))
}

pub fn load(path: &Path, text: String) -> Result<Vec<Source>, String> {
    load_with_diagnostic(path, text).map_err(|e| e.to_string())
}

pub fn load_with_diagnostic(path: &Path, text: String) -> Result<Vec<Source>, Diagnostic> {
    let mut loader = Loader::default();
    let id = path.canonicalize().unwrap_or_else(|_| path.to_owned());
    loader.visit(id, path.to_owned(), text)?;
    Ok(loader.files)
}

#[derive(Default)]
struct Loader {
    files: Vec<Source>,
    active: HashSet<PathBuf>,
    loaded: HashSet<PathBuf>,
}

impl Loader {
    fn visit(&mut self, id: PathBuf, path: PathBuf, text: String) -> Result<(), Diagnostic> {
        let module = crate::parse::parse(&text).map_err(|e| Diagnostic::at(&path, &text, e))?;
        if !self.files.is_empty() && !module.script.is_empty() {
            return Err(Diagnostic::at(
                &path,
                &text,
                Error::new(
                    module.script[0].at,
                    "imported files may only contain declarations and tests",
                ),
            ));
        }
        let lines = line_starts(&text).collect();
        let imports = module.imports.clone();
        let index = self.files.len();
        self.files.push(Source {
            module,
            path: path.clone(),
            text,
            lines,
        });
        self.active.insert(id.clone());
        for (at, name) in imports {
            let fail = |reason: String| self.files[index].issue(Error::new(at, reason));
            if self.active.len() >= 128 {
                return Err(fail("import nesting exceeds 128 files".into()));
            }
            let (key, display, builtin) = if name.starts_with("std/") {
                let code = match name.as_str() {
                    "std/math" => include_str!("../std/math.pylos"),
                    "std/strings" => include_str!("../std/strings.pylos"),
                    _ => return Err(fail(format!("unknown standard module '{name}'"))),
                };
                let p = PathBuf::from(format!("<{name}>"));
                (p.clone(), p, Some(code))
            } else {
                let p =
                    import_path(path.parent().unwrap_or(Path::new(".")), &name).map_err(fail)?;
                let canonical = p
                    .canonicalize()
                    .map_err(|e| fail(format!("cannot import '{}': {e}", p.display())))?;
                (canonical, p, None)
            };
            if self.active.contains(&key) {
                return Err(fail(format!("import cycle through '{name}'")));
            }
            if self.loaded.contains(&key) {
                continue;
            }
            let code = match builtin {
                Some(code) => code.to_owned(),
                None => fs::read_to_string(&key)
                    .map_err(|e| fail(format!("cannot read '{}': {e}", display.display())))?,
            };
            self.visit(key, display, code)?;
        }
        self.active.remove(&id);
        self.loaded.insert(id);
        Ok(())
    }
}
