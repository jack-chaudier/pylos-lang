//! Diagnose provably borrowed storage without attempting ownership inference.
//! A mutable binding can be reassigned or changed through a pointer, so only
//! remember origins for immutable bindings. Function results remain unchecked.
use super::*;

#[derive(Clone, Copy, PartialEq, Eq)]
pub(super) enum Borrow {
    Local,
    View,
}

impl Body<'_, '_> {
    pub(super) fn borrow(&self, e: &Expr) -> Option<Borrow> {
        use ExprKind::*;
        match &e.kind {
            Name(n) => {
                for scope in self.scopes.iter().rev() {
                    if scope.names.contains_key(n) {
                        return scope.borrows.get(n).copied();
                    }
                }
                self.prog
                    .constants
                    .get(n)
                    .filter(|t| t.is("str"))
                    .map(|_| Borrow::View)
            }
            Str(_) => Some(Borrow::View),
            Unary(op, place) if op == "&" && self.local_place(place) => Some(Borrow::Local),
            Cast(x, Ty::Ptr(_)) => self.borrow(x),
            Slice(base, ..) => {
                if self.borrow(base) == Some(Borrow::Local)
                    || (matches!(self.known_type(base), Some(Ty::Array(..)))
                        && self.local_place(base))
                {
                    Some(Borrow::Local)
                } else {
                    Some(Borrow::View)
                }
            }
            Call(n, _) if n == "arg" => Some(Borrow::View),
            Call(n, args) if n == "text" || n == "view" => {
                self.borrow(args.first()?).or(Some(Borrow::View))
            }
            Call(n, args) if n == "data" => self.borrow(args.first()?),
            Match(_, arms) => {
                let mut all_views = !arms.is_empty();
                for (_, arm) in arms {
                    match self.borrow(arm) {
                        Some(Borrow::Local) => return Some(Borrow::Local),
                        Some(Borrow::View) => {}
                        None => all_views = false,
                    }
                }
                all_views.then_some(Borrow::View)
            }
            _ => None,
        }
    }

    // An address in a record or fixed array belongs to the enclosing place.
    // Going through a pointer or slice can reach storage supplied by a caller.
    fn local_place(&self, place: &Expr) -> bool {
        use ExprKind::*;
        match &place.kind {
            Name(n) => self.scopes.iter().any(|s| s.names.contains_key(n)),
            Field(base, _) if matches!(self.known_type(base), Some(Ty::Named(_))) => {
                self.local_place(base)
            }
            Index(base, _) if matches!(self.known_type(base), Some(Ty::Array(..))) => {
                self.local_place(base)
            }
            Field(base, _) | Index(base, _) => self.borrow(base) == Some(Borrow::Local),
            Unary(op, p) if op == "*" => self.borrow(p) == Some(Borrow::Local),
            _ => false,
        }
    }
}
