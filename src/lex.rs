use crate::ast::{Error, Res};

/// A lexical token. `start..end` is always a byte range in the original input.
/// Whitespace is represented by gaps; comments and logical newlines are tokens so
/// source tools can preserve them exactly.
#[derive(Debug, Clone, PartialEq)]
pub struct Token {
    pub kind: TokenKind,
    pub start: usize,
    pub end: usize,
}

#[derive(Debug, Clone, PartialEq)]
pub enum TokenKind {
    Ident(String),
    Int(u64),
    Float(f64),
    Str(Vec<u8>),
    Symbol(&'static str),
    Newline,
    LineComment,
    BlockComment,
    Eof,
}

pub fn lex(source: &str) -> Res<Vec<Token>> {
    Lexer {
        source,
        bytes: source.as_bytes(),
        at: 0,
        tokens: Vec::new(),
    }
    .run()
}

struct Lexer<'a> {
    source: &'a str,
    bytes: &'a [u8],
    at: usize,
    tokens: Vec<Token>,
}

impl Lexer<'_> {
    fn run(mut self) -> Res<Vec<Token>> {
        if self.bytes.starts_with(b"#!") {
            self.line_comment();
        }
        while self.at < self.bytes.len() {
            let start = self.at;
            match self.bytes[self.at] {
                b' ' | b'\t' | 0x0b | 0x0c => self.at += 1,
                b'\n' => {
                    self.at += 1;
                    self.push(TokenKind::Newline, start);
                }
                b'\r' => {
                    self.at += 1;
                    if self.peek_byte() == Some(b'\n') {
                        self.at += 1;
                    }
                    self.push(TokenKind::Newline, start);
                }
                b'/' if self.peek_n(1) == Some(b'/') => self.line_comment(),
                b'/' if self.peek_n(1) == Some(b'*') => self.block_comment()?,
                b'"' => {
                    let value = self.quoted(b'"')?;
                    self.push(TokenKind::Str(value), start);
                }
                b'\'' => {
                    let value = self.quoted(b'\'')?;
                    if value.len() != 1 {
                        return Err(Error::new(
                            start,
                            "a byte literal must contain exactly one byte",
                        ));
                    }
                    self.push(TokenKind::Int(value[0] as u64), start);
                }
                b'0'..=b'9' => self.number()?,
                b'a'..=b'z' | b'A'..=b'Z' | b'_' => self.ident()?,
                byte if byte >= 0x80 => {
                    return Err(Error::new(
                        start,
                        "identifiers currently use ASCII letters, digits, and '_'",
                    ));
                }
                _ => self.symbol()?,
            }
        }
        self.tokens.push(Token {
            kind: TokenKind::Eof,
            start: self.at,
            end: self.at,
        });
        Ok(self.tokens)
    }

    fn push(&mut self, kind: TokenKind, start: usize) {
        self.tokens.push(Token {
            kind,
            start,
            end: self.at,
        });
    }
    fn peek_byte(&self) -> Option<u8> {
        self.bytes.get(self.at).copied()
    }
    fn peek_n(&self, n: usize) -> Option<u8> {
        self.bytes.get(self.at + n).copied()
    }

    fn line_comment(&mut self) {
        let start = self.at;
        while let Some(byte) = self.peek_byte() {
            if byte == b'\n' || byte == b'\r' {
                break;
            }
            self.at += 1;
        }
        self.push(TokenKind::LineComment, start);
    }

    fn block_comment(&mut self) -> Res<()> {
        let start = self.at;
        self.at += 2;
        let mut depth = 1usize;
        while self.at < self.bytes.len() {
            if self.peek_byte() == Some(b'/') && self.peek_n(1) == Some(b'*') {
                depth = depth
                    .checked_add(1)
                    .ok_or_else(|| Error::new(start, "comment nesting is too deep"))?;
                self.at += 2;
            } else if self.peek_byte() == Some(b'*') && self.peek_n(1) == Some(b'/') {
                self.at += 2;
                depth -= 1;
                if depth == 0 {
                    self.push(TokenKind::BlockComment, start);
                    return Ok(());
                }
            } else {
                self.at += 1;
            }
        }
        Err(Error::new(start, "unterminated block comment"))
    }

    fn quoted(&mut self, quote: u8) -> Res<Vec<u8>> {
        let start = self.at;
        self.at += 1;
        let mut value = Vec::new();
        while let Some(byte) = self.peek_byte() {
            if byte == quote {
                self.at += 1;
                return Ok(value);
            }
            if byte == b'\n' || byte == b'\r' {
                return Err(Error::new(start, "unterminated literal"));
            }
            self.at += 1;
            if byte != b'\\' {
                value.push(byte);
                continue;
            }
            let escape_at = self.at.saturating_sub(1);
            let escaped = self
                .peek_byte()
                .ok_or_else(|| Error::new(start, "unterminated escape sequence"))?;
            self.at += 1;
            match escaped {
                b'n' => value.push(b'\n'),
                b'r' => value.push(b'\r'),
                b't' => value.push(b'\t'),
                b'0' => value.push(0),
                b'\\' => value.push(b'\\'),
                b'"' => value.push(b'"'),
                b'\'' => value.push(b'\''),
                b'x' => {
                    let hi = self.hex_digit(escape_at)?;
                    let lo = self.hex_digit(escape_at)?;
                    value.push((hi << 4) | lo);
                }
                _ => {
                    return Err(Error::new(
                        escape_at,
                        format!("unknown escape sequence '\\{}'", escaped as char),
                    ));
                }
            }
        }
        Err(Error::new(start, "unterminated literal"))
    }

    fn hex_digit(&mut self, at: usize) -> Res<u8> {
        let byte = self
            .peek_byte()
            .ok_or_else(|| Error::new(at, "expected two hexadecimal digits after \\x"))?;
        let value = match byte {
            b'0'..=b'9' => byte - b'0',
            b'a'..=b'f' => byte - b'a' + 10,
            b'A'..=b'F' => byte - b'A' + 10,
            _ => return Err(Error::new(self.at, "expected a hexadecimal digit")),
        };
        self.at += 1;
        Ok(value)
    }

    fn ident(&mut self) -> Res<()> {
        let start = self.at;
        self.at += 1;
        while matches!(
            self.peek_byte(),
            Some(b'a'..=b'z' | b'A'..=b'Z' | b'0'..=b'9' | b'_')
        ) {
            self.at += 1;
        }
        let text = self
            .source
            .get(start..self.at)
            .ok_or_else(|| Error::new(start, "invalid UTF-8 token boundary"))?;
        self.push(TokenKind::Ident(text.to_owned()), start);
        Ok(())
    }

    fn digits(&mut self, radix: u32) -> Res<()> {
        let start = self.at;
        let digit = |b| digit_value(b).is_some_and(|d| d < radix);
        while let Some(b) = self.peek_byte() {
            if b == b'_' {
                if self.at == start || !self.peek_n(1).is_some_and(digit) {
                    return Err(Error::new(
                        self.at,
                        "numeric separators must be between digits",
                    ));
                }
            } else if !digit(b) {
                break;
            }
            self.at += 1;
        }
        if self.at == start {
            return Err(Error::new(start, format!("expected base-{radix} digits")));
        }
        Ok(())
    }

    fn number(&mut self) -> Res<()> {
        let start = self.at;
        let mut radix = 10;
        if self.peek_byte() == Some(b'0') {
            match self.peek_n(1) {
                Some(b'x' | b'X') => {
                    radix = 16;
                    self.at += 2;
                }
                Some(b'b' | b'B') => {
                    radix = 2;
                    self.at += 2;
                }
                Some(b'o' | b'O') => {
                    radix = 8;
                    self.at += 2;
                }
                _ => {}
            }
        }
        self.digits(radix)?;
        let mut is_float = false;
        if radix == 10
            && self.peek_byte() == Some(b'.')
            && self.peek_n(1) != Some(b'.')
            && self.peek_n(1).is_some_and(|b| b.is_ascii_digit())
        {
            is_float = true;
            self.at += 1;
            self.digits(10)?;
        }
        if radix == 10 && matches!(self.peek_byte(), Some(b'e' | b'E')) {
            is_float = true;
            self.at += 1;
            if matches!(self.peek_byte(), Some(b'+' | b'-')) {
                self.at += 1;
            }
            self.digits(10)?;
        }
        if self
            .peek_byte()
            .is_some_and(|b| b.is_ascii_alphanumeric() || b == b'_')
        {
            return Err(Error::new(
                self.at,
                "invalid digit or suffix in numeric literal",
            ));
        }
        let raw = self.source[start..self.at].replace('_', "");
        let kind = if is_float {
            TokenKind::Float(
                raw.parse()
                    .map_err(|_| Error::new(start, "floating-point literal is out of range"))?,
            )
        } else {
            let digits = if radix == 10 { raw.as_str() } else { &raw[2..] };
            TokenKind::Int(
                u64::from_str_radix(digits, radix)
                    .map_err(|_| Error::new(start, "integer literal is out of range"))?,
            )
        };
        self.push(kind, start);
        Ok(())
    }

    fn symbol(&mut self) -> Res<()> {
        const SYMBOLS: &[&str] = &[
            "<<=", ">>=", "..=", "->", "=>", ":=", "==", "!=", "<=", ">=", "&&", "||", "<<", ">>",
            "+=", "-=", "*=", "/=", "%=", "&=", "|=", "^=", "..", "(", ")", "{", "}", "[", "]",
            ",", ";", ":", ".", "+", "-", "*", "/", "%", "!", "~", "&", "|", "^", "<", ">", "=",
            "?", "@",
        ];
        let start = self.at;
        for symbol in SYMBOLS {
            if self.source[start..].starts_with(symbol) {
                self.at += symbol.len();
                self.push(TokenKind::Symbol(symbol), start);
                return Ok(());
            }
        }
        let shown = self.source[start..].chars().next().unwrap_or('\0');
        Err(Error::new(start, format!("unexpected character {shown:?}")))
    }
}

