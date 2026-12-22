/* The test runner. Only the program of pylos test contains this file.
 *
 * Every test runs in a child process, one at a time. py_isolate is the one way
 * to start such a child, and it can run any function. The child describes its
 * own failure in shared memory. Its output comes through a pipe that is always
 * drained and mostly forgotten, so endless output never reaches a disk. The
 * child ends itself at its time limit, even if the parent is gone by then. */
#if defined(__APPLE__) && defined(__clang__) && !defined(PY_ASAN)
struct timeval { time_t tv_sec; int tv_usec; };
struct itimerval { struct timeval it_interval; struct timeval it_value; };
struct pollfd { int fd; short events; short revents; };
#define PROT_READ 1
#define PROT_WRITE 2
#define MAP_SHARED 1
#define MAP_ANONYMOUS 0x1000
#define MAP_FAILED ((void *)-1)
#define ITIMER_REAL 0
#define RLIMIT_FSIZE 1
#define RLIMIT_CORE 4
#define SIGFPE 8
#define SIGKILL 9
#define SIGPIPE 13
#define SIGALRM 14
#define SIGXFSZ 25
#define O_RDONLY 0
#define WNOHANG 1
#define POLLIN 1
int setitimer(int, const struct itimerval *, struct itimerval *);
int setrlimit(int, const struct rlimit *);
int poll(struct pollfd *, unsigned, int);
int fork(void);
int kill(int, int);
int waitpid(int, int *, int);
int pipe(int *);
long read(int, void *, size_t);
int close(int);
int dup2(int, int);
int open(const char *, int, ...);
void *mmap(void *, size_t, int, int, int, long long);
int munmap(void *, size_t);
void *memmove(void *, const void *, size_t);
#else
#include <fcntl.h>
#include <poll.h>
#include <sys/mman.h>
#include <sys/time.h>
#include <sys/wait.h>
// Strict C hides this name on both systems.
#ifndef MAP_ANONYMOUS
#ifdef __APPLE__
#define MAP_ANONYMOUS 0x1000
#else
#define MAP_ANONYMOUS 0x20
#endif
#endif
#endif

enum { PY_KEPT = 1 << 16, PY_LAST_LINES = 20, PY_LAST_BYTES = 2000 };
#define PY_MOST_OUTPUT (64 << 20)
#define PY_LARGEST_FILE (256 << 20)
typedef struct { py_str name; const char *file; int line; void (*run)(void); } py_test;

/* What the child tells the parent. File and function names are constants of the
 * program, so they have the same address in both. */
typedef struct {
    int claimed, told, done, flooded;
    double deadline;
    char limit[32];
    py_failure failure;
    char message[4096];
} py_shared;
typedef struct {
    py_shared *shared;
    const char *status; // NULL if the test passed
    double seconds;
    uint64_t written;
    size_t kept;
    char output[2 * PY_KEPT + 1];
} py_child;
static py_shared *py_own; // the child's side

static py_str py_keep_text(char *room, size_t size, py_str s) {
    size_t n = (size_t)s.len < size ? (size_t)s.len : size;
    // Do not cut a character in half.
    while (n < (size_t)s.len && n && (s.data[n] & 0xc0) == 0x80) --n;
    for (size_t i = 0; i < n; ++i) room[i] = (char)s.data[i];
    return (py_str){(const uint8_t *)room, (int64_t)n};
}
/* Record the first failure of any thread. A signal handler can be here too.
 * Leaving ends every thread, so the ones that come second let the first finish. */
static void py_record(const py_failure *f) {
    py_shared *s = py_own;
    if (__atomic_exchange_n(&s->claimed, 1, __ATOMIC_SEQ_CST)) {
        struct timespec pause = {0, 1000000};
        for (int i = 0; i < 200; ++i) nanosleep(&pause, NULL);
        return;
    }
    s->failure = *f;
    s->failure.message = py_keep_text(s->message, sizeof(s->message), f->message);
    // Every failure of a test is a runtime error, unless it is a panic.
    if (f->kind[0] == 'r') s->failure.kind = "";
    __atomic_store_n(&s->told, 1, __ATOMIC_SEQ_CST);
}
/* Every failure that a test notices ends here. To give one a status of its own,
 * call py_stop with f->status set, for example "leaked". The message can have
 * several lines. A check at the end of a test goes in py_child_main, after body. */
