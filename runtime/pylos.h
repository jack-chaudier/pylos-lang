/* Embedded POSIX runtime. Strings and slices are borrowed (pointer, length)
 * views. Only the original allocation can be passed to free. */
/* A sanitized run looks for invalid memory use on every platform. Leaks would
 * replace the program's own exit status, so finding them is a separate choice. */
#if defined(__has_feature)
#if __has_feature(address_sanitizer)
#define PY_ASAN 1
#endif
#endif
#if defined(__SANITIZE_ADDRESS__) || defined(PY_ASAN)
const char *__asan_default_options(void);
const char *__asan_default_options(void) { return "detect_leaks=0:detect_stack_use_after_return=1"; }
#define PY_SANITIZED 1
#endif

/* Reading Apple's headers takes longer than compiling a small program. This
 * interface is stable, so declare the part in use. The command-line suite
 * compares it with the headers. Sanitizers rely on what the headers add. */
#if defined(__APPLE__) && defined(__clang__) && !defined(PY_ASAN)
typedef __INT8_TYPE__ int8_t;
typedef __INT16_TYPE__ int16_t;
typedef __INT32_TYPE__ int32_t;
typedef __INT64_TYPE__ int64_t;
typedef __UINT8_TYPE__ uint8_t;
typedef __UINT16_TYPE__ uint16_t;
typedef __UINT32_TYPE__ uint32_t;
typedef __UINT64_TYPE__ uint64_t;
typedef __UINTPTR_TYPE__ uintptr_t;
typedef __SIZE_TYPE__ size_t;
typedef long time_t;
typedef struct __sFILE FILE;
typedef struct _opaque_pthread_t *pthread_t;
typedef struct _opaque_pthread_attr_t pthread_attr_t;
struct _opaque_pthread_attr_t { long __sig; char __opaque[56]; };
struct timespec { time_t tv_sec; long tv_nsec; };
struct rlimit { uint64_t rlim_cur; uint64_t rlim_max; };
typedef struct { void *ss_sp; size_t ss_size; int ss_flags; } stack_t;
typedef struct { int si_signo; int si_errno; int si_code; int si_from[3]; void *si_addr; long si_rest[9]; } siginfo_t;
struct sigaction { void (*sa_sigaction)(int, siginfo_t *, void *); uint32_t sa_mask; int sa_flags; };
#define bool _Bool
#define true 1
#define false 0
#define NULL ((void *)0)
#define INT64_C(n) n##LL
#define UINT64_C(n) n##ULL
#define INT8_MIN (-128)
#define INT16_MIN (-32768)
#define INT32_MIN (-2147483647 - 1)
#define INT64_MAX 9223372036854775807LL
#define INT64_MIN (-INT64_MAX - 1)
#define SIZE_MAX 18446744073709551615UL
#define EOF (-1)
#define ESRCH 3
#define EINTR 4
#define _IOFBF 0
#define CLOCK_MONOTONIC 6
#define RLIMIT_STACK 3
#define SIGILL 4
#define SIGTRAP 5
#define SIGABRT 6
#define SIGBUS 10
#define SIGSEGV 11
#define SIG_DFL ((void (*)(int))0)
#define SA_ONSTACK 1
#define SA_SIGINFO 64
#define SS_ONSTACK 1
#define SS_DISABLE 4
#define errno (*__error())
#define stdin __stdinp
#define stdout __stdoutp
#define stderr __stderrp
extern FILE *__stdinp, *__stdoutp, *__stderrp;
int *__error(void);
void *calloc(size_t, size_t);
void *malloc(size_t);
void *realloc(void *, size_t);
void free(void *);
_Noreturn void exit(int);
_Noreturn void _exit(int);
char *getenv(const char *);
double strtod(const char *, char **);
float strtof(const char *, char **);
void *memcpy(void *, const void *, size_t);
void *memset(void *, int, size_t);
void *memchr(const void *, int, size_t);
int memcmp(const void *, const void *, size_t);
size_t strlen(const char *);
int strcmp(const char *, const char *);
char *strerror(int);
int fflush(FILE *);
int ferror(FILE *);
int feof(FILE *);
int setvbuf(FILE *, char *, int, size_t);
size_t fread(void *, size_t, size_t, FILE *);
size_t fwrite(const void *, size_t, size_t, FILE *);
int fputc(int, FILE *);
int fputs(const char *, FILE *);
int fprintf(FILE *, const char *, ...);
int snprintf(char *, size_t, const char *, ...);
void flockfile(FILE *);
int ftrylockfile(FILE *);
void funlockfile(FILE *);
int isatty(int);
int clock_gettime(unsigned, struct timespec *);
int nanosleep(const struct timespec *, struct timespec *);
long write(int, const void *, size_t);
int getrlimit(int, struct rlimit *);
int raise(int);
int sigaction(int, const struct sigaction *, struct sigaction *);
int sigaltstack(const stack_t *, stack_t *);
void (*signal(int, void (*)(int)))(int);
int pthread_attr_init(pthread_attr_t *);
int pthread_attr_setstacksize(pthread_attr_t *, size_t);
int pthread_attr_destroy(pthread_attr_t *);
int pthread_create(pthread_t *, const pthread_attr_t *, void *(*)(void *), void *);
int pthread_join(pthread_t, void **);
pthread_t pthread_self(void);
size_t pthread_get_stacksize_np(pthread_t);
#else
#ifndef _XOPEN_SOURCE
#define _XOPEN_SOURCE 700
#define _DARWIN_C_SOURCE 1
#endif
#ifdef PY_ARENAS
#define _DEFAULT_SOURCE 1 // for the flags of mmap
#endif
#include <errno.h>
#include <limits.h>
#include <pthread.h>
#include <signal.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/resource.h>
#include <time.h>
#include <unistd.h>
#endif

typedef struct { const uint8_t *data; int64_t len; } py_str;
typedef pthread_t py_thread;
static int py_argc;
static char **py_argv;

/* How much stack each thread may use. It takes memory only once a program needs
 * it. On macOS native.pylos also tells the linker, for the main thread. */
#define PY_STACK_SIZE ((size_t)1 << 28)
#define PY_SMALL_STACK ((size_t)1 << 23)
static size_t py_thread_stack = PY_STACK_SIZE;

/* Using up the stack raises SIGSEGV or SIGBUS with no room to handle it, so
 * each thread has a spare stack for signals. The record in front of it says
 * where the thread's own stack is, because looking that up inside a handler is
 * not safe. Sanitizers bring their own handler and report. */
typedef struct { uintptr_t top; uint64_t size; _Alignas(16) char stack[1 << 15]; } py_spare;

/* A failure, as it is written on stderr or handed to the test runner. Code
 * without optimization also knows the calls that led to it, from
 * runtime/trace.h. An optimized program that checks its use of memory (PY_SITES)
 * knows only the call into the library. When the library stops, the error names the program's line
 * that called it. */
#ifdef PY_TRACED
// GCC without optimization compiles unused static functions, but not inline ones.
#define PY_COLD static inline __attribute__((noinline, cold))
#else
#define PY_COLD static __attribute__((noinline, cold))
#endif
/* The part of a program that main or a new thread calls once it can report a stack
 * overflow. Merged into its caller, its large variables would need the stack before that. */
#define PY_INNER __attribute__((noinline))
typedef struct { const char *function, *file; int line; } py_place;
enum { PY_CALLERS = 8 };
typedef struct {
    const char *kind;
    py_str message; // can have several lines
    const char *status; // what the test runner calls it, "failed" if NULL
    py_place at;
#ifdef PY_TRACED
    py_place library, callers[PY_CALLERS];
    int count;
    bool more;
#endif
} py_failure;
#ifdef PY_TESTS
// Set by runtime/test.h. It does not return.
static void (*py_caught)(const py_failure *);
#endif

/* Everything from here to py_tell also runs in signal handlers, so it only
 * changes local memory and calls write. Only the test runner sets out. */
