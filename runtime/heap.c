/* The heap of a checked run. A freed block waits in a queue before its address
 * can come back, so an old pointer does not reach new data. One mark for every
 * 16 bytes says whether they are in use, and generated code looks at it before
 * each access through a pointer or slice. Pointers keep their size. Memory from
 * elsewhere, such as the stack or C, is outside the range and never checked. */

#include <stdarg.h>
#define PY_RESERVE (MAP_PRIVATE | MAP_ANONYMOUS | MAP_NORESERVE)

/* A span of addresses has slots of one size. A block over PY_SMALL has spans of
 * its own. Whatever goes back to the system is a multiple of PY_PAGE, the largest
 * page that systems use. */
#define PY_PAGE ((size_t)1 << 16)
#define PY_SMALL ((size_t)1 << 17)
#define PY_MARKS (PY_SPAN >> 4)
/* This much freed memory waits. Then the oldest slot is ready for a new block,
 * and a span with nothing else goes back to the system. For each slot size, a
 * run therefore holds at most what was once in use together with the queue. */
#define PY_HELD ((size_t)64 << 20)

#define PY_ENDED UINT64_MAX
/* An arena that runs, with the blocks it owns. The others came from C, when the range
 * was used up. No two regions have the same id, and an inner one has the higher. */
typedef struct py_region {
    struct py_region *outer, *next, *before; // the last two list all of them
    int64_t id;
    const py_place *at;
    const void *thread;
    py_block **blocks;
    void **others;
    size_t count, room, other_count, other_room;
} py_region;
/* The first top slots of a span had a block, and taken ones have one now or wait
 * in the queue. For a later span of a large block, next is the first one. No span
 * has the number 0, which ends a list. The kind is the class of its slots. */
typedef struct {
    size_t slot;
    py_block *ready;
    uint32_t slots, top, taken, next;
    uint8_t kind;
    bool later;
} py_span;

/* Before the first allocation no address is inside the range. open lists the
 * spans that have room, for each slot size. */
static struct {
    size_t cursor, ready, held;
    py_span *spans;
    py_block *oldest, *newest;
    uint32_t open[49];
    int32_t threads;
    bool full;
    char lock;
} py_heap = {.cursor = 1};
uint8_t *py_base = (uint8_t *)((uintptr_t)1 << 63), *py_marks;
size_t py_extent;
PY_OWN const py_place *py_here, *py_site;
PY_OWN uint64_t py_changes;
py_change py_latest[1024];
uint64_t py_epoch = 1;
void *py_followed(const void *p, const py_place *site) {
    *(const py_place *volatile *)&py_site = site;
    return (void *)(uintptr_t)p;
}
/* The innermost arena of this thread, whose address also tells threads apart, and the
 * one that new memory belongs to. */
static PY_OWN py_region *py_inner, *py_now;
static py_region *py_regions; // of all threads

#define PY_SPAN_OF(p) (&py_heap.spans[PY_OFFSET(p) / PY_SPAN])
/* Whole pages go back to the system and read as zero afterwards. */
static void py_release(void *p, size_t size) {
#ifndef __linux__
    // madvise clears memory only on Linux. This also lowers the size that other tools report.
    mmap(p, size, PROT_READ | PROT_WRITE, PY_RESERVE | MAP_FIXED, -1, 0);
#else
    madvise(p, size, MADV_DONTNEED);
#endif
}

/* A program without threads has a heap of its own, which takes no lock. */
#ifdef PY_THREADS
/* Sleeping at once is faster than waiting, because whoever holds this is done
 * very soon. */
static __attribute__((noinline, cold)) void py_wait(void) {
    while (__atomic_test_and_set(&py_heap.lock, __ATOMIC_ACQUIRE)) nanosleep(&(struct timespec){0, 1000}, NULL);
}
static inline void py_lock(void) {
    if (__builtin_expect(__atomic_test_and_set(&py_heap.lock, __ATOMIC_ACQUIRE), 0)) py_wait();
}
static void py_unlock(void) {
    __atomic_clear(&py_heap.lock, __ATOMIC_RELEASE);
}
/* Clear the first mark of a block and return it. */
static inline uint8_t py_unmark(uint8_t *mark) { return __atomic_exchange_n(mark, 0, __ATOMIC_ACQ_REL); }
#else
#define py_lock() ((void)0)
#define py_unlock() ((void)0)
static inline uint8_t py_unmark(uint8_t *mark) {
    uint8_t was = *mark;
    *mark = 0;
    return was;
}
#endif
/* What loops know about memory in use counts no more. */
static void py_forget(void) {
#ifdef PY_THREADS
    __atomic_fetch_add(&py_epoch, 1, __ATOMIC_RELEASE);
#else
    ++py_epoch;
#endif
}

/* Store a place and return its line. */
static inline __attribute__((always_inline)) uint32_t py_mark_place(const void **place, const char *file, int line) {
    bool library = py_here && py_library(file);
    *place = library ? (const void *)py_here : file;
    return library ? 0 : (uint32_t)(line + !line);
}
static py_place py_marked(const void *place, uint32_t line) {
    return line ? (py_place){NULL, place, (int)line} : *(const py_place *)place;
}