static void py_record_and_leave(const py_failure *f) {
    py_record(f);
    if (f->status) py_flush_soon();
    _exit(1);
}
#ifdef PY_SANITIZED
/* The sanitizer calls this before it writes its own report and ends the test. */
const char *__asan_get_report_description(void);
void __asan_on_error(void);
void __asan_on_error(void) {
    py_failure f = {.kind = "", .message = py_text_of(__asan_get_report_description()), .status = "crashed"};
#ifdef PY_TRACED
    py_trace(&f, 0, (uintptr_t)__builtin_frame_address(0), ~(uintptr_t)0);
#endif
    if (py_own) py_record(&f);
}
#endif
static void py_late(int number, siginfo_t *info, void *context) {
    py_note text = {.out = NULL, .len = 0};
    py_failure f = {.kind = "", .status = py_own->flooded ? "failed" : "timed out"};
    stack_t used;
    uintptr_t high = (uintptr_t)py_argv;
    if (py_own->flooded) {
        py_note_say(&text, "printed more than 64 MB");
    } else {
        py_note_say(&text, "still running after ");
        py_note_say(&text, py_own->limit);
        py_note_say(&text, strcmp(py_own->limit, "1") == 0 ? " second" : " seconds");
    }
    f.message = (py_str){(const uint8_t *)text.text, (int64_t)text.len};
#ifndef PY_SANITIZED
    if (sigaltstack(NULL, &used) == 0 && (used.ss_flags & SS_ONSTACK))
        high = ((py_spare *)((char *)used.ss_sp - __builtin_offsetof(py_spare, stack)))->top;
#endif
#ifdef PY_TRACED
    py_trace_signal(&f, context, high);
#endif
    (void)number, (void)info, (void)context, (void)used, (void)high;
    py_record_and_leave(&f);
}
/* Give the child this long from now on. The parent waits a little longer. */
static void py_limit(double seconds) {
    struct itimerval timer = {{0, 0}, {(time_t)seconds, (int)((seconds - (double)(time_t)seconds) * 1e6)}};
    snprintf(py_own->limit, sizeof(py_own->limit), "%.15g", seconds);
    py_own->deadline = py_time() + seconds;
    setitimer(ITIMER_REAL, &timer, NULL);
}
static void py_lower_limit(int what, uint64_t most) {
    struct rlimit limit;
    if (getrlimit(what, &limit)) return;
    if (limit.rlim_cur > most) limit.rlim_cur = most;
    setrlimit(what, &limit);
}
static _Noreturn void py_child_main(py_shared *shared, int output, void (*body)(const void *), const void *input, double seconds) {
    struct sigaction action = {0};
    int none = open("/dev/null", O_RDONLY);
    py_own = shared;
    dup2(none, 0);
    dup2(output, 1);
    dup2(output, 2);
    if (none > 2) close(none);
    if (output > 2) close(output);
    py_caught = py_record_and_leave;
    py_lower_limit(RLIMIT_CORE, 0);
    py_lower_limit(RLIMIT_FSIZE, PY_LARGEST_FILE);
    action.sa_flags = SA_SIGINFO | SA_ONSTACK;
#ifdef PY_SANITIZED
    // The sanitizer's handler needs a stack too.
    static char room[1 << 17];
    stack_t stack = {.ss_sp = room, .ss_size = sizeof(room)};
    sigaltstack(&stack, NULL);
#else
    // A new process on macOS does not keep the spare stack.
    py_catch_overflow(py_argv);
    static const int fatal[] = {SIGSEGV, SIGBUS, SIGABRT, SIGTRAP, SIGILL, SIGFPE};
    action.sa_sigaction = py_fault;
    for (size_t i = 0; i < sizeof(fatal) / sizeof(*fatal); ++i) sigaction(fatal[i], &action, NULL);
#endif
    action.sa_sigaction = py_late;
    sigaction(SIGALRM, &action, NULL);
    py_limit(seconds);
    body(input);
    shared->done = 1;
    // Ending normally lets a sanitizer look for leaks.
    exit(py_finish(0));
}
static void py_receive(py_child *c, int from) {
    if (c->kept == 2 * PY_KEPT) {
        memmove(c->output, c->output + PY_KEPT, PY_KEPT);
        c->kept = PY_KEPT;
    }
    long n = read(from, c->output + c->kept, 2 * PY_KEPT - c->kept);
    if (n > 0) {
        c->kept += (size_t)n;
        c->written += (uint64_t)n;
    }
}
static void py_say_status(py_child *c, const char *status, const char *format, int n) {
    py_shared *s = c->shared;
    c->status = status;
    s->failure.kind = "";
    s->failure.message = (py_str){(const uint8_t *)s->message, snprintf(s->message, sizeof(s->message), format, n)};
}
/* Run body(input) in a child process and wait until it ends. Each one gets new
 * memory, because a process that an earlier test left behind still has its own. */
