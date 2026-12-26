"""Follow the hints of the compiler to the letter, in every position.

A hint such as "Write own s = concat(n) in a line before this one, and s here" must give a
program that check --strict accepts and that frees what it makes. This puts each wrong
expression in each position, does what the message says, and checks and runs the result.
tests/cli.py runs a part of it. For all of it: python3 tests/hints.py COMPILER
"""
import collections, concurrent.futures, itertools, json, pathlib, re, subprocess, sys, tempfile

PRELUDE = """struct R[T] { t T, k int }
enum E[T] { Text(t T), None }
struct Bag { ws List[str], xs List[List[int]], n int }
fn Bag.keep(g *Bag, w str) { g.n += len(w) }
fn Bag.hold(g *Bag, x List[int]) { g.n += len(x) }
fn eat(x str) -> int => len(x)
fn eatl(x List[int]) -> int => len(x)
fn use(x str) {}
fn usel(x List[int]) {}
fn id(x str) -> str => x
fn idl(x List[int]) -> List[int] => x
fn add(ws *List[str], w str) { ws.push(w) }
fn addl(xs *List[List[int]], x List[int]) { xs.push(x) }
fn array() -> [2]int => [1, 2]
fn owned() -> []int => alloc(int, 2)
fn front(xs []int) -> []int => xs[..1]
fn arrays() -> [2]str => ["a", "b"]
fn owneds() -> []str {
    let ws = alloc(str, 2)
    ws[0] = "a"
    ws[1] = "b"
    return ws
}
"""
PARAMETERS = "s str, c byte, n int, i int, bs [2]byte, ws []str, a [2]int, v []int, f float, wl List[str]"
ARGUMENTS = '"abc", \'k\', 7, 1, [\'x\', \'y\'], words[..], [1, 2], numbers[..], 2.5, list'
START = 'var words = ["a", "b"]\nvar numbers = [4, 5]\nown list = List.from(["p", "q"])\n'
# What belongs in place of a str and of a List[int] in the programs below.
TEXTS = [
    'c', 's[0]', 's[i]', 'bs[0]', 'chr(c)', 'chr(s[0])', 'chr(n)', 'chr(65)', 'str(c)', 'str(s[0])', 'c.to_string()', 'n', '3', 'n + 1', 'true', 'f',
    'str(n)', 'n.to_string()', 'n as str', 'n.toString()', 'f.toFixed(2)', 'format_float(f, 2)', 's.upper()', 's.toLowerCase()', 's.clone()',
    's.to_string()', 'str(s)', 'upper(s)', '"-" * 3', '"ab" * n', 's * 2', 's.repeat(3)', 's + n', 's + s', 's + "x"', 'ws.join(",")', 'ws.join()',
    "ws.join(',')", '",".join(ws)', 'arrays().join(",")', '",".join(arrays())', 'owneds().join(",")', 'wl.join(",")', 's.words().join("")',
    '["a", "b"].join(",")', 'a.join(",")', 's.split(",").join(" ")'
]
LISTS = [
    'a', 'v', 'array()', 'owned()', 'front(v)', '[1, 2]', '[]', 'ws', 'v[1..]', 'List()', '[n; 2]', 'clone(v)'
]
SHORT = {"c", "s[0]", "chr(n)", "str(c)", "n", "str(n)", "n.to_string()", "s.upper()", "s + n", 'ws.join(",")', 'owneds().join(",")', "owned()", "a"}
# Declarations and a body for each position. @ is the expression, T its type, N a number and
# OWN what the caller of a function writes. The other capitals stand for the words in fill.
POSITIONS = {
    "let": ('', 'let x T = @\n    println(x)'),
    "letu": ('', 'let x = @\n    println(x)'),
    "own": ('', 'own x T = @\n    println(x)'),
    "ownu": ('', 'own x = @\n    println(x)'),
    "var": ('', 'var x T = @\n    println(x)'),
    # The program keeps what the variable holds, so an own of it would free it too early.
    "keepfield": ('', 'var r R[T] = R { t: ZERO, k: 1 }\n    let x T = @\n    r.t = x\n    println(r)\n    LOSE(r.t)'),
    "keeprec": ('', 'let x = @\n    let r R[T] = R { t: x, k: 1 }\n    println(r)\n    LOSE(r.t)'),
    "keepshort": ('', 'let t T = @\n    var r R[T] = R {\n        t,\n        k: 1\n    }\n    println(r)\n    LOSE(r.t)'),
    "keeppush": ('', 'own xs List[T] = List.new()\n    if n > 0 {\n        let x T = @\n        xs.push(x)\n    }\n    println(xs)\n    LOSE(xs[0])'),
    "keepset": ('', 'own m Map[str, T] = Map.new()\n    if n > 0 {\n        let x T = @\n        println(x)\n        m.set("k", x)\n    }\n    println(m)\n    LOSE(*m.at("k"))'),
    "keepid": ('', 'own xs List[T] = List.new()\n    if n > 0 {\n        let x = @\n        let y = ID(x)\n        xs.push(y)\n    }\n    println(xs)\n    LOSE(xs[0])'),
    "keepvar": ('', 'var y T = ZERO\n    if n > 0 {\n        var x T = @\n        y = x\n    }\n    println(y)\n    LOSE(y)'),
    "keepret": ('fn gN(PAR) -> T {\n    let x T = @\n    println(1)\n    return x\n}\n', 'OWN y = gN(ALL)\n    println(y)'),
    "keeparrow": ('fn gN(PAR) -> R[T] {\n    let x = @\n    return R { t: x, k: 1 }\n}\n', 'let r = gN(ALL)\n    println(r)\n    LOSE(r.t)'),
    # It only reads the variable, so an own is right and a let would leak.
    "readlater": ('', 'let x T = @\n    println(EAT(x))\n    if EAT(x) > 0 { println(1) }\n    let k = EAT(x) + 1\n    println(k)'),
    "readloop": ('', 'let x T = @\n    for k in x { println(k as int) }\n    println(1)'),
    "varfree": ('', 'var x T = @\n    println(x)\n    FREE'),
    "arg": ('', 'DO(@)'),
    "arg2": ('', 'let y = EAT(@) + 1\n    println(y)'),
    "argid": ('', 'let y = ID(@)\n    println(y)'),
    "method": ('', 'var g = Bag { ws: List.new(), xs: List.new(), n: 0 }\n    g.KEEP(@)\n    println(g.n)'),
    "push": ('', 'own xs List[T] = List.new()\n    xs.push(@)\n    println(xs)'),
    "set": ('', 'own m Map[str, T] = Map.new()\n    m.set("k", @)\n    println(m)'),
    "at": ('', 'own m Map[str, T] = Map.new()\n    *m.at("k") = @\n    println(m)'),
    "key": ('', 'own m Map[T, int] = Map.new()\n    println(m.get(@) else 0)'),
    "keyset": ('', 'own m Map[T, int] = Map.new()\n    m.set(@, 1)\n    println(m)'),
    "ptr": ('', 'own xs List[T] = List.new()\n    ADD(&xs, @)\n    println(xs)'),
    "assign": ('', 'var x T = ZERO\n    x = @\n    println(x)'),
    "item": ('', 'var xs = [ZERO, ZERO]\n    xs[0] = @\n    println(xs)'),
    "field": ('', 'var r R[T] = R { t: ZERO, k: 1 }\n    r.t = @\n    println(r)'),
    "ret": ('fn gN(PAR) -> T {\n    return @\n}\n', 'OWN y = gN(ALL)\n    println(y)'),
    "arrow": ('fn gN(PAR) -> T => @\n', 'OWN y = gN(ALL)\n    println(y)'),
    "retif": ('fn gN(PAR) -> T {\n    if n > 0 { return @ }\n    return MADE\n}\n', 'OWN y = gN(ALL)\n    println(y)'),
    "retarg": ('fn gN(PAR) -> int {\n    return EAT(@)\n}\n', 'println(gN(ALL))'),
    "arrowarg": ('fn gN(PAR) -> int => EAT(@)\n', 'println(gN(ALL))'),
    "arm": ('', 'let x T = match n { 7 => @, _ => ZERO }\n    println(x)'),
    "armown": ('', 'own x T = match n { 7 => @, _ => MADE }\n    println(x)'),
    "armlast": ('', 'let x T = match n {\n        1 => ZERO,\n        _ => @\n    }\n    println(x)'),
    "armdo": ('', 'match n {\n        1 => {},\n        _ => DO(@)\n    }'),
    "armblock": ('', 'match n { 7 => { DO(@) }, _ => {} }'),
    "match": ('', 'match @ { ZERO => println(1), _ => println(2) }'),
    "ifarg": ('', 'if EAT(@) > 0 { println(1) }'),
    "ifeq": ('', 'if ZERO == @ { println(1) }'),
    "ifeq2": ('', 'if @ == ZERO { println(1) }'),
    "while": ('', 'var k = 0\n    while EAT(@) > k { k += 1 }\n    println(k)'),
    "and": ('', 'if n > 9 and EAT(@) > 0 { println(1) }'),
    "elseif": ('', 'if n == 1 {\n        println(1)\n    } else if EAT(@) > 0 {\n        println(2)\n    }'),
    "ifval": ('', 'let x T = if n == 7 { @ } else { ZERO }\n    println(x)'),
    "oneline": ('', 'if n == 7 { DO(@) }'),
    "semi": ('', 'println(1); DO(@)'),
    "for": ('', 'for k in 0..EAT(@) { println(k) }'),
    "forin": ('', 'for k in @ { println(k as int) }'),
    "println": ('', 'println(@)'),
    "println2": ('', 'println("x ", @, 1)'),
    "concat": ('', 'own y = concat("x", @)\n    println(y)'),
    "build": ('', 'own b = Builder.new()\n    b.add(@)\n    println(b)'),
    "build2": ('', 'own b = Builder.new()\n    b.add("x", @, 1)\n    println(b)'),
    "rec": ('', 'let r R[T] = R { t: @, k: 1 }\n    println(r)'),
    "reclines": ('', 'let r R[T] = R {\n        t: @,\n        k: 1\n    }\n    println(r)'),
    "enum": ('', 'let e E[T] = E.Text(@)\n    println(e)'),
    "arr": ('', 'let xs = [ZERO, @]\n    println(xs)'),
    "opt": ('', 'let x ?T = @\n    println(x)'),
    "def": ('', 'let y ?T = none\n    let x = y else @\n    println(x)'),
    "len": ('', 'let k = len(@)\n    println(k)'),
    "recv": ('', 'let k = (@).find("b")\n    println(k)'),
    "defer": ('', 'defer DO(@)\n    println(1)'),
    "lines": ('', 'println(EAT(\n        @\n    ))'),
    "assert": ('', 'assert(EAT(@) >= 0)'),
    "loop": ('', 'for k in 0..3 {\n        DO(@)\n    }'),
    "nested": ('', 'println(EAT(ID(@)))'),
    "cond2": ('', 'let y = EAT(ZERO) + EAT(@)\n    println(y)'),
}
# The messages whose advice is about the expression itself.
ABOUT = re.compile(r"expected (str|List\[int\]), found|has no method '(join|to_string|toString|toFixed|upper|toLowerCase|clone|repeat)|unknown function|"
                   r"cannot cast|character or a number|there are no|is not defined for str|str has no [*]")
# What a message says where the writer has to choose who frees the value.
CHOICE = re.compile(r"\. Put own before it if nothing needs it after this block, or (let|var) if something keeps it and has to free it later$")
WITHOUT_CODE = "in new memory, which something has to free after the last use"
# Where a message says that a declaration belongs.
BEFORE = r"(?: in a line before this (?:one|statement)| before this statement(?:, inside the same \{ \})?)"


# The hints about numbers, truths and slices of numbers stand in the same positions. For
# each type: a value to compare with, one that is made, the functions that take it, and the
# wrong expressions. q is a var with three numbers.
OTHERS = {
    "int": ("5", "n", ["int(f)", "int(n)", "v.max()", "a.min()", "abs(n)", "abs(n - 9)", "v.len()", "a.length", "s.len()", "q.size()", "v.count(1)", "a.count(1)", "q.count(1)",
                       "ord(c)", "v.sum()", "q.sum()", "sum(a)", "sum(q)", 's.indexOf("b")', "v.first()", "v.last()", "v.get(0)", "n ? 1 : 2", "n + f", "count(q, 1)",
                       "int(if n > 1 { 1 } else { 2 })", "s", "f", "max(v)", "c", "wl.len()", "m.get(1, 2)"]),
    "float": ("1.5", "f", ["sqrt(4)", "sqrt(n)", "sqrt(f)", "pow(2, 3)", "pow(n, 2)", "pow(f, 2)", "pow(f, n + 1)", "abs(f)", "abs(-2.5)", "floor(f)", "round(f)", "n * f", "f + n", "f - 1",
                           "float(n)", "n.sqrt()", "n", "n + 1", "n / 2", "s", "4.sqrt()", "f * (if n > 1 { 1 } else { 2 })", "sin(n)", "f ** 2"]),
    "bool": ("false", "true", ["v.contains(1)", "a.contains(1)", "q.contains(1)", 's.includes("a")', "v.is_empty()", "a.is_empty()", 's.startsWith("a")', 's.equals("b")',
                               "s.isEmpty()", "!v.is_empty()", "n", "1 in v", "wl.contains(s)", "bool(n)"]),
    "[]int": ("v", "clone(v)", ["v.clone()", "a.clone()", "q.clone()", "q[..].clone()", "v.copy()", "q.copy()", "v.slice(0, 1)", "v.to_vec()", "q", "v.sort()",
                                "q.sort()", "a.sort()", "sorted(v)", "v.reverse()", "reversed(v)", "[1, 2].clone()", "v.concat(v)", "v + v", "v.append(1)"]),
}
# Whole statements and declarations. Every repair that check --json offers is made, one
# after the other.
WHOLE = [
    ("", "q.sort()"), ("", "v.sort()"), ("", "a.sort()"), ("", "sort(q)"), ("", "sort(wl)"), ("", "wl.sort()"), ("", "q.reverse()"), ("", "let k = [3, 1]; k.sort(); println(k)"),
    ("", "for k := range n { println(k) }"), ("", "for k := range 3 { println(k) }"), ("", "for k := range v { println(k) }"), ("", "for k, x := range v { println(k, x) }"),
    ("", "for k in range(n) { println(k) }"), ("", "for k in range(v.max()) { println(k) }"), ("", "for k in (n) { println(k) }"), ("", "for k in n + 1 { println(k) }"),
    ("", "for (int k = 0; k < n; k++) { println(k) }"), ("", "for k := 0; k < len(v); k += 2 { println(k) }"), ("", "for x of v { println(x) }"), ("", "for k, x in enumerate(q) { println(k, x) }"),
    ("", "for x in reversed(v) { println(x) }"), ("", "for k in (0..n).rev() { println(k) }"), ("", "for k in (0..n).step_by(2) { println(k) }"), ("", "for k in 0..s.find(\"c\") else 0 { println(k) }"),
    ("", "for x in s.find(\"c\") else 0 { println(x) }"), ("", "f + 1"), ("", "v.max()"), ("", "min(n, 2)"), ("", "sum(v)"), ("", "min(n, 2); max(n, 2); sum(v)"),
    ("", "s.trim(); s.trim()"), ("", "s.find(\"b\")"), ("", "wl.push(1)"), ("", "wl.append(\"x\")"), ("", "n++; println(n)"), ("", "var k = n; k++; println(k)"), ("", "var k = n; k = k++; println(k)"),
    ("int gN(int a, int b) { return a + b; }\n", "println(gN(1, 2))"), ("fn gN(int a, int b) int { return a + b }\n", "println(gN(1, 2))"), ("def gN(a int, b int) -> int { return a + b }\n", "println(gN(1, 2))"),
    ("func gN(a int, b int) int { return a + b }\n", "println(gN(1, 2))"), ("fn gN(a: int, b: int): int { return a + b }\n", "println(gN(1, 2))"), ("fn gN(x int[]) -> int => len(x)\n", "println(gN(v))"),
    ("fn gN(x []int) -> int[] => x\n", "println(gN(v))"), ("struct SN { x int[], y int }\n", "println(SN { x: v, y: 1 })"), ("struct SN {\n    x int[]\n    y str[][]\n}\n", "println(SN { x: v, .. })"),
    ("enum SN { A(int[]), B }\n", "println(1)"), ("enum SN { A(x int[]), B }\n", "println(SN.A(v))"), ("struct SN { x int? }\n", "println(SN { x: 1 })"), ("struct SN { x int[2] }\n", "println(SN { x: a })"),
    # A variable without a value.
    ("", "var g int; println(g)"), ("", "var g str; println(g)"), ("", "var g ?int; println(g)"), ("", "var g [3]int; println(g)"), ("", "var g []str; println(g)"), ("", "var g List[int]; g.push(1); println(g); g.free()"),
    ("", "own g Map[str, int]; g.set(\"a\", 1); println(g)"), ("struct SN { x int, y str }\n", "var g SN; println(g)"), ("enum SN { A(x int), B }\n", "var g SN; println(g)"), ("enum SN { A(x int), B }\n", "var g [2]SN; println(g)"),
    # Words that are too many, an operator at the start of a line, and a pointer that is changed.
    ("", "own let x = concat(1); println(x)"), ("", "let x := 5; println(x)"), ("", "println(f\"text\")"), ("", "let k = n > 0\n        and n < 9; println(k)"), ("", "let k = n\n        + 1; println(k)"),
    ("fn gN(mut x int) -> int => x\n", "println(gN(1))"), ("fn gN(own x []int) -> int => len(x)\n", "println(gN(v))"), ("struct SN { mut x int }\n", "println(SN { x: 1 })"), ("fn gN(x &str) -> &str => x\n", "println(gN(s))"),
    ("", "var k Map[str, int] = Map.new(); k.at(\"a\") += 1; println(k); k.free()"), ("fn gN(x List<int>) -> int => len(x)\n", "println(1)"), ("", "println(bs == \"ab\")"), ("", "println(f\"n {n}\")"),
    ("fn gN() -> int? => none\n", "println(gN())"), ("struct SN { x: int, y: int }\n", "println(SN { x: 1, y: 2 })"),
]


