.PHONY: all check bench sanitize

all:
	cargo build --release --locked
	@test -e pylos || ln -s target/release/pylos pylos

check:
	cargo fmt --check
	cargo clippy --locked --all-targets -- -D warnings
	cargo test --locked
	cargo build --locked
	target/debug/pylos fmt --check examples/*.pyl std/*.pyl bench/*.pyl
	target/debug/pylos test examples/hello.pyl
	target/debug/pylos test examples/words.pyl
	target/debug/pylos test std/math.pyl

bench: all
	python3 bench/run.py --runs 21 --builds 7

sanitize: all
	target/release/pylos run --sanitize examples/parallel.pyl
	target/release/pylos run --sanitize examples/robot.pyl
	target/release/pylos test --sanitize examples/words.pyl
	target/release/pylos run --sanitize bench/stride.pyl 1000000
	target/release/pylos run --sanitize bench/pointer.pyl 1000000
