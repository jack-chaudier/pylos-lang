/* The memory of arena blocks. Only an unchecked program that has one gets this. A checked
 * one has its arenas in heap.c. */
#if defined(__APPLE__) && defined(__clang__) && !defined(PY_ASAN)
#define PROT_NONE 0
#define PROT_READ 1
#define PROT_WRITE 2
#define MAP_PRIVATE 2
#define MAP_FIXED 16
#define MAP_NORESERVE 64
#define MAP_ANONYMOUS 0x1000
#define MAP_FAILED ((void *)-1)
void *mmap(void *, size_t, int, int, int, long long);
int mprotect(void *, size_t, int);
#else
#include <sys/mman.h>
#include <sys/resource.h>
#endif

#ifdef PY_SANITIZED
void __asan_poison_memory_region(const volatile void *, size_t);
void __asan_unpoison_memory_region(const volatile void *, size_t);
#define PY_HIDE(p, size) __asan_poison_memory_region(p, size)
#define PY_SHOW(p, size) __asan_unpoison_memory_region(p, size)
#ifdef __linux__
void __lsan_register_root_region(const void *, size_t);
void __lsan_unregister_root_region(const void *, size_t);
#define PY_SCAN(p, size) __lsan_register_root_region(p, size)
#define PY_UNSCAN(p, size) __lsan_unregister_root_region(p, size)
#endif
#else
#define PY_HIDE(p, size) ((void)0)
#define PY_SHOW(p, size) ((void)0)
#endif
#ifndef PY_SCAN
#define PY_SCAN(p, size) ((void)0)
#define PY_UNSCAN(p, size) ((void)0)
#endif

/* All arenas share one range of addresses, so two comparisons tell their memory from
 * ordinary memory. It is handed out in grains, which are a multiple of the largest page
 * that systems use. For each run of grains, sizes has its length twice over, plus one
 * while it is in use, at its first and last grain. The grains from top on were never
 * used or are free again, those from ready on cannot be accessed yet, and no run below
 * low is free. A free run reads as zero. Before the first arena the range is empty. */
#define PY_GRAIN ((size_t)1 << 16)
static struct {
    uint8_t *base;
    size_t size;
    uint32_t *sizes;
    size_t top, ready, low;
    char lock;
} py_range = {.base = (uint8_t *)((uintptr_t)1 << 63)};
static inline bool py_in_arena(const void *p) {
    size_t size = __atomic_load_n(&py_range.size, __ATOMIC_RELAXED);
    return (size_t)((const uint8_t *)p - __atomic_load_n(&py_range.base, __ATOMIC_RELAXED)) < size;
}

/* Memory from the range. What lies from fresh on is still zero. */
typedef struct py_chunk {
    struct py_chunk *next;
    size_t size;
    uint8_t *fresh;
    size_t unused;
} py_chunk;
/* The chunk in use is where next and end point. Others are full or hold one block. */
typedef struct py_arena {
    struct py_arena *outer;
    int64_t id;
    uint8_t *next, *end, *fresh, *last;
    py_chunk *chunk, *chunks;
    size_t step;
} py_arena;
/* The innermost arena that runs, and the one that new memory comes from. They differ
 * only while a collection that belongs somewhere else grows. */
static _Thread_local py_arena *py_inner;
/* Chunks that ended arenas left for the next one, up to a total size. */
#define PY_IDLE ((size_t)1 << 22)
static _Thread_local py_chunk *py_idle;
static _Thread_local size_t py_idle_size;

static void py_range_lock(void) {
    while (__atomic_test_and_set(&py_range.lock, __ATOMIC_ACQUIRE)) nanosleep(&(struct timespec){0, 1000}, NULL);
}
static void py_range_unlock(void) { __atomic_clear(&py_range.lock, __ATOMIC_RELEASE); }

/* Reserve addresses, which takes no memory. A limit on them can refuse, and at least
 * half of it is left for everything else. */