/* The report is one text, which the program adds its callers to. */
static char py_text[4096];
static size_t py_size;
static __attribute__((format(printf, 1, 2))) void py_say(const char *format, ...) {
    va_list values;
    va_start(values, format);
    size_t room = sizeof(py_text) - py_size;
    int size = vsnprintf(py_text + py_size, room, format, values);
    py_size += size < 0 ? 0 : (size_t)size < room ? (size_t)size : room - 1;
    va_end(values);
}
static void py_say_place(const char *before, py_place at) {
    py_say(at.function ? "%s%s:%d by %s" : "%s%s:%d", before, at.file, at.line, at.function);
}

static py_block *py_slot(const py_span *span, size_t i) {
    return (py_block *)(py_base + (size_t)(span - py_heap.spans) * PY_SPAN + i * span->slot);
}
/* The latest block whose slot has this address, or null. The address can be
 * outside the block itself. */
static py_block *py_find(const void *p) {
    const py_span *span = PY_SPAN_OF(p);
    if (span->later) span = &py_heap.spans[span->next];
    if (!span->slot) return NULL;
    py_block *block = py_slot(span, (size_t)((const uint8_t *)p - (uint8_t *)py_slot(span, 0)) / span->slot);
    return block->made ? block : NULL;
}
#define PY_ROOM(size) (((size) + !(size) + 15) & ~(size_t)15)
/* Most blocks are small, and a call of memset takes longer than what it does for them. */
static inline __attribute__((always_inline)) void py_set_marks(uint8_t *marks, uint8_t value, size_t count) {
    if (count > 16) {
        memset(marks, value, count);
    } else if (count >= 8) {
        memset(marks, value, 8);
        memset(marks + count - 8, value, 8);
    } else if (count >= 4) {
        memset(marks, value, 4);
        memset(marks + count - 4, value, 4);
    } else {
        marks[0] = marks[count / 2] = marks[count - 1] = value;
    }
}
/* The size is a multiple of 16 and not 0. */
static inline __attribute__((always_inline)) void py_clear(uint8_t *p, size_t size) {
    if (size > 64) {
        memset(p, 0, size);
        return;
    }
    memset(p, 0, 16);
    memset(p + size - 16, 0, 16);
    if (size <= 32) return;
    memset(p + 16, 0, 16);
    memset(p + size - 32, 0, 16);
}
/* Mark a block as in use, up to the half of the last 16 bytes where it ends. */
static inline __attribute__((always_inline)) void py_mark_used(void *p, size_t size) {
    uint8_t *marks = &PY_MARK(p);
    size_t count = PY_ROOM(size) >> 4;
    py_set_marks(marks, PY_USED, count);
    if ((size - 1) % 16 < 8) marks[count - 1] = PY_FRONT;
    else if (!size) marks[0] = PY_EMPTY;
    marks[0] |= PY_FIRST;
}
/* A block starts out as zeros up to its room. Whatever else is there now was
 * written past the end. */
static inline __attribute__((always_inline)) bool py_spilled(const py_block *block) {
    size_t room = PY_ROOM(block->size), extra = room - block->size;
    uint64_t last[2];
    if (!extra) return false;
    memcpy(last, (const uint8_t *)(block + 1) + room - sizeof(last), sizeof(last));
    // The last bytes of a word are its upper ones.
    return extra <= 8 ? last[1] >> (64 - 8 * extra) : last[1] || last[0] >> (128 - 8 * extra);
}
/* A copy of the dead block around an address, with gone null if there is none.
 * A block leaves the queue only under the lock, and could have a new owner before
 * the report ends. */
static void py_find_dead(const void *p, py_block *dead) {
    // The thread that frees it may be about to say where.
    for (int i = 0; i < 1000 && !dead->gone; ++i) {
        if (i) nanosleep(&(struct timespec){0, 1000}, NULL);
        py_lock();
        const py_block *block = py_find(p);
        bool around = block && (size_t)((const uint8_t *)p - (uint8_t *)(block + 1)) < PY_ROOM(block->size);
        if (around && __atomic_load_n(&block->gone, __ATOMIC_ACQUIRE)) *dead = *block;
        around = around && !(PY_MARK(block + 1) & PY_FIRST);
        py_unlock();
        if (!around) break;
    }
}

static void py_problem(const char *problem) {
    // Two threads may find the same mistake at once. The first one reports it.
    static char reported;
    while (__atomic_test_and_set(&reported, __ATOMIC_ACQ_REL)) nanosleep(&(struct timespec){1, 0}, NULL);
    py_say("%s", problem);
}
static void py_describe(const py_block *block) {
    py_say("\n  %llu bytes", (unsigned long long)block->size);
    py_say_place(" allocated at ", py_marked(block->made, block->made_line));
    if (!block->gone) return;
    py_place at = py_marked(block->gone, block->note);
    if (block->index != PY_ENDED) {
        py_say_place(", freed at ", at);
        if (block->region) py_say("\n  It is memory of an arena, which releases it at the end, so it needs no free");
    } else py_say(", released when the arena that began at %s:%d ended", at.file, at.line);
}
static _Noreturn void py_overrun(const py_block *block, const char *file, int line) {
    py_problem("write past the end of allocated memory");
    py_describe(block);
    py_say(". The write came earlier");
    py_misused(file, line, py_text);
}
#define PY_CHECK(size) ((uint64_t)(size) % 65521 ^ 0x5a5a)
/* A block whose size no longer agrees with its check was written over from the
 * block before it, and can say nothing about itself. Without a file, the place
 * of the report is where that block was allocated. */