static void py_isolate(py_child *c, void (*body)(const void *), const void *input, double seconds) {
    int ends[2], state = 0, child;
    bool open_pipe = true, killed = false;
    double start = py_time();
    if (c->shared) munmap(c->shared, sizeof(py_shared));
    py_shared *s = c->shared = mmap(NULL, sizeof(py_shared), PROT_READ | PROT_WRITE, MAP_SHARED | MAP_ANONYMOUS, -1, 0);
    if (s == MAP_FAILED) py_fail("pylos test", 0, "cannot share memory");
    s->failure.kind = "";
    s->deadline = start + seconds;
    c->kept = 0;
    c->written = 0;
    c->seconds = 0;
    fflush(stdout);
    bool piped = pipe(ends) == 0;
    child = piped ? fork() : -1;
    if (child < 0) {
        c->status = "failed";
        s->failure.message = (py_str){(const uint8_t *)s->message, snprintf(s->message, sizeof(s->message), "cannot start a process: %s", strerror(errno))};
        if (piped) {
            close(ends[0]);
            close(ends[1]);
        }
        return;
    }
    if (!child) {
        close(ends[0]);
        py_child_main(s, ends[1], body, input, seconds);
    }
    close(ends[1]);
    struct timespec pause = {0, 100000};
    for (;;) {
        double now = py_time();
        // The pipe closes with the child, unless a process it started has it.
        if (open_pipe) {
            struct pollfd ready = {ends[0], POLLIN, 0};
            uint64_t before = c->written;
            if (poll(&ready, 1, 50) > 0) {
                py_receive(c, ends[0]);
                open_pipe = c->written != before;
            }
        } else {
            nanosleep(&pause, NULL);
            if (pause.tv_nsec < 10000000) pause.tv_nsec *= 2;
        }
        int ended = waitpid(child, &state, WNOHANG);
        if (ended == child || (ended < 0 && errno != EINTR)) break;
        if (c->written > PY_MOST_OUTPUT && !s->flooded) {
            s->flooded = 1;
            s->deadline = now;
            kill(child, SIGALRM);
        }
        if (!killed && now > s->deadline + 1) {
            killed = true;
            kill(child, SIGKILL);
        }
    }
    // Take what is left, but do not wait for more.
    for (struct pollfd ready = {ends[0], POLLIN, 0}; open_pipe && poll(&ready, 1, 0) > 0;) {
        uint64_t before = c->written;
        py_receive(c, ends[0]);
        if (c->written == before || c->written > PY_MOST_OUTPUT) break;
    }
    close(ends[0]);
    c->output[c->kept] = 0;
    c->seconds = py_time() - start;

    int number = state & 127, code = state >> 8 & 255;
    c->status = NULL;
    if (s->told) {
        c->status = s->failure.status ? s->failure.status : "failed";
    } else if (killed) {
        py_say_status(c, s->flooded ? "failed" : "timed out", s->flooded ? "printed more than 64 MB" : "still running at its time limit and had to be killed", 0);
    } else if (number == SIGXFSZ) {
        py_say_status(c, "failed", "wrote more than 256 MB to one file", 0);
    } else if (number) {
        py_say_status(c, "crashed", "stopped by signal %d", number);
    } else if (!s->done) {
        py_say_status(c, "failed", "the test ended the program with status %d", code);
    } else if (code) {
        py_say_status(c, "failed", "ended with status %d", code);
    }
#ifdef PY_SANITIZED
    /* Some reports come without a call to __asan_on_error. The first kind says
     * "SUMMARY: AddressSanitizer: 8 byte(s) leaked in 1 allocation(s)." The
     * other has a line of its own, "FILE:LINE:COLUMN: runtime error: ...". */
    char *summary = strstr(c->output, "\nSUMMARY: "), *text = NULL, *place = NULL;
    if (summary && c->status && !s->told) {
        if (strstr(summary, "UndefinedBehaviorSanitizer")) place = strstr(c->output, ": runtime error: ");
        text = place ? place + 17 : strstr(summary, "Sanitizer: ");
        if (text && !place) text += 11;
    }
    if (text) {
        char *end = strstr(text, "\n");
        c->status = s->done ? "failed" : "crashed";
        s->failure.message = py_keep_text(s->message, sizeof(s->message), (py_str){(const uint8_t *)text, end ? end - text : (int64_t)strlen(text)});
    }
    if (place) {
        // Go back over the column and the line to the file. Nothing else in
        // this report helps, so its room can hold the name.
        for (int i = 0; i < 2; ++i) {
            *place = 0;
            while (place > c->output && *place != ':') --place;
        }
        int line = (int)strtol(place + 1, NULL, 10);
        *place = 0;
        while (place > c->output && place[-1] != '\n') --place;
        if (line > 0) s->failure.at = (py_place){NULL, place, line};
        c->kept = c->written = 0;
    }
#endif
}

