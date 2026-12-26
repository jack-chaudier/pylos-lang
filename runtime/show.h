/* What a program that prints whole values has besides the functions for their types,
 * which compiler/show.pylos writes. */
struct py_around;
typedef struct {
    int left; // how many more pointers to follow
    const char *file;
    int line;
    uintptr_t start; // the stack where the program prints
    struct py_around **table; // the values around by their address, once there are many
    size_t size;
} py_showing;
/* The slices and pointers around the value being written, to notice one that leads
 * back to itself. A slice that starts where one around it does can be another part of
 * the same storage, so the length counts too. It is 0 for a pointer. */
typedef struct py_around {
    struct py_around *up;
    const void *at;
    int64_t len;
    int type;
    py_showing *all;
    size_t depth;
    struct py_around *next; // with the same place in the table
} py_around;
enum { PY_FOLLOWED = 100, PY_NEAR = 32 };
static struct py_around **py_place_around(const py_showing *all, const void *at) {
    return &all->table[((uintptr_t)at >> 4) * 0x9e3779b97f4a7c15u >> 32 & (all->size - 1)];
}
/* A deep value has too many others around each part to look at all of them. */
static bool py_shown_around(const py_around *up, const void *at, int64_t len, int type) {
    bool table = up->all->table;
    for (up = table ? *py_place_around(up->all, at) : up; up; up = table ? up->next : up->up)
        if (up->at == at && up->len == len && up->type == type) return true;
    return false;
}
static void py_go_in(py_around *now) {
    py_showing *all = now->all;
    now->depth = now->up->depth + 1;
    if (now->depth < PY_NEAR) return;
    if (now->depth >= all->size) {
        size_t size = all->size ? 2 * all->size : 4 * PY_NEAR;
        free(all->table);
        all->table = calloc(size, sizeof(*all->table));
        all->size = all->table ? size : 0;
        if (!all->table) return;
        for (py_around *up = now->up; up; up = up->up) {
            py_around **place = py_place_around(all, up->at);
            up->next = *place;
            *place = up;
        }
    }
    py_around **place = py_place_around(all, now->at);
    now->next = *place;
    *place = now;
}
static void py_go_out(py_around *now) {
    py_showing *all = now->all;
    if (now->depth < PY_NEAR || !all->table) return;
    py_around **place = py_place_around(all, now->at);
    while (*place != now) place = &(*place)->next;
    *place = now->next;
    if (now->depth > PY_NEAR) return;
    free(all->table);
    all->table = NULL;
    all->size = 0;
}
static void py_show_more(py_out *out) { py_out_str(out, py_text_of("...")); }
static void py_show_text(py_out *out, py_str s, const py_around *up) {
#ifdef PY_CHECKED
    (py_live_text)(s, up->all->file, up->all->line);
#endif
    py_show_part(out, s, 0, s.len);
}
static void py_show_address(py_out *out, const void *p) {
    if (p) py_out_ptr(out, p);
    else py_out_str(out, py_text_of("null"));
}