static __attribute__((noinline, cold)) void py_not_intact(const py_block *block, const char *file, int line) {
    const py_block *before = (const uint8_t *)block > py_base ? py_find((const uint8_t *)block - 1) : NULL;
    if (before && before != block && before->check == PY_CHECK(before->size)) {
        py_place at = py_marked(before->made, before->made_line);
        py_overrun(before, file ? file : at.file, file ? line : at.line);
    }
    py_problem("write past the end of allocated memory");
    py_say("\n  It reached the header of the next block, so neither can be named. The write came earlier");
    py_misused(file ? file : "?", line, py_text);
}
static inline __attribute__((always_inline)) void py_intact(const py_block *block, const char *file, int line) {
    if (__builtin_expect(block->check != PY_CHECK(block->size), 0)) py_not_intact(block, file, line);
}
static const char py_unknown[] = "\n  The pointer is out of bounds, or its memory was freed long ago";
_Noreturn void py_dead(const void *p, const char *file, int line, bool key) {
    py_block dead = {0};
    py_find_dead(p, &dead);
    const char *by = dead.gone ? py_marked(dead.gone, dead.note).function : NULL;
    const py_block *block = dead.gone || !(PY_MARK(p) & PY_PARTS) ? NULL : py_find(p);
    if (block && (size_t)((const uint8_t *)p - (uint8_t *)(block + 1)) >= block->size) {
        py_problem("access outside allocated memory");
        py_say("\n  The pointer is past the end of its memory");
        py_describe(block);
    } else if (!dead.gone && PY_MARK(p) & PY_PARTS) {
        py_problem("use of a removed entry");
        py_say("\n  Its key was removed from the map. Copy the value first, or look the key up again");
    } else if (!dead.gone) {
        py_problem("access outside allocated memory");
        py_say(py_unknown);
    } else if (dead.index == PY_ENDED) {
        py_problem("use of memory from an arena that ended");
        py_describe(&dead);
    } else if (by && strchr(by, '.') && !strstr(by, ".free")) {
        // Only methods of a collection move its storage. Functions such as free_all free
        // what the program gives them.
        py_problem("stale view");
        py_say_place("\n  the collection changed at ", py_marked(dead.gone, 0));
        py_say(", which can move its contents\n  Take a view or pointer again after a change, or use an index");
    } else {
        py_problem("use of freed memory");
        py_describe(&dead);
    }
    if (key && strcmp(file, "<std/map>") == 0)
        py_say("\n  This is a key of the map. Keys are borrowed, so keep their bytes until the map is freed");
    py_misused(file, line, py_text);
}
bool py_usable(const void *p) {
    return !PY_INSIDE(p) || PY_MARK(p) & PY_USED || PY_MARK(p) & PY_HALF(p);
}
/* Whether a block that is in use starts at an address. */
static bool py_whole(const void *p) {
    return PY_INSIDE(p) && PY_MARK(p) & PY_FIRST && !(PY_OFFSET(p) & 15);
}
/* The check before an access. */
void py_live(const void *p, const char *file, int line) {
    if (!py_usable(p)) py_dead(p, file, line, false);
}
void py_live_text(py_str s, const char *file, int line) {
    if (!s.len) return;
    if (!py_usable(s.data)) py_dead(s.data, file, line, true);
    if (!py_usable(s.data + s.len - 1)) py_dead(s.data + s.len - 1, file, line, true);
}
/* Whether all of this is in one block, and in use. It can say no when it does not know. */
bool py_all_live(const void *p, int64_t bytes) {
    if (!PY_INSIDE(p) || bytes <= 0) return false;
    const py_block *block = py_find(p);
    if (!block || !py_whole(block + 1) || block->note & PY_EXPIRED) return false;
    size_t at = (size_t)((const uint8_t *)p - (const uint8_t *)(block + 1));
    return at < block->size && (size_t)bytes <= block->size - at;
}
/* C may get the address just past a block, or a block without any bytes, with a
 * length of zero. */
void py_live_for_c(const void *p, const char *file, int line) {
    if (!py_usable(p) && !py_usable((const uint8_t *)p - 1) && !py_whole(p)) py_dead(p, file, line, false);
}

/* Reserve addresses without using memory. A limit on them can refuse. Marks take
 * a sixteenth of the range, and the list of spans follows. */
