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
#define RLIMIT_AS 5
void *mmap(void *, size_t, int, int, int, long long);
int mprotect(void *, size_t, int);
int munmap(void *, size_t);
int pipe(int *);
long read(int, void *, size_t);
int close(int);
void *memmove(void *, const void *, size_t);
#else
#include <sys/mman.h>
#include <sys/resource.h>
#include <unistd.h>
#endif

/* Only on Linux does madvise leave memory that reads as zero. Other systems map new memory
 * over the old, and so does Linux if a test asks for it. */
#if !defined(__linux__) || defined(PY_PROBE)
#define PY_REMAP 1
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
 * low is free. A free run reads as zero. Before the first arena the range is empty.
 * apart is set for the first grain of a run that holds a single block, and for no other. */
#define PY_GRAIN ((size_t)1 << 16)
static struct {
    uint8_t *base;
    size_t size;
    uint32_t *sizes;
    uint8_t *apart;
    size_t top, ready, low;
    char lock;
    bool tried;
} py_range = {.base = (uint8_t *)((uintptr_t)1 << 63)};
static inline bool py_in_range(const void *p) {
    size_t size = __atomic_load_n(&py_range.size, __ATOMIC_RELAXED);
    return (size_t)((const uint8_t *)p - __atomic_load_n(&py_range.base, __ATOMIC_RELAXED)) < size;
}
/* A chunk that finds no room in the range comes from C. These are the ones in use, in the
 * order of their addresses. Few programs ever have one. */
typedef struct { uint8_t *at; size_t size; bool apart; } py_other;
static struct { py_other *list; size_t count, room; } py_others;
static bool py_in_other(const void *p);
static inline bool py_in_arena(const void *p) {
    return py_in_range(p) || (__builtin_expect(__atomic_load_n(&py_others.count, __ATOMIC_RELAXED), 0) && py_in_other(p));
}

/* Memory of an arena. What lies from fresh on is still zero. */
typedef struct py_chunk {
    struct py_chunk *next;
    size_t size;
    uint8_t *fresh;
    struct py_chunk *before; // set for a block apart
} py_chunk;
/* A block that a collection outgrew. */
typedef struct py_outgrown {
    struct py_outgrown *next;
    size_t room;
} py_outgrown;
#define PY_CLASSES 32
/* The chunk in use is where next and end point. Others are full or hold one block.
 *
 * The arenas of a thread are a stack. One starts at next of the arena around it, in the
 * same chunk, and gives all of that back at its end, so a small arena needs no chunk of its
 * own. Meanwhile the outer one has its end at next too. When it still needs memory, for a
 * collection that grows, it moves on to a chunk that is its alone. From then on the arenas
 * inside start where it left the old chunk, so that they do not make it move again. */
