# Pylos for VS Code

Build Pylos 0.1.1 with `make` at the repository root. Open this extension folder in VS Code and press F5 to run an Extension Development Host. Put the compiler on PATH or set `pylos.compilerPath` to its absolute path.

Open a `.pylos` file in a trusted workspace. The extension also recognizes short `.pls`, legacy `.pyl` and a Pylos shebang. If another tool uses one of those suffixes, select the desired language mode for that file.

Save a file or run **Pylos: Validate Current File** to check its import graph. Check results use the [JSON protocol](../../docs/tooling.md), so the extension requires the new compiler. **Format Document** runs `pylos fmt -` on the current buffer and discards stale edits.

If validation or formatting fails to launch, verify `pylos.compilerPath` and try `pylos --version` from the same environment. The extension invokes the compiler directly and requires no language server.