def fill(text, kind, expression, number, own="let"):
    if kind in OTHERS:
        zero, made, _ = OTHERS[kind]
        name = kind.replace("[]", "slice_")
        for word, meaning in (("DO", f"use_{name}"), ("EAT", f"eat_{name}"), ("ID", f"id_{name}"), ("KEEP", f"keep_{name}"), ("ADD", f"add_{name}"), ("ZERO", zero), ("MADE", made),
                              ("FREE", "println(n)"), ("LOSE(y)", "println(n)"), ('LOSE(*m.at("k"))', "println(n)"), ("LOSE(xs[0])", "println(n)"), ("LOSE(r.t)", "println(n)"), ("PAR", PARAMETERS), ("ALL", "s, c, n, i, bs, ws, a, v, f, wl"), ("OWN", "let")):
            text = text.replace(word, meaning)
        return re.sub(r"\bT\b", kind, text).replace("gN", f"g{number}").replace("@", expression)
    text_kind = kind == "str"
    for word, meaning in (("DO", "use" if text_kind else "usel"), ("EAT", "eat" if text_kind else "eatl"), ("ID", "id" if text_kind else "idl"),
                          ("KEEP", "keep" if text_kind else "hold"), ("ADD", "add" if text_kind else "addl"), ("ZERO", '"z"' if text_kind else "List.new()"),
                          ("LOSE(y)", "free(y)" if text_kind else "y.free()"),
                          ("LOSE(*m.at(\"k\"))", "free(*m.at(\"k\"))" if text_kind else "m.at(\"k\").free()"),
                          ("LOSE(xs[0])", "free(xs[0])" if text_kind else "xs[0].free()"), ("LOSE(r.t)", "free(r.t)" if text_kind else "r.t.free()"),
                          ("MADE", 'concat("z")' if text_kind else "List.from([1])"), ("FREE", "free(x)" if text_kind else "x.free()"),
                          ("PAR", PARAMETERS), ("ALL", "s, c, n, i, bs, ws, a, v, f, wl"), ("OWN", own)):
        text = text.replace(word, meaning)
    return re.sub(r"\bT\b", kind, text).replace("gN", f"g{number}").replace("@", expression)


def case(declarations, body, number):
    return f"{declarations}fn case{number}({PARAMETERS}) {{\n    {body}\n}}\n"


def program(prelude, cases, numbers):
    return prelude + "".join(cases) + START + "".join(f"case{number}({ARGUMENTS})\n" for number in numbers)


# The positions that store what they are given, or pass on what holds it. There a line before
# the statement is a let, and its free belongs to the end of what holds the value.
KEEPS = {"push", "set", "keyset", "ptr", "method", "argid"}


def advice(message, position=""):
    """What a message says to write, as (own or let, lines before, text), or None for advice without code."""
    if WITHOUT_CODE in message:
        return None
    choice = CHOICE.search(message)
    if choice:
        message = message[:choice.start()]
    message = re.sub(r", or concat\(.*\) for a copy, which something has to free after the last use$", "", message)
    if found := re.search(r"For the character write (.*?), for its number (write )?(.*)$", message):
        parts = [found[1], found[3] if found[2] else None]
    elif found := re.search(r"For its number (write )?(.*)$", message):
        parts = [found[2] if found[1] else None]
    elif found := re.search(r"character or a number\. Write (?:(.*) for the character, or )?(.*) for the number$", message):
        parts = [found[1], found[2]]
    else:
        found = re.search(r"\bWrite (.*)$", message) or re.search(r"\bwrite (.*)$", message)
        parts = [found and found[1]]
    forms = []
    for text in filter(None, parts):
        text = re.sub(r", which is .*$|, or pass several values to print.*$| for a copy$", "", text)
        owner = "own" if text.endswith(", which the caller has to free") else "let"
        text = text.replace(", which the caller has to free", "")
        if found := re.match(r"(.*?)" + BEFORE + r", and (\w+) here$", text):
            if choice and position in KEEPS:
                return None
            # The other positions that get this choice call a function that keeps nothing.
            line = "own " + found[1] if choice else found[1]
            forms.append((owner, re.split(r" and (?=(?:own|let|var) )", line), found[2]))
        else:
            *before, text = re.split(r" and (?=(?:own|let|var|return) |\w+(?: \S+)? = )", text)
            if choice and re.match(r"\w+(?: \S+)? = ", text):
                # The positions that get this message keep the value or call something that could.
                owner, text = "own", f"{'own' if position == 'readlater' else choice[1]} {text}"
            forms.append((owner, before, text))
    return forms


def repaired(source, edits):
    """The text of a program with the edits of one repair made."""
    lines = source.split("\n")
    for edit in sorted(edits, key=lambda e: (-e["line"], -e["column"])):
        first, last = edit["line"] - 1, edit["end_line"] - 1
        lines[first:last + 1] = (lines[first][:edit["column"] - 1] + edit["text"] + lines[last][edit["end_column"] - 1:]).split("\n")
    return "\n".join(lines)


def followed(position, kind, own, number, before, text, statement=False):
    """The case with the advice in place of the expression, or None if the two do not fit."""
    declarations, body = POSITIONS[position]
    if not re.search(r"concat\(|join\(|List\.|to_(lower|upper|list)\(|replace\(|made?\(|take\(|clone\(", " ".join([*before, text])):
        # A part of another value is not freed.
        body = re.sub(r"LOSE\(.*\)", "println(n)", body)
    whole = fill(declarations, kind, "@", number) + "\0" + fill(body, kind, "@", number, own)
    at = whole.index("@")
    row = max(whole.rfind("\n", 0, at), whole.rfind("\0", 0, at)) + 1
    start = row
    for separator in ("{ ", "; "):
        # What a block on one line holds has its own line before it.
        found = whole.rfind(separator, row, at)
        if found >= 0 and "=" not in whole[row:found].replace("==", ""):
            start = max(start, found + 2)
    if statement:
        # The line belongs before the first one of the statement.
        while re.search(r"([(\[,+*/%=<>-])\n$", whole[:row]):
            row = max(whole.rfind(mark, 0, row - 1) for mark in "\n\0") + 1
        space = re.match(r" *", whole[row:])[0]
        return case(*(whole[:row] + space + "; ".join(before) + "\n" + whole[row:at] + text + whole[at + 1:]).split("\0"), number)
    head = whole[start:at]
    space = head[:len(head) - len(head.lstrip())]
    lines = "".join(line + "; " for line in before)
    if text.split()[0] in ("own", "let", "var", "return"):
        if not re.match(r"(let|own|var|return)\b", head.lstrip()):
            return None
        head = ""
    result = whole[:start] + space + lines + head.lstrip() + text + whole[at + 1:]
    return case(*result.split("\0"), number)


def leaks(compiler, folder, prelude, cases):
    """The cases that fail or leak, as (outcome, job, message, code). What passed runs together."""
    source = folder / f"run{cases[0][0]}_{len(cases)}.pylos"
    source.write_text(program(prelude, [code for _, code, _, _ in cases], [number for number, *_ in cases]))
    result = subprocess.run([compiler, "run", "--leaks", str(source)], capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=600)
    if result.returncode == 0 and not result.stderr:
        return []
    if len(cases) == 1:
        return [("wrong when run", cases[0][2], cases[0][3], cases[0][1] + result.stderr[:600])]
    half = len(cases) // 2
    return leaks(compiler, folder, prelude, cases[:half]) + leaks(compiler, folder, prelude, cases[half:])


def failures(compiler, folder, short=False, workers=4):
    """Every hint that does not hold, and how many of each outcome there were."""
    folder = pathlib.Path(folder)
    own_char = 'fn char(n int) -> str => "x"\n'
    preludes = [PRELUDE, own_char + PRELUDE, own_char + "fn pad(n int) -> int => n\n" + PRELUDE]
    jobs = [(prelude, kind, expression, position)
            for index, prelude in enumerate(preludes) for kind, expressions in (("str", TEXTS), ("List[int]", LISTS)) for expression in expressions for position in POSITIONS
            if (index == 0 or (kind == "str" and re.match(r"c$|c\.|s\[|bs|chr|str\((c|s\[)", expression))) and (not short or (index < 2 and expression in SHORT))]
    seen, bad, good = collections.Counter(), [], collections.defaultdict(list)

    def run(*arguments):
        return subprocess.run([compiler, *map(str, arguments)], capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=600)

    def follow(job):
        number, (prelude, kind, expression, position) = job
        source = folder / f"hint{number}.pylos"
        results = []
        for own in ("let", "own"):
            wrong = program(prelude, [case(*(fill(part, kind, expression, number, own) for part in POSITIONS[position]), number)], [number])
            source.write_text(wrong)
            found = json.loads(run("check", "--json", source).stdout)["diagnostics"]
            if not found:
                return [("accepted", job, "", "")]
            message, column = found[0]["message"], found[0]["column"] - 1
            line = wrong.split("\n")[found[0]["line"] - 1]
            there = any(line[at:at + len(expression)] == expression and at <= column <= at + len(expression) for at in range(len(line)))
            if not there or "own frees" in message or not ABOUT.search(message):
                return [("other", job, message, "")]
            forms = advice(message, position)
            if not forms:
                return [("without code", job, message, "")]
            for owner, before, text in forms:
                if owner != own:
                    continue
                new = number * 10 + len(results)
                code = followed(position, kind, own, new, before, text, "in a line before this statement" in message)
                if code is None:
                    results.append(("misplaced", job, message, ""))
                    continue
                source.write_text(program(prelude, [code], [new]))
                checked = run("check", "--strict", source)
                results.append(("followed" if checked.returncode == 0 else "refused", job, message, code + (checked.stdout + checked.stderr)[:600]))
            if len(results) == len(forms):
                break
        return results

    with concurrent.futures.ThreadPoolExecutor(workers) as pool:
        for results in pool.map(follow, enumerate(jobs, 1)):
            for index, (outcome, job, message, code) in enumerate(results):
                seen[outcome] += 1
                if outcome == "followed":
                    good[job[1][0]].append((job[0] * 10 + index, code, job, message))
                elif outcome in ("refused", "misplaced"):
                    bad.append((outcome, job, message, code))
        groups = [(prelude, cases[at:at + 40]) for prelude, cases in good.items() for at in range(0, len(cases), 40)]
        for found in pool.map(lambda group: leaks(compiler, folder, *group), groups):
            bad += found
    return [(outcome, *job[1][1:], message, code) for outcome, job, message, code in bad], seen


def edited(compiler, folder, short=False, workers=4):
    """The same for the repairs that check --json offers, each made in its turn until none is left."""
    folder = pathlib.Path(folder)
    prelude = PRELUDE + "".join(
        f"fn use_{name}(x {kind}) {{}}\nfn eat_{name}(x {kind}) -> int => 3\nfn id_{name}(x {kind}) -> {kind} => x\n"
        f"fn Bag.keep_{name}(g *Bag, x {kind}) {{ g.n += 1 }}\nfn add_{name}(xs *List[{kind}], x {kind}) {{ xs.push(x) }}\n"
        for kind in OTHERS for name in [kind.replace("[]", "slice_")])
    local = "var q = [3, 1, 2]\n    "

    def run(*arguments):
        return subprocess.run([compiler, *map(str, arguments)], capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=600)

    def whole(kind, position, expression, number):
        declarations, body = (fill(part, kind, expression, number) for part in POSITIONS[position])
        # What stands in a function of its own has no q.
        return None if declarations and re.search(r"\bq\b", expression) else program(prelude, [case(declarations, local + body, number)], [number])

    jobs = [("", "", index) for index in range(len(WHOLE))]
    for kind, (_, _, expressions) in OTHERS.items():
        jobs += [(kind, position, expression) for position in POSITIONS for expression in (expressions[::12] if short else expressions)]

    def fits(kind, position):
        # Not every type can stand everywhere, such as a float as the key of a Map.
        source = folder / f"fits_{list(OTHERS).index(kind)}_{position}.pylos"
        source.write_text(whole(kind, position, OTHERS[kind][0], 1))
        return run("check", source).returncode == 0

    with concurrent.futures.ThreadPoolExecutor(workers) as pool:
        places = [(kind, position) for kind in OTHERS for position in POSITIONS]
        fitting = {place for place, fine in zip(places, pool.map(lambda place: fits(*place), places)) if fine}

        def follow(numbered):
            number, (kind, position, expression) = numbered
            source = folder / f"edit{number}.pylos"
            if kind:
                text = whole(kind, position, expression, number) if (kind, position) in fitting else None
                name = expression
            else:
                declarations, name = WHOLE[expression]
                name = declarations + name
                text = program(prelude, [case(declarations.replace("gN", f"g{number}").replace("SN", f"S{number}"), local + WHOLE[expression][1].replace("gN", f"g{number}").replace("SN", f"S{number}"), number)], [number])
            if text is None:
                return "does not fit", None
            before, said = text, []
            for _ in range(5):
                source.write_text(text)
                found = json.loads(run("check", "--json", "--strict", source).stdout)["diagnostics"]
                if not found:
                    break
                first = found[0]
                said.append(f'{first["line"]}: {first["message"]}')
                repair = first.get("fix") or first.get("suggest")
                before_this = re.search(r"\. Write (own .*?)" + BEFORE + r", and (\w+) here$", first["message"])
                if repair:
                    text = repaired(text, repair["edits"])
                elif before_this and kind and text == before:
                    code = followed(position, kind, "let", number, re.split(r" and (?=(?:own|let|var) )", before_this[1]), before_this[2])
                    head, body = code.split(f"fn case{number}(", 1)
                    text = program(prelude, [f"{head}fn case{number}(" + body.replace("{\n    ", "{\n    " + local, 1)], [number])
                else:
                    return ("without code" if len(said) == 1 else "ends without code"), (number, "", (kind, name, position), " >> ".join(said))
            else:
                return "refused", (number, text[len(prelude):], (kind, name, position), " >> ".join(said))
            if text == before:
                return "accepted", None
            code = text[len(prelude):].split(START)[0]
            if "which the caller has to free" in said[-1]:
                code = code.replace(f"let y = g{number}(", f"own y = g{number}(")
            return "followed", (number, code, (kind, name, position), " >> ".join(said))

        results = list(pool.map(follow, enumerate(jobs, 1)))
        seen = collections.Counter(outcome for outcome, _ in results)
        bad = [("refused", job, message, code) for outcome, (_, code, job, message) in ((o, b) for o, b in results if o == "refused")]
        good = [found for outcome, found in results if outcome == "followed"]
        for found in pool.map(lambda at: leaks(compiler, folder, prelude, good[at:at + 40]), range(0, len(good), 40)):
            bad += found
    return [(outcome, *job, message, code) for outcome, job, message, code in bad], seen


