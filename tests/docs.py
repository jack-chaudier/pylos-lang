"""Check that the documentation matches the compiler, the library and the repository."""
import argparse
import html
import json
import os
from pathlib import Path
import re
from statistics import median
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
PYLOS = ROOT / "target/bootstrap/stage2"
# Hidden folders can hold other checkouts of this repository.
PAGES = [p for p in ROOT.rglob("*.md")
         if not any(part.startswith(".") or part in ("target", "node_modules", "build") for part in p.relative_to(ROOT).parts)]
SITE = ROOT / "site/index.html"
LOAD = ROOT / "compiler/load.pylos"
MEASURED = [ROOT / "bench/README.md", ROOT / "README.md", SITE]
LABELS = {
    "mix": "Integer mix", "sieve": "Sieve", "stride": "Sieve, stepped range", "pointer": "Sieve, raw pointer",
    "orbit": "Floating point", "words": "Count words", "sort": "Sort 2M integers", "print": "Print 3M lines",
    "wordfreq": "Word frequency", "nbody": "Five-body gravity", "matrix": "Multiply matrices", "tree": "Binary search tree",
}


def results(other):
    """Yield (name, Pylos, other, ratio, Pylos build, other build) as printed text."""
    file = {"rust": "rust-results.json", "c": "native-results.json"}[other]
    for name, case in json.loads((ROOT / "bench" / file).read_text())["cases"].items():
        run = [median(case[lang]["run_ms"]) for lang in ("pylos", other)]
        build = [median(case[lang]["build_ms"]) for lang in ("pylos", other)]
        yield name, f"{run[0]:.1f}", f"{run[1]:.1f}", f"{run[0] / run[1]:.2f}", f"{build[0]:.0f}", f"{build[1]:.0f}"


def table(other):
    title = {"rust": "Rust", "c": "C"}[other]
    rows = [f"| Program | Pylos | {title} | Pylos / {title} | Pylos build | {title} build |", "| --- | ---: | ---: | ---: | ---: | ---: |"]
    for name, *cells in results(other):
        path = "../examples/words.pylos" if name == "words" else f"{name}.pylos"
        cells[2] += "×"
        rows.append(f"| [{LABELS[name]}]({path}) | {' | '.join(cells)} |")
    return "\n".join(rows)


def front_example():
    """Return the program and output that lead the README."""
    return re.search(r"```pylos\n(.*?)```\n\n```text\n(.*?)```", (ROOT / "README.md").read_text(), re.S).groups()


def highlight(code):
    token = re.compile(r"""(?P<s>"[^"]*"|'[^']*')|\b(?:(?P<k>import|fn|let|var|while|if|else|return|for|in|as)|(?P<t>int|str|float|none)|(?P<n>\d+))\b""")
    parts, at = [], 0
    for m in token.finditer(code):
        parts += [html.escape(code[at:m.start()], quote=False), f'<span class="{m.lastgroup}">{html.escape(m[0], quote=False)}</span>']
        at = m.end()
    return "".join(parts) + html.escape(code[at:], quote=False)


def rendered(page):
    """Return a page's text with its measurements and shared example filled in."""
    text = page.read_text()
    text = re.sub(r"(<!-- table:(\w+) -->\n).*?(<!-- end -->)", lambda m: f"{m[1]}{table(m[2])}\n{m[3]}", text, flags=re.S)
    rust = list(results("rust"))
    ratios = sorted((row[3] for row in rust), key=float)
    count = {6: "Six", 7: "Seven", 8: "Eight", 9: "Nine", 10: "Ten"}[len(rust)]
    text = re.sub(r"between [\d.]+ and [\d.]+ times", f"between {ratios[0]} and {ratios[-1]} times", text)
    text = re.sub(r"\w+ small programs", f"{count} small programs", text)
    rows = "".join(f"<tr><th scope=\"row\">{LABELS[name]}</th><td>{a}</td><td>{b}</td><td>{ratio}×</td></tr>\n" for name, a, b, ratio, *_ in rust)
    text = re.sub(r"(<tbody>\n).*?(</tbody>)", lambda m: m[1] + rows + m[2], text, flags=re.S)
    code, output = (part.rstrip("\n") for part in front_example())
    text = re.sub(r'(<pre class="code">).*?(</pre>)', lambda m: m[1] + highlight(code) + m[2], text, flags=re.S)
    return re.sub(r'(<pre class="output">).*?(</pre>)', lambda m: m[1] + html.escape(output, quote=False) + m[2], text, flags=re.S)


