//! Recursive descent for declarations and statements, Pratt parsing for expressions.
use crate::{
    ast::*,
    lex::{Token, TokenKind as K, lex},
};

pub fn parse(source: &str) -> Res<Module> {
    let mut tokens = lex(source)?;
    // Only the innermost delimiter matters. For example, match arms inside
    // a call still have significant newlines, unlike the arguments themselves.
    let mut delimiters = Vec::new();
    tokens.retain_mut(|t| {
        match t.kind {
            K::LineComment => return false,
            K::BlockComment => {
                if !source[t.start..t.end].contains(['\n', '\r']) {
                    return false;
                }
                t.kind = K::Newline;
            }
            K::Symbol(open @ ("(" | "[" | "{")) => delimiters.push(open),
            K::Symbol(")" | "]" | "}") => {
                delimiters.pop();
            }
            _ => {}
        }
        t.kind != K::Newline || matches!(delimiters.last(), None | Some(&"{"))
    });
    Parser {
        tokens,
        i: 0,
        depth: 0,
        height: 0,
    }
    .module()
}

struct Parser {
    tokens: Vec<Token>,
    i: usize,
    // Recursion and tree height are different. A flat chain of additions
    // takes little parser stack but creates a deeply nested left operand.
    depth: usize,
    height: usize,
}

const MAX_DEPTH: usize = 64;
const MAX_HEIGHT: usize = 64;
const CAST: u8 = 11;
const PREFIX: u8 = 12;

fn keyword(s: &str) -> bool {
    matches!(
        s,
        "import"
            | "fn"
            | "extern"
            | "test"
            | "struct"
            | "enum"
            | "const"
            | "let"
            | "var"
            | "return"
            | "defer"
            | "if"
            | "else"
            | "while"
            | "for"
            | "in"
            | "break"
            | "continue"
            | "match"
            | "spawn"
            | "as"
            | "alloc"
            | "sizeof"
            | "true"
            | "false"
            | "null"
            | "and"
            | "or"
            | "not"
    )
}

impl Parser {
    fn kind(&self) -> &K {
        &self.tokens[self.i].kind
    }
    fn at(&self) -> Pos {
        self.tokens[self.i].start
    }

    fn error(&self, msg: impl Into<String>) -> Error {
        Error::new(self.at(), msg)
    }

    fn enter(&mut self) -> Res<()> {
        if self.depth >= MAX_DEPTH {
            return Err(self.error("syntax nesting is too deep"));
        }
        self.depth += 1;
        Ok(())
    }

    fn is(&self, text: &str) -> bool {
        match self.kind() {
            K::Symbol(s) => *s == text,
            K::Ident(s) => s == text,
            _ => false,
        }
    }

    fn eat(&mut self, text: &str) -> bool {
        if !self.is(text) {
            return false;
        }
        self.i += 1;
        true
    }

    fn expect(&mut self, text: &str) -> Res<()> {
        if self.eat(text) {
            Ok(())
        } else {
            Err(self.error(format!("expected '{text}'")))
        }
    }

    fn lines(&mut self) {
        while matches!(self.kind(), K::Newline) {
            self.i += 1;
        }
    }

    fn separators(&mut self) -> bool {
        let start = self.i;
        while matches!(self.kind(), K::Newline | K::Symbol(";")) {
            self.i += 1;
        }
        self.i != start
    }

    fn statement_end(&self) -> bool {
        matches!(self.kind(), K::Eof | K::Newline | K::Symbol(";" | "}"))
    }

    fn finish(&mut self) -> Res<()> {
        if !self.statement_end() {
            return Err(self.error("expected a newline or ';'"));
        }
        self.separators();
        Ok(())
    }

    fn name(&mut self) -> Res<String> {
        let K::Ident(s) = self.kind() else {
            return Err(self.error("expected an identifier"));
        };
        if keyword(s) {
            return Err(self.error(format!("expected an identifier, found keyword '{s}'")));
        }
        let s = s.clone();
        self.i += 1;
        Ok(s)
    }

