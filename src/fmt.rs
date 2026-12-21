//! Layout over the shared lexer. Copy token spans verbatim, including comments
//! and escaped literals. Never join source lines (newlines can end statements).

use crate::{
    ast::{Error, Res},
    lex::{TokenKind, lex},
};

#[derive(Clone, Copy, PartialEq)]
enum Group {
    Root,
    Block,
    Struct,
    Enum,
    Match,
    Record,
    Params,
    ExternParams,
    Parens,
    ArrayType,
    Brackets,
}

impl Group {
    fn expanded(self) -> bool {
        matches!(self, Self::Block | Self::Struct | Self::Enum | Self::Match)
    }

    fn closing(self) -> &'static str {
        match self {
            Self::Root => "",
            Self::Params | Self::ExternParams | Self::Parens => ")",
            Self::ArrayType | Self::Brackets => "]",
            _ => "}",
        }
    }
}

struct Frame {
    group: Group,
    // Keep a pending control header across calls and indexes in its condition.
    header: Option<Group>,
    // A match expression can itself be the condition of an if or a loop.
    pending_matches: usize,
}

#[derive(Default)]
struct Previous<'a> {
    text: &'a str,
    operand: bool,
    prefix: bool,
    // The next token may start a type, e.g. after a parameter name.
    ty: bool,
}

fn space(prev: &Previous, text: &str) -> bool {
    let left = prev.text;
    if matches!(text, "," | ";" | ":" | ")" | "]" | "?") || matches!(left, "(" | "[") {
        return false;
    }
    if text == "}" {
        return left != "{";
    }
    if matches!(left, "." | ".." | "..=") || matches!(text, "." | ".." | "..=") {
        // Don't create a range or a decimal literal from separate tokens.
        return (left.ends_with('.') && text.starts_with('.'))
            || (left == "." && text.as_bytes()[0].is_ascii_digit())
            || (left == ".." && text.starts_with('='));
    }
    if prev.prefix {
        // Two address operators must not become logical AND.
        return (left == "&" && text.starts_with('&')) || text.starts_with('=');
    }
    if matches!(text, "(" | "[") && prev.operand && !prev.ty {
        return false;
    }
    true
}

