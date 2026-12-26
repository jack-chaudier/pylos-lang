/* What a failed comparison needs to show its sides, besides the functions for their types,
 * which compiler/differ.pylos writes. */
typedef struct {
    int depth; // how many slices and maps are around the value
    bool turned; // the value is the right side of the comparison
} py_telling;
enum { PY_TOLD = 20, PY_TOLD_DEPTH = 100 };
/* The size of what the comparison did not look into. end is its brackets and a noun. */
PY_COLD void py_tell_count(py_out *out, int64_t size, const char *end) {
    char text[40];
    int len = size ? snprintf(text, sizeof(text), "%c%lld%s%s%c", end[0], (long long)size, end + 2, size == 1 ? "" : "s", end[1])
                   : snprintf(text, sizeof(text), "%.2s", end);
    py_out_str(out, (py_str){(const uint8_t *)text, len});
}
/* Start before the first items that differ. */
PY_COLD int64_t py_tell_from(int64_t same, int64_t len) {
    return len > PY_TOLD && same > PY_TOLD / 4 ? same - PY_TOLD / 4 : 0;
}
PY_COLD void py_tell_note(py_out *out, int64_t same, int64_t len) {
    char note[96];
    int size = snprintf(note, sizeof(note), ". They differ from item %lld on, and have %lld items", (long long)same, (long long)len);
    if (size >= (int)sizeof(note)) size = (int)sizeof(note) - 1;
    if (len > PY_TOLD && same < len) py_out_str(out, (py_str){(const uint8_t *)note, size});
}
