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

bool py_usable(const void *p);
void py_live(const void *p, const char *file, int line);
void py_live_text(py_str s, const char *file, int line);
void py_live_for_c(const void *p, const char *file, int line);
void py_lend(const void *p);
void py_lend_inside(const void *p);
void py_renew(void *slot, int64_t bytes, const char *file, int line);
void py_expire(const void *p, int64_t bytes);
void py_revive(const void *p, int64_t bytes);
void *py_alloc(size_t size, int64_t count, const char *file, int line);
void *py_resize(void *old, size_t size, const char *file, int line);
void py_free(void *p, const char *file, int line);
void py_c_free(void *p);
void *py_c_realloc(void *old, size_t size);
void py_threads(int change);
bool py_leaked(py_place *first, const char **text);

/* The heap asks the program these. The message can have several lines. */
bool py_library(const char *file);
_Noreturn void py_misused(const char *file, int line, const char *message);
#ifndef PY_HEAP
bool py_library(const char *file) { return py_in_library(file); }
_Noreturn void py_misused(const char *file, int line, const char *message) { py_fail(file, line, message); }
/* A run or test that would succeed fails when it leaves memory behind. */
static inline int py_check_leaks(int status) {
    py_failure f = {.kind = "", .status = "leaked"};
    py_place at;
    const char *text;
    if (!status && py_leaked(&at, &text)) {
        f.message = py_text_of(text);
        py_stop(&f, at.file, at.line);
    }
    return status;
}
#endif