# Loops over each kind of collection, whose body below changes the item, which is a copy. Each is
# what the function declares, the loop, and what the body changes in it.
LOOP_START = """struct C { v int }
fn C.up(c *C) { c.v += 1 }
struct R { n int, a [2]int, h List[int], c C, m Map[int, int] }
fn R.up(r *R) { r.n += 1 }
struct H { rs List[R], one [1]R }
fn put(n *int) { *n = 1 }
fn made() -> List[R] => List.from([R { n: 1, .. }])
fn held() -> Map[int, R] {
    var m Map[int, R] = Map.new()
    m.set(1, R { n: 1, .. })
    return m
}
"""
KEEP = "own xs = made()\n    own m = held()\n    let i = 0\n    "
LOOPS = [
    (f"{owner} {name} = {value}", f"for {names} in {over}", item)
    for owner, name, value in (("var", "ar", "[R { n: 1, .. }]"), ("let", "ar", "[R { n: 1, .. }]"), ("let", "ar", "xs[..]"), ("let", "ar", "&xs"), ("let", "ar", "H { rs: xs, one: [R { n: 1, .. }] }"))
    for over in (("ar.rs", "ar.one", "ar.one[..]") if value.startswith("H") else ("ar", "*ar", "ar[..]", "ar[i..]") if value == "&xs" else ("ar",) if value == "xs[..]" else ("ar", "ar[..]"))
    for names, item in (("x", "x"), ("j, x", "x"), ("_, x", "x"))
    if not (owner == "let" and value[0] == "[" and over != "ar") and not (value.startswith("H") and over == "ar.one[..]")
] + [("let ar = 1", f"for {names} in {over}", item) for over in ("made()", "[R { n: 1, .. }]") for names, item in (("x", "x"), ("j, x", "x"))] + [
    (start, f"for {names} in {over}", item)
    for start, overs in (("let ar = 1", ("m", "m.view()", "held()")), ("let ar = &m", ("ar", "*ar", "ar.view()")), ("let ar = m", ("ar",)))
    for over in overs for names, item in (("k, x", "x"), ("_, x", "x"), ("x", "x.value"))
    if not (over.endswith("view()") and names == "x")
]
LOOP_CHANGES = ["@ = R { n: 2, .. }", "@.n += 2", "@.a[0] = 2", "put(&@.n)", "put(&@.a[1])", "let p = &@; put(&p.n)", "@.up()", "@.c.up()", "for y in @.a { y += 1 }", "for z, y in @.a { put(&y) }"]


def follow_loop(text, message):
    """The program after one step of what a message about the item of a loop says."""
    found = re.search(r"'(\w+)' is (?:a part of '(\w+)', which is )?(?:a part of '(\w+)', which is )?a copy of", message)
    item = found[3] or found[2] or found[1]
    first = re.search(r"First (declare (\w+) with var|write (.*?) before the loop)\. ", message)
    loop = re.search(rf"for (?:\w+, )?{item} in ", text)
    # The brace of the body is the first one outside of brackets.
    end = next(at for at in range(loop.end(), len(text)) if text[at:at + 2] == " {" and text[loop.end():at].count("[") == text[loop.end():at].count("]"))
    head = text[loop.start():end]
    if given := re.search(r"First give (.*?) a variable (\w+) before the loop, with own if this block has to free it and with let if not\. ", message):
        return text[:loop.start()] + f"own {given[2]} = {given[1]}; " + text[loop.start():loop.end()] + given[2] + text[end:]
    if first and first[2]:
        text = text.replace(f"let {first[2]} =", f"var {first[2]} =")
        return text
    if first:
        name = first[3].split()[1]
        return text[:loop.start()] + first[3] + "; " + text[loop.start():loop.end()] + name + text[end:]
    body = text[end:]
    if found := re.search(r"or through the pointer (.*)$", message):
        whole = item + (".value" if ", " not in head else "")
        body = re.sub(rf"&{re.escape(whole)}(?![\w.])", lambda _: found[1], body)
        body = re.sub(rf"\b{re.escape(whole)}(?= =)", lambda _: "*" + found[1], body)
        body = re.sub(rf"\b{re.escape(whole)}\b(?!:)", lambda _: found[1], body)
        if key := re.search(r"Name its key, as in (.*?)\. Then", message):
            head = key[1]
        return text[:loop.start()] + head + body
    if found := re.search(r"Loop over the indexes with (.*?) and change (.*)$", message):
        return text[:loop.start()] + found[1] + re.sub(rf"\b{item}\b(?!:)", lambda _: found[2], body)
    found = re.search(r"Change (.*)$", message)
    return text[:loop.end()].replace(f", {item} in", ", _ in") + text[loop.end():end] + re.sub(rf"\b{item}\b(?!:)", lambda _: found[1], body)


def loop_failures(compiler, folder, short=False, workers=4):
    """Every loop that changes its item and is accepted, or whose message does not lead to a program that runs
    and leaks nothing, and how many there were."""
    def go(job):
        number, (start, loop, item, change) = job
        source = pathlib.Path(folder) / f"loop{number}.pylos"
        text = f"{LOOP_START}fn f() {{\n    {KEEP}{start}\n    {loop} {{ {change.replace('@', item)} }}\n    println(ar, i)\n}}\nf()\n"
        given, said = text, []
        for step in range(6):
            source.write_text(text)
            found = json.loads(subprocess.run([compiler, "check", "--json", str(source)], capture_output=True, text=True, timeout=600).stdout)["diagnostics"]
            if not found:
                break
            said.append(found[0]["message"])
            if " is a copy of" not in said[-1] and "which is a copy of" not in said[-1]:
                break
            text = follow_loop(text, said[-1])
        result = subprocess.run([compiler, "run", "--leaks", str(source)], capture_output=True, text=True, timeout=600, stdin=subprocess.DEVNULL)
        if not said or result.returncode or result.stderr:
            return [(given, said, text, result.stderr[:600])]
        return []

    jobs = [(*loop, change) for loop in LOOPS for change in LOOP_CHANGES][::7 if short else 1]
    with concurrent.futures.ThreadPoolExecutor(workers) as pool:
        return [x for found in pool.map(go, enumerate(jobs)) for x in found], len(jobs)


# Mistakes with memory in the body of f, one statement on a line. S makes a str and X a list that
# the function has to free, and c is false when the program runs.
MEMORY_START = """fn no() -> bool => argc() > 9
fn size(xs List[int], n int) -> int => len(xs) + n
fn intern(ids *Map[str, int], name str) -> str { if not ids.has(name) { ids.set(name, len(*ids)) }; return name }
fn same(ids Map[str, int]) -> Map[str, int] => ids
fn look(ids Map[str, int], name str) -> int => ids.get(name) else -1
struct Table { ids Map[str, int], xs List[int] }
fn Table.intern(t *Table, name str) -> str { return intern(&t.ids, name) }
fn grow(t *Table) -> int { t.xs.push(1); return len(t.xs) }
fn more(xs *List[int]) -> int { xs.push(1); return 1 }
fn note(xs *List[int], n int) -> int { println("note ", n); return more(xs) }
fn count(xs *List[int], n *int) -> int { *n += more(xs); return *n }
fn skip(n int, xs List[int], m int) -> int { println("skip ", n, m); return n }
"""
S = 'let s = concat("ab ")\n'
X = "var xs = List.from([1, 2, 3])\n"
M = "var ids Map[str, int] = Map.new()\n"
MEMORY = [start + body for start in (S, S.replace("let", "var")) for body in (
    "free(s)\nprintln(s)", "free(s)\nif c {\nprintln(s)\n}", "free(s)\nfor i in 0..2 {\nprintln(s, i)\n}", "let t = s\nfree(t)\nprintln(s)", "let t = s\nfree(s)\nprintln(t)",
    "free(s)\nfree(s)", "defer free(s)\nfree(s)", "defer free(s)\ndefer free(s)", "let t = s\ndefer free(s)\nfree(t)", "free(s)\nif c {\nfree(s)\n}", "defer free(s)\nif c {\nfree(s)\n}",
    "free(s)\ndefer println(s)", "let t = s\nfree(t)\ndefer println(s)", "let t = s\nfree(s)\ndefer println(t)", "defer println(s)\nfree(s)", "defer println(s)\nlet t = s\nfree(t)",
    "defer println(s)\nprintln(1)\ndefer free(s)", "defer println(s)\nlet t = s\ndefer free(t)", "let t = s\ndefer println(s)\ndefer free(t)", "let t = s\ndefer println(t)\ndefer free(s)",
    "defer println(s)\nlet t = s\nlet u = t\ndefer free(u)", "defer println(s)\n{\ndefer free(s)\n}", "defer println(s)\n{\nlet t = s\ndefer free(t)\n}", "defer println(s)\narena {\nlet t = s\ndefer free(t)\n}",
    "{\ndefer println(s)\nlet t = s\ndefer free(t)\n}", "defer println(s)\n{\nfree(s)\n}", "defer println(s)\n{\nlet t = s\nfree(t)\n}", "if c {\nprintln(1)\n}\ndefer println(s)\nlet t = s\ndefer free(t)")] + [
    S + body for body in ('free(s)\nfree("ab")', "free(s)\nfree(arg(0))", 'free(s)\nif c {\nfree("ab")\n}')] + [X + body for body in (
    "let v = xs[..]\ndefer println(v)\nxs.free()",
    "let v = xs[..]\ndefer println(v)\ndefer xs.free()", "let v = xs[..]\nxs.free()\nprintln(v)", "defer xs.free()\nprintln(xs, xs.remove(0))", "defer xs.free()\nprintln(size(xs, xs.pop() else 0))")] + [
    before + "defer " + place.lstrip("&*") + ".free()\n" + use.replace("@", place.lstrip("&")).replace("#", place) for before, place in ((M, "&ids"), (M + "let p = &ids\n", "p"), ("var t Table = Table { .. }\n", "&t.ids"), ("var t Table = Table { .. }\nlet p = &t\n", "&p.ids"))
    for use in ("println(@.get(intern(#, \"a\")) else -1)", "println(look(same(@), intern(#, \"a\")))".replace("same(@)", "@"), "println(@.get(if c { \"b\" } else { intern(#, \"a\") }) else -1)", "println(@, @.remove(\"a\") else 0)",
                "let n = look(@, intern(#, \"a\"))\nprintln(n)", "while look(@, intern(#, \"a\")) < 0 {\nbreak\n}")
    if not (place == "p" and ("look" in use or "println(@," in use))] + [
    M + "defer ids.free()\nprintln(look(same(ids), intern(&ids, \"a\")))", M + "defer ids.free()\nprintln(look(if c { same(ids) } else { ids }, intern(&ids, \"a\")))", M + "defer ids.free()\nprintln(ids, *ids.at(\"a\"))",
    M + "let p = &ids\ndefer p.free()\nprintln(*p, p.remove(\"a\") else 0)", M + "defer ids.free()\nlet p = &ids\nprintln(look(*p, intern(p, \"a\")))", "var t Table = Table { .. }\ndefer t.ids.free()\nprintln(t.ids.get(t.intern(\"a\")) else -1)",
    "var t Table = Table { .. }\ndefer t.xs.free()\nprintln(size(t.xs, grow(&t)))"] + [
    X + "defer xs.free()\n" + body for body in ("println(size(xs, size(xs, more(&xs))))", "let n = size(xs, more(&xs))\nprintln(n)", "println(size(xs, more(&xs)))\nlet n = 5\nprintln(n)", "println(size(xs, more(&xs)), 1)\nprintln(size(xs, more(&xs)))",
        "println(1, len(X), xs, more(&xs))".replace("len(X)", '"a"'), "var i = 1\ni += size(xs, more(&xs))\nprintln(i)", "println(\n1,\nsize(xs, more(&xs)))", "match len(xs) {\n3 => {\nprintln(size(xs, more(&xs)))\n}\n_ => {}\n}")]
# These print the same after each step, because the call does not look at the old value of the list.
ORDER = [X + "var i = 1\ndefer xs.free()\n" + body for body in (
    "skip(1, xs, note(&xs, 2))", "skip(i, xs, more(&xs))", "skip(i, xs, count(&xs, &i))", "skip(note(&xs, 1), xs, note(&xs, 2))", "println(note(&xs, 1), skip(1, xs, note(&xs, 2)))", "skip(1, xs, skip(note(&xs, 3), xs, note(&xs, 2)))",
    "i += skip(1, xs, count(&xs, &i))\nprintln(i)", "match i {\n1 => skip(1, xs, note(&xs, 2))\n_ => {}\n}", "if i == 1 { skip(1, xs, note(&xs, 2)) }", "let n = skip(1, xs, skip(2, xs, note(&xs, 2)))\nprintln(n)",
    "let p = &i\nskip(*p, xs, count(&xs, p))", "var ys = [1, 2]\nskip(ys[1], xs, count(&xs, &ys[1]))", "var ys = [1, 2]\nskip(ys[1], xs, note(&xs, 2))")]


def follow_memory(lines, message, line):
    """The lines of a program after one step of what a message about memory at a line says, or None if it has no code."""
    lines = list(lines)
    at, text = line - 1, lines[line - 1]
    if found := re.search(r"Move this defer above line (\d+)$", message):
        lines.insert(int(found[1]) - 1, lines.pop(at))
    elif found := re.search(r"In place of (this|that) (?:free|defer), write (defer .*) above (?:line (\d+)|this line)$", message):
        gone = at if found[1] == "this" else int(re.search(r"freed\b.*? on line (\d+)", message)[1]) - 1
        above = int(found[3]) - 1 if found[3] else at
        lines[gone] = ""
        lines.insert(above, found[2])
    elif found := re.search(r"Write let (\w+) = (.*) (?:on the line before|above line (\d+)), and use \1 there$", message):
        above = int(found[3]) - 1 if found[3] else at
        while found[3] and found[2] not in lines[at]:
            at += 1
        assert found[2] in lines[at], (message, text)
        head, _, tail = lines[at].rpartition(found[2])
        lines[at] = head + found[1] + tail
        lines.insert(above, f"let {found[1]} = {found[2]}")
    elif re.search(r"[Rr]emove (this free|one of the two|it or this free)$", message, re.IGNORECASE):
        lines[at] = ""
    elif message.endswith("Move the free after the last use"):
        free = lines.pop(int(re.search(r"freed\b.*? on line (\d+)", message)[1]) - 1)
        lines.insert(max(i for i, x in enumerate(lines) if x == "}"), free)
    else:
        return None
    return lines


def memory_failures(compiler, folder, workers=4):
    """Every mistake with memory that is accepted, or whose advice does not lead to a program that runs, frees
    everything once and has no warning, and how many there were of each kind. One of ORDER also has to print the same."""
    def go(job):
        number, body = job
        source = pathlib.Path(folder) / f"memory{number}.pylos"
        lines = (MEMORY_START + "fn f(c bool) {\n" + body + "\n}\nf(no())\n").split("\n")
        given, said, shown = "\n".join(lines), [], None
        if number >= len(MEMORY):
            source.write_text(given)
            shown = subprocess.run([compiler, "run", str(source)], capture_output=True, text=True, timeout=600, stdin=subprocess.DEVNULL).stdout
        for step in range(6):
            source.write_text("\n".join(lines))
            found = json.loads(subprocess.run([compiler, "check", "--json", str(source)], capture_output=True, text=True, timeout=600).stdout)
            found = found["diagnostics"] + found["warnings"]
            if not found:
                break
            said.append(f'{found[0]["line"]}: {found[0]["message"]}')
            following = follow_memory(lines, found[0]["message"], found[0]["line"])
            if following is None:
                return "without code", [], said
            lines = following
        result = subprocess.run([compiler, "run", "--leaks", str(source)], capture_output=True, text=True, timeout=600, stdin=subprocess.DEVNULL)
        if not said or found or result.returncode or result.stderr or (shown is not None and (shown == "" or result.stdout != shown)):
            return "wrong", [(given, said, "\n".join(lines), result.stderr[:600])], said
        return "followed", [], said

    with concurrent.futures.ThreadPoolExecutor(workers) as pool:
        results = list(pool.map(go, enumerate(MEMORY + ORDER)))
    return [x for _, bad, _ in results for x in bad], collections.Counter(outcome for outcome, _, _ in results), [said for outcome, _, said in results if outcome == "without code"]


# if var, whose message names the form for a value that the block has to free and the one for any
# other. Each is what stands before, the value, the body, and the word that is right.
UNWRAP_START = """struct Box { name str, xs List[int] }
fn made(n int) -> ?str => if n > 9 { none } else { concat("n ", n) }
fn list(n int) -> ?List[int] => if n > 9 { none } else { List.from([n]) }
fn slice(n int) -> ?[]int => if n > 9 { none } else { alloc(int, n) }
fn first(xs []str) -> ?str => if len(xs) == 0 { none } else { xs[0] }
fn count(n int) -> ?int => n
"""
UNWRAPS = [
    ("", "made(1)", "println(x)", "own"), ("", "made(1)", "println(x)\nif len(x) > 9 { return }", "own"), ("", "slice(1)", "x[0] = 2\nprintln(x)", "own"),
    ("", "list(1)", "println(len(x))", "own"), ("", "io_read(\"/etc/hostname\")", "println(len(x) >= 0)", "own"),
    ("var b = Box { .. }\ndefer free(b.name)\n", "made(1)", "b.name = x\nprintln(1)", "let"), ("var kept List[str] = List.new()\n", "made(1)", "kept.push(x)\nprintln(kept)\nfree(kept.pop() else \"\")\nkept.free()", "let"),
    ("own ws List[str] = List.from([\"a\"])\n", "first(ws[..])", "println(x)", "let"), ("own ws List[str] = List.from([\"a\"])\n", "ws.last()", "println(x)", "let"),
    ("own m Map[str, str] = Map.new()\nm.set(\"a\", \"b\")\n", "m.get(\"a\")", "println(x)", "let"), ("", "count(1)", "println(x + 1)", "let"), ("", "\"12\".to_int()", "println(x)", "let")]


