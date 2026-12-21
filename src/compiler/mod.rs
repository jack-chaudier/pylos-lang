//! Check declarations first, then lower typed function bodies to sequenced C11.
//! No generated C is handed to the system toolchain until all checks succeed.
mod calls;
mod expr;
mod stmt;
mod types;
use crate::{ast::*, source::Source};
use std::collections::{BTreeMap, BTreeSet, HashMap, HashSet};
use std::fmt::Write;

#[derive(Clone)]
struct Sig {
    params: Vec<Ty>,
    ret: Ty,
    external: bool,
}

#[derive(Default)]
struct Program<'a> {
    files: &'a [Source],
    records: BTreeMap<String, (usize, &'a Record)>,
    fields: HashMap<String, Vec<(String, Ty)>>,
    enums: HashMap<String, &'a Enum>,
    funcs: HashMap<String, Sig>,
    constants: HashMap<String, Ty>,
    aggregates: BTreeMap<String, Ty>,
    spawned: BTreeSet<String>,
}

#[derive(Clone)]
struct Value {
    ty: Ty,
    code: String,
    // None for rvalues. A place can be read-only or writable.
    place: Option<bool>,
}
impl Value {
    fn new(ty: Ty, code: impl Into<String>) -> Self {
        Self {
            ty,
            code: code.into(),
            place: None,
        }
    }
    fn place(ty: Ty, code: impl Into<String>, mutable: bool) -> Self {
        Self {
            ty,
            code: code.into(),
            place: Some(mutable),
        }
    }
}

#[derive(Default)]
struct Scope {
    names: HashMap<String, Value>,
    defers: Vec<String>,
    is_loop: bool,
    range: Option<StepRange>,
}

// Captured, stable C temporaries for an exclusive stepped int range.
struct StepRange {
    index: String,
    start: String,
    stop: String,
    forward: String,
}

struct Body<'p, 'a> {
    prog: &'p mut Program<'a>,
    src: &'a Source,
    ret: Ty,
    scopes: Vec<Scope>,
    buf: String,
    next: usize,
    depth: usize,
}

fn c_string(bytes: &[u8]) -> String {
    let mut s = String::from("\"");
    for b in bytes {
        match b {
            b'"' => s.push_str("\\\""),
            b'\\' => s.push_str("\\\\"),
            b' '..=b'~' if *b != b'?' => s.push(*b as char),
            _ => write!(s, "\\{b:03o}").unwrap(),
        }
    }
    s.push('"');
    s
}
fn string_literal(bytes: &[u8]) -> String {
    format!(
        "((py_str){{(const uint8_t *){}, {}}})",
        c_string(bytes),
        bytes.len()
    )
}
fn mismatch(at: Pos, expected: &Ty, got: &Ty) -> Error {
    Error::new(at, format!("expected {expected}, found {got}"))
}