PY_COLD bool py_range_reserve(void) {
    size_t size = (size_t)1 << 38;
#ifdef __linux__
    struct rlimit limit;
    if (!getrlimit(RLIMIT_AS, &limit)) while (size > limit.rlim_cur / 2) size /= 2;
#endif
    for (; size >= PY_GRAIN * 16; size /= 2) {
        size_t sizes = size / PY_GRAIN * sizeof(uint32_t);
        uint8_t *base = mmap(NULL, size + sizes + PY_GRAIN, PROT_NONE, MAP_PRIVATE | MAP_ANONYMOUS | MAP_NORESERVE, -1, 0);
        if (base == MAP_FAILED) continue;
        base += -(uintptr_t)base & (PY_GRAIN - 1);
        if (mprotect(base + size, sizes, PROT_READ | PROT_WRITE)) return false;
        py_range.sizes = (uint32_t *)(base + size);
        __atomic_store_n(&py_range.base, base, __ATOMIC_RELEASE);
        __atomic_store_n(&py_range.size, size, __ATOMIC_RELEASE);
        return true;
    }
    return false;
}
static void py_run_mark(size_t at, size_t count, bool used) {
    py_range.sizes[at] = py_range.sizes[at + count - 1] = (uint32_t)(count << 1 | used);
}
/* The first run that is large enough, or null. */
static uint8_t *py_run_take(size_t count) {
    size_t at, low = SIZE_MAX, total;
    if (!py_range.size && !py_range_reserve()) return NULL;
    total = py_range.size / PY_GRAIN;
    if (count > total) return NULL;
    for (at = py_range.low; at < py_range.top; at += py_range.sizes[at] >> 1) {
        size_t size = py_range.sizes[at] >> 1;
        if (py_range.sizes[at] & 1) continue;
        if (size >= count) {
            if (size > count) py_run_mark(at + count, size - count, false);
            break;
        }
        if (low == SIZE_MAX) low = at;
    }
    if (at >= py_range.top) {
        if (count > total - at) return NULL;
        size_t top = at + count, ready = top + 15 < total ? top + 15 : total;
        // Linux may count memory that can be written against a limit, so ask for a little.
        if (top > py_range.ready) {
            uint8_t *from = py_range.base + py_range.ready * PY_GRAIN;
            if (mprotect(from, (ready - py_range.ready) * PY_GRAIN, PROT_READ | PROT_WRITE)) {
                ready = top;
                if (mprotect(from, (ready - py_range.ready) * PY_GRAIN, PROT_READ | PROT_WRITE)) return NULL;
            }
            py_range.ready = ready;
        }
        py_range.top = top;
    }
    py_run_mark(at, count, true);
    py_range.low = low < at ? low : at + count;
    return py_range.base + at * PY_GRAIN;
}
static void py_run_give(uint8_t *p, size_t count) {
    size_t at = (size_t)(p - py_range.base) / PY_GRAIN, next = at + count;
    if (next < py_range.top && !(py_range.sizes[next] & 1)) count += py_range.sizes[next] >> 1;
    if (at && !(py_range.sizes[at - 1] & 1)) {
        count += py_range.sizes[at - 1] >> 1;
        at -= py_range.sizes[at - 1] >> 1;
    }
    if (at < py_range.low) py_range.low = at;
    if (at + count == py_range.top) py_range.top = at;
    else py_run_mark(at, count, false);
}

/* A chunk of this size, or one that is kept and has room for the block. */
static py_chunk *py_chunk_take(size_t room, size_t size, const char *file, int line) {
    py_chunk *c, **from = &py_idle;
    size_t least = (room + sizeof(*c) + PY_GRAIN - 1) & -PY_GRAIN;
    for (; (c = *from); from = &c->next) {
        if (c->size < least) continue;
        *from = c->next;
        py_idle_size -= c->size;
        return c;
    }
    if (size < least) size = least;
    py_range_lock();
    c = (py_chunk *)py_run_take(size / PY_GRAIN);
    if (!c && size > least) c = (py_chunk *)py_run_take((size = least) / PY_GRAIN);
    py_range_unlock();
    if (!c) py_fail(file, line, "out of memory for an arena, or a limit leaves it too few addresses");
    PY_HIDE(c, size);
    PY_SHOW(c, sizeof(*c));
    PY_SCAN(c, size);
    c->size = size;
    c->fresh = (uint8_t *)(c + 1);
    return c;
}
/* Memory that goes back to the system reads as zero afterwards. */
static void py_chunk_give(py_chunk *c) {
    size_t size = c->size;
    PY_UNSCAN(c, size);
#ifdef __APPLE__
    bool gone = mmap(c, size, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS | MAP_NORESERVE | MAP_FIXED, -1, 0) != MAP_FAILED;
#else
    bool gone = !madvise(c, size, MADV_DONTNEED);
#endif
    if (!gone) {
        PY_SHOW(c, size);
        memset(c, 0, size);
    }
    py_range_lock();
    py_run_give((uint8_t *)c, size / PY_GRAIN);
    py_range_unlock();
}

/* A sanitized program has the size of a block in front of it and never extends one, so
 * that it finds every use of memory that was freed or moved. */
#ifdef PY_SANITIZED
#define PY_FRONT 16
static inline uint8_t *py_block_show(uint8_t *p, size_t bytes) {
    PY_SHOW(p, PY_FRONT + bytes + !bytes);
    memcpy(p, &bytes, sizeof(bytes));
    PY_HIDE(p, PY_FRONT);
    return p + PY_FRONT;
}
static inline void py_block_hide(uint8_t *p) {
    size_t bytes;
    __asm__ volatile("" : : "r"(*(volatile uint8_t *)p)); // Reports a second free.
    PY_SHOW(p - PY_FRONT, PY_FRONT);
    memcpy(&bytes, p - PY_FRONT, sizeof(bytes));
    PY_HIDE(p - PY_FRONT, PY_FRONT + bytes + !bytes);
}
#else
#define PY_FRONT 0
#define py_block_show(p, bytes) (p)
#define py_block_hide(p) ((void)0)
#endif
#define PY_ROOM(bytes) (((bytes) + !(bytes) + PY_FRONT + 15) & ~(size_t)15)
/* The current chunk has no room for this block. One that would take much of a new chunk
 * gets a chunk of its own, and the current one stays. */