def unwrap_failures(compiler, folder, workers=4):
    """Every if var or while var whose message offers an edit, or whose right form fails, leaks or has a
    warning, and how many there were."""
    def go(job):
        number, (before, value, body, word) = job
        source = pathlib.Path(folder) / f"unwrap{number}.pylos"

        def run(*arguments):
            return subprocess.run([compiler, *arguments, str(source)], capture_output=True, text=True, timeout=600, stdin=subprocess.DEVNULL)

        given = f"{UNWRAP_START}fn f() {{\n{before}if var x = {value} {{\n{body}\n}}\n}}\nf()\n"
        source.write_text(given)
        entry = json.loads(run("check", "--json").stdout)["diagnostics"][0]
        message = entry["message"]
        found = re.search(r"Write (if own .*) if this block has to free the value, or else (if let .*?)\. To change it, ", message)
        if not found or "fix" in entry or "suggest" in entry:
            return [(given, message, "", "")]
        bad = []
        text = given.replace(f"if var x = {value}", found[1 + (word == "let")])
        source.write_text(text)
        for arguments in (("check", "--strict"), ("run", "--leaks"), ("run", "--debug")):
            result = run(*arguments)
            if result.returncode or result.stderr:
                bad.append((given, message, text, result.stderr[:600]))
        return bad

    with concurrent.futures.ThreadPoolExecutor(workers) as pool:
        return [x for found in pool.map(go, enumerate(UNWRAPS)) for x in found], len(UNWRAPS)


# Who frees a value. A message may write own alone only where nothing can keep the value, and
# let or var alone only where the same block frees it. Each wrong value stands in each use and
# each context below. st keeps what is given to it, and the program prints that afterwards.
OWNER_START = """extern fn usleep(us u32) -> i32
struct St[T] { slot []T, held T, kept List[T], list *List[T], keys *Map[str, int], n int }
struct Rec[T] { v T, k int }
struct Wrap[T] { d []T }
struct Hold[T] { out *List[T], k int }
enum Msg[T] { Empty, Text(v T) }
fn store[T](dst []T, v T) { dst[0] = v }
fn store2[T](dst []T, v T) { store(dst, v) }
fn store3[T](st *St[T], v T) { st.held = v }
fn put[T](dst []T, v T) -> int { dst[0] = v; return 1 }
fn puts[T](dst []T, v T) -> bool { dst[0] = v; return true }
fn keep[T](xs List[T], v T) { var ys = xs; ys.push(v) }
fn push_to[T](xs *List[T], v T) { xs.push(v) }
fn put_in[T](w Wrap[T], v T) { w.d[0] = v }
fn Wrap.put[T](w Wrap[T], v T) { w.d[0] = v }
fn add_to[T](h Hold[T], v T) { h.out.push(v) }
fn pick[T](r Rec[T]) -> T => r.v
fn start[T](v T) { let t = spawn look(v); join(t) }
fn id[T](v T) -> T => v
fn look[T](v T) -> int => 1
fn St.put[T](st *St[T], v T) { st.slot[0] = v }
fn str.stash(v str, dst []str) { dst[0] = v }
fn later[T](st *St[T], v T) { usleep(2000); println("later ", v, st.n) }
fn fire[T](st *St[T], v T) { let _ = spawn later(st, v) }
struct Bag { xs List[int] }
fn Bag.new() -> Bag => Bag { xs: List.from([1, 2]) }
fn Bag.free(b *Bag) { b.xs.free() }
"""
# For each type: an empty value, what frees one, and wrong values that a message puts right. q
# is what an if let or a loop declares.
OWNER_KINDS = {
    "str": ('""', "free(V)", ["name.toUpperCase()", 'q.lower()', "str(n)", '"x" + name', "n.to_string()", "name.copy()", '"-" * 3', 'q.clone()', 'words.join(",")', "2.5.toFixed(1)"]),
    "[]int": ("[]", "free(V)", ["v.clone()", "v[1..].clone()"]),
    "List[int]": ("List.new()", "V.free()", ["v", "[4, 5]", "List()"]),
    "Map[str, int]": ("Map.new()", "V.free()", ["Map()"]),
    "Builder": ("Builder.new()", "V.free()", ["Builder()"]),
    "Heap[int]": ("Heap.new()", "V.free()", ["Heap()"]),
    "Bag": ("Bag { xs: List.new() }", "V.free()", ["Bag()"]),
}
# What the block does with x afterwards. Z is an empty value, FREE frees x, and FREE(y) another.
OWNER_USES = {
    "nothing": "println(n)", "print": "println(x)", "print2": 'println("a ", x, 1)', "twice": "println(x)\nprintln(x)", "count": "println(len(x))", "while": "var i = 0\nwhile i < len(x) { i += 1 }\nprintln(i)",
    "copy": "own y = concat(x)\nprintln(y)", "equal": "println(x == x)", "find": 'println(x.contains("A"), x.starts_with("b"))', "trim": "println(x.trim())", "first": "println(x[0] as int)", "first1": "let c = x[0]\nprintln(c as int)", "sum": "println(sum(x))", "sums": "println(sum(x[..]))",
    "sort": "sort(x)\nprintln(x)", "sorts": "sort(x[..])\nprintln(x)", "for": "for c in x { println(c as int) }", "add": "println((x[0] + 1) as int)", "if": 'if len(x) > 1 { println(x) }', "ifeq": 'if x == "a" { println(1) }', "push": "x.push(1)\nprintln(x)", "set": 'x.set("a", 1)\nprintln(x)', "has": 'println(x.has("a"))',
    "mapof": "own ids Map[str, int] = Map.new()\nprintln(ids.has(x), ids.get(x) else 0)", "build": "own out = Builder.new()\nout.add(x)\nprintln(out)", "keepcopy": "st.list.push(concat(x))\nfree(st.list.pop() else \"\")", "defer": "defer println(x)\nprintln(n)", "slice": "println(x[..1])",
    # These keep it, or call something that could.
    "store": "store(st.slot, x)", "store2": "store2(st.slot, x)", "store3": "store3(st, x)", "put": "println(put(st.slot, x))", "puts": "if puts(st.slot, x) { println(1) }", "assert": "assert(puts(st.slot, x))", "match": "match put(st.slot, x) { _ => {} }", "keep": "keep(st.kept, x)",
    "pushto": "push_to(st.list, x)", "look": "println(look(x))", "method": "st.put(x)", "stash": "x.stash(st.slot)", "wrap": "put_in(Wrap { d: st.slot }, x)", "wrap2": "let w = Wrap { d: st.slot }\nw.put(x)", "hold": "add_to(Hold { out: st.list, k: 1 }, x)", "hold2": "let h = Hold { out: st.list, k: 1 }\nadd_to(h, x)", "pick": "st.held = pick(Rec { v: x, k: 1 })", "start": "start(x)", "key": "st.keys.set(x, 1)",
    "lookid": "println(look(id(x)))", "elseline": "let o ?T = none\nlet y = o else\n    x\nst.held = y", "held": "st.held = x", "heldid": "st.held = id(x)", "heldslice": "st.held = x[..1]", "heldtrim": "st.held = x.trim()", "slot": "st.slot[0] = x", "keeppush": "st.list.push(x)", "record": "let r = Rec { v: x, k: 1 }\nst.held = r.v",
    "enum": "let e = Msg.Text(x)\nmatch e {\nMsg.Text => st.held = e.v,\n_ => {}\n}", "array": "let a = [x]\nst.held = a[0]", "alias": "let y = x\nst.held = y", "ptr": "let p = &x\nst.held = *p", "ifval": "st.held = if n > 0 { x } else { Z }", "ifval2": "let y = if n > 0 {\nx\n} else {\nZ\n}\nst.held = y", "matchval": "st.held = match n { 0 => Z, _ => x }",
    "matcharm": "let y = match n {\n0 => Z,\n_ => {\nx\n}\n}\nst.held = y", "ifstore": "if n > 0 { store(st.slot, x) }", "ifstore2": "if n > 0 {\nstore(st.slot, x)\n}", "after": "println(x)\nstore(st.slot, x)", "lines": "st.held =\nx", "comment": "st.held = /* c */ x", "semi": "println(1); st.held = x", "split": 'for part in x.split(",") {\nst.held = part\n}',
    "shadow": "if n > 0 {\nlet x = 1\nprintln(x)\n}\nprintln(x)", "deferred": "defer look(x)\nprintln(n)", "thread": "let t = spawn look(x)\njoin(t)", "fire": "fire(st, x)", "mixed": "println(len(x), put(st.slot, x))", "else": "let o ?T = none\nlet y = o else x\nst.held = y",
    # The program frees it, frees it sometimes, or only looks as if it did.
    "free": "println(x)\nFREE", "deferfree": "defer FREE\nprintln(x)", "keptfree": "st.held = x\nst.held = Z\nFREE", "freeif": "println(x)\nif n < 0 {\nFREE\n}", "freealias": "let y = x\nprintln(x)\nFREE(y)", "freetext": 'println(x, " FREE ")', "freecomment": "println(x)\n// FREE",
    "freeother": "println(x)\nlet r = Rec { v: concat(\"a\"), k: 1 }\nfree(r.v)", "freelater": "println(x)\nif n > 0 {\nlet x = concat(\"a\")\nfree(x)\n}", "freeleave": "if n < 0 { return }\nprintln(x)\nFREE", "freereturn": "println(x)\nif n > 0 { return }\nFREE", "freeset": "x = Z\nFREE", "freedeep": "{\nFREE\n}\nprintln(n)",
}
# Uses of the value where it stands, as @.
OWNER_PLACES = {
    "print": "println(@)", "count": "println(len(@))", "equal": "println(@ == Z)", "if": "if @ == Z { println(1) }", "iflen": "if len(@) > 0 { println(1) }", "let": "let k = len(@)\nprintln(k)", "for": "for c in @ { println(c as int) }", "copy": "own y = concat(@)\nprintln(y)", "sum": "println(sum(@))",
    "look": "println(look(@))", "store": "store(st.slot, @)", "put": "println(put(st.slot, @))", "puts": "if puts(st.slot, @) { println(1) }", "assert": "assert(puts(st.slot, @))", "held": "st.held = @", "heldid": "st.held = id(@)", "slot": "st.slot[0] = @", "push": "st.list.push(@)", "keep": "keep(st.kept, @)",
    "method": "st.put(@)", "record": "let r = Rec { v: @, k: 1 }\nst.held = r.v", "array": "let a = [@]\nst.held = a[0]", "arg": "let y = id(@)\nst.held = y", "guard": "if n > 0 { println(@) }", "guard2": "println(1); println(@)", "while": "var i = 0\nwhile i < len(@) { i += 1 }\nprintln(i)", "and": "if n > 0 and len(@) > 0 { println(1) }",
    "matcharm": "match n { 7 => println(@), _ => {} }", "ifval": "st.held = if n > 0 { @ } else { Z }", "fire": "fire(st, @)", "join": 'st.held = id(@)\nprintln(1)', "trim": "st.held = (@).trim()", "nested": "println(look(id(@)))", "lines": "println(\n@\n)",
    # Statements that go on in the next line, and branches and arms that are one value.
    "andline": "let k = n > 0 and\nlen(@) > 0\nprintln(k)", "orline": "let k = n < 0 or\nlen(@) > 0\nprintln(k)", "three": "let k = 1 +\n2 +\nlen(@)\nprintln(k)", "args": "println(\n1,\n@\n)",
    "branch": "let k = if n > 0 {\nlen(@)\n} else { 0 }\nprintln(k)", "armvalue": "let k = match n {\n7 => len(@),\n_ => 0\n}\nprintln(k)", "armline": "match n {\n7 => println(@),\n_ => {}\n}", "elseif": "if n < 0 {\nprintln(1)\n} else if len(@) > 0 {\nprintln(2)\n}",
}
# What makes each type rightly. A use that this does not fit is no use of the type.
OWNER_MADE = {"str": "concat(name)", "[]int": "clone(v)", "List[int]": "List.from(v)", "Map[str, int]": "Map.new()", "Builder": "Builder.new()", "Heap[int]": "Heap.new()", "Bag": "Bag.new()"}
OWNER_CONTEXTS = {
    "function": "fn inN(ARGS) {\nBODY\n}", "loop": "fn inN(ARGS) {\nfor _ in 0..2 {\nBODY\n}\n}", "method": "struct MN { k int }\nfn MN.go(m MN, ARGS) {\nBODY\n}\nfn inN(PASSED) { MN { k: 1 }.go(st, name, q, n, v, words) }", "one": "fn inN(ARGS) {\nif n > 0 { ONE }\n}",
    "iflet": "fn inN(ARGS0) {\nlet o ?str = name\nif let q = o {\nBODY\n}\n}", "ifletone": "fn inN(ARGS0) {\nlet o ?str = name\nif let q = o { ONE }\n}", "forone": "fn inN(ARGS0) {\nfor q in words { ONE }\n}", "arm": "fn inN(ARGS) {\nmatch n {\n7 => {\nBODY\n},\n_ => {}\n}\n}", "armone": "fn inN(ARGS) {\nmatch n { 7 => { ONE }, _ => {} }\n}",
    "thread": "fn workN(ARGS) {\nBODY\n}\nfn inN(ARGS) { let t = spawn workN(st, name, q, n, v, words); join(t) }", "block": "fn inN(ARGS) {\n{\nBODY\n}\n}", "arrow": "fn inN(ARGS) => ONE", "script": "", "test": "",
}
OWNER_ARGS = "st *St[T], name str, q str, n int, v []int, words []str"


def owner_program(cases):
    """A program of cases, each as (number, type, context, body). The body has a line for each statement."""
    whole, start, tests = OWNER_START, 'let name = "bo,b"\nlet q = "Cd"\nlet n = 7\nvar numbers = [3, 1, 2]\nlet v = numbers[..]\nvar two = ["a", "b"]\nlet words = two[..]\n', ""
    for number, kind, context, body in cases:
        zero = OWNER_KINDS[kind][0]
        state = f"var list List[{kind}] = List.new()\nown slot = alloc({kind}, 1)\nslot[0] = {zero}\nvar keys Map[str, int] = Map.new()\nvar state St[{kind}] = St {{ slot: slot, held: {zero}, kept: List.new(), list: &list, keys: &keys, n: 1 }}\nlet st = &state\n"
        shown = "println(st.slot, st.held, st.kept, *st.list, keys)\nst.kept.free()\nlist.free()\nkeys.free()\n"
        if context in ("script", "test"):
            text = state + ("{\n" + body + "\n}\n" if context == "test" else body + "\n") + shown
            for word in ("list", "slot", "state", "keys", "st"):
                text = re.sub(rf"(?<![.\w]){word}\b(?!:)", f"{word}{number}", text)
            if context == "test":
                whole += f'test "t{number}" {{\n{start}{text}}}\n'
            else:
                tests += text
            continue
        one = "; ".join(body.split("\n"))
        text = OWNER_CONTEXTS[context].replace("ARGS0", OWNER_ARGS.replace("q str, ", "")).replace("ARGS", OWNER_ARGS).replace("PASSED", OWNER_ARGS)
        text = re.sub(r"\bT\b", kind, text).replace("BODY", body).replace("ONE", one)
        text = re.sub(r"\b(in|work|M)N\b", rf"\g<1>{number}", text)
        given = "st, name, n, v, words" if "ARGS0" in OWNER_CONTEXTS[context] else "st, name, q, n, v, words"
        whole += text + "\n"
        whole += f"fn case{number}(name str, q str, n int, v []int, words []str) {{\n{state}in{number}({given})\n{shown}}}\n"
        tests += f"case{number}(name, q, n, v, words)\n"
    return whole + start + tests


def owner_jobs():
    for kind, (zero, free, values) in OWNER_KINDS.items():
        for context in OWNER_CONTEXTS:
            for value in values:
                for use, body in OWNER_USES.items():
                    if value in ("List()", "Builder()") and re.search(r"x\[(0|\.\.1)", body):
                        continue
                    if context == "arrow" or (context in ("one", "ifletone", "forone", "armone") and re.search(r"//|[{(,=]$", body, re.M)):
                        continue
                    for word in ("let", "var", "own"):
                        if word == "own" and "FREE" in body or word != "var" and re.search(r"^x = |^x\.(push|set)", body) or (word == "var" and use not in ("print", "store", "free", "freeset", "push", "set", "look")):
                            continue
                        typed = f" {kind}" if kind in ("List[int]", "Map[str, int]", "Heap[int]") else ""
                        text = re.sub(r"FREE\((\w)\)", lambda m: free.replace("V", m[1]), body).replace("FREE", free.replace("V", "x"))
                        yield kind, context, value, f"{word}:{use}", f"{word} x{typed} = {value}\n" + re.sub(r"\bT\b", kind, re.sub(r"\bZ\b", zero, text))
                for place, body in OWNER_PLACES.items():
                    if (context == "arrow" and ("\n" in body or not body.startswith(("println(", "store(", "st.put(")))) or (context in ("one", "ifletone", "forone", "armone") and re.search(r"([({,+]|and|or)$", body, re.M)):
                        continue
                    yield kind, context, value, place, re.sub(r"\bT\b", kind, re.sub(r"\bZ\b", zero, body)).replace("@", value)