def intrinsics():
    source = (ROOT / "compiler/calls.pylos").read_text()
    return re.findall(r'"(\w+)"', re.search(r"const intrinsics = \[(.*?)\]", source, re.S)[1])


def declarations(file):
    """Yield the name and comment of what a program sees of a standard module."""
    comment = []
    for line in file.read_text().split("\n"):
        if line.startswith("//"):
            comment.append(line[3:])
            continue
        match = re.match(r"(extern )?(?:fn|struct|enum|const) ((?:\w+\.)?(\w+))", line)
        # Names that start with _ and plain C functions stay in the module. A program can
        # call the methods of a type without a public name, as in s.split(",").to_list().
        hidden = match and (match[3][0] == "_" or (match[2][0] == "_" and "." not in match[2]))
        if match and not hidden and not (match[1] and "." not in match[2]):
            yield match[2], comment
        comment = []


def first_names():
    """Return the frozen names of the library and its present ones, in order."""
    frozen = re.search(r'const first_names = "(.*?)"', LOAD.read_text())[1].split()
    return frozen, [name for file in sorted((ROOT / "std").glob("*.pylos")) for name, _ in declarations(file)]


def pylos_doc(name):
    return subprocess.run([PYLOS, "doc", name], check=True, capture_output=True, text=True).stdout


def prose(text):
    return re.sub(r"```.*?```", "", text, flags=re.S)


def anchors(text):
    titles = re.findall(r"^#+ (.+)$", prose(text), re.M)
    return {re.sub(r"[^\w\- ]", "", t.lower()).strip().replace(" ", "-") for t in titles}


