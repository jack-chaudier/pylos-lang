/* What a checked program needs to know of its heap, which is in heap.c. The
 * driver compiles that file once and links the object into each program. */
#ifdef PY_HEAP
#define _GNU_SOURCE 1
#define _DARWIN_C_SOURCE 1
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <time.h>
typedef struct { const uint8_t *data; int64_t len; } py_str;
typedef struct { const char *function, *file; int line; } py_place;
#endif

#ifdef PY_THREADS
#define PY_OWN _Thread_local
#else
#define PY_OWN
#endif
/* Each of these two leads to a pair of places: the line of the part of a statement that does
 * it, and the line that the statement starts on or its arm of a match. A program without
 * optimization knows only the second where a signal or an error in the library stops it. */
/* The program's latest call into the library, for reports of what it did there. */
extern PY_OWN const py_place *py_here;
/* Where it last called C or reached for memory outside of the heap, for reports of a signal.
 * Only optimized programs keep it. See PY_SITES in trace.h. */
extern PY_OWN const py_place *py_site;
/* Nothing in C orders the store of it and an access through a pointer of the program: a
 * compiler that finds out that the two are different memory may swap them. So where a check
 * lets a pointer pass that it knows nothing of, both this pointer and the address of py_site
 * come out of an asm, and the program's access uses that pointer. To the compiler the asm
 * could have given any two addresses, also the same one. So it has to keep the access behind
 * the store, and a later store behind the access, whatever it knows of where the pointer came
 * from. It cannot begin the access before the asm either, which gives the address. The store
 * is volatile, so it stays also when only writes follow before the next one. The asm also reads
 * the place, so an earlier write to it stays as well and is made before. The asm has no
 * instructions, and the way of a pointer into the heap does not go through it, so
 * there the compiler keeps all that it knows.
 *
 * Clang copies a record from one place to another without a copy on the stack between them, but
 * only if nothing in between can change the first place, and a store that it knows nothing of
 * could. So for a record of more than a page a function of the heap makes the store. The
 * program sees one that only reads, which is what it does to all memory that the program
 * knows, so nothing it writes moves past the call, and the access needs its result. */
#ifndef PY_HEAP
__attribute__((pure))
#endif
void *py_followed(const void *p, const py_place *site);
#ifdef __clang__
#define PY_QUIET(p) (sizeof(*(p)) > 4096)
#else
#define PY_QUIET(p) false
#endif
#define PY_FOLLOW(p, site) do { \
        const py_place **at_; \
        if (PY_QUIET(p)) { \
            (p) = (__typeof__(p))py_followed(p, site); \
            break; \
        } \
        __asm__("" : "+r"(p), "=r"(at_) : "1"(&py_site), "m"(*(p))); \
        *(const py_place *volatile *)at_ = (site); \
    } while (0)
#define PY_AT(call, file, line, start) \
    do { static const py_place site[2] = {{NULL, file, line}, {NULL, file, start}}; call; } while (0)
/* Before a call into C or of a function that follows pointers itself. */
#define py_note_site(file, line, start) \
    PY_AT(PY_BARRIER; *(const py_place *volatile *)&py_site = site; PY_BARRIER, file, line, start)
#define PY_BARRIER __asm__ volatile("" ::: "memory")
/* The heap takes memory in spans of this size. */
#define PY_SPAN ((size_t)1 << 20)

/* A freed block waits in a queue before its address can come back, so an old pointer does
 * not reach new data. In the range that starts at py_base and has py_extent bytes, one mark
 * for every 16 bytes says whether they are in use. The mark of memory that is not in use is
 * zero. A block starts with the first two. Where a part of it expired, PY_PARTS replaces
 * PY_USED, and PY_HALF then says for each 8 bytes whether they are in use. A block may end
 * with PY_FRONT, where only the first 8 are in use, and one without any bytes has PY_EMPTY. */
#define PY_USED 1
#define PY_FIRST 2
#define PY_PARTS 28
#define PY_FRONT 20
#define PY_EMPTY 16
#define PY_OFFSET(p) ((size_t)((const uint8_t *)(p) - py_base))
#define PY_MARK(p) (py_marks[PY_OFFSET(p) >> 4])
#define PY_INSIDE(p) (PY_OFFSET(p) < py_extent)
#define PY_HALF(p) (4 << (PY_OFFSET(p) >> 3 & 1))
/* Before main, py_reserve sets these for good. So they are constants for an optimized program,
 * which only the heap sets, and the compiler need not read them again after each store. */