typedef struct py_out py_out;
static inline void py_out_str(py_out *out, py_str s);
typedef struct { py_out *out; size_t len; char text[512]; } py_note;
PY_COLD void py_note_send(py_note *note, const char *text, size_t size) {
    if (note->out) {
        py_out_str(note->out, (py_str){(const uint8_t *)text, (int64_t)size});
        return;
    }
    while (size) {
        long n = write(2, text, size);
        if (n < 0 && errno == EINTR) continue;
        if (n <= 0) break;
        text += n;
        size -= (size_t)n;
    }
}
PY_COLD void py_note_end(py_note *note) {
    py_note_send(note, note->text, note->len);
    note->len = 0;
}
PY_COLD void py_note_add(py_note *note, const char *text, size_t size) {
    if (size > sizeof(note->text) - note->len) py_note_end(note);
    if (size > sizeof(note->text)) {
        py_note_send(note, text, size);
        return;
    }
    for (size_t i = 0; i < size; ++i) note->text[note->len++] = text[i];
}
PY_COLD void py_note_say(py_note *note, const char *text) { py_note_add(note, text, strlen(text)); }
PY_COLD void py_note_number(py_note *note, uint64_t n, unsigned base) {
    char digits[24];
    size_t i = sizeof(digits);
    do digits[--i] = "0123456789abcdef"[n % base]; while (n /= base);
    py_note_add(note, digits + i, sizeof(digits) - i);
}
PY_COLD void py_note_place(py_note *note, py_place at) {
    py_note_say(note, at.file);
    py_note_say(note, ":");
    py_note_number(note, (uint64_t)at.line, 10);
}
PY_COLD void py_note_message(py_note *note, const py_failure *f) {
    py_str rest = f->message;
    py_note_say(note, f->kind);
#ifdef PY_TRACED
    if (f->library.file) {
        // The first line says what is wrong.
        while (rest.len > 0 && *rest.data != '\n') ++rest.data, --rest.len;
        py_note_add(note, (const char *)f->message.data, (size_t)(f->message.len - rest.len));
        py_note_say(note, ", in ");
        py_note_say(note, f->library.function);
        py_note_say(note, " (");
        py_note_place(note, f->library);
        py_note_say(note, ")");
    }
#endif
    py_note_add(note, (const char *)rest.data, (size_t)rest.len);
}
PY_COLD void py_note_failure(py_note *note, const py_failure *f) {
    if (f->at.file) {
        py_note_place(note, f->at);
        py_note_say(note, ": ");
    }
    py_note_message(note, f);
    py_note_say(note, "\n");
#ifdef PY_TRACED
    for (int i = 0; i < f->count; ++i) {
        py_note_say(note, i ? ", " : "  called from ");
        py_note_place(note, f->callers[i]);
        if (f->callers[i].function) {
            py_note_say(note, " in ");
            py_note_say(note, f->callers[i].function);
        }
    }
    if (f->count) py_note_say(note, f->more ? ", ...\n" : "\n");
#endif
    py_note_end(note);
}
PY_COLD void py_tell(const py_failure *f) {
    py_note note;
    note.out = NULL;
    note.len = 0;
#ifdef PY_TESTS
    if (py_caught) py_caught(f);
#endif
    py_note_failure(&note, f);
}
#ifdef PY_TRACED
static inline bool py_in_library(const char *file) {
    return file && file[0] == '<' && file[1] == 's' && file[2] == 't' && file[3] == 'd' && file[4] == '/';
}
/* Add the places that led to a failure, starting from the code at pc and the
 * frame it runs in. Nothing from high on is read. */
static void py_trace(py_failure *f, uintptr_t pc, uintptr_t frame, uintptr_t high);
static bool py_trace_signal(py_failure *f, const void *context, uintptr_t fault, uintptr_t high);
#endif

/* A handler may only make a few calls. Writing the message and leaving are
 * among them. Flushing is not, because the thread can stop halfway through
 * changing the stream. py_room makes that unlikely for the program's own
 * output. Another thread can hold the lock and never let go, so do not wait
 * long for it. Text it still holds is lost. */
static void py_flush_soon(void) {
    struct timespec pause = {0, 1000000};
    for (int i = 0; i < 100; ++i) {
        if (ftrylockfile(stdout) == 0) {
            fflush(stdout);
            break;
        }
        nanosleep(&pause, NULL);
    }
}
static py_str py_text_of(const char *text) { return (py_str){(const uint8_t *)text, (int64_t)strlen(text)}; }
static const char py_overflowed[] = "stack overflow. Look for a function that keeps calling itself or holds a large array";
static void py_fault(int number, siginfo_t *info, void *context) {
    uintptr_t at = (uintptr_t)info->si_addr;
    // Another process or raise can send these signals too. macOS reports that
    // as a fault at address zero.
#if defined(__APPLE__)
    bool sent = at == 0;
#else
    bool sent = info->si_code <= 0;
#endif
    stack_t used;
    py_failure f = {.kind = "runtime error: ", .status = "crashed"};
    bool memory = !sent && (number == SIGSEGV || number == SIGBUS), overflow = false;
#ifdef PY_TRACED
    bool own = true;
#endif
    if (sigaltstack(NULL, &used) == 0 && (used.ss_flags & SS_ONSTACK)) {
        py_spare *spare = (py_spare *)((char *)used.ss_sp - __builtin_offsetof(py_spare, stack));
        // Nothing else faults in the stack or just below it. A function with
        // large arrays can skip over the guard page.
        overflow = memory && at < spare->top && spare->size && spare->top - at < spare->size + (1 << 23);
#ifdef PY_SITES
        // Neither tells where the program was: a stack that is used up, and a signal from
        // another process, which has the code 0.
        if (!overflow && info->si_code) own = py_trace_signal(&f, context, at, spare->top);
#elif defined(PY_TRACED)
        own = py_trace_signal(&f, context, memory ? at : 0, spare->top);
#endif
    }
    (void)context;
#if defined(PY_TRACED) || defined(PY_TESTS)
    py_note text = {.out = NULL, .len = 0};
    if (overflow) {
        py_note_say(&text, py_overflowed);
    } else if (memory) {
        py_note_say(&text, "invalid memory access at 0x");
        py_note_number(&text, at, 16);
#ifdef PY_CHECKED
        // Given a pointer that is not theirs, some C libraries abort and others crash.
        if (!own) py_note_say(&text, " in C code, often for a wrong pointer or for freeing or resizing memory that is not its own");
        else
#endif
        py_note_say(&text, ". Run it with --sanitize to find the cause");
    } else if (number == SIGABRT || number == SIGTRAP) {
#ifdef PY_CHECKED
        py_note_say(&text, "stopped by the C library, often for freeing or resizing memory that is not its own, such as memory from alloc");
#else
        py_note_say(&text, "stopped by the C library, often for freeing something twice. Run it with --sanitize to find the cause");
#endif
    } else {
        py_note_say(&text, "stopped by signal ");
        py_note_number(&text, (uint64_t)number, 10);
    }
    f.message = (py_str){(const uint8_t *)text.text, (int64_t)text.len};
#else
    f.message = py_text_of(py_overflowed);
    if (overflow)
#endif
    {
#ifdef PY_TESTS
        // The test runner takes the message first, in case flushing fails.
        if (py_caught) py_caught(&f);
#endif
        py_flush_soon();
        py_tell(&f);
        if (overflow) _exit(1);
    }
    // Any other fault happens again without the handler and keeps its meaning.
    signal(number, SIG_DFL);
    if (sent || !memory) raise(number);
}
static inline void py_use_spare(py_spare *spare, void *top, uint64_t size) {
    stack_t stack;
    stack.ss_sp = spare->stack;
    stack.ss_size = sizeof(spare->stack);
    stack.ss_flags = 0;
    spare->top = (uintptr_t)top;
    // An unlimited stack has no end to recognize.
    spare->size = size >> 40 ? 0 : size;
    sigaltstack(&stack, NULL);
}
static inline void py_catch_overflow(void *top) {
#ifndef PY_SANITIZED
    static py_spare spare;
    struct sigaction action = {0};
#if defined(__APPLE__)
    py_use_spare(&spare, top, pthread_get_stacksize_np(pthread_self()));
#else
    // Linux reads the limit whenever the stack grows, so raising it helps this
    // process too, as far as the space below the stack happens to be free.
    struct rlimit limit;
    if (getrlimit(RLIMIT_STACK, &limit)) return;
    if (limit.rlim_cur < PY_STACK_SIZE && limit.rlim_cur < limit.rlim_max) {
        limit.rlim_cur = limit.rlim_max < PY_STACK_SIZE ? limit.rlim_max : PY_STACK_SIZE;
        setrlimit(RLIMIT_STACK, &limit);
        getrlimit(RLIMIT_STACK, &limit);
    }
    py_use_spare(&spare, top, limit.rlim_cur);
    // A limit on addresses with room for only a few large stacks would run out.
    if (!getrlimit(RLIMIT_AS, &limit) && limit.rlim_cur / 32 < PY_STACK_SIZE) {
        py_thread_stack = PY_SMALL_STACK;
#ifdef __GLIBC__
        // So would glibc, which sets 64 MB of addresses aside for each of the
        // first threads that allocate, 8 for each core. One heap serves them all.
        int mallopt(int, int);
        mallopt(-8 /* M_ARENA_MAX */, 1);
#endif
    }
#endif
    action.sa_sigaction = py_fault;
    action.sa_flags = SA_SIGINFO | SA_ONSTACK;
    sigaction(SIGSEGV, &action, NULL);
    sigaction(SIGBUS, &action, NULL);
#ifdef PY_TRACED
    sigaction(SIGABRT, &action, NULL);
    sigaction(SIGTRAP, &action, NULL);
    sigaction(SIGILL, &action, NULL);
#endif
#endif
}
/* A thread runs between these two. */
static inline py_spare *py_enter(void *top) {
    py_spare *spare = NULL;
#ifndef PY_SANITIZED
    spare = malloc(sizeof(*spare));
    if (spare) py_use_spare(spare, top, __atomic_load_n(&py_thread_stack, __ATOMIC_RELAXED));
#endif
    return spare;
}
#ifdef PY_ARENAS
static void py_arena_rest(void);
#endif
static inline void py_leave(py_spare *spare) {
    stack_t none = {0};
#ifdef PY_ARENAS
    py_arena_rest();
#endif
    if (!spare) return;
    none.ss_size = sizeof(spare->stack);
    none.ss_flags = SS_DISABLE;
    sigaltstack(&none, NULL);
    free(spare);
}
/* Reach further down than the C library does while it writes, so that a stack
 * overflow happens here and not halfway through changing the stream. */
