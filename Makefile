.PHONY: all check bench sanitize

all:
	cargo build --release --locked
	@test -e pylos || ln -s target/release/pylos pylos

check:
	cargo fmt --check
	cargo clippy --locked --all-targets -- -D warnings
	cargo test --locked
	cargo build --locked
	target/debug/pylos fmt --check examples/*.pylos std/*.pylos bench/*.pylos bench/agents/*.pylos bootstrap/*.pylos compiler/*.pylos
	target/debug/pylos test examples/hello.pylos
	target/debug/pylos test examples/words.pylos
	target/debug/pylos test std/math.pylos
	target/debug/pylos test --release bootstrap/lexer.pylos

bench: all
	python3 bench/run.py --runs 21 --builds 7

sanitize: all
	target/release/pylos run --sanitize examples/parallel.pylos
	target/release/pylos run --sanitize examples/robot.pylos
	target/release/pylos test --sanitize examples/words.pylos
	target/release/pylos run --sanitize bench/stride.pylos 1000000
	target/release/pylos run --sanitize bench/pointer.pylos 1000000
	target/release/pylos test --sanitize bootstrap/lexer.pylos
	target/release/pylos run --sanitize bootstrap/lexer.pylos compiler/parse.pylos parse