    fn label(&mut self, what: &str) -> Res<String> {
        let K::Str(bytes) = self.kind() else {
            return Err(self.error(format!("expected a quoted {what}")));
        };
        let s = std::str::from_utf8(bytes)
            .map_err(|_| self.error(format!("{what} must be valid UTF-8")))?
            .to_owned();
        self.i += 1;
        Ok(s)
    }

    fn length(&mut self) -> Res<usize> {
        let K::Int(n) = self.kind() else {
            return Err(self.error("expected an integer array length"));
        };
        let n = usize::try_from(*n).map_err(|_| self.error("array length is too large"))?;
        self.i += 1;
        Ok(n)
    }

    fn ty(&mut self) -> Res<Ty> {
        self.enter()?;
        let ty = if self.eat("*") {
            Ty::Ptr(Box::new(self.ty()?))
        } else if self.eat("[") {
            if self.eat("]") {
                Ty::Slice(Box::new(self.ty()?))
            } else {
                let n = self.length()?;
                self.expect("]")?;
                Ty::Array(n, Box::new(self.ty()?))
            }
        } else {
            if !matches!(self.kind(), K::Ident(_)) {
                return Err(self.error("expected a type"));
            }
            Ty::Named(self.name()?)
        };
        self.depth -= 1;
        Ok(ty)
    }

    fn param(&mut self) -> Res<Param> {
        let at = self.at();
        let name = self.name()?;
        self.eat(":");
        Ok(Param {
            at,
            name,
            ty: self.ty()?,
        })
    }

    // A braced list (fields, variants or match arms) also accepts line and
    // statement separators. Parenthesized and bracketed lists require commas.
    fn list<T>(&mut self, end: &str, mut item: impl FnMut(&mut Self) -> Res<T>) -> Res<Vec<T>> {
        let mut items = Vec::new();
        self.lines();
        while !self.eat(end) {
            if matches!(self.kind(), K::Eof) {
                return Err(self.error(format!("expected '{end}'")));
            }
            items.push(item(self)?);
            if self.eat(",") {
                self.lines();
            } else if !(self.is(end) || end == "}" && self.separators()) {
                return Err(self.error(format!("expected ',' or '{end}'")));
            }
        }
        Ok(items)
    }

    fn binding(&mut self) -> Res<(String, Option<Ty>, Expr)> {
        let name = self.name()?;
        let ty = if self.eat(":") || matches!(self.kind(), K::Ident(_) | K::Symbol("*" | "[")) {
            Some(self.ty()?)
        } else {
            None
        };
        self.expect("=")?;
        let value = self.expr()?;
        Ok((name, ty, value))
    }

    fn module(mut self) -> Res<Module> {
        let mut module = Module {
            imports: vec![],
            records: vec![],
            enums: vec![],
            funcs: vec![],
            constants: vec![],
            script: vec![],
        };
        self.separators();
        while !matches!(self.kind(), K::Eof) {
            let at = self.at();
            if self.eat("import") {
                module.imports.push((at, self.label("import path")?));
            } else if self.eat("struct") {
                let name = self.name()?;
                self.lines();
                self.expect("{")?;
                let fields = self.list("}", Self::param)?;
                module.records.push(Record { at, name, fields });
            } else if self.eat("enum") {
                let name = self.name()?;
                self.lines();
                self.expect("{")?;
                let variants = self.list("}", Self::name)?;
                module.enums.push(Enum { at, name, variants });
            } else if self.eat("const") {
                let (name, ty, value) = self.binding()?;
                module.constants.push((at, name, ty, value));
            } else if self.eat("test") {
                let name = self.label("test name")?;
                module.funcs.push(Func {
                    at,
                    name,
                    params: vec![],
                    ret: Ty::named("void"),
                    body: self.block()?,
                    external: false,
                    test: true,
                });
            } else if self.is("fn") || self.is("extern") {
                module.funcs.push(self.function()?);
            } else {
                module.script.push(self.statement()?);
            }
            self.finish()?;
        }
        Ok(module)
    }