static __attribute__((noinline)) void py_room(void) {
    volatile char room[4096];
    room[0] = 0;
}

static void py_start(int argc, char **argv) {
    static char buffer[1 << 16];
    // The system puts the arguments above the first frame.
    py_catch_overflow(argv);
    py_argc = argc;
    py_argv = argv;
    // A terminal keeps its line buffering, and stdbuf has made its own choice.
    if (!isatty(1) && !getenv("_STDBUF_O")) setvbuf(stdout, buffer, _IOFBF, sizeof(buffer));
}

PY_COLD _Noreturn void py_stop(py_failure *f, const char *file, int line) {
    f->at = (py_place){NULL, file, line};
#ifdef PY_TRACED
    // The program's frames end at main or at the start of a thread.
    py_trace(f, 0, (uintptr_t)__builtin_frame_address(0), ~(uintptr_t)0);
#endif
    fflush(stdout);
    py_tell(f);
    exit(1);
}
PY_COLD _Noreturn void py_fail(const char *file, int line, const char *message) {
    py_failure f = {.kind = "runtime error: ", .message = py_text_of(message)};
    py_stop(&f, file, line);
}
static _Noreturn void py_panic(py_str msg, const char *file, int line) {
    py_failure f = {.kind = "panic: ", .message = msg};
    py_stop(&f, file, line);
}
/* The end of a function that never returns, so nothing gets here unless the compiler is wrong. */
PY_COLD _Noreturn void py_returned(const char *file, int line) {
    py_fail(file, line, "a call that never returns has returned");
}
PY_COLD _Noreturn void py_bad_status(int64_t status, bool called, const char *file, int line) {
    char text[96];
    snprintf(text, sizeof(text), "exit status %lld is outside 0..=255. %s for a failure", (long long)status, called ? "Write exit(1)" : "Return 1");
    py_fail(file, line, text);
}
PY_COLD _Noreturn void py_bad_index(const char *what, int64_t i, int64_t len, const char *file, int line) {
    char text[96];
    snprintf(text, sizeof(text), "%s %lld is out of bounds for length %lld", what, (long long)i, (long long)len);
    py_fail(file, line, text);
}
PY_COLD _Noreturn void py_bad_slice(int64_t start, int64_t end, int64_t len, const char *file, int line) {
    char text[128];
    int size = snprintf(text, sizeof(text), "slice %lld..%lld ", (long long)start, (long long)end);
    if (start > end) snprintf(text + size, sizeof(text) - (size_t)size, "ends before it starts");
    else snprintf(text + size, sizeof(text) - (size_t)size, "is out of bounds for length %lld", (long long)len);
    py_fail(file, line, text);
}
/* A checked run has its own of these, in heap.c. */
#ifdef PY_CHECKED
bool py_usable(const void *p);
void *py_alloc(size_t size, int64_t count, const char *file, int line);
void *py_resize(void *old, size_t size, const char *file, int line);
void py_free(void *p, const char *file, int line);
void *py_alloc_packet(size_t size, const char *file, int line);
#define py_alloc_text(size, file, line) py_alloc(1, size, file, line)
#else
/* A program with an arena block also gets runtime/arena.h, which defines these. New
 * memory comes from the arena py_now, or from C while that is null. */
#ifdef PY_ARENAS
struct py_arena;
static _Thread_local struct py_arena *py_now;
static inline bool py_in_arena(const void *p);
static void *py_arena_take(size_t bytes, bool clear, const char *file, int line);
static inline bool py_arena_extend(struct py_arena *a, const void *p, size_t bytes);
static inline void py_free(void *p, const char *file, int line);
static inline void *py_resize(void *old, size_t size, const char *file, int line);
#else
#define py_free(p, file, line) free(p)
#define py_resize(old, size, file, line) realloc(old, size)
#endif
/* Up to this size, malloc and memset are faster than glibc's calloc, which does not
 * reuse the blocks that a thread has just freed. A larger block can come from the
 * system, already zeroed. */
#ifdef __GLIBC__
#define PY_SMALL 1024
#else
#define PY_SMALL 0
#endif
static inline void *py_clear_small(size_t bytes) {
    void *p = malloc(bytes);
    __asm__("" : "+r"(p)); // Without this, cc makes a calloc of the pair.
    return p ? memset(p, 0, bytes) : p;
}
/* A call of its own keeps programs small, and cc knows that nothing else points there. */
__attribute__((noinline, malloc)) static void *py_clear(size_t bytes) {
    return bytes <= PY_SMALL ? py_clear_small(bytes) : calloc(1, bytes);
}
static inline void *py_alloc(size_t size, int64_t count, const char *file, int line) {
    if (count < 0 || (size && (uint64_t)count > SIZE_MAX / size))
        py_fail(file, line, "invalid allocation size");
#ifdef PY_ARENAS
    if (__builtin_expect(py_now != NULL, 0)) return py_arena_take(size * (size_t)count, true, file, line);
#endif
#ifdef PY_SANITIZED
    // A sanitizer has its own allocator, where the rest gains nothing.
    void *p = calloc(count ? (size_t)count : 1, size);
#else
    size_t bytes = size * (count ? (size_t)count : 1);
    void *p = __builtin_constant_p(bytes) && bytes <= PY_SMALL ? py_clear_small(bytes) : py_clear(bytes);
#endif
    if (!p) py_fail(file, line, "out of memory");
    return p;
}
/* Room for text that is written at once, so there is no need to clear it. */
static inline void *py_alloc_text(int64_t size, const char *file, int line) {
#ifdef PY_ARENAS
    if (__builtin_expect(py_now != NULL, 0)) return py_arena_take((size_t)size, false, file, line);
#endif
    void *p = malloc(size ? (size_t)size : 1);
    if (!p) py_fail(file, line, "out of memory");
    return p;
}
/* The arguments of a new thread, which can outlive the arena that starts it. */
static inline void *py_alloc_packet(size_t size, const char *file, int line) {
#ifdef PY_ARENAS
    struct py_arena *now = py_now;
    py_now = NULL;
    void *p = py_alloc(size, 1, file, line);
    py_now = now;
    return p;
#else
    return py_alloc(size, 1, file, line);
#endif
}
#endif
/* The home of a collection that was stored in a place says where its storage belongs. One
 * with storage keeps its home. One without a home takes that of the place: the id of an
 * arena with a minus sign for a variable, and 0 for memory, where the first growth decides.
 * The minus sign tells later that this is a variable. An empty one that has a home was
 * copied from another place, and gets the home that lasts longer, which has the lower id. */
#if defined(PY_ARENAS) || defined(PY_CHECKED)
#ifdef PY_CHECKED
__attribute__((pure)) int64_t py_home_at(const int64_t *home);
#else
static inline int64_t py_home_at(const int64_t *home);
#endif
static inline void py_home_set(int64_t *home, int64_t room, int64_t place) {
    int64_t id = *home < 0 ? -*home : *home;
    if (id > 1 && !room) {
        int64_t other = place < 0 ? -place : py_home_at(home);
        if (id >= other) id = 0;
    }
    *home = !id ? place : place < 0 ? -id : id;
}
/* The same for the copy of one that lies in memory. */
static inline void py_home_from(int64_t *home, const int64_t *from) {
    if (!*home) *home = -py_home_at(from);
}
static inline int64_t py_home_kept(int64_t old) { return old < 0 ? old : 0; }
#endif
/* List.reserve calls this to grow its storage in place. Null means that it has to
 * move the items itself: always in a checked run, which has to notice old views, and when
 * there is no memory, so that the program ends at the alloc of List.reserve. */
