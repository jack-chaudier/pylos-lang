//! Expressions evaluate left-to-right. Only stable values or places escape
//! lowering, so C's unspecified argument evaluation order is immaterial.
use super::*;

impl Body<'_, '_> {
    pub(super) fn value(&mut self, e: &Expr, hint: Option<&Ty>) -> Res<Value> {
        let v = self.expr(e, hint)?;
        // Inference can nest types across many otherwise shallow bindings.
        let mut t = &v.ty;
        let mut depth = 0;
        while let Ty::Array(_, inner) | Ty::Slice(inner) | Ty::Ptr(inner) = t {
            depth += 1;
            if depth > 128 {
                return Err(Error::new(e.at, "inferred type nesting exceeds 128 levels"));
            }
            t = inner;
        }
        if v.ty.is("void") {
            return Err(Error::new(e.at, "expected a value, found void"));
        }
        if let Some(t) = hint
            && v.ty != *t
        {
            return Err(mismatch(e.at, t, &v.ty));
        }
        Ok(v)
    }

    pub(super) fn expr(&mut self, e: &Expr, hint: Option<&Ty>) -> Res<Value> {
        use ExprKind::*;
        let at = e.at;
        let int = Ty::named("i64");
        let boolean = Ty::named("bool");
        match &e.kind {
            Int(n) => self.integer(at, *n, false, hint),
            Float(n) => {
                let ty = hint
                    .filter(|t| t.float())
                    .cloned()
                    .unwrap_or(Ty::named("f64"));
                if !n.is_finite() || (ty.is("f32") && !(*n as f32).is_finite()) {
                    return Err(Error::new(at, format!("literal out of range for {ty}")));
                }
                Ok(Value::new(
                    ty.clone(),
                    format!("(({}){n:e})", self.prog.cty(&ty)),
                ))
            }
            Str(bytes) => Ok(Value::new(Ty::named("str"), string_literal(bytes))),
            Bool(v) => Ok(Value::new(boolean, v.to_string())),
            Null => {
                if let Some(t @ Ty::Ptr(_)) = hint {
                    Ok(Value::new(
                        t.clone(),
                        format!("(({})NULL)", self.prog.cty(t)),
                    ))
                } else {
                    Err(Error::new(at, "null needs a pointer type"))
                }
            }
            Name(n) => self
                .lookup(n)
                .ok_or_else(|| Error::new(at, format!("unknown name '{n}'"))),
            Call(n, args) => self.call(at, n, args, false),
            Spawn(n, args) => self.call(at, n, args, true),
            Unary(op, x) => {
                if op == "-"
                    && let Int(n) = x.kind
                {
                    return self.integer(at, n, true, hint);
                }
                let want = match op.as_str() {
                    "!" => Some(&boolean),
                    "-" | "~" | "+" => hint,
                    _ => None,
                };
                let v = self.value(x, want)?;
                let ty = v.ty.clone();
                match op.as_str() {
                    "&" if v.storage == Storage::Mutable => {
                        Ok(Value::new(ty.ptr(), format!("(&({}))", v.code)))
                    }
                    "&" => Err(Error::new(at, "taking an address requires a mutable place")),
                    "*" if matches!(ty, Ty::Ptr(_)) => {
                        let Ty::Ptr(inner) = ty else { unreachable!() };
                        let ptr = self.freeze(v);
                        self.line(format!("py_nonnull({}, {});", ptr.code, self.loc(at)));
                        Ok(Value::place(*inner, format!("(*{})", ptr.code), true))
                    }
                    "-" if ty.int().is_some() => self.binary(at, "-", Value::new(ty, "0"), v),
                    "+" | "-" if ty.numeric() => Ok(self.temp(ty, format!("{op}({})", v.code))),
                    "!" => Ok(self.temp(ty, format!("!({})", v.code))),
                    "~" if ty.int().is_some() => Ok(self.temp(ty, format!("~({})", v.code))),
                    _ => Err(Error::new(at, format!("cannot apply '{op}' to {ty}"))),
                }
            }
            Binary(op, a, b) if op == "&&" || op == "||" => {
                let lhs = self.value(a, Some(&boolean))?;
                let result = self.temp(boolean.clone(), lhs.code);
                self.line(format!(
                    "if ({}{}) {{",
                    if op == "||" { "!" } else { "" },
                    result.code
                ));
                self.depth += 1;
                let rhs = self.value(b, Some(&boolean))?;
                self.line(format!("{} = {};", result.code, rhs.code));
                self.depth -= 1;
                self.line("}");
                Ok(result)
            }
            Binary(op, a, b) => {
                let cmp = matches!(op.as_str(), "==" | "!=" | "<" | "<=" | ">" | ">=");
                let target = if cmp { None } else { hint };
                // Type hints must never emit code or evaluate the right operand.
                let inferred = if target.is_none() && self.known_type(a).is_none() {
                    self.known_type(b)
                } else {
                    None
                };
                let lhs = self.value(a, target.or(inferred.as_ref()))?;
                let lhs = self.freeze(lhs);
                let rhs = self.value(b, Some(&lhs.ty))?;
                self.binary(at, op, lhs, rhs)
            }
            Cast(x, t) => {
                let target = self.prog.value_type(t, at)?;
                let context = match x.kind {
                    Null => Some(&target),
                    Int(n) if n > i64::MAX as u64 => Some(&Ty::named("u64")),
                    _ => None,
                };
                let v = self.value(x, context)?;
                if v.ty == target {
                    return Ok(self.freeze(v));
                }
                if !(v.ty.numeric() && target.numeric()
                    || matches!((&v.ty, &target), (Ty::Ptr(_), Ty::Ptr(_)))
                    || (v.ty.is("bool") && target.int().is_some())
                    || (target.is("bool") && v.ty.int().is_some())
                    || (v.ty.int().is_some() && matches!(target, Ty::Ptr(_)))
                    || (matches!(v.ty, Ty::Ptr(_)) && target.int().is_some())
                    || (target.int().is_some()
                        && matches!(&v.ty,Ty::Named(n) if self.prog.enums.contains_key(n))))
                {
                    return Err(Error::new(at, format!("cannot cast {} to {target}", v.ty)));
                }
                let ct = self.prog.cty(&target);
                if v.ty.float()
                    && let Some((signed, bits)) = target.int()
                {
                    let exponent = bits - u32::from(signed);
                    let lo = if signed {
                        format!("-0x1p{exponent}")
                    } else {
                        "0.0".into()
                    };
                    self.line(format!("if (!({0} >= {lo} && {0} < 0x1p{exponent})) py_fail({1}, \"float outside integer range\");",v.code,self.loc(at)));
                }
                Ok(self.temp(target, format!("(({ct})({}))", v.code)))
            }
            SizeOf(t) => {
                let t = self.prog.value_type(t, at)?;
                Ok(Value::new(
                    int,
                    format!("((int64_t)sizeof({}))", self.prog.cty(&t)),
                ))
            }
            Alloc(t, n) => {
                let t = self.prog.value_type(t, at)?;
                let count = self.value(n, Some(&int))?;
                let count = self.freeze(count);
                let element = self.prog.cty(&t);
                let slice = self.prog.cty(&t.slice());
                Ok(self.temp(
                    t.slice(),
                    format!(
                        "({slice}){{py_alloc(sizeof({element}), {0}), {0}}}",
                        count.code
                    ),
                ))
            }
            Field(x, name) => {
                if let Name(n) = &x.kind
                    && self.lookup(n).is_none()
                    && let Some(en) = self.prog.enums.get(n)
                {
                    let id =
                        en.variants.iter().position(|v| v == name).ok_or_else(|| {
                            Error::new(at, format!("unknown variant '{n}.{name}'"))
                        })?;
                    return Ok(Value::new(Ty::named(n), id.to_string()));
                }
                let mut base = self.value(x, None)?;
                if let Ty::Ptr(inner) = base.ty.clone() {
                    if self.constant {
                        return Err(Error::new(
                            at,
                            "cannot dereference a pointer in a constant expression",
                        ));
                    }
                    let ptr = self.freeze(base);
                    self.line(format!("py_nonnull({}, {});", ptr.code, self.loc(at)));
                    base = Value::place(*inner, format!("(*{})", ptr.code), true);
                }
                let field = match &base.ty {
                    Ty::Named(n) => self
                        .prog
                        .fields
                        .get(n)
                        .and_then(|fields| fields.iter().find(|(f, _)| f == name)),
                    _ => None,
                }
                .ok_or_else(|| Error::new(at, format!("{} has no field '{name}'", base.ty)))?;
                Ok(Value {
                    ty: field.1.clone(),
                    code: format!("({}).f_{name}", base.code),
                    storage: base.storage,
                })
            }
            Index(x, i) => {
                let base = self.value(x, None)?;
                if let Ty::Ptr(inner) = base.ty.clone() {
                    let ptr = self.freeze(base);
                    let idx = self.value(i, Some(&int))?;
                    let idx = self.freeze(idx);
                    self.line(format!("py_nonnull({}, {});", ptr.code, self.loc(at)));
                    return Ok(Value::place(
                        *inner,
                        format!("({})[{}]", ptr.code, idx.code),
                        true,
                    ));
                }
                let (seq, element, len, storage) = self.sequence(at, base)?;
                let idx = self.value(i, Some(&int))?;
                let mut check = format!("py_index({}, {len}, {})", idx.code, self.loc(at));
                // Only the exact immutable induction variable qualifies. Compare
                // against the current view length, since a slice can be rebound.
                // If the whole interval fits, LLVM can move this test out of the
                // loop. Otherwise check each visited index at its point of use.
                if let Some(r) = self
                    .scopes
                    .iter()
                    .rev()
                    .filter_map(|s| s.range.as_ref())
                    .find(|r| r.index == idx.code)
                {
                    let (a, b, up) = (&r.start, &r.stop, &r.forward);
                    check = format!(
                        "(({up} && {a} >= 0 && {b} <= {len}) || (!{up} && {b} >= -1 && {a} < {len})) ? {} : {check}",
                        idx.code
                    );
                }
                let idx = self.temp(int, check);
                let code = format!("({}).data[{}]", seq.code, idx.code);
                // text(bytes) can alias a writable slice. Capture the byte now,
                // even though the string itself does not permit byte writes.
                if seq.ty.is("str") {
                    return Ok(self.temp(element, code));
                }
                Ok(Value {
                    ty: element,
                    code,
                    storage,
                })
            }
            Slice(x, lo, hi) => {
                let base = self.value(x, None)?;
                if matches!(base.ty, Ty::Array(..)) && base.storage != Storage::Mutable {
                    return Err(Error::new(at, "a writable slice requires a var array"));
                }
                let (seq, element, len, _) = self.sequence(at, base)?;
                let start = if let Some(l) = lo {
                    let v = self.value(l, Some(&int))?;
                    self.freeze(v).code
                } else {
                    "0".into()
                };
                let end = if let Some(h) = hi {
                    let v = self.value(h, Some(&int))?;
                    self.freeze(v).code
                } else {
                    len.clone()
                };
                self.line(format!(
                    "py_bounds({start}, {end}, {len}, {});",
                    self.loc(at)
                ));
                let ty = if seq.ty.is("str") {
                    seq.ty
                } else {
                    element.slice()
                };
                let ct = self.prog.cty(&ty);
                Ok(self.temp(
                    ty,
                    format!(
                        "({ct}){{{start} ? ({0}).data + {start} : ({0}).data, {end} - {start}}}",
                        seq.code
                    ),
                ))
            }
            Array(xs) => self.array(at, xs, None, hint),
            Repeat(x, n) => self.array(at, std::slice::from_ref(x), Some(*n), hint),
            Record(n, items) => {
                let fields = self
                    .prog
                    .fields
                    .get(n)
                    .cloned()
                    .ok_or_else(|| Error::new(at, format!("unknown struct '{n}'")))?;
                let ty = Ty::named(n);
                let result = self.temp(ty, "{0}");
                let mut seen = HashSet::new();
                for (name, expr) in items {
                    if !seen.insert(name) {
                        return Err(Error::new(expr.at, format!("duplicate field '{name}'")));
                    }
                    let (_, t) = fields
                        .iter()
                        .find(|(f, _)| f == name)
                        .ok_or_else(|| Error::new(expr.at, format!("{n} has no field '{name}'")))?;
                    let v = self.value(expr, Some(t))?;
                    self.line(format!("{}.f_{name} = {};", result.code, v.code));
                }
                if let Some((missing, _)) = fields.iter().find(|(f, _)| !seen.contains(f)) {
                    return Err(Error::new(at, format!("missing field '{missing}' for {n}")));
                }
                Ok(result)
            }
            Match(x, arms) => self.match_value(at, x, arms, hint),
        }
    }