/// Format with four-space indentation. Preserve explicit separators, including
/// semicolons in repeated array literals.
pub fn format(source: &str) -> Res<String> {
    use Group::*;
    use TokenKind::*;

    let tokens = lex(source)?;
    let mut out = String::with_capacity(source.len());
    let mut stack = vec![Frame {
        group: Root,
        header: None,
        pending_matches: 0,
    }];
    let mut prev = Previous::default();
    let mut lines = 0;
    let mut split = false;
    let mut comment = false;

    for tok in tokens {
        let text = &source[tok.start..tok.end];
        match tok.kind {
            Eof => break,
            Newline => {
                lines = (lines + 1).min(2);
                continue;
            }
            _ => {}
        }

        let is_comment = matches!(tok.kind, LineComment | BlockComment);
        let closing = matches!(text, ")" | "]" | "}");
        let group = stack.last().unwrap().group;
        if closing {
            if group.closing() != text {
                return Err(Error::new(tok.start, format!("unexpected '{text}'")));
            }
            stack.pop();
        }
        let left = prev.text;
        let expand = closing && group.expanded() && (left != "{" || comment);
        if !out.is_empty() {
            if lines > 0 || expand || (split && !is_comment && !closing) {
                out.push('\n');
                if lines == 2 {
                    out.push('\n');
                }
                out.push_str(&"    ".repeat(stack.len() - 1));
            } else if is_comment
                || (comment && !matches!(text, "," | ";" | ")" | "]"))
                || (!comment && space(&prev, text))
            {
                out.push(' ');
            }
        }
        let fresh = lines > 0;
        lines = 0;
        out.push_str(text);
        comment = is_comment;
        if is_comment {
            continue;
        }

        let frame = stack.last_mut().unwrap();
        let mut open = None;
        match text {
            "struct" => frame.header = Some(Struct),
            "enum" => frame.header = Some(Enum),
            "match" => frame.pending_matches += 1,
            "fn" if left == "extern" => frame.header = Some(ExternParams),
            "fn" => frame.header = Some(Params),
            "if" | "else" | "while" | "for" | "test" => frame.header = Some(Block),
            "(" if frame.header == Some(Params) => {
                frame.header = Some(Block);
                open = Some(Params);
            }
            "(" if frame.header == Some(ExternParams) => open = frame.header.take(),
            "(" => open = Some(Parens),
            "[" => open = Some(if prev.ty { ArrayType } else { Brackets }),
            "{" if frame.pending_matches > 0 => {
                frame.pending_matches -= 1;
                open = Some(Match);
            }
            "{" => open = Some(frame.header.take().unwrap_or(Record)),
            "=>" | ";" => frame.header = None,
            _ => {}
        }
        if let Some(group) = open {
            if stack.len() > 256 {
                return Err(Error::new(tok.start, "nesting too deep"));
            }
            stack.push(Frame {
                group,
                header: None,
                pending_matches: 0,
            });
        }
        split = open.is_some_and(Group::expanded)
            || (text == "," && matches!(group, Struct | Enum | Match))
            || (text == ";" && matches!(group, Root | Block | Struct | Enum | Match));

        let name = matches!(tok.kind, Ident(_));
        let typed_name = name
            && (matches!(left, "let" | "var" | "const")
                || (matches!(group, Params | ExternParams | Struct)
                    && (matches!(left, "(" | "{" | "," | ";") || fresh)));
        let unary = matches!(text, "!" | "~" | "@")
            || (matches!(text, "-" | "+" | "&" | "*") && (fresh || !prev.operand || prev.ty));
        let type_end = text == "]" && group == ArrayType;
        prev = Previous {
            text,
            operand: (name
                && !matches!(
                    text,
                    "return"
                        | "defer"
                        | "if"
                        | "while"
                        | "for"
                        | "in"
                        | "match"
                        | "spawn"
                        | "as"
                        | "and"
                        | "or"
                        | "not"
                        | "by"
                ))
                || matches!(tok.kind, Int(_) | Float(_) | Str(_))
                || matches!(text, ")" | "]" | "}" | "?"),
            prefix: unary || type_end,
            ty: typed_name
                || type_end
                || matches!(text, "->" | "as" | ":")
                || (text == "(" && matches!(left, "alloc" | "sizeof"))
                || (text == "*" && prev.ty),
        };
    }
    if stack.len() != 1 {
        return Err(Error::new(
            source.len(),
            format!("expected '{}'", stack.last().unwrap().group.closing()),
        ));
    }
    if !out.is_empty() {
        out.push('\n');
    }
    Ok(out)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn spellings(source: &str) -> Vec<&str> {
        lex(source)
            .unwrap()
            .into_iter()
            .filter(|t| !matches!(t.kind, TokenKind::Newline | TokenKind::Eof))
            .map(|t| &source[t.start..t.end])
            .collect()
    }

    fn check(source: &str, expected: &str) {
        let got = format(source).unwrap();
        assert_eq!(got, expected);
        assert_eq!(spellings(source), spellings(&got));
        assert_eq!(format(&got).unwrap(), got);
    }

    #[test]
    fn formats_blocks_and_expression_functions() {
        check(
            "fn  add(a i64,b i64)->i64=>a+b\nfn main(){var x=add(1,2);if x>0{x+=1}else{x=0}}",
            "fn add(a i64, b i64) -> i64 => a + b\nfn main() {\n    var x = add(1, 2);\n    if x > 0 {\n        x += 1\n    } else {\n        x = 0\n    }\n}\n",
        );
    }

    #[test]
    fn preserves_comments_literals_and_newlines() {
        check(
            "#! /usr/bin/env pylos\r\nfn main(){let s=\"a  b\"// keep\n/* nested /* c */ */return}\n",
            "#! /usr/bin/env pylos\nfn main() {\n    let s = \"a  b\" // keep\n    /* nested /* c */ */ return\n}\n",
        );
        check(
            "f(1e-9,// hi\n2.4E+7,\n'\\n')",
            "f(1e-9, // hi\n    2.4E+7,\n    '\\n')\n",
        );
        check("x = & &p\nreturn\n-1", "x = & &p\nreturn\n-1\n");
    }

    #[test]
    fn distinguishes_types_prefixes_and_operators() {
        check(
            "fn f(p * * int,a [3] * int)->[]int{return a[0..2]}",
            "fn f(p **int, a [3]*int) -> []int {\n    return a[0..2]\n}\n",
        );
        check(
            "let xs [4]int=[-2;4]\nx:=xs[1]* *p+(-3)\ny:=alloc(*int,4) as **int",
            "let xs [4]int = [-2; 4]\nx := xs[1] * *p + (-3)\ny := alloc(*int, 4) as **int\n",
        );
    }

    #[test]
    fn formats_match_records_and_loops() {
        check(
            "for i in 4..0 by -2{assert(not (i<0) and (i>0))}",
            "for i in 4..0 by -2 {\n    assert(not (i < 0) and (i > 0))\n}\n",
        );
        check(
            "fn f(x int)->int=>match x{0=>-1,_=>x}\np:=Person{name:\"Jo\",age:2}",
            "fn f(x int) -> int => match x {\n    0 => -1,\n    _ => x\n}\np := Person { name: \"Jo\", age: 2 }\n",
        );
        check(
            "for i in 0..=n{print(xs[i])}",
            "for i in 0..=n {\n    print(xs[i])\n}\n",
        );
    }

    #[test]
    fn declarations_and_empty_blocks() {
        check(
            "struct Node{next *Node,items []int}\nenum Flag{On,Off}\ntest \"empty\"{}",
            "struct Node {\n    next *Node,\n    items []int\n}\nenum Flag {\n    On,\n    Off\n}\ntest \"empty\" {}\n",
        );
        check(
            "extern fn read(p *int)->int\nlet n=Node{next:null}",
            "extern fn read(p *int) -> int\nlet n = Node { next: null }\n",
        );
    }

    #[test]
    fn match_subject_preserves_outer_control_header() {
        check(
            "if match true {true=>true,false=>false}{println(1);println(2)}",
            "if match true {\n    true => true,\n    false => false\n} {\n    println(1);\n    println(2)\n}\n",
        );
    }

    #[test]
    fn reports_bad_input() {
        assert_eq!(format("f(]").unwrap_err().at, 2);
        assert_eq!(format("/*").unwrap_err().at, 0);
    }
}