def taken(text, found, value):
    """The program after what a message about a wrong value says word for word, or None if it names no word for who frees it."""
    message, repair = found["message"], found.get("fix") or found.get("suggest")
    said = re.search(r"\b[Ww]rite ((?:own|let|var) \w+.*?)(?:, or pass several.*)?$", message)
    if repair and (said or re.search(r"\b(own|let|var) ", " ".join(edit["text"] for edit in repair["edits"]))):
        return repaired(text, repair["edits"])
    if repair or not said:
        return None
    lines = text.split("\n")
    row = found["line"] - 1
    if before := re.match(r"(.*?)" + BEFORE + r", and (\w+) here$", said[1]):
        at = lines[row].index(value) if lines[row].count(value) == 1 else found["column"] - 1
        if "in a line before this statement" in message:
            lines[row] = lines[row][:at] + before[2] + lines[row][at + len(value):]
            while re.search(r"([(\[,+*/%=<>-])$", lines[row - 1]):
                row -= 1
            lines[row:row] = re.split(r" and (?=(?:own|let|var) )", before[1])
            return "\n".join(lines)
        head, start, end = lines[row][:at], 0, "\n"
        if "before this statement" in message:
            start, end = max((head.rfind(mark) + len(mark) for mark in ("{ ", "; ") if mark in head), default=head.find("else ") + 5), "; "
        lines[row] = head[:start] + end.join(re.split(r" and (?=(?:own|let|var) )", before[1])) + end + head[start:] + before[2] + lines[row][at + len(value):]
        return "\n".join(lines)
    line = re.search(rf"(?:let|var|own) \w+[^=\n;]*= {re.escape(value)}", lines[row])
    if not line:
        return None
    lines[row] = lines[row].replace(line[0], re.sub(r" and (?=(?:own|let|var) )", "; ", said[1]), 1)
    return "\n".join(lines)


# Programs in which one word alone was wrong once. The wrong value stands between two @.
_LOOP = 'fn main() {\n    let name = "bob"\n    own slot = alloc(str, 1)\n    slot[0] = ""\n    for _ in 0..1 {\n        let s = @name.toUpperCase()@\n        USE\n    }\n    println(slot[0])\n}\n'
_ONE = 'fn main() {\n    let name = "bob"\n    let s = @name.toUpperCase()@\n    USE\n}\n'
_JOIN = 'struct R { parts []str }\nfn get(r R) -> []str => r.parts\nfn main() {\n    own ps = alloc(str, 2)\n    ps[0] = "a"\n    ps[1] = "b"\n    let r = R { parts: ps }\n    USE\n    println(ps[0])\n}\n'
OWNER_FILES = [start + body.replace("USE", use) for start, body, use in (
    ("fn store(dst []str, s str) { dst[0] = s }\n", _LOOP, "store(slot, s)"), ("fn put(d []str, s str) { if len(s) > 0 { d[0] = s } }\n", _LOOP, "put(slot, s)"), ("fn put2(d []str, s str) { d[0] = s }\nfn put(d []str, s str) { put2(d, s) }\n", _LOOP, "put(slot, s)"),
    ("fn put(d []str, s str) -> int { d[0] = s; return 1 }\n", _LOOP, "println(put(slot, s))"), ("fn put(d []str, s str) -> int { d[0] = s; return 1 }\n", _LOOP, "match put(slot, s) { _ => {} }"), ("fn put(d []str, s str) -> bool { d[0] = s; return true }\n", _LOOP, "if put(slot, s) { println(1) }"),
    ("fn put(d []str, s str) -> bool { d[0] = s; return true }\n", _LOOP, "assert(put(slot, s))"), ("fn put(d []str, s str) { d[0] = s }\n", _LOOP, "println(1)\n        put(slot, s)"), ("struct H { d []str }\nfn H.put(h H, s str) { h.d[0] = s }\n", _LOOP, "let h = H { d: slot }\n        h.put(s)"),
    ("fn str.stash(s str, dst []str) { dst[0] = s }\n", _LOOP, "s.stash(slot)"), ("extern fn usleep(us u32) -> i32\nfn worker(s str) {\n    usleep(20000)\n    println(s)\n}\nfn fire(s str) { let t = spawn worker(s) }\n", _LOOP, "fire(s)\n        usleep(1)"), ("", _LOOP, "slot[0] = if len(name) > 0 { s } else { \"\" }"),
    ("", _ONE, "println(s)\n    // was: free(s)"), ("", _ONE, 'println(s, " call free(s) later")'), ("fn drop(s str) { free(s) }\n", _ONE, "println(s)"), ("", _ONE + "fn drop(s str) {\n    defer free(s)\n}\n", "println(s)"), ("struct W { s List[int] }\n", _ONE, "var w = W { s: List.new() }\n    println(s)\n    w.s.free()"),
    ("", _ONE, 'println(s)\n    if len(s) > 1 {\n        let s = concat("a")\n        free(s)\n    }'), ("", _ONE, "println(s)\n    if len(s) > 9 { free(s) }"), ("", _ONE, "println(s)\n    free(s)"),
    ("", _JOIN, 'println(@",".join(get(r))@)'), ("", _JOIN, 'println(@get(r).join(",")@)'), ("", _JOIN, 'println(@",".join(ps)@)'),
    ("", _ONE, 'let xs []str = []\n    if len(xs) > 0 { println(xs[0].toUpperCase()) }'.replace("xs[0].toUpperCase()", "@xs[0].toUpperCase()@")), ("", _ONE, 'let o ?str = "a"\n    if let v = o { println(@v.toUpperCase()@) }'), ("", _ONE, 'let xs = ["a", "b"]\n    for x in xs { println(@x.toUpperCase()@) }'),
    ("fn store(dst []([]int), s []int) { dst[0] = s }\n".replace("[]([]int)", "[][]int"), "fn main() {\n    let xs = [3, 1]\n    own slot = alloc([]int, 1)\n    for _ in 0..1 {\n        let ys = @xs[..].clone()@\n        USE\n    }\n    println(slot[0])\n}\n", "store(slot, ys)"),
)]


def owner_file_failures(compiler, folder, workers=4):
    """The programs above whose message does not hold, and how many of each outcome there were."""
    def go(numbered):
        number, given = numbered
        source = pathlib.Path(folder) / f"file{number}.pylos"

        def run(*arguments):
            return subprocess.run([compiler, *arguments, str(source)], capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=600)

        # The expression that comes last is the one that the message is about.
        *_, value, _ = given.split("@")
        text = given.replace("@", "")
        if given.count("@") > 2:
            text = text.replace("let s = name.toUpperCase()", 'let s = "a"')
        source.write_text(text)
        found = json.loads(run("check", "--json").stdout)["diagnostics"][0]
        new = taken(text, found, value)
        if not new or CHOICE.search(found["message"]):
            return ("choice", "") if "fix" not in found and "suggest" not in found else ("choice with an edit", text + found["message"])
        source.write_text(new)
        for arguments in (("check", "--strict"), ("run",), ("run", "--leaks")):
            result = run(*arguments)
            if result.returncode or result.stderr:
                return "wrong", new + found["message"] + "\n" + result.stderr[:600]
        return "followed", ""

    with concurrent.futures.ThreadPoolExecutor(workers) as pool:
        results = list(pool.map(go, enumerate(OWNER_FILES)))
    return [more for _, more in results if more], collections.Counter(outcome for outcome, _ in results)


def owner_failures(compiler, folder, step=1, workers=4):
    """Every message with own, let or var for a new value that does not hold where it is followed to the letter,
    and how many of each outcome there were."""
    folder = pathlib.Path(folder)

    def run(*arguments):
        return subprocess.run([compiler, *map(str, arguments)], capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=600)

    def follow(numbered):
        number, (kind, context, value, use, body) = numbered
        source = folder / f"owner{number}.pylos"
        # In a script the names of one case are not those of another.
        named = re.sub(r"(?<!\")\bx\b(?!:)", f"x{number}", body) if context == "script" else body
        text = owner_program([(number, kind, context, named)])
        source.write_text(text)
        found = json.loads(run("check", "--json", source).stdout)["diagnostics"]
        about = (kind, context, value, use)
        if not found:
            return "accepted", about, "", None
        message, repair = found[0]["message"], found[0].get("fix") or found[0].get("suggest")
        if CHOICE.search(message) or WITHOUT_CODE in message or "with own if this block" in message or "declare it with own" in message:
            return ("choice with an edit" if repair else "choice"), about, message, None
        new = taken(text, found[0], value)
        if not new:
            return "no word", about, message, None
        source.write_text(new)
        checked = run("check", "--strict", source)
        if checked.returncode:
            return "refused", about, message, new + (checked.stdout + checked.stderr)[:600]
        return "followed", about, message, (number, kind, context, new)

    def runs(cases):
        """The cases that fail or leak. Programs that pass run together."""
        source = folder / f"owners{cases[0][0]}_{len(cases)}.pylos"
        bodies, begin = [], None
        whole = OWNER_START
        first = cases[0][3]
        begin = first[first.index('let name = "bo,b"\n'):first.index("let words = two[..]\n") + 20]
        test = cases[0][2] == "test"
        for _, _, _, text in cases:
            rest = text[len(OWNER_START):]
            if test:
                whole += rest[:rest.rindex(begin)]
            else:
                whole += rest[:rest.index(begin)]
                bodies.append(rest[rest.index(begin) + len(begin):])
        source.write_text(whole + begin + "".join(bodies))
        failed = ""
        for arguments in (("test", source),) if test else (("run", source), ("run", "--leaks", source)):
            result = run(*arguments)
            if result.returncode or result.stderr:
                failed = result.stderr[:600] + result.stdout[-300:]
                break
        if not failed:
            return []
        if len(cases) == 1:
            return [(cases[0], failed)]
        half = len(cases) // 2
        return runs(cases[:half]) + runs(cases[half:])

    def fits(numbered):
        number, (kind, value, body) = numbered
        source = folder / f"fits{number}.pylos"
        typed = body.replace(f" x {kind} = {value}", f" x = {value}").replace(value, OWNER_MADE[kind])
        for word in ("own", "let", "var"):
            source.write_text(owner_program([(number, kind, "function", re.sub(r"^(let|var|own) x = ", f"{word} x {kind} = ", typed))]))
            if run("check", source).returncode == 0:
                return True
        return False

    jobs = list(itertools.islice(enumerate(owner_jobs(), 1), 0, None, step))
    shapes = {}
    for _, (kind, _, value, use, body) in jobs:
        shapes.setdefault((kind, use), (kind, value, body))
    seen, bad, good = collections.Counter(), [], collections.defaultdict(list)
    with concurrent.futures.ThreadPoolExecutor(workers) as pool:
        fitting = {shape for shape, fine in zip(shapes, pool.map(fits, enumerate(shapes.values()))) if fine}
        jobs = [job for job in jobs if (job[1][0], job[1][3]) in fitting]
        said = {}
        for outcome, about, message, more in pool.map(follow, jobs):
            seen[outcome] += 1
            if outcome == "followed":
                good[about[1] if about[1] in ("test", "script") else ""].append(more)
                said[more[0]] = (about, message)
            elif outcome in ("refused", "choice with an edit"):
                bad.append((outcome, about, message, more or ""))
        groups = [cases[at:at + 40] for cases in good.values() for at in range(0, len(cases), 40)]
        for found in pool.map(runs, groups):
            bad += [("wrong when run", *said[case[0]], case[3] + error) for case, error in found]
    return bad, seen


# The methods of the library that a hint takes to keep nothing. A program may declare each, and
# then its own is called.
LISTED = ("find contains starts_with ends_with count char_count to_int to_float utf8_error to_upper to_lower replace has get set remove push pop insert "
          "last clear reserve truncate add add_byte").split()


def claim_failures(compiler, folder, step=1, workers=4):
    """Messages that name one word for a value that a method of the program with the name of one of the library's
    keeps, and how many of each outcome there were. The method stands in the file, in another or has an error in syntax."""
    folder = pathlib.Path(folder)
    fills = {"List[int]": ("x.push(7)", "x.insert(0, 7)"), "Map[str, int]": ('*x.at("a") = 1',) * 2, "Builder": ('x.add("abc")', "x.add_byte('a')"), "Heap[int]": ("x.push(7)", "")}
    values = [(kind, None) for kind in fills] + [(kind, OWNER_KINDS[kind][2][0]) for kind in (*fills, "str")]
    jobs = [(kind, value, name, context, where) for name in LISTED for kind, value in values for context in OWNER_CONTEXTS if context != "arrow" for where in ("here", "there", "broken")]

    def run(*arguments):
        return subprocess.run([compiler, *map(str, arguments)], capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=600)

    def follow(numbered):
        number, (kind, value, name, context, where) = numbered
        source, other = folder / f"claim{number}.pylos", folder / f"claims{number}.pylos"
        fill = fills.get(kind, ("",) * 2)[name in ("push", "add")]
        method = f"fn {kind.split('[')[0]}.{name}(x {kind}, dst []{kind}) {{ dst[0] = x }}\n"
        x = f"x{number}" if context == "script" else "x"

        def program(first, method):
            text = owner_program([(number, kind, context, "\n".join(line for line in (first, fill.replace("x.", f"{x}."), f"{x}.{name}(st.slot)") if line))])
            if where != "there":
                return method + text
            other.write_text(method)
            return f'import "claims{number}"\n' + text

        # Some names a program may not take, or not with these parameters.
        source.write_text(program(f"var {x} {kind} = {OWNER_MADE[kind]}", method))
        if run("check", source).returncode:
            return "not declared", None
        text = program(f"var {x} {kind}" + (f" = {value}" if value else ""), method.replace("= x }", "= x x }") if where == "broken" else method)
        source.write_text(text)
        found = [item for item in json.loads(run("check", "--json", source).stdout)["diagnostics"] if "expected a newline" not in item["message"]]
        if not found:
            return "accepted", text
        said = found[0]
        if CHOICE.search(said["message"]) or WITHOUT_CODE in said["message"]:
            return ("choice", None) if "fix" not in said and "suggest" not in said else ("choice with an edit", text + said["message"])
        return "one word", text + said["message"]

    with concurrent.futures.ThreadPoolExecutor(workers) as pool:
        results = list(pool.map(follow, itertools.islice(enumerate(jobs), 0, None, step)))
    return [more for _, more in results if more], collections.Counter(outcome for outcome, _ in results)


# Statements with a str that is only there where a condition holds, or that has no line of its
# own before it. @ is the str, and ws is empty.
PLACE_FILES = [
    "let k = len(ws) > 0 and\n    len(@) > 0\nprintln(k)", "let k = len(ws) == 0 or\n    len(@) > 0\nprintln(k)", "let k = n > 0 and\n    len(ws) > 0 and\n    len(@) > 0\nprintln(k)", "if true and\n    len(ws) > 0 and len(@) > 0 {\n    println(1)\n}",
    "let k = not (len(ws) == 0\n    or len(@) > 0)\nprintln(k)", "let k = (len(ws) > 0 and\n    len(@) > 0)\nprintln(k)", "println(len(ws) > 0 and\n    len(@) > 0)", "while len(ws) > n and\n    len(@) > 0 { println(1) }",
    "let k = if len(ws) > 0 {\n    len(@)\n} else { 0 }\nprintln(k)", "let k = if len(ws) == 0 { 0 } else {\n    len(@)\n}\nprintln(k)", "var k = 0\nk = if len(ws) > 0 {\n    len(@)\n} else { 0 }\nprintln(k)", "println(if len(ws) > 0 {\n    len(@)\n} else { 0 })", "println(if len(ws) > 0 { len(@) } else { 0 })",
    "let k = match len(ws) {\n    0 => 0,\n    _ => len(@)\n}\nprintln(k)", "match len(ws) {\n    0 => {},\n    _ => println(@)\n}", "match len(ws) {\n    0 => {},\n    _ => {\n        println(@)\n    }\n}", "match len(ws) { 0 => {}, _ => { println(1); println(@) } }",
    "if len(ws) == 0 {\n    println(1)\n} else if len(@) > 0 {\n    println(2)\n}", "if len(ws) == 0 {\n    println(1)\n} else {\n    println(@)\n}", "for w in ws { println(len(w), @) }", "for i in 0..len(ws) {\n    println(i +\n        1 +\n        len(@))\n}", "while len(ws) > n { println(@) }",
    "let o ?int = 1\nlet k = o else len(@)\nprintln(k)", "let o ?int = 1\nlet k = o else {\n    println(@)\n    return\n}\nprintln(k)", "if len(ws) > 0 { println(1); println(@) }", "if len(ws) > 0 {\n    let k = 1 +\n        2 +\n        len(@)\n    println(k)\n}", "if len(ws) > 0 {\n    println(\n        1,\n        @\n    )\n}",
    # These always run, so the str is one that is there.
    "let k = 1 +\n    2 +\n    len($)\nprintln(k)", "println(\n    1,\n    $\n)", "println(1); println($)", "if n == 0 { println(1) }; println($)", "let k =\n    len($)\nprintln(k)", "let k = [1,\n    len($)]\nprintln(k)", "{\n    println($)\n}", "for i in 0..len($) { println(i) }", "let k = if len($) > 0 { 1 } else { 2 }\nprintln(k)",
    "match len($) { 0 => {}, _ => println(1) }", "if len($) == 0 { println(1) } else if n == 0 { println(2) }", "arena {\n    println($)\n}", "println(1)\n// and\nprintln($)", 'println("and")\nprintln($)', "let band = 1\nprintln(band)\nprintln($)",
]


