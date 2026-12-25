/* What a program that prints whole values has besides the functions for their types,
 * which compiler/show.pylos writes. */
typedef struct {
    int left; // how many more pointers to follow
    bool brief; // for a failed assertion, which shows only the part that matters
    int64_t from; // the first item that matters in the outermost slice
    const char *file;
    int line;
} py_showing;
/* The slices and pointers around the value being written, to notice one that leads
 * back to itself. A slice that starts where one around it does can be another part of
 * the same storage, so the length counts too. It is 0 for a pointer. */
typedef struct py_around {
    const struct py_around *up;
    const void *at;
    int64_t len;
    int type;
    py_showing *all;
} py_around;
enum { PY_FOLLOWED = 100, PY_SHOWN_ITEMS = 20 };
static bool py_shown_around(const py_around *up, const void *at, int64_t len, int type) {
    for (; up; up = up->up)
        if (up->at == at && up->len == len && up->type == type) return true;
    return false;
}
static void py_show_more(py_out *out) { py_out_str(out, py_text_of("...")); }
static void py_show_text(py_out *out, py_str s, const py_around *up) {
    if (up->all->brief) {
        py_show_str(out, s);
        return;
    }
#ifdef PY_CHECKED
    (py_live_text)(s, up->all->file, up->all->line);
#endif
    py_show_part(out, s, 0, s.len);
}
static void py_show_address(py_out *out, const void *p) {
    if (p) py_out_ptr(out, p);
    else py_out_str(out, py_text_of("null"));
}
/* Start before the first items that differ. */
static int64_t py_show_from(int64_t same, int64_t a, int64_t b) {
    return (a > PY_SHOWN_ITEMS || b > PY_SHOWN_ITEMS) && same > PY_SHOWN_ITEMS / 4 ? same - PY_SHOWN_ITEMS / 4 : 0;
}
static void py_show_note(py_out *out, int64_t same, int64_t a, int64_t b) {
    char note[96];
    int size = snprintf(note, sizeof(note), ". They differ from item %lld on, and have %lld and %lld items",
                        (long long)same, (long long)a, (long long)b);
    if ((a > PY_SHOWN_ITEMS || b > PY_SHOWN_ITEMS) && (same < a || same < b))
        py_out_str(out, (py_str){(const uint8_t *)note, size});
}