#ifdef PY_SITES
#define PY_FINAL const
#else
#define PY_FINAL
#endif
extern __attribute__((visibility("hidden"))) uint8_t *PY_FINAL py_base, *PY_FINAL py_marks;
extern __attribute__((visibility("hidden"))) PY_FINAL size_t py_extent;
void py_reserve(void);
/* The place of a block is a file and a line. For code in the library it is py_here,
 * with the line zero. While a block is in use, the first bit of note says whether it was
 * lent, the last one whether a part of it expired, and the others the number that a Heap
 * or Map noted, plus one, or nothing.
 * Afterwards it is the line that freed it. gone is set after that, and next
 * continues the queue or the list of ready slots. The region is the arena that owns
 * the block, and index is its place there, or PY_ENDED once the arena released it. */
typedef struct py_block {
    // A write that runs past the block before this one reaches the size first.
    uint64_t size : 48, check : 16;
    const void *made, *gone;
    uint32_t made_line, note;
    struct py_region *region;
    uint64_t index;
    struct py_block *next[];
} py_block;
#define PY_EXPIRED ((uint32_t)1 << 31)
#define PY_COUNTED(count) (((uint32_t)(count) % 0x3fffffff + 1) << 1)

/* Whether a block starts here that is in use, and then what its note says. */
#define PY_NOTED(p) (PY_INSIDE(p) && !(PY_OFFSET(p) & 15) && PY_MARK(p) & PY_FIRST)
#define PY_NOTE_OF(p) (((py_block *)(uintptr_t)(p))[-1].note)
#define PY_COUNT_OF(p) (__atomic_load_n(&PY_NOTE_OF(p), __ATOMIC_RELAXED) & ~(PY_EXPIRED | 1))
/* A Heap or Map that shares its storage with a copy must not be used after a change of the
 * other. Both note a number with the storage that each change makes larger. The latest
 * changes keep their places here, for the report. early is set if a later part of an
 * expression made the change after the expression took the value that has the number taken.
 * It is the place of that part, with advice instead of a function. */
typedef struct { const void *of; const py_place *at, *early; uint32_t taken; } py_change;
extern py_change py_latest[1024];
#define PY_CHANGE(p) (&py_latest[((uintptr_t)(p) >> 4 ^ (uintptr_t)(p) >> 14) % 1024])
static inline void py_keep_count(const void *p, int64_t count) {
    if (!PY_NOTED(p)) return;
    uint32_t *note = &PY_NOTE_OF(p);
    __atomic_store_n(note, PY_COUNTED(count) | (__atomic_load_n(note, __ATOMIC_RELAXED) & (PY_EXPIRED | 1)), __ATOMIC_RELAXED);
    // Another thread can come between these. Then the report has no second place.
    __atomic_store_n(&PY_CHANGE(p)->of, NULL, __ATOMIC_RELEASE);
    __atomic_store_n(&PY_CHANGE(p)->at, py_here, __ATOMIC_RELEASE);
    __atomic_store_n(&PY_CHANGE(p)->early, NULL, __ATOMIC_RELEASE);
    __atomic_store_n(&PY_CHANGE(p)->of, p, __ATOMIC_RELEASE);
}

/* Goes up whenever memory that was in use no longer is. */
extern uint64_t py_epoch;
bool py_all_live(const void *p, int64_t bytes);
/* Stop unless memory is in use. An optimized program has the check in its own code. */
void py_live(const void *p, const char *file, int line);
void py_live_text(py_str s, const char *file, int line);
void py_live_for_c(const void *p, const char *file, int line);
void py_renew(void *slot, int64_t bytes, const char *file, int line);
_Noreturn __attribute__((cold)) void py_dead(const void *p, const char *file, int line, bool key);
void py_note_count(const void *p, int64_t count, const char *file, int line);
void py_check_count(const void *p, int64_t count, const char *file, int line);
bool py_same_count(const void *p, int64_t count);
void py_note_taken(const void *p, int64_t count, bool *same, const py_place *site);
extern PY_OWN uint64_t py_changes; // calls of py_renew
#ifdef PY_SITES
static __attribute__((constructor)) void py_reserve_first(void) { py_reserve(); }
static __attribute__((noinline, cold)) void py_slow_for_c(const void *p, const py_place *site) {
    py_live_for_c(p, site->file, site->line);
}
/* For the few marks that say more than whether all 16 bytes are in use. The asm hides that
 * this is the same mark, or the C compiler would keep its address for this in the fast path. */
static inline __attribute__((always_inline)) bool py_unused(const void *p) {
    __asm__("" : "+r"(p));
    return !(PY_MARK(p) & PY_HALF(p));
}
/* Only an access outside of the range can fault, and a report of that names py_site. These
 * say whether an address is outside, and then the macros below let PY_FOLLOW follow. */