def place_failures(compiler, folder, step=1, workers=4):
    """Places of PLACE_FILES that do not compile or mean something else, and how many of each outcome there were."""
    wholes = {"function": ("fn f(name str, n int, ws []str) {\n", "\n}\nlet none_there []str = []\nf(\"bob\", 0, none_there)\n", "    "), "script": ('let name = "bob"\nlet n = 0\nlet ws []str = []\n', "\n", ""),
              "loop": ("fn f(name str, n int, ws []str) {\n    for _ in 0..2 {\n", "\n    }\n}\nlet none_there []str = []\nf(\"bob\", 0, none_there)\n", " " * 8), "test": ('test "t" {\n    let name = "bob"\n    let n = 0\n    let ws []str = []\n', "\n}\n", "    ")}

    def follow(numbered):
        number, (body, whole) = numbered
        source = pathlib.Path(folder) / f"place{number}.pylos"
        start, end, indent = wholes[whole]
        body = indent + body.replace("\n", "\n" + indent)

        def run(text, *arguments):
            source.write_text(text)
            return subprocess.run([compiler, *arguments, str(source)], capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=600)

        value = "ws[0].toUpperCase()" if "@" in body else "name.toUpperCase()"
        right = start + re.sub("[@$]", value.replace("toUpperCase", "to_upper"), body) + end
        wrong = start + re.sub("[@$]", value, body) + end
        if whole == "script" and "return" in body or run(right, "check").returncode:
            return "not accepted", None
        said = json.loads(run(wrong, "check", "--json").stdout)["diagnostics"][0]
        new = taken(wrong, said, value)
        if not new:
            return ("no place", None) if WITHOUT_CODE in said["message"] else ("no advice", wrong + said["message"])
        mode = ["test"] if whole == "test" else ["run"]
        want, got = run(right, *mode), run(new, *mode, *(["--leaks"] if mode == ["run"] else []))
        if got.returncode or got.stderr and whole != "test" or (got.stdout != want.stdout and whole != "test"):
            return "wrong", new + said["message"] + "\n" + got.stderr[:600]
        return "followed", None

    with concurrent.futures.ThreadPoolExecutor(workers) as pool:
        results = list(pool.map(follow, itertools.islice(enumerate(itertools.product(PLACE_FILES, wholes)), 0, None, step)))
    return [more for _, more in results if more], collections.Counter(outcome for outcome, _ in results)


# Statements with more than one wrong str, as A, B and C. rename changes name.
PLACE_MANY = [
    "println(A, B)", "println(A); println(B)", "println(A, rename(&name)); println(B)", "println(rename(&name), A)", "println(name, A)", "let j = len(A) + rename(&name) + len(B)\nprintln(j)", "let j = two(rename(&name), len(A))\nprintln(j)",
    "println(rename(&name)); println(A)", "let j = [rename(&name),\n    len(A)]\nprintln(j)", "marks[rename(&name)] = len(A)\nprintln(marks)", "marks[0] += two(1, len(A))\nprintln(marks)", "let r = Pair { a: rename(&name), b: len(A) }\nprintln(r)",
    "if len(A) > 9 {\n    println(1)\n} else if len(B) > 0 { println(C) }", "if len(A) > 9 {\n} else if len(B) > 9 {\n} else if len(C) > 0 { println(name) }", "if len(A) > 9 { println(1) } else if rename(&name) > 0 { println(B) }", "if len(A) > 9 { println(B) } else { println(C) }",
    "if two(rename(&name), len(A)) > 0 { println(B) }", "for i in rename(&name)..len(A) { println(i) }", "for i in 0..len(A) { println(B) }", "while k < len(A) {\n    k += 1\n    println(B)\n}", "let t = A\nprintln(t, B)\nlet t2 = 1\nprintln(t2, C)", "println(A)\nlet t = 1\nprintln(t, B)",
    "match len(A) {\n    3 => println(B),\n    _ => {\n        println(1); println(C)\n    }\n}", "match two(rename(&name), len(A)) { 0 => {}, _ => println(1) }", "println(\n    A,\n    B\n)\nprintln(C)", "println(\n    rename(&name),\n    A\n)", "{ println(A); println(B) }", "println(1); println(A); println(B); println(C)",
    "defer println(A)\nprintln(B)", "let j = rename(&name) > 0 and len(A) > 0\nprintln(j)", "let j = len(A) > 0 and len(B) > 0\nprintln(j)", "let j = if len(A) > 0 { len(B) } else { len(C) }\nprintln(j)", "println(len(A) + 1, (len(B)))", "println(A, (k + 1) * 2, len(B))", "if let j = maybe(rename(&name)) { println(j, A) }", "if let j = maybe(len(A)) { println(j, B) }",
    "let j = maybe(rename(&name)) else len(A)\nprintln(j)", "println(if len(A) > 9 { 1 } else { 2 }); println(B)", "println(/* ( */ A); println(B) // C", "println(\"a;b{\", A); println(\"}\", B)", "k = len(A); k = len(B)\nprintln(k)", "println(1) // {\nprintln(A)",
]
PLACE_VALUES = {
    "name": ("name.toUpperCase()", "name.toLowerCase()", "name.upper()"), "made": ("concat(name, 1).toUpperCase()", "concat(name, 2).toLowerCase()", "concat(name, 3).upper()"),
    "both": ("name.toUpperCase()", "concat(name).toLowerCase()", "again(name).upper()"), "read": ("again(name).toUpperCase()", "name[again_at(&name)..].toLowerCase()", "(name).upper()"),
    "new": ("fresh(name).toUpperCase()", "concat(fresh(name), 1).toLowerCase()", "concat(concat(name), name).upper()"),
}


def many_place_failures(compiler, folder, step=1, workers=4):
    """Programs with several wrong values that do not compile, print something else or leak after every message is followed
    in its order, and how many of each outcome there were."""
    start = """struct Pair { a int, b int }
fn rename(p *str) -> int { *p = "evelyn"; return 1 }
fn two(a int, b int) -> int => a * 10 + b
fn maybe(a int) -> ?int => if a > 0 { a } else { none }
fn again(a str) -> str => a
fn fresh(a str) -> str => concat(a, "!")
fn again_at(p *str) -> int { *p = "zed"; return 1 }
"""
    state = 'var name = "bob"\nvar k = 0\nvar marks = [0, 0]\n'
    wholes = {"function": ("fn main() {\n", "\n}\n"), "script": ("", "\n"), "loop": ("fn main() {\nfor _ in 0..2 {\n", "\n}\n}\n"), "test": ('test "t" {\n', "\n}\n")}
    jobs = list(itertools.islice(enumerate(itertools.product(PLACE_MANY, PLACE_VALUES, wholes)), 0, None, step))

    def follow(numbered):
        number, (body, values, whole) = numbered
        source = pathlib.Path(folder) / f"many{number}.pylos"
        before, after = wholes[whole]
        wrong = start + before + state + body + after
        for letter, value in zip("ABC", PLACE_VALUES[values]):
            wrong = re.sub(rf"\b{letter}\b", lambda _: value, wrong)

        def right(text):
            return text.replace("toUpperCase", "to_upper").replace("toLowerCase", "to_lower").replace(".upper()", ".to_upper()")

        def run(text, *arguments):
            source.write_text(text)
            return subprocess.run([compiler, *arguments, str(source)], capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=600)

        def shown(text, *more):
            if whole != "test":
                return run(text, "run", *more)
            # A test shows what it prints only when it fails.
            return run(text.replace('test "t" {', "fn shown() {") + "shown()\n", "run", *more)

        if run(right(wrong), "check").returncode:
            return ["not accepted"], None
        new, outcomes, said = wrong, [], ""
        for _ in range(4):
            messages = [item for item in json.loads(run(new, "check", "--json").stdout)["diagnostics"] if "error" in item.get("severity", "error")]
            if not messages:
                break
            for found in messages:
                value = next((value for value in PLACE_VALUES[values] if f"no method '{re.search('[.]([a-zA-Z]+)[(][)]$', value)[1]}'" in found["message"]), None)
                if not value or value not in new:
                    return ["wrong"], new + found["message"]
                said += found["message"] + "\n"
                # Lines before it can have moved it down.
                rows = [row for row, line in enumerate(new.split("\n"), 1) if value in line]
                followed = None if CHOICE.search(found["message"]) else taken(new, {**found, "line": rows[0], "column": new.split("\n")[rows[0] - 1].index(value) + 1}, value)
                if followed:
                    outcomes.append("followed")
                    new = followed
                elif WITHOUT_CODE in found["message"] or CHOICE.search(found["message"]):
                    outcomes.append("no place" if WITHOUT_CODE in found["message"] else "choice")
                    new = new.replace(value, right(value), 1)
                else:
                    return ["wrong"], new + found["message"]
        want, got = shown(right(wrong)), shown(new)
        if got.stdout != want.stdout or got.returncode != want.returncode or got.stderr and not want.stderr:
            return ["wrong"], f"{wrong}\n{said}\n{new}\n{got.stdout}{got.stderr[:600]}\nwanted {want.stdout}"
        if set(outcomes) == {"followed"} and (leaked := shown(new, "--leaks").stderr):
            return ["wrong"], f"{wrong}\n{said}\n{new}\n{leaked[:600]}"
        return outcomes, None

    with concurrent.futures.ThreadPoolExecutor(workers) as pool:
        results = list(pool.map(follow, jobs))
    return [more for _, more in results if more], collections.Counter(outcome for outcomes, _ in results for outcome in outcomes)


# Where a value that is made of new memory can stand, as (what stands there, whether something keeps it). Where something
# keeps it, the program frees it itself. @ is the value.
INNER_START = """enum Item { None, Text(s str) }
struct Rec { s str }
struct Bag { xs List[str] }
struct Deep { r Rec, n int }
fn keep(xs *List[str], s str) { xs.push(s) }
fn same(s str) -> str => s
fn size(s str) -> int => len(s)
fn copied(s str) -> str => concat(s)
fn wrap(s str) -> Rec => Rec { s: s }
fn bag(xs List[str]) -> Bag => Bag { xs: xs }
fn release(b Bag) {
    for s in b.xs { free(s) }
    var xs = b.xs
    xs.free()
}
"""
INNER_FORMS = {
    "let": ("let x = @\ndefer free(x)\nprintln(x)", True), "typed": ("let x str = @\ndefer free(x)\nprintln(x)", True), "read": ("let x = @\nprintln(x)", False), "assign": ('var x = ""\nx = @\nprintln(x)\nfree(x)', True),
    "array": ("var xs = [@]\ndefer free_all(xs[..])\nprintln(xs[0])", True), "arrays": ("var xs = [[@]]\nprintln(xs[0][0])\nfree(xs[0][0])", True), "record": ("let r = Rec { s: @ }\ndefer free(r.s)\nprintln(r.s)", True),
    "records": ("let d = Deep { r: Rec { s: @ }, n: 1 }\nprintln(d.r.s)\nfree(d.r.s)", True), "enum": ("let e = Item.Text(@)\nmatch e {\n    Text(s) => { println(s); free(s) }\n    None => {}\n}", True), "option": ("let o ?str = @\nif let s = o { println(s); free(s) }", True),
    "List.from": ("own xs = List.from([@])\ndefer free_all(xs[..])\nprintln(xs[0])", True), "push": ("own xs List[str] = List.new()\ndefer free_all(xs[..])\nxs.push(@)\nprintln(xs[0])", True), "insert": ("own xs List[str] = List.new()\ndefer free_all(xs[..])\nxs.insert(0, @)\nprintln(xs[0])", True),
    "value": ("own m Map[int, str] = Map.new()\ndefer m.free_values()\nm.set(1, @)\nprintln(m)", True), "at": ("own m Map[int, str] = Map.new()\ndefer m.free_values()\n*m.at(1) = @\nprintln(m)", True), "key": ("own m Map[str, int] = Map.new()\nm.set(@, 1)\nprintln(m)\nfor k, _ in m { free(k) }", True),
    "heap": ("own h Heap[str] = Heap.new()\nh.push(@)\nif let s = h.pop() { println(s); free(s) }", True), "slot": ('var xs = [""]\nxs[0] = @\nprintln(xs[0])\nfree(xs[0])', True), "field": ('var r = Rec { s: "" }\nr.s = @\nprintln(r.s)\nfree(r.s)', True),
    "keeps": ("own xs List[str] = List.new()\ndefer free_all(xs[..])\nkeep(&xs, @)\nprintln(xs[0])", True), "same": ("let s = same(@)\nprintln(s)\nfree(s)", True), "wraps": ("let r = wrap(@)\nprintln(r.s)\nfree(r.s)", True), "returned": ("own x = made(name, n)\nprintln(x)\n}\nfn made(name str, n int) -> str {\nreturn @", True),
    "arrow": ("own x = made(name, n)\nprintln(x)\n}\nfn made(name str, n int) -> str => @\nfn other() {", True), "if": ("let x = if n > 0 { @ } else { concat(1) }\nprintln(x)\nfree(x)", True), "else": ("let x = none_of(n) else @\nprintln(x)\nfree(x)\n}\nfn none_of(n int) -> ?str => none\nfn other() {", True),
    "arm": ("let x = match n { 9 => concat(1), _ => @ }\nprintln(x)\nfree(x)", True), "own arm": ("own x = match n { 9 => concat(1), _ => @ }\nprintln(x)", False), "size": ("println(size(@))", False), "copied": ("own x = copied(@)\nprintln(x)", False),
    "list": ("var xs List[str] = [@]\ndefer xs.free()\ndefer free_all(xs[..])\nprintln(xs[0])", True), "list own": ("own xs List[str] = [@]\ndefer free_all(xs[..])\nprintln(xs[0])", True), "list kept": ("var all List[List[str]] = List.new()\nvar xs List[str] = [@]\nall.push(xs)\nprintln(all[0][0])\nfree(all[0][0])\nall[0].free()\nall.free()", True),
    "list field": ("let b = Bag { xs: [@] }\nprintln(b.xs[0])\nrelease(b)", True), "list argument": ("let b = bag([@])\nprintln(b.xs[0])\nrelease(b)", True), "list returned": ("own xs = made(name, n)\ndefer free_all(xs[..])\nprintln(xs[0])\n}\nfn made(name str, n int) -> List[str] {\nreturn [@]", True),
    "list let returned": ("own xs = made(name, n)\ndefer free_all(xs[..])\nprintln(xs[0])\n}\nfn made(name str, n int) -> List[str] {\nvar xs List[str] = [@]\nreturn xs", True), "list items": ("let s = @\nvar xs List[str] = [s, s]\nprintln(xs[0])\nxs.free()\nfree(s)", True),
    "print": ("println(@)", False), "len": ("println(len(@))", False), "concat": ('own x = concat(@, "!")\nprintln(x)', False), "equal": ('println(@ == "x")', False), "index": ("println(@[0])", False), "slice": ("println(@[0..1])", False), "condition": ("if len(@) > 0 { println(n) }", False),
    "each": ("for c in @ { println(c) }", False), "join": ('var xs = [@, "b"]\nown x = join(xs[..], ",")\nprintln(x)\nfree(xs[0])', True), "separator": ('var xs = ["a", "b"]\nown x = join(xs[..], @)\nprintln(x)', False), "builder": ("own b = Builder.new()\nb.add(@)\nprintln(b.view())", False),
    "json": ("own doc = json_parse(@)\nprintln(doc.line)", False), "exists": ("println(io_exists(@))", False), "data": ("println(data(@) == data(name))", False), "view": ("println(view(data(@), 1))", False),
    **{call: (f"println(@.{call})", False) for call in ('contains("a")', 'starts_with("a")', 'ends_with("a")', 'find("a")', 'count("a")', "char_count()", "utf8_error()", "to_int()", "to_float()", "trim()")},
    **{f"of {call}": (f"println(name.{call}(@))", False) for call in ("contains", "starts_with", "ends_with", "find", "count")},
    **{call: (f"for part in @.{call} {{ println(part) }}", False) for call in ('split(",")', "words()", "lines()", 'fields(",")')},
    **{call: (f"own x = @.{call}\nprintln(x)", False) for call in ("to_lower()", "to_upper()", 'replace("a", "b")')},
    "read file": ('own x = io_read(@) else ""\nprintln(x)', False), "env": ("println(io_env(@) == none)", False), "folder": ("println(io_list(@) == none)", False), "file lines": ("println(io_lines(@) == none)", False), "remove": ("println(io_remove(@))", False),
    "write": ("println(io_write(\"/no/file\", @))", False), "writer": ("own w = JsonWriter.new()\nw.add(@)\nprintln(w.view())", False), "writer key": ("own w = JsonWriter.new()\nw.object()\nw.key(@).add(1)\nw.end()\nprintln(w.view())", False), "date": ("println(@.to_date() == none)", False),
    "count of": ("println(count([name, name], @))", False), "items": ('println(count([@, "b"], "b"))', False), "fill": ('var xs = [""]\nfill(xs[..], @)\nprintln(xs[0])\nfree(xs[0])', True), "clone": ("own xs = clone([@])\nprintln(xs[0])\nfree(xs[0])", True),
    "replace old": ('own x = name.replace(@, "b")\nprintln(x)', False), "replace new": ('own x = name.replace("b", @)\nprintln(x)', False),
}
# Wrong values, and the right ones for a message without a line to write. LINES are what a person writes before those.
INNER_VALUES = [
    'concat(name, n).toUpperCase()', 'concat(name, n).toLowerCase()', 'concat(name, n)[1..].toUpperCase()', 'concat(name, n).replace("o", "0").toUpperCase()', 'name.replace("o", "0").toUpperCase()', 'name.replace("o", "0").toLowerCase()',
    '[concat(name, n), name].join(",")', 'name.to_upper().toLowerCase()', 'copied(name).toUpperCase()', 'same(name).toUpperCase()', '(concat(name, n) + name)', '(name + concat(n))', '(name + n)', 'concat(name, n).clone()', 'name.toUpperCase()',
    # These are right themselves. What stands around them can be wrong.
    'concat(name, n)', 'name.to_upper()', 'name.replace("o", "0")', 'join([name, name], "-")', "copied(name)",
]