    // A width or pointer type supplied by a non-literal peer. Leave unconstrained
    // literals open until value() applies a context, checks the range and lowers.
    pub(super) fn known_type(&self, e: &Expr) -> Option<Ty> {
        use ExprKind::*;
        match &e.kind {
            Name(n) => self.lookup(n).map(|v| v.ty),
            Call(n, args) if n == "data" => match self.known_type(args.first()?)? {
                Ty::Slice(t) => Some(Ty::Ptr(t)),
                _ => None,
            },
            Call(n, _) => self.prog.funcs.get(n).map(|s| s.ret.clone()),
            Cast(_, t) => self.prog.resolve(t, e.at).ok(),
            Record(n, _) => Some(Ty::named(n)),
            Alloc(t, _) => Some(self.prog.value_type(t, e.at).ok()?.slice()),
            Unary(op, x) => match (op.as_str(), self.known_type(x)?) {
                ("&", t) => Some(t.ptr()),
                ("*", Ty::Ptr(t)) => Some(*t),
                ("+" | "-" | "~", t) => Some(t),
                _ => None,
            },
            Field(base, field) => {
                let mut t = self.known_type(base)?;
                if let Ty::Ptr(inner) = t {
                    t = *inner;
                }
                let Ty::Named(name) = t else { return None };
                self.prog
                    .fields
                    .get(&name)?
                    .iter()
                    .find(|(f, _)| f == field)
                    .map(|(_, ty)| ty.clone())
            }
            Index(base, _) => match self.known_type(base)? {
                Ty::Array(_, t) | Ty::Slice(t) | Ty::Ptr(t) => Some(*t),
                t if t.is("str") => Some(Ty::named("u8")),
                _ => None,
            },
            Str(_) => Some(Ty::named("str")),
            Binary(op, a, b)
                if matches!(
                    op.as_str(),
                    "+" | "-" | "*" | "/" | "%" | "&" | "|" | "^" | "<<" | ">>"
                ) =>
            {
                self.known_type(a).or_else(|| self.known_type(b))
            }
            Match(_, arms) => arms.iter().find_map(|(_, body)| self.known_type(body)),
            _ => None,
        }
    }

