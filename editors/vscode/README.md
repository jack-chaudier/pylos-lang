# Pylos for VS Code

Highlighting, snippets, errors and warnings on save and **Format Document**.

[Install Pylos](https://github.com/jack-chaudier/pylos-lang/blob/main/README.md#install) first. Put the compiler on PATH or set `pylos.compilerPath` to its absolute path. Then, from the root of a checkout, link the extension into VS Code and restart it:

```sh
mkdir -p ~/.vscode/extensions
ln -s "$PWD/editors/vscode" ~/.vscode/extensions/pylos
```

Remove that link to uninstall. To work on the extension, open this folder and press F5 to run an Extension Development Host.

Open a `.pylos` file in a trusted workspace. The extension also recognizes a Pylos shebang.

Save a file or run **Pylos: Validate Current File** to check its import graph. Check results use the [JSON protocol](https://github.com/jack-chaudier/pylos-lang/blob/main/docs/tooling.md#the-check-protocol). **Format Document** runs `pylos fmt -` on the current buffer and discards stale edits.

If validation or formatting fails to launch, verify `pylos.compilerPath` and try `pylos --version` from the same environment. The extension invokes the compiler directly and requires no language server.
