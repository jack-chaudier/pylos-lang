/* A slice can be in one of its own items, and a value can hold others in others without
 * an end that the stack has room for. What follows slices of such a type calls this first,
 * and stops the program while there is room to say so. What counts is the stack used since
 * start, where the outermost print or comparison began, and not what the program had used
 * before. If too little is left after that, the report is the one for any stack overflow. */
static uintptr_t py_deepest(void) {
#ifndef PY_SANITIZED
    stack_t used;
    if (sigaltstack(NULL, &used) == 0 && !(used.ss_flags & SS_DISABLE) && used.ss_size == sizeof(((py_spare *)0)->stack)) {
        const py_spare *spare = (const py_spare *)((char *)used.ss_sp - __builtin_offsetof(py_spare, stack));
        // Linux promises the first thread only this much, whatever its limit says.
        uint64_t room = spare->size && spare->size < PY_STACK_SIZE / 2 ? spare->size : PY_STACK_SIZE / 2;
        return (uintptr_t)(room - room / 8);
    }
#endif
    return (uintptr_t)1 << 22;
}
static void py_deep(uintptr_t start, const char *file, int line, const char *message) {
    static _Thread_local uintptr_t deepest;
    uintptr_t here = (uintptr_t)__builtin_frame_address(0);
    if (!deepest) deepest = py_deepest();
    if (here < start && start - here > deepest) py_fail(file, line, message);
}
