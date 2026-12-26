/* Where an error happened. A program without optimization has a table of its lines, and
 * an optimized one that checks its use of memory notes places before it uses them. */
typedef struct { const char *name, *file; int line; } py_function;
extern const py_function py_functions[]; // the first and the last are empty
/* Where the registers of an interrupted thread are, in words. The layout belongs to each
 * system's binary interface. The command-line suite compares it with the headers. */
#define PY_CONTEXT
#if defined(__APPLE__) && defined(__aarch64__)
enum { PY_MACHINE = 6, PY_FRAME = 31, PY_STACK = 33, PY_PC = 34 };
#elif defined(__APPLE__)
enum { PY_MACHINE = 6, PY_FRAME = 8, PY_STACK = 9, PY_PC = 18 };
#elif defined(__linux__) && defined(__aarch64__)
enum { PY_FRAME = 52, PY_STACK = 54, PY_PC = 55 };
#elif defined(__linux__) && defined(__x86_64__)
enum { PY_FRAME = 15, PY_STACK = 20, PY_PC = 21 };
#else
#undef PY_CONTEXT
#endif

#ifdef PY_SITES
/* An optimizer merges and moves statements, and functions into their callers, so neither an
 * address nor a chain of frames says exactly where a program is. Each check has its line
 * with it, and the line that its statement starts on. For an error in the library, py_here is
 * the program's call into it. Before the
 * program reaches for memory that the heap does not know, or calls C, it notes where it is.
 * Nothing else can fault, except where the heap had to use the last memory that the system
 * gave. Then a fault behind it has no line. See py_at_end. */
static void py_trace(py_failure *f, uintptr_t pc, uintptr_t frame, uintptr_t high) {
    int line = 0;
    (void)pc, (void)frame, (void)high;
    if (!py_in_library(f->at.file) || !py_here || !py_here->file || py_in_library(py_here->file)) return;
    f->library = f->at;
    f->library.function = "the library";
    // The function that this line of the library is in.
    for (const py_function *item = py_functions + 1; item->file; ++item) {
        if (item->line < line || item->line > f->at.line || strcmp(item->file, f->at.file) || !item->name) continue;
        line = item->line;
        f->library.function = item->name;
    }
    f->at = py_here[1];
}
#ifdef __APPLE__
extern const char py_image[] __asm__("section$start$__TEXT$__text"), py_image_end[] __asm__("section$end$__TEXT$__text");
#else
extern const char py_image[] __asm__("__executable_start"), py_image_end[] __asm__("etext");
#endif
static bool py_trace_signal(py_failure *f, const void *context, uintptr_t fault, uintptr_t high) {
    const uintptr_t *words = context;
    if (py_site && !py_at_end(fault)) f->at = py_site[1];
    py_trace(f, 0, fault, high);
#ifndef PY_CONTEXT
    return true;
#else
#if defined(__APPLE__)
    words = (const uintptr_t *)words[PY_MACHINE];
#endif
    uintptr_t pc = words[PY_PC] & (((uintptr_t)1 << 48) - 1);
    return pc >= (uintptr_t)py_image && pc < (uintptr_t)py_image_end;
#endif
}
#else
/* The lines of a debug build, for the places in an error. The table costs no
 * instructions. Each statement leaves its address and line in a section of its
 * own, and a failure looks up the return addresses in the chain of frames.
 *
 * This relies on code without optimization, where statements stay in order and
 * every function keeps its frame pointer. */
