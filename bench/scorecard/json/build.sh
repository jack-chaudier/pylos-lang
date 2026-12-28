#!/bin/sh
set -e
cd "$(dirname "$0")"
mkdir -p bin
pylos build pylos/main.pylos -o bin/pylos
(cd go && go build -o ../bin/go .)
(cd rust && cargo build --release -q && cp target/release/orders ../bin/rust)
