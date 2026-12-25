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
/* The program's latest call into the library, for reports of what it did there. */
extern PY_OWN const py_place *py_here;
/* Where it last called C or reached for memory outside of the heap, for reports of a signal.
 * Only optimized programs keep it. See PY_SITES in trace.h. */
extern PY_OWN const py_place *py_site;
/* The C compiler sees no use of it, so tell that there is one before what follows. */
#define py_note_site(file, line) \
    do { static const py_place site = {NULL, file, line}; py_site = &site; PY_BARRIER; } while (0)
#define PY_BARRIER __asm__ volatile("" ::: "memory")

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
/* Before main, py_reserve sets these for good. */
extern __attribute__((visibility("hidden"))) uint8_t *py_base, *py_marks;
extern __attribute__((visibility("hidden"))) size_t py_extent;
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
_Noreturn __attribute__((cold)) void py_changed_since(const char *kind, const void *then, const void *now, const py_place *site, const char *file, int line);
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
/* Only an access outside of the range can fault, and a report of that names py_site. This
 * assumes that the C compiler keeps the store before the access. It does so because it has to
 * expect that the pointer leads to py_site, which needs -fno-strict-aliasing, and no compiler
 * that can tell the two apart. An asm that states the order would do without the assumption,
 * but costs up to 7% more instructions. */
#define PY_FAST_LIVE(p, site, slow) \
    if (__builtin_expect(PY_INSIDE(p), 1)) { \
        if (__builtin_expect(!(PY_MARK(p) & PY_USED), 0) && py_unused(p)) slow; \
    } else { \
        py_site = site; \
    }
static inline __attribute__((always_inline)) void py_fast_live(const void *p, const py_place *site) {
    PY_FAST_LIVE(p, site, py_dead(p, site->file, site->line, false))
}
static inline __attribute__((always_inline)) void py_fast_for_c(const void *p, const py_place *site) {
    PY_FAST_LIVE(p, site, py_slow_for_c(p, site))
}
static inline __attribute__((always_inline)) void py_fast_text(py_str s, const py_place *site) {
    if (!s.len) return;
    PY_FAST_LIVE(s.data, site, py_dead(s.data, site->file, site->line, true))
    const uint8_t *last = s.data + s.len - 1;
    PY_FAST_LIVE(last, site, py_dead(last, site->file, site->line, true))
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
static inline __attribute__((always_inline)) void py_fast_item(const void *p, const void *data, int64_t len, int64_t size, py_seen *seen, const py_place *site) {
    if (seen->epoch == PY_EPOCH) return;
    py_fast_live(p, site);
    if (--seen->left) return;
    uint64_t now = PY_EPOCH;
    if (py_fitting(len, size) && py_all_live(data, len * size)) seen->epoch = now;
    seen->left = 32;
}
/* Whether all of a slice is in one block that is in use, if that is easy to tell: it starts
 * where the block does, or it is short. Loops ask it before they start. See once.pylos. */
static inline __attribute__((always_inline)) bool py_sure(const void *p, int64_t len, int64_t size) {
    if (!py_fitting(len, size) || !PY_INSIDE(p)) return false;
    int64_t bytes = len * size;
    if (PY_NOTED(p)) return ((const py_block *)p)[-1].size >= (uint64_t)bytes && !(PY_NOTE_OF(p) & PY_EXPIRED);
    return bytes <= 17 && PY_MARK(p) & PY_MARK((const uint8_t *)p + bytes - 1) & PY_USED;
}
/* The latest slice that was sure, for a loop that reads its slice again and again. */
typedef struct { const void *data; int64_t len; } py_kept;
static inline __attribute__((always_inline)) bool py_same(py_kept *kept, const void *data, int64_t len, int64_t size) {
    if (kept->data == data && kept->len == len) return true;
    if (!py_sure(data, len, size)) return false;
    kept->data = data, kept->len = len;
    return true;
}
static inline void py_fast_all(const void *p, int64_t len, int64_t size, const py_place *site) {
    if (!py_sure(p, len, size))
        for (int64_t i = 0; i < len; ++i) py_fast_live((const uint8_t *)p + i * size, site);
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
/* Whether the storage of a map has its number, asked once before a loop. */
static inline __attribute__((always_inline)) bool py_fits_count(const void *p, int64_t count) {
    return PY_INSIDE(p) && PY_MARK(p) & PY_FIRST && PY_COUNT_OF(p) == PY_COUNTED(count);
}
static inline __attribute__((always_inline)) void py_fast_check_count(const void *p, int64_t count, const py_place *site) {
    // The storage of a collection starts where its block does.
    if (PY_INSIDE(p) && !(PY_MARK(p) & PY_FIRST && PY_COUNT_OF(p) == PY_COUNTED(count))) py_slow_count(p, count, site);
}
#define PY_AT(call, file, line) \
    do { static const py_place site = {NULL, file, line}; call; } while (0)
#define py_live(p, file, line) PY_AT(py_fast_live(p, &site), file, line)
#define py_live_item(p, slice, seen, file, line) \
    PY_AT(py_fast_item(p, (slice).data, (slice).len, sizeof(*(slice).data), &seen, &site), file, line)
#define py_live_all(p, len, size, file, line) PY_AT(py_fast_all(p, len, size, &site), file, line)
#define py_live_text(s, file, line) PY_AT(py_fast_text(s, &site), file, line)
#define py_live_for_c(p, file, line) PY_AT(py_fast_for_c(p, &site), file, line)
#define py_note_count(p, count, file, line) py_keep_count(p, count)
#define py_check_count(p, count, file, line) PY_AT(py_fast_check_count(p, count, &site), file, line)
#define py_renew(slot, bytes, file, line) PY_AT(py_fast_renew(slot, bytes, &site), file, line)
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