void *py_grow(int64_t old, int64_t count, int64_t size) {
#ifndef PY_CHECKED
#ifdef PY_ARENAS
    if (py_now) {
        if (!size || count > INT64_MAX / size) return NULL;
        if (!old) return py_arena_take((size_t)(count * size), false, NULL, 0);
        return py_arena_extend(py_now, (void *)old, (size_t)(count * size)) ? (void *)old : NULL;
    }
#endif
    if (size && count <= INT64_MAX / size) return realloc((void *)old, (size_t)(count * size));
#endif
    (void)old, (void)count, (void)size;
    return NULL;
}
static inline uint64_t py_load64(const uint8_t *p) {
    uint64_t x;
    memcpy(&x, p, 8);
    return x;
}
static inline uint32_t py_load32(const uint8_t *p) {
    uint32_t x;
    memcpy(&x, p, 4);
    return x;
}
/* Short strings are compared and hashed through two loads that may overlap. */
static inline bool py_str_eq(py_str a, py_str b) {
    int64_t n = a.len;
    if (n != b.len) return false;
    const uint8_t *p = a.data, *q = b.data;
    if (n > 16) return memcmp(p, q, (size_t)n) == 0;
    if (n >= 8) return ((py_load64(p) ^ py_load64(q)) | (py_load64(p + n - 8) ^ py_load64(q + n - 8))) == 0;
    if (n >= 4) return ((py_load32(p) ^ py_load32(q)) | (py_load32(p + n - 4) ^ py_load32(q + n - 4))) == 0;
    return !n || (p[0] == q[0] && p[n / 2] == q[n / 2] && p[n - 1] == q[n - 1]);
}
/* Fold a full product so that every input bit reaches the low bits. */
static inline uint64_t py_mix(uint64_t a, uint64_t b) {
    unsigned __int128 product = (unsigned __int128)a * b;
    return (uint64_t)product ^ (uint64_t)(product >> 64);
}
static inline uint64_t py_hash_int(uint64_t x) {
    return py_mix(x ^ UINT64_C(0x2d358dccaa6c78a5), UINT64_C(0x8bb84b93962eacc9));
}
static inline uint64_t py_hash_str(py_str s) {
    const uint8_t *p = s.data;
    int64_t n = s.len;
    uint64_t h = (uint64_t)n ^ UINT64_C(0x4b33a62ed433d4a3), first = 0, last = 0;
    for (; n > 16; p += 16, n -= 16)
        h = py_mix(py_load64(p) ^ h, py_load64(p + 8) ^ UINT64_C(0x2d358dccaa6c78a5));
    if (n >= 8) {
        first = py_load64(p);
        last = py_load64(p + n - 8);
    } else if (n >= 4) {
        first = py_load32(p);
        last = py_load32(p + n - 4);
    } else if (n > 0) {
        first = (uint64_t)p[0] << 16 | (uint64_t)p[n / 2] << 8 | p[n - 1];
    }
    return py_mix(py_mix(first ^ h, last ^ UINT64_C(0x8bb84b93962eacc9)), UINT64_C(0x2d358dccaa6c78a5));
}
static inline int py_str_cmp(py_str a, py_str b) {
    size_t shared = (size_t)(a.len < b.len ? a.len : b.len);
    int order = shared ? memcmp(a.data, b.data, shared) : 0;
    return order ? order : (a.len > b.len) - (a.len < b.len);
}
/* One print call collects its text here and reaches the stream as a single
 * write, which keeps lines from different threads whole. Text that does not
 * fit holds the stream lock until the call ends. */
struct py_out {
    FILE *file;
    size_t len;
    bool locked;
    char text[256];
    /* Without a file, text that does not fit moves here. */
    uint8_t *spill;
    size_t spilled, room;
    const char *path;
    int line;
};
static inline void py_out_open(py_out *out, const char *path, int line) {
    out->file = NULL;
    out->len = out->spilled = out->room = 0;
    out->locked = true; // There is no stream to lock.
    out->spill = NULL;
    out->path = path;
    out->line = line;
}
/* Calls a write that the compiler would otherwise inline. See write_line. */
#if defined(__clang__) && __clang_major__ >= 17
#define PY_CALL [[clang::noinline]]
#else
#define PY_CALL
#endif
/* The output code says __builtin_memcpy, because some Linux distributions define
 * _FORTIFY_SOURCE, which makes memcpy a call that checks the size again. */
/* Kept out of line, so that printing a short line stays as small as it was. */
__attribute__((noinline)) static void py_out_send(py_out *out, const void *text, size_t size) {
    if (out->file) {
        py_room();
        fwrite(text, 1, size, out->file);
        return;
    }
    if (out->room - out->spilled < size) {
        out->room = 2 * (out->spilled + size);
#ifdef PY_CHECKED
        uint8_t *grown = py_resize(out->spill, out->room, out->path, out->line);
#else
        // Never from an arena, which would keep each size until it ends.
        uint8_t *grown = realloc(out->spill, out->room);
#endif
        if (!grown) py_fail(out->path, out->line, "out of memory");
        out->spill = grown;
    }
    __builtin_memcpy(out->spill + out->spilled, text, size);
    out->spilled += size;
}
static inline void py_out_room(py_out *out, size_t need) {
    if (sizeof(out->text) - out->len < need) {
        py_room();
        if (!out->locked) flockfile(out->file);
        out->locked = true;
        if (out->len) py_out_send(out, out->text, out->len);
        out->len = 0;
    }
}
static inline void py_out_str(py_out *out, py_str s) {
    if (!s.len) return;
    size_t size = (size_t)s.len;
    py_out_room(out, size);
    if (size > sizeof(out->text)) {
        py_out_send(out, s.data, size);
    } else {
        __builtin_memcpy(out->text + out->len, s.data, size);
        out->len += size;
    }
}
static inline void py_out_byte(py_out *out, char c) {
    py_out_room(out, 1);
    out->text[out->len++] = c;
}
static inline void py_out_end(py_out *out) {
    py_room();
    if (out->len) fwrite(out->text, 1, out->len, out->file);
    if (out->locked) funlockfile(out->file);
}
/* The collected text, which lasts until the next write or free(out->spill). */
static inline py_str py_out_text(py_out *out) {
    if (!out->spilled) return (py_str){(const uint8_t *)out->text, (int64_t)out->len};
    py_out_send(out, out->text, out->len);
    out->len = 0;
    return (py_str){out->spill, (int64_t)out->spilled};
}
/* The width counts characters, so it skips the later bytes of UTF-8. A negative
 * one pads after the text. Zeros go between a minus sign and the digits. */
static inline void py_out_pad(py_out *out, py_out *value, int64_t width, uint8_t fill) {
    int64_t limit = 1000000;
    if (width < -limit || width > limit) py_fail(value->path, value->line, "width outside -1000000..=1000000");
    py_str s = py_out_text(value);
    int64_t missing = width < 0 ? -width : width;
    for (int64_t i = 0; i < s.len; ++i) missing -= (s.data[i] & 0xc0) != 0x80;
    if (width > 0) {
        if (fill == '0' && s.len && s.data[0] == '-' && missing > 0) {
            py_out_byte(out, '-');
            ++s.data;
            --s.len;
        }
        for (; missing > 0; --missing) py_out_byte(out, (char)fill);
    }
    py_out_str(out, s);
    for (; missing > 0; --missing) py_out_byte(out, (char)fill);
    py_free(value->spill, value->path, value->line);
}
/* Write n backwards from end, two digits at a time, and return the first character. */
static inline char *py_digits(char *end, uint64_t n, bool neg) {
    static const char pairs[] =
        "0001020304050607080910111213141516171819"
        "2021222324252627282930313233343536373839"
        "4041424344454647484950515253545556575859"
        "6061626364656667686970717273747576777879"
        "8081828384858687888990919293949596979899";
    for (; n >= 100; n /= 100) {
        end -= 2;
        __builtin_memcpy(end, pairs + n % 100 * 2, 2);
    }
    if (n >= 10) {
        end -= 2;
        __builtin_memcpy(end, pairs + n * 2, 2);
    } else {
        *--end = (char)('0' + n);
    }
    if (neg) *--end = '-';
    return end;
}
static inline void py_out_digits(py_out *out, uint64_t n, bool neg) {
    char buf[21];
    char *start = py_digits(buf + sizeof(buf), n, neg);
    size_t size = (size_t)(buf + sizeof(buf) - start);
    py_out_room(out, size);
    __builtin_memcpy(out->text + out->len, start, size);
    out->len += size;
}
static inline void py_out_int(py_out *out, int64_t n) {
    py_out_digits(out, n < 0 ? 0 - (uint64_t)n : (uint64_t)n, n < 0);
}
static inline void py_out_bool(py_out *out, bool b) {
    py_out_str(out, b ? (py_str){(const uint8_t *)"true", 4} : (py_str){(const uint8_t *)"false", 5});
}
static inline void py_out_ptr(py_out *out, const void *p) {
    char buf[32];
    int size = snprintf(buf, sizeof(buf), "%p", p);
    py_out_str(out, (py_str){(const uint8_t *)buf, size});
}
/* A double is m * 2^e, so x * 10^places is the exact 128-bit m * 5^places
 * shifted by e + places. Common sizes need no big numbers to print exactly. */