void py_reserve(void) {
    for (int bits = 38; bits >= 30; bits -= 2) {
        size_t size = (size_t)1 << bits, spans = size / PY_SPAN * sizeof(py_span);
        uint8_t *base = mmap(NULL, size + size / 16 + spans + PY_PAGE, PROT_READ, PY_RESERVE, -1, 0);
        if (base == (uint8_t *)-1) continue;
        size_t shift = -(uintptr_t)base & (PY_PAGE - 1);
        base += shift;
        if (mprotect(base + size + size / 16, spans, PROT_READ | PROT_WRITE)) {
            munmap(base - shift, size + size / 16 + spans + PY_PAGE);
            break;
        }
        py_marks = base + size;
        py_heap.spans = (py_span *)(base + size + size / 16);
        __atomic_store_n(&py_base, base, __ATOMIC_RELEASE);
        __atomic_store_n(&py_extent, size, __ATOMIC_RELEASE);
        return;
    }
    py_heap.full = true;
}
/* Free spans in a row, or null. Every address gets a turn before one returns. */
static __attribute__((noinline)) py_span *py_claim(size_t slot, int kind) {
    if (!py_extent) {
        static bool told;
        if (!py_heap.full) py_reserve();
        if (!py_extent && !told) fputs("pylos: cannot reserve address space, so this run does not check memory\n", stderr);
        told = !py_extent;
    }
    // The last span that is ready stays free, see PY_LARGE.
    size_t limit = py_extent ? py_extent / PY_SPAN - 1 : 0, count = (slot + PY_SPAN - 1) / PY_SPAN, found = 0;
    for (size_t looked = 0; count <= limit && looked < limit + count; ++looked) {
        if (py_heap.cursor >= limit) py_heap.cursor = 1, found = 0;
        const py_span *next = &py_heap.spans[py_heap.cursor++];
        found = next->slot || next->later ? 0 : found + 1;
        if (found < count) continue;
        size_t end = py_heap.cursor, first = end - count;
        // Linux may count writable memory against a limit, so ask for a little.
        size_t ready = (end + 16) / 16 * 16, more = ready - py_heap.ready;
        if (end >= py_heap.ready && limit != py_heap.ready) {
            if (mprotect(py_base + py_heap.ready * PY_SPAN, more * PY_SPAN, PROT_READ | PROT_WRITE) ||
                mprotect(py_marks + py_heap.ready * PY_MARKS, more * PY_MARKS, PROT_READ | PROT_WRITE)) {
                // It refuses more, so use what is ready, also the last of it. See py_at_end.
                limit = py_heap.ready, py_heap.cursor = 1, found = 0;
                continue;
            }
            py_heap.ready = ready;
        }
        for (size_t i = first; i < end; ++i) py_heap.spans[i] = (py_span){.next = (uint32_t)first, .later = true};
        py_heap.spans[first] = (py_span){.slot = slot, .slots = slot < PY_SPAN ? (uint32_t)(PY_SPAN / slot) : 1, .kind = (uint8_t)kind};
        return &py_heap.spans[first];
    }
    return NULL;
}
/* Whether an address is in the range, and the last span that is ready has blocks, which it only
 * has where the system gives no more memory. An access can then start in that span, where no
 * check notes its place, and end behind it. */
bool py_at_end(uintptr_t at) {
    return at - (uintptr_t)py_base < py_extent && py_heap.ready && (py_heap.spans[py_heap.ready - 1].slot || py_heap.spans[py_heap.ready - 1].later);
}
/* Round a size up to that of its slot and return the class. Small slots have four
 * sizes for each doubling. Large ones are class 0. */
static inline __attribute__((always_inline)) int py_class(size_t *size) {
    if (*size > PY_SMALL) {
        *size = (*size + PY_SPAN - 1) & ~(PY_SPAN - 1);
        return 0;
    }
    size_t units = (*size + 15) / 16 - 1;
    int shift = units < 8 ? 0 : 61 - __builtin_clzll(units);
    units = (units >> shift) + 1;
    *size = units << shift << 4;
    return shift * 4 + (int)units;
}
/* What a freed block still holds. A large one gives up the rest at once. */
static size_t py_held(size_t slot) {
    return slot < PY_SPAN ? slot : PY_PAGE;
}
/* Let the oldest freed blocks go until this much is held. */
static void py_trim(size_t most) {
    while (py_heap.held > most) {
        py_block *block = py_heap.oldest;
        py_heap.oldest = *block->next;
        // It was freed long ago, so the cache does not have it. The next call needs it.
        if (py_heap.oldest) {
            __builtin_prefetch(py_heap.oldest, 1);
            __builtin_prefetch(py_heap.oldest->next, 1);
        }
        py_span *span = PY_SPAN_OF(block);
        size_t slot = span->slot;
        uint32_t number = (uint32_t)(span - py_heap.spans), *open = &py_heap.open[span->kind];
        py_heap.held -= py_held(slot);
        if (span->taken-- == span->slots) {
            span->next = *open;
            *open = number;
        }
        *block->next = span->ready;
        span->ready = block;
        if (span->taken) continue;
        while (*open != number) open = &py_heap.spans[*open].next;
        *open = span->next;
        block = py_slot(span, 0);
        py_release(block, slot < PY_SPAN ? PY_SPAN : PY_PAGE);
        py_release(&PY_MARK(block), PY_MARKS);
        memset(span, 0, (slot + PY_SPAN - 1) / PY_SPAN * sizeof(*span));
    }
}

/* A slot for this many bytes, or null when the range is used up. */
static py_block *py_take(size_t size) {
    int kind = py_class(&size);
    uint32_t *open = &py_heap.open[kind];
    py_block *block = NULL;
    py_lock();
    py_span *span;
    // A block that is not checked is worse than a short queue.
    while (!(span = *open ? &py_heap.spans[*open] : py_claim(size, kind)) && py_heap.held) py_trim(0);
    if (span) {
        if (!*open) *open = (uint32_t)(span - py_heap.spans);
        if (span->top < span->slots) {
            block = py_slot(span, span->top++);
        } else {
            block = span->ready;
            span->ready = *block->next;
        }
        if (++span->taken == span->slots) *open = span->next;
        block->gone = NULL;
    }
    py_unlock();
    return block;
}
/* Queue a freed block. */
static inline void py_give(py_block *block, size_t slot) {
    py_lock();
    *block->next = NULL;
    *(py_heap.oldest ? py_heap.newest->next : &py_heap.oldest) = block;
    py_heap.newest = block;
    py_heap.held += py_held(slot);
    if (py_heap.held > PY_HELD) py_trim(PY_HELD);
    py_unlock();
}