class Docs(unittest.TestCase):
    def run_listing(self, code, *args):
        with tempfile.TemporaryDirectory() as tmp:
            file = Path(tmp) / "main.pylos"
            file.write_text(code)
            subprocess.run([PYLOS, "fmt", "--check", file], check=True)
            env = {**os.environ, "PYLOS_CACHE": os.environ.get("PYLOS_CACHE", str(ROOT / "target/bootstrap/cache"))}
            if 'test "' in code:
                subprocess.run([PYLOS, "test", file], check=True, capture_output=True, env=env)
            return subprocess.run([PYLOS, file, *args], check=True, capture_output=True, text=True, env=env).stdout

    def test_links_and_anchors_resolve(self):
        for page in PAGES:
            for target in re.findall(r"\]\(([^)\s]+)\)", prose(page.read_text())):
                if re.match(r"\w+:", target):
                    continue
                path, _, anchor = target.partition("#")
                file = (page.parent / path).resolve() if path else page
                with self.subTest(page=page.name, target=target):
                    self.assertTrue(file.exists())
                    if anchor:
                        self.assertIn(anchor, anchors(file.read_text()))
        repo = "https://github.com/jack-chaudier/pylos-lang/blob/main/"
        for target in re.findall(re.escape(repo) + r"([^\"#]+)", SITE.read_text()):
            self.assertTrue((ROOT / target).exists(), target)

    def test_front_example_prints_what_it_shows(self):
        code, output = front_example()
        self.assertEqual(self.run_listing(code), output)

    def test_reference_listings_run(self):
        listings = re.findall(r"```pylos\n(.*?)```", (ROOT / "docs/language.md").read_text(), re.S)
        self.assertGreater(len(listings), 5)
        for number, code in enumerate(listings, 1):
            with self.subTest(listing=number):
                # The arguments are for the listing that computes a divisor.
                self.run_listing(code, "12", "18")

    def test_the_site_shows_the_readme_install_commands(self):
        block = re.search(r"## Install.*?```sh\n(.*?)```", (ROOT / "README.md").read_text(), re.S)[1]
        download = block.split("sudo")[0].rstrip("\n")
        self.assertIn(html.escape(download, quote=False), SITE.read_text())

    def test_generated_parts_are_current(self):
        for page in MEASURED:
            self.assertEqual(page.read_text(), rendered(page), "run python3 tests/docs.py --write")

    def test_the_version_is_the_same_everywhere(self):
        version = subprocess.run([PYLOS, "--version"], check=True, capture_output=True, text=True).stdout.split()[1]
        self.assertIn(f"reference for version {version}.", (ROOT / "docs/language.md").read_text())
        self.assertIn(f"git tag v{version} ", (ROOT / "CONTRIBUTING.md").read_text())
        self.assertEqual(json.loads((ROOT / "editors/vscode/package.json").read_text())["version"], version)
        self.assertIn(f"Version {version}.", SITE.read_text())

    def test_every_command_is_listed(self):
        text = subprocess.run([PYLOS, "--help"], check=True, capture_output=True, text=True).stdout
        commands = set(re.findall(r"^  pylos ([a-z][a-z-]*)", text, re.M))
        self.assertGreaterEqual(len(commands), 6)
        readme = (ROOT / "README.md").read_text()
        for name in commands:
            self.assertIn(f"`pylos {name}", readme)

    def test_every_builtin_is_documented(self):
        builtins = intrinsics()
        self.assertGreater(len(builtins), 15)
        for page in ("docs/guide.md", "docs/language.md"):
            text = (ROOT / page).read_text()
            # alloc and sizeof take a type, so the parser handles them. fixed and
            # pad are known only inside print, concat and Builder.add.
            for name in [*builtins, "alloc", "sizeof", "fixed", "pad"]:
                with self.subTest(page=page, name=name):
                    self.assertRegex(text, rf"(?<![\w.]){name}\(")

    def test_pylos_doc_explains_every_builtin(self):
        for name in [*intrinsics(), "alloc", "sizeof", "spawn", "fixed", "pad"]:
            with self.subTest(name=name):
                self.assertRegex(pylos_doc(name), r"\Abuilt in\n(// .+\n)+", "add it to builtin_docs in compiler/doc.pylos")

    def test_pylos_doc_explains_every_word_of_the_language(self):
        source = (ROOT / "compiler/parse.pylos").read_text()
        words = [word for name in ("parse_keyword", "scalar_name")
                 for word in re.findall(r'"(\w+)"', re.search(rf"fn {name}\b.*?\n\n", source, re.S)[0])]
        self.assertGreater(len(words), 40)
        lines = {line.lstrip("- ") for line in (ROOT / "docs/guide.md").read_text().split("\n")}
        for word in sorted({*words, "by"} - {"try", "yield"}):
            shown = pylos_doc(word)
            if re.search(r"^(built in|import .*)$", shown, re.M) or word == "arena":
                continue
            for line in shown.rstrip("\n").split("\n"):
                with self.subTest(word=word, line=line):
                    line = line.removeprefix("// ")
                    self.assertTrue(line.strip() in lines or any(line in other for other in lines),
                                    "compiler/doc.pylos quotes the guide, so change doc_language too")

    def test_the_library_is_listed_in_the_order_of_the_guide(self):
        order = re.search(r"const standard_modules = \[(.*?)\]", LOAD.read_text())[1]
        rows = re.findall(r"^\| `(std/\w+)` \|", (ROOT / "docs/guide.md").read_text(), re.M)
        self.assertEqual(re.findall(r'"(.*?)"', order), rows)

    def test_pylos_doc_explains_every_library_function(self):
        for file in (ROOT / "std").glob("*.pylos"):
            listing = pylos_doc(f"std/{file.stem}")
            self.assertEqual(re.findall(r"^(?:fn|struct|enum|const) ([\w.]+)", listing, re.M), [name for name, _ in declarations(file)])
            for name, comment in declarations(file):
                with self.subTest(module=file.stem, name=name):
                    row = re.search(rf"^(?:fn|struct|enum|const) {re.escape(name)}\b.*$", listing, re.M)
                    self.assertTrue(comment and comment[0].endswith("."),
                                    "say what it does in a comment whose first line is a sentence, or start the name with _")
                    self.assertIn(f"  // {comment[0]}", row[0])
                    # Say who owns a result that points at memory.
                    if re.search(r"\) -> .*(str|\[\]|\*|List|Map|Builder|Split|Words|Lines)", row[0]):
                        self.assertRegex(" ".join(comment), r"(?i)\b(own|borrow|free)", "say whether the result is owned or borrowed")

    def test_each_library_name_is_in_one_module(self):
        # A program uses it without an import, so it has to say which module it means.
        names = [name for file in (ROOT / "std").glob("*.pylos") for name, _ in declarations(file)]
        self.assertEqual(sorted(names), sorted(set(names)))

    def test_the_guide_lists_each_standard_module(self):
        guide = (ROOT / "docs/guide.md").read_text()
        for file in (ROOT / "std").glob("*.pylos"):
            row = re.search(rf"^\| `std/{file.stem}` \|(.*)\|$", guide, re.M)
            with self.subTest(module=file.stem):
                self.assertIsNotNone(row, "add a row under Standard modules in docs/guide.md")
            for name in {name for name, _ in declarations(file)}:
                owner, _, method = name.rpartition(".")
                pattern = rf"\.{method}\b" if owner and owner != "byte" and method != "len" else rf"\b{method}\b"
                with self.subTest(module=file.stem, name=name):
                    self.assertRegex(row[1], pattern, "document it in docs/guide.md, or start it with _")
            known = set(re.findall(r"\bfn (?:\w+\.)?(\w+)", file.read_text())) | set(intrinsics())
            for name in re.findall(r"(\w+)\(", row[1]):
                with self.subTest(module=file.stem, listed=name):
                    self.assertIn(name, known, "docs/guide.md lists a function the module does not have")

    def test_the_library_keeps_its_first_names(self):
        frozen, names = first_names()
        self.assertLessEqual(set(frozen), set(names), "programs use these, so the library keeps them")

    def test_editor_colours_type_names_and_not_arguments(self):
        grammar = json.loads((ROOT / "editors/vscode/syntaxes/pylos.tmLanguage.json").read_text())
        line = "fn f(p Point) -> ?Date { println(total, mean) }"
        found = [m[0] for rule in grammar["repository"]["types"]["patterns"] for m in re.finditer(rule["match"], line)]
        self.assertEqual(found, ["Point", "Date"])

    def test_editor_knows_every_builtin(self):
        def patterns(node):
            if isinstance(node, dict):
                for key, value in node.items():
                    if key in ("match", "begin", "end") and isinstance(value, str):
                        yield value
                    else:
                        yield from patterns(value)
            elif isinstance(node, list):
                for item in node:
                    yield from patterns(item)

        grammar = json.loads((ROOT / "editors/vscode/syntaxes/pylos.tmLanguage.json").read_text())
        # Drop \b and similar, so that a word is not glued to the escape before it.
        words = {word for pattern in patterns(grammar) for word in re.findall(r"\w+", re.sub(r"\\.", " ", pattern))}
        self.assertLessEqual({*intrinsics(), "fixed", "pad"}, words)
        source = (ROOT / "compiler/parse.pylos").read_text()
        keywords = re.search(r"fn parse_keyword.*?\n\n", source, re.S)[0]
        self.assertLessEqual(set(re.findall(r'"(\w+)"', keywords)), words)

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write", action="store_true", help="update generated parts instead of checking")
    if parser.parse_args().write:
        for page in MEASURED:
            page.write_text(rendered(page))
    else:
        unittest.main(argv=["docs"])
