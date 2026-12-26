set -e
mkdir -p bin
pylos build pylos/main.pylos -o bin/pylos
(cd go && go build -o ../bin/go .)
(cd rust && cargo build --release -q && cp target/release/logs ../bin/rust)
