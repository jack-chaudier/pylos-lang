/* Intrinsics used by generated code. */
#if defined(__APPLE__)
#define PY_SYMBOL "_"
#else
#define PY_SYMBOL ""
#endif
#include <math.h>
#include <limits.h>
_Static_assert(sizeof(void *) == 8, "Pylos requires a 64-bit target");
static inline void py_nonnull(const void *p, const char *file, int line) {
    if (!p) py_fail(file, line, "null pointer");
}

static inline int64_t py_index(int64_t i, int64_t len, const char *file, int line) {
    if ((uint64_t)i >= (uint64_t)len) py_fail(file, line, "index out of bounds");
    return i;
}
static inline void py_bounds(int64_t start, int64_t end, int64_t len, const char *file, int line) {
    if (start < 0 || end < start || end > len) py_fail(file, line, "invalid slice bounds");
}
