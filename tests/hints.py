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
WITHOUT_CODE = "in new memory, which something has to free after the last use"


def fill(text, kind, expression, number, own="let"):
    text_kind = kind == "str"
    for word, meaning in (("DO", "use" if text_kind else "usel"), ("EAT", "eat" if text_kind else "eatl"), ("ID", "id" if text_kind else "idl"),
                          ("KEEP", "keep" if text_kind else "hold"), ("ADD", "add" if text_kind else "addl"), ("ZERO", '"z"' if text_kind else "List.new()"),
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
            *before, text = re.split(r" and (?=(?:own|let|var|return) )", text)
            forms.append((owner, before, text))
    return forms


def followed(position, kind, own, number, before, text):
    """The case with the advice in place of the expression, or None if the two do not fit."""
    declarations, body = POSITIONS[position]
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

    def leaks(prelude, cases):
        # What passed runs together. A program that fails is looked into by halves.
        source = folder / f"run{cases[0][0]}_{len(cases)}.pylos"
        source.write_text(program(prelude, [code for _, code, _, _ in cases], [number for number, *_ in cases]))
        result = run("run", "--leaks", source)
        if result.returncode == 0 and not result.stderr:
            return []
        if len(cases) == 1:
            return [("wrong when run", cases[0][2], cases[0][3], cases[0][1] + result.stderr[:600])]
        half = len(cases) // 2
        return leaks(prelude, cases[:half]) + leaks(prelude, cases[half:])

    with concurrent.futures.ThreadPoolExecutor(workers) as pool:
        for results in pool.map(follow, enumerate(jobs, 1)):
            for index, (outcome, job, message, code) in enumerate(results):
                seen[outcome] += 1
                if outcome == "followed":
                    good[job[1][0]].append((job[0] * 10 + index, code, job, message))
                elif outcome in ("refused", "misplaced"):
                    bad.append((outcome, job, message, code))
        groups = [(prelude, cases[at:at + 40]) for prelude, cases in good.items() for at in range(0, len(cases), 40)]
        for found in pool.map(lambda group: leaks(*group), groups):
            bad += found
    return [(outcome, *job[1][1:], message, code) for outcome, job, message, code in bad], seen


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as folder:
        bad, seen = failures(str(pathlib.Path(sys.argv[1]).resolve()), folder)
    for outcome, kind, expression, position, message, code in bad:
        print(f"{outcome}: {expression} as {position}: {message}\n{code}")
    print(dict(seen), len(bad), "wrong")
    sys.exit(bool(bad))