    fn function(&mut self) -> Res<Func> {
        let at = self.at();
        let external = self.eat("extern");
        self.expect("fn")?;
        let name = self.name()?;
        self.expect("(")?;
        let params = self.list(")", Self::param)?;
        let ret = if self.eat("->") {
            self.lines();
            self.ty()?
        } else {
            Ty::named("void")
        };
        let body = if external {
            if self.is("{") || self.is("=>") {
                return Err(self.error("extern functions cannot have bodies"));
            }
            vec![]
        } else {
            self.lines();
            if self.eat("=>") {
                let expr = self.expr()?;
                vec![Stmt {
                    at: expr.at,
                    kind: StmtKind::Return(Some(expr)),
                }]
            } else {
                self.block()?
            }
        };
        Ok(Func {
            at,
            name,
            params,
            ret,
            body,
            external,
            test: false,
        })
    }

    fn block(&mut self) -> Res<Block> {
        self.lines();
        self.expect("{")?;
        let mut body = Vec::new();
        self.separators();
        while !self.eat("}") {
            if matches!(self.kind(), K::Eof) {
                return Err(self.error("expected '}' to close block"));
            }
            body.push(self.statement()?);
            self.finish()?;
        }
        Ok(body)
    }

    fn statement(&mut self) -> Res<Stmt> {
        self.enter()?;
        let at = self.at();
        let kind = if self.is("let") || self.is("var") {
            let mutable = self.is("var");
            self.i += 1;
            let (name, ty, value) = self.binding()?;
            StmtKind::Bind {
                name,
                ty,
                value,
                mutable,
            }
        } else if matches!(self.kind(), K::Ident(_))
            && matches!(self.tokens[self.i + 1].kind, K::Symbol(":="))
        {
            let name = self.name()?;
            self.expect(":=")?;
            StmtKind::Bind {
                name,
                ty: None,
                value: self.expr()?,
                mutable: true,
            }
        } else if self.eat("return") {
            StmtKind::Return(if self.statement_end() {
                None
            } else {
                Some(self.expr()?)
            })
        } else if self.eat("defer") {
            StmtKind::Defer(self.expr()?)
        } else if self.eat("break") {
            StmtKind::Break
        } else if self.eat("continue") {
            StmtKind::Continue
        } else if self.eat("while") {
            StmtKind::While(self.header()?, self.block()?)
        } else if self.eat("if") {
            let cond = self.header()?;
            let yes = self.block()?;
            let checkpoint = self.i;
            self.lines();
            let no = if self.eat("else") {
                self.lines();
                if self.is("if") {
                    vec![self.statement()?]
                } else {
                    self.block()?
                }
            } else {
                self.i = checkpoint;
                vec![]
            };
            StmtKind::If(cond, yes, no)
        } else if self.eat("for") {
            let name = self.name()?;
            self.expect("in")?;
            let first = self.header()?;
            if self.is("..") || self.is("..=") {
                let inclusive = self.is("..=");
                self.i += 1;
                StmtKind::Range {
                    name,
                    lo: first,
                    hi: self.header()?,
                    inclusive,
                    step: if self.eat("by") {
                        Some(Box::new(self.header()?))
                    } else {
                        None
                    },
                    body: self.block()?,
                }
            } else {
                StmtKind::Each {
                    name,
                    seq: first,
                    body: self.block()?,
                }
            }
        } else {
            let lhs = self.expr()?;
            if let K::Symbol(
                op @ ("=" | "+=" | "-=" | "*=" | "/=" | "%=" | "&=" | "|=" | "^=" | "<<=" | ">>="),
            ) = *self.kind()
            {
                self.i += 1;
                StmtKind::Assign(lhs, op.into(), self.expr()?)
            } else {
                StmtKind::Expr(lhs)
            }
        };
        self.depth -= 1;
        Ok(Stmt { at, kind })
    }