#ifdef PY_SANITIZED
static bool py_line_has(const char *at, const char *end, const char *part) {
    const char *found = strstr(at, part);
    return found && found < end;
}
/* What a sanitizer's report says about the memory, and the program's own calls
 * below each such line, once each. */
static bool py_report(py_child *c, py_out *out) {
    char *at = strstr(c->output, "ERROR: AddressSanitizer"), *summary = strstr(c->output, "\nSUMMARY: "), *calls = at;
    if (!at || !summary || summary < at) return false;
    bool muted = false;
    for (char *next = strstr(at, "\n"); next < summary;) {
        at = next + 1;
        next = strstr(at, "\n");
        bool said = strncmp(at, "READ of", 7) == 0 || strncmp(at, "WRITE of", 8) == 0 || py_line_has(at, next, " is located ") ||
                    strncmp(at, "freed by", 8) == 0 || strncmp(at, "previously allocated", 20) == 0 || strncmp(at, "allocated by", 12) == 0;
        char *own = strstr(at, " in py");
        // Leave out who started a thread.
        if (!said && *at > ' ' && *at != '=') muted = true;
        if (said) {
            calls = next;
            muted = false;
            py_out_str(out, (py_str){(const uint8_t *)at, next - at + 1});
        } else if (!muted && own && own < next && strncmp(at, "    #", 5) == 0 && (strncmp(own, " in pyf_", 8) == 0 || strncmp(own, " in pytest_", 11) == 0)) {
            size_t size = (size_t)(next - own + 1);
            char *seen = calls;
            while (seen < own && memcmp(seen, own, size)) ++seen;
            if (seen == own) {
                py_out_str(out, py_text_of("   "));
                py_out_str(out, (py_str){(const uint8_t *)own, (int64_t)size});
            }
        }
    }
    return true;
}
#endif
/* The part of the output that is worth reading, usually the last lines. */
static void py_excerpt(py_child *c, py_out *out) {
    char *start = c->output, *end = c->output + c->kept;
    int lines = 0;
#ifdef PY_SANITIZED
    if (py_report(c, out)) return;
#endif
    while (end > start && end[-1] == '\n') --end;
    char *from = end;
    while (from > start && end - from < PY_LAST_BYTES && !(from[-1] == '\n' && ++lines == PY_LAST_LINES)) --from;
    while (from > start && from < end && ((uint8_t)*from & 0xc0) == 0x80) ++from;
    uint64_t cut = c->written - (uint64_t)(start + c->kept - from);
    if (cut) {
        py_out_str(out, py_text_of("... "));
        py_out_digits(out, cut, false);
        py_out_str(out, py_text_of(" bytes before this\n"));
    }
    py_out_str(out, (py_str){(const uint8_t *)from, end - from});
    if (end > from) py_out_byte(out, '\n');
}