/* Make room for one more pointer in a list. */
static void py_extend(void *list, size_t count, size_t *room, const char *file, int line) {
    void *old;
    if (count < *room) return;
    *room = 2 * count + 16;
    memcpy(&old, list, sizeof(old));
    old = realloc(old, *room * sizeof(old));
    if (!old) py_misused(file, line, "out of memory");
    memcpy(list, &old, sizeof(old));
}
/* These lists take the lock, because another thread looks for its mistakes in them. */
static void py_own_other(void *p, const char *file, int line) {
    if (!py_now) return;
    py_lock();
    py_extend(&py_now->others, py_now->other_count, &py_now->other_room, file, line);
    py_now->others[py_now->other_count++] = p;
    py_unlock();
}
static _Noreturn void py_foreign(const char *what, const py_block *block, const py_place *began, const char *file, int line) {
    py_problem(what);
    py_say(" of memory from an arena of another thread");
    if (block) py_describe(block);
    py_say_place("\n  That arena began at ", (py_place){NULL, began->file, began->line});
    py_misused(file, line, py_text);
}
/* Take memory from C out of the arena that owns it, and return that arena, or null. It is
 * probably recent. An arena belongs to one thread, and it alone may free or resize its
 * memory. */
static py_region *py_disown_other(const void *p, const char *what, const char *file, int line) {
    py_region *owner = NULL;
    py_place other = {0};
    py_lock();
    for (py_region *r = py_regions; r && !owner; r = r->next) {
        for (size_t i = r->other_count; i--;) {
            if (r->others[i] != p) continue;
            owner = r;
            if (r->thread != &py_inner) other = *r->at;
            else r->others[i] = r->others[--r->other_count];
            break;
        }
    }
    py_unlock();
    if (other.file) py_foreign(what, NULL, &other, file, line);
    return owner;
}

void *py_alloc(size_t size, int64_t count, const char *file, int line) {
    if (count < 0 || (size && (uint64_t)count > SIZE_MAX / size))
        py_misused(file, line, "invalid allocation size");
    size_t bytes = size * (size_t)count, room = PY_ROOM(bytes);
    py_block *block = bytes > SIZE_MAX / 2 ? NULL : py_take(room + sizeof(*block));
    if (!block) {
        // Without room in the range, memory comes from C and is not checked.
        void *p = calloc(count ? (size_t)count : 1, size);
        if (!p) py_misused(file, line, "out of memory");
        py_own_other(p, file, line);
        return p;
    }
    block->size = bytes;
    block->check = PY_CHECK(bytes);
    if (block->made) py_clear((uint8_t *)(block + 1), room);
    block->note = 0;
    block->made_line = py_mark_place(&block->made, file, line);
    block->region = py_now;
    block->index = 0;
    if (py_now) {
        py_extend(&py_now->blocks, py_now->count, &py_now->room, file, line);
        block->index = py_now->count;
        py_now->blocks[py_now->count++] = block;
    }
    py_mark_used(block + 1, bytes);
    return block + 1;
}

static _Noreturn void py_not_whole(const void *p, const char *file, int line) {
    py_block dead = {0};
    py_find_dead(p, &dead);
    if (dead.gone) {
        py_problem(dead.index == PY_ENDED ? "free of memory from an arena that ended" : "second free of the same memory");
        py_describe(&dead);
    } else if (py_usable(p)) {
        const py_block *block = py_find(p);
        py_problem("free of a part of an allocation");
        py_say("\n  The pointer is %td bytes into it. Free the original", (const uint8_t *)p - (uint8_t *)(block + 1));
        py_describe(block);
    } else {
        py_problem("free of memory that is not allocated");
        py_say(py_unknown);
    }
    py_misused(file, line, py_text);
}
/* Memory from C can be freed here, but nothing inside the program itself. Only
 * the linkers on Linux are known to name where a program starts and ends. */
#ifdef __linux__
extern const uint8_t py_image[] __asm__("__executable_start"), py_image_end[] __asm__("_end");
static void py_not_static(const void *p, const char *file, int line) {
    if ((uintptr_t)p >= (uintptr_t)py_image && (uintptr_t)p < (uintptr_t)py_image_end)
        py_misused(file, line, "free of memory that was not allocated, such as a string literal\n  Make the text with concat if a caller frees it");
}
#else
#define py_not_static(p, file, line) ((void)0)
#endif
static void py_own_region(const py_block *block, const char *what, const char *file, int line) {
    if (block->region && block->region->thread != &py_inner) py_foreign(what, block, block->region->at, file, line);
}
/* Mark a block as gone and queue it. Its first mark is cleared already. */
static inline __attribute__((always_inline)) void py_retire(py_block *block, const void *gone, uint32_t line) {
    uint8_t *p = (uint8_t *)(block + 1);
    size_t slot = PY_SPAN_OF(p)->slot;
    if (slot < PY_SPAN) {
        py_set_marks(&PY_MARK(p), 0, PY_ROOM(block->size) >> 4);
    } else {
        py_release(&PY_MARK(block), slot >> 4);
        py_release((uint8_t *)block + PY_PAGE, slot - PY_PAGE);
    }
    block->note = line;
    py_forget();
    __atomic_store_n(&block->gone, gone, __ATOMIC_RELEASE);
    py_give(block, slot);
}
/* The heap calls C for the program. The program has noted where, if its statement starts on
 * another line. */
