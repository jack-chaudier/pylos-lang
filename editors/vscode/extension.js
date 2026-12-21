// Keep diagnostics and formatting consistent with the installed compiler.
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
            if (error) reject(new Error(stderr.trim() || error.message));
            else resolve(stdout);
        });
        child.stdin.on("error", () => {}); // execFile reports launch failures.
        child.stdin.end(input);
    });
}

function activate(context) {
    const diagnostics = vscode.languages.createDiagnosticCollection("pylos");
    const selector = { language: "pylos", scheme: "file" };
    let generation = 0;
    async function validate(document) {
        if (!document || !vscode.languages.match(selector, document)) return;
        const request = ++generation;
        diagnostics.clear();
        if (document.isDirty) {
            vscode.window.showInformationMessage("Save the Pylos file before checking it.");
            return;
        }
        try {
            await compile(document, ["check", document.fileName]);
        } catch (error) {
            if (request !== generation || document.isDirty) return;
            const match = /^(.+):(\d+):(\d+): error: (.*)/.exec(error.message);
            if (!match || match[1].startsWith("<std/")) {
                vscode.window.showErrorMessage(error.message);
                return;
            }
            const [, file, row, column, message] = match;
            const uri = vscode.Uri.file(path.resolve(path.dirname(document.fileName), file));
            const start = new vscode.Position(Number(row) - 1, Number(column) - 1);
            const diagnostic = new vscode.Diagnostic(new vscode.Range(start, start.translate(0, 1)),
                message, vscode.DiagnosticSeverity.Error);
            diagnostic.source = "pylos";
            diagnostics.set(uri, [diagnostic]);
        }
    }
    context.subscriptions.push(
        diagnostics,
        vscode.commands.registerCommand("pylos.validate", () => validate(vscode.window.activeTextEditor?.document)),
        vscode.workspace.onDidSaveTextDocument(validate),
        vscode.workspace.onDidChangeTextDocument(({ document }) => {
            if (document.languageId === "pylos") {
                generation++;
                diagnostics.delete(document.uri);
            }
        }),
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