static void py_json_text(py_out *out, py_str s) {
    py_out_byte(out, '"');
    for (int64_t i = 0; i < s.len;) {
        uint8_t c = s.data[i];
        int size = c < 0x80 ? 1 : c < 0xc2 || c > 0xf4 ? 0 : c < 0xe0 ? 2 : c < 0xf0 ? 3 : 4;
        if (size > s.len - i) size = 0;
        for (int j = 1; j < size; ++j) if ((s.data[i + j] & 0xc0) != 0x80) size = 0;
        if (size > 2) {
            uint8_t next = s.data[i + 1];
            if ((c == 0xe0 && next < 0xa0) || (c == 0xed && next > 0x9f) || (c == 0xf0 && next < 0x90) || (c == 0xf4 && next > 0x8f)) size = 0;
        }
        if (!size) {
            py_out_str(out, py_text_of("\xef\xbf\xbd"));
            size = 1;
        } else if (c == '"' || c == '\\') {
            py_out_byte(out, '\\');
            py_out_byte(out, (char)c);
        } else if (c < 32) {
            char code[8];
            const char *named = c == '\n' ? "\\n" : c == '\t' ? "\\t" : c == '\r' ? "\\r" : code;
            if (named == code) snprintf(code, sizeof(code), "\\u%04x", c);
            py_out_str(out, py_text_of(named));
        } else {
            py_out_str(out, (py_str){s.data + i, size});
        }
        i += size;
    }
    py_out_byte(out, '"');
}
static void py_json_place(py_out *out, py_place at) {
    py_out_str(out, py_text_of("\"file\":"));
    py_json_text(out, py_text_of(at.file));
    py_out_str(out, py_text_of(",\"line\":"));
    py_out_int(out, at.line);
}
static void py_test_json(py_out *out, const py_test *test, py_child *c) {
    const py_failure *f = &c->shared->failure;
    py_out message, output;
    py_note note = {.out = &message, .len = 0};
    char ms[40];
    py_out_open(&message, "pylos test", 0);
    py_out_open(&output, "pylos test", 0);
    py_note_message(&note, f);
    py_note_end(&note);
    py_excerpt(c, &output);
    py_out_str(out, py_text_of("{\"name\":"));
    py_json_text(out, test->name);
    py_out_str(out, py_text_of(",\"status\":"));
    py_json_text(out, py_text_of(c->status));
    py_out_byte(out, ',');
    py_json_place(out, f->at);
    py_out_str(out, py_text_of(",\"message\":"));
    py_json_text(out, py_out_text(&message));
    py_out_str(out, py_text_of(",\"callers\":["));
#ifdef PY_TRACED
    for (int i = 0; i < f->count; ++i) {
        const char *function = f->callers[i].function;
        py_out_str(out, py_text_of(i ? ",{" : "{"));
        py_json_place(out, f->callers[i]);
        py_out_str(out, py_text_of(",\"function\":"));
        if (function) py_json_text(out, py_text_of(function));
        else py_out_str(out, py_text_of("null"));
        py_out_byte(out, '}');
    }
#endif
    py_out_str(out, py_text_of("],\"output\":"));
    py_json_text(out, py_out_text(&output));
    snprintf(ms, sizeof(ms), ",\"ms\":%.1f}", c->seconds * 1000);
    py_out_str(out, py_text_of(ms));
    free(message.spill);
    free(output.spill);
}
/* A failure in the words of an ordinary run, then the end of the output. */
static void py_test_plain(py_out *out, const py_test *test, py_child *c, bool with_output) {
    py_note note = {.out = out, .len = 0};
    py_out text;
    py_out_str(out, py_text_of(c->status));
    py_out_str(out, py_text_of(": "));
    py_out_str(out, test->name);
    py_out_str(out, py_text_of("\n  "));
    py_note_failure(&note, &c->shared->failure);
    if (!with_output && c->written) {
        py_out_str(out, py_text_of("  output: "));
        py_out_digits(out, c->written, false);
        py_out_str(out, py_text_of(" bytes. Use --filter to see it\n"));
        return;
    }
    py_out_open(&text, "pylos test", 0);
    py_excerpt(c, &text);
    py_str s = py_out_text(&text);
    if (s.len) py_out_str(out, py_text_of("  output:\n"));
    for (int64_t i = 0; i < s.len; ++i) {
        if (i == 0 || s.data[i - 1] == '\n') py_out_str(out, py_text_of("    "));
        py_out_byte(out, (char)s.data[i]);
    }
    free(text.spill);
}