static void py_note_call(py_place at[2], const char *file, int line) {
    const py_place *noted[] = {py_site, py_here};
    at[0] = at[1] = (py_place){NULL, file, line};
    for (int i = 0; i < 2; ++i) {
        if (noted[i] && noted[i]->line == line && !strcmp(noted[i]->file, file)) at[1] = noted[i][1];
    }
    py_site = at;
}
static __attribute__((noinline)) void py_free_other(void *p, const char *file, int line) {
    py_not_static(p, file, line);
    py_disown_other(p, "free", file, line);
    const py_place *was = py_site;
    py_place at[2];
    py_note_call(at, file, line);
    PY_BARRIER;
    free(p);
    py_site = was;
}
void py_free(void *p, const char *file, int line) {
    if (!py_whole(p)) {
        if (p && PY_INSIDE(p)) py_not_whole(p, file, line);
        if (p) py_free_other(p, file, line);
        return;
    }
    py_block *block = (py_block *)p - 1;
    py_intact(block, file, line);
    py_own_region(block, "free", file, line);
    // Of two threads that free a block at once, one finds it gone.
    if (!(py_unmark(&PY_MARK(p)) & PY_FIRST)) py_not_whole(p, file, line);
    if (py_spilled(block)) py_overrun(block, file, line);
    py_region *region = block->region;
    if (region) {
        py_block *last = region->blocks[--region->count];
        region->blocks[last->index = block->index] = last;
    }
    const void *gone;
    line = (int)py_mark_place(&gone, file, line);
    py_retire(block, gone, (uint32_t)line);
}
/* A block for the owner of another one, which it replaces. */
static void *py_alloc_beside(const py_block *block, size_t size, const char *file, int line) {
    py_region *now = py_now;
    py_own_region(block, "resize", file, line);
    py_now = block->region;
    void *p = py_alloc(1, (int64_t)size, file, line);
    py_now = now;
    return p;
}
/* The arguments of a new thread, which can outlive the arena that starts it. */
void *py_alloc_packet(size_t size, const char *file, int line) {
    py_region *now = py_now;
    py_now = NULL;
    void *p = py_alloc(1, (int64_t)size, file, line);
    py_now = now;
    return p;
}

void py_arena_open(py_arena *arena, const py_place *at) {
    static int64_t ids = 2; // 1 stands for no arena
    py_region *r = calloc(1, sizeof(*r));
    if (!r) py_misused(at->file, at->line, "out of memory");
    r->outer = py_inner;
    r->id = __atomic_fetch_add(&ids, 1, __ATOMIC_RELAXED);
    r->at = at;
    r->thread = &py_inner;
    arena->region = py_inner = py_now = r;
    py_lock();
    if ((r->next = py_regions)) r->next->before = r;
    py_regions = r;
    py_unlock();
}
void py_arena_end(py_arena *arena) {
    py_region *r = arena->region;
    py_inner = py_now = r->outer;
    py_lock();
    if (r->next) r->next->before = r->before;
    if (r->before) r->before->next = r->next;
    else py_regions = r->next;
    py_unlock();
    for (size_t i = 0; i < r->count; ++i) {
        py_block *block = r->blocks[i];
        py_intact(block, r->at->file, r->at->line);
        if (py_spilled(block)) py_overrun(block, r->at->file, r->at->line);
        block->index = PY_ENDED;
        __atomic_store_n(&PY_MARK(block + 1), 0, __ATOMIC_RELEASE);
        py_retire(block, r->at, 0);
    }
    for (size_t i = 0; i < r->other_count; ++i) free(r->others[i]);
    free(r->blocks);
    free(r->others);
    free(r);
}

/* A collection cannot grow in an arena that ended or runs on another thread. */
static _Noreturn void py_strayed(int64_t id, const char *file, int line) {
    py_place at = {0};
    py_lock();
    for (py_region *r = py_regions; r; r = r->next) if (r->id == id) at = *r->at;
    py_unlock();
    if (!at.file) py_misused(file, line, "growth of a collection whose arena ended\n  Make it outside of that arena, so that it can outlive it");
    py_problem("growth of a collection in an arena of another thread");
    py_say("\n  That arena began at %s:%d. Only the thread that runs it can add to the collection\n  Fill one that this thread makes, or make this one outside of every arena", at.file, at.line);
    py_misused(file, line, py_text);
}
/* A collection has its storage where it is itself. Its home is the id of an arena or 1 for
 * none, with a minus sign in a variable, whose declaration set it. Another one has 0 until
 * it first grows, when the memory around it tells. This sends new memory to the home until
 * py_home_leave. py_home_out gives the home of what is that many arenas further out. */
int64_t py_home_out(int count) {
    py_region *r = py_inner;
    while (r && count--) r = r->outer;
    return r ? r->id : 1;
}
int64_t py_home_at(const int64_t *home) {
    py_region *r = PY_INSIDE(home) && py_usable(home) ? py_find(home)->region : NULL;
    return r ? r->id : 1;
}
int64_t py_home_enter(int64_t *home, const char *file, int line) {
    int64_t was = (int64_t)py_now;
    py_region *r = py_inner, *around = PY_INSIDE(home) && py_usable(home) ? py_find(home)->region : NULL;
    if (*home) {
        int64_t id = *home < 0 ? -*home : *home;
        while (r && r->id > id) r = r->outer;
        if (id > 1 && (!r || r->id != id)) py_strayed(id, file, line);
    } else {
        while (r && r != around) r = r->outer;
        if (r != around) py_strayed(around->id, file, line);
        *home = r ? r->id : 1;
    }
    py_now = r;
    return was;
}
void py_home_leave(int64_t was) { py_now = (py_region *)was; }