typedef struct py_arena {
    struct py_arena *outer;
    int64_t id;
    uint8_t *next, *end, *fresh, *last;
    py_chunk *chunk, *chunks; // the one in use, and all that it took itself
    py_chunk *base, *under;   // where it starts, and where those inside do if it is alone
    uint8_t *from, *left;     // the places in these two
    size_t step;
    bool alone;
    py_outgrown **spare; // by the power of two in their size, or null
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

/* The chunk from C that has this address, or null. The lock is held. */
static py_other *py_other_at(const void *p) {
    size_t low = 0, high = py_others.count;
    while (low < high) {
        size_t at = (low + high) / 2;
        py_other *other = &py_others.list[at];
        if ((size_t)((const uint8_t *)p - other->at) < other->size) return other;
        if ((const uint8_t *)p < other->at) high = at;
        else low = at + 1;
    }
    return NULL;
}
__attribute__((noinline)) static bool py_in_other(const void *p) {
    py_range_lock();
    bool found = py_other_at(p);
    py_range_unlock();
    return found;
}
PY_COLD py_chunk *py_other_take(size_t size) {
    uint8_t *p = NULL;
    size_t at;
    if (py_others.count == py_others.room) {
        size_t room = 2 * py_others.room + 16;
        py_other *list = realloc(py_others.list, room * sizeof(*list));
        if (!list) return NULL;
        py_others.list = list;
        py_others.room = room;
    }
    if (!(p = calloc(1, size))) return NULL;
    for (at = py_others.count; at && py_others.list[at - 1].at > p; --at) py_others.list[at] = py_others.list[at - 1];
    py_others.list[at] = (py_other){p, size, false};
    __atomic_store_n(&py_others.count, py_others.count + 1, __ATOMIC_RELAXED);
    return (py_chunk *)p;
}
PY_COLD void py_other_give(py_chunk *c) {
    py_range_lock();
    py_other *other = py_other_at(c), *end = py_others.list + py_others.count - 1;
    for (; other < end; ++other) *other = other[1];
    __atomic_store_n(&py_others.count, py_others.count - 1, __ATOMIC_RELAXED);
    py_range_unlock();
    PY_SHOW(c, c->size);
    free(c);
}
/* Note whether a chunk holds a single block. */
static void py_chunk_mark(py_chunk *c, bool apart) {
    if (py_in_range(c)) {
        __atomic_store_n(&py_range.apart[((uint8_t *)c - py_range.base) / PY_GRAIN], apart, __ATOMIC_RELAXED);
        return;
    }
    py_range_lock();
    py_other_at(c)->apart = apart;
    py_range_unlock();
}
/* Whether this block in an arena is the only one in its chunk. */
static bool py_block_apart(const uint8_t *p) {
    if (py_in_range(p)) {
        size_t at = (size_t)(p - py_range.base);
        return at % PY_GRAIN == sizeof(py_chunk) && __atomic_load_n(&py_range.apart[at / PY_GRAIN], __ATOMIC_RELAXED);
    }
    py_range_lock();
    py_other *other = py_other_at(p);
    bool apart = other->apart && p == other->at + sizeof(py_chunk);
    py_range_unlock();
    return apart;
}

/* The numbers for macOS above are copies, so ask that system once whether they do what they
 * should: memory that is reserved, opened and given back has to be there, take a write and
 * read as zero, also where it was written to before. read reports memory that cannot be
 * written, where a plain write would stop the program without a reason. If the first mmap or
 * the pipe fails, there is no answer. Then this is false, and arenas get their memory from C,
 * which needs none of the numbers. A reservation would mostly fail in the same way. */
#if defined(__APPLE__) || defined(PY_PROBE)
#ifdef PY_PROBE
#undef PROT_WRITE
#define PROT_WRITE PY_PROBE
#endif
static bool py_probe(const int ends[2], uint8_t *p) {
    if (write(ends[1], "x", 1) != 1 || read(ends[0], p, 1) != 1 || p[0] != 'x') return false;
    for (size_t i = 1; i < PY_GRAIN; ++i) if (p[i]) return false;
    return true;
}
static bool py_range_test(const char *file, int line) {
    int ends[2];
    if (pipe(ends)) return false;
    uint8_t *p = mmap(NULL, PY_GRAIN, PROT_NONE, MAP_PRIVATE | MAP_ANONYMOUS | MAP_NORESERVE, -1, 0);
    bool there = p != MAP_FAILED;
    bool works = !there || (!mprotect(p, PY_GRAIN, PROT_READ | PROT_WRITE) && py_probe(ends, p) &&
        memset(p, 1, PY_GRAIN) && mmap(p, PY_GRAIN, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS | MAP_NORESERVE | MAP_FIXED, -1, 0) == p &&
        py_probe(ends, p));
    close(ends[0]);
    close(ends[1]);
    if (there) munmap(p, PY_GRAIN);
    if (!works) py_fail(file, line, "this system does not give an arena its memory in the way that Pylos expects. Please report this, and leave out arena blocks until it is fixed");
    return there;
}
#else
#define py_range_test(file, line) true
#endif

/* Reserve addresses, which takes no memory. A limit on them counts these, so take only a
 * small part of it. */
PY_COLD void py_range_reserve(const char *file, int line) {
    size_t size = (size_t)1 << 38;
    (void)file, (void)line;
    py_range.tried = true;
    if (!py_range_test(file, line)) return;
#ifdef RLIMIT_AS
    struct rlimit limit;
    if (!getrlimit(RLIMIT_AS, &limit)) while (size > limit.rlim_cur / 8) size /= 2;
#endif
    for (; size >= PY_GRAIN * 16; size /= 2) {
        size_t sizes = size / PY_GRAIN * (sizeof(uint32_t) + 1);
        uint8_t *all = mmap(NULL, size + sizes + PY_GRAIN, PROT_NONE, MAP_PRIVATE | MAP_ANONYMOUS | MAP_NORESERVE, -1, 0);
        if (all == MAP_FAILED) continue;
        uint8_t *base = all + (-(uintptr_t)all & (PY_GRAIN - 1));
        if (mprotect(base + size, sizes, PROT_READ | PROT_WRITE)) {
            // A smaller table may fit. Without one, C has these addresses again.
            munmap(all, size + sizes + PY_GRAIN);
            continue;
        }
        py_range.sizes = (uint32_t *)(base + size);
        py_range.apart = base + size + size / PY_GRAIN * sizeof(uint32_t);
        __atomic_store_n(&py_range.base, base, __ATOMIC_RELEASE);
        __atomic_store_n(&py_range.size, size, __ATOMIC_RELEASE);
        return;
    }
}
static void py_run_mark(size_t at, size_t count, bool used) {
    py_range.sizes[at] = py_range.sizes[at + count - 1] = (uint32_t)(count << 1 | used);
}
/* The first run that is large enough, or null. */
static uint8_t *py_run_take(size_t count) {
    size_t at, low = SIZE_MAX, total = py_range.size / PY_GRAIN;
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

/* A chunk of this size, or one that is kept and has room for the block. Without memory for it
 * the program ends, or the result is null if there is no file to name. */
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
    if (!py_range.tried) py_range_reserve(file, line);
    c = (py_chunk *)py_run_take(size / PY_GRAIN);
    if (!c && size > least && (c = (py_chunk *)py_run_take(least / PY_GRAIN))) size = least;
    if (!c && !(c = py_other_take(size))) c = py_other_take(size = least);
    py_range_unlock();
    if (!c && !file) return NULL;
    if (!c) py_fail(file, line, "out of memory");
    PY_HIDE(c, size);
    PY_SHOW(c, sizeof(*c));
    if (py_in_range(c)) PY_SCAN(c, size);
    c->size = size;
    c->fresh = (uint8_t *)(c + 1);
    return c;
}
/* Memory that goes back to the system reads as zero afterwards. */
static void py_chunk_give(py_chunk *c) {
    size_t size = c->size;
    if (!py_in_range(c)) {
        py_other_give(c);
        return;
    }
    PY_UNSCAN(c, size);
#ifdef PY_REMAP
    bool gone = mmap(c, size, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS | MAP_NORESERVE | MAP_FIXED, -1, 0) != MAP_FAILED;
#else
    bool gone = !madvise(c, size, MADV_DONTNEED);
#endif
    if (!gone) {
        PY_SHOW(c, size);
        memset(c, 0, size);
    }
    // A sanitizer takes what mmap returns for new memory and shows it.
    PY_HIDE(c, size);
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
/* Tell the chunk in use how far it was used. */
static inline void py_arena_note(py_arena *a) {
    uint8_t *used = a->fresh > a->next ? a->fresh : a->next;
    if (a->chunk && a->chunk->fresh < used) a->chunk->fresh = used;
}
static inline uint8_t *py_chunk_end(py_chunk *c) { return (uint8_t *)c + c->size; }
/* The current chunk has no room for this block. One that would take much of a new chunk
 * gets a chunk of its own, and the current one stays. */
__attribute__((noinline)) static uint8_t *py_arena_more(py_arena *a, size_t room, bool *used, const char *file, int line) {
    size_t step = a->step ? a->step : PY_GRAIN;
    if (room > SIZE_MAX / 2 && !file) return NULL;
    if (room > SIZE_MAX / 2) py_fail(file, line, "out of memory");
    bool apart = room > step / 4 || room > PY_GRAIN * 4;
    py_chunk *c = py_chunk_take(room, apart ? 0 : step, file, line);
    if (!c) return NULL;
    uint8_t *p = (uint8_t *)(c + 1);
    if (!apart && step < (size_t)1 << 26) a->step = 2 * step;
    c->next = a->chunks;
    c->before = NULL;
    if (c->next) c->next->before = c;
    a->chunks = c;
    *used = p < c->fresh;
    if (apart) {
        if (c->fresh < p + room) c->fresh = p + room;
        py_chunk_mark(c, true);
        return p;
    }
    py_arena_note(a);
    if (a != py_inner && !a->alone) {
        a->alone = true;
        a->under = a->chunk;
        a->left = a->end;
    }
    a->chunk = c;
    a->next = p + room;
    a->end = (uint8_t *)c + c->size;
    a->fresh = c->fresh;
    return a->last = p;
}
/* Outgrown storage with room for this block, or null. */
__attribute__((noinline)) static uint8_t *py_arena_again(py_arena *a, size_t room) {
    int k = 63 - __builtin_clzll(room);
    for (int last = k + 1; k <= last && k < PY_CLASSES; ++k) {
        py_outgrown *found = a->spare[k];
        if (!found || found->room < room) continue;
        a->spare[k] = found->next;
        return (uint8_t *)found;
    }
    return NULL;
}
static void *py_arena_take(size_t bytes, bool clear, const char *file, int line) {
    py_arena *a = py_now;
    size_t room = bytes > SIZE_MAX / 2 ? bytes : PY_ROOM(bytes);
    uint8_t *p = a->next, *again;
    bool used;
    if (__builtin_expect(a->spare != NULL, 0) && (again = py_arena_again(a, room))) {
        p = again;
        used = true;
    } else if (room <= (size_t)(a->end - p)) {
        a->next = p + room;
        a->last = p;
        used = p < a->fresh;
    } else {
        p = py_arena_more(a, room, &used, file, line);
        if (!p) return NULL;
    }
    p = py_block_show(p, bytes);
    return clear && used ? memset(p, 0, bytes) : p;
}
/* Give the latest block of an arena another size where it is. */
static inline bool py_arena_extend(py_arena *a, const void *p, size_t bytes) {
    if (PY_FRONT || p != a->last || bytes > (size_t)(a->end - a->last)) return false;
    uint8_t *next = a->last + PY_ROOM(bytes);
    // What a smaller block gives back was written to.
    if (next < a->next && a->fresh < a->next) a->fresh = a->next;
    a->next = next;
    return true;
}

static inline void py_arena_begin(py_arena *a, const char *file, int line) {
    (void)file, (void)line;
    static int64_t ids = 1 << 16;
    static _Thread_local int64_t id, last;
    if (id == last) last = (id = __atomic_fetch_add(&ids, 1 << 16, __ATOMIC_RELAXED)) + (1 << 16);
    py_arena *o = py_inner;
    *a = (py_arena){.outer = o, .id = id++};
    if (o) {
        a->base = a->chunk = o->alone ? o->under : o->chunk;
        a->from = a->next = o->alone ? o->left : o->next;
        if (a->base) {
            a->fresh = !o->alone && a->base->fresh < o->fresh ? o->fresh : a->base->fresh;
            a->end = py_chunk_end(a->base);
        }
        if (!o->alone) o->end = o->next;
    }
    py_inner = py_now = a;
}
/* Keep an ended or outgrown chunk for later if that is little, or return its memory. */
static void py_chunk_leave(py_chunk *c) {
    py_chunk_mark(c, false);
    PY_HIDE(c + 1, c->size - sizeof(*c));
    if (py_idle_size + c->size <= PY_IDLE) {
        py_idle_size += c->size;
        c->next = py_idle;
        py_idle = c;
    } else {
        py_chunk_give(c);
    }
}
static inline void py_arena_end(py_arena *a) {
    py_arena *o = py_inner = py_now = a->outer;
    py_arena_note(a);
    if (a->base) {
        PY_HIDE(a->from, (size_t)((a->chunk == a->base ? a->next : py_chunk_end(a->base)) - a->from));
        if (!o->alone) {
            o->end = py_chunk_end(o->chunk);
            if (o->fresh < o->chunk->fresh) o->fresh = o->chunk->fresh;
        }
    }
    for (py_chunk *c = a->chunks, *next; c; c = next) {
        next = c->next;
        py_chunk_leave(c);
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

/* The arena of this thread that this address belongs to, or null, and the chunk that it is
 * in. An inner arena has the end of a chunk that belongs to an outer one, so ask it first. */
static py_arena *py_arena_around(const uint8_t *p, py_chunk **in) {
    for (py_arena *a = py_inner; a; a = a->outer) {
        py_chunk *c = a->base;
        if (!c || p < a->from || p >= py_chunk_end(c)) {
            for (c = a->chunks; c && (size_t)(p - (uint8_t *)c) >= c->size;) c = c->next;
            if (!c) continue;
        }
        // The rest is not in use, or an arena that ended had it.
        if ((c == a->chunk && p >= a->next) || (a->alone && c == a->under && p >= a->left)) return NULL;
        *in = c;
        return a;
    }
    return NULL;
}
/* Memory of an arena stays until its block ends. */
static inline void py_free(void *p, const char *file, int line) {
    (void)file, (void)line;
    if (!py_in_arena(p)) free(p);
    else py_block_hide(p);
}
/* A collection has its storage where it is itself. Its home is the id of an arena or 1 for
 * none, with a minus sign in a variable, whose declaration set it. Another one has 0 until
 * it first grows, when the memory around it tells. This sends new memory to the home until
 * py_home_leave. No two arenas have the same id, and an inner one has the higher, so an
 * arena that ended is never taken for another. py_home_out gives the home of what is that
 * many arenas further out. */
static inline int64_t py_home_out(int count) {
    py_arena *a = py_inner;
    while (a && count--) a = a->outer;
    return a ? a->id : 1;
}
/* The home that a collection without storage has through the memory around it. */
__attribute__((noinline, pure)) static int64_t py_home_near(const int64_t *home) {
    py_chunk *in;
    py_arena *a = py_arena_around((const uint8_t *)home, &in);
    return a ? a->id : 1;
}
static inline int64_t py_home_at(const int64_t *home) { return py_in_arena(home) ? py_home_near(home) : 1; }
PY_COLD _Noreturn void py_strayed(const char *file, int line) {
    const char *type = "Builder", *growth = "Builder.add or add_byte, or a call on a JsonWriter";
    char text[512], where[160] = "";
    if (!strcmp(file, "<std/list>")) type = "List", growth = "List.push, insert or reserve, or Heap.push";
    if (!strcmp(file, "<std/map>")) type = "Map", growth = "Map.at or set";
#ifndef PY_TRACED
    snprintf(where, sizeof(where), "\n  It grew in %s. pylos run without --release names the line", growth);
#endif
    (void)growth;
    snprintf(text, sizeof(text), "growth of a %s whose arena ended or runs on another thread%s\n"
             "  If it ended, make the %s outside of that arena, so that it can outlive it\n"
             "  If another thread runs it, only that thread can add to the %s", type, where, type, type);
    py_fail(file, line, text);
}
static inline int64_t py_home_enter(int64_t *home, const char *file, int line) {
    int64_t was = (int64_t)py_now;
    py_arena *a = py_inner;
    if (*home) {
        int64_t id = *home < 0 ? -*home : *home;
        while (a && a->id > id) a = a->outer;
        if (id > 1 && (!a || a->id != id)) py_strayed(file, line);
    } else {
        a = NULL;
        py_chunk *in;
        if (py_in_arena(home) && !(a = py_arena_around((uint8_t *)home, &in))) py_strayed(file, line);
        *home = a ? a->id : 1;
    }
    py_now = a;
    return was;
}
static inline void py_home_leave(int64_t was) { py_now = (py_arena *)was; }

/* A collection of the library has moved out of this block. This frees it, and nothing may
 * do so again. If it lies in an arena, that is the one that new memory comes from. A block
 * apart then goes back at once, maybe to C. Others wait for the next block of their size.
 * A sanitized program keeps them, to notice every later use. */
__attribute__((noinline)) static void py_arena_outgrown(uint8_t *p, size_t bytes) {
    py_arena *a = py_now;
    size_t room = PY_ROOM(bytes);
    if (!py_in_arena(p)) {
        free(p);
        return;
    }
    py_block_hide(p);
    if (PY_FRONT || !a || room < 32) return;
    if (py_block_apart(p)) {
        py_chunk *c = (py_chunk *)p - 1;
        if (c->next) c->next->before = c->before;
        if (c->before) c->before->next = c->next;
        else a->chunks = c->next;
        py_chunk_leave(c);
        return;
    }
    if (p == a->last) a->last = NULL;
    if (!a->spare) {
        // The first one that is large enough holds the lists of the others.
        if (room >= PY_CLASSES * sizeof(*a->spare)) a->spare = memset(p, 0, PY_CLASSES * sizeof(*a->spare));
        return;
    }
    int k = 63 - __builtin_clzll(room);
    if (k >= PY_CLASSES) return;
    *(py_outgrown *)p = (py_outgrown){a->spare[k], room};
    a->spare[k] = (py_outgrown *)p;
}

/* The size of the old block is unknown, so copy what can belong to it. */
PY_COLD void *py_arena_resize(void *old, size_t size, const char *file, int line) {
    py_chunk *c;
    py_arena *a = py_arena_around(old, &c), *now = py_now;
    if (!a) py_fail(file, line, "resize of memory from an arena that ended, or that another thread runs");
    if (py_arena_extend(a, old, size)) return old;
    size_t most;
#ifdef PY_SANITIZED
    PY_SHOW((uint8_t *)old - PY_FRONT, PY_FRONT);
    memcpy(&most, (uint8_t *)old - PY_FRONT, sizeof(most));
#else
    most = (size_t)((c == a->chunk ? a->next : c->fresh) - (uint8_t *)old);
#endif
    py_now = a;
    void *fresh = py_arena_take(size, false, file, line);
    py_now = now;
    // How long the old block was is not known, so this can reach into the new one behind it.
    memmove(fresh, old, size < most ? size : most);
    py_free(old, file, line);
    return fresh;
}
static inline void *py_resize(void *old, size_t size, const char *file, int line) {
    return py_in_arena(old) ? py_arena_resize(old, size, file, line) : realloc(old, size);
}
/* A program that declares C's free or realloc gets these. The call notes its place. */
static _Thread_local const py_place *py_here;
void py_c_free(void *p) { py_free(p, "free", 0); }
void *py_c_realloc(void *old, size_t size) {
    return py_here ? py_resize(old, size, py_here->file, py_here->line) : py_resize(old, size, "spawn", 1);
}