    fn integer(&self, at: Pos, n: u64, negative: bool, hint: Option<&Ty>) -> Res<Value> {
        let ty = hint
            .filter(|t| t.int().is_some())
            .cloned()
            .unwrap_or(Ty::named("i64"));
        let (signed, bits) = ty.int().unwrap();
        let limit = (1u128 << (bits - u32::from(signed))) - 1 + u128::from(negative);
        if (negative && !signed) || u128::from(n) > limit {
            return Err(Error::new(
                at,
                format!("integer literal out of range for {ty}"),
            ));
        }
        let code = if negative && n == 1 << 63 {
            "INT64_MIN".into()
        } else if negative {
            format!("(-INT64_C({n}))")
        } else if signed {
            format!("INT64_C({n})")
        } else {
            format!("UINT64_C({n})")
        };
        Ok(Value::new(ty, code))
    }

    fn sequence(&mut self, at: Pos, v: Value) -> Res<(Value, Ty, String, Storage)> {
        match v.ty.clone() {
            Ty::Array(n, t) => {
                let storage = v.storage;
                Ok((v, *t, n.to_string(), storage))
            }
            Ty::Slice(t) => {
                let v = self.freeze(v);
                let len = format!("({}).len", v.code);
                Ok((v, *t, len, Storage::Mutable))
            }
            t if t.is("str") => {
                let v = self.freeze(v);
                let len = format!("({}).len", v.code);
                Ok((v, Ty::named("u8"), len, Storage::Immutable))
            }
            _ => Err(Error::new(at, format!("cannot index {}", v.ty))),
        }
    }