void *py_resize(void *old, size_t size, const char *file, int line) {
    if (old && !PY_INSIDE(old)) {
        py_not_static(old, file, line);
        py_region *now = py_now, *owner = py_disown_other(old, "resize", file, line);
        const py_place *was = py_site;
        py_place at[2];
        py_note_call(at, file, line);
        PY_BARRIER;
        old = realloc(old, size + !size);
        py_site = was;
        if (!old) py_misused(file, line, "out of memory");
        py_now = owner;
        py_own_other(old, file, line);
        py_now = now;
        return old;
    }
    if (old && !py_whole(old)) py_not_whole(old, file, line);
    if (old) py_intact((py_block *)old - 1, file, line);
    size_t kept = old ? ((py_block *)old - 1)->size : 0;
    void *fresh = old ? py_alloc_beside((py_block *)old - 1, size, file, line) : py_alloc(1, (int64_t)size, file, line);
    if (kept) memcpy(fresh, old, kept < size ? kept : size);
    py_free(old, file, line);
    return fresh;
}

/* A program that declares C's free or realloc gets these. A new thread that does
 * nothing else has no py_here. */
static py_place py_called(void) {
    return py_here ? *py_here : (py_place){NULL, "spawn", 1};
}
void py_c_free(void *p) {
    py_place at = py_called();
    py_free(p, at.file, at.line);
}
void *py_c_realloc(void *old, size_t size) {
    py_place at = py_called();
    // C's realloc of null is its malloc, which an arena does not own either.
    return old ? py_resize(old, size, at.file, at.line) : py_alloc_packet(size, at.file, at.line);
}

/* A program took a view of this storage or a pointer into it. */
void py_lend(const void *p) {
    if (!py_whole(p)) return;
    uint32_t *note = &((py_block *)p - 1)->note;
#ifdef PY_THREADS
    if (!(__atomic_load_n(note, __ATOMIC_RELAXED) & 1)) __atomic_fetch_or(note, 1, __ATOMIC_RELAXED);
#else
    *note |= 1;
#endif
}
void py_lend_inside(const void *p) {
    if (py_whole(p)) {
        py_lend(p);
        return;
    }
    // Programs often take many views of one block, and to find it takes time.
    static PY_OWN const void *latest;
    if (py_whole(latest)) {
        const py_block *last = (const py_block *)latest - 1;
        if ((size_t)((const uint8_t *)p - (const uint8_t *)latest) < last->size && __atomic_load_n(&last->note, __ATOMIC_RELAXED) & 1) return;
    }
    // The part at p can be a removed entry of a map, while the rest is in use.
    const py_block *block = PY_INSIDE(p) ? py_find(p) : NULL;
    if (block) py_lend(latest = block + 1);
}
/* A collection changes. If its storage was lent, move it, so that the next use of
 * an older view is caught even when there was room for the change. Storage that
 * the library did not allocate stays, and so does what List.reserve promised.
 * Large blocks can only move so often, because copying them takes time. Storage in an
 * arena of another thread stays too. A change that needs no more storage is allowed there,
 * as in an optimized program, and only that thread could move it. */
void py_renew(void *slot, int64_t bytes, const char *file, int line) {
    static PY_OWN uint64_t copied;
    void *old;
    memcpy(&old, slot, sizeof(old));
    ++py_changes;
    if (!py_whole(old)) return;
    py_block *block = (py_block *)old - 1;
    if (block->region && block->region->thread != &py_inner) return;
    if (!(block->note & 1) || block->size != (size_t)bytes || block->made_line || strcmp(py_marked(block->made, 0).function, "List.reserve") == 0 ||
        copied + block->size > ((uint64_t)64 << 20) + 256 * py_changes) return;
    copied += block->size;
    py_block *fresh = (py_block *)py_alloc_beside(block, (size_t)bytes, file, line) - 1;
    memcpy(fresh + 1, old, block->size);
    if (PY_INSIDE(fresh)) fresh->made = block->made;
    old = fresh + 1;
    memcpy(slot, &old, sizeof(old));
    py_free(block + 1, file, line);
}

