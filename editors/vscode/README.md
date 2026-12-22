# Pylos for VS Code

Highlighting, snippets, errors on save and **Format Document**.

[Install Pylos](../../README.md#install) first. Put the compiler on PATH or set `pylos.compilerPath` to its absolute path. Then, from the root of a checkout, link the extension into VS Code and restart it:

```sh
mkdir -p ~/.vscode/extensions
ln -s "$PWD/editors/vscode" ~/.vscode/extensions/pylos
```

Remove that link to uninstall. To work on the extension, open this folder and press F5 to run an Extension Development Host.

Open a `.pylos` file in a trusted workspace. The extension also recognizes short `.pls`, legacy `.pyl` and a Pylos shebang. If another tool uses one of those suffixes, select the desired language mode for that file.

Save a file or run **Pylos: Validate Current File** to check its import graph. Check results use the [JSON protocol](../../docs/tooling.md#the-check-protocol). **Format Document** runs `pylos fmt -` on the current buffer and discards stale edits.

If validation or formatting fails to launch, verify `pylos.compilerPath` and try `pylos --version` from the same environment. The extension invokes the compiler directly and requires no language server.