static const uint64_t py_fives[] = {
    1, 5, 25, 125, 625, 3125, 15625, 78125, 390625, 1953125, 9765625, 48828125, 244140625, 1220703125,
    6103515625, 30517578125, 152587890625, 762939453125, 3814697265625, 19073486328125, 95367431640625,
    476837158203125, 2384185791015625, 11920928955078125, 59604644775390625, 298023223876953125,
    1490116119384765625, 7450580596923828125};
typedef struct { uint64_t m; int e; bool neg; } py_parts;
static inline py_parts py_split(double x) {
    uint64_t bits;
    memcpy(&bits, &x, 8);
    int power = (int)(bits >> 52 & 2047);
    uint64_t m = bits & (UINT64_C(1) << 52) - 1;
    return (py_parts){power ? m | UINT64_C(1) << 52 : m, (power ? power : 1) - 1075, bits >> 63};
}
/* The nearest integer to m * 2^e * 10^places, ties to even. It has to fit. */
static inline uint64_t py_scale(uint64_t m, int e, int places) {
    unsigned __int128 product = (unsigned __int128)m * py_fives[places], half;
    int shift = -(e + places);
    if (shift <= 0) return (uint64_t)product << -shift;
    if (shift > 117) return 0;
    uint64_t n = (uint64_t)(product >> shift);
    product -= (unsigned __int128)n << shift;
    half = (unsigned __int128)1 << (shift - 1);
    return n + (product > half || (product == half && (n & 1)));
}
/* Write n / 10^places backwards from end and return the first character. */
static inline char *py_decimal(char *end, uint64_t n, int places, bool neg) {
    if (places) {
        for (; places; --places, n /= 10) *--end = (char)('0' + n % 10);
        *--end = '.';
    }
    do *--end = (char)('0' + n % 10); while (n /= 10);
    if (neg) *--end = '-';
    return end;
}
/* Whether n / 10^places reads back as m * 2^e. It has to be closer than half
 * the distance to the next value, which is shorter below a power of two. */
static inline bool py_reads_back(uint64_t n, int places, uint64_t m, int e, bool shorter) {
    unsigned __int128 exact = (unsigned __int128)m * py_fives[places], given = n;
    int shift = -(e + places);
    if (shift <= 0) return true;
    given <<= shift;
    if (given >= exact) return (given - exact) * 2 <= py_fives[places];
    return (exact - given) * (shorter ? 4 : 2) <= py_fives[places];
}
// Add digits until the text reads back as the same value at its own width.
static inline void py_out_float(py_out *out, double x, bool narrow) {
    char buf[32];
    int size = 0, digits = narrow ? 6 : 15, last = narrow ? 9 : 17;
    double positive = x < 0 ? -x : x, limit = narrow ? 1e6 : 1e15;
    py_parts parts = py_split(x);
    if (positive < limit && positive == (double)(int64_t)positive) {
        py_out_digits(out, (uint64_t)positive, parts.neg);
        return;
    }
    if (positive >= 1e-4 && positive < limit) {
        int before = positive >= 0.1 ? 0 : positive >= 0.01 ? -1 : positive >= 0.001 ? -2 : -3;
        for (uint64_t ten = 1; (uint64_t)positive >= ten; ten *= 10) ++before;
        int unused = narrow ? 29 : 0, places = digits - before;
        uint64_t m = parts.m >> unused, n;
        int e = parts.e + unused;
        for (;; ++digits, ++places) {
            n = py_scale(m, e, places);
            if (digits == last || py_reads_back(n, places, m, e, m == UINT64_C(1) << (52 - unused))) break;
        }
        for (; places && n % 10 == 0; --places) n /= 10;
        char *start = py_decimal(buf + sizeof(buf), n, places, parts.neg);
        py_out_str(out, (py_str){(const uint8_t *)start, buf + sizeof(buf) - start});
        return;
    }
    // The sign of a NaN depends on the C compiler.
    if (x != x) {
        py_out_str(out, (py_str){(const uint8_t *)"nan", 3});
        return;
    }
    for (; digits <= last; ++digits) {
        size = snprintf(buf, sizeof(buf), "%.*g", digits, x);
        if (narrow ? strtof(buf, NULL) == (float)x : strtod(buf, NULL) == x) break;
    }
    py_out_str(out, (py_str){(const uint8_t *)buf, size});
}
/* The text of a failed assertion. It is on the heap to keep the frames of
 * functions small, and nothing in it runs unless the condition is false. */
PY_COLD py_out *py_claim_open(void) {
    py_out *out = malloc(sizeof(*out));
    if (!out) py_fail("assert", 0, "out of memory");
    py_out_open(out, "assert", 0);
    py_out_str(out, py_text_of("assertion failed: "));
    return out;
}
/* Write a string the way a program would, and only the part that matters. */
PY_COLD void py_show_part(py_out *out, py_str s, int64_t start, int64_t end) {
    if (start) py_out_str(out, py_text_of("..."));
    py_out_byte(out, '"');
    for (int64_t i = start; i < end; ++i) {
        uint8_t c = s.data[i];
        const char *plain = "\n\r\t\0\\\"", *named = "nrt0\\\"", *found = memchr(plain, c, 6);
        if (found) {
            py_out_byte(out, '\\');
            py_out_byte(out, named[found - plain]);
        } else if (c < 32 || c == 127) {
            char hex[8];
            py_out_str(out, (py_str){(const uint8_t *)hex, snprintf(hex, sizeof(hex), "\\x%02x", c)});
        } else {
            py_out_byte(out, (char)c);
        }
    }
    py_out_byte(out, '"');
    if (end < s.len) py_out_str(out, py_text_of("..."));
}
enum { PY_SHOWN = 120 };
PY_COLD void py_show_str(py_out *out, py_str s) {
    int64_t end = s.len < PY_SHOWN ? s.len : PY_SHOWN;
    while (end < s.len && end > 0 && (s.data[end] & 0xc0) == 0x80) --end;
    py_show_part(out, s, 0, end);
}
PY_COLD void py_claim_value(py_out *out, const char *before, py_str name) {
    py_out_str(out, py_text_of(before));
    py_out_str(out, name);
    py_out_str(out, py_text_of(" = "));
}
/* How a library function reads its first argument s: up to a zero byte, or, if s is long
 * enough to hold the other text, its start or end, all up to where it found the other, or
 * all places where the other could start. */
enum { PY_READ_NAME, PY_READ_START, PY_READ_END, PY_READ_FOUND, PY_READ_SEARCHED };
/* The end of the first part in s, which is there. A comparison at each place could take minutes
 * in a repetitive text, so compare a remainder that takes each byte once, and then the bytes. */