    fn array(
        &mut self,
        at: Pos,
        xs: &[Expr],
        repeat: Option<usize>,
        hint: Option<&Ty>,
    ) -> Res<Value> {
        let n = repeat.unwrap_or(xs.len());
        let Some(first) = xs.first() else {
            return Err(Error::new(at, "fixed arrays cannot be empty"));
        };
        let hint = match hint {
            Some(Ty::Array(_, elem)) => Some(elem.as_ref()),
            _ => None,
        };
        let inferred = if hint.is_none() && self.known_type(first).is_none() {
            xs.iter().skip(1).find_map(|x| self.known_type(x))
        } else {
            None
        };
        let first = self.value(first, hint.or(inferred.as_ref()))?;
        let elem = first.ty.clone();
        let ty = self
            .prog
            .value_type(&Ty::Array(n, Box::new(elem.clone())), at)?;
        let name = self.fresh();
        let ct = self.prog.cty(&ty);
        self.line(format!("{ct} {name};"));
        if repeat.is_some() {
            let i = self.fresh();
            self.line(format!(
                "for (int64_t {i} = 0; {i} < {n}; ++{i}) {name}.data[{i}] = {};",
                first.code
            ));
        } else {
            self.line(format!("{name}.data[0] = {};", first.code));
            for (i, x) in xs.iter().enumerate().skip(1) {
                let v = self.value(x, Some(&elem))?;
                self.line(format!("{name}.data[{i}] = {};", v.code));
            }
        }
        Ok(Value::new(ty, name))
    }