void (py_note_count)(const void *p, int64_t count, const char *file, int line) {
    (void)file, (void)line;
    py_keep_count(p, count);
}
bool py_same_count(const void *p, int64_t count) {
    return PY_NOTED(p) && PY_COUNT_OF(p) == PY_COUNTED(count);
}
void py_note_taken(const void *p, int64_t count, bool *same, const py_place *site) {
    if (!*same || py_same_count(p, count)) return;
    *same = false;
    py_change *change = PY_CHANGE(p);
    if (__atomic_load_n(&change->of, __ATOMIC_ACQUIRE) != p) {
        __atomic_store_n(&change->of, NULL, __ATOMIC_RELEASE);
        __atomic_store_n(&change->at, NULL, __ATOMIC_RELEASE);
    }
    __atomic_store_n(&change->taken, PY_COUNTED(count), __ATOMIC_RELEASE);
    __atomic_store_n(&change->early, site, __ATOMIC_RELEASE);
    __atomic_store_n(&change->of, p, __ATOMIC_RELEASE);
}
void (py_check_count)(const void *p, int64_t count, const char *file, int line) {
    if (!PY_INSIDE(p)) return;
    uint32_t note = PY_NOTED(p) ? PY_COUNT_OF(p) : 0;
    if (note == PY_COUNTED(count)) return;
    py_change change = {0};
    if (__atomic_load_n(&PY_CHANGE(p)->of, __ATOMIC_ACQUIRE) == p) {
        change.at = __atomic_load_n(&PY_CHANGE(p)->at, __ATOMIC_ACQUIRE);
        change.early = __atomic_load_n(&PY_CHANGE(p)->early, __ATOMIC_ACQUIRE);
        if (__atomic_load_n(&PY_CHANGE(p)->taken, __ATOMIC_ACQUIRE) != PY_COUNTED(count)) change.early = NULL;
    }
    // Storage that is gone and was not just taken for a call is a stale view, as elsewhere.
    if (!note && !change.early) return;
    // The compiler checks a Map for print and == at the program's own line.
    bool heap = strcmp(file, "<std/heap>") == 0;
    py_place at = change.at ? *change.at : (py_place){0};
    if (change.early) {
        py_problem(heap ? "a later part of the same expression changed this Heap after it was taken" : "a later part of the same expression changed this Map after it was taken");
        if (!note) {
            py_block dead = {0};
            py_find_dead(p, &dead);
            if (dead.gone) at = py_marked(dead.gone, dead.note);
        }
        py_say("\n  That part is at %s:%d", change.early->file, change.early->line);
        if (at.file) py_say_place(", and the change at ", at);
        py_say("\n  %s", change.early->function);
        py_misused(file, line, py_text);
    }
    py_problem(heap ? "a copy of this Heap changed the items that they share" : "a copy of this Map changed the entries that they share");
    if (at.file) py_say_place("\n  The copy changed at ", at);
    py_say("\n  Change a %s through one variable, or give a function a pointer to it, a *%s", heap ? "Heap" : "Map", heap ? "Heap[T]" : "Map[K, V]");
    py_misused(file, line, py_text);
}

/* A part of a block has no use any more. The rest of it stays. */
void py_expire(const void *p, int64_t bytes) {
    if (!PY_INSIDE(p)) return;
    const uint8_t *end = (const uint8_t *)p + bytes;
    py_block *block = py_find(p);
    if (block) __atomic_fetch_or(&block->note, PY_EXPIRED, __ATOMIC_RELAXED);
    py_forget();
    for (const uint8_t *half = (const uint8_t *)p + (-(uintptr_t)p & 7); end - half >= 8; half += 8) {
        if (PY_MARK(half) & PY_USED) PY_MARK(half) ^= PY_USED | PY_PARTS;
        PY_MARK(half) &= ~PY_HALF(half);
    }
}

void py_revive(const void *p, int64_t bytes) {
    if (!py_whole(p)) return;
    py_mark_used((void *)p, (size_t)bytes);
    __atomic_fetch_and(&((py_block *)p - 1)->note, ~PY_EXPIRED, __ATOMIC_RELAXED);
}

/* What is still in use, by the line that allocated it. A thread that still runs may
 * free its memory, so say nothing then. */
typedef struct {
    py_place at;
    uint64_t count, bytes;
} py_leak;
static void py_add_leak(py_leak *leaks, size_t limit, const py_block *block) {
    py_place at = py_marked(block->made, block->made_line);
    // The test runner has its own reports in memory when it starts a test.
    if (strcmp(at.file, "pylos test") == 0) return;
    // The last entry also collects the places that find no other.
    size_t i = 0;
    while (i < limit - 1 && leaks[i].count && (leaks[i].at.line != at.line || strcmp(leaks[i].at.file, at.file) || leaks[i].at.function != at.function)) ++i;
    if (!leaks[i].count++) leaks[i].at = at;
    leaks[i].bytes += block->size;
}
/* Describe it, with the first place in *first. */
bool py_leaked(py_place *first, const char **text) {
    enum { limit = 20 };
    py_leak leaks[limit] = {0};
    if (__atomic_load_n(&py_heap.threads, __ATOMIC_ACQUIRE)) return false;
    for (py_span *span = py_heap.spans; span < py_heap.spans + py_heap.ready; ++span) {
        for (uint32_t i = 0; i < span->top; ++i) {
            const py_block *block = py_slot(span, i);
            if (!py_whole(block + 1)) continue;
            py_intact(block, NULL, 0);
            if (py_spilled(block)) {
                py_place at = py_marked(block->made, block->made_line);
                py_overrun(block, at.file, at.line);
            }
            py_add_leak(leaks, limit, block);
        }
    }
    py_size = 0;
    for (size_t i = 0; i < limit && leaks[i].count; ++i) {
        py_leak *leak = &leaks[i];
        if (i) py_say("\n  %s:%d: ", leak->at.file, leak->at.line);
        py_say("leak: %llu bytes in %llu block%s", (unsigned long long)leak->bytes, (unsigned long long)leak->count, leak->count == 1 ? "" : "s");
        py_say(leak->at.function ? " allocated by %s, never freed" : ", never freed", leak->at.function);
        if (i == limit - 1) py_say(", here and in other places");
    }
    *first = leaks[0].at;
    *text = py_text;
    return leaks[0].count != 0;
}
/* A thread starts or ends. */
void py_threads(int change) {
    __atomic_add_fetch(&py_heap.threads, change, __ATOMIC_ACQ_REL);
}