__attribute__((noinline)) static uint8_t *py_arena_more(py_arena *a, size_t room, bool *used, const char *file, int line) {
    size_t step = a->step ? a->step : PY_GRAIN;
    if (room > SIZE_MAX / 2) py_fail(file, line, "out of memory");
    bool apart = room > step / 4;
    py_chunk *c = py_chunk_take(room, apart ? 0 : step, file, line);
    uint8_t *p = (uint8_t *)(c + 1);
    if (step < (size_t)1 << 26) a->step = 2 * step;
    c->next = a->chunks;
    a->chunks = c;
    *used = p < c->fresh;
    if (apart) {
        if (c->fresh < p + room) c->fresh = p + room;
        return p;
    }
    if (a->chunk && a->chunk->fresh < a->next) a->chunk->fresh = a->next;
    a->chunk = c;
    a->next = p + room;
    a->end = (uint8_t *)c + c->size;
    a->fresh = c->fresh;
    return a->last = p;
}
static void *py_arena_take(size_t bytes, bool clear, const char *file, int line) {
    py_arena *a = py_now;
    size_t room = bytes > SIZE_MAX / 2 ? bytes : PY_ROOM(bytes);
    uint8_t *p = a->next;
    bool used;
    if (room <= (size_t)(a->end - p)) {
        a->next = p + room;
        a->last = p;
        used = p < a->fresh;
    } else {
        p = py_arena_more(a, room, &used, file, line);
    }
    p = py_block_show(p, bytes);
    return clear && used ? memset(p, 0, bytes) : p;
}
/* Give the latest block of an arena another size where it is. */
static inline bool py_arena_extend(py_arena *a, const void *p, size_t bytes) {
    if (PY_FRONT || p != a->last || bytes > (size_t)(a->end - a->last)) return false;
    a->next = a->last + PY_ROOM(bytes);
    return true;
}

static inline void py_arena_begin(py_arena *a, const char *file, int line) {
    (void)file, (void)line;
    static int64_t ids = 1 << 16;
    static _Thread_local int64_t id, last;
    if (id == last) last = (id = __atomic_fetch_add(&ids, 1 << 16, __ATOMIC_RELAXED)) + (1 << 16);
    *a = (py_arena){.outer = py_inner, .id = id++};
    py_inner = py_now = a;
}
static inline void py_arena_end(py_arena *a) {
    py_inner = py_now = a->outer;
    if (a->chunk && a->chunk->fresh < a->next) a->chunk->fresh = a->next;
    for (py_chunk *c = a->chunks, *next; c; c = next) {
        next = c->next;
        PY_HIDE(c + 1, c->size - sizeof(*c));
        if (py_idle_size + c->size <= PY_IDLE) {
            py_idle_size += c->size;
            c->next = py_idle;
            py_idle = c;
        } else {
            py_chunk_give(c);
        }
    }
}
/* A thread ends. */
static void py_arena_rest(void) {
    for (py_chunk *c; (c = py_idle);) {
        py_idle = c->next;
        py_chunk_give(c);
    }
    py_idle_size = 0;
}

/* Memory of an arena stays until its block ends. */
static inline void py_free(void *p, const char *file, int line) {
    (void)file, (void)line;
    if (!py_in_arena(p)) free(p);
    else py_block_hide(p);
}
/* The size of the old block is unknown, so copy what can belong to it. */
PY_COLD void *py_arena_resize(void *old, size_t size, const char *file, int line) {
    size_t most = 0;
    for (py_arena *a = py_inner; a; a = a->outer) {
        if (py_arena_extend(a, old, size)) return old;
        for (py_chunk *c = a->chunks; c; c = c->next) {
            if ((uint8_t *)old < (uint8_t *)c || (uint8_t *)old >= (uint8_t *)c + c->size) continue;
#ifdef PY_SANITIZED
            PY_SHOW((uint8_t *)old - PY_FRONT, PY_FRONT);
            memcpy(&most, (uint8_t *)old - PY_FRONT, sizeof(most));
#else
            most = (size_t)((c == a->chunk ? a->next : c->fresh) - (uint8_t *)old);
#endif
            py_arena *now = py_now;
            py_now = a;
            void *fresh = py_arena_take(size, false, file, line);
            py_now = now;
            memcpy(fresh, old, size < most ? size : most);
            py_free(old, file, line);
            return fresh;
        }
    }
    py_fail(file, line, "resize of memory from an arena that ended, or that another thread runs");
}
static inline void *py_resize(void *old, size_t size, const char *file, int line) {
    return py_in_arena(old) ? py_arena_resize(old, size, file, line) : realloc(old, size);
}
/* A program that declares C's free or realloc gets these. */
void py_c_free(void *p) { py_free(p, "free", 0); }
void *py_c_realloc(void *old, size_t size) { return py_resize(old, size, "realloc", 0); }