static void (*py_constants_of_program)(void);
static void py_run_test(const void *input) {
    py_constants_of_program();
    ((const py_test *)input)->run();
}
static bool py_contains(py_str s, py_str part) {
    for (int64_t i = 0; i + part.len <= s.len; ++i)
        if (!part.len || memcmp(s.data + i, part.data, (size_t)part.len) == 0) return true;
    return false;
}
/* The driver passes what the names have to contain, the time limit and whether
 * to write JSON. A test sees a program without arguments. */
static int py_run_tests(const py_test *tests, int count, void (*constants)(void), int argc, char **argv) {
    static py_child child;
    static const uint8_t nothing[1];
    py_str filter = argc > 1 ? py_text_of(argv[1]) : (py_str){nothing, 0};
    double seconds = argc > 2 ? strtod(argv[2], NULL) : 10;
    bool json = argc > 3 && argv[3][0] == 'j';
    struct { const char *status; int count; } totals[8] = {{"failed", 0}, {"crashed", 0}, {"timed out", 0}};
    int ran = 0, passed = 0;
    py_out list;
    py_start(1, argv);
    py_constants_of_program = constants;
    py_out_open(&list, "pylos test", 0);
    for (int i = 0; i < count; ++i) {
        if (!py_contains(tests[i].name, filter)) continue;
        py_isolate(&child, py_run_test, &tests[i], seconds);
        ++ran;
        if (!child.status) {
            ++passed;
            continue;
        }
        py_failure *f = &child.shared->failure;
        if (!f->at.file) f->at = (py_place){NULL, tests[i].file, tests[i].line};
        int kind = 0;
        while (totals[kind].status && strcmp(totals[kind].status, child.status)) ++kind;
        totals[kind].status = child.status;
        ++totals[kind].count;
        int others = ran - passed - 1;
        if (json) {
            if (others) py_out_byte(&list, ',');
            py_test_json(&list, &tests[i], &child);
            continue;
        }
        py_out report;
        py_out_open(&report, "pylos test", 0);
        py_test_plain(&report, &tests[i], &child, others < 10);
        py_str text = py_out_text(&report);
        fwrite(text.data, 1, (size_t)text.len, stdout);
        free(report.spill);
    }
    bool ok = ran && passed == ran;
    if (!ran) {
        // Name some tests, so that the next filter can match.
        py_out why;
        py_out_open(&why, "pylos test", 0);
        py_out_str(&why, py_text_of("no test has a name containing '"));
        py_out_str(&why, filter);
        py_out_str(&why, py_text_of("'. The names are "));
        for (int i = 0; i < count && i < 20; ++i) {
            if (i) py_out_str(&why, py_text_of(", "));
            py_out_byte(&why, '\'');
            py_out_str(&why, tests[i].name);
            py_out_byte(&why, '\'');
        }
        if (count > 20) py_out_str(&why, py_text_of(", ..."));
        py_str text = py_out_text(&why);
        if (json) {
            py_out_str(&list, py_text_of("{\"ok\":false,\"diagnostics\":[{\"file\":null,\"line\":null,\"column\":null,\"message\":"));
            py_json_text(&list, text);
            py_out_str(&list, py_text_of("}]}\n"));
            text = py_out_text(&list);
            fwrite(text.data, 1, (size_t)text.len, stdout);
        } else {
            fwrite(text.data, 1, (size_t)text.len, stderr);
            fputc('\n', stderr);
        }
        return py_finish(1);
    }
    if (json) {
        py_str text = py_out_text(&list);
        fprintf(stdout, "{\"ok\":%s,\"diagnostics\":[],\"passed\":%d,\"left_out\":%d,\"failures\":[", ok ? "true" : "false", passed, count - ran);
        fwrite(text.data, 1, (size_t)text.len, stdout);
        fputs("]}\n", stdout);
    } else {
        fprintf(stdout, "%d passed", passed);
        for (int i = 0; i < 8 && totals[i].status; ++i)
            if (totals[i].count) fprintf(stdout, ", %d %s", totals[i].count, totals[i].status);
        if (ran < count) fprintf(stdout, ", %d left out by --filter", count - ran);
        fputc('\n', stdout);
    }
    return py_finish(ok ? 0 : 1);
}