    pub(super) fn binary(&mut self, at: Pos, op: &str, l: Value, r: Value) -> Res<Value> {
        let ty = l.ty;
        if ty != r.ty {
            return Err(mismatch(at, &ty, &r.ty));
        }
        let a = l.code;
        let b = r.code;
        let boolean = Ty::named("bool");
        let unsupported = || Error::new(at, format!("operator '{op}' is not defined for {ty}"));
        if matches!(op, "==" | "!=") {
            if ty.is("str") {
                return Ok(self.temp(
                    boolean,
                    format!("{}py_str_eq({a}, {b})", if op == "!=" { "!" } else { "" }),
                ));
            }
            if !(ty.numeric()
                || ty.is("bool")
                || matches!(&ty, Ty::Ptr(_))
                || matches!(&ty,Ty::Named(n) if self.prog.enums.contains_key(n)))
            {
                return Err(unsupported());
            }
            return Ok(self.temp(boolean, format!("({a}) {op} ({b})")));
        }
        if !ty.numeric() {
            return Err(unsupported());
        }
        if matches!(op, "<" | ">" | "<=" | ">=") {
            return Ok(self.temp(boolean, format!("({a}) {op} ({b})")));
        }
        if ty.float() {
            if !matches!(op, "+" | "-" | "*" | "/") {
                return Err(unsupported());
            }
            return Ok(self.temp(ty, format!("({a}) {op} ({b})")));
        }
        let (signed, width) = ty.int().unwrap();
        let ct = self.prog.cty(&ty);
        let loc = self.loc(at);
        // Unsigned intermediates avoid C signed overflow and narrow integer
        // promotion traps. Narrow back to the source width after each operation.
        let code = match op {
            "+" | "-" | "*" | "&" | "|" | "^" => format!("((uint64_t)({a}) {op} (uint64_t)({b}))"),
            "/" | "%" => {
                let divisor = self.temp(ty.clone(), b).code;
                self.line(format!(
                    "if ({divisor} == 0) py_fail({loc}, \"division by zero\");"
                ));
                if signed {
                    self.line(format!("if (({a}) == INT{width}_MIN && {divisor} == -1) py_fail({loc}, \"integer division overflow\");"));
                }
                format!("({a}) {op} {divisor}")
            }
            "<<" | ">>" => {
                let shift = self.temp(ty.clone(), b).code;
                self.line(format!("if ((uint64_t){shift} >= {width}) py_fail({loc}, \"shift count out of range\");"));
                let from = if op == ">>" && signed {
                    "int64_t"
                } else {
                    "uint64_t"
                };
                format!("(({from})({a}) {op} {shift})")
            }
            _ => return Err(unsupported()),
        };
        Ok(self.temp(ty, format!("({ct})({code})")))
    }

