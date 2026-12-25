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

bool py_usable(const void *p);
void py_live(const void *p, const char *file, int line);
void py_live_text(py_str s, const char *file, int line);
void py_live_for_c(const void *p, const char *file, int line);
void py_lend(const void *p);
void py_lend_inside(const void *p);
void py_renew(void *slot, int64_t bytes, const char *file, int line);
void py_expire(const void *p, int64_t bytes);
void py_revive(const void *p, int64_t bytes);
void py_note_count(const void *p, int64_t count, const char *file, int line);
void py_check_count(const void *p, int64_t count, const char *file, int line);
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
bool py_library(const char *file);
_Noreturn void py_misused(const char *file, int line, const char *message);
#ifndef PY_HEAP
bool py_library(const char *file) { return py_in_library(file); }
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