    fn expr(&mut self) -> Res<Expr> {
        self.pratt(0, true)
    }

    // In 'if ready { ... }' the brace starts a block. Parentheses and
    // argument lists start fresh expression contexts, allowing record literals.
    fn header(&mut self) -> Res<Expr> {
        self.pratt(0, false)
    }

    fn infix(&self) -> Option<(&'static str, u8)> {
        let op = match self.kind() {
            K::Ident(s) if s == "and" => "&&",
            K::Ident(s) if s == "or" => "||",
            K::Symbol(op) => *op,
            _ => return None,
        };
        let precedence = match op {
            "||" => 1,
            "&&" => 2,
            "|" => 3,
            "^" => 4,
            "&" => 5,
            "==" | "!=" => 6,
            "<" | "<=" | ">" | ">=" => 7,
            "<<" | ">>" => 8,
            "+" | "-" => 9,
            "*" | "/" | "%" => 10,
            _ => return None,
        };
        Some((op, precedence))
    }

    fn grow(&mut self) -> Res<()> {
        self.height += 1;
        if self.height > MAX_HEIGHT {
            return Err(self.error("expression is too deeply nested"));
        }
        Ok(())
    }

    fn pratt(&mut self, min: u8, records: bool) -> Res<Expr> {
        self.enter()?;
        self.lines();
        let outer = std::mem::take(&mut self.height);
        let at = self.at();
        let mut lhs = self.prefix(records)?;
        self.grow()?;
        loop {
            let kind = if self.eat(".") {
                self.lines();
                ExprKind::Field(Box::new(lhs), self.name()?)
            } else if self.eat("[") {
                self.index(lhs)?
            } else if min <= CAST && self.eat("as") {
                self.lines();
                ExprKind::Cast(Box::new(lhs), self.ty()?)
            } else if let Some((op, precedence)) = self.infix() {
                if precedence < min {
                    break;
                }
                self.i += 1;
                let rhs = self.pratt(precedence + 1, records)?;
                ExprKind::Binary(op.into(), Box::new(lhs), Box::new(rhs))
            } else {
                break;
            };
            self.grow()?;
            lhs = Expr { at, kind };
        }
        self.height = outer.max(self.height);
        self.depth -= 1;
        Ok(lhs)
    }

    fn prefix(&mut self, records: bool) -> Res<Expr> {
        let at = self.at();
        let kind = match self.kind() {
            K::Int(n) => {
                let n = *n;
                self.i += 1;
                ExprKind::Int(n)
            }
            K::Float(n) => {
                let n = *n;
                self.i += 1;
                ExprKind::Float(n)
            }
            K::Str(bytes) => {
                let bytes = bytes.clone();
                self.i += 1;
                ExprKind::Str(bytes)
            }
            K::Symbol("(") => {
                self.i += 1;
                let expr = self.expr()?;
                self.expect(")")?;
                return Ok(expr);
            }
            K::Symbol("[") => {
                self.i += 1;
                self.array()?
            }
            K::Symbol(op @ ("-" | "+" | "!" | "~" | "&" | "*")) => {
                let op = *op;
                self.i += 1;
                ExprKind::Unary(op.into(), Box::new(self.pratt(PREFIX, records)?))
            }
            K::Ident(_) => self.word_expr(records)?,
            _ => return Err(self.error("expected an expression")),
        };
        Ok(Expr { at, kind })
    }