def inner_failures(compiler, folder, step=1, workers=4):
    """Programs in which a call that makes new memory stands in each form of the language and that free it twice, read it
    after its free, leak it or do not compile after every message is followed, and how many of each outcome there were."""
    jobs = list(itertools.islice(enumerate(itertools.product(INNER_FORMS, INNER_VALUES)), 0, None, step))

    def follow(numbered):
        number, (form, value) = numbered
        source = pathlib.Path(folder) / f"inner{number}.pylos"
        body, kept = INNER_FORMS[form]
        new = "\n".join([INNER_START + "fn work(name str, n int) {", body.replace("@", value), "}", 'work("bob", 1)', 'work("eve", 2)', ""])

        def run(text, *arguments):
            source.write_text(text)
            return subprocess.run([compiler, *arguments, str(source)], capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=600)

        said = ""
        two = False
        for _ in range(4):
            messages = json.loads(run(new, "check", "--json").stdout)["diagnostics"]
            if not messages:
                break
            found = dict(messages[0])
            message = found["message"]
            said += message + "\n"
            if WITHOUT_CODE in message or "Give " in message:
                return "no line", None
            if choice := CHOICE.search(message):
                word = "own" if not kept or form == "list own" and "expected List" in message else choice[1]
                found["message"] = re.sub(r"\b([Ww]rite (?:own \w+ = .*? and )?)(?=\w+(?: \w+\[.*?\])? = )", rf"\1{word} ", message[:choice.start()], count=1)
            two = two or " and own " in found["message"] or " and return " in found["message"] or bool(re.search(r"own made\w* = ", found["message"]))
            if ended := re.search(r"Write (.* and )?return (.*), which the caller has to free$", message):
                lines = new.split("\n")
                lines[found["line"] - 1] = "\n".join(part for part in ((ended[1] or "").removesuffix(" and "), "return " + ended[2]) if part)
                followed = "\n".join(lines)
            elif re.search(r"\b[Ww]rite (own|let|var) ", found["message"]):
                line, at = new.split("\n")[found["line"] - 1], found["column"] - 1
                if line[at] == "[" and "expected List" in message:
                    # The whole literal, which can have what an earlier message named.
                    depth = list(itertools.accumulate((mark in "[(") - (mark in "])") for mark in line[at:]))
                    literal = line[at:at + depth.index(0) + 1]
                else:
                    literal = value
                followed = taken(new, {key: item for key, item in found.items() if key not in ("fix", "suggest")}, literal)
            elif repair := found.get("fix") or found.get("suggest"):
                followed = repaired(new, repair["edits"])
            else:
                return "other message", None
            if not followed:
                return "wrong", f"{form}: {value}\n{said}\n{new}\nnot read"
            new = followed
        got = run(new, "run", "--leaks")
        if got.returncode or got.stderr:
            if not said:
                # The program itself is one that names nothing for what it makes.
                return "leaks as written", None
            return "wrong", f"{form}: {value}\n{said}\n{new}\n{got.stderr[:600]}"
        return ("right as written" if not said else "two lines" if two else "one line"), None

    with concurrent.futures.ThreadPoolExecutor(workers) as pool:
        results = list(pool.map(follow, jobs))
    return [more for _, more in results if more], collections.Counter(outcome for outcome, _ in results)


# A call whose arguments are evaluated in order, as EARLIER and then a value that is wrong there. Each wrong value has the
# function that takes it and what is right in its place, which evaluates the same at the same time.
ORDER_START = """const LIMIT = 5
const SOME = [7, 8]
enum Item { A, B }
struct P { n int }
fn P.name(p *P) -> int { p.n += 10; return p.n }
fn P.before(a P, b P) -> bool { println("before"); return a.n < b.n }
fn bump(n *int) -> int { *n += 10; return *n }
fn look(n int) -> int { println("look ", n); return n }
fn mk(n *int) -> []int { *n += 10; let v = alloc(int, 1); v[0] = *n; return v }
fn mks(n *int) -> []str { *n += 10; let v = alloc(str, 2); v[0] = "m"; v[1] = "n"; return v }
fn add(xs *List[str]) -> str { xs.push("added"); return "x" }
fn text_of[T](a T, s str) -> int { println(a, " ", s); return 1 }
fn list_of[T](a T, v List[int]) -> int { println(a, " ", v); return 1 }
fn items_of[T](a T, v []int) -> int { println(a, " ", v); return 1 }
fn sorted(v []int) -> []int { sort(v); return v }
fn turned(v []int) -> []int { reverse(v); return v }
fn same(v []int) -> []int => v
"""
ORDER_EARLIER = {"1": False, "2.5": False, '"text"': False, "LIMIT": False, "Item.B": False, "true": False, "-2 * 3": False, "count": True, "p.n": True, "xs[0]": True, "name": True, "len(words)": True, "count + 1": True, "words": True, "look(9)": True, "bump(&count)": True,
                 # What the library only reads, and values with braces.
                 "len(name)": True, "name.find(\"b\") else 7": True, "min(count, 3)": True, "count.abs()": True, "b.view()": True, "P { n: count }": True, "if count > 5 { 1 } else { 2 }": True, "match count { 1 => 4, _ => 5 }": True, "(yes and count > 5)": True, "min(p, P { n: 1 }).n": True}
ORDER_VALUES = {
    "bump(&count)": ("text_of", "concat(bump(&count))"), "p.name()": ("text_of", "concat(p.name())"), "count": ("text_of", "concat(count)"), "add(&words).toUpperCase()": ("text_of", "add(&words).to_upper()"),
    "name.toUpperCase()": ("text_of", "name.to_upper()"), "words[len(words) - 1].toUpperCase()": ("text_of", "words[len(words) - 1].to_upper()"), "(name + bump(&count))": ("text_of", "concat(name, bump(&count))"), "b.take().toUpperCase()": ("text_of", "b.take().to_upper()"),
    "mks(&count).join(\",\")": ("text_of", "join(mks(&count), \",\")"), "mk(&count)": ("list_of", "List.from(mk(&count))"), "xs.sort()": ("items_of", "sorted(xs[..])"), "xs.reverse()": ("items_of", "turned(xs[..])"), "SOME[..]": ("items_of", "same([7, 8])"),
}
ORDER_WHOLES = ["#", "let j = #\nprintln(j)", "println(#)", "total += #", "if # > 0 { println(count) }", "if yes and # > 0 { println(count) }", "if not yes { println(0) } else if # > 0 { println(count) }", "if yes { # }", "println(0); #", "let j = if yes { # } else { 0 }\nprintln(j)",
                "match k { 0 => #, _ => println(1) }", "for i in 0..# { println(i) }", "while k < 2 and # > 0 { k += 1 }", "for _ in 0..2 {\n    #\n}", "return #", "defer #"]


def order_failures(compiler, folder, step=1, workers=4):
    """Statements with a value whose repair moves something before the statement that do not compile, print something else
    or leak after the messages are followed, and how many outcomes there were for each wording."""
    jobs = list(itertools.islice(enumerate(itertools.product(ORDER_WHOLES, ORDER_EARLIER, ORDER_VALUES)), 0, None, step))
    state = """fn work(yes bool) -> int {
var name = "bob"
var count = 1
var total = 0
var k = 0
var p = P { n: 1 }
var xs = [3, 1, 2]
own words = List.from(["a", "b"])
own b = Builder.new()
b.add("built")
defer println(count, " ", p.n, " ", xs, " ", words, " ", total)
"""

    def follow(numbered):
        number, (whole, earlier, value) = numbered
        source = pathlib.Path(folder) / f"order{number}.pylos"
        taker, right = ORDER_VALUES[value]
        end = "\n}\nprintln(work(true))\n" if whole == "return #" else "\nreturn 1\n}\nprintln(work(true))\n"

        def program(given):
            return ORDER_START + state + whole.replace("#", f"{taker}({earlier}, {given})") + end

        def run(text, *arguments):
            source.write_text(text)
            return subprocess.run([compiler, *arguments, str(source)], capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=600)

        want = run(program(right), "run")
        if want.returncode:
            return "not accepted", None
        new, said, at, kinds = program(value), "", value, []
        for _ in range(4):
            messages = json.loads(run(new, "check", "--json").stdout)["diagnostics"]
            if not messages:
                break
            found = messages[0]
            message = found["message"]
            said += message + "\n"
            if choice := CHOICE.search(message):
                message = re.sub(r"\b([Ww]rite )(?=\w+ = )", r"\1own ", message[:choice.start()], count=1)
            place = re.search(BEFORE, message)
            if repair := kinds and (found.get("fix") or found.get("suggest")):
                # What was named needs a [..] here.
                new, at = repaired(new, repair["edits"]), repair["edits"][-1]["text"]
                continue
            kind = "give" if "Give " in message else "sort" if "changes the items" in message else "const" if "is a const" in message else "write"
            kinds.append(kind)
            if not place:
                return f"{kinds[0]}: no place", None
            line, use = None, None
            if kind == "give":
                at, line, use = value.removesuffix('.join(",")'), "own given = " + re.search(r"Give (.*) a variable", message)[1], "given"
            elif kind == "sort":
                line, use = re.search(r"Write (.*)" + BEFORE, message)[1], re.search(r"and use (.*) here$", message)[1]
            elif kind == "const":
                line, use = re.search(r"Write (.*)" + BEFORE + r", and (?:slice )?(.*) here$", message).groups()
                use += "[..]" * ("slice" in message)
            else:
                line, use = re.search(r"[Ww]rite (.*?)" + BEFORE + r", and (\w+) here", message).groups()
            # The same place for every wording, with a name that the program does not have.
            followed = taken(new, {"message": f"Write own zz = 1{place[0]}, and zz here", "line": found["line"], "column": new.split("\n")[found["line"] - 1].index(f", {at}") + 3}, at)
            new = re.sub(r"\bzz\b", lambda _: use, followed.replace("own zz = 1", re.sub(r" and (?=(?:own|let|var) )", "; ", line)))
            at = use
        if not said:
            return "right as written", None
        got = run(new, "run", "--leaks")
        if got.returncode or got.stderr or got.stdout != want.stdout:
            return "wrong", f"{said}\n{new}\n{got.stdout}{got.stderr[:600]}\nwanted {want.stdout}"
        return f"{kinds[0]}: followed", None

    with concurrent.futures.ThreadPoolExecutor(workers) as pool:
        results = list(pool.map(follow, jobs))
    return [more for _, more in results if more], collections.Counter(outcome for outcome, _ in results)


def header_jobs(names=LISTED):
    """Headers from their tokens, as (header, whether it has the name of a method of the library as a name)."""
    gaps = ("", " ", "\t", "\n", "  // c\n", " /* c */ ", "/* a /* b */ c */", "\n\n")
    for name in names:
        for owner in ("List", "Map", "Builder", "Heap"):
            for between in (".", "::", "->", "..", ",", ":", "[T].", "[int].", "<T>.", "(T).", "{T}.", " ", ". ", " ."):
                for after in ("(", "[T](", "<T>(", " (", ":(", "!(", " "):
                    yield f"fn {owner}{between}{name}{after}x {owner}, b Box) {{}}", True
            for at in range(5):
                for gap in gaps:
                    parts = ["fn", owner, ".", name, "[T]", "(x int) {}"]
                    parts[at] += gap if at or gap else " "
                    if at:
                        parts[0] += " "
                    yield "".join(parts), True
            yield f"fn {owner.lower()}.{name}(x int) {{}}", True
            yield f"fn {owner}.{name}(x int) => 1", True
            yield f"fn (x {owner}) {name}(b Box) {{}}", True
            for other in {name.upper(), name.capitalize()} - {name}:
                yield f"fn {owner}.{other}(x int) {{}}", False
            yield f'fn {owner}.other(x int) {{ println("fn {owner}.{name}(") }}', False
            yield f"fn {owner}.other(x int) {{}} // fn {owner}.{name}(", False
            yield f"/* fn {owner}.{name}(x int) {{}} */", False
            yield f"fn {owner}.other(x int) {{ x.{name}() }}", False
        # A bracket before the name, and the headers of other languages.
        for receiver in ("(m {})", "(s Map[struct{}])", "(f () => int)", "(f fn(int) => {})", "(a [{int}])"):
            yield f"fn {receiver} {name}(b Box) {{}}", True
        for start in ("int List.", "List<int> List.", "List[int] List.", "int* List.", "static int ", "public static void List::", "proc List.", "sub List.", "fnc List.", "Fn List.", "override List.", "pub fn List.", "async def ", "int\nList.",
                      "func (xs List[int]) ", "func (xs *List) ", "function List.", "function List:", "function ", "fun List.", "fun <T> List<T>.", "fun `", "def List.", "def ", "void ", "void List.", "method ", "method List.", "/* c */ int /* c */ List."):
            yield f"{start}{name}{'`' * ('`' in start)}(List[int] xs, Box b) {{}}", True
        yield f"struct Other {{\n    int {name}(b Box) {{}}\n}}", True
        for word in ("method", "def", "void", "func", "fun", "function"):
            yield f"fn other({word} int) {{ var x List[int] = List.new(); x.{name}({word}) }}", False
            yield f"fn other() {{\n    var {word} = 1\n    {word} = 2\n    x.{name}({word})\n    x.{name}(1 +\n        {word})\n}}", False
            yield f"struct Other {{\n    {word} int\n    {name} int\n}}", False
        yield f"enum Other {{\n    One\n    {name}(b Box)\n}}", False
        yield f"fn other(a int, b int) -> int {{\n    return 1 +\n        a * b.{name}(1)\n}}", False
        yield f"fn {name}(x int) {{}}", True
        yield f"fn other({name} int) {{}}", True


def header_failures(compiler, folder, step=1, workers=4):
    """Headers for which a message names one word although they have the name of the method that is called, or none
    although they do not, and how many of each there were."""
    fills = {"List": "List[int]", "Map": "Map[str, int]", "Builder": "Builder", "Heap": "Heap[int]"}

    def ask(numbered):
        number, (header, named) = numbered
        source = pathlib.Path(folder) / f"header{number}.pylos"
        name = next(name for name in sorted(LISTED, key=len, reverse=True) if re.search(rf"\b{name}\b", header, re.I))
        owner = next((owner for owner in fills if re.search(rf"\b{owner}\b", header, re.I)), "List")
        for whole in (f"struct Box {{ n int }}\nfn main() {{\n    var xs {fills[owner]}\n    xs.{name}(b)\n}}\n{header}\n", f"struct Box {{ n int }}\n{header}\nfn main() {{\n    var xs {fills[owner]}\n    xs.{name}(b)\n}}\n"):
            source.write_text(whole)
            result = subprocess.run([compiler, "check", "--json", str(source)], capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=600)
            found = [item for item in json.loads(result.stdout)["diagnostics"] if item["message"].startswith("a variable needs")]
            if not found:
                return "left out", None
            if bool(CHOICE.search(found[0]["message"])) != named:
                return "wrong", whole + found[0]["message"]
        return ("choice" if named else "one word"), None

    with concurrent.futures.ThreadPoolExecutor(workers) as pool:
        results = list(pool.map(ask, itertools.islice(enumerate(header_jobs()), 0, None, step)))
    return [more for _, more in results if more], collections.Counter(outcome for outcome, _ in results)