#define PY_FAST_LIVE(p, slow) \
    if (__builtin_expect(!PY_INSIDE(p), 0)) return true; \
    if (__builtin_expect(!(PY_MARK(p) & PY_USED), 0) && py_unused(p)) slow; \
    return false
static inline __attribute__((always_inline)) bool py_fast_live(const void *p, const py_place *site) {
    PY_FAST_LIVE(p, py_dead(p, site->file, site->line, false));
}
static inline __attribute__((always_inline)) bool py_fast_for_c(const void *p, const py_place *site) {
    PY_FAST_LIVE(p, py_slow_for_c(p, site));
}
static inline __attribute__((always_inline)) bool py_fast_byte(const void *p, const py_place *site) {
    PY_FAST_LIVE(p, py_dead(p, site->file, site->line, true));
}
static inline __attribute__((always_inline)) bool py_fast_text(py_str s, const py_place *site) {
    return s.len && (py_fast_byte(s.data, site) | py_fast_byte(s.data + s.len - 1, site));
}
/* Whether a slice has items and int can hold the number of its bytes. A program can ask for a
 * view of any length, and then each item needs a check of its own. */
static inline __attribute__((always_inline)) bool py_fitting(int64_t len, int64_t size) {
    return size > 0 && (uint64_t)len - 1 < (uint64_t)(INT64_MAX / size);
}
/* What a loop knows of a slice that it uses again and again: when all of it was in use, and
 * how many checks of an item come before the next look at all of it, which takes longer. */
typedef struct { uint64_t epoch; int left; } py_seen;
#ifdef PY_THREADS
#define PY_EPOCH __atomic_load_n(&py_epoch, __ATOMIC_RELAXED)
#else
#define PY_EPOCH py_epoch
#endif
static inline __attribute__((always_inline)) bool py_fast_item(const void *p, const void *data, int64_t len, int64_t size, py_seen *seen, const py_place *site) {
    if (seen->epoch == PY_EPOCH) return false;
    bool far = py_fast_live(p, site);
    if (--seen->left) return far;
    uint64_t now = PY_EPOCH;
    if (py_fitting(len, size) && py_all_live(data, len * size)) seen->epoch = now;
    seen->left = 32;
    return far;
}
static inline __attribute__((always_inline)) void py_fast_renew(void *slot, int64_t bytes, const py_place *site) {
    const uint8_t *old;
    memcpy(&old, slot, sizeof(old));
    // Storage that was not lent stays where it is.
    if (!PY_INSIDE(old) || (PY_NOTED(old) && !(PY_NOTE_OF(old) & 1))) ++py_changes;
    else (py_renew)(slot, bytes, site->file, site->line);
}
static __attribute__((noinline, cold)) void py_slow_count(const void *p, int64_t count, const py_place *site) {
    // The heap knows whether storage that is gone was just taken for a call.
    if (!PY_NOTED(p) || PY_COUNT_OF(p)) (py_check_count)(p, count, site->file, site->line);
}
static inline __attribute__((always_inline)) void py_fast_check_count(const void *p, int64_t count, const py_place *site) {
    // The storage of a collection starts where its block does.
    if (PY_INSIDE(p) && !(PY_MARK(p) & PY_FIRST && PY_COUNT_OF(p) == PY_COUNTED(count))) py_slow_count(p, count, site);
}
/* Whether the C compiler knows that the pointer leads into a variable, with room for the whole
 * access. That cannot fault. Such a variable then does not have to stay in memory for the sake
 * of a check. The compiler also knows the size of a constant, which cannot be written, and of
 * what malloc gives, which can end, so pointers to these go through PY_APART. No function of
 * the heap may have the attribute alloc_size. */
#define PY_WITHIN(p) (__builtin_object_size(p, 2) >= sizeof(*(p)))
/* Whether a record is so large that an access can start in the heap and end behind the part of
 * it that is ready for use, where a write faults. The heap keeps a span free there. */
#define PY_LARGE(p) (sizeof(*(p)) > PY_SPAN)
/* Each of these gets a variable that holds a pointer, and the access after it has to use that
 * variable. far then says whether the access can fault: the pointer is outside of the heap, or
 * the record is large. */
#define py_live_far(p, far, file, line, start) PY_AT(if ((far = !PY_WITHIN(p) && (py_fast_live(p, site) | PY_LARGE(p)))) PY_FOLLOW(p, site), file, line, start)
#define py_live_item(p, slice, seen, far, file, line, start) \
    PY_AT(if ((far = !PY_WITHIN(p) && (py_fast_item(p, (slice).data, (slice).len, sizeof(*(slice).data), &seen, site) | PY_LARGE(p)))) PY_FOLLOW(p, site), file, line, start)
