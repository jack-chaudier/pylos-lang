//! Intrinsics are checked at the call site. Ordinary calls use the collected
//! signatures, so declarations can appear after use and recurse mutually.
use super::*;

pub(super) fn builtin(n: &str) -> bool {
    matches!(
        n,
        "print"
            | "println"
            | "assert"
            | "panic"
            | "len"
            | "argc"
            | "arg"
            | "join"
            | "free"
            | "read_file"
            | "write_file"
            | "stdin"
            | "parse_int"
            | "format_int"
            | "concat"
            | "time"
            | "sleep"
            | "data"
            | "view"
            | "text"
    )
}

impl Body<'_, '_> {
    fn invoke(&mut self, ret: Ty, code: String) -> Value {
        if ret.is("void") {
            self.line(format!("{code};"));
            Value::new(ret, "")
        } else {
            self.temp(ret, code)
        }
    }
    pub(super) fn call(&mut self, at: Pos, name: &str, args: &[Expr], spawn: bool) -> Res<Value> {
        let arity = |n: usize| {
            if args.len() == n {
                Ok(())
            } else {
                Err(Error::new(
                    at,
                    format!("'{name}' expects {n} arguments, got {}", args.len()),
                ))
            }
        };
        let void = Ty::named("void");
        let int = Ty::named("i64");
        let string = Ty::named("str");
        let float = Ty::named("f64");
        let loc = self.loc(at);
        if !builtin(name) {
            let sig = self
                .prog
                .funcs
                .get(name)
                .cloned()
                .ok_or_else(|| Error::new(at, format!("unknown function '{name}'")))?;
            arity(sig.params.len())?;
            let mut params = Vec::new();
            for (arg, t) in args.iter().zip(&sig.params) {
                let v = self.value(arg, Some(t))?;
                params.push(self.freeze(v).code);
            }
            let params = params.join(", ");
            if spawn {
                if !sig.ret.is("void") {
                    return Err(Error::new(at, "spawn expects a function returning void"));
                }
                self.prog.spawned.insert(name.into());
                return Ok(self.temp(Ty::named("thread"), format!("pyspawn_{name}({params})")));
            }
            return Ok(self.invoke(sig.ret, format!("pyf_{name}({params})")));
        }
        if spawn {
            return Err(Error::new(at, "spawn expects a named function"));
        }
        if matches!(name, "print" | "println") {
            let mut values = vec![];
            for arg in args {
                let v = self.value(arg, None)?;
                values.push(self.freeze(v));
            }
            self.line("{\npy_out out;\nout.file = stdout;\nout.len = 0;\nout.locked = false;");
            for v in values {
                let code = v.code;
                let output = match v.ty {
                    t if t.is("str") => format!("py_out_str(&out, {code});"),
                    t if t.is("bool") => format!("py_out_bool(&out, {code});"),
                    t if t.float() => format!("py_out_float(&out, {code}, {});", t.is("f32")),
                    t if t.int().is_some_and(|(s, _)| !s) => {
                        format!("py_out_digits(&out, {code}, false);")
                    }
                    t if t.int().is_some() => format!("py_out_int(&out, {code});"),
                    Ty::Ptr(_) => format!("py_out_ptr(&out, {code});"),
                    Ty::Named(ref n) if self.prog.enums.contains_key(n) => {
                        format!("py_out_int(&out, {code});")
                    }
                    t => return Err(Error::new(at, format!("cannot print {t}"))),
                };
                self.line(output);
            }
            if name == "println" {
                self.line("py_out_byte(&out, '\\n');")
            }
            self.line("py_out_end(&out);\n}");
            return Ok(Value::new(void, ""));
        }
        let expected = match name {
            "argc" | "stdin" | "time" => vec![],
            "arg" | "format_int" => vec![Some(int.clone())],
            "panic" | "read_file" | "parse_int" => vec![Some(string.clone())],
            "concat" | "write_file" => vec![Some(string.clone()), Some(string.clone())],
            "assert" => vec![Some(Ty::named("bool"))],
            "sleep" => vec![Some(float.clone())],
            "join" => vec![Some(Ty::named("thread"))],
            "view" => vec![None, Some(int.clone())],
            "text" => vec![Some(Ty::named("u8").slice())],
            _ => vec![None],
        };
        arity(expected.len())?;
        let mut values = vec![];
        for (arg, t) in args.iter().zip(expected) {
            let v = self.value(arg, t.as_ref())?;
            if name == "len"
                && let Ty::Array(n, _) = v.ty
            {
                return Ok(Value::new(int, format!("INT64_C({n})")));
            }
            values.push(self.freeze(v));
        }
        if name == "free" && self.borrow(&args[0]).is_some() {
            return Err(Error::new(
                args[0].at,
                "cannot free borrowed storage, free the original allocation",
            ));
        }
        let a = values.first().map_or("", |v| v.code.as_str());
        let b = values.get(1).map_or("", |v| v.code.as_str());
        let (ret, code) = match name {
            "argc" => (int, "(int64_t)py_argc - 1".into()),
            "arg" => (string, format!("py_arg({a}, {loc})")),
            "stdin" => (string, format!("py_read(stdin, {loc})")),
            "read_file" => (string, format!("py_read_file({a}, {loc})")),
            "write_file" => (void, format!("py_write_file({a}, {b}, {loc})")),
            "concat" => (string, format!("py_concat({a}, {b})")),
            "format_int" => (string, format!("py_format_int({a})")),
            "parse_int" => (int, format!("py_parse_int({a}, {loc})")),
            "panic" => (void, format!("py_panic({a}, {loc})")),
            "assert" => (
                void,
                format!("if (!({a})) py_fail({loc}, \"assertion failed\")"),
            ),
            "time" => (float, "py_time()".into()),
            "sleep" => (void, format!("py_sleep({a}, {loc})")),
            "join" => (void, format!("py_join({a}, {loc})")),
            "len" if values[0].ty.is("str") || matches!(values[0].ty, Ty::Slice(_)) => {
                (int, format!("({a}).len"))
            }
            "free" if matches!(values[0].ty, Ty::Ptr(_)) => (void, format!("free({a})")),
            "free" if values[0].ty.is("str") || matches!(values[0].ty, Ty::Slice(_)) => {
                (void, format!("free((void *)({a}).data)"))
            }
            "text" => (string, format!("(py_str){{({a}).data, ({a}).len}}")),
            "data" => {
                let Ty::Slice(t) = &values[0].ty else {
                    return Err(Error::new(at, "data expects a slice"));
                };
                (t.ptr(), format!("({a}).data"))
            }
            "view" => {
                let Ty::Ptr(t) = &values[0].ty else {
                    return Err(Error::new(at, "view expects a pointer and a length"));
                };
                let ty = t.slice();
                let ct = self.prog.cty(&ty);
                self.line(format!(
                    "if ({b} < 0 || ({b} && !({a}))) py_fail({loc}, \"invalid view\");"
                ));
                (ty, format!("({ct}){{{a}, {b}}}"))
            }
            _ => {
                return Err(Error::new(
                    at,
                    format!("cannot apply '{name}' to {}", values[0].ty),
                ));
            }
        };
        Ok(self.invoke(ret, code))
    }
}
