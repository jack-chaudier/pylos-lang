// Delegate checking and formatting to the same Pylos compiler used in a shell.
const vscode = require("vscode");
const { execFile } = require("node:child_process");
const path = require("node:path");

function compile(document, args, input) {
    const compiler = vscode.workspace.getConfiguration("pylos", document.uri)
        .get("compilerPath", "pylos");
    return new Promise((resolve, reject) => {
        const child = execFile(compiler, args, {
            cwd: path.dirname(document.fileName),
            timeout: 15000,
            maxBuffer: 8 * 1024 * 1024,
        }, (error, stdout, stderr) => {
            // A failing check still returns a structured report on stdout.
            if (error && !(args[0] === "check" && error.code === 1 && stdout)) {
                reject(new Error(stderr.trim() || error.message));
            } else {
                resolve(stdout);
            }
        });
        child.stdin.on("error", () => {}); // execFile reports launch failures.
        child.stdin.end(input);
    });
}

function activate(context) {
    const diagnostics = vscode.languages.createDiagnosticCollection("pylos");
    const selector = { language: "pylos", scheme: "file" };
    // An entry can report a problem inside an import. Clear that entry's
    // previous result without erasing diagnostics for unrelated scripts.
    const checks = new Map();
    function invalidate(document) {
        const key = document.uri.toString();
        for (const [owner, check] of checks) {
            const targets = check.targets ?? [];
            if (owner === key || targets.some((uri) => uri.toString() === key)) {
                checks.delete(owner);
                for (const uri of targets) diagnostics.delete(uri);
            }
        }
    }

    async function validate(document) {
        if (!document || !vscode.languages.match(selector, document)) return;
        invalidate(document);
        if (document.isDirty) {
            vscode.window.showInformationMessage("Save the Pylos file before checking it.");
            return;
        }
        const key = document.uri.toString();
        const request = {};
        checks.set(key, request);
        const current = () => checks.get(key) === request && !document.isDirty;
        try {
            const output = await compile(document, ["check", "--json", document.fileName]);
            if (!current()) return;
            const report = JSON.parse(output);
            const found = new Map();
            const { Error: failure, Warning: warning } = vscode.DiagnosticSeverity;
            const entries = [
                ...report.diagnostics.map((item) => ({ ...item, severity: failure })),
                ...(report.warnings ?? []).map((item) => ({ ...item, severity: warning })),
            ];
            for (const { file, line, column, message, severity } of entries) {
                if (!file || file.startsWith("<std/")) {
                    vscode.window.showErrorMessage(message);
                    continue;
                }
                const uri = vscode.Uri.file(path.resolve(path.dirname(document.fileName), file));
                const source = await vscode.workspace.openTextDocument(uri);
                if (!current()) return;
                if (source.isDirty) continue;
                // Pylos counts Unicode scalar values. VS Code counts UTF-16 units.
                const text = source.lineAt(line - 1).text;
                const offset = Array.from(text).slice(0, column - 1).join("").length;
                const start = new vscode.Position(line - 1, offset);
                const width = text.codePointAt(offset) > 0xffff ? 2 : 1;
                const diagnostic = new vscode.Diagnostic(new vscode.Range(start, start.translate(0, width)),
                    message, severity);
                diagnostic.source = "pylos";
                const entry = found.get(uri.toString()) ?? { uri, items: [] };
                entry.items.push(diagnostic);
                found.set(uri.toString(), entry);
            }
            request.targets = [...found.values()].map(({ uri }) => uri);
            for (const { uri, items } of found.values()) diagnostics.set(uri, items);
        } catch (error) {
            if (current()) vscode.window.showErrorMessage(error.message);
        }
    }

    context.subscriptions.push(
        diagnostics,
        vscode.commands.registerCommand("pylos.validate", () => validate(vscode.window.activeTextEditor?.document)),
        vscode.workspace.onDidSaveTextDocument(validate),
        vscode.workspace.onDidCloseTextDocument(invalidate),
        vscode.workspace.onDidChangeTextDocument(({ document }) => invalidate(document)),
        vscode.languages.registerDocumentFormattingEditProvider(selector, {
            async provideDocumentFormattingEdits(document) {
                const before = document.getText();
                const version = document.version;
                const after = await compile(document, ["fmt", "-"], before);
                if (after === before || document.version !== version) return [];
                const range = new vscode.Range(document.positionAt(0), document.positionAt(before.length));
                return [vscode.TextEdit.replace(range, after)];
            },
        }),
    );
}

module.exports = { activate };