/* Read a place that can fault, also if the program does not use what is there: all of a small
 * value, and of a larger one the last byte and one of each page. The check before it has said
 * where that is. */
#define PY_TOUCH(p) py_touch(p, sizeof(*(p)))
static inline __attribute__((always_inline)) void py_touch(const volatile void *p, size_t size) {
    // One read for a number, a pointer, a text or a slice, wherever it lies.
    typedef uint64_t __attribute__((aligned(1), may_alias)) py_eight;
    typedef uint8_t __attribute__((vector_size(16), aligned(1), may_alias)) py_sixteen;
    const volatile uint8_t *bytes = p;
    if (size == 8) {
        (void)*(const volatile py_eight *)p;
        return;
    }
    if (size == 16) {
        (void)*(const volatile py_sixteen *)p;
        return;
    }
    for (size_t i = 0; i < size; i += 4096) (void)bytes[i];
    if (size > 1) (void)bytes[size - 1];
}
#define py_live_text(s, file, line, start) PY_AT(if (py_fast_text(s, site)) PY_FOLLOW((s).data, site), file, line, start)
/* C may read and write more than the place that the pointer leads to, and how much is not known
 * here. So a pointer to a variable is no exception. */
#define py_live_for_c(p, file, line, start) PY_AT(if (py_fast_for_c(p, site)) { PY_BARRIER; PY_FOLLOW(p, site); }, file, line, start)
/* A pointer that the compiler is to know nothing of: one to text, which can be a constant, and a
 * compiler may read a constant at any time, or one that C gave. */
#define PY_APART(p) __extension__ ({ __auto_type p_ = (p); __asm__("" : "+r"(p_)); p_; })
#define py_note_count(p, count, file, line, start) py_keep_count(p, count)
#define py_check_count(p, count, file, line, start) PY_AT(py_fast_check_count(p, count, site), file, line, start)
#define py_renew(slot, bytes, file, line, start) PY_AT(py_fast_renew(slot, bytes, site), file, line, start)
#endif
void py_lend(const void *p);
void py_lend_inside(const void *p);
void py_expire(const void *p, int64_t bytes);
void py_revive(const void *p, int64_t bytes);
void *py_alloc(size_t size, int64_t count, const char *file, int line);
void *py_alloc_packet(size_t size, const char *file, int line);
void *py_resize(void *old, size_t size, const char *file, int line);
void py_free(void *p, const char *file, int line);
void py_c_free(void *p);
void *py_c_realloc(void *old, size_t size);
void py_threads(int change);
bool py_at_end(uintptr_t at);
/* An arena block that runs. The heap keeps the rest. */
typedef struct { struct py_region *region; } py_arena;
void py_arena_open(py_arena *arena, const py_place *at);
void py_arena_end(py_arena *arena);
int64_t py_home_out(int count);
__attribute__((pure)) int64_t py_home_at(const int64_t *home);
int64_t py_home_enter(int64_t *home, const char *file, int line);
void py_home_leave(int64_t was);
#define py_arena_begin(arena, file, line) \
    do { static const py_place site = {"arena", file, line}; py_arena_open(arena, &site); } while (0)
bool py_leaked(py_place *first, const char **text);

/* The heap asks the program these. The message can have several lines. */
/* The same as py_in_library, which the heap does not have. */
static inline bool py_library(const char *file) {
    return file && file[0] == '<' && file[1] == 's' && file[2] == 't' && file[3] == 'd' && file[4] == '/';
}
_Noreturn void py_misused(const char *file, int line, const char *message);
#ifndef PY_HEAP
_Noreturn void py_misused(const char *file, int line, const char *message) { py_fail(file, line, message); }
/* A run or test that leaves memory behind fails, whatever its own status. */
static inline int py_check_leaks(int status) {
    py_failure f = {.kind = "", .status = "leaked"};
    py_place at;
    const char *text;
    if (py_leaked(&at, &text)) {
        f.message = py_text_of(text);
        py_stop(&f, at.file, at.line);
    }
    return status;
}
/* pylos run --leaks starts the same program as pylos run, and asks for the search through
 * its environment. Processes that the program starts do not get the variable. */
int unsetenv(const char *);
static bool py_leaks_wanted;
static inline void py_start_checked(void) {
    py_leaks_wanted = getenv("PYLOS_RUN_LEAKS") != NULL;
    if (py_leaks_wanted) unsetenv("PYLOS_RUN_LEAKS");
}
static inline int py_end_checked(int status) { return py_leaks_wanted ? py_check_leaks(status) : status; }
#endif