PY_COLD int64_t py_found_end(py_str s, py_str part) {
    const uint64_t prime = 2147483629;
    uint64_t wanted = 0, seen = 0, first = 1;
    for (int64_t i = 0; i < part.len; ++i) {
        wanted = (wanted * 256 + part.data[i]) % prime;
        seen = (seen * 256 + s.data[i]) % prime;
        if (i) first = first * 256 % prime;
    }
    int64_t end = part.len;
    while (part.len && end < s.len && (seen != wanted || memcmp(s.data + end - part.len, part.data, (size_t)part.len) != 0)) {
        seen = ((seen + (prime - first) * s.data[end - part.len]) % prime * 256 + s.data[end]) % prime;
        ++end;
    }
    return end;
}
/* Write the name of s and what was read of it. If nothing was, the lengths gave the answer. */
PY_COLD void py_claim_read(py_out *out, const char *before, py_str name, py_str s, py_str part, py_str part_name, int read) {
    int64_t start = 0, end = s.len;
    if (read != PY_READ_NAME && s.len < part.len) {
        char digits[24];
        py_out_str(out, py_text_of(before));
        for (int side = 0; side < (part_name.len ? 2 : 1); ++side) {
            py_out_str(out, py_text_of(side ? ", len(" : "len("));
            py_out_str(out, side ? part_name : name);
            py_out_str(out, py_text_of(") = "));
            int size = snprintf(digits, sizeof(digits), "%lld", (long long)(side ? part.len : s.len));
            py_out_str(out, (py_str){(const uint8_t *)digits, size});
        }
        return;
    }
    if (read == PY_READ_NAME) {
        const uint8_t *zero = s.len ? memchr(s.data, 0, (size_t)s.len) : NULL;
        if (zero) end = zero - s.data + 1;
    } else if (read == PY_READ_START) {
        end = part.len;
    } else if (read == PY_READ_END) {
        start = s.len - part.len;
    } else if (read == PY_READ_SEARCHED) {
        end = s.len - part.len + 1;
    } else {
        end = py_found_end(s, part);
    }
    // The end of what a search read or of a suffix matters most, otherwise the start.
    if (end - start > PY_SHOWN) {
        if (read == PY_READ_END || read == PY_READ_FOUND) start = end - PY_SHOWN;
        else end = start + PY_SHOWN;
    }
    // Leave out a character that is cut. A byte that was not read does not say that it is.
    while (start && start < end && (s.data[start] & 0xc0) == 0x80) ++start;
    int64_t last = end;
    while (last > start && end - last < 3 && (s.data[last - 1] & 0xc0) == 0x80) --last;
    if (end < s.len && last > start) {
        uint8_t lead = s.data[last - 1];
        if (end - last + 1 < (lead >= 0xf0 ? 4 : lead >= 0xe0 ? 3 : lead >= 0xc0 ? 2 : 1)) end = last - 1;
    }
    py_claim_value(out, before, name);
    py_show_part(out, s, start, end);
}
// Both sides of a comparison follow its source.
PY_COLD void py_claim_strings(py_out *out, py_str a, const char *op, py_str b) {
    int64_t same = 0, start, short_end = a.len < b.len ? a.len : b.len;
    py_out_str(out, py_text_of(" ("));
    if (a.len <= PY_SHOWN && b.len <= PY_SHOWN) {
        py_show_str(out, a);
        py_out_str(out, py_text_of(op));
        py_show_str(out, b);
        py_out_byte(out, ')');
        return;
    }
    // Long strings that are nearly equal differ somewhere in the middle.
    while (same < short_end && a.data[same] == b.data[same]) ++same;
    start = same > PY_SHOWN / 4 ? same - PY_SHOWN / 4 : 0;
    while (start && start < short_end && (a.data[start] & 0xc0) == 0x80) --start;
    for (int side = 0; side < 2; ++side) {
        py_str s = side ? b : a;
        int64_t end = start + PY_SHOWN < s.len ? start + PY_SHOWN : s.len;
        while (end < s.len && end > start && (s.data[end] & 0xc0) == 0x80) --end;
        if (side) py_out_str(out, py_text_of(op));
        py_show_part(out, s, start, end);
    }
    py_out_byte(out, ')');
    char note[128];
    int size = snprintf(note, sizeof(note), ". They differ from byte %lld on, and have %lld and %lld bytes",
                        (long long)same, (long long)a.len, (long long)b.len);
    if (same < a.len || same < b.len) py_out_str(out, (py_str){(const uint8_t *)note, size});
}
PY_COLD _Noreturn void py_claim_fail(py_out *out, const char *file, int line) {
    py_failure f = {.kind = "runtime error: ", .message = py_out_text(out)};
    py_stop(&f, file, line);
}
#ifdef PY_SANITIZED
// The sanitizer's search for leaks takes any word on the stack that points to a
// block for a use of it. It also reads what finished calls left below the ones
// still running, as far down as its own calls go, and a pointer left there hid
// the leak. Nothing below this call is in use, so it can be cleared.
__attribute__((noinline, no_sanitize("address"))) static void py_forget_calls(void) {
    volatile uintptr_t left[1 << 13];
    for (size_t i = 0; i < sizeof(left) / sizeof(*left); ++i) left[i] = 0;
}
#endif
// A short fwrite can set the error flag before the final flush. A small
// buffered write can instead fail only at exit. Check both before success.
static inline int py_finish(int status) {
#ifdef PY_SANITIZED
    py_forget_calls();
#endif
    if (fflush(stdout) == EOF || ferror(stdout)) {
        fputs("cannot write standard output\n", stderr);
        return status ? status : 1;
    }
    return status;
}
static inline void py_status(int64_t status, bool called, const char *file, int line) {
    if ((uint64_t)status > 255) py_bad_status(status, called, file, line);
}
static inline py_str py_arg_or(int64_t i, py_str other) {
    if (i < 0 || i >= py_argc - 1) return other;
    const char *s = py_argv[i + 1];
    return (py_str){(const uint8_t *)s, (int64_t)strlen(s)};
}
static inline py_str py_arg(int64_t i, const char *file, int line) {
    if (i < 0 || i >= py_argc - 1) py_bad_index("argument", i, py_argc - 1, file, line);
    return py_arg_or(i, (py_str){0});
}
/* The text of one byte, which nobody has to free. */
static inline py_str py_char(uint8_t c) {
#define PY_4(n) n, n + 1, n + 2, n + 3
#define PY_32(n) PY_4(n), PY_4(n + 4), PY_4(n + 8), PY_4(n + 12), PY_4(n + 16), PY_4(n + 20), PY_4(n + 24), PY_4(n + 28)
    static const uint8_t bytes[256] = {PY_32(0), PY_32(32), PY_32(64), PY_32(96), PY_32(128), PY_32(160), PY_32(192), PY_32(224)};
#undef PY_32
#undef PY_4
    return (py_str){&bytes[c], 1};
}
static inline py_str py_concat(py_str a, py_str b, const char *file, int line) {
    if (a.len > INT64_MAX - b.len) py_fail(file, line, "string too long");
    uint8_t *buf = py_alloc_text(a.len + b.len, file, line);
    if (a.len) memcpy(buf, a.data, (size_t)a.len);
    if (b.len) memcpy(buf + a.len, b.data, (size_t)b.len);
    return (py_str){buf, a.len + b.len};
}
static inline py_str py_copy(const char *start, const char *end, const char *file, int line) {
    char *buf = py_alloc_text(end - start + 1, file, line);
    memcpy(buf, start, (size_t)(end - start));
    buf[end - start] = 0;
    return (py_str){(uint8_t *)buf, end - start};
}
/* The longest result has a sign, 309 digits, a point and 100 places. */
#define PY_FIXED 416
static inline py_str py_fixed(char *buf, double x, int64_t places, const char *file, int line) {
    if (places < 0 || places > 100) py_fail(file, line, "decimal places outside 0..=100");
    py_parts parts = py_split(x);
    if (places < 28 && (x < 0 ? -x : x) * ((double)py_fives[places] * (double)(1 << places)) < 1e19) {
        char *end = buf + PY_FIXED;
        char *start = py_decimal(end, py_scale(parts.m, parts.e, (int)places), (int)places, parts.neg);
        return (py_str){(const uint8_t *)start, end - start};
    }
    if (x != x) return (py_str){(const uint8_t *)"nan", 3};
    return (py_str){(const uint8_t *)buf, snprintf(buf, PY_FIXED, "%.*f", (int)places, x)};
}
static inline void py_out_fixed(py_out *out, double x, int64_t places, const char *file, int line) {
    char buf[PY_FIXED];
    py_out_str(out, py_fixed(buf, x, places, file, line));
}
/* One int alone needs no py_out. The text is in buf. */
static inline py_str py_int_text(char buf[24], int64_t n) {
    char *end = buf + 24;
    char *start = py_digits(end, n < 0 ? 0 - (uint64_t)n : (uint64_t)n, n < 0);
    return (py_str){(const uint8_t *)start, end - start};
}
static inline py_str py_concat_int(int64_t n, const char *file, int line) {
    char buf[24];
    py_str s = py_int_text(buf, n);
    return py_copy((const char *)s.data, (const char *)s.data + s.len, file, line);
}
/* Text on the heap already belongs to the caller. */
static inline py_str py_out_take(py_out *out) {
    py_str s = py_out_text(out);
#ifdef PY_ARENAS
    if (out->spill && py_now) {
        uint8_t *own = memcpy(py_alloc_text(s.len, out->path, out->line), s.data, (size_t)s.len);
        free(out->spill);
        return (py_str){own, s.len};
    }
#endif
    if (out->spill) {
        uint8_t *fit = py_resize(out->spill, (size_t)s.len, out->path, out->line);
        return (py_str){fit ? fit : s.data, s.len};
    }
    return py_copy(out->text, out->text + s.len, out->path, out->line);
}
static py_str py_read(FILE *in, const char *file, int line) {
    size_t n = 0, cap = 8192;
    uint8_t *buf = py_alloc(1, cap, file, line);
    for (;;) {
        n += fread(buf + n, 1, cap - n, in);
        if (ferror(in)) py_fail(file, line, "read failed");
        if (feof(in)) break;
        if (n == cap) {
            if (cap > INT64_MAX / 2) py_fail(file, line, "input too large");
            size_t next = cap * 2;
            uint8_t *grown = py_resize(buf, next, file, line);
            if (!grown) {
                py_free(buf, file, line);
                py_fail(file, line, "out of memory");
            }
            buf = grown;
            cap = next;
        }
    }
    return (py_str){buf, (int64_t)n};
}
#ifdef PY_FOLDERS
/* Only a program that imports std/io lists folders. A struct dirent differs between
 * systems, so this part is in C. The names follow the list in the same memory. */
#if defined(__APPLE__) && defined(__clang__) && !defined(PY_ASAN)
struct dirent { uint64_t ino, next; uint16_t size, len; uint8_t kind; char d_name[1024]; };
int scandir(const char *, struct dirent ***, int (*)(const struct dirent *), int (*)(const struct dirent **, const struct dirent **))
#ifdef __x86_64__
    __asm__("_scandir$INODE64")
