/* What a program that prints whole values has besides the functions for their types,
 * which compiler/show.pylos writes. */
typedef struct {
    int left; // how many more pointers to follow
    bool brief; // for a failed assertion, which shows only the part that matters
    const char *file;
    int line;
} py_showing;
/* The slices and pointers around the value being written, to notice one that leads
 * back to itself. */
typedef struct py_seen {
    const struct py_seen *up;
    const void *at;
    int type;
    py_showing *all;
} py_seen;
enum { PY_FOLLOWED = 100, PY_SHOWN_ITEMS = 20 };
static bool py_shown_around(const py_seen *up, const void *at, int type) {
    for (; up; up = up->up)
        if (up->at == at && up->type == type) return true;
    return false;
}
static void py_show_more(py_out *out) { py_out_str(out, py_text_of("...")); }
static void py_show_text(py_out *out, py_str s, const py_seen *up) {
    if (up->all->brief) {
        py_show_str(out, s);
        return;
    }
#ifdef PY_CHECKED
    py_live_text(s, up->all->file, up->all->line);
#endif
    py_show_part(out, s, 0, s.len);
}
static void py_show_address(py_out *out, const void *p) {
    if (p) py_out_ptr(out, p);
    else py_out_str(out, py_text_of("null"));
}
