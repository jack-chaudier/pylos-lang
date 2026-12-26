# Parked work

This branch is not for merging. It keeps four rounds of work that were stopped on 2026-12-26, so that they are not lost. Each round was finished by its engineer and passed `make -j4 check` and `make sanitize`. Each then failed an independent attack, or was not attacked completely. The programs below are the shortest ones that show each fault.

The branch sits on pull request 35 (`claude/quirky-cray-rk7tzg`) at `9d6d629`. Everything after that commit is parked.

| Commits | Round | State |
| --- | --- | --- |
| `23f617d` to `a3f9814` (6) | `--checked` round 6 | failed its test: three new faults |
| `55d8d3c`, `bc11ab3`, `b7c81fc` | memory reports, round 8b step 1 | failed its review and its test |
| `db759ad` | library round 11: a second `join` reported at its line | failed its test: a crash |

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

Step 2, a rule for two frees of one value, exists only as a draft. Its rule: `check` reports a `free` only if the shape of the function shows that every run that reaches it frees the memory twice. Everything else is left to the run of the program. An `assert` between two frees is a doubt.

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

Decided and not done: the new code is to be compiled only with glibc, where a thread of C can be told from an older one with the same handle. Elsewhere `join` and `spawn` stay as they are on the pull request. Nothing was run on macOS or musl.

## Error messages, not started

Older wrong messages that are on the pull request, in the order they should be repaired:

1. `a, b = b, a % b` gets "To swap, write let old = a, then a = b and b = old". Followed, a gcd loop compiles and runs for ever.
2. An import written without the word, such as `use "file"`, is not counted as a file not read. One run then advises `import` and `own` alone, and both followed use freed memory.
3. An `if` used as a value in the middle of a statement gets "Declare a var before the if", which moved in front changes the order of two calls.
4. A method header without `fn` gets the single word `own`.