#endif
    ;
#else
#include <dirent.h>
#endif
static int py_folder_keep(const struct dirent *e) { return strcmp(e->d_name, ".") && strcmp(e->d_name, ".."); }
static int py_folder_order(const struct dirent **a, const struct dirent **b) { return strcmp((*a)->d_name, (*b)->d_name); }
py_str *py_folder(const char *path, int64_t *count) {
    struct dirent **found;
    int n = scandir(path, &found, py_folder_keep, py_folder_order);
    if (n < 0) return NULL;
    size_t size = 1;
    for (int i = 0; i < n; i++) size += sizeof(py_str) + strlen(found[i]->d_name);
    py_str *names = py_alloc(1, (int64_t)size, "<std/io>", 0);
    uint8_t *text = (uint8_t *)(names + n);
    for (int i = 0; i < n; i++) {
        size_t len = strlen(found[i]->d_name);
        names[i] = (py_str){memcpy(text, found[i]->d_name, len), (int64_t)len};
        text += len;
        free(found[i]);
    }
    free(found);
    *count = n;
    return names;
}
#endif
static inline double py_time(void) {
    struct timespec t;
    if (clock_gettime(CLOCK_MONOTONIC, &t)) py_fail("time", 0, "clock failed");
    return (double)t.tv_sec + (double)t.tv_nsec / 1e9;
}
static inline void py_sleep(double seconds, const char *file, int line) {
    if (!(seconds >= 0.0 && seconds < 0x1p63)) py_fail(file, line, "invalid sleep duration");
    time_t whole = (time_t)seconds;
    struct timespec t = {whole, (long)((seconds - (double)whole) * 1e9)};
    while (nanosleep(&t, &t)) if (errno != EINTR) py_fail(file, line, "sleep failed");
}
#if defined(__linux__) && defined(__GLIBC__) && !defined(__UCLIBC__)
/* A thread is what the system calls it, so that C and the program mean the same by it. The
 * system uses that value again for a later thread as soon as pthread_join has returned. To
 * report a second join, join waits for the end of a thread by itself, and pthread_join comes
 * later: PY_THREADS_KEPT joined threads are kept, and for as long nobody gets their value. Each holds
 * some 30 KB, and the addresses of its stack. This needs a way to tell a new thread of C from
 * an old one of the same value, so only a system with one has it. */
#ifndef PY_THREADS_KEPT
#if defined(PY_TRACED) || defined(PY_CHECKED) || defined(PY_SANITIZED)
#define PY_THREADS_KEPT 256
#else
#define PY_THREADS_KEPT 64
#endif
#endif
enum { PY_FEW_THREADS = 64 };
typedef struct py_running {
    pthread_t thread;
    struct py_running *next; // with the same hash
    struct py_running *later; // joined after this one
    void *(*fn)(void *), *arg;
    pthread_mutex_t lock; // for over
    pthread_cond_t ended;
    clockid_t clock; // no other thread alive has it
    int uses; // by spawn, and by the table
    int rounds;
    bool over, listed, joined;
} py_running;
static struct {
    py_running *few[PY_FEW_THREADS], **slots, *first, *last; // first and last of those that are kept
    size_t len, room, kept, most;
    pthread_key_t key;
    char lock, ready; // ready is 1, or 2 when there is no key
} py_threads_run;
static void py_threads_lock(void) {
    while (__atomic_test_and_set(&py_threads_run.lock, __ATOMIC_ACQUIRE)) nanosleep(&(struct timespec){0, 1000}, NULL);
}
static void py_threads_unlock(void) { __atomic_clear(&py_threads_run.lock, __ATOMIC_RELEASE); }
/* The functions up to py_thread_list need the lock. This one finds where a thread is, or would be. */
static inline py_running **py_thread_at(pthread_t t) {
    size_t hash = (size_t)((uint64_t)(uintptr_t)t * UINT64_C(0x9e3779b97f4a7c15) >> 32);
    py_running **at = &py_threads_run.slots[hash & (py_threads_run.room - 1)];
    while (*at && (*at)->thread != t) at = &(*at)->next;
    return at;
}
static inline void py_thread_unlist(py_running **at) {
    py_running *r = *at;
    *at = r->next;
    --py_threads_run.len;
    if (--r->uses == 0) free(r);
}
static inline void py_thread_list(py_running *r, pthread_t t) {
    if (r->listed) return;
    r->listed = true;
    r->thread = t;
    if (py_threads_run.len == py_threads_run.room) {
        size_t room = py_threads_run.room, more = room * 2;
        py_running **old = py_threads_run.slots, **slots = calloc(more, sizeof(*slots));
        // Without the memory it is slower.
        if (slots) {
            py_threads_run.slots = slots;
            py_threads_run.room = more;
            for (size_t i = 0; i < room; ++i) {
                for (py_running *one = old[i], *next; one; one = next) {
                    next = one->next;
                    one->next = NULL;
                    *py_thread_at(one->thread) = one;
                }
            }
            if (old != py_threads_run.few) free(old);
        }
    }
    py_running **at = py_thread_at(t);
    // C joined or detached the thread that had this value, which has ended.
    if (*at) py_thread_unlist(at), at = py_thread_at(t);
    r->next = NULL;
    *at = r;
    ++py_threads_run.len;
    ++r->uses;
}
/* Give back what is kept beyond so many, first those that were joined first. These threads
 * have ended, or are about to. Until then they use what the table has on them. */
static inline bool py_release_threads(size_t most) {
    bool any = false;
    for (;;) {
        py_threads_lock();
        py_running *r = py_threads_run.kept > most ? py_threads_run.first : NULL;
        if (r) {
            py_threads_run.first = r->later;
            if (!r->later) py_threads_run.last = NULL;
            --py_threads_run.kept;
            ++r->uses;
            py_thread_unlist(py_thread_at(r->thread));
        } else if (!py_threads_run.len && py_threads_run.slots != py_threads_run.few) {
            free(py_threads_run.slots);
            py_threads_run.slots = py_threads_run.few;
            py_threads_run.room = PY_FEW_THREADS;
        }
        py_threads_unlock();
        if (!r) return any;
        pthread_join(r->thread, NULL);
        any = true;
        py_threads_lock();
        if (--r->uses == 0) free(r);
        py_threads_unlock();
    }
}
static void py_release_all(void) { py_release_threads(0); }
/* Only the thread that called fork is in the new process. */
static void py_threads_forget(void) {
    memset(py_threads_run.slots, 0, py_threads_run.room * sizeof(*py_threads_run.slots));
    py_threads_run.first = py_threads_run.last = NULL;
    py_threads_run.len = py_threads_run.kept = 0;
    py_threads_unlock();
}
/* The end of a thread, also of one that C ended. A join promises that what C does at the end
 * of a thread is done too, so let the destructors of others go first. A sanitizer needs the
 * last of the four rounds. */