fn digit_value(byte: u8) -> Option<u32> {
    match byte {
        b'0'..=b'9' => Some((byte - b'0') as u32),
        b'a'..=b'f' => Some((byte - b'a' + 10) as u32),
        b'A'..=b'F' => Some((byte - b'A' + 10) as u32),
        _ => None,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn retains_layout_tokens_and_decodes_literals() {
        let tokens =
            lex("#! /usr/bin/pylos\nlet x = 0xff + '\\n' // hi\n/* a /* b */ c */").unwrap();
        assert!(tokens.iter().any(|t| t.kind == TokenKind::LineComment));
        assert_eq!(
            tokens
                .iter()
                .filter(|t| t.kind == TokenKind::Newline)
                .count(),
            2
        );
        assert!(tokens.iter().any(|t| t.kind == TokenKind::Int(255)));
        assert!(tokens.iter().any(|t| t.kind == TokenKind::Int(10)));
        assert!(tokens.iter().any(|t| t.kind == TokenKind::BlockComment));
    }

    #[test]
    fn diagnoses_unterminated_comment() {
        let error = lex("/* outer /* inner */").unwrap_err();
        assert_eq!(error.at, 0);
        assert!(error.message.contains("unterminated"));
    }

    #[test]
    fn separators_must_be_between_digits() {
        for source in [
            "0xff_", "0b10_", "12.3_", "1e3_", "1__2", "0x_ff", "1e_3", "1.2__0", "1e+_1",
        ] {
            assert!(lex(source).is_err(), "accepted {source}");
        }
        assert!(lex("1_000.2_5e1_0").is_ok());
    }
}