// Frames and the table are not objects a sanitizer knows.
#define PY_RAW __attribute__((no_sanitize("address")))
#if defined(__APPLE__)
#define PY_CODE __attribute__((section("__TEXT,__pycode,regular,pure_instructions")))
#define PY_LINES ".pushsection __TEXT,__pylines\n"
// The linker needs a symbol to measure from. It takes the place of an entry.
#define PY_ORIGIN "_py_lines_origin"
PY_RAW __attribute__((used, section("__TEXT,__pylines"))) static const int32_t py_lines_origin[2] = {0, 0};
extern const char py_code_start[] __asm__("section$start$__TEXT$__pycode"), py_code_end[] __asm__("section$end$__TEXT$__pycode");
extern const int32_t py_lines_start[] __asm__("section$start$__TEXT$__pylines"), py_lines_end[] __asm__("section$end$__TEXT$__pylines");
#else
#define PY_CODE __attribute__((section("pycode")))
// Without .balign the table can start at any address.
#define PY_LINES ".pushsection pylines,\"a\"\n.balign 4\n"
#define PY_ORIGIN "."
extern const char py_code_start[] __asm__("__start_pycode"), py_code_end[] __asm__("__stop_pycode");
extern const int32_t py_lines_start[] __asm__("__start_pylines"), py_lines_end[] __asm__("__stop_pylines");
#endif
/* An entry is the distance to the code and a line, or a function's number as
 * zero or less. Number 0 is code around the program, where a list ends. */
#ifdef PY_SANITIZED
// Clang does not check the stack of a function with an ordinary __asm__ in it.
#define PY_NOTE(text) do { __label__ next; __asm__ goto(text :::: next); next:; } while (0)
#else
#define PY_NOTE(text) __asm__(text)
#endif
#define PY_LINE(n) PY_NOTE("1:\n" PY_LINES ".long 1b - " PY_ORIGIN ", " #n "\n.popsection")
#define PY_FUNCTION(symbol, n) PY_NOTE(PY_LINES ".long " PY_SYMBOL symbol " - " PY_ORIGIN ", -" #n "\n.popsection")

static bool py_inside(uintptr_t pc) { return pc >= (uintptr_t)py_code_start && pc < (uintptr_t)py_code_end; }
/* Find the function and line of an address. Only a failure does this, so it
 * reads the whole table. The compiler may emit functions in any order. */
PY_RAW static int py_where(uintptr_t pc, py_place *place) {
    uintptr_t start = 0, nearest = 0;
    int number = 0, line = 0;
    if (!py_inside(pc)) return -1;
    for (const int32_t *entry = py_lines_start; entry < py_lines_end; entry += 2) {
#if defined(__APPLE__)
        uintptr_t at = (uintptr_t)py_lines_origin + (uintptr_t)(int64_t)entry[0];
#else
        uintptr_t at = (uintptr_t)entry + (uintptr_t)(int64_t)entry[0];
#endif
        if (at > pc || !entry[0]) continue;
        if (entry[1] <= 0 && at >= start) {
            start = at;
            number = -entry[1];
        } else if (entry[1] > 0 && at >= nearest) {
            nearest = at;
            line = entry[1];
        }
    }
    if (!number) return 0;
    *place = (py_place){py_functions[number].name, py_functions[number].file, nearest >= start ? line : py_functions[number].line};
    return number;
}
/* The function of the program that a call enters, given where it returns to.
 * That is 0 for a call to C code or through a pointer. */
PY_RAW static uintptr_t py_entered(uintptr_t back) {
    uintptr_t to = 0;
#if defined(__aarch64__)
    uint32_t code = *(const uint32_t *)(back - 4);
    if (code >> 26 == 0x25) to = back - 4 + (uintptr_t)(int64_t)((int32_t)(code << 6) >> 4);
#elif defined(__x86_64__)
    int32_t distance;
    memcpy(&distance, (const char *)back - 4, sizeof(distance));
    if (*(const uint8_t *)(back - 5) == 0xe8) to = back + (uintptr_t)(int64_t)distance;
#endif
    return py_inside(to) ? to : 0;
}
/* Move to the calling frame and return where it goes on, or 0 at the end. Some
 * processors sign return addresses in the bits no address uses. */
#define PY_ADDRESS (((uintptr_t)1 << 48) - 1)
PY_RAW static uintptr_t py_outward(uintptr_t *frame, uintptr_t high) {
    uintptr_t at = *frame;
    if (at % sizeof(uintptr_t) || at >= high || high - at < 2 * sizeof(uintptr_t)) return 0;
    const uintptr_t *words = (const uintptr_t *)at;
    // Frames only go up. Any other is the last.
    *frame = words[0] > at ? words[0] : high;
    return words[1] & PY_ADDRESS;
}
static bool py_listed(const py_failure *f, const py_place *place) {
    for (int i = -1; i < f->count; ++i) {
        const py_place *other = i < 0 ? &f->at : &f->callers[i];
        if (other->line == place->line && strcmp(other->file, place->file) == 0) return true;
    }
    return false;
}
/* List each place once. Endless recursion then shows how it goes round and
 * where it began. It returns to a few addresses many thousand times, so look
 * those up only once. After a signal, the first place can be a call to C code
 * that keeps no frame of its own. Then the innermost frame belongs to the
 * program's function, and only the call to that function has a known line. */
