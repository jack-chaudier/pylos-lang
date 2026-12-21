use super::{Diagnostic, Program};
use crate::ast::{Error, Pos, Res, Ty};
use std::{
    alloc::Layout,
    collections::{HashMap, HashSet},
    fmt,
};

impl fmt::Display for Ty {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Named(n) => f.write_str(n),
            Self::Ptr(t) => write!(f, "*{t}"),
            Self::Array(n, t) => write!(f, "[{n}]{t}"),
            Self::Slice(t) => write!(f, "[]{t}"),
        }
    }
}

pub fn builtin(n: &str) -> Option<&'static str> {
    Some(match n {
        "i64" | "int" => "i64",
        "u64" | "uint" => "u64",
        "u8" | "byte" => "u8",
        "i8" => "i8",
        "i16" => "i16",
        "i32" => "i32",
        "u16" => "u16",
        "u32" => "u32",
        "f32" => "f32",
        "f64" | "float" => "f64",
        "bool" => "bool",
        "str" => "str",
        "thread" => "thread",
        "void" => "void",
        _ => return None,
    })
}

impl Ty {
    pub fn is(&self, n: &str) -> bool {
        matches!(self, Self::Named(s) if s == n)
    }
    pub fn int(&self) -> Option<(bool, u32)> {
        match self {
            Self::Named(n)
                if matches!(
                    n.as_str(),
                    "i8" | "i16" | "i32" | "i64" | "u8" | "u16" | "u32" | "u64"
                ) =>
            {
                Some((n.starts_with('i'), n[1..].parse().unwrap()))
            }
            _ => None,
        }
    }
    pub fn float(&self) -> bool {
        self.is("f64") || self.is("f32")
    }
    pub fn numeric(&self) -> bool {
        self.int().is_some() || self.float()
    }
    pub fn ptr(&self) -> Ty {
        Ty::Ptr(Box::new(self.clone()))
    }
    pub fn slice(&self) -> Ty {
        Ty::Slice(Box::new(self.clone()))
    }
    pub fn tag(&self) -> String {
        match self {
            Self::Named(n) => format!("n{n}"),
            Self::Ptr(t) => format!("p{}", t.tag()),
            Self::Array(n, t) => format!("a{n}_{}", t.tag()),
            Self::Slice(t) => format!("s{}", t.tag()),
        }
    }
}
impl Program<'_> {
    pub fn resolve(&self, t: &Ty, at: Pos) -> Res<Ty> {
        Ok(match t {
            Ty::Named(n) => {
                if let Some(b) = builtin(n) {
                    Ty::named(b)
                } else if self.records.contains_key(n) || self.enums.contains_key(n) {
                    t.clone()
                } else {
                    return Err(Error::new(at, format!("unknown type '{n}'")));
                }
            }
            Ty::Ptr(inner) => self.value_type(inner, at)?.ptr(),
            Ty::Slice(inner) => self.value_type(inner, at)?.slice(),
            Ty::Array(n, inner) => {
                if *n == 0 || *n > i32::MAX as usize {
                    return Err(Error::new(at, "array length must be in 1..=2147483647"));
                }
                Ty::Array(*n, Box::new(self.value_type(inner, at)?))
            }
        })
    }
    pub fn value_type(&self, t: &Ty, at: Pos) -> Res<Ty> {
        let ty = self.resolve(t, at)?;
        if ty.is("void") {
            return Err(Error::new(at, "expected a value type, found void"));
        }
        Ok(ty)
    }

    // All user names are prefixed. Array wrappers give fixed arrays value semantics
    // when passed to a function, assigned, or returned.
    pub fn cty(&mut self, ty: &Ty) -> String {
        match ty {
            Ty::Named(n) => match n.as_str() {
                "i8" | "i16" | "i32" | "i64" => format!("int{}_t", &n[1..]),
                "u8" | "u16" | "u32" | "u64" => format!("uint{}_t", &n[1..]),
                "str" => "py_str".into(),
                "thread" => "py_thread".into(),
                "f64" => "double".into(),
                "f32" => "float".into(),
                "void" | "bool" => n.clone(),
                _ if self.enums.contains_key(n) => "int32_t".into(),
                _ => format!("pyt_{}", ty.tag()),
            },
            Ty::Ptr(t) => format!("{} *", self.cty(t)),
            Ty::Array(_, inner) | Ty::Slice(inner) => {
                let tag = ty.tag();
                if !self.aggregates.contains_key(&tag) {
                    self.cty(inner);
                    self.aggregates.insert(tag.clone(), ty.clone());
                }
                format!("pyt_{tag}")
            }
        }
    }
    pub fn definitions(&mut self) -> Result<String, Diagnostic> {
        let mut result = String::new();
        let mut done = HashMap::new();
        let mut active = HashSet::new();
        for tag in self.aggregates.keys() {
            result.push_str(&format!("typedef struct pyt_{tag} pyt_{tag};\n"));
        }
        for ty in self.aggregates.values().cloned().collect::<Vec<_>>() {
            self.define(&ty, &mut done, &mut active, &mut result)?;
        }
        Ok(result)
    }
    fn define(
        &mut self,
        ty: &Ty,
        done: &mut HashMap<Ty, Layout>,
        active: &mut HashSet<Ty>,
        result: &mut String,
    ) -> Result<Layout, Diagnostic> {
        if let Some(&layout) = done.get(ty) {
            return Ok(layout);
        }
        // Size and alignment for the supported 64-bit C ABIs. Use C field
        // order and tail padding. Actual sizeof expressions still go to C.
        match ty {
            Ty::Ptr(_) => return Ok(Layout::new::<u64>()),
            Ty::Named(n) if !self.records.contains_key(n) => {
                return Ok(match n.as_str() {
                    "bool" | "i8" | "u8" => Layout::new::<u8>(),
                    "i16" | "u16" => Layout::new::<u16>(),
                    "i64" | "u64" | "f64" | "thread" => Layout::new::<u64>(),
                    "str" => Layout::new::<[u64; 2]>(),
                    _ => Layout::new::<u32>(), // i32, u32, f32 and enums
                });
            }
            _ => {}
        }
        if active.len() > 128 || !active.insert(ty.clone()) {
            let name = active
                .iter()
                .filter_map(|t| match t {
                    Ty::Named(n) => Some(n),
                    _ => None,
                })
                .min();
            let msg = format!(
                "recursive or excessively nested value type '{ty}', use a pointer to break cycles"
            );
            if let Some(name) = name {
                let (file, record) = self.records[name];
                return Err(self.files[file].issue(Error::new(record.at, msg)));
            }
            return Err(msg.into());
        }
        let too_large = || format!("type '{ty}' is too large for the 64-bit C backend");
        let mut fields = String::new();
        let layout = match ty {
            Ty::Named(n) => {
                let mut layout = Layout::new::<()>();
                for (name, t) in self.fields[n].clone() {
                    let field = self.define(&t, done, active, result)?;
                    layout = layout.extend(field).map_err(|_| too_large())?.0;
                    fields.push_str(&format!("    {} f_{name};\n", self.cty(&t)));
                }
                if fields.is_empty() {
                    fields.push_str("    uint8_t empty;\n");
                    layout = Layout::new::<u8>();
                }
                layout.pad_to_align()
            }
            Ty::Array(n, t) => {
                let element = self.define(t, done, active, result)?;
                fields.push_str(&format!("    {} data[{n}];\n", self.cty(t)));
                let bytes = element.size().checked_mul(*n).ok_or_else(too_large)?;
                Layout::from_size_align(bytes, element.align()).map_err(|_| too_large())?
            }
            Ty::Slice(t) => {
                fields.push_str(&format!("    {} *data;\n    int64_t len;\n", self.cty(t)));
                Layout::new::<[u64; 2]>()
            }
            Ty::Ptr(_) => unreachable!(),
        };
        // All fixed arrays lower to C structs. Clang rejects records whose
        // size is at least 2^60 bytes, even inside an unevaluated sizeof.
        if layout.size() >= 1 << 60 {
            return Err(too_large().into());
        }
        if !self.checking {
            result.push_str(&format!("struct pyt_{} {{\n{fields}}};\n", ty.tag()));
        }
        active.remove(ty);
        done.insert(ty.clone(), layout);
        Ok(layout)
    }
}
