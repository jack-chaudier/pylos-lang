# Parked work

This branch is not for merging. It keeps rounds of work that were stopped on 2026-12-26, so that they are not lost. Three rounds were finished by their engineers and passed `make -j4 check` and `make sanitize`; each then failed an independent attack. The commits after `da8685d` are first repairs that nobody has attacked. The programs below are the shortest ones that show each fault.

The branch sits on pull request 35 (`claude/quirky-cray-rk7tzg`) at `9d6d629`. Everything after that commit is parked.

| Commits | Round | State |
| --- | --- | --- |
| `23f617d` to `a3f9814` (6) | `--checked` round 6 | failed its test: three new faults |
| `55d8d3c`, `bc11ab3`, `b7c81fc` | memory reports, round 8b step 1 | failed its review and its test |
| `db759ad` | library round 11: a second `join` reported at its line | failed its test: a crash |
| `4e1cb7a` | memory reports, step 1b: a repair of step 1 | 92 selected tests pass; no gate ran; not attacked |
| `d05020a` | library round 11, follow-up: the new code only with glibc | gated on the host; written before the crash was found, which it does not repair |
| `parked/two-frees-wip.patch` | memory reports, step 2: two frees of one value | unfinished draft, as a patch |
| `7c35328` | error messages round 10 | unfinished draft; no gate ran; not built on this branch |

To continue a round, pick its commits onto the current branch of the pull request, repair what is listed, and have it attacked again before it is published.

## `--checked` round 6

What it does: a `len` method that counts the view of its own parameter no longer calls itself under `--checked`; large records are compared, printed and stored without a copy on the stack, which ended silent crashes with clang; a stack overflow is reported whatever the size of the step; `make check` runs the language and library tests under `test --checked`.

New faults, none of them on the pull request:

1. A correct program calls itself for ever in every mode, the default run included. Before the round it prints 3.

       struct S { items [3]int }
       fn S.view(s *S) -> []int => s.items[..]
       fn S.len(s *S) -> int => len(s as *S)
       fn main() {
           var s = S { items: [1, 2, 3] }
           println(len(s))
       }

2. A failing `assert(x == y, msg(&y))` on records over 4,096 bytes prints the values as they are after the message ran.
3. If that message frees or grows the operand, the report has no file and names line 0.
4. Wrong programs only: `*p == *p` through a wild pointer prints `true` in `build` and `--release`, where it faulted before.

Not tested: `tests/memory.py`, instruction counts, `--checked` against a default run for `bench/`.

## Memory reports, round 8b step 1

What it does: the rule for lists of threads knows the library's names by their declaration and not by their spelling; no thread message offers `let`; the thread check takes time in step with the program; a `view` longer than its variable or fixed array is an error.

What held: no accepted program that loses a thread was found by the reviewer or the tester, and the rewrite for cost gives the same verdicts as before it on 2,568 programs.

Faults, all correct programs that the pull request accepts and this round refuses:

1. A program with its own `fn List.at` (also `next`, `view`, `len`) is refused wherever it joins a list of threads. Only `len(ts)` calls the program's `List.len`.
2. `for i, x in xs { ts[i] = spawn work(s); xs = xs[1..] }` is refused. A position is a counter and never begins again. The same code is quadratic.
3. `join(t)` followed by `defer peek(&t)` is refused with "Write join(t) before that line", which is there.
4. The view rule fires in code that a constant rules out. Release 1.0.1 accepts this program and it prints 4:

       const SIZE = 4

       fn main() {
           var a = [1, 2, 3, 4]
           if SIZE >= 8 {
               let v = view(&a[0], 8)
               println(v[7])
           } else {
               let v = view(&a[0], SIZE)
               println(v[3])
           }
       }

Wrong messages: "After the loop that fills ts, write for t in ts { join(t) }" is given to a program that has that loop, when the value is declared inside the filling loop, and two tests pin that text; a method that takes the thread by value is said to replace it; the view message advises `let xs = alloc(int, 2)`, which leaks as written.

Cost: an else-if chain with a join in each arm, and many threads times many ways out, still grow with the square.

Decisions for the repair: a name is blamed only at a use where the library form calls the program's function; a deferred call that gets `&t` is a doubt only for a join that can run after it; no memory report in code that the compiler knows never runs.

### Step 1b, `4e1cb7a`