    fn word_expr(&mut self, records: bool) -> Res<ExprKind> {
        if self.eat("true") {
            return Ok(ExprKind::Bool(true));
        }
        if self.eat("false") {
            return Ok(ExprKind::Bool(false));
        }
        if self.eat("null") {
            return Ok(ExprKind::Null);
        }
        if self.eat("not") {
            return Ok(ExprKind::Unary(
                "!".into(),
                Box::new(self.pratt(PREFIX, records)?),
            ));
        }
        if self.eat("match") {
            let subject = self.header()?;
            self.lines();
            self.expect("{")?;
            let arms = self.list("}", |p| {
                let pattern = if p.eat("_") { None } else { Some(p.expr()?) };
                p.expect("=>")?;
                Ok((pattern, p.expr()?))
            })?;
            return Ok(ExprKind::Match(Box::new(subject), arms));
        }
        if self.eat("spawn") {
            let name = self.name()?;
            self.expect("(")?;
            return Ok(ExprKind::Spawn(name, self.list(")", Self::expr)?));
        }
        if self.eat("alloc") {
            self.expect("(")?;
            let ty = self.ty()?;
            self.expect(",")?;
            let count = self.expr()?;
            self.eat(",");
            self.expect(")")?;
            return Ok(ExprKind::Alloc(ty, Box::new(count)));
        }
        if self.eat("sizeof") {
            self.expect("(")?;
            let ty = self.ty()?;
            self.expect(")")?;
            return Ok(ExprKind::SizeOf(ty));
        }
        let name = self.name()?;
        if self.eat("(") {
            Ok(ExprKind::Call(name, self.list(")", Self::expr)?))
        } else if records && self.eat("{") {
            let fields = self.list("}", |p| {
                let field = p.name()?;
                p.expect(":")?;
                Ok((field, p.expr()?))
            })?;
            Ok(ExprKind::Record(name, fields))
        } else {
            Ok(ExprKind::Name(name))
        }
    }

    fn array(&mut self) -> Res<ExprKind> {
        if self.eat("]") {
            return Ok(ExprKind::Array(vec![]));
        }
        let first = self.expr()?;
        if self.eat(";") {
            let n = self.length()?;
            self.expect("]")?;
            return Ok(ExprKind::Repeat(Box::new(first), n));
        }
        let mut values = vec![first];
        while !self.eat("]") {
            self.expect(",")?;
            if self.eat("]") {
                break;
            }
            values.push(self.expr()?);
        }
        Ok(ExprKind::Array(values))
    }

