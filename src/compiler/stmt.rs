use super::*;

impl Body<'_, '_> {
    fn enter(&mut self, is_loop: bool) {
        self.depth += 1;
        self.scopes.push(Scope {
            is_loop,
            ..Scope::default()
        });
    }

    fn leave(&mut self) {
        self.scopes.pop();
        self.depth -= 1;
        self.line("}");
    }

    fn add_local(&mut self, name: &str, v: Value) {
        self.scopes.last_mut().unwrap().names.insert(name.into(), v);
    }

    fn cleanup(&mut self, from: usize) {
        for scope in self.scopes[from..].iter().rev() {
            for code in scope.defers.iter().rev() {
                self.buf.push_str(code);
            }
        }
    }

    pub(super) fn statements(&mut self, block: &Block) -> Res<bool> {
        let mut exits = false;
        for s in block {
            if exits {
                return Err(Error::new(s.at, "unreachable statement"));
            }
            use StmtKind::*;
            match &s.kind {
                Bind {
                    name,
                    ty,
                    value,
                    mutable,
                } => {
                    if self.scopes.last().unwrap().names.contains_key(name) {
                        return Err(Error::new(s.at, format!("duplicate local '{name}'")));
                    }
                    let expected = ty
                        .as_ref()
                        .map(|t| self.prog.value_type(t, s.at))
                        .transpose()?;
                    let v = self.value(value, expected.as_ref())?;
                    let tmp = if v.storage == Storage::Temporary {
                        v
                    } else {
                        self.temp(v.ty, v.code)
                    };
                    if !mutable && let Some(origin) = self.borrow(value) {
                        self.scopes
                            .last_mut()
                            .unwrap()
                            .borrows
                            .insert(name.clone(), origin);
                    }
                    self.add_local(name, Value::place(tmp.ty, tmp.code, *mutable));
                }
                Assign(lhs, op, rhs) => {
                    let place = self.value(lhs, None)?;
                    if place.storage != Storage::Mutable {
                        return Err(Error::new(
                            lhs.at,
                            "assignment requires a mutable place, use var",
                        ));
                    }
                    let v = if op == "=" {
                        self.value(rhs, Some(&place.ty))?
                    } else {
                        let old = self.freeze(place.clone());
                        let rhs = self.value(rhs, Some(&place.ty))?;
                        self.binary(s.at, op.trim_end_matches('='), old, rhs)?
                    };
                    self.line(format!("{} = {};", place.code, v.code));
                }
                Expr(e) => {
                    if !matches!(e.kind, ExprKind::Call(..) | ExprKind::Spawn(..)) {
                        return Err(Error::new(e.at, "expected a call or assignment"));
                    }
                    self.expr(e, None)?;
                    exits = matches!(&e.kind, ExprKind::Call(name, _) if name == "panic");
                }
                Defer(e) => {
                    if !matches!(e.kind, ExprKind::Call(..)) {
                        return Err(Error::new(e.at, "defer expects a call"));
                    }
                    // Resolve names now, evaluate the call on each exit. A block
                    // keeps the deferred temporaries local to that exit path.
                    let start = self.buf.len();
                    self.line("{");
                    self.depth += 1;
                    self.expr(e, None)?;
                    self.depth -= 1;
                    self.line("}");
                    let code = self.buf.split_off(start);
                    self.scopes.last_mut().unwrap().defers.push(code);
                }
                Return(e) => {
                    let ret = self.ret.clone();
                    let code = match e {
                        Some(e) if ret.is("void") => {
                            self.value_or_void(e)?;
                            "return;".into()
                        }
                        Some(e) => {
                            let v = self.value(e, Some(&ret))?;
                            if self.borrow(e) == Some(borrow::Borrow::Local) {
                                return Err(Error::new(
                                    e.at,
                                    "cannot return a reference to local storage",
                                ));
                            }
                            format!("return {};", self.freeze(v).code)
                        }
                        None if ret.is("void") => "return;".into(),
                        None => {
                            return Err(Error::new(
                                s.at,
                                format!("expected a return value of type {ret}"),
                            ));
                        }
                    };
                    self.cleanup(0);
                    self.line(code);
                    exits = true;
                }
                If(cond, yes, no) => {
                    let c = self.value(cond, Some(&Ty::named("bool")))?;
                    self.line(format!("if ({}) {{", c.code));
                    self.enter(false);
                    let left = self.statements(yes)?;
                    self.leave();
                    if !no.is_empty() {
                        self.line("else {");
                        self.enter(false);
                        let right = self.statements(no)?;
                        self.leave();
                        exits = left && right;
                    }
                }
                While(cond, body) => {
                    self.line("for (;;) {");
                    self.enter(true);
                    let c = self.value(cond, Some(&Ty::named("bool")))?;
                    self.line(format!("if (!({})) break;", c.code));
                    self.statements(body)?;
                    self.leave();
                }
                Range {
                    name,
                    lo,
                    hi,
                    inclusive,
                    step,
                    body,
                } => {
                    let inferred = if self.known_type(lo).is_none() {
                        self.known_type(hi).filter(|t| t.int().is_some())
                    } else {
                        None
                    };
                    let l = self.value(lo, inferred.as_ref())?;
                    if l.ty.int().is_none() {
                        return Err(Error::new(lo.at, "range bounds must be integers"));
                    }
                    let l = self.freeze(l);
                    let h = self.value(hi, Some(&l.ty))?;
                    let h = self.freeze(h);
                    let ct = self.prog.cty(&l.ty);
                    let i = self.fresh();
                    let mut range = None;
                    if let Some(step) = step {
                        let delta = self.value(step, Some(&l.ty))?;
                        let delta = self.freeze(delta);
                        let dir = self.fresh();
                        let more = self.fresh();
                        let stride = self.fresh();
                        let dist = self.fresh();
                        let (a, b, d) = (&l.code, &h.code, &delta.code);
                        let cmp = if *inclusive { "<=" } else { "<" };
                        // Count the unsigned distance to the bound, even across
                        // zero. This handles INT_MIN steps and never increments
                        // a signed value beyond its representable range.
                        self.line(format!(
                            "if ({d} == 0) py_fail({}, \"zero range step\");",
                            self.loc(step.at)
                        ));
                        self.line(format!("bool {dir} = {d} > 0;"));
                        self.line(format!(
                            "bool {more} = {dir} ? {a} {cmp} {b} : {b} {cmp} {a};"
                        ));
                        self.line(format!(
                            "uint64_t {stride} = {dir} ? (uint64_t){d} : 0 - (uint64_t){d};"
                        ));
                        self.line(format!("uint64_t {dist} = {dir} ? (uint64_t){b} - (uint64_t){a} : (uint64_t){a} - (uint64_t){b};"));
                        let advance = format!("{i} = ({ct})((uint64_t){i} + (uint64_t){d})");
                        if *inclusive {
                            // A full-width inclusive range can have 2^64 values.
                            self.line(format!("for ({ct} {i} = {a}; {more}; {more} = {stride} <= {dist}, {dist} -= {stride}, {advance}) {{"));
                        } else {
                            // ceil(distance/stride) without overflowing distance.
                            self.line(format!(
                                "{dist} = {more} ? ({dist} - 1) / {stride} + 1 : 0;"
                            ));
                            self.line(format!(
                                "for ({ct} {i} = {a}; {dist}; --{dist}, {advance}) {{"
                            ));
                            if l.ty.is("i64") {
                                range = Some(StepRange {
                                    index: i.clone(),
                                    start: a.clone(),
                                    stop: b.clone(),
                                    forward: dir,
                                });
                            }
                        }
                    } else if *inclusive {
                        // The increment expression also runs on continue. Never
                        // increment the maximum representable integer.
                        let more = self.fresh();
                        self.line(format!("bool {more} = {} <= {};", l.code, h.code));
                        self.line(format!(
                            "for ({ct} {i} = {}; {more}; {more} = {i} != {1}, {i} += {more}) {{",
                            l.code, h.code
                        ));
                    } else {
                        self.line(format!(
                            "for ({ct} {i} = {}; {i} < {}; ++{i}) {{",
                            l.code, h.code
                        ));
                    }
                    self.enter(true);
                    self.scopes.last_mut().unwrap().range = range;
                    self.add_local(name, Value::place(l.ty, i, false));
                    self.statements(body)?;
                    self.leave();
                }
                Each { name, seq, body } => {
                    let v = self.value(seq, None)?;
                    let seq = self.freeze(v);
                    let (elem, len) = match seq.ty {
                        Ty::Array(n, elem) => (*elem, n.to_string()),
                        Ty::Slice(elem) => (*elem, format!("({}).len", seq.code)),
                        t if t.is("str") => (Ty::named("u8"), format!("({}).len", seq.code)),
                        t => return Err(Error::new(s.at, format!("cannot iterate over {t}"))),
                    };
                    let i = self.fresh();
                    self.line(format!("for (int64_t {i}=0; {i} < {len}; ++{i}) {{"));
                    self.enter(true);
                    let item = self.temp(elem, format!("({}).data[{i}]", seq.code));
                    self.add_local(name, Value::place(item.ty, item.code, false));
                    self.statements(body)?;
                    self.leave();
                }
                Break | Continue => {
                    let scope = self
                        .scopes
                        .iter()
                        .rposition(|s| s.is_loop)
                        .ok_or_else(|| Error::new(s.at, "loop control outside a loop"))?;
                    self.cleanup(scope);
                    self.line(if matches!(s.kind, Break) {
                        "break;"
                    } else {
                        "continue;"
                    });
                    exits = true;
                }
            }
        }
        if !exits {
            self.cleanup(self.scopes.len() - 1)
        }
        Ok(exits)
    }

    fn value_or_void(&mut self, e: &Expr) -> Res<()> {
        let v = self.expr(e, None)?;
        if !v.ty.is("void") {
            return Err(mismatch(e.at, &Ty::named("void"), &v.ty));
        }
        Ok(())
    }
}