    fn match_value(
        &mut self,
        at: Pos,
        x: &Expr,
        arms: &[(Option<Expr>, Expr)],
        hint: Option<&Ty>,
    ) -> Res<Value> {
        let subject = self.value(x, None)?;
        let subject = self.freeze(subject);
        let mut seen = HashSet::new();
        let mut wildcard = false;
        let out = self.fresh();
        let mut ty = hint
            .cloned()
            .or_else(|| arms.iter().find_map(|(_, body)| self.known_type(body)));
        // Use a single-iteration loop so copied defer blocks never repeat a
        // function-scoped label. Unselected patterns and arms stay lazy.
        let start = self.buf.len();
        self.line("do {");
        self.depth += 1;
        for (pattern, body) in arms {
            if wildcard {
                return Err(Error::new(body.at, "unreachable arm after '_'"));
            }
            if let Some(pattern) = pattern {
                let pat = self.value(pattern, Some(&subject.ty))?;
                // Only literal constants and enum variants have a stable C
                // spelling. Do not treat arbitrary repeated reads as constants.
                if pat.storage == Storage::Expression && !seen.insert(pat.code.clone()) {
                    return Err(Error::new(pattern.at, "duplicate match pattern"));
                }
                let cond = self.binary(pattern.at, "==", subject.clone(), pat)?;
                self.line(format!("if ({}) {{", cond.code));
            } else {
                wildcard = true;
                self.line("{");
            }
            self.depth += 1;
            let v = self.value(body, ty.as_ref())?;
            ty = Some(v.ty);
            self.line(format!("{out} = {};", v.code));
            self.line("break;");
            self.depth -= 1;
            self.line("}");
        }
        let exhaustive = match &subject.ty {
            Ty::Named(n) if n == "bool" => seen.contains("true") && seen.contains("false"),
            Ty::Named(n) if self.prog.enums.contains_key(n) => {
                (0..self.prog.enums[n].variants.len()).all(|i| seen.contains(&i.to_string()))
            }
            _ => false,
        };
        if !wildcard && !exhaustive {
            return Err(Error::new(at, "non-exhaustive match, add a '_ => ...' arm"));
        }
        if !wildcard {
            self.line(format!(
                "py_fail({}, \"invalid match value\");",
                self.loc(at)
            ))
        }
        self.depth -= 1;
        self.line("} while (0);");
        let ty = ty.ok_or_else(|| Error::new(at, "empty match"))?;
        let ct = self.prog.cty(&ty);
        if self.emit {
            self.buf.insert_str(
                start,
                &format!("{}{ct} {out};\n", "    ".repeat(self.depth)),
            );
        }
        Ok(Value::new(ty, out))
    }
}