    fn index(&mut self, base: Expr) -> Res<ExprKind> {
        let lo = if self.is("..") {
            None
        } else {
            Some(Box::new(self.expr()?))
        };
        if self.eat("..") {
            let hi = if self.is("]") {
                None
            } else {
                Some(Box::new(self.expr()?))
            };
            self.expect("]")?;
            Ok(ExprKind::Slice(Box::new(base), lo, hi))
        } else {
            if self.is("..=") {
                return Err(self.error("slices use an exclusive '..' upper bound"));
            }
            self.expect("]")?;
            Ok(ExprKind::Index(Box::new(base), lo.unwrap()))
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use ExprKind as E;
    use StmtKind as S;

    fn expression(source: &str) -> Expr {
        let mut module = parse(source).unwrap();
        assert_eq!(module.script.len(), 1);
        let S::Expr(expr) = module.script.pop().unwrap().kind else {
            panic!("expected expression")
        };
        expr
    }

    fn binary<'a>(expr: &'a Expr, op: &str) -> (&'a Expr, &'a Expr) {
        let E::Binary(actual, left, right) = &expr.kind else {
            panic!("expected binary {op}")
        };
        assert_eq!(actual, op);
        (left, right)
    }

    #[test]
    fn declarations_and_types() {
        let m = parse(
            r#"#! pylos
            import "std/math"
            struct Pair {
                left *[4][]int
                right: str,
            }
            enum Side { Left, Right }
            const width int = 4
            const age: int = 8
            extern fn abs(x i32) -> i32
            fn sum(
                a int,
                b: int,
            ) -> int =>
                a + b
            fn main() {}
            test "two plus two" { assert(sum(2, 2) == 4) }
        "#,
        )
        .unwrap();
        assert_eq!(m.imports[0].1, "std/math");
        assert_eq!(
            m.records[0].fields[0].ty,
            Ty::Ptr(Box::new(Ty::Array(
                4,
                Box::new(Ty::Slice(Box::new(Ty::named("int"))))
            )))
        );
        assert_eq!(m.enums[0].variants, ["Left", "Right"]);
        assert_eq!(m.constants[0].2, Some(Ty::named("int")));
        assert!(m.funcs[0].external && m.funcs[0].body.is_empty());
        assert_eq!(m.funcs[1].params.len(), 2);
        assert!(matches!(m.funcs[1].body[0].kind, S::Return(Some(_))));
        assert_eq!(m.funcs[2].ret, Ty::named("void"));
        assert!(m.funcs[3].test);
        assert_eq!(m.funcs[3].name, "two plus two");
        assert!(m.script.is_empty());
    }

    #[test]
    fn operators_bind_and_associate() {
        let e = expression("not a or b and 9 - 4 - 1 == -xs[0].field as int + 2 * 3");
        let (not, and) = binary(&e, "||");
        assert!(matches!(&not.kind, E::Unary(op, _) if op == "!"));
        let (_, eq) = binary(and, "&&");
        let (difference, sum) = binary(eq, "==");
        binary(binary(difference, "-").0, "-");
        let (cast, product) = binary(sum, "+");
        binary(product, "*");
        let E::Cast(neg, _) = &cast.kind else {
            panic!()
        };
        let E::Unary(op, field) = &neg.kind else {
            panic!()
        };
        assert_eq!(op, "-");
        assert!(matches!(&field.kind, E::Field(index, _) if matches!(index.kind, E::Index(..))));

        let e = expression("a | b ^ c & d != e >= f << g + h % i");
        let mut node = &e;
        for op in ["|", "^", "&", "!=", ">=", "<<", "+", "%"] {
            node = binary(node, op).1;
        }
        for op in ["+", "-", "~", "!", "&", "*"] {
            assert!(
                matches!(expression(&format!("{op}x")).kind, E::Unary(actual, _) if actual == op)
            );
        }
    }

    #[test]
    fn headers_and_control_flow() {
        let m = parse(
            "for i in 0..=max { if done { break }\nelse if skip { continue } else { run(i) } }
            for x in xs { while x < limit { step() } }
            for i in a..b { }
            if accepts(Pair { left: 0, right: 1 }) { return }
            if (Flag { flag: true }).flag { return 1 }",
        )
        .unwrap();
        let S::Range {
            inclusive: true,
            body,
            ..
        } = &m.script[0].kind
        else {
            panic!()
        };
        let S::If(_, yes, no) = &body[0].kind else {
            panic!()
        };
        assert!(matches!(yes[0].kind, S::Break));
        assert!(matches!(&no[0].kind, S::If(_, inner, _) if matches!(inner[0].kind, S::Continue)));
        let S::Each { seq, body, .. } = &m.script[1].kind else {
            panic!()
        };
        assert!(matches!(seq.kind, E::Name(_)));
        assert!(matches!(body[0].kind, S::While(..)));
        assert!(matches!(
            m.script[2].kind,
            S::Range {
                inclusive: false,
                ..
            }
        ));
        assert!(
            matches!(&m.script[3].kind, S::If(_, yes, _) if matches!(yes[0].kind, S::Return(None)))
        );
    }

    #[test]
    fn arrays_slices_pointers_and_threads() {
        let m = parse(
            "let a = [1, 2, 3,]; var z [4]int = [0; 4]
            p := alloc(int, sizeof([3]int))
            defer free(p)
            *p <<= 1
            let t = spawn worker(a[1..2], a[..2], a[1..], a[..])
            let q *int = null",
        )
        .unwrap();
        assert!(
            matches!(&m.script[0].kind, S::Bind { mutable: false, value: Expr {kind:E::Array(xs),..}, .. } if xs.len()==3)
        );
        assert!(matches!(
            &m.script[1].kind,
            S::Bind {
                mutable: true,
                value: Expr {
                    kind: E::Repeat(_, 4),
                    ..
                },
                ..
            }
        ));
        let S::Bind {
            value,
            mutable: true,
            ..
        } = &m.script[2].kind
        else {
            panic!()
        };
        assert!(matches!(&value.kind, E::Alloc(_, n) if matches!(n.kind, E::SizeOf(_))));
        assert!(matches!(m.script[3].kind, S::Defer(_)));
        assert!(matches!(&m.script[4].kind, S::Assign(_, op, _) if op == "<<="));
        let S::Bind { value, .. } = &m.script[5].kind else {
            panic!()
        };
        let E::Spawn(name, args) = &value.kind else {
            panic!()
        };
        assert_eq!(name, "worker");
        assert_eq!(args.len(), 4);
        for (i, arg) in args.iter().enumerate() {
            let E::Slice(_, lo, hi) = &arg.kind else {
                panic!()
            };
            assert_eq!((lo.is_none(), hi.is_none()), (i & 1 != 0, i & 2 != 0));
        }
        assert!(matches!(
            &m.script[6].kind,
            S::Bind {
                value: Expr { kind: E::Null, .. },
                ..
            }
        ));
    }

    #[test]
    fn comments_and_multiline_expressions() {
        let e = expression(
            r#"f(
            match color {
                Color.Red => Person {
                    name: "Ada" // keep this newline
                    age: 30
                }
                _ => fallback
            },
            2.5 /* inline */ +
                3,
            '\n',
        )"#,
        );
        let E::Call(_, args) = e.kind else { panic!() };
        let E::Match(_, arms) = &args[0].kind else {
            panic!()
        };
        assert!(matches!(arms[0].0.as_ref().unwrap().kind, E::Field(..)));
        assert!(matches!(&arms[0].1.kind, E::Record(_, fields) if fields.len()==2));
        assert!(arms[1].0.is_none());
        assert!(matches!(binary(&args[1], "+").0.kind, E::Float(2.5)));
        assert!(matches!(args[2].kind, E::Int(10)));
        assert_eq!(parse("a() /*\n*/ b()").unwrap().script.len(), 2);
    }

