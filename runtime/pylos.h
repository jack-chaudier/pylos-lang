/* Embedded POSIX runtime. Strings and slices are borrowed (pointer, length)
 * views. Only the original allocation can be passed to free. */
#ifndef _POSIX_C_SOURCE
#define _POSIX_C_SOURCE 200809L
#endif
#include <errno.h>
#include <inttypes.h>
#include <pthread.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

typedef struct { const uint8_t *data; int64_t len; } py_str;
typedef pthread_t py_thread;
static int py_argc;
static char **py_argv;

static _Noreturn void py_fail(const char *file, int line, const char *message) {
    fprintf(stderr, "%s:%d: runtime error: %s\n", file, line, message);
    exit(1);
}
static _Noreturn void py_panic(py_str msg, const char *file, int line) {
    fprintf(stderr, "%s:%d: panic: ", file, line);
    if (msg.len) fwrite(msg.data, 1, (size_t)msg.len, stderr);
    fputc('\n', stderr);
    exit(1);
}
static inline void *py_alloc(size_t size, int64_t count) {
    if (count < 0 || (size && (uint64_t)count > SIZE_MAX / size))
        py_fail("alloc", 0, "invalid allocation size");
    void *p = calloc(count ? (size_t)count : 1, size);
    if (!p) py_fail("alloc", 0, "out of memory");
    return p;
}
static inline bool py_str_eq(py_str a, py_str b) {
    return a.len == b.len && (!a.len || memcmp(a.data, b.data, (size_t)a.len) == 0);
}
static inline void py_out_str(py_str s) {
    if (s.len) fwrite(s.data, 1, (size_t)s.len, stdout);
}
static inline void py_out_digits(uint64_t n, bool neg) {
    char buf[21];
    size_t i = sizeof(buf);
    do buf[--i] = (char)('0' + n % 10); while (n /= 10);
    if (neg) buf[--i] = '-';
    fwrite(buf + i, 1, sizeof(buf) - i, stdout);
}
static inline void py_out_int(int64_t n) {
    py_out_digits(n < 0 ? 0 - (uint64_t)n : (uint64_t)n, n < 0);
}
// Print the fewest digits that read back as the same value at its own width.
static inline void py_out_float(double x, bool narrow) {
    char buf[32];
    int last = narrow ? 9 : 17;
    for (int digits = narrow ? 6 : 15; digits <= last; ++digits) {
        snprintf(buf, sizeof(buf), "%.*g", digits, x);
        if (narrow ? strtof(buf, NULL) == (float)x : strtod(buf, NULL) == x) break;
    }
    fputs(buf, stdout);
}
// A short fwrite can set the error flag before the final flush. A small
// buffered write can instead fail only at exit. Check both before success.
static inline int py_finish(int status) {
    if (fflush(stdout) == EOF || ferror(stdout)) {
        fputs("cannot write standard output\n", stderr);
        // Callers see the low eight bits. Keep a failure the program chose.
        return (status & 0xff) ? status : 1;
    }
    return status;
}
static inline py_str py_arg(int64_t i, const char *file, int line) {
    if (i < 0 || i >= py_argc - 1) py_fail(file, line, "argument index out of bounds");
    const char *s = py_argv[i + 1];
    return (py_str){(const uint8_t *)s, (int64_t)strlen(s)};
}
static inline py_str py_concat(py_str a, py_str b) {
    if (a.len > INT64_MAX - b.len) py_fail("concat", 0, "string too long");
    uint8_t *buf = py_alloc(1, a.len + b.len);
    if (a.len) memcpy(buf, a.data, (size_t)a.len);
    if (b.len) memcpy(buf + a.len, b.data, (size_t)b.len);
    return (py_str){buf, a.len + b.len};
}
static inline int64_t py_parse_int(py_str s, const char *file, int line) {
    bool neg = s.len && s.data[0] == '-';
    int64_t i = neg || (s.len && s.data[0] == '+');
    if (i >= s.len) py_fail(file, line, "expected a decimal integer");
    uint64_t n = 0, limit = (uint64_t)INT64_MAX + neg;
    for (; i < s.len; ++i) {
        unsigned digit = (unsigned)s.data[i] - '0';
        if (digit > 9 || n > (limit - digit) / 10)
            py_fail(file, line, "invalid or out-of-range decimal integer");
        n = n * 10 + digit;
    }
    if (neg && n == limit) return INT64_MIN;
    return neg ? -(int64_t)n : (int64_t)n;
}
static inline py_str py_format_int(int64_t n) {
    char *buf = py_alloc(1, 22);
    int len = snprintf(buf, 22, "%" PRId64, n);
    return (py_str){(uint8_t *)buf, len};
}
static py_str py_read(FILE *in, const char *file, int line) {
    size_t n = 0, cap = 8192;
    uint8_t *buf = py_alloc(1, cap);
    for (;;) {
        n += fread(buf + n, 1, cap - n, in);
        if (ferror(in)) py_fail(file, line, "read failed");
        if (feof(in)) break;
        if (n == cap) {
            if (cap > INT64_MAX / 2) py_fail(file, line, "input too large");
            size_t next = cap * 2;
            uint8_t *grown = realloc(buf, next);
            if (!grown) {
                free(buf);
                py_fail(file, line, "out of memory");
            }
            buf = grown;
            cap = next;
        }
    }
    return (py_str){buf, (int64_t)n};
}
static inline FILE *py_open(py_str path, const char *mode, const char *file, int line) {
    if (!path.len || path.len == INT64_MAX || memchr(path.data, 0, (size_t)path.len))
        py_fail(file, line, "invalid file path");
    char *name = py_alloc(1, path.len + 1);
    memcpy(name, path.data, (size_t)path.len);
    FILE *fp = fopen(name, mode);
    int error = errno;
    free(name);
    if (!fp) py_fail(file, line, strerror(error));
    return fp;
}
static inline py_str py_read_file(py_str path, const char *file, int line) {
    FILE *fp = py_open(path, "rb", file, line);
    py_str s = py_read(fp, file, line);
    fclose(fp);
    return s;
}
static inline void py_write_file(py_str path, py_str s, const char *file, int line) {
    FILE *fp = py_open(path, "wb", file, line);
    size_t written = s.len ? fwrite(s.data, 1, (size_t)s.len, fp) : 0;
    if (fclose(fp) || written != (size_t)s.len) py_fail(file, line, "write failed");
}
static inline double py_time(void) {
    struct timespec t;
    if (clock_gettime(CLOCK_MONOTONIC, &t)) py_fail("time", 0, "clock failed");
    return (double)t.tv_sec + (double)t.tv_nsec / 1e9;
}
static inline void py_sleep(double seconds, const char *file, int line) {
    if (!(seconds >= 0.0 && seconds < 0x1p63)) py_fail(file, line, "invalid sleep duration");
    time_t whole = (time_t)seconds;
    struct timespec t = {whole, (long)((seconds - (double)whole) * 1e9)};
    while (nanosleep(&t, &t)) if (errno != EINTR) py_fail(file, line, "sleep failed");
}
static inline py_thread py_spawn(void *(*fn)(void *), void *arg) {
    pthread_t t;
    int error = pthread_create(&t, NULL, fn, arg);
    if (error) py_fail("spawn", 0, strerror(error));
    return t;
}
static inline void py_join(py_thread t, const char *file, int line) {
    int error = pthread_join(t, NULL);
    if (error) py_fail(file, line, strerror(error));
}
