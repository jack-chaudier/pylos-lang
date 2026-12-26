"""Follow the hints of the compiler to the letter, in every position.

A hint such as "Write own s = concat(n) in a line before this one, and s here" must give a
program that check --strict accepts and that frees what it makes. This puts each wrong
expression in each position, does what the message says, and checks and runs the result.
tests/cli.py runs a part of it. For all of it: python3 tests/hints.py COMPILER
"""
import collections, concurrent.futures, json, pathlib, re, subprocess, sys, tempfile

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


def advice(message):
    """What a message says to write, as (own or let, lines before, text), or None for advice without code."""
    if WITHOUT_CODE in message:
        return None
    choice = CHOICE.search(message)
    if choice:
        message = message[:choice.start()]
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
        if found := re.match(r"(.*) in a line before this one, and (\w+) here$", text):
            forms.append((owner, re.split(r" and (?=(?:own|let|var) )", found[1]), found[2]))
        else:
            *before, text = re.split(r" and (?=(?:own|let|var|return) |\w+(?: \S+)? = )", text)
            if choice and re.match(r"\w+(?: \S+)? = ", text):
                # The positions that get this message keep the value or call something that could.
                owner, text = "own", f"{choice[1]} {text}"
            forms.append((owner, before, text))
    return forms


def repaired(source, edits):
    """The text of a program with the edits of one repair made."""
    lines = source.split("\n")
    for edit in sorted(edits, key=lambda e: (-e["line"], -e["column"])):
        first, last = edit["line"] - 1, edit["end_line"] - 1
        lines[first:last + 1] = (lines[first][:edit["column"] - 1] + edit["text"] + lines[last][edit["end_column"] - 1:]).split("\n")
    return "\n".join(lines)


def followed(position, kind, own, number, before, text):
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
            forms = advice(message)
            if not forms:
                return [("without code", job, message, "")]
            for owner, before, text in forms:
                if owner != own:
                    continue
                new = number * 10 + len(results)
                code = followed(position, kind, own, new, before, text)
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
                before_this = re.search(r"\. Write (own .*?) in a line before this one, and (\w+) here$", first["message"])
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
    for outcome, kind, expression, position, message, code in bad:
        print(f"{outcome}: {expression} as {position}: {message}\n{code}")
    for given, said, text, error in loops + memory + unwraps:
        print(f"{given}\n{said}\n{text}\n{error}")
    print(dict(seen), len(bad), "wrong,", count, "loops,", len(loops), "wrong,", dict(kinds), "about memory,", unwrapped, "with if var,", len(unwraps), "wrong")
    sys.exit(bool(bad or loops or memory or unwraps))
