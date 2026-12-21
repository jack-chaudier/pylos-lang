.PHONY: all selfhost check bench sanitize
.DELETE_ON_ERROR:
B := target/bootstrap
MAIN := compiler/main.pylos
SOURCES := $(wildcard compiler/*.pylos)
ASSETS := runtime/pylos.h runtime/backend.h $(wildcard std/*.pylos) docs/guide.md
SEED := target/release/pylos

all: $(B)/stage2
	@ln -sf $(B)/stage2 pylos

target/release/pylos: $(wildcard src/*.rs src/compiler/*.rs) Cargo.toml Cargo.lock $(ASSETS)
	cargo build --release --locked

$(B)/embed: bootstrap/embed.pylos $(SEED)
	"$(SEED)" build $< -o $@

$(B)/embedded.pylos: $(B)/embed $(ASSETS)
	$< > $@.tmp && mv $@.tmp $@

$(B)/stage1: $(SOURCES) $(B)/embedded.pylos $(SEED)
	"$(SEED)" build $(MAIN) -o $@

$(B)/stage2: $(B)/stage1
	$< build $(MAIN) -o $@

$(B)/stage3: $(B)/stage2
	$< build $(MAIN) -o $@

# Compare emitted C because platform linkers can vary binary metadata.
selfhost: $(B)/stage3
	$(B)/stage1 emit-c $(MAIN) -o $(B)/stage1.c
	$(B)/stage2 emit-c $(MAIN) -o $(B)/stage2.c
	$(B)/stage3 emit-c $(MAIN) -o $(B)/stage3.c
	cmp $(B)/stage1.c $(B)/stage2.c
	cmp $(B)/stage2.c $(B)/stage3.c
	$(B)/stage3 bootstrap/embed.pylos > $(B)/roundtrip.pylos
	cmp $(B)/embedded.pylos $(B)/roundtrip.pylos

check: selfhost
	cargo fmt --check
	cargo clippy --locked --all-targets -- -D warnings
	cargo test --locked
	$(B)/stage2 fmt --check examples/*.pylos std/*.pylos bench/*.pylos bench/agents/*.pylos bootstrap/*.pylos tests/*.pylos $(SOURCES)
	$(B)/stage2 test examples/hello.pylos
	$(B)/stage2 test examples/words.pylos
	$(B)/stage2 test std/math.pylos
	$(B)/stage2 test --sanitize tests/std.pylos
	$(B)/stage2 test --release tests/std.pylos
	$(B)/stage2 test --release $(MAIN)
	$(B)/stage2 test --debug tests/semantics.pylos
	$(B)/stage2 test --release tests/semantics.pylos
	python3 tests/cli.py $(B)/stage2
	python3 tests/docs.py
	python3 tests/cli.py $(SEED) Compiler.test_output_failures_are_command_failures Compiler.test_output_failure_keeps_a_failing_status Compiler.test_numbers_print_exactly Compiler.test_import_resolution_does_not_fall_back_after_a_bad_link

bench: all
	python3 bench/run.py --runs 21 --builds 7 --json bench/native-results.json
	python3 bench/rust.py --json bench/rust-results.json
	python3 tests/docs.py --write

sanitize: $(B)/stage2
	$(B)/stage2 build --sanitize $(MAIN) -o $(B)/instrumented
	$(B)/instrumented check $(MAIN)
	$(B)/instrumented test --sanitize $(MAIN)
	$(B)/instrumented test --sanitize tests/semantics.pylos
	$(B)/instrumented run --sanitize examples/parallel.pylos
	$(B)/instrumented run --sanitize examples/robot.pylos
	$(B)/instrumented test --sanitize examples/words.pylos
	$(B)/instrumented run --sanitize bench/stride.pylos 1000000
	$(B)/instrumented run --sanitize bench/pointer.pylos 1000000
