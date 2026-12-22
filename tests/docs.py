"""Check that the documentation matches the compiler, the library and the repository."""
import argparse
import html
import json
from pathlib import Path
import re
from statistics import median
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
PYLOS = ROOT / "target/bootstrap/stage2"
PAGES = [p for p in ROOT.rglob("*.md") if not {"target", "node_modules", "build"} & set(p.relative_to(ROOT).parts)]
SITE = ROOT / "site/index.html"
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
    rows = "".join(f"<tr><th>{LABELS[name]}</th><td>{a}</td><td>{b}</td><td>{ratio}×</td></tr>\n" for name, a, b, ratio, *_ in rust)
    text = re.sub(r"(<tbody>\n).*?(</tbody>)", lambda m: m[1] + rows + m[2], text, flags=re.S)
    code, output = (part.rstrip("\n") for part in front_example())
    text = re.sub(r'(<pre class="code">).*?(</pre>)', lambda m: m[1] + highlight(code) + m[2], text, flags=re.S)
    return re.sub(r'(<pre class="output">).*?(</pre>)', lambda m: m[1] + html.escape(output, quote=False) + m[2], text, flags=re.S)


def prose(text):
    return re.sub(r"```.*?```", "", text, flags=re.S)


def anchors(text):
    titles = re.findall(r"^#+ (.+)$", prose(text), re.M)
    return {re.sub(r"[^\w\- ]", "", t.lower()).strip().replace(" ", "-") for t in titles}


class Docs(unittest.TestCase):
    def run_listing(self, code):
        with tempfile.TemporaryDirectory() as tmp:
            file = Path(tmp) / "main.pylos"
            file.write_text(code)
            subprocess.run([PYLOS, "fmt", "--check", file], check=True)
            return subprocess.run([PYLOS, file], check=True, capture_output=True, text=True).stdout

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

    def test_generated_parts_are_current(self):
        for page in MEASURED:
            self.assertEqual(page.read_text(), rendered(page), "run python3 tests/docs.py --write")

    def test_the_version_is_the_same_everywhere(self):
        version = subprocess.run([PYLOS, "--version"], check=True, capture_output=True, text=True).stdout.split()[1]
        self.assertIn(f"reference for version {version}.", (ROOT / "docs/language.md").read_text())
        self.assertEqual(json.loads((ROOT / "editors/vscode/package.json").read_text())["version"], version)

    def test_every_command_is_listed(self):
        text = subprocess.run([PYLOS, "--help"], check=True, capture_output=True, text=True).stdout
        commands = set(re.findall(r"^  pylos ([a-z][a-z-]*)", text, re.M))
        self.assertGreaterEqual(len(commands), 6)
        readme = (ROOT / "README.md").read_text()
        for name in commands:
            self.assertIn(f"`pylos {name}", readme)

    def test_every_library_name_is_documented(self):
        guide = (ROOT / "docs/guide.md").read_text()
        reference = (ROOT / "docs/language.md").read_text()
        source = (ROOT / "compiler/calls.pylos").read_text()
        builtins = re.findall(r'"(\w+)"', re.search(r"const intrinsics = \[(.*?)\]", source, re.S)[1])
        self.assertGreater(len(builtins), 20)
        for name in builtins:
            self.assertRegex(guide, rf"\b{name}\b")
            self.assertRegex(reference, rf"\b{name}\b")
        for file in (ROOT / "std").glob("*.pylos"):
            self.assertIn(f"`std/{file.stem}`", guide)
            for name in re.findall(r"^(?:extern )?fn (\w+\.\w+|(?<!extern fn )\w+)", file.read_text(), re.M):
                with self.subTest(module=file.stem, name=name):
                    owner, _, method = name.rpartition(".")
                    pattern = rf"\.{method}\(" if owner and owner != "byte" else rf"\b{method}\b"
                    self.assertTrue(re.search(pattern, guide) or name in INTERNAL,
                                    "document it in docs/guide.md or list it as internal")

    def test_editor_knows_every_builtin(self):
        grammar = (ROOT / "editors/vscode/syntaxes/pylos.tmLanguage.json").read_text()
        words = set(re.findall(r"\w+", grammar))
        source = (ROOT / "compiler/calls.pylos").read_text()
        self.assertLessEqual(set(re.findall(r'"(\w+)"', re.search(r"const intrinsics = \[(.*?)\]", source, re.S)[1])), words)
        source = (ROOT / "compiler/parse.pylos").read_text()
        keywords = re.search(r"fn parse_keyword.*?\n\n", source, re.S)[0]
        self.assertLessEqual(set(re.findall(r'"(\w+)"', keywords)), words)


INTERNAL = {
    "float.fabs", "byte.memset", "Date.time", "Date.floor",
    "io_name", "io_open", "Map.slot", "Map.grow", "sort_start", "sort_middle", "sort_least",
    "SortSpan.skip", "SortSpan.quick", "SortSpan.pivot", "SortSpan.partition", "SortSpan.partition_equal",
    "SortSpan.insert", "SortSpan.merge",
}

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write", action="store_true", help="update generated parts instead of checking")
    if parser.parse_args().write:
        for page in MEASURED:
            page.write_text(rendered(page))
    else:
        unittest.main(argv=["docs"])