PY_RAW static void py_trace(py_failure *f, uintptr_t pc, uintptr_t frame, uintptr_t high) {
    enum { FIRST, LIBRARY, CALLERS } looking = FIRST;
    uintptr_t seen[16], first = pc;
    int known = 0;
    for (;;) {
        py_place place;
        int i = 0;
        while (i < known && seen[i] != pc) ++i;
        int found = i < known ? -1 : py_where(pc, &place);
        if (found == 0) break;
        if (i == known && known < 16) seen[known++] = pc;
        if (found > 0) {
            if (looking == FIRST && !f->at.file && pc != first && py_entered(pc + 1)) looking = CALLERS;
            if (looking == FIRST) {
                if (f->at.file) f->at.function = place.function;
                else f->at = place;
                looking = CALLERS;
                if (py_in_library(f->at.file)) {
                    f->library = f->at;
                    looking = LIBRARY;
                }
            } else if (!py_in_library(place.file)) {
                if (looking == LIBRARY) {
                    f->at = place;
                    looking = CALLERS;
                } else if (!py_listed(f, &place)) {
                    f->more = f->count == PY_CALLERS;
                    if (f->more) break;
                    f->callers[f->count++] = place;
                }
            }
        }
        uintptr_t back = py_outward(&frame, high);
        if (!back) break;
        pc = back - 1;
    }
    if (looking == LIBRARY) f->library.file = NULL;
}
/* Where a signal interrupted a thread. The fault is the address that could not
 * be used, or 0. Return whether the thread was in the program's own code. */
PY_RAW static bool py_trace_signal(py_failure *f, const void *context, uintptr_t fault, uintptr_t high) {
    const uintptr_t *words = context;
#ifndef PY_CONTEXT
    return true;
#else
#if defined(__APPLE__)
    words = (const uintptr_t *)words[PY_MACHINE];
#endif
    uintptr_t frame = words[PY_FRAME], stack = words[PY_STACK], pc = words[PY_PC] & PY_ADDRESS;
    // After a stack overflow the memory at the stack pointer is missing too, and
    // reading it here would end the program without a report.
    bool overflow = fault < high && (fault >= stack || stack - fault <= 4096);
    // Code of the C library can use the frame register for something else.
    if (frame < stack || (overflow && frame <= fault)) frame = high;
    bool own = py_inside(pc);
    if (!own) {
        // C code that keeps no frame has its return address here, but other C
        // code can leave an old one. It has to be in the function that the
        // innermost frame belongs to. Only a test is called through a pointer.
#if defined(__aarch64__)
        uintptr_t back = words[PY_FRAME + 1] & PY_ADDRESS;
#else
        uintptr_t back = !overflow && stack < high && high - stack >= sizeof(uintptr_t) ? *(const uintptr_t *)stack : 0;
#endif
        uintptr_t next, at = frame;
        py_place place, other;
        do next = py_outward(&at, high); while (next && !py_inside(next - 1));
        uintptr_t entered = next ? py_entered(next) : 0;
        int found = py_where(back - 1, &place);
        if (found > 0 && (entered ? found == py_where(entered, &other) : !place.function && py_where(next - 1, &other) <= 0)) pc = back - 1;
    }
    py_trace(f, pc, frame, high);
    return own;
#endif
}
#endif

/* A program stops where signed arithmetic does not fit, unless it is optimized and
 * does not check its use of memory. */
PY_COLD _Noreturn void py_overflow(int64_t a, const char *op, int64_t b, const char *advice, const char *file, int line) {
    char text[192];
    snprintf(text, sizeof(text), "%lld %s %lld%s", (long long)a, op, (long long)b, advice);
    py_fail(file, line, text);
}