# Programs of several files, as the files that each one imports. The message is about helper or main, and the method of the
# program stands in the last part of the name.
FILES = {
    "main": {"main": ["helper"], "helper": []}, "earlier": {"main": ["other", "helper"], "helper": [], "other": []}, "later": {"main": ["helper", "other"], "helper": [], "other": []},
    "below": {"main": ["helper"], "helper": ["other"], "other": []}, "both ways": {"main": ["helper"], "helper": ["main"]}, "deep": {"main": ["helper", "next"], "next": ["lib/other"], "helper": [], "lib/other": ["../helper"]},
}


def file_failures(compiler, folder, step=1, workers=4):
    """Programs of several files with a method of the program in any of them for which a message names one word, and how
    many messages name the choice or one word, with and without such a method."""
    forms = {"whole": "fn {0}.{1}(x {2}, b int) {{}}", "broken": "fn {0}.{1}[T](x {2}, b int {{}}", "none": "fn {0}.other(x {2}, b int) {{}}"}
    jobs = [(layout, about, place, form, name) for layout, files in FILES.items() for about in ("helper", "main") for place in files for form in forms for name in LISTED if place != about]
    texts = ("find", "contains", "starts_with", "ends_with", "count", "replace")

    def ask(numbered):
        number, (layout, about, place, form, name) = numbered
        root = pathlib.Path(folder) / f"files{number}"
        for file, imports in FILES[layout].items():
            code = "".join(f'import "{item}"\n' for item in imports)
            code += f"struct Box{file[-1] if file != about else ''} {{ n int }}\n"
            if file == place:
                code += forms[form].format("str" if name in texts else "List", name, "str" if name in texts else "List[int]") + "\n"
            if file == about:
                code += "fn work() {\n" + (f'    let x = "a".toUpperCase()\n    println(x.{name}("a"))\n' if name in texts else f"    var xs List[int]\n    xs.{name}(1)\n") + "}\n"
            if file == "main":
                code += "fn main() {}\n"
            path = root / f"{file}.pylos"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(code)
        result = subprocess.run([compiler, "check", "--json", str(root / "main.pylos")], capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=600)
        found = [item["message"] for item in json.loads(result.stdout)["diagnostics"] if item["message"].startswith("a variable needs") or "toUpperCase" in item["message"]]
        if not found:
            return "left out", None
        one = not CHOICE.search(found[0]) and WITHOUT_CODE not in found[0]
        if one and form != "none":
            return "wrong", f"{layout}, {about}, {form} in {place}: {name}\n{result.stdout[:900]}"
        return ("one word" if one else "choice") + (" without a method" if form == "none" else ""), None

    with concurrent.futures.ThreadPoolExecutor(workers) as pool:
        results = list(pool.map(ask, itertools.islice(enumerate(jobs), 0, None, step)))
    return [more for _, more in results if more], collections.Counter(outcome for outcome, _ in results)


# Statements with several targets and one value for each. Each place is a pair of the text here and in Python, and the
# places of one group have one type.
SEVERAL_START = """struct P { x int, y int }
fn said(n int) -> int {
    println("said ", n)
    return n + 1
}
fn bump(n *int) -> int {
    *n += 10
    return *n
}
fn two(a int, b int) -> int => a * 2 + b
"""
SEVERAL_STATE = "var a = 1\nvar b = 2\nvar c = 3\nvar d = 4\nvar i = 0\nvar j = 2\nvar xs = [5, 6, 7, 8]\nvar p = P { x: 9, y: 10 }\nvar u = 1 as byte\nvar v = 200 as byte\nvar s = \"s\"\nvar t = \"t\"\nvar f = 0.5\nvar g = 2.0\n"
SEVERAL_SHOWN = 'println(a, " ", b, " ", c, " ", d, " ", i, " ", j, " ", xs[0], " ", xs[1], " ", xs[2], " ", xs[3], " ", p.x, " ", p.y, " ", u as int, " ", v as int, " ", s, " ", t, " ", f, " ", g)'
SEVERAL_GROUPS = (
    (("a", "b", "c", "d"), ("{0} % 7 + 1", "{0} + {1}", "{1} - {0}", "({1})", "3", "-{0}", "said({0})", "bump(&{0})", "two({0}, {1})", "{0} * 2 + {1}", "1 + 2", "xs[{0} % 4]", "[{0}, 4][0]")),
    (("xs[i]", "xs[j]", "xs[0]", "xs[i + 1]"), ("{0} + {1}", "said({1})", "4", "two({0}, i)", "bump(&i) - 10")),
    (("p.x", "p.y", "a", "xs[j]"), ("{0} + {1}", "said({1})", "4", "two({0}, {1})", "bump(&p.y)")),
    (("i", "j", "xs[i]", "a"), ("({0} + {1}) % 4", "1", "2")),
    (("u", "v"), ("{0} ^ {1}", "1", "({1})", "{0} & 3")),
    (("s", "t"), ('"n"', "{1}", "({0})")),
    (("f", "g"), ("{0} * 2.0", "0.25", "{0} + {1}")),
)


def several_failures(compiler, folder, step=1, workers=4):
    """Statements with two to four targets, or names, whose message does something else than Python does when it is
    followed, and how many messages have code or only words."""
    jobs = []
    for group, (places, forms) in enumerate(SEVERAL_GROUPS):
        for count in range(2, len(places) + 1):
            for targets in itertools.permutations(places, count):
                choices = [[*targets, *(form.format(x, y) for form in forms for x, y in ((targets[at], targets[at - 1]),))] for at in range(count)]
                every = list(itertools.product(*choices))
                # A prime step takes every mix of forms in turn.
                every = every if count == 2 else every[len(jobs) % 97::97 if count == 3 else 1009]
                jobs += [(targets, values) for values in every]
    jobs += [((name, "a"), values) for name in ("a", "first") for values in (("a", "b"),)]
    # In a loop, in a line with other statements, after names that a message would give and as a declaration.
    wholes = ("for _ in 0..3 {\n    #\n}", "if a > 0 { #; d += 1 }", "let first = 1\nlet old = 2\nif first < old {\n    #\n}", "#\n#", "let #", "own_var #", "colon #")

    def follow(numbered):
        number, (targets, values) = numbered
        whole = wholes[number % len(wholes)]
        source = pathlib.Path(folder) / f"several{number}.pylos"
        names = ["q", "r", "m", "n"][:len(targets)]
        declared = whole in wholes[4:]
        sign, word = (" := ", "") if whole == "colon #" else (" = ", "let " if whole == "let #" else "var ") if declared else (" = ", "")
        line = word + ", ".join(names if declared else targets) + sign + ", ".join(values)
        statement = "#" if declared else whole
        end = "\n" + SEVERAL_SHOWN + "\n" + "".join(f"println({name})\n" for name in names if declared)
        new = SEVERAL_START + SEVERAL_STATE + statement.replace("#", line) + end
        # What Python does.
        shown, scope = [], {"a": 1, "b": 2, "c": 3, "d": 4, "i": 0, "j": 2, "xs": [5, 6, 7, 8], "p": type("P", (), {"x": 9, "y": 10})(), "u": 1, "v": 200, "s": "s", "t": "t", "f": 0.5, "g": 2.0}

        def said(n):
            shown.append(f"said {n}")
            return n + 1

        def bump(name):
            exec(f"{name} += 10", scope)
            return eval(name, scope)

        scope |= {"said": said, "bump": bump, "two": lambda a, b: a * 2 + b}
        given = re.sub(r"&([\w.\[\]+ ]+)\)", r'"\1")', ", ".join(names if declared else targets) + " = " + ", ".join(values))
        try:
            for _ in range(3 if whole.startswith("for") else 2 if whole == "#\n#" else 1):
                exec(given, scope)
            scope["d"] += whole.startswith("if a")
        except IndexError:
            return "left out", None
        if any(type(scope[name]) is int and not 0 <= scope[name] < 256 for name in "uv") or min(scope["i"], scope["j"]) < 0:
            return "left out", None
        # A remainder and a negative number differ between the two.
        if "%" in line and "-" in line:
            return "left out", None

        def run(*arguments):
            source.write_text(new)
            return subprocess.run([compiler, *arguments, str(source)], capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=600)

        messages = [item["message"] for item in json.loads(run("check", "--json").stdout)["diagnostics"]]
        for message in messages[:new.count(line)]:
            if not (found := re.search(r"rite ((?:let|var|own)? ?\S.*)", message)):
                return "words" if "statement of its own" in message or "declaration of its own" in message else "other", None if "own" in message else f"{line}\n{message}"
            code = re.sub(r" and ([\w.\[\] +]+ = old\d*)$", r", then \1", found[1])
            new = new.replace(line, code.replace(", then ", "; " if "if a" in whole else "\n"), 1)
        got = run("run")
        shown.append(" ".join(str(scope[name]) for name in "abcdij") + " " + " ".join(map(str, scope["xs"])) + f" {scope['p'].x} {scope['p'].y} " + " ".join(str(scope[name]) for name in "uvst") + " " + " ".join(f"{scope[name]:g}" for name in "fg"))
        shown.extend(str(scope[name]) for name in names if declared)
        have = [re.sub(r"\.0\b", "", text) for text in got.stdout.splitlines()]
        if got.returncode or have != [re.sub(r"\.0\b", "", text) for text in shown]:
            return "wrong", f"{line}\n{messages}\n{new}\n{got.stdout}{got.stderr[:600]}\nwanted {shown}"
        return "followed", None

    with concurrent.futures.ThreadPoolExecutor(workers) as pool:
        results = list(pool.map(follow, itertools.islice(enumerate(jobs), 0, None, step)))
    return [more for _, more in results if more], collections.Counter(outcome for outcome, _ in results)


# What another language writes as a value: the text, the statements that give a variable v the same, and those of a function
# that gives it.
CHOICE_VALUES = {
    "if bump(&count) > 5 { let y = 2; y } else { 3 }": ("if bump(&count) > 5 { let y = 2; v = y } else { v = 3 }", "if bump(count) > 5 { let y = 2; return y } else { return 3 }"),
    "if *n > 5 { 1 } else if bump(&count) > 5 { let y = 2; y } else { 3 }": ("if *n > 5 { v = 1 } else if bump(&count) > 5 { let y = 2; v = y } else { v = 3 }", "if *n > 5 { return 1 } else if bump(count) > 5 { let y = 2; return y } else { return 3 }"),
    "if count > 0 { if look(count) > 5 { let y = 2; y } else { 4 } } else { 3 }": ("if count > 0 { if look(count) > 5 { let y = 2; v = y } else { v = 4 } } else { v = 3 }", "if *count > 0 { if look(*count) > 5 { let y = 2; return y } else { return 4 } } else { return 3 }"),
    "if count > 0 { look(3) + if look(count) > 5 { let y = 2; y } else { 4 } } else { 3 }": ("if count > 0 { v = look(3) + 4 } else { v = 3 }", "if *count > 0 { let first = look(3); if look(*count) > 5 { return first + 2 } else { return first + 4 } } else { return 3 }"),
    "if count > 3 { let y = count; y } else { 3 }": ("if count > 3 { let y = count; v = y } else { v = 3 }", "if *count > 3 { let y = *count; return y } else { return 3 }"),
    "if let y = half { bump(&count) + y } else { 3 }": ("if let y = half { v = bump(&count) + y } else { v = 3 }", "if let y = half { return bump(count) + y } else { return 3 }"),
    "match bump(&count) { 11 => { 2 }, _ => 3 }": ("match bump(&count) { 11 => { v = 2 }, _ => { v = 3 } }", "match bump(count) { 11 => { return 2 }, _ => { return 3 } }"),
    "while count < 9 { count += 1 }": ("while count < 9 { count += 1 }; v = count", "while *count < 9 { *count += 1 }; return *count"),
}


def choice_failures(compiler, folder, step=1, workers=4):
    """Statements with an if, a match or a loop as a value whose message puts it before the statement where it then does
    something else, and how many messages name that place or a function."""
    jobs = list(itertools.islice(enumerate(itertools.product([*ORDER_WHOLES, "p.n = #", "xs[look(1)] = #", "words.push(concat(#))"], ORDER_EARLIER, ("item_of", "plus"), CHOICE_VALUES)), 0, None, step))
    state = ORDER_START + """fn item_of[T](a T, v int) -> int { println(a, " ", v); return 1 }
fn work(yes bool) -> int {
    var name = "bob"
    var count = 1
    var total = 0
    var k = 0
    let half ?int = 4
    let n = &count
    var p = P { n: 1 }
    var xs = [3, 1, 2]
    var words List[str] = List.new()
    defer println(count, " ", p.n, " ", xs, " ", len(words), " ", total)
"""

    def follow(numbered):
        number, (whole, earlier, taker, value) = numbered
        before, body = CHOICE_VALUES[value]
        source = pathlib.Path(folder) / f"choice{number}.pylos"
        end = "\n}\nprintln(work(true))\n" if whole == "return #" else "\nreturn 1\n}\nprintln(work(true))\n"

        def run(given, first="", *arguments):
            code = whole.replace("#", f"item_of({earlier}, {given})" if taker == "item_of" else f"{earlier} * 2 + {given}")
            if first:
                # Before the statement that has the value, in the same block.
                at = max(code.rfind(mark, 0, code.index(given)) + len(mark) for mark in ("; ", "{ ", "{\n    ", "\n") if mark in code[:code.index(given)]) if whole in ("if yes { # }", "println(0); #", "for _ in 0..2 {\n    #\n}") else 0
                code = code[:at] + "var v = 0; " + first + "; " + code[at:]
            source.write_text(state + code + end.replace("println(work", f"fn chosen(count *int, n *int, half ?int) -> int {{ {body} }}\nprintln(work"))
            return subprocess.run([compiler, *arguments, str(source)], capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=600)

        want = run("chosen(&count, n, half)", "", "run")
        if want.returncode:
            return "not accepted", None
        message = json.loads(run(value, "", "check", "--json").stdout)["diagnostics"][0]["message"]
        if not re.search("before the if|before it$", message):
            return "function" if "function" in message else "other", None if "function" in message else f"{whole} {earlier} {value}\n{message}"
        got = run("v", before, "run")
        if got.returncode or got.stdout != want.stdout:
            return "wrong", f"{message}\n{source.read_text()}\n{got.stdout}{got.stderr[:600]}\nwanted {want.stdout}"
        return "before", None

    with concurrent.futures.ThreadPoolExecutor(workers) as pool:
        results = list(pool.map(follow, jobs))
    return [more for _, more in results if more], collections.Counter(outcome for outcome, _ in results)


if __name__ == "__main__":
    compiler = str(pathlib.Path(sys.argv[1]).resolve())
    with tempfile.TemporaryDirectory() as folder:
        bad, seen = failures(compiler, folder)
        more, others = edited(compiler, folder)
        bad += more
        seen = seen + others
        loops, count = loop_failures(compiler, folder)
        memory, kinds, _ = memory_failures(compiler, folder)
        unwraps, unwrapped = unwrap_failures(compiler, folder)
        files, _ = owner_file_failures(compiler, folder)
        owners, owned = owner_failures(compiler, folder, step=7)
        claims, claimed = claim_failures(compiler, folder)
        places, placed = place_failures(compiler, folder)
        many, followed_many = many_place_failures(compiler, folder)
        headers, headed = header_failures(compiler, folder)
        inner, inside = inner_failures(compiler, folder)
        order, ordered = order_failures(compiler, folder)
        apart, of_files = file_failures(compiler, folder)
    for outcome, kind, expression, position, message, code in bad:
        print(f"{outcome}: {expression} as {position}: {message}\n{code}")
    for text in files + claims + places + many + headers + inner + order + apart:
        print(text)
    for outcome, about, message, code in owners:
        print(f"{outcome}: {about}: {message}\n{code}")
    for given, said, text, error in loops + memory + unwraps:
        print(f"{given}\n{said}\n{text}\n{error}")
    print(dict(seen), len(bad), "wrong,", count, "loops,", len(loops), "wrong,", dict(kinds), "about memory,", unwrapped, "with if var,", len(unwraps), "wrong,", dict(owned), "about who frees a value,", len(files + owners), "wrong,",
          dict(claimed), "with a method of the program,", len(claims), "wrong,", dict(placed), "about places,", len(places), "wrong,",
          dict(followed_many), "with several in a statement,", len(many), "wrong,", dict(headed), "about headers,", len(headers), "wrong,", dict(inside), "with new memory inside,", len(inner), "wrong,", dict(ordered), "about order,", len(order), "wrong,", dict(of_files), "in several files,", len(apart), "wrong")
    sys.exit(bool(bad or loops or memory or unwraps or files or owners or claims or places or many or headers or inner or order or apart))