static void py_thread_over(void *raw) {
    py_running *r = raw;
    if (++r->rounds < 3 && !pthread_setspecific(py_threads_run.key, r)) return;
    pthread_mutex_lock(&r->lock);
    r->over = true;
    pthread_mutex_unlock(&r->lock);
    pthread_cond_signal(&r->ended);
}
static void *py_thread_starts(void *raw) {
    py_running *r = raw;
    void *(*fn)(void *) = r->fn, *arg = r->arg;
    pthread_setspecific(py_threads_run.key, r);
    pthread_getcpuclockid(pthread_self(), &r->clock);
    py_threads_lock();
    py_thread_list(r, pthread_self());
    py_threads_unlock();
    return fn(arg);
}
/* What the table keeps for a new thread. Without it the thread runs all the same. */
static inline py_running *py_thread_new(void *(*fn)(void *), void *arg) {
    py_threads_lock();
    if (!py_threads_run.ready) {
        py_threads_run.ready = 2;
        if (!pthread_key_create(&py_threads_run.key, py_thread_over)) {
            py_threads_run.slots = py_threads_run.few;
            py_threads_run.room = PY_FEW_THREADS;
            py_threads_run.most = PY_THREADS_KEPT;
#ifndef PY_SANITIZED
            // Under a limit on addresses, leave nearly all of them to the program.
            struct rlimit limit;
            if (!getrlimit(RLIMIT_AS, &limit) && limit.rlim_cur / PY_STACK_SIZE / 32 < PY_THREADS_KEPT) {
                py_threads_run.most = (size_t)(limit.rlim_cur / 32 / __atomic_load_n(&py_thread_stack, __ATOMIC_RELAXED));
                if (py_threads_run.most > PY_THREADS_KEPT) py_threads_run.most = PY_THREADS_KEPT;
            }
#endif
            if (!pthread_atfork(py_threads_lock, py_threads_unlock, py_threads_forget) && !atexit(py_release_all)) py_threads_run.ready = 1;
        }
    }
    bool ready = py_threads_run.ready == 1;
    py_threads_unlock();
    py_running *r = ready ? calloc(1, sizeof(*r)) : NULL;
    if (!r) return NULL;
    pthread_mutex_init(&r->lock, NULL);
    pthread_cond_init(&r->ended, NULL);
    r->uses = 1;
    r->fn = fn;
    r->arg = arg;
    return r;
}
static inline py_thread py_spawn(void *(*fn)(void *), void *arg, const char *file, int line) {
    pthread_t t;
    pthread_attr_t attributes;
    py_running *r = py_thread_new(fn, arg);
    if (r) fn = py_thread_starts, arg = r;
    int error = pthread_attr_init(&attributes);
    if (!error) {
        pthread_attr_setstacksize(&attributes, __atomic_load_n(&py_thread_stack, __ATOMIC_RELAXED));
        error = pthread_create(&t, &attributes, fn, arg);
        // The threads that are kept may be what is in the way.
        if (error && r && py_release_threads(0)) error = pthread_create(&t, &attributes, fn, arg);
        if (error) {
            // A limit on address space can leave room for smaller stacks only.
            __atomic_store_n(&py_thread_stack, PY_SMALL_STACK, __ATOMIC_RELAXED);
            pthread_attr_setstacksize(&attributes, PY_SMALL_STACK);
            error = pthread_create(&t, &attributes, fn, arg);
        }
        pthread_attr_destroy(&attributes);
    }
    if (error) {
        char text[160];
        free(r);
        snprintf(text, sizeof(text), "cannot start a thread: %s", strerror(error));
        py_fail(file, line, text);
    }
    if (r) {
        // The thread lists itself too, for it may tell others its name before this.
        py_threads_lock();
        py_thread_list(r, t);
        if (--r->uses == 0) free(r);
        py_threads_unlock();
    }
    return t;
}
static const char py_joined_before[] = "the thread was joined before. Join each one once";
/* The value points into the stack of the thread, which goes back to the system after the
 * join. Looking there again would end the program without a word. */
static inline bool py_thread_gone(pthread_t t) {
    uintptr_t page = (uintptr_t)t & -(uintptr_t)sysconf(_SC_PAGESIZE);
    return msync((void *)page, 1, MS_ASYNC) && errno == ENOMEM;
}
static inline void py_join(py_thread t, const char *file, int line) {
    if (!t) py_fail(file, line, "this thread was never started. Join what spawn returned");
    // A sanitizer ends the program in its own words here.
    if (t == pthread_self()) py_fail(file, line, "Resource deadlock avoided");
    py_running *r = NULL;
    bool before = false;
    py_threads_lock();
    if (py_threads_run.room) r = *py_thread_at(t);
    if (r) before = r->joined, r->joined = true;
    py_threads_unlock();
    if (before) py_fail(file, line, py_joined_before);
    int error = 0;
    if (r) {
        pthread_mutex_lock(&r->lock);
        // As long as this has the lock the thread does not end, so nothing is joined here.
        // It says whether C has detached the thread, or is in a join of it.
        extern int py_timed_join(pthread_t, void **, const struct timespec *) __asm__("pthread_timedjoin_np");
        if (!r->over) error = py_timed_join(t, NULL, &(struct timespec){0, 0});
        if (error == ETIMEDOUT) error = 0;
        while (!error && !r->over) pthread_cond_wait(&r->ended, &r->lock);
        pthread_mutex_unlock(&r->lock);
        if (error) py_fail(file, line, strerror(error));
    }
    if (py_thread_gone(t)) py_fail(file, line, py_joined_before);
    // C joined or detached the thread that spawn started, and has another one of that name.
    clockid_t clock;
    if (r && !pthread_getcpuclockid(t, &clock) && clock != r->clock) {
        py_threads_lock();
        py_thread_unlist(py_thread_at(t));
        py_threads_unlock();
        r = NULL;
    }
    if (!r) {
        error = pthread_join(t, NULL);
        if (error) py_fail(file, line, error == ESRCH ? py_joined_before : strerror(error));
        return;
    }
    py_threads_lock();
    if (py_threads_run.last) py_threads_run.last->later = r;
    else py_threads_run.first = r;
    py_threads_run.last = r;
    ++py_threads_run.kept;
    size_t most = py_threads_run.most;
    py_threads_unlock();
    py_release_threads(most);
}
#else
#ifdef PY_SANITIZED
// A sanitizer ends the program in its own words when a thread is joined a second
// time, before pthread_join can answer. These are the threads not yet joined.
static struct {
    pthread_t *threads;
    size_t len, room;
    char lock;
} py_unjoined;
// Adds a thread, or takes one out and says whether it was there.
static bool py_unjoined_change(pthread_t t, bool add) {
    bool found = false, grown = true;
    while (__atomic_test_and_set(&py_unjoined.lock, __ATOMIC_ACQUIRE)) nanosleep(&(struct timespec){0, 1000}, NULL);
    if (add) {
        if (py_unjoined.len == py_unjoined.room) {
            size_t room = py_unjoined.room ? py_unjoined.room * 2 : 16;
            pthread_t *threads = realloc(py_unjoined.threads, room * sizeof(*threads));
            grown = threads != NULL;
            if (grown) py_unjoined.threads = threads, py_unjoined.room = room;
        }
        if (grown) py_unjoined.threads[py_unjoined.len++] = t;
    } else {
        for (size_t i = py_unjoined.len; i-- > 0 && !found;) {
            found = py_unjoined.threads[i] == t;
            if (found) py_unjoined.threads[i] = py_unjoined.threads[--py_unjoined.len];
        }
    }
    __atomic_clear(&py_unjoined.lock, __ATOMIC_RELEASE);
    return add ? grown : found;
}
#endif
static inline py_thread py_spawn(void *(*fn)(void *), void *arg, const char *file, int line) {
    pthread_t t;
    pthread_attr_t attributes;
    int error = pthread_attr_init(&attributes);
    if (!error) {
        pthread_attr_setstacksize(&attributes, __atomic_load_n(&py_thread_stack, __ATOMIC_RELAXED));
        error = pthread_create(&t, &attributes, fn, arg);
        if (error) {
            // A limit on address space can leave room for smaller stacks only.
            __atomic_store_n(&py_thread_stack, PY_SMALL_STACK, __ATOMIC_RELAXED);
            pthread_attr_setstacksize(&attributes, PY_SMALL_STACK);
            error = pthread_create(&t, &attributes, fn, arg);
        }
        pthread_attr_destroy(&attributes);
    }
    if (error) {
        char text[160];
        snprintf(text, sizeof(text), "cannot start a thread: %s", strerror(error));
        py_fail(file, line, text);
    }
#ifdef PY_SANITIZED
    if (!py_unjoined_change(t, true)) py_fail(file, line, "out of memory");
#endif
    return t;
}
static inline void py_join(py_thread t, const char *file, int line) {
    if (!t) py_fail(file, line, "this thread was never started. Join what spawn returned");
#if defined(PY_SANITIZED)
    int error = py_unjoined_change(t, false) ? pthread_join(t, NULL) : ESRCH;
#elif defined(__linux__)
    // The handle points into the thread's stack, which goes back to the system
    // after the first join. Looking there again would end the program without a word.
    uintptr_t page = (uintptr_t)t & -(uintptr_t)sysconf(_SC_PAGESIZE);
    int error = msync((void *)page, 1, MS_ASYNC) && errno == ENOMEM ? ESRCH : pthread_join(t, NULL);
#else
    int error = pthread_join(t, NULL);
#endif
    if (error) py_fail(file, line, error == ESRCH ? "the thread was joined before. Join each one once" : strerror(error));
}
#endif
/* Checks used by generated code. */
#if defined(__APPLE__)
#define PY_SYMBOL "_"
#else
#define PY_SYMBOL ""
#endif
_Static_assert(sizeof(void *) == 8, "Pylos requires a 64-bit target");
static inline void py_nonnull(const void *p, const char *file, int line) {
    if (!p) py_fail(file, line, "null pointer");
}

static inline int64_t py_index(int64_t i, int64_t len, const char *file, int line) {
    if ((uint64_t)i >= (uint64_t)len) py_bad_index("index", i, len, file, line);
    return i;
}
/* Whether i + offset is an index for each i from low up to high. */
static inline bool py_fits(int64_t low, int64_t high, int64_t offset, int64_t len) {
    int64_t first, end;
    return !__builtin_add_overflow(low, offset, &first) && !__builtin_add_overflow(high, offset, &end) && first >= 0 && end <= len;
}
static inline void py_bounds(int64_t start, int64_t end, int64_t len, const char *file, int line) {
    if (start < 0 || end < start || end > len) py_bad_slice(start, end, len, file, line);
}
