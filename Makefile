# Apple's sanitizer cannot look for leaks. On 64-bit Arm the search takes
# seconds at the end of every process, so leave it to x86, which runs the same tests.
ifeq ($(shell uname -sm),Linux x86_64)
check-std sanitize: export ASAN_OPTIONS := detect_leaks=1
endif

.PHONY: all install uninstall selfhost seed check bench sanitize
.PHONY: check-format check-examples check-std check-compiler check-semantics check-checked check-cli check-docs
.DELETE_ON_ERROR:
B := target/bootstrap
MAIN := compiler/main.pylos
SOURCES := $(wildcard compiler/*.pylos)
ASSETS := $(wildcard runtime/*) $(wildcard std/*.pylos) docs/guide.md
SEED := $(B)/stage0
# Keep test programs out of the user's run cache.
export PYLOS_CACHE ?= $(abspath $(B))/cache

# Build the first compiler from C. Apple's tools need a matching SDK.
SEED_CC := "$(CC)"
ifeq ($(shell uname),Darwin)
ifeq ($(origin CC)$(SDKROOT),default)
SEED_CC := xcrun --sdk macosx cc
ifneq ($(wildcard /Library/Developer/CommandLineTools/usr/bin/clang),)
export DEVELOPER_DIR ?= /Library/Developer/CommandLineTools
endif
endif
endif

all: $(B)/stage2
	@ln -sf $(B)/stage2 pylos
	@echo 'Built ./pylos. Run ./pylos guide.'

# Build first, then run sudo make install, so the build is not owned by root.
PREFIX ?= /usr/local
install: $(B)/stage2
	mkdir -p "$(DESTDIR)$(PREFIX)/bin"
	install -m 755 $< "$(DESTDIR)$(PREFIX)/bin/pylos"

uninstall:
	rm -f "$(DESTDIR)$(PREFIX)/bin/pylos"

$(SEED): bootstrap/pylos.c
	@mkdir -p $(B)
	$(SEED_CC) -std=c11 -pthread -fno-strict-aliasing -ffp-contract=off -O1 $< -lm -o $@

$(B)/embed: bootstrap/embed.pylos $(SEED)
	"$(SEED)" build $< -o $@

$(B)/embedded.pylos: $(B)/embed $(ASSETS)
	$< > $@.tmp && mv $@.tmp $@

# Stage 1 only builds stage 2, so optimizing it would cost more than it saves.
$(B)/stage1: $(SOURCES) $(B)/embedded.pylos $(SEED)
	"$(SEED)" build --debug $(MAIN) -o $@

$(B)/stage2: $(B)/stage1
	$< build $(MAIN) -o $@.new
ifeq ($(shell uname),Linux)
	$< --pack-heap $@.new
endif
	mv $@.new $@

# Stage 2 was built from the first of these files. When the second is equal,
# building again would give the same compiler.
selfhost: $(B)/stage2
	$(B)/stage1 emit-c $(MAIN) -o $(B)/stage1.c
	$(B)/stage2 emit-c $(MAIN) -o $(B)/stage2.c
	cmp $(B)/stage1.c $(B)/stage2.c
	$(B)/stage2 bootstrap/embed.pylos > $(B)/roundtrip.pylos
	cmp $(B)/embedded.pylos $(B)/roundtrip.pylos

# Replace the seed once compiler/ needs something the current one lacks.
seed: selfhost
	cp $(B)/stage2.c bootstrap/pylos.c

# These share only stage2, so make -j runs them at the same time.
check: selfhost check-format check-examples check-std check-compiler check-semantics check-checked check-cli check-docs

check-format: $(B)/stage2
	$< fmt --check examples/*.pylos std/*.pylos bench/*.pylos bootstrap/*.pylos tests/*.pylos $(SOURCES)

check-examples: $(B)/stage2
	$< test examples/hello.pylos
	$< test examples/words.pylos

check-std: $(B)/stage2
	$< test tests/std.pylos
	@# A sanitized program is several times slower on arm64, where the deepest test needs a minute.
	$< test --sanitize --timeout 300 tests/std.pylos
	$< test --release tests/std.pylos

check-compiler: $(B)/stage2
	$< test $(MAIN)
	$< run --leaks $(MAIN) check $(MAIN)
	$< test --release $(MAIN)

check-semantics: $(B)/stage2
	$< test --debug tests/semantics.pylos
	$< test --release tests/semantics.pylos

# A program does the same under --checked, so as many of these tests pass there.
# GCC and Clang optimize the checks in different ways.
CHECKED_CC := $(sort $(notdir $(CC)) $(notdir $(shell command -v clang)))
.PHONY: check-checked-semantics check-checked-std
check-checked: check-checked-semantics check-checked-std

check-checked-semantics check-checked-std: check-checked-%: $(B)/stage2
	@for cc in $(CHECKED_CC); do \
		echo "CC=$$cc $< test --checked --timeout 60 tests/$*.pylos"; \
		said=$$(CC=$$cc $< test --checked --timeout 60 tests/$*.pylos); \
		echo "$$said"; \
		echo "$$said" | grep -qx "$$(grep -c '^test ' tests/$*.pylos) passed" || exit 1; \
	done

check-cli: $(B)/stage2
	python3 tests/cli.py $<

check-docs: all
	python3 tests/docs.py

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