pub fn compile(files: &[Source], tests: bool) -> Result<String, String> {
    if files.is_empty() {
        return Err("no source files".into());
    }
    let mut p = Program {
        files,
        ..Program::default()
    };
    let mut names = HashSet::new();
    for (i, src) in files.iter().enumerate() {
        let mut declare = |name: &str, at: Pos| {
            if types::builtin(name).is_some() || calls::builtin(name) {
                Err(src.report(Error::new(at, format!("'{name}' is a built-in name"))))
            } else if !names.insert(name.to_string()) {
                Err(src.report(Error::new(at, format!("duplicate declaration '{name}'"))))
            } else {
                Ok(())
            }
        };
        for r in &src.module.records {
            declare(&r.name, r.at)?;
            p.records.insert(r.name.clone(), (i, r));
            let ty = Ty::named(&r.name);
            p.aggregates.insert(ty.tag(), ty);
        }
        for e in &src.module.enums {
            declare(&e.name, e.at)?;
            if e.variants.is_empty() {
                return Err(src.report(Error::new(e.at, "an enum needs at least one variant")));
            }
            let mut seen = HashSet::new();
            for v in &e.variants {
                if !seen.insert(v) {
                    return Err(src.report(Error::new(e.at, format!("duplicate variant '{v}'"))));
                }
            }
            p.enums.insert(e.name.clone(), e);
        }
        for f in &src.module.funcs {
            if !f.test {
                declare(&f.name, f.at)?
            }
            if !f.test && f.name == "main" && (f.external || i != 0) {
                return Err(src.report(Error::new(f.at, "main must be defined in the entry file")));
            }
        }
        for (at, name, _, _) in &src.module.constants {
            declare(name, *at)?;
        }
    }
    let mut protos = String::new();
    for src in files {
        for r in &src.module.records {
            let mut fields = vec![];
            for field in &r.fields {
                if fields.iter().any(|(name, _)| name == &field.name) {
                    return Err(src.report(Error::new(
                        field.at,
                        format!("duplicate field '{}'", field.name),
                    )));
                }
                let ty = p
                    .value_type(&field.ty, field.at)
                    .map_err(|e| src.report(e))?;
                p.cty(&ty);
                fields.push((field.name.clone(), ty));
            }
            p.fields.insert(r.name.clone(), fields);
        }
        for f in &src.module.funcs {
            if f.test {
                continue;
            }
            let mut params = vec![];
            let mut seen = HashSet::new();
            for param in &f.params {
                if !seen.insert(&param.name) {
                    return Err(src.report(Error::new(
                        param.at,
                        format!("duplicate parameter '{}'", param.name),
                    )));
                }
                params.push(
                    p.value_type(&param.ty, param.at)
                        .map_err(|e| src.report(e))?,
                );
            }
            let ret = p.resolve(&f.ret, f.at).map_err(|e| src.report(e))?;
            if f.name == "main"
                && (!params.is_empty() || !(ret.is("void") || ret.is("i32") || ret.is("i64")))
            {
                return Err(src.report(Error::new(
                    f.at,
                    "main takes no parameters and returns void, i32 or int",
                )));
            }
            let sig = Sig {
                params,
                ret,
                external: f.external,
            };
            let mut proto = p.signature(&f.name, &sig);
            if f.external {
                write!(proto, " __asm__(PY_SYMBOL \"{}\")", f.name).unwrap();
            }
            writeln!(protos, "{proto};").unwrap();
            p.funcs.insert(f.name.clone(), sig);
        }
    }
    let script = &files[0].module.script;
    if !script.is_empty() && p.funcs.contains_key("main") {
        return Err(files[0].report(Error::new(
            script[0].at,
            "choose top-level statements or fn main(), not both",
        )));
    }
    // Resolve pure constants in dependency order, including forward references.
    let mut globals = String::new();
    let mut init = String::new();
    let mut pending = vec![];
    for src in files {
        for (at, name, ty, expr) in &src.module.constants {
            let mut deps = vec![];
            const_deps(expr, &mut deps).map_err(|e| src.report(e))?;
            pending.push((src, *at, name, ty, expr, deps));
        }
    }
    let all: HashSet<_> = pending.iter().map(|x| x.2.as_str()).collect();
    while !pending.is_empty() {
        let before = pending.len();
        let mut next = vec![];
        for (src, at, name, ty, expr, deps) in pending {
            if deps
                .iter()
                .any(|&n| all.contains(n) && !p.constants.contains_key(n))
            {
                next.push((src, at, name, ty, expr, deps));
                continue;
            }
            let ty = ty
                .as_ref()
                .map(|t| p.value_type(t, at))
                .transpose()
                .map_err(|e| src.report(e))?;
            let mut b = Body::new(&mut p, src, Ty::named("void"));
            let value = b.value(expr, ty.as_ref()).map_err(|e| src.report(e))?;
            b.line(format!("pyc_{name} = {};", value.code));
            writeln!(init, "    {{\n{}    }}", b.buf).unwrap();
            writeln!(globals, "static {} pyc_{name};", p.cty(&value.ty)).unwrap();
            p.constants.insert(name.clone(), value.ty);
        }
        if next.len() == before {
            let (src, at, name, ..) = next[0];
            return Err(src.report(Error::new(at, format!("cyclic constant '{name}'"))));
        }
        pending = next;
    }
    let mut bodies = String::new();
    let mut test_names = vec![];
    for src in files {
        for f in &src.module.funcs {
            if f.external {
                continue;
            }
            let (header, sig) = if f.test {
                let id = test_names.len();
                test_names.push(f.name.as_str());
                (
                    format!("static void pytest_{id}(void)"),
                    Sig {
                        params: vec![],
                        ret: Ty::named("void"),
                        external: false,
                    },
                )
            } else {
                let sig = p.funcs[&f.name].clone();
                (p.signature(&f.name, &sig), sig)
            };
            let mut b = Body::new(&mut p, src, sig.ret.clone());
            for (i, (param, ty)) in f.params.iter().zip(sig.params).enumerate() {
                b.scopes[0]
                    .names
                    .insert(param.name.clone(), Value::place(ty, format!("a{i}"), false));
            }
            let exits = b.statements(&f.body).map_err(|e| src.report(e))?;
            if !sig.ret.is("void") && !exits {
                return Err(src.report(Error::new(
                    f.at,
                    format!("'{}' must return {} on every path", f.name, sig.ret),
                )));
            }
            writeln!(bodies, "{header} {{\n{}}}\n", b.buf).unwrap();
        }
    }
    let mut entry = String::new();
    if !script.is_empty() {
        let mut b = Body::new(&mut p, &files[0], Ty::named("void"));
        b.statements(script).map_err(|e| files[0].report(e))?;
        writeln!(bodies, "static void py_script(void) {{\n{}}}", b.buf).unwrap();
    }
    if tests {
        for (i, label) in test_names.iter().enumerate() {
            writeln!(
                entry,
                "    py_out_str({});\n    fflush(stdout);\n    pytest_{i}();\n    puts(\"ok\");",
                string_literal(format!("test {label} ... ").as_bytes())
            )
            .unwrap();
        }
        writeln!(entry, "    puts(\"{} passed\");", test_names.len()).unwrap();
    } else if let Some(main) = p.funcs.get("main") {
        if main.ret.is("void") {
            entry.push_str("    pyf_main();\n")
        } else {
            entry.push_str("    return (int)pyf_main();\n")
        }
    } else if !script.is_empty() {
        entry.push_str("    py_script();\n")
    }
    let wrappers = p.wrappers();
    let types = p.definitions()?;
    Ok(format!(
        "{}\n{}\n{types}\n{globals}\n{protos}\n{wrappers}\n{bodies}\nint main(int argc, char **argv) {{\n    py_argc = argc;\n    py_argv = argv;\n{init}{entry}    return 0;\n}}\n",
        include_str!("../../runtime/pylos.h"),
        include_str!("../../runtime/backend.h")
    ))
}

