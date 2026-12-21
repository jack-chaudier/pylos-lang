/// Byte offset in the original file. Each module retains its own source.
pub type Pos = usize;
#[derive(Debug, Clone)]
pub struct Error {
    pub at: Pos,
    pub message: String,
}
impl Error {
    pub fn new(at: Pos, message: impl Into<String>) -> Self {
        Self {
            at,
            message: message.into(),
        }
    }
}
pub type Res<T> = Result<T, Error>;
#[derive(Debug, Clone, PartialEq, Eq, Hash)]
pub enum Ty {
    Named(String),
    Ptr(Box<Ty>),
    Array(usize, Box<Ty>),
    Slice(Box<Ty>),
}
impl Ty {
    pub fn named(name: &str) -> Self {
        Self::Named(name.to_string())
    }
}
#[derive(Debug)]
pub struct Module {
    pub imports: Vec<(Pos, String)>,
    pub records: Vec<Record>,
    pub enums: Vec<Enum>,
    pub funcs: Vec<Func>,
    pub constants: Vec<(Pos, String, Option<Ty>, Expr)>,
    pub script: Block,
}
#[derive(Debug)]
pub struct Record {
    pub at: Pos,
    pub name: String,
    pub fields: Vec<Param>,
}
#[derive(Debug)]
pub struct Enum {
    pub at: Pos,
    pub name: String,
    pub variants: Vec<String>,
}
#[derive(Debug, Clone)]
pub struct Param {
    pub at: Pos,
    pub name: String,
    pub ty: Ty,
}
#[derive(Debug)]
pub struct Func {
    pub at: Pos,
    pub name: String,
    pub params: Vec<Param>,
    pub ret: Ty,
    pub body: Block,
    pub external: bool,
    pub test: bool,
}
pub type Block = Vec<Stmt>;
#[derive(Debug)]
pub struct Stmt {
    pub at: Pos,
    pub kind: StmtKind,
}
#[derive(Debug)]
pub enum StmtKind {
    Bind {
        name: String,
        ty: Option<Ty>,
        value: Expr,
        mutable: bool,
    },
    Assign(Expr, String, Expr),
    Expr(Expr),
    Return(Option<Expr>),
    Defer(Expr),
    If(Expr, Block, Block),
    While(Expr, Block),
    Range {
        name: String,
        lo: Expr,
        hi: Expr,
        inclusive: bool,
        step: Option<Box<Expr>>,
        body: Block,
    },
    Each {
        name: String,
        seq: Expr,
        body: Block,
    },
    Break,
    Continue,
}
#[derive(Debug, Clone)]
pub struct Expr {
    pub at: Pos,
    pub kind: ExprKind,
}
#[derive(Debug, Clone)]
pub enum ExprKind {
    Int(u64),
    Float(f64),
    Str(Vec<u8>),
    Bool(bool),
    Null,
    Name(String),
    Unary(String, Box<Expr>),
    Binary(String, Box<Expr>, Box<Expr>),
    Call(String, Vec<Expr>),
    Field(Box<Expr>, String),
    Index(Box<Expr>, Box<Expr>),
    Slice(Box<Expr>, Option<Box<Expr>>, Option<Box<Expr>>),
    Cast(Box<Expr>, Ty),
    Array(Vec<Expr>),
    Repeat(Box<Expr>, usize),
    Record(String, Vec<(String, Expr)>),
    Match(Box<Expr>, Vec<(Option<Expr>, Expr)>),
    Alloc(Ty, Box<Expr>),
    SizeOf(Ty),
    Spawn(String, Vec<Expr>),
}