One commit that answers every fault and message above, with the two cost shapes rewritten. Its engineer stopped before the gates. While stopping, it found that the new code accepted 2 generated programs that lose a thread; that is repaired with a test, and 9,000 generated programs then gave none. Longer generator runs come before anything else.

Open: the cost test has no bound yet; sizes up to 16,000 are not measured, and the shape `chain` takes 9.7 times the work from 1,000 to 4,000 where 4 is in step; the programs that follow each advice were checked but not run with `--leaks`; no gate ran.

One decision that is not in the code: `spawn f(1, ts[0])` is accepted while the same item as the first argument is refused. Both are to be refused. The place of an argument cannot matter.

### Step 2, `parked/two-frees-wip.patch`

A rule for two frees of one value, as a draft. It was written on step 1 without step 1b and conflicts with step 1b in `compiler/lifetime.pylos`, so it is kept as a patch. It applies on `b7c81fc` with `git apply --exclude=docs/compiler.md`.

Its rule: `check` reports a `free` only if the shape of the function shows that every run that reaches it frees the memory twice. Everything else is left to the run of the program. An `assert` between two frees is a doubt.

State: the rule's three cases are written. Of 20,000 generated programs 10 reports are wrong, all for an empty literal freed twice, which the reference calls an error on purpose. Of a tester's 13,233 programs 93 are newly refused, and release 1.0.1 accepts 19 of those; these are not examined. Missing: silence in code that never runs, the cost, and every gate.

## Library round 11

What it does: a `thread` stays the system's handle. `join` waits for the thread, then keeps the last 64 joined threads (256 in debug runs) before it calls `pthread_join`, so that a second join of one of them is reported at its line and never meets a reused handle.

What held: calls to C on a handle before, during and after its run; `pthread_exit`; `fork` and `exit` races; no data race under ThreadSanitizer; about 2,840 more instructions for each thread.

Faults:

1. A crash in a correct program, with a limit on data memory (`ulimit -d 20000000`). Before the round it prints `end`.

       fn work() {}

       for i in 0..200 {
           let t = spawn work()
           join(t)
       }
       println("end")

   The table of threads keeps old pointers after it has grown, and a refused spawn switches back to them.
2. `pthread_cancel` from C on a thread that waits in `join` leaves a lock held: a later join is reported as a second one, and a later `pthread_join` hangs.
3. A destructor of a C thread key that sets its value again twice has not finished when `join` returns.
4. Kept stacks count against a limit on data memory, which the runtime does not read; with `mlockall(MCL_FUTURE)` four joined threads keep 1,050 MB resident.
5. Outside the window a second join is sometimes worse than before: of 3,000 random programs with two threads kept, 39.

### Follow-up, `d05020a`

The new code is compiled only on Linux with glibc, where a thread of C can be told from an older one with the same handle. Elsewhere `join` and `spawn` are as on the pull request, and the declarations the round added for macOS are out again. On Linux with glibc the C after the preprocessor is the same as before the follow-up. Nothing was run on macOS or musl. On macOS `pthread_threadid_np` could do what the thread's clock does on glibc.

Also open: an entry for a thread that C joined or detached stays in the table until a spawn gets the same handle again. 40,000 detached threads left 52 entries, and 1,698 in a sanitized run. A firm limit is not decided.

## Error messages round 10, `7c35328`

An unfinished draft, marked as such by its engineer. No gate ran on it, and nobody built it on this branch.

It was written for these older wrong messages, in the order they should be repaired:

1. `a, b = b, a % b` got "To swap, write let old = a, then a = b and b = old". Followed, a gcd loop compiles and runs for ever. The pull request has a small repair of its own for this, in the commit "Only a swap gets the advice for one": only a true swap gets that text, and every other statement with several targets is told in words to give each target a statement of its own. The draft goes further and writes the statements out. It was written without that commit and changes the same function, so one of the two has to give way.
2. An import written without the word, such as `use "file"`, is not counted as a file not read. One run then advises `import` and `own` alone, and both followed use freed memory.
3. An `if` used as a value in the middle of a statement gets "Declare a var before the if", which moved in front changes the order of two calls.
4. For `show(xs[0], xs.sort())` the advice to sort in a statement of its own leaves the writer only the place above the line, which is wrong.
5. A call in front of a value costs the message its place also when the call changes nothing.
6. A method header without `fn` gets the single word `own`.

State: the code for 1 to 3 is written, and samples of generated programs for 1 and 3 found no wrong message; the full runs were stopped. 4 and 5 are written and not proved. 6 is not started.