fn const_deps<'a>(expr: &'a Expr, names: &mut Vec<&'a str>) -> Res<()> {
    use ExprKind::*;
    match &expr.kind {
        Name(n) => names.push(n),
        Bool(_) | Null | Int(_) | Float(_) | Str(_) | SizeOf(_) => {}
        Unary(op, v) if op != "*" && op != "&" => const_deps(v, names)?,
        Cast(v, _) | Repeat(v, _) => const_deps(v, names)?,
        Field(v, _) => const_deps(v, names)?,
        Binary(_, a, b) => {
            const_deps(a, names)?;
            const_deps(b, names)?
        }
        Array(xs) => {
            for v in xs {
                const_deps(v, names)?
            }
        }
        Record(_, fields) => {
            for (_, v) in fields {
                const_deps(v, names)?
            }
        }
        _ => return Err(Error::new(expr.at, "expected a constant expression")),
    }
    Ok(())
}

impl Program<'_> {
    fn signature(&mut self, name: &str, sig: &Sig) -> String {
        let mut args = sig
            .params
            .iter()
            .enumerate()
            .map(|(i, t)| format!("{} a{i}", self.cty(t)))
            .collect::<Vec<_>>();
        if args.is_empty() {
            args.push("void".into())
        }
        let linkage = if sig.external { "extern" } else { "static" };
        format!(
            "{linkage} {} pyf_{name}({})",
            self.cty(&sig.ret),
            args.join(", ")
        )
    }
    fn wrappers(&mut self) -> String {
        let mut code = String::new();
        for name in self.spawned.clone() {
            let sig = self.funcs[&name].clone();
            let args: Vec<_> = sig
                .params
                .iter()
                .enumerate()
                .map(|(i, t)| format!("{} a{i}", self.cty(t)))
                .collect();
            let fields = if args.is_empty() {
                "uint8_t dummy".into()
            } else {
                args.join("; ")
            };
            let params = if args.is_empty() {
                "void".into()
            } else {
                args.join(", ")
            };
            let values = (0..args.len())
                .map(|i| format!("v.a{i}"))
                .collect::<Vec<_>>()
                .join(", ");
            writeln!(
                code,
                "typedef struct {{ {fields}; }} pytask_{name};
static void *pyentry_{name}(void *raw) {{
    pytask_{name} v = *(pytask_{name} *)raw;
    free(raw);
    pyf_{name}({values});
    return NULL;
}}
static py_thread pyspawn_{name}({params}) {{
    pytask_{name} *v = py_alloc(sizeof(*v), 1);"
            )
            .unwrap();
            for i in 0..args.len() {
                writeln!(code, "    v->a{i} = a{i};").unwrap()
            }
            writeln!(code, "    return py_spawn(pyentry_{name}, v);\n}}").unwrap();
        }
        code
    }
}

impl<'p, 'a> Body<'p, 'a> {
    fn new(prog: &'p mut Program<'a>, src: &'a Source, ret: Ty) -> Self {
        Self {
            prog,
            src,
            ret,
            scopes: vec![Scope::default()],
            buf: String::new(),
            next: 0,
            depth: 1,
        }
    }
    fn line(&mut self, s: impl AsRef<str>) {
        writeln!(self.buf, "{}{}", "    ".repeat(self.depth), s.as_ref()).unwrap()
    }
    fn fresh(&mut self) -> String {
        self.next += 1;
        format!("v{}", self.next)
    }
    fn loc(&self, at: Pos) -> String {
        format!(
            "{}, {}",
            c_string(self.src.path.to_string_lossy().as_bytes()),
            self.src.line(at)
        )
    }
    fn temp(&mut self, ty: Ty, code: impl AsRef<str>) -> Value {
        let name = self.fresh();
        let ct = self.prog.cty(&ty);
        self.line(format!("{ct} {name} = {};", code.as_ref()));
        Value::new(ty, name)
    }
    fn freeze(&mut self, v: Value) -> Value {
        if v.place.is_some() {
            self.temp(v.ty, v.code)
        } else {
            v
        }
    }
    fn lookup(&self, name: &str) -> Option<Value> {
        for s in self.scopes.iter().rev() {
            if let Some(v) = s.names.get(name) {
                return Some(v.clone());
            }
        }
        self.prog
            .constants
            .get(name)
            .map(|t| Value::place(t.clone(), format!("pyc_{name}"), false))
    }
}