    #[test]
    fn malformed_input_has_source_offsets() {
        for (src, message) in [
            ("let x 4", "'='"),
            ("fn f(a int b int) {}", "','"),
            ("let y = (1", "')'"),
            ("fn f() {", "'}'"),
            ("struct X x int", "'{'"),
            ("import 1", "quoted"),
            ("import \"\\xff\"", "UTF-8"),
            ("if x { let y = 2 z() }", "newline"),
            ("x[1..=2]", "exclusive"),
            ("extern fn f() {}", "extern"),
            ("let if = 1", "keyword"),
            ("match n { 1 = 2 }", "'=>'"),
            ("spawn task", "'('"),
            ("f()()", "newline"),
        ] {
            let err = parse(src).unwrap_err();
            assert!(err.message.contains(message), "{src}: {err:?}");
            assert!(src.is_char_boundary(err.at));
        }
        let src = "let a = \"π\"\nlet b = )";
        assert_eq!(parse(src).unwrap_err().at, src.find(')').unwrap());
    }

    #[test]
    fn guards_recursive_syntax_and_flat_chains_but_allows_wide_lists() {
        for input in [
            "f(".repeat(1000),
            "if true {".repeat(1000),
            "if true {} else ".repeat(1000),
            "match 1 { 1 => ".repeat(1000),
            "Q { x: ".repeat(1000),
            "!".repeat(1000),
            format!("let p {}int = null", "*".repeat(1000)),
            format!("x{}", ".a".repeat(1000)),
            format!("{}0", "1+".repeat(1000)),
            format!("({}0){}", "1+".repeat(40), ".x".repeat(40)),
        ] {
            assert!(parse(&input).unwrap_err().message.contains("deep"));
        }
        assert!(parse(&format!("f({})", "1,".repeat(1000))).is_ok());
    }
}
