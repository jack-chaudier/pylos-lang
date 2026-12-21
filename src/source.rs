//! Source loading, local imports, and byte-offset diagnostics.
use crate::ast::{Error, Module};
use std::{
    collections::HashSet,
    fs,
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
        diagnostic(&self.path, &self.text, err)
    }
}

pub fn diagnostic(path: &Path, text: &str, err: Error) -> String {
    let pos = text.floor_char_boundary(err.at.min(text.len()));
    let prefix = &text[..pos];
    let row = prefix.bytes().filter(|&b| b == b'\n').count() + 1;
    let before = prefix.rsplit('\n').next().unwrap();
    let col = before.chars().count() + 1;
    let line = text[pos - before.len()..]
        .split('\n')
        .next()
        .unwrap()
        .trim_end_matches('\r');
    let width = row.to_string().len();
    let indent = before
        .chars()
        .map(|c| if c == '\t' { '\t' } else { ' ' })
        .collect::<String>();
    format!(
        "{}:{row}:{col}: error: {}\n{:width$} |\n{row} | {line}\n{:width$} | {indent}^",
        path.display(),
        err.message,
        "",
        ""
    )
}

pub fn load(path: &Path, text: String) -> Result<Vec<Source>, String> {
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
    fn visit(&mut self, id: PathBuf, path: PathBuf, text: String) -> Result<(), String> {
        let module = crate::parse::parse(&text).map_err(|e| diagnostic(&path, &text, e))?;
        if !self.files.is_empty() && !module.script.is_empty() {
            return Err(diagnostic(
                &path,
                &text,
                Error::new(
                    module.script[0].at,
                    "imported files may only contain declarations and tests",
                ),
            ));
        }
        let lines = std::iter::once(0)
            .chain(text.match_indices('\n').map(|(i, _)| i + 1))
            .collect();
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
            let fail = |reason: String| self.files[index].report(Error::new(at, reason));
            if self.active.len() >= 128 {
                return Err(fail("import nesting exceeds 128 files".into()));
            }
            let (key, display, builtin) = if name.starts_with("std/") {
                let code = match name.as_str() {
                    "std/math" => include_str!("../std/math.pyl"),
                    "std/strings" => include_str!("../std/strings.pyl"),
                    _ => return Err(fail(format!("unknown standard module '{name}'"))),
                };
                let p = PathBuf::from(format!("<{name}>"));
                (p.clone(), p, Some(code))
            } else {
                let mut p = path.parent().unwrap_or(Path::new(".")).join(&name);
                if p.extension().is_none() {
                    p.set_extension("pyl");
                }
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
