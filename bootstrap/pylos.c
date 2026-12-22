/* Embedded POSIX runtime. Strings and slices are borrowed (pointer, length)
 * views. Only the original allocation can be passed to free. */
#ifndef _POSIX_C_SOURCE
#define _POSIX_C_SOURCE 200809L
#endif
#include <errno.h>
#include <inttypes.h>
#include <limits.h>
#include <math.h>
#include <pthread.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

/* A sanitized run looks for invalid memory use on every platform. Leaks would
 * replace the program's own exit status, so finding them is a separate choice. */
#if defined(__has_feature)
#if __has_feature(address_sanitizer)
#define PY_ASAN 1
#endif
#endif
#if defined(__SANITIZE_ADDRESS__) || defined(PY_ASAN)
const char *__asan_default_options(void);
const char *__asan_default_options(void) { return "detect_leaks=0"; }
#endif

typedef struct { const uint8_t *data; int64_t len; } py_str;
typedef pthread_t py_thread;
static int py_argc;
static char **py_argv;

static void py_start(int argc, char **argv) {
    static char buffer[1 << 16];
    py_argc = argc;
    py_argv = argv;
    // A terminal keeps its line buffering, and stdbuf has made its own choice.
    if (!isatty(1) && !getenv("_STDBUF_O")) setvbuf(stdout, buffer, _IOFBF, sizeof(buffer));
}

static _Noreturn void py_fail(const char *file, int line, const char *message) {
    fflush(stdout);
    fprintf(stderr, "%s:%d: runtime error: %s\n", file, line, message);
    exit(1);
}
static _Noreturn void py_panic(py_str msg, const char *file, int line) {
    fflush(stdout);
    fprintf(stderr, "%s:%d: panic: ", file, line);
    if (msg.len) fwrite(msg.data, 1, (size_t)msg.len, stderr);
    fputc('\n', stderr);
    exit(1);
}
static inline void *py_alloc(size_t size, int64_t count, const char *file, int line) {
    if (count < 0 || (size && (uint64_t)count > SIZE_MAX / size))
        py_fail(file, line, "invalid allocation size");
    void *p = calloc(count ? (size_t)count : 1, size);
    if (!p) py_fail(file, line, "out of memory");
    return p;
}
static inline uint64_t py_load64(const uint8_t *p) {
    uint64_t x;
    memcpy(&x, p, 8);
    return x;
}
static inline uint32_t py_load32(const uint8_t *p) {
    uint32_t x;
    memcpy(&x, p, 4);
    return x;
}
/* Short strings are compared and hashed through two loads that may overlap. */
static inline bool py_str_eq(py_str a, py_str b) {
    int64_t n = a.len;
    if (n != b.len) return false;
    const uint8_t *p = a.data, *q = b.data;
    if (n > 16) return memcmp(p, q, (size_t)n) == 0;
    if (n >= 8) return ((py_load64(p) ^ py_load64(q)) | (py_load64(p + n - 8) ^ py_load64(q + n - 8))) == 0;
    if (n >= 4) return ((py_load32(p) ^ py_load32(q)) | (py_load32(p + n - 4) ^ py_load32(q + n - 4))) == 0;
    return !n || (p[0] == q[0] && p[n / 2] == q[n / 2] && p[n - 1] == q[n - 1]);
}
/* Fold a full product so that every input bit reaches the low bits. */
static inline uint64_t py_mix(uint64_t a, uint64_t b) {
    unsigned __int128 product = (unsigned __int128)a * b;
    return (uint64_t)product ^ (uint64_t)(product >> 64);
}
static inline uint64_t py_hash_int(uint64_t x) {
    return py_mix(x ^ UINT64_C(0x2d358dccaa6c78a5), UINT64_C(0x8bb84b93962eacc9));
}
static inline uint64_t py_hash_str(py_str s) {
    const uint8_t *p = s.data;
    int64_t n = s.len;
    uint64_t h = (uint64_t)n ^ UINT64_C(0x4b33a62ed433d4a3), first = 0, last = 0;
    for (; n > 16; p += 16, n -= 16)
        h = py_mix(py_load64(p) ^ h, py_load64(p + 8) ^ UINT64_C(0x2d358dccaa6c78a5));
    if (n >= 8) {
        first = py_load64(p);
        last = py_load64(p + n - 8);
    } else if (n >= 4) {
        first = py_load32(p);
        last = py_load32(p + n - 4);
    } else if (n > 0) {
        first = (uint64_t)p[0] << 16 | (uint64_t)p[n / 2] << 8 | p[n - 1];
    }
    return py_mix(py_mix(first ^ h, last ^ UINT64_C(0x8bb84b93962eacc9)), UINT64_C(0x2d358dccaa6c78a5));
}
static inline int py_str_cmp(py_str a, py_str b) {
    size_t shared = (size_t)(a.len < b.len ? a.len : b.len);
    int order = shared ? memcmp(a.data, b.data, shared) : 0;
    return order ? order : (a.len > b.len) - (a.len < b.len);
}
/* One print call collects its text here and reaches the stream as a single
 * write, which keeps lines from different threads whole. Text that does not
 * fit holds the stream lock until the call ends. */
typedef struct {
    FILE *file;
    size_t len;
    bool locked;
    char text[256];
} py_out;
static inline void py_out_room(py_out *out, size_t need) {
    if (sizeof(out->text) - out->len < need) {
        if (!out->locked) flockfile(out->file);
        out->locked = true;
        fwrite(out->text, 1, out->len, out->file);
        out->len = 0;
    }
}
static inline void py_out_str(py_out *out, py_str s) {
    if (!s.len) return;
    size_t size = (size_t)s.len;
    py_out_room(out, size);
    if (size > sizeof(out->text)) {
        fwrite(s.data, 1, size, out->file);
    } else {
        memcpy(out->text + out->len, s.data, size);
        out->len += size;
    }
}
static inline void py_out_byte(py_out *out, char c) {
    py_out_room(out, 1);
    out->text[out->len++] = c;
}
static inline void py_out_end(py_out *out) {
    if (out->len) fwrite(out->text, 1, out->len, out->file);
    if (out->locked) funlockfile(out->file);
}
static inline void py_out_digits(py_out *out, uint64_t n, bool neg) {
    static const char pairs[] =
        "0001020304050607080910111213141516171819"
        "2021222324252627282930313233343536373839"
        "4041424344454647484950515253545556575859"
        "6061626364656667686970717273747576777879"
        "8081828384858687888990919293949596979899";
    char buf[21];
    size_t i = sizeof(buf);
    for (; n >= 100; n /= 100) {
        i -= 2;
        memcpy(buf + i, pairs + n % 100 * 2, 2);
    }
    if (n >= 10) {
        i -= 2;
        memcpy(buf + i, pairs + n * 2, 2);
    } else {
        buf[--i] = (char)('0' + n);
    }
    if (neg) buf[--i] = '-';
    size_t size = sizeof(buf) - i;
    py_out_room(out, size);
    memcpy(out->text + out->len, buf + i, size);
    out->len += size;
}
static inline void py_out_int(py_out *out, int64_t n) {
    py_out_digits(out, n < 0 ? 0 - (uint64_t)n : (uint64_t)n, n < 0);
}
static inline void py_out_bool(py_out *out, bool b) {
    py_out_str(out, b ? (py_str){(const uint8_t *)"true", 4} : (py_str){(const uint8_t *)"false", 5});
}
static inline void py_out_place(py_out *out, const char *file, int line) {
    char buf[64];
    int size = snprintf(buf, sizeof(buf), ":%d: runtime error: assertion failed: ", line);
    py_out_str(out, (py_str){(const uint8_t *)file, (int64_t)strlen(file)});
    py_out_str(out, (py_str){(const uint8_t *)buf, size});
}
static inline void py_out_ptr(py_out *out, const void *p) {
    char buf[32];
    int size = snprintf(buf, sizeof(buf), "%p", p);
    py_out_str(out, (py_str){(const uint8_t *)buf, size});
}
// Add digits until the text reads back as the same value at its own width.
static inline void py_out_float(py_out *out, double x, bool narrow) {
    char buf[32];
    int size = 0, last = narrow ? 9 : 17;
    for (int digits = narrow ? 6 : 15; digits <= last; ++digits) {
        size = snprintf(buf, sizeof(buf), "%.*g", digits, x);
        if (narrow ? strtof(buf, NULL) == (float)x : strtod(buf, NULL) == x) break;
    }
    py_out_str(out, (py_str){(const uint8_t *)buf, size});
}
static inline void py_test_label(py_str s) {
    fwrite(s.data, 1, (size_t)s.len, stdout);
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
static inline py_str py_concat(py_str a, py_str b, const char *file, int line) {
    if (a.len > INT64_MAX - b.len) py_fail(file, line, "string too long");
    uint8_t *buf = py_alloc(1, a.len + b.len, file, line);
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
static inline py_str py_format_int(int64_t n, const char *file, int line) {
    char *buf = py_alloc(1, 22, file, line);
    int len = snprintf(buf, 22, "%" PRId64, n);
    return (py_str){(uint8_t *)buf, len};
}
static inline py_str py_format_float(double x, int64_t places, const char *file, int line) {
    if (places < 0 || places > 100) py_fail(file, line, "decimal places outside 0..=100");
    int size = snprintf(NULL, 0, "%.*f", (int)places, x);
    char *buf = py_alloc(1, (int64_t)size + 1, file, line);
    snprintf(buf, (size_t)size + 1, "%.*f", (int)places, x);
    return (py_str){(uint8_t *)buf, size};
}
static py_str py_read(FILE *in, const char *file, int line) {
    size_t n = 0, cap = 8192;
    uint8_t *buf = py_alloc(1, cap, file, line);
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
    char *name = py_alloc(1, path.len + 1, file, line);
    memcpy(name, path.data, (size_t)path.len);
    FILE *fp = fopen(name, mode);
    if (!fp) {
        fflush(stdout);
        fprintf(stderr, "%s:%d: runtime error: cannot open '%s': %s\n", file, line, name, strerror(errno));
        exit(1);
    }
    free(name);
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
/* Checks used by generated code. */
#if defined(__APPLE__)
#define PY_SYMBOL "_"
#else
#define PY_SYMBOL ""
#endif
_Static_assert(sizeof(void *) == 8, "Pylos requires a 64-bit target");
static inline void py_nonnull(const void *p, const char *file, int line) {
    if (!p) py_fail(file, line, "null pointer");
}

static inline int64_t py_index(int64_t i, int64_t len, const char *file, int line) {
    if ((uint64_t)i >= (uint64_t)len) py_fail(file, line, "index out of bounds");
    return i;
}
static inline void py_bounds(int64_t start, int64_t end, int64_t len, const char *file, int line) {
    if (start < 0 || end < start || end > len) py_fail(file, line, "invalid slice bounds");
}

typedef struct pyt_49 pyt_49;
typedef struct pyt_48 pyt_48;
typedef struct pyt_47 pyt_47;
typedef struct pyt_46 pyt_46;
typedef struct pyt_45 pyt_45;
typedef struct pyt_44 pyt_44;
typedef struct pyt_43 pyt_43;
typedef struct pyt_42 pyt_42;
typedef struct pyt_41 pyt_41;
typedef struct pyt_40 pyt_40;
typedef struct pyt_39 pyt_39;
typedef struct pyt_38 pyt_38;
typedef struct pyt_37 pyt_37;
typedef struct pyt_36 pyt_36;
typedef struct pyt_35 pyt_35;
typedef struct pyt_34 pyt_34;
typedef struct pyt_33 pyt_33;
typedef struct pyt_32 pyt_32;
typedef struct pyt_31 pyt_31;
typedef struct pyt_30 pyt_30;
typedef struct pyt_29 pyt_29;
typedef struct pyt_28 pyt_28;
typedef struct pyt_27 pyt_27;
typedef struct pyt_26 pyt_26;
typedef struct pyt_25 pyt_25;
typedef struct pyt_24 pyt_24;
typedef struct pyt_23 pyt_23;
typedef struct pyt_22 pyt_22;
typedef struct pyt_21 pyt_21;
typedef struct pyt_20 pyt_20;
typedef struct pyt_19 pyt_19;
typedef struct pyt_18 pyt_18;
typedef struct pyt_17 pyt_17;
typedef struct pyt_16 pyt_16;
typedef struct pyt_15 pyt_15;
typedef struct pyt_14 pyt_14;
typedef struct pyt_13 pyt_13;
typedef struct pyt_12 pyt_12;
typedef struct pyt_11 pyt_11;
typedef struct pyt_10 pyt_10;
typedef struct pyt_9 pyt_9;
typedef struct pyt_8 pyt_8;
typedef struct pyt_7 pyt_7;
typedef struct pyt_6 pyt_6;
typedef struct pyt_5 pyt_5;
typedef struct pyt_4 pyt_4;
typedef struct pyt_3 pyt_3;
typedef struct pyt_2 pyt_2;
typedef struct pyt_1 pyt_1;
struct pyt_49 {
pyt_31 *data;
int64_t len;
};
struct pyt_48 {
int64_t data[32];
};
struct pyt_47 {
pyt_18 *data;
int64_t len;
};
struct pyt_46 {
pyt_9 *data;
int64_t len;
};
struct pyt_45 {
py_str data[3];
};
struct pyt_44 {
py_str data[24];
};
struct pyt_43 {
py_str data[8];
};
struct pyt_42 {
py_str data[5];
};
struct pyt_41 {
py_str data[7];
};
struct pyt_40 {
py_str data[9];
};
struct pyt_39 {
pyt_28 * *data;
int64_t len;
};
struct pyt_38 {
pyt_19 * *data;
int64_t len;
};
struct pyt_37 {
py_str *data;
int64_t len;
};
struct pyt_36 {
uint8_t *data;
int64_t len;
};
struct pyt_35 {
int64_t *data;
int64_t len;
};
struct pyt_34 {
pyt_6 *data;
int64_t len;
};
struct pyt_33 {
uint8_t * *data;
int64_t len;
};
struct pyt_32 {
py_str f_spelling;
bool f_operand;
bool f_prefix;
bool f_ty;
bool f_type_name;
};
struct pyt_31 {
int32_t f_group;
int32_t f_header;
int64_t f_matches;
};
struct pyt_30 {
pyt_8 * f_src;
int64_t f_at;
pyt_30 * f_next;
};
struct pyt_12 {
pyt_10 * f_mem;
pyt_36 f_bytes;
int64_t f_size;
};
struct pyt_29 {
pyt_10 * f_mem;
bool f_checking;
bool f_tests;
pyt_24 * f_int_ty;
pyt_24 * f_uint_ty;
pyt_24 * f_byte_ty;
pyt_24 * f_bool_ty;
pyt_24 * f_str_ty;
pyt_24 * f_thread_ty;
pyt_24 * f_void_ty;
pyt_24 * f_float_ty;
pyt_24 * f_scalars;
pyt_24 * f_aggregates;
int64_t f_type_id;
pyt_39 f_names;
pyt_28 * f_first;
pyt_28 * f_last;
pyt_7 * f_script;
pyt_25 * f_args;
pyt_12 * f_prototypes;
pyt_12 * f_bodies;
pyt_12 * f_entry;
pyt_8 * f_files;
pyt_28 * f_current;
bool f_scripted;
bool f_scripting;
int64_t f_test_id;
pyt_12 f_reports;
pyt_30 * f_reported;
int64_t f_errors;
int64_t f_attempts;
pyt_28 * f_making;
int64_t f_body_id;
pyt_8 * f_site;
int64_t f_site_at;
};
struct pyt_28 {
pyt_8 * f_src;
pyt_7 * f_n;
pyt_24 * f_ty;
pyt_26 * f_params;
bool f_spawned;
py_str f_signature;
pyt_28 * f_next;
pyt_28 * f_chain;
pyt_27 * f_users;
int64_t f_missing;
pyt_28 * f_ready;
py_str f_symbol;
pyt_25 * f_args;
pyt_28 * f_instances;
pyt_28 * f_sibling;
bool f_pending;
pyt_28 * f_creator;
pyt_8 * f_site;
int64_t f_site_at;
};
struct pyt_27 {
pyt_28 * f_user;
pyt_27 * f_next;
};
struct pyt_26 {
py_str f_name;
pyt_24 * f_ty;
int64_t f_index;
pyt_26 * f_next;
};
struct pyt_25 {
py_str f_name;
pyt_24 * f_ty;
pyt_25 * f_next;
};
struct pyt_24 {
int32_t f_kind;
py_str f_name;
py_str f_c;
int64_t f_bits;
pyt_24 * f_inner;
int64_t f_count;
pyt_26 * f_fields;
int64_t f_depth;
pyt_24 * f_ptr;
pyt_24 * f_slice;
pyt_24 * f_arrays;
pyt_24 * f_option;
pyt_28 * f_generic;
pyt_25 * f_args;
pyt_24 * f_sibling;
pyt_24 * f_next;
int64_t f_size;
int64_t f_align;
int64_t f_height;
bool f_visiting;
pyt_8 * f_src;
int64_t f_at;
};
struct pyt_23 {
py_str f_name;
py_str f_best;
int64_t f_distance;
};
struct pyt_22 {
pyt_10 * f_mem;
pyt_29 * f_p;
pyt_8 * f_src;
pyt_24 * f_ret;
pyt_21 * f_scope;
pyt_12 f_out;
pyt_12 f_storage;
bool f_emit;
bool f_constant;
bool f_script;
int64_t f_serial;
int64_t f_id;
py_str f_path;
};
struct pyt_21 {
pyt_21 * f_prev;
pyt_38 f_bindings;
int64_t f_count;
pyt_20 * f_defers;
bool f_loop;
bool f_broken;
py_str f_index;
py_str f_start;
py_str f_stop;
py_str f_forward;
};
struct pyt_20 {
py_str f_code;
pyt_20 * f_next;
};
struct pyt_18 {
pyt_24 * f_ty;
py_str f_code;
int32_t f_storage;
int32_t f_origin;
};
struct pyt_19 {
py_str f_name;
pyt_18 f_v;
py_str f_advice;
pyt_19 * f_next;
};
struct pyt_17 {
pyt_37 f_seen;
int64_t f_covered;
bool f_wildcard;
};
struct pyt_16 {
pyt_18 f_left;
pyt_18 f_right;
};
struct pyt_15 {
pyt_25 * f_args;
bool f_firm;
};
struct pyt_14 {
pyt_24 * f_ty;
bool f_firm;
};
struct pyt_13 {
pyt_28 * f_head;
pyt_28 * f_tail;
};
struct pyt_11 {
uint8_t * f_bytes;
int64_t f_size;
};
struct pyt_10 {
pyt_9 * f_head;
};
struct pyt_9 {
pyt_9 * f_previous;
pyt_36 f_bytes;
int64_t f_used;
};
struct pyt_8 {
pyt_10 * f_mem;
py_str f_path;
py_str f_text;
bool f_json;
pyt_35 f_lines;
py_str f_id;
bool f_active;
pyt_7 * f_root;
uint8_t * f_program;
pyt_8 * f_next;
};
struct pyt_7 {
int32_t f_kind;
int64_t f_at;
py_str f_name;
uint64_t f_number;
bool f_flag;
pyt_7 * f_a;
pyt_7 * f_b;
pyt_7 * f_c;
pyt_7 * f_d;
pyt_7 * f_next;
uint8_t * f_probe;
int64_t f_probe_body;
bool f_probe_firm;
pyt_7 * f_call;
int64_t f_call_body;
};
struct pyt_6 {
int32_t f_kind;
int64_t f_start;
int64_t f_end;
py_str f_value;
uint64_t f_number;
};
struct pyt_5 {
pyt_8 * f_src;
py_str f_s;
int64_t f_i;
};
struct pyt_4 {
pyt_7 * f_first;
pyt_7 * f_last;
};
struct pyt_3 {
pyt_8 * f_src;
pyt_34 f_tokens;
int64_t f_i;
int64_t f_depth;
int64_t f_height;
};
struct pyt_2 {
pyt_8 * f_first;
pyt_8 * f_last;
};
struct pyt_1 {
pyt_10 * f_mem;
pyt_33 f_argv;
int64_t f_count;
bool f_tools;
};
static py_str pyc_driver_help;
static pyt_40 pyc_native_settings;
static pyt_41 pyc_standard_modules;
static py_str pyc_runtime_header;
static py_str pyc_std_math;
static py_str pyc_std_list;
static py_str pyc_std_map;
static py_str pyc_std_sort;
static py_str pyc_std_text;
static py_str pyc_std_time;
static py_str pyc_std_io;
static py_str pyc_language_guide;
static pyt_42 pyc_math_builtins;
static pyt_43 pyc_variadic;
static pyt_44 pyc_intrinsics;
static py_str pyf_driver_usage(py_str a0);
static bool pyf_driver_option(py_str a0);
static int64_t pyf_driver_error(py_str a0, py_str a1);
static int64_t pyf_driver_format(pyt_10 * a0, int64_t a1, py_str a2);
static py_str pyf_driver_default(pyt_10 * a0, py_str a1);
static int64_t pyf_driver(pyt_10 * a0);
static int64_t pyf_main(void);
extern uint8_t * pyf_getenv(uint8_t * a0) __asm__(PY_SYMBOL "getenv");
extern int32_t pyf_setenv(uint8_t * a0, uint8_t * a1, int32_t a2) __asm__(PY_SYMBOL "setenv");
extern int32_t pyf_uname(uint8_t * a0) __asm__(PY_SYMBOL "uname");
extern int32_t pyf_mkdir(uint8_t * a0, uint32_t a1) __asm__(PY_SYMBOL "mkdir");
extern uint8_t * pyf_mkdtemp(uint8_t * a0) __asm__(PY_SYMBOL "mkdtemp");
extern int32_t pyf_unlink(uint8_t * a0) __asm__(PY_SYMBOL "unlink");
extern int32_t pyf_rmdir(uint8_t * a0) __asm__(PY_SYMBOL "rmdir");
extern int32_t pyf_rename(uint8_t * a0, uint8_t * a1) __asm__(PY_SYMBOL "rename");
extern uint64_t pyf_fwrite(uint8_t * a0, uint64_t a1, uint64_t a2, uint8_t * a3) __asm__(PY_SYMBOL "fwrite");
extern void pyf_perror(uint8_t * a0) __asm__(PY_SYMBOL "perror");
extern int32_t pyf_fork(void) __asm__(PY_SYMBOL "fork");
extern int32_t pyf_execvp(uint8_t * a0, uint8_t * * a1) __asm__(PY_SYMBOL "execvp");
extern int32_t pyf_execv(uint8_t * a0, uint8_t * * a1) __asm__(PY_SYMBOL "execv");
extern int32_t pyf_open(uint8_t * a0, int32_t a1) __asm__(PY_SYMBOL "open");
extern int32_t pyf_close(int32_t a0) __asm__(PY_SYMBOL "close");
extern int32_t pyf_flock(int32_t a0, int32_t a1) __asm__(PY_SYMBOL "flock");
extern int32_t pyf_fseek(uint8_t * a0, int64_t a1, int32_t a2) __asm__(PY_SYMBOL "fseek");
extern int64_t pyf_ftell(uint8_t * a0) __asm__(PY_SYMBOL "ftell");
extern int32_t pyf_chmod(uint8_t * a0, uint32_t a1) __asm__(PY_SYMBOL "chmod");
extern int32_t pyf_utimes(uint8_t * a0, uint8_t * a1) __asm__(PY_SYMBOL "utimes");
extern int32_t pyf_waitpid(int32_t a0, int32_t * a1, int32_t a2) __asm__(PY_SYMBOL "waitpid");
extern void pyf__exit(int32_t a0) __asm__(PY_SYMBOL "_exit");
static bool pyf_native_write(pyt_10 * a0, py_str a1, py_str a2);
static bool pyf_native_test(pyt_10 * a0, py_str a1, py_str a2);
static bool pyf_native_replace(pyt_10 * a0, py_str a1, py_str a2);
static bool pyf_native_mkdir(pyt_10 * a0, py_str a1);
static pyt_1 pyf_native_job(pyt_10 * a0, int64_t a1);
static void pyf_native_arg(pyt_1 * a0, py_str a1);
static int64_t pyf_native_launch(pyt_1 * a0, py_str a1);
static pyt_1 pyf_native_compiler(pyt_10 * a0, bool a1, bool a2, bool a3);
static bool pyf_native_compile(pyt_10 * a0, pyt_1 a1, py_str a2, py_str a3);
static void pyf_native_remove(pyt_10 * a0, py_str a1);
static void pyf_native_cleanup(pyt_10 * a0, py_str a1, py_str a2, py_str a3);
static pyt_1 pyf_native_program(pyt_10 * a0, py_str a1, int64_t a2);
static py_str pyf_native_cache(pyt_10 * a0);
static py_str pyf_native_which(pyt_10 * a0, py_str a1);
static py_str pyf_native_key(pyt_10 * a0, pyt_1 * a1, py_str a2);
static py_str pyf_native_hash(pyt_10 * a0, py_str a1);
static py_str pyf_native_record(pyt_10 * a0, py_str a1, py_str a2);
static bool pyf_native_cached(pyt_10 * a0, py_str a1, py_str a2);
static void pyf_native_prune(pyt_10 * a0, py_str a1);
static void pyf_native_publish(pyt_10 * a0, py_str a1, py_str a2, py_str a3, py_str a4, bool a5);
static int64_t pyf_native_script(pyt_10 * a0, py_str a1, bool a2, int64_t a3);
static int64_t pyf_native_stage(pyt_10 * a0, pyt_8 * a1, py_str a2, bool a3, bool a4, bool a5, bool a6, py_str a7, int64_t a8);
extern int32_t pyf_access(uint8_t * a0, int32_t a1) __asm__(PY_SYMBOL "access");
extern int64_t pyf_readlink(uint8_t * a0, uint8_t * a1, uint64_t a2) __asm__(PY_SYMBOL "readlink");
extern uint8_t * pyf_realpath(uint8_t * a0, uint8_t * a1) __asm__(PY_SYMBOL "realpath");
extern uint8_t * pyf_fopen(uint8_t * a0, uint8_t * a1) __asm__(PY_SYMBOL "fopen");
extern int32_t pyf_fclose(uint8_t * a0) __asm__(PY_SYMBOL "fclose");
extern uint64_t pyf_fread(uint8_t * a0, uint64_t a1, uint64_t a2, uint8_t * a3) __asm__(PY_SYMBOL "fread");
extern int32_t pyf_ferror(uint8_t * a0) __asm__(PY_SYMBOL "ferror");
extern int64_t pyf_read(int32_t a0, uint8_t * a1, uint64_t a2) __asm__(PY_SYMBOL "read");
extern uint8_t * pyf_opendir(uint8_t * a0) __asm__(PY_SYMBOL "opendir");
extern int32_t pyf_closedir(uint8_t * a0) __asm__(PY_SYMBOL "closedir");
static bool pyf_module_present(pyt_8 * a0, int64_t a1, py_str a2);
static py_str pyf_canonical(pyt_10 * a0, py_str a1);
static py_str pyf_parent_dir(py_str a0);
static py_str pyf_join_path(pyt_10 * a0, py_str a1, py_str a2);
static py_str pyf_load_reason(pyt_10 * a0, py_str a1);
static void pyf_load_error(pyt_10 * a0, py_str a1, bool a2, pyt_8 * a3, int64_t a4, py_str a5);
static py_str pyf_load_read(pyt_10 * a0, py_str a1, py_str a2, bool a3, pyt_8 * a4, int64_t a5);
static py_str pyf_read_source(pyt_10 * a0, py_str a1, bool a2);
static bool pyf_load_extension(py_str a0);
static py_str pyf_load_path(pyt_8 * a0, pyt_7 * a1);
static py_str pyf_standard_source(py_str a0);
static void pyf_load_import(pyt_2 * a0, pyt_8 * a1, pyt_7 * a2, int64_t a3);
static void pyf_load_visit(pyt_2 * a0, pyt_8 * a1, int64_t a2);
static pyt_8 * pyf_load(pyt_10 * a0, py_str a1, bool a2);
static void pyf_append_node(pyt_4 * a0, pyt_7 * a1);
static pyt_34 pyf_parse_layout(pyt_8 * a0);
static bool pyf_parse_keyword(py_str a0);
static void pyf_parse_error(pyt_3 * a0, py_str a1);
static void pyf_parse_enter(pyt_3 * a0);
static py_str pyf_parse_word(pyt_3 * a0);
static bool pyf_eat(pyt_3 * a0, py_str a1);
static void pyf_expect(pyt_3 * a0, py_str a1);
static void pyf_parse_lines(pyt_3 * a0);
static bool pyf_parse_separators(pyt_3 * a0);
static bool pyf_statement_end(pyt_3 * a0);
static void pyf_parse_finish(pyt_3 * a0);
static py_str pyf_parse_name(pyt_3 * a0);
static py_str pyf_parse_label(pyt_3 * a0, py_str a1);
static uint64_t pyf_parse_length(pyt_3 * a0);
static pyt_7 * pyf_parse_type(pyt_3 * a0);
static bool pyf_scalar_name(py_str a0);
static pyt_7 * pyf_parse_types(pyt_3 * a0);
static pyt_7 * pyf_parse_parameters(pyt_3 * a0);
static pyt_7 * pyf_parse_item(pyt_3 * a0, int32_t a1);
static pyt_7 * pyf_parse_list(pyt_3 * a0, py_str a1, int32_t a2);
static void pyf_parse_binding(pyt_3 * a0, pyt_7 * a1);
static pyt_7 * pyf_parse(pyt_8 * a0);
static pyt_7 * pyf_parse_function(pyt_3 * a0);
static pyt_7 * pyf_parse_block(pyt_3 * a0);
static bool pyf_parse_assignment(py_str a0);
static void pyf_parse_unwrap(pyt_3 * a0, pyt_7 * a1);
static pyt_7 * pyf_parse_statement(pyt_3 * a0);
static pyt_7 * pyf_parse_expr(pyt_3 * a0);
static pyt_7 * pyf_parse_header(pyt_3 * a0);
static int64_t pyf_parse_precedence(py_str a0);
static void pyf_parse_grow(pyt_3 * a0);
static pyt_7 * pyf_pratt(pyt_3 * a0, int64_t a1, bool a2);
static pyt_7 * pyf_parse_prefix(pyt_3 * a0, bool a1);
static void pyf_parse_array(pyt_3 * a0, pyt_7 * a1);
static pyt_7 * pyf_parse_index(pyt_3 * a0, int64_t a1);
static pyt_34 pyf_lex(pyt_8 * a0);
static uint8_t pyf_lex_peek(pyt_5 * a0, int64_t a1);
static bool pyf_lex_alpha(uint8_t a0);
static bool pyf_lex_decimal(uint8_t a0);
static pyt_6 pyf_lex_next(pyt_5 * a0);
static int64_t pyf_lex_digit(uint8_t a0);
static int64_t pyf_lex_hex(pyt_5 * a0, int64_t a1);
static py_str pyf_lex_quoted(pyt_5 * a0, int64_t a1, uint8_t a2);
static void pyf_lex_digits(pyt_5 * a0, int64_t a1);
static void pyf_lex_number(pyt_5 * a0, pyt_6 * a1, uint8_t a2, uint8_t a3);
static void pyf_lex_symbol(pyt_5 * a0, int64_t a1, uint8_t a2, uint8_t a3);
static pyt_7 * pyf_node(pyt_8 * a0, int32_t a1, int64_t a2);
static bool pyf_newline_at(py_str a0, int64_t a1);
static pyt_8 * pyf_source(pyt_10 * a0, py_str a1, py_str a2, bool a3);
static int64_t pyf_location(pyt_8 * a0, int64_t a1);
static py_str pyf_diagnostic(pyt_8 * a0, int64_t a1, py_str a2);
static py_str pyf_json_report(pyt_10 * a0, py_str a1);
static void pyf_fail(pyt_8 * a0, int64_t a1, py_str a2);
static pyt_10 pyf_arena(void);
static uint8_t * pyf_take(pyt_10 * a0, int64_t a1);
static void pyf_drop_arena(pyt_10 * a0);
extern uint8_t * pyf_memcpy(uint8_t * a0, uint8_t * a1, uint64_t a2) __asm__(PY_SYMBOL "memcpy");
extern uint64_t pyf_strlen(uint8_t * a0) __asm__(PY_SYMBOL "strlen");
extern int64_t pyf_write(int32_t a0, uint8_t * a1, uint64_t a2) __asm__(PY_SYMBOL "write");
extern void pyf_exit(int32_t a0) __asm__(PY_SYMBOL "exit");
static uint8_t * pyf_raw(py_str a0);
static py_str pyf_from_c(uint8_t * a0);
static uint8_t * pyf_cstr(pyt_10 * a0, py_str a1);
static pyt_12 pyf_buffer(pyt_10 * a0);
static void pyf_reserve(pyt_12 * a0, int64_t a1);
static void pyf_put(pyt_12 * a0, py_str a1);
static void pyf_push_byte(pyt_12 * a0, uint8_t a1);
static void pyf_insert(pyt_12 * a0, int64_t a1, py_str a2);
static py_str pyf_content(pyt_12 * a0);
static py_str pyf_cat3(pyt_10 * a0, py_str a1, py_str a2, py_str a3);
static py_str pyf_cat(pyt_10 * a0, py_str a1, py_str a2);
static py_str pyf_decimal(pyt_10 * a0, uint64_t a1);
static py_str pyf_number(pyt_10 * a0, int64_t a1);
static bool pyf_write_all(int32_t a0, py_str a1);
static void pyf_stderr(py_str a0);
static void pyf_stdout(py_str a0);
static void pyf_json_string(pyt_12 * a0, py_str a1);
static void pyf_fatal(bool a0, py_str a1);
static int64_t pyf_utf8_width(py_str a0, int64_t a1);
static bool pyf_valid_utf8(py_str a0);
static py_str pyf_display_text(pyt_10 * a0, py_str a1);
static void pyf_emit_body(pyt_12 * a0, py_str a1, pyt_22 * a2);
static void pyf_function_body(pyt_29 * a0, pyt_28 * a1, pyt_12 * a2, pyt_12 * a3, int64_t a4);
static void pyf_lower_from(pyt_29 * a0, pyt_28 * a1);
static void pyf_finish_errors(pyt_29 * a0);
static void pyf_reject(pyt_8 * a0, int64_t a1, py_str a2);
static void pyf_resume(pyt_29 * a0);
static py_str pyf_type_list(pyt_29 * a0, pyt_25 * a1);
static void pyf_functions(pyt_29 * a0, pyt_8 * a1, pyt_12 * a2, pyt_12 * a3);
static py_str pyf_lower(pyt_10 * a0, pyt_8 * a1, bool a2, bool a3);
static void pyf_enqueue(pyt_13 * a0, pyt_28 * a1);
static void pyf_dependencies(pyt_29 * a0, pyt_28 * a1, pyt_7 * a2);
static void pyf_constants(pyt_29 * a0, pyt_12 * a1, pyt_12 * a2);
static void pyf_method_name(pyt_29 * a0, pyt_28 * a1);
static void pyf_method_owner(pyt_29 * a0, pyt_28 * a1);
static void pyf_duplicate(pyt_29 * a0, pyt_28 * a1, pyt_28 * a2);
static pyt_28 * pyf_declaration(pyt_29 * a0, pyt_8 * a1, pyt_7 * a2);
static void pyf_collect(pyt_29 * a0, pyt_8 * a1);
static pyt_26 * pyf_members(pyt_29 * a0, pyt_28 * a1);
static void pyf_parameter_list(pyt_12 * a0, pyt_26 * a1, bool a2);
static bool pyf_math_builtin(pyt_29 * a0, pyt_28 * a1);
static void pyf_signature(pyt_29 * a0, pyt_28 * a1, pyt_12 * a2);
static void pyf_signatures(pyt_29 * a0, pyt_8 * a1, pyt_12 * a2);
static void pyf_wrapper(pyt_28 * a0, pyt_12 * a1);
static void pyf_leave(pyt_22 * a0);
static void pyf_defer_call(pyt_22 * a0, pyt_7 * a1);
static void pyf_cleanup(pyt_22 * a0, pyt_21 * a1);
static pyt_18 pyf_unwrap_or_leave(pyt_22 * a0, pyt_7 * a1, pyt_24 * a2);
static void pyf_bind_unwrapped(pyt_22 * a0, pyt_7 * a1, pyt_18 a2);
static void pyf_binding(pyt_22 * a0, pyt_7 * a1);
static void pyf_assign(pyt_22 * a0, pyt_7 * a1);
static void pyf_return_value(pyt_22 * a0, pyt_7 * a1);
static py_str pyf_stepped(pyt_22 * a0, pyt_7 * a1, py_str a2, pyt_18 a3, pyt_18 a4, pyt_18 a5);
static void pyf_range_loop(pyt_22 * a0, pyt_7 * a1);
static void pyf_each_loop(pyt_22 * a0, pyt_7 * a1);
static bool pyf_match_statement(pyt_22 * a0, pyt_7 * a1);
static bool pyf_statements(pyt_22 * a0, pyt_7 * a1);
static bool pyf_intrinsic(py_str a0);
static pyt_18 pyf_call_invoke(pyt_22 * a0, pyt_24 * a1, py_str a2);
static void pyf_call_arity(pyt_22 * a0, pyt_7 * a1, int64_t a2);
static bool pyf_takes_owner(pyt_7 * a0, py_str a1);
static void pyf_unknown_function(pyt_22 * a0, pyt_7 * a1);
static pyt_18 pyf_call_named(pyt_22 * a0, pyt_7 * a1, pyt_24 * a2);
static py_str pyf_printer(pyt_24 * a0);
static void pyf_print_value(pyt_22 * a0, py_str a1, pyt_18 a2);
static py_str pyf_print_start(pyt_22 * a0, py_str a1);
static pyt_18 pyf_call_print(pyt_22 * a0, pyt_7 * a1);
static pyt_18 pyf_call_assert(pyt_22 * a0, pyt_7 * a1);
static pyt_18 pyf_expr_call(pyt_22 * a0, pyt_7 * a1, pyt_24 * a2);
static py_str pyf_owner_name(pyt_24 * a0);
static py_str pyf_named_type(pyt_22 * a0, pyt_7 * a1);
static pyt_7 * pyf_wrap(pyt_22 * a0, py_str a1, pyt_7 * a2);
static pyt_7 * pyf_method_call(pyt_22 * a0, pyt_7 * a1);
static pyt_7 * pyf_find_method(pyt_22 * a0, pyt_7 * a1);
static py_str pyf_module_with(pyt_22 * a0, py_str a1);
static bool pyf_imported(pyt_29 * a0, py_str a1);
static bool pyf_declares(py_str a0, py_str a1);
static void pyf_unknown_type(pyt_29 * a0, pyt_8 * a1, pyt_7 * a2, int64_t a3);
static void pyf_unknown_method(pyt_22 * a0, pyt_7 * a1);
extern double pyf_strtod(uint8_t * a0, uint8_t * * a1) __asm__(PY_SYMBOL "strtod");
extern float pyf_strtof(uint8_t * a0, uint8_t * * a1) __asm__(PY_SYMBOL "strtof");
static int64_t pyf_expr_count(pyt_7 * a0);
static bool pyf_is_none(pyt_22 * a0, pyt_7 * a1);
static pyt_18 pyf_optional_value(pyt_22 * a0, pyt_7 * a1, pyt_24 * a2);
static pyt_18 pyf_value(pyt_22 * a0, pyt_7 * a1, pyt_24 * a2);
static bool pyf_expr_compare(py_str a0);
static pyt_14 pyf_probe(pyt_22 * a0, pyt_7 * a1);
static pyt_14 pyf_firm(pyt_24 * a0);
static pyt_24 * pyf_known_type(pyt_22 * a0, pyt_7 * a1);
static pyt_14 pyf_better(pyt_14 a0, pyt_14 a1);
static pyt_14 pyf_probe_node(pyt_22 * a0, pyt_7 * a1);
static pyt_14 pyf_probe_intrinsic(pyt_22 * a0, pyt_7 * a1);
static pyt_25 * pyf_unify(pyt_22 * a0, pyt_28 * a1, pyt_25 * a2, pyt_7 * a3, pyt_24 * a4);
static pyt_15 pyf_infer(pyt_22 * a0, pyt_7 * a1, pyt_28 * a2, pyt_24 * a3);
static pyt_25 * pyf_type_arguments(pyt_22 * a0, pyt_28 * a1, pyt_25 * a2);
static pyt_28 * pyf_instance(pyt_22 * a0, pyt_7 * a1, pyt_28 * a2, pyt_24 * a3);
static pyt_18 pyf_expr_default(pyt_22 * a0, pyt_7 * a1, pyt_24 * a2);
static pyt_18 pyf_optional(pyt_22 * a0, pyt_7 * a1, pyt_24 * a2);
static pyt_18 pyf_unwrapped(pyt_22 * a0, pyt_18 a1);
static pyt_18 pyf_expr(pyt_22 * a0, pyt_7 * a1, pyt_24 * a2);
static pyt_18 pyf_expr_int(pyt_22 * a0, int64_t a1, uint64_t a2, bool a3, pyt_24 * a4);
static pyt_18 pyf_expr_float(pyt_22 * a0, pyt_7 * a1, pyt_24 * a2);
static pyt_18 pyf_expr_deref(pyt_22 * a0, int64_t a1, pyt_18 a2);
static pyt_18 pyf_expr_unary(pyt_22 * a0, pyt_7 * a1, pyt_24 * a2);
static pyt_18 pyf_expr_cast(pyt_22 * a0, pyt_7 * a1);
static pyt_18 pyf_expr_binary(pyt_22 * a0, pyt_7 * a1, pyt_24 * a2);
static pyt_16 pyf_operands(pyt_22 * a0, pyt_7 * a1, pyt_24 * a2);
static pyt_18 pyf_compare_optional(pyt_22 * a0, pyt_7 * a1, bool a2, pyt_24 * a3);
static void pyf_expr_unsupported(pyt_22 * a0, int64_t a1, py_str a2, pyt_24 * a3);
static pyt_18 pyf_binary(pyt_22 * a0, int64_t a1, py_str a2, pyt_18 a3, pyt_18 a4);
static py_str pyf_use_view(pyt_22 * a0, pyt_24 * a1);
static pyt_18 pyf_expr_field(pyt_22 * a0, pyt_7 * a1);
static py_str pyf_expr_index_check(pyt_22 * a0, int64_t a1, py_str a2, py_str a3);
static pyt_18 pyf_expr_sequence(pyt_22 * a0, pyt_7 * a1);
static bool pyf_array_literal(pyt_7 * a0);
static pyt_18 pyf_argument(pyt_22 * a0, pyt_7 * a1, pyt_7 * a2, pyt_7 * a3, pyt_24 * a4);
static uint64_t pyf_array_count(pyt_7 * a0);
static void pyf_store_element(pyt_22 * a0, py_str a1, int64_t a2, py_str a3);
static pyt_18 pyf_expr_array(pyt_22 * a0, pyt_7 * a1, pyt_24 * a2);
static pyt_18 pyf_fill_array(pyt_22 * a0, pyt_7 * a1, pyt_24 * a2, py_str a3);
static pyt_18 pyf_expr_record(pyt_22 * a0, pyt_7 * a1, pyt_24 * a2);
static bool pyf_expr_pattern(pyt_37 a0, py_str a1);
static pyt_17 pyf_match_cases(pyt_22 * a0, pyt_7 * a1);
static void pyf_match_arm(pyt_22 * a0, pyt_18 a1, pyt_7 * a2, pyt_17 * a3);
static void pyf_match_end(pyt_22 * a0, pyt_7 * a1, pyt_24 * a2, pyt_17 a3);
static pyt_18 pyf_expr_match(pyt_22 * a0, pyt_7 * a1, pyt_24 * a2);
static void pyf_enter(pyt_22 * a0, bool a1);
static pyt_22 * pyf_new_body(pyt_10 * a0, pyt_29 * a1, pyt_8 * a2, pyt_24 * a3);
static pyt_18 pyf_plain(pyt_24 * a0, py_str a1);
static pyt_18 pyf_discriminant(pyt_24 * a0, py_str a1);
static pyt_18 pyf_temporary(pyt_24 * a0, py_str a1);
static bool pyf_writable(pyt_18 a0);
static void pyf_link_binding(pyt_38 a0, pyt_19 * a1);
static void pyf_bind(pyt_22 * a0, py_str a1, pyt_18 a2);
static void pyf_bind_fixed(pyt_22 * a0, py_str a1, pyt_18 a2, py_str a3);
static pyt_19 * pyf_local(pyt_21 * a0, py_str a1);
static void pyf_need_mutable(pyt_22 * a0, int64_t a1, pyt_7 * a2, py_str a3);
static pyt_18 pyf_lookup(pyt_22 * a0, py_str a1);
static int64_t pyf_name_distance(py_str a0, py_str a1);
static pyt_23 pyf_guess(py_str a0);
static void pyf_consider(pyt_23 * a0, py_str a1);
static py_str pyf_did_you_mean(pyt_10 * a0, pyt_23 * a1);
static void pyf_unknown_name(pyt_22 * a0, pyt_7 * a1);
static py_str pyf_fresh(pyt_22 * a0);
static void pyf_line(pyt_22 * a0, py_str a1);
static pyt_18 pyf_temp(pyt_22 * a0, pyt_24 * a1, py_str a2);
static pyt_18 pyf_freeze(pyt_22 * a0, pyt_18 a1);
static py_str pyf_c_quote(pyt_10 * a0, py_str a1);
static py_str pyf_literal(pyt_10 * a0, py_str a1);
static py_str pyf_loc(pyt_22 * a0, int64_t a1);
static py_str pyf_cat5(pyt_10 * a0, py_str a1, py_str a2, py_str a3, py_str a4, py_str a5);
static py_str pyf_cat4(pyt_10 * a0, py_str a1, py_str a2, py_str a3, py_str a4);
static int64_t pyf_bucket(py_str a0, int64_t a1);
static pyt_28 * pyf_global(pyt_29 * a0, py_str a1);
static pyt_26 * pyf_member(pyt_24 * a0, py_str a1);
static bool pyf_integer(pyt_24 * a0);
static bool pyf_numeric(pyt_24 * a0);
static pyt_24 * pyf_new_type(pyt_29 * a0, int32_t a1, py_str a2, py_str a3, int64_t a4);
static pyt_24 * pyf_scalar(pyt_29 * a0, int32_t a1, py_str a2, py_str a3, int64_t a4);
static pyt_29 * pyf_new_program(pyt_10 * a0, int64_t a1, bool a2, bool a3);
static pyt_24 * pyf_builtin_type(pyt_29 * a0, py_str a1);
static pyt_24 * pyf_aggregate(pyt_29 * a0, int32_t a1, py_str a2, pyt_24 * a3);
static pyt_24 * pyf_pointer(pyt_29 * a0, pyt_24 * a1);
static pyt_24 * pyf_slice_type(pyt_29 * a0, pyt_24 * a1);
static pyt_24 * pyf_option_type(pyt_29 * a0, pyt_24 * a1);
static int64_t pyf_method_dot(py_str a0);
static py_str pyf_c_symbol(pyt_29 * a0, py_str a1, int64_t a2);
static pyt_25 * pyf_type_argument(pyt_25 * a0, py_str a1);
static pyt_25 * pyf_append_argument(pyt_29 * a0, pyt_25 * a1, py_str a2, pyt_24 * a3);
static pyt_28 * pyf_instantiate(pyt_29 * a0, pyt_28 * a1, pyt_25 * a2);
static pyt_24 * pyf_generic_type(pyt_29 * a0, pyt_8 * a1, pyt_7 * a2, int64_t a3);
static bool pyf_valid_length(pyt_8 * a0, int64_t a1, uint64_t a2);
static pyt_24 * pyf_array_type(pyt_29 * a0, pyt_8 * a1, int64_t a2, uint64_t a3, pyt_24 * a4);
static pyt_24 * pyf_intern_array(pyt_29 * a0, pyt_8 * a1, int64_t a2, uint64_t a3, pyt_24 * a4);
static pyt_24 * pyf_resolve_at(pyt_29 * a0, pyt_8 * a1, pyt_7 * a2, int64_t a3);
static pyt_24 * pyf_try_resolve(pyt_29 * a0, pyt_7 * a1);
static pyt_24 * pyf_result_type(pyt_29 * a0, pyt_8 * a1, pyt_7 * a2, int64_t a3);
static void pyf_mismatch(pyt_8 * a0, int64_t a1, pyt_24 * a2, pyt_24 * a3);
static void pyf_layout_error(pyt_29 * a0, pyt_24 * a1, py_str a2);
static void pyf_too_large(pyt_29 * a0, pyt_24 * a1);
static int64_t pyf_align_size(int64_t a0, int64_t a1);
static void pyf_layout(pyt_29 * a0, pyt_24 * a1, int64_t a2, pyt_24 * a3, pyt_12 * a4);
static void pyf_definitions(pyt_29 * a0, pyt_12 * a1);
static bool pyf_braced_list(int32_t a0);
static bool pyf_expanded(int32_t a0);
static py_str pyf_delimiter(int32_t a0);
static bool pyf_dot_operator(py_str a0);
static bool pyf_needs_space(pyt_32 a0, py_str a1);
static bool pyf_operand_word(py_str a0);
static int32_t pyf_next_group(pyt_31 * a0, py_str a1, py_str a2, bool a3, bool a4);
static py_str pyf_format_source(pyt_8 * a0);
static py_str pyf_driver_usage(py_str a0) {
bool v1 = py_str_eq(a0, ((py_str){(const uint8_t *)"run", 3}));
if (v1) {
return ((py_str){(const uint8_t *)"pylos [run] [--debug | --release] [--sanitize] FILE [--] [ARGS...]\012Run a script in debug mode by default. Arguments after FILE go to the script.\012Unchanged programs start from a cache. Set PYLOS_CACHE to move it or to off to disable it.", 235});
}
bool v2 = py_str_eq(a0, ((py_str){(const uint8_t *)"check", 5}));
if (v2) {
return ((py_str){(const uint8_t *)"pylos check [--json] FILE\012Check declarations, types and imports, including tests. No C compiler needed.\012Use --json for a machine-readable result on stdout.", 155});
}
bool v3 = py_str_eq(a0, ((py_str){(const uint8_t *)"build", 5}));
if (v3) {
return ((py_str){(const uint8_t *)"pylos build [--debug | --release] [--sanitize] FILE [-o PATH]\012Build an optimized native executable at build/<file stem> or PATH. Set CC to override the C compiler.", 163});
}
bool v4 = py_str_eq(a0, ((py_str){(const uint8_t *)"test", 4}));
if (v4) {
return ((py_str){(const uint8_t *)"pylos test [--debug | --release] [--sanitize] FILE\012Run test blocks in the entry file and imports in debug mode by default.", 122});
}
bool v5 = py_str_eq(a0, ((py_str){(const uint8_t *)"fmt", 3}));
if (v5) {
return ((py_str){(const uint8_t *)"pylos fmt [--check] FILE...\012Format files in place. Use - for stdin and stdout. --check exits 1 if changes are needed.", 117});
}
bool v6 = py_str_eq(a0, ((py_str){(const uint8_t *)"emit-c", 6}));
if (v6) {
return ((py_str){(const uint8_t *)"pylos emit-c FILE [-o PATH]\012Write self-contained C11 to stdout or PATH.", 71});
}
bool v7 = py_str_eq(a0, ((py_str){(const uint8_t *)"guide", 5}));
if (v7) {
return ((py_str){(const uint8_t *)"pylos guide\012Print a one-page guide to the language, library and tools as Markdown.", 82});
}
return ((py_str){NULL, 0});
}

static bool pyf_driver_option(py_str a0) {
int64_t v1 = (a0).len;
bool v2 = (v1) > (INT64_C(1));
bool v3 = v2;
if (v3) {
int64_t v4 = py_index(INT64_C(0), (a0).len, "compiler/main.pylos", 32);
uint8_t v5 = (a0).data[v4];
bool v6 = (v5) == (UINT64_C(45));
v3 = v6;
}
return v3;
}

static int64_t pyf_driver_error(py_str a0, py_str a1) {
pyf_stderr(a0);
pyf_stderr(((py_str){(const uint8_t *)"\012", 1}));
int64_t v1 = (a1).len;
bool v2 = (v1) > (INT64_C(0));
if (v2) {
pyf_stderr(a1);
pyf_stderr(((py_str){(const uint8_t *)"\012", 1}));
}
return INT64_C(1);
}

static int64_t pyf_driver_format(pyt_10 * a0, int64_t a1, py_str a2) {
int64_t v1 = a1;
int64_t v2 = v1;
int64_t v3 = (int64_t)py_argc - 1;
bool v4 = (v2) < (v3);
bool v5 = v4;
if (v5) {
int64_t v6 = v1;
py_str v7 = py_arg(v6, "compiler/main.pylos", 46);
bool v8 = py_str_eq(v7, ((py_str){(const uint8_t *)"--check", 7}));
v5 = v8;
}
if (v5) {
int64_t v9 = v1;
int64_t v10 = (int64_t)(((uint64_t)(v9) + (uint64_t)(INT64_C(1))));
v1 = v10;
}
int64_t v11 = v1;
int64_t v12 = (int64_t)py_argc - 1;
bool v13 = (v11) == (v12);
if (v13) {
int64_t v14 = pyf_driver_error(a2, ((py_str){NULL, 0}));
return v14;
}
int64_t v15 = v1;
int64_t v16 = (int64_t)py_argc - 1;
for (int64_t v17 = v15; v17 < v16; ++v17) {
py_str v18 = py_arg(v17, "compiler/main.pylos", 55);
bool v19 = pyf_driver_option(v18);
if (v19) {
py_str v20 = py_arg(v17, "compiler/main.pylos", 56);
py_str v21 = pyf_cat3(a0, ((py_str){(const uint8_t *)"unknown option '", 16}), v20, ((py_str){(const uint8_t *)"'", 1}));
int64_t v22 = pyf_driver_error(v21, a2);
return v22;
}
}
int64_t v23 = INT64_C(0);
int64_t v24 = v1;
int64_t v25 = (int64_t)py_argc - 1;
for (int64_t v26 = v24; v26 < v25; ++v26) {
pyt_10 v27 = pyf_arena();
py_str v28 = py_arg(v26, "compiler/main.pylos", 62);
py_str v29 = pyf_read_source((&(v27)), v28, false);
pyt_8 * v30 = pyf_source((&(v27)), v28, v29, false);
py_str v31 = pyf_format_source(v30);
if (v5) {
bool v32 = !py_str_eq(v29, v31);
if (v32) {
py_str v33 = pyf_cat3((&(v27)), ((py_str){(const uint8_t *)"would reformat ", 15}), v28, ((py_str){(const uint8_t *)"\012", 1}));
pyf_stderr(v33);
v23 = INT64_C(1);
}
}
else {
bool v34 = py_str_eq(v28, ((py_str){(const uint8_t *)"-", 1}));
if (v34) {
pyf_stdout(v31);
}
else {
bool v35 = !py_str_eq(v29, v31);
bool v36 = v35;
if (v36) {
bool v37 = pyf_native_replace((&(v27)), v28, v31);
bool v38 = ((bool)!(v37));
v36 = v38;
}
if (v36) {
pyf_drop_arena((&(v27)));
return INT64_C(1);
}
}
}
pyf_drop_arena((&(v27)));
}
int64_t v39 = v23;
return v39;
}

static py_str pyf_driver_default(pyt_10 * a0, py_str a1) {
bool v1 = py_str_eq(a1, ((py_str){(const uint8_t *)"-", 1}));
if (v1) {
return ((py_str){(const uint8_t *)"build/out", 9});
}
int64_t v2 = INT64_C(0);
int64_t v3 = (a1).len;
int64_t v4 = (a1).len;
for (int64_t v5 = INT64_C(0); v5 < v4; ++v5) {
int64_t v6 = py_index(v5, (a1).len, "compiler/main.pylos", 88);
uint8_t v7 = (a1).data[v6];
bool v8 = (v7) == (UINT64_C(47));
if (v8) {
int64_t v9 = (int64_t)(((uint64_t)(v5) + (uint64_t)(INT64_C(1))));
v2 = v9;
int64_t v10 = (a1).len;
v3 = v10;
}
else {
int64_t v11 = py_index(v5, (a1).len, "compiler/main.pylos", 91);
uint8_t v12 = (a1).data[v11];
bool v13 = (v12) == (UINT64_C(46));
bool v14 = v13;
if (v14) {
bool v15 = (v5) > (v2);
v14 = v15;
}
if (v14) {
v3 = v5;
}
}
}
int64_t v16 = v2;
int64_t v17 = v3;
py_bounds(v16, v17, (a1).len, "compiler/main.pylos", 95);
py_str v18 = (py_str){v16 ? (a1).data + v16 : (a1).data, v17 - v16};
py_str v19 = pyf_cat(a0, ((py_str){(const uint8_t *)"build/", 6}), v18);
return v19;
}

static int64_t pyf_driver(pyt_10 * a0) {
int64_t v1 = (int64_t)py_argc - 1;
bool v2 = (v1) == (INT64_C(0));
if (v2) {
py_str v3 = pyf_cat(a0, pyc_driver_help, ((py_str){(const uint8_t *)"\012", 1}));
pyf_stdout(v3);
return INT64_C(0);
}
py_str v4 = py_arg(INT64_C(0), "compiler/main.pylos", 103);
bool v5 = py_str_eq(v4, ((py_str){(const uint8_t *)"help", 4}));
bool v6 = v5;
if (!v6) {
bool v7 = py_str_eq(v4, ((py_str){(const uint8_t *)"--help", 6}));
v6 = v7;
}
bool v8 = v6;
if (!v8) {
bool v9 = py_str_eq(v4, ((py_str){(const uint8_t *)"-h", 2}));
v8 = v9;
}
if (v8) {
int64_t v10 = (int64_t)py_argc - 1;
bool v11 = (v10) == (INT64_C(1));
if (v11) {
py_str v12 = pyf_cat(a0, pyc_driver_help, ((py_str){(const uint8_t *)"\012", 1}));
pyf_stdout(v12);
return INT64_C(0);
}
py_str v13 = py_arg(INT64_C(1), "compiler/main.pylos", 109);
py_str v14 = pyf_driver_usage(v13);
bool v15 = py_str_eq(v14, ((py_str){NULL, 0}));
if (v15) {
py_str v16 = py_arg(INT64_C(1), "compiler/main.pylos", 111);
py_str v17 = pyf_cat3(a0, ((py_str){(const uint8_t *)"unknown command '", 17}), v16, ((py_str){(const uint8_t *)"'", 1}));
int64_t v18 = pyf_driver_error(v17, pyc_driver_help);
return v18;
}
py_str v19 = pyf_cat(a0, v14, ((py_str){(const uint8_t *)"\012", 1}));
pyf_stdout(v19);
return INT64_C(0);
}
bool v20 = py_str_eq(v4, ((py_str){(const uint8_t *)"version", 7}));
bool v21 = v20;
if (!v21) {
bool v22 = py_str_eq(v4, ((py_str){(const uint8_t *)"--version", 9}));
v21 = v22;
}
bool v23 = v21;
if (!v23) {
bool v24 = py_str_eq(v4, ((py_str){(const uint8_t *)"-V", 2}));
v23 = v24;
}
if (v23) {
pyf_stdout(((py_str){(const uint8_t *)"pylos 0.4.0\012", 12}));
return INT64_C(0);
}
py_str v25 = v4;
int64_t v26 = INT64_C(1);
py_str v27 = v25;
py_str v28 = pyf_driver_usage(v27);
bool v29 = py_str_eq(v28, ((py_str){NULL, 0}));
if (v29) {
v25 = ((py_str){(const uint8_t *)"run", 3});
v26 = INT64_C(0);
}
py_str v30 = v25;
py_str v31 = pyf_driver_usage(v30);
int64_t v32 = v26;
int64_t v33 = (int64_t)py_argc - 1;
bool v34 = (v32) < (v33);
bool v35 = v34;
if (v35) {
int64_t v36 = v26;
py_str v37 = py_arg(v36, "compiler/main.pylos", 127);
bool v38 = py_str_eq(v37, ((py_str){(const uint8_t *)"--help", 6}));
bool v39 = v38;
if (!v39) {
int64_t v40 = v26;
py_str v41 = py_arg(v40, "compiler/main.pylos", 127);
bool v42 = py_str_eq(v41, ((py_str){(const uint8_t *)"-h", 2}));
v39 = v42;
}
v35 = v39;
}
if (v35) {
py_str v43 = pyf_cat(a0, v31, ((py_str){(const uint8_t *)"\012", 1}));
pyf_stdout(v43);
return INT64_C(0);
}
py_str v44 = v25;
bool v45 = py_str_eq(v44, ((py_str){(const uint8_t *)"guide", 5}));
if (v45) {
int64_t v46 = v26;
int64_t v47 = (int64_t)py_argc - 1;
bool v48 = (v46) != (v47);
if (v48) {
int64_t v49 = pyf_driver_error(((py_str){(const uint8_t *)"guide takes no arguments", 24}), v31);
return v49;
}
pyf_stdout(pyc_language_guide);
return INT64_C(0);
}
py_str v50 = v25;
bool v51 = py_str_eq(v50, ((py_str){(const uint8_t *)"fmt", 3}));
if (v51) {
int64_t v52 = v26;
int64_t v53 = pyf_driver_format(a0, v52, v31);
return v53;
}
py_str v54 = v25;
bool v55 = py_str_eq(v54, ((py_str){(const uint8_t *)"run", 3}));
bool v56 = v55;
if (!v56) {
py_str v57 = v25;
bool v58 = py_str_eq(v57, ((py_str){(const uint8_t *)"test", 4}));
v56 = v58;
}
bool v59 = v56;
if (!v59) {
py_str v60 = v25;
bool v61 = py_str_eq(v60, ((py_str){(const uint8_t *)"build", 5}));
v59 = v61;
}
py_str v62 = v25;
bool v63 = py_str_eq(v62, ((py_str){(const uint8_t *)"build", 5}));
bool v64 = false;
bool v65 = false;
bool v66 = false;
bool v67 = false;
py_str v68 = ((py_str){NULL, 0});
bool v69 = false;
py_str v70 = ((py_str){NULL, 0});
for (;;) {
int64_t v71 = v26;
int64_t v72 = (int64_t)py_argc - 1;
bool v73 = (v71) < (v72);
if (!(v73)) break;
int64_t v74 = v26;
py_str v75 = py_arg(v74, "compiler/main.pylos", 151);
int64_t v76 = v26;
int64_t v77 = (int64_t)(((uint64_t)(v76) + (uint64_t)(INT64_C(1))));
v26 = v77;
py_str v78 = v25;
bool v79 = py_str_eq(v78, ((py_str){(const uint8_t *)"check", 5}));
bool v80 = v79;
if (v80) {
bool v81 = py_str_eq(v75, ((py_str){(const uint8_t *)"--json", 6}));
v80 = v81;
}
if (v80) {
v66 = true;
}
else {
bool v82 = v59;
if (v82) {
bool v83 = py_str_eq(v75, ((py_str){(const uint8_t *)"--sanitize", 10}));
v82 = v83;
}
if (v82) {
v65 = true;
}
else {
bool v84 = v59;
if (v84) {
bool v85 = py_str_eq(v75, ((py_str){(const uint8_t *)"--release", 9}));
bool v86 = v85;
if (!v86) {
bool v87 = py_str_eq(v75, ((py_str){(const uint8_t *)"--debug", 7}));
v86 = v87;
}
v84 = v86;
}
if (v84) {
bool v88 = v64;
if (v88) {
bool v89 = v63;
bool v90 = py_str_eq(v75, ((py_str){(const uint8_t *)"--release", 9}));
bool v91 = (v89) != (v90);
v88 = v91;
}
if (v88) {
int64_t v92 = pyf_driver_error(((py_str){(const uint8_t *)"choose --debug or --release", 27}), v31);
return v92;
}
v64 = true;
bool v93 = py_str_eq(v75, ((py_str){(const uint8_t *)"--release", 9}));
v63 = v93;
}
else {
bool v94 = py_str_eq(v75, ((py_str){(const uint8_t *)"-o", 2}));
bool v95 = v94;
if (v95) {
py_str v96 = v25;
bool v97 = py_str_eq(v96, ((py_str){(const uint8_t *)"build", 5}));
bool v98 = v97;
if (!v98) {
py_str v99 = v25;
bool v100 = py_str_eq(v99, ((py_str){(const uint8_t *)"emit-c", 6}));
v98 = v100;
}
v95 = v98;
}
if (v95) {
if (v69) {
int64_t v101 = pyf_driver_error(((py_str){(const uint8_t *)"only one output path is allowed", 31}), v31);
return v101;
}
int64_t v102 = v26;
int64_t v103 = (int64_t)py_argc - 1;
bool v104 = (v102) == (v103);
if (v104) {
int64_t v105 = pyf_driver_error(((py_str){(const uint8_t *)"expected a path after -o", 24}), ((py_str){NULL, 0}));
return v105;
}
v69 = true;
int64_t v106 = v26;
py_str v107 = py_arg(v106, "compiler/main.pylos", 171);
v70 = v107;
int64_t v108 = v26;
int64_t v109 = (int64_t)(((uint64_t)(v108) + (uint64_t)(INT64_C(1))));
v26 = v109;
}
else {
bool v110 = pyf_driver_option(v75);
if (v110) {
py_str v111 = pyf_cat3(a0, ((py_str){(const uint8_t *)"unknown option '", 16}), v75, ((py_str){(const uint8_t *)"'", 1}));
int64_t v112 = pyf_driver_error(v111, v31);
return v112;
}
else {
if (v67) {
py_str v113 = pyf_cat3(a0, ((py_str){(const uint8_t *)"unexpected argument '", 21}), v75, ((py_str){(const uint8_t *)"'", 1}));
int64_t v114 = pyf_driver_error(v113, v31);
return v114;
}
else {
v67 = true;
v68 = v75;
py_str v115 = v25;
bool v116 = py_str_eq(v115, ((py_str){(const uint8_t *)"run", 3}));
if (v116) {
break;
}
}
}
}
}
}
}
}
bool v117 = ((bool)!(v67));
if (v117) {
int64_t v118 = pyf_driver_error(((py_str){(const uint8_t *)"expected a source file", 22}), v31);
return v118;
}
py_str v119 = v68;
bool v120 = v66;
pyt_8 * v121 = pyf_load(a0, v119, v120);
py_str v122 = v25;
bool v123 = py_str_eq(v122, ((py_str){(const uint8_t *)"test", 4}));
py_str v124 = v25;
bool v125 = py_str_eq(v124, ((py_str){(const uint8_t *)"check", 5}));
py_str v126 = pyf_lower(a0, v121, v123, v125);
py_str v127 = v25;
bool v128 = py_str_eq(v127, ((py_str){(const uint8_t *)"check", 5}));
if (v128) {
if (v66) {
pyf_stdout(((py_str){(const uint8_t *)"{\"ok\":true,\"diagnostics\":[]}\012", 29}));
}
return INT64_C(0);
}
py_str v129 = v25;
bool v130 = py_str_eq(v129, ((py_str){(const uint8_t *)"emit-c", 6}));
bool v131 = v130;
if (v131) {
bool v132 = ((bool)!(v69));
v131 = v132;
}
if (v131) {
pyf_stdout(v126);
return INT64_C(0);
}
py_str v133 = v25;
bool v134 = py_str_eq(v133, ((py_str){(const uint8_t *)"build", 5}));
bool v135 = v134;
if (v135) {
bool v136 = ((bool)!(v69));
v135 = v136;
}
if (v135) {
py_str v137 = v68;
py_str v138 = pyf_driver_default(a0, v137);
v70 = v138;
v69 = true;
}
int64_t v139 = v26;
int64_t v140 = (int64_t)py_argc - 1;
bool v141 = (v139) < (v140);
bool v142 = v141;
if (v142) {
int64_t v143 = v26;
py_str v144 = py_arg(v143, "compiler/main.pylos", 205);
bool v145 = py_str_eq(v144, ((py_str){(const uint8_t *)"--", 2}));
v142 = v145;
}
if (v142) {
int64_t v146 = v26;
int64_t v147 = (int64_t)(((uint64_t)(v146) + (uint64_t)(INT64_C(1))));
v26 = v147;
}
py_str v148 = v25;
bool v149 = py_str_eq(v148, ((py_str){(const uint8_t *)"emit-c", 6}));
bool v150 = v63;
bool v151 = v65;
bool v152 = v69;
py_str v153 = v70;
int64_t v154 = v26;
int64_t v155 = pyf_native_stage(a0, v121, v126, v149, v150, v151, v152, v153, v154);
return v155;
}

static int64_t pyf_main(void) {
pyt_10 v1 = pyf_arena();
int64_t v2 = pyf_driver((&(v1)));
{
pyf_drop_arena((&(v1)));
}
return v2;
}

static bool pyf_native_write(pyt_10 * a0, py_str a1, py_str a2) {
uint8_t * v1 = pyf_cstr(a0, a1);
uint8_t * v2 = pyf_cstr(a0, ((py_str){(const uint8_t *)"wb", 2}));
uint8_t * v3 = pyf_fopen(v1, v2);
bool v4 = (v3) == (((uint8_t *)NULL));
if (v4) {
pyf_perror(v1);
return false;
}
int64_t v5 = (a2).len;
uint64_t v6 = ((uint64_t)(v5));
bool v7 = (v6) == (UINT64_C(0));
bool v8 = v7;
if (!v8) {
uint8_t * v9 = pyf_raw(a2);
uint64_t v10 = pyf_fwrite(v9, UINT64_C(1), v6, v3);
bool v11 = (v10) == (v6);
v8 = v11;
}
bool v12 = ((bool)!(v8));
if (v12) {
pyf_perror(v1);
}
int32_t v13 = pyf_fclose(v3);
bool v14 = (v13) != (INT64_C(0));
if (v14) {
pyf_perror(v1);
return false;
}
return v8;
}

static bool pyf_native_test(pyt_10 * a0, py_str a1, py_str a2) {
pyt_1 v1 = pyf_native_job(a0, INT64_C(4));
pyf_native_arg((&(v1)), ((py_str){(const uint8_t *)"/bin/sh", 7}));
pyf_native_arg((&(v1)), ((py_str){(const uint8_t *)"-c", 2}));
pyf_native_arg((&(v1)), a1);
pyf_native_arg((&(v1)), a2);
int64_t v2 = pyf_native_launch((&(v1)), ((py_str){(const uint8_t *)"cannot run /bin/sh", 18}));
bool v3 = (v2) == (INT64_C(0));
return v3;
}

static bool pyf_native_replace(pyt_10 * a0, py_str a1, py_str a2) {
py_str v1 = pyf_canonical(a0, a1);
bool v2 = py_str_eq(v1, ((py_str){NULL, 0}));
bool v3 = v2;
if (!v3) {
bool v4 = pyf_native_test(a0, ((py_str){(const uint8_t *)"[ -f \"$0\" ]", 11}), v1);
bool v5 = ((bool)!(v4));
v3 = v5;
}
if (v3) {
bool v6 = pyf_native_write(a0, a1, a2);
return v6;
}
py_str v7 = pyf_parent_dir(v1);
py_str v8 = pyf_join_path(a0, v7, ((py_str){(const uint8_t *)".pylos-XXXXXX", 13}));
uint8_t * v9 = pyf_cstr(a0, v8);
uint8_t * v10 = pyf_mkdtemp(v9);
bool v11 = (v10) == (((uint8_t *)NULL));
if (v11) {
py_str v12 = pyf_cat(a0, ((py_str){(const uint8_t *)"cannot write beside ", 20}), a1);
uint8_t * v13 = pyf_cstr(a0, v12);
pyf_perror(v13);
return false;
}
py_str v14 = pyf_from_c(v10);
py_str v15 = pyf_join_path(a0, v14, ((py_str){(const uint8_t *)"source", 6}));
pyt_1 v16 = pyf_native_job(a0, INT64_C(4));
pyf_native_arg((&(v16)), ((py_str){(const uint8_t *)"cp", 2}));
pyf_native_arg((&(v16)), ((py_str){(const uint8_t *)"-p", 2}));
pyf_native_arg((&(v16)), v1);
pyf_native_arg((&(v16)), v15);
int64_t v17 = pyf_native_launch((&(v16)), ((py_str){(const uint8_t *)"cannot run cp", 13}));
bool v18 = (v17) != (INT64_C(0));
bool v19 = v18;
if (!v19) {
bool v20 = pyf_native_write(a0, v15, a2);
bool v21 = ((bool)!(v20));
v19 = v21;
}
if (v19) {
{
pyf_native_cleanup(a0, v14, v15, v15);
}
return false;
}
uint8_t * v22 = pyf_cstr(a0, v15);
uint8_t * v23 = pyf_cstr(a0, v1);
int32_t v24 = pyf_rename(v22, v23);
bool v25 = (v24) != (INT64_C(0));
if (v25) {
uint8_t * v26 = pyf_cstr(a0, a1);
pyf_perror(v26);
{
pyf_native_cleanup(a0, v14, v15, v15);
}
return false;
}
{
pyf_native_cleanup(a0, v14, v15, v15);
}
return true;
}

static bool pyf_native_mkdir(pyt_10 * a0, py_str a1) {
int64_t v1 = (a1).len;
bool v3 = INT64_C(1) <= v1;
for (int64_t v2 = INT64_C(1); v3; v3 = v2 != v1, v2 += v3) {
int64_t v4 = (a1).len;
bool v5 = (v2) < (v4);
bool v6 = v5;
if (v6) {
int64_t v7 = py_index(v2, (a1).len, "compiler/native.pylos", 94);
uint8_t v8 = (a1).data[v7];
bool v9 = (v8) != (UINT64_C(47));
v6 = v9;
}
if (v6) {
continue;
}
py_bounds(0, v2, (a1).len, "compiler/native.pylos", 97);
py_str v10 = (py_str){0 ? (a1).data + 0 : (a1).data, v2 - 0};
uint8_t * v11 = pyf_cstr(a0, v10);
int32_t v12 = pyf_access(v11, INT64_C(0));
bool v13 = (v12) != (INT64_C(0));
bool v14 = v13;
if (v14) {
int32_t v15 = pyf_mkdir(v11, UINT64_C(511));
bool v16 = (v15) != (INT64_C(0));
v14 = v16;
}
bool v17 = v14;
if (v17) {
int32_t v18 = pyf_access(v11, INT64_C(0));
bool v19 = (v18) != (INT64_C(0));
v17 = v19;
}
if (v17) {
pyf_perror(v11);
return false;
}
}
return true;
}

static pyt_1 pyf_native_job(pyt_10 * a0, int64_t a1) {
int64_t v1 = (int64_t)(((uint64_t)(a1) + (uint64_t)(INT64_C(1))));
int64_t v2 = (int64_t)(((uint64_t)(v1) * (uint64_t)(((int64_t)sizeof(uint8_t *)))));
uint8_t * v3 = pyf_take(a0, v2);
uint8_t * * v4 = ((uint8_t * *)(v3));
int64_t v5 = (int64_t)(((uint64_t)(a1) + (uint64_t)(INT64_C(1))));
if (v5 < 0 || (v5 && !(v4))) py_fail("compiler/native.pylos", 115, "invalid view");
pyt_33 v6 = (pyt_33){v4, v5};
pyt_1 v7 = {0};
v7.f_mem = a0;
v7.f_argv = v6;
v7.f_count = INT64_C(0);
v7.f_tools = false;
return v7;
}

static void pyf_native_arg(pyt_1 * a0, py_str a1) {
py_nonnull(a0, "compiler/native.pylos", 120);
pyt_33 v1 = ((*a0)).f_argv;
py_nonnull(a0, "compiler/native.pylos", 120);
int64_t v2 = py_index(((*a0)).f_count, (v1).len, "compiler/native.pylos", 120);
py_nonnull(a0, "compiler/native.pylos", 120);
pyt_10 * v3 = ((*a0)).f_mem;
uint8_t * v4 = pyf_cstr(v3, a1);
(v1).data[v2] = v4;
py_nonnull(a0, "compiler/native.pylos", 121);
int64_t v5 = ((*a0)).f_count;
int64_t v6 = (int64_t)(((uint64_t)(v5) + (uint64_t)(INT64_C(1))));
((*a0)).f_count = v6;
}

static int64_t pyf_native_launch(pyt_1 * a0, py_str a1) {
py_nonnull(a0, "compiler/native.pylos", 127);
pyt_10 * v1 = ((*a0)).f_mem;
uint8_t * v2 = pyf_cstr(v1, a1);
int32_t v3 = pyf_fork();
bool v4 = (v3) < (INT64_C(0));
if (v4) {
pyf_perror(v2);
return INT64_C(1);
}
bool v5 = (v3) == (INT64_C(0));
if (v5) {
py_nonnull(a0, "compiler/native.pylos", 134);
if (((*a0)).f_tools) {
py_nonnull(a0, "compiler/native.pylos", 135);
pyt_10 * v6 = ((*a0)).f_mem;
uint8_t * v7 = pyf_cstr(v6, ((py_str){(const uint8_t *)"DEVELOPER_DIR", 13}));
py_nonnull(a0, "compiler/native.pylos", 135);
pyt_10 * v8 = ((*a0)).f_mem;
uint8_t * v9 = pyf_cstr(v8, ((py_str){(const uint8_t *)"/Library/Developer/CommandLineTools", 35}));
int32_t v10 = pyf_setenv(v7, v9, INT64_C(0));
}
py_nonnull(a0, "compiler/native.pylos", 137);
pyt_33 v11 = ((*a0)).f_argv;
int64_t v12 = py_index(INT64_C(0), (v11).len, "compiler/native.pylos", 137);
uint8_t * v13 = (v11).data[v12];
py_nonnull(a0, "compiler/native.pylos", 137);
pyt_33 v14 = ((*a0)).f_argv;
uint8_t * * v15 = (v14).data;
int32_t v16 = pyf_execvp(v13, v15);
pyf_perror(v2);
pyf__exit(INT64_C(127));
}
int32_t v17 = INT64_C(0);
int32_t v18 = pyf_waitpid(v3, (&(v17)), INT64_C(0));
bool v19 = (v18) < (INT64_C(0));
if (v19) {
pyf_perror(v2);
return INT64_C(1);
}
int64_t v20 = ((int64_t)(v17));
int64_t v21 = (int64_t)(((uint64_t)(v20) & (uint64_t)(INT64_C(127))));
bool v22 = (v21) != (INT64_C(0));
if (v22) {
int64_t v23 = (int64_t)(((uint64_t)(0) - (uint64_t)(v21)));
return v23;
}
int64_t v24 = ((int64_t)(v17));
int64_t v25 = INT64_C(8);
if ((uint64_t)v25 >= 64) py_fail("compiler/native.pylos", 150, "shift count out of range");
int64_t v26 = (int64_t)(((int64_t)(v24) >> v25));
int64_t v27 = (int64_t)(((uint64_t)(v26) & (uint64_t)(INT64_C(255))));
return v27;
}

static pyt_1 pyf_native_compiler(pyt_10 * a0, bool a1, bool a2, bool a3) {
uint8_t * v1 = pyf_cstr(a0, ((py_str){(const uint8_t *)"CC", 2}));
uint8_t * v2 = pyf_getenv(v1);
py_str v3 = ((py_str){(const uint8_t *)"cc", 2});
bool v4 = (v2) != (((uint8_t *)NULL));
bool v5 = v4;
if (v5) {
py_str v6 = pyf_from_c(v2);
bool v7 = !py_str_eq(v6, ((py_str){NULL, 0}));
v5 = v7;
}
if (v5) {
py_str v8 = pyf_from_c(v2);
v3 = v8;
}
py_str v9 = v3;
int64_t v10 = (v9).len;
int64_t v11 = (int64_t)(((uint64_t)(INT64_C(20)) + (uint64_t)(v10)));
pyt_1 v12 = pyf_native_job(a0, v11);
uint8_t * v13 = pyf_take(a0, INT64_C(4096));
bool v14 = (v2) == (((uint8_t *)NULL));
bool v15 = v14;
if (v15) {
uint8_t * v16 = pyf_cstr(a0, ((py_str){(const uint8_t *)"SDKROOT", 7}));
uint8_t * v17 = pyf_getenv(v16);
bool v18 = (v17) == (((uint8_t *)NULL));
v15 = v18;
}
bool v19 = v15;
if (v19) {
int32_t v20 = pyf_uname(v13);
bool v21 = (v20) == (INT64_C(0));
v19 = v21;
}
bool v22 = v19;
if (v22) {
py_str v23 = pyf_from_c(v13);
bool v24 = py_str_eq(v23, ((py_str){(const uint8_t *)"Darwin", 6}));
v22 = v24;
}
if (v22) {
uint8_t * v25 = pyf_cstr(a0, ((py_str){(const uint8_t *)"DEVELOPER_DIR", 13}));
uint8_t * v26 = pyf_getenv(v25);
bool v27 = (v26) == (((uint8_t *)NULL));
bool v28 = v27;
if (v28) {
uint8_t * v29 = pyf_cstr(a0, ((py_str){(const uint8_t *)"/Library/Developer/CommandLineTools/usr/bin/clang", 49}));
int32_t v30 = pyf_access(v29, INT64_C(1));
bool v31 = (v30) == (INT64_C(0));
v28 = v31;
}
(v12).f_tools = v28;
pyf_native_arg((&(v12)), ((py_str){(const uint8_t *)"xcrun", 5}));
pyf_native_arg((&(v12)), ((py_str){(const uint8_t *)"--sdk", 5}));
pyf_native_arg((&(v12)), ((py_str){(const uint8_t *)"macosx", 6}));
}
py_str v32 = v3;
for (;;) {
py_str v33 = v3;
uint8_t * v34 = pyf_cstr(a0, v33);
int32_t v35 = pyf_access(v34, INT64_C(1));
bool v36 = (v35) != (INT64_C(0));
bool v37 = v36;
if (v37) {
py_str v38 = v32;
bool v39 = !py_str_eq(v38, ((py_str){NULL, 0}));
v37 = v39;
}
if (!(v37)) break;
int64_t v40 = INT64_C(0);
for (;;) {
int64_t v41 = v40;
py_str v42 = v32;
int64_t v43 = (v42).len;
bool v44 = (v41) < (v43);
bool v45 = v44;
if (v45) {
py_str v46 = v32;
int64_t v47 = py_index(v40, (v46).len, "compiler/native.pylos", 173);
uint8_t v48 = (v46).data[v47];
bool v49 = (v48) != (UINT64_C(32));
v45 = v49;
}
if (!(v45)) break;
int64_t v50 = v40;
int64_t v51 = (int64_t)(((uint64_t)(v50) + (uint64_t)(INT64_C(1))));
v40 = v51;
}
int64_t v52 = v40;
bool v53 = (v52) > (INT64_C(0));
if (v53) {
py_str v54 = v32;
int64_t v55 = v40;
py_bounds(0, v55, (v54).len, "compiler/native.pylos", 177);
py_str v56 = (py_str){0 ? (v54).data + 0 : (v54).data, v55 - 0};
pyf_native_arg((&(v12)), v56);
}
int64_t v57 = v40;
py_str v58 = v32;
int64_t v59 = (v58).len;
bool v60 = (v57) == (v59);
py_str v61;
do {
bool v62 = (v60) == (true);
if (v62) {
v61 = ((py_str){NULL, 0});
break;
}
bool v63 = (v60) == (false);
if (v63) {
py_str v64 = v32;
int64_t v65 = v40;
int64_t v66 = (int64_t)(((uint64_t)(v65) + (uint64_t)(INT64_C(1))));
py_bounds(v66, (v64).len, (v64).len, "compiler/native.pylos", 181);
py_str v67 = (py_str){v66 ? (v64).data + v66 : (v64).data, (v64).len - v66};
v61 = v67;
break;
}
py_fail("compiler/native.pylos", 179, "invalid match value");
} while (0);
v32 = v61;
}
py_str v68 = v32;
bool v69 = !py_str_eq(v68, ((py_str){NULL, 0}));
if (v69) {
py_str v70 = v3;
pyf_native_arg((&(v12)), v70);
}
pyf_native_arg((&(v12)), ((py_str){(const uint8_t *)"-std=c11", 8}));
pyf_native_arg((&(v12)), ((py_str){(const uint8_t *)"-w", 2}));
pyf_native_arg((&(v12)), ((py_str){(const uint8_t *)"-pthread", 8}));
pyf_native_arg((&(v12)), ((py_str){(const uint8_t *)"-fno-strict-aliasing", 20}));
pyf_native_arg((&(v12)), ((py_str){(const uint8_t *)"-ffp-contract=off", 17}));
pyf_native_arg((&(v12)), ((py_str){(const uint8_t *)"-fno-math-errno", 15}));
if (a1) {
pyf_native_arg((&(v12)), ((py_str){(const uint8_t *)"-O3", 3}));
}
else {
pyf_native_arg((&(v12)), ((py_str){(const uint8_t *)"-O0", 3}));
if (a3) {
pyf_native_arg((&(v12)), ((py_str){(const uint8_t *)"-g", 2}));
}
}
if (a2) {
pyf_native_arg((&(v12)), ((py_str){(const uint8_t *)"-fsanitize=address,undefined", 28}));
pyf_native_arg((&(v12)), ((py_str){(const uint8_t *)"-fno-sanitize-recover=all", 25}));
pyf_native_arg((&(v12)), ((py_str){(const uint8_t *)"-fno-omit-frame-pointer", 23}));
}
pyt_1 v71 = v12;
return v71;
}

static bool pyf_native_compile(pyt_10 * a0, pyt_1 a1, py_str a2, py_str a3) {
pyt_1 v1 = a1;
pyf_native_arg((&(v1)), a2);
pyf_native_arg((&(v1)), ((py_str){(const uint8_t *)"-lm", 3}));
pyf_native_arg((&(v1)), ((py_str){(const uint8_t *)"-o", 2}));
pyf_native_arg((&(v1)), a3);
pyt_33 v2 = (v1).f_argv;
int64_t v3 = py_index(INT64_C(0), (v2).len, "compiler/native.pylos", 216);
uint8_t * v4 = (v2).data[v3];
py_str v5 = pyf_from_c(v4);
py_str v6 = pyf_cat3(a0, ((py_str){(const uint8_t *)"could not run \"", 15}), v5, ((py_str){(const uint8_t *)"\". Install a C11 compiler or set CC", 35}));
int64_t v7 = pyf_native_launch((&(v1)), v6);
bool v8 = (v7) == (INT64_C(0));
if (v8) {
return true;
}
bool v9 = (v7) < (INT64_C(0));
if (v9) {
int64_t v10 = (int64_t)(((uint64_t)(0) - (uint64_t)(v7)));
py_str v11 = pyf_number(a0, v10);
py_str v12 = pyf_cat3(a0, ((py_str){(const uint8_t *)"native compilation failed (signal: ", 35}), v11, ((py_str){(const uint8_t *)")\012", 2}));
pyf_stderr(v12);
}
else {
py_str v13 = pyf_number(a0, v7);
py_str v14 = pyf_cat3(a0, ((py_str){(const uint8_t *)"native compilation failed (exit status: ", 40}), v13, ((py_str){(const uint8_t *)")\012", 2}));
pyf_stderr(v14);
}
return false;
}

static void pyf_native_remove(pyt_10 * a0, py_str a1) {
pyt_1 v1 = pyf_native_job(a0, INT64_C(4));
pyf_native_arg((&(v1)), ((py_str){(const uint8_t *)"/bin/sh", 7}));
pyf_native_arg((&(v1)), ((py_str){(const uint8_t *)"-c", 2}));
pyf_native_arg((&(v1)), ((py_str){(const uint8_t *)"rm -rf \"$0\" 2>/dev/null", 23}));
pyf_native_arg((&(v1)), a1);
int64_t v2 = pyf_native_launch((&(v1)), ((py_str){(const uint8_t *)"cannot clean temporary directory", 32}));
}

static void pyf_native_cleanup(pyt_10 * a0, py_str a1, py_str a2, py_str a3) {
uint8_t * v1 = pyf_cstr(a0, a2);
int32_t v2 = pyf_unlink(v1);
uint8_t * v3 = pyf_cstr(a0, a3);
int32_t v4 = pyf_unlink(v3);
uint8_t * v5 = pyf_cstr(a0, a1);
int32_t v6 = pyf_rmdir(v5);
bool v7 = (v6) != (INT64_C(0));
if (v7) {
pyf_native_remove(a0, a1);
}
}

static pyt_1 pyf_native_program(pyt_10 * a0, py_str a1, int64_t a2) {
int64_t v1 = (int64_t)py_argc - 1;
int64_t v2 = (int64_t)(((uint64_t)(v1) - (uint64_t)(a2)));
int64_t v3 = (int64_t)(((uint64_t)(v2) + (uint64_t)(INT64_C(1))));
pyt_1 v4 = pyf_native_job(a0, v3);
pyf_native_arg((&(v4)), a1);
int64_t v5 = (int64_t)py_argc - 1;
for (int64_t v6 = a2; v6 < v5; ++v6) {
py_str v7 = py_arg(v6, "compiler/native.pylos", 252);
pyf_native_arg((&(v4)), v7);
}
pyt_1 v8 = v4;
return v8;
}

static py_str pyf_native_cache(pyt_10 * a0) {
py_str v1 = ((py_str){NULL, 0});
uint8_t * v2 = pyf_cstr(a0, ((py_str){(const uint8_t *)"PYLOS_CACHE", 11}));
uint8_t * v3 = pyf_getenv(v2);
uint8_t * v4 = pyf_cstr(a0, ((py_str){(const uint8_t *)"XDG_CACHE_HOME", 14}));
uint8_t * v5 = pyf_getenv(v4);
uint8_t * v6 = pyf_cstr(a0, ((py_str){(const uint8_t *)"HOME", 4}));
uint8_t * v7 = pyf_getenv(v6);
bool v8 = (v3) != (((uint8_t *)NULL));
if (v8) {
py_str v9 = pyf_from_c(v3);
v1 = v9;
py_str v10 = v1;
bool v11 = py_str_eq(v10, ((py_str){(const uint8_t *)"off", 3}));
if (v11) {
return ((py_str){NULL, 0});
}
}
else {
bool v12 = (v5) != (((uint8_t *)NULL));
bool v13 = v12;
if (v13) {
py_str v14 = pyf_from_c(v5);
bool v15 = !py_str_eq(v14, ((py_str){NULL, 0}));
v13 = v15;
}
if (v13) {
py_str v16 = pyf_from_c(v5);
py_str v17 = pyf_join_path(a0, v16, ((py_str){(const uint8_t *)"pylos", 5}));
v1 = v17;
}
else {
bool v18 = (v7) != (((uint8_t *)NULL));
bool v19 = v18;
if (v19) {
py_str v20 = pyf_from_c(v7);
bool v21 = !py_str_eq(v20, ((py_str){NULL, 0}));
v19 = v21;
}
if (v19) {
py_str v22 = pyf_from_c(v7);
py_str v23 = pyf_join_path(a0, v22, ((py_str){(const uint8_t *)".cache/pylos", 12}));
v1 = v23;
}
}
}
py_str v24 = v1;
bool v25 = py_str_eq(v24, ((py_str){NULL, 0}));
if (v25) {
return ((py_str){NULL, 0});
}
py_str v26 = v1;
py_str v27 = pyf_join_path(a0, v26, ((py_str){(const uint8_t *)"programs", 8}));
v1 = v27;
py_str v28 = v1;
int64_t v29 = (v28).len;
bool v31 = INT64_C(1) <= v29;
for (int64_t v30 = INT64_C(1); v31; v31 = v30 != v29, v30 += v31) {
py_str v32 = v1;
int64_t v33 = (v32).len;
bool v34 = (v30) == (v33);
bool v35 = v34;
if (!v35) {
py_str v36 = v1;
int64_t v37 = py_index(v30, (v36).len, "compiler/native.pylos", 280);
uint8_t v38 = (v36).data[v37];
bool v39 = (v38) == (UINT64_C(47));
v35 = v39;
}
if (v35) {
py_str v40 = v1;
py_bounds(0, v30, (v40).len, "compiler/native.pylos", 281);
py_str v41 = (py_str){0 ? (v40).data + 0 : (v40).data, v30 - 0};
uint8_t * v42 = pyf_cstr(a0, v41);
int32_t v43 = pyf_mkdir(v42, UINT64_C(448));
}
}
py_str v44 = v1;
uint8_t * v45 = pyf_cstr(a0, v44);
int32_t v46 = pyf_chmod(v45, UINT64_C(448));
bool v47 = (v46) != (INT64_C(0));
if (v47) {
return ((py_str){NULL, 0});
}
py_str v48 = v1;
py_str v49 = pyf_canonical(a0, v48);
return v49;
}

static py_str pyf_native_which(pyt_10 * a0, py_str a1) {
uint8_t * v1 = pyf_cstr(a0, ((py_str){(const uint8_t *)"PATH", 4}));
uint8_t * v2 = pyf_getenv(v1);
py_str v3 = pyf_from_c(v2);
for (int64_t v4 = 0; v4 < (a1).len; ++v4) {
uint8_t v5 = (a1).data[v4];
bool v6 = (v5) == (UINT64_C(47));
if (v6) {
py_str v7 = pyf_canonical(a0, a1);
return v7;
}
}
int64_t v8 = INT64_C(0);
int64_t v9 = (v3).len;
bool v11 = INT64_C(0) <= v9;
for (int64_t v10 = INT64_C(0); v11; v11 = v10 != v9, v10 += v11) {
int64_t v12 = (v3).len;
bool v13 = (v10) == (v12);
bool v14 = v13;
if (!v14) {
int64_t v15 = py_index(v10, (v3).len, "compiler/native.pylos", 301);
uint8_t v16 = (v3).data[v15];
bool v17 = (v16) == (UINT64_C(58));
v14 = v17;
}
if (v14) {
int64_t v18 = v8;
py_bounds(v18, v10, (v3).len, "compiler/native.pylos", 302);
py_str v19 = (py_str){v18 ? (v3).data + v18 : (v3).data, v10 - v18};
py_str v20 = pyf_join_path(a0, v19, a1);
uint8_t * v21 = pyf_cstr(a0, v20);
int32_t v22 = pyf_access(v21, INT64_C(1));
bool v23 = (v22) == (INT64_C(0));
if (v23) {
py_str v24 = pyf_canonical(a0, v20);
return v24;
}
int64_t v25 = (int64_t)(((uint64_t)(v10) + (uint64_t)(INT64_C(1))));
v8 = v25;
}
}
return ((py_str){NULL, 0});
}

static py_str pyf_native_key(pyt_10 * a0, pyt_1 * a1, py_str a2) {
pyt_12 v1 = pyf_buffer(a0);
int64_t v2 = (a2).len;
int64_t v3 = (int64_t)(((uint64_t)(v2) + (uint64_t)(INT64_C(1024))));
pyf_reserve((&(v1)), v3);
uint8_t * v4 = pyf_take(a0, INT64_C(4096));
int32_t v5 = pyf_uname(v4);
bool v6 = (v5) == (INT64_C(0));
if (v6) {
int64_t v7 = INT64_C(65);
py_str v8 = pyf_from_c(v4);
bool v9 = py_str_eq(v8, ((py_str){(const uint8_t *)"Darwin", 6}));
if (v9) {
v7 = INT64_C(256);
}
py_str v10 = pyf_from_c(v4);
pyf_put((&(v1)), v10);
pyf_push_byte((&(v1)), UINT64_C(32));
int64_t v11 = (int64_t)(((uint64_t)(INT64_C(4)) * (uint64_t)(v7)));
py_nonnull(v4, "compiler/native.pylos", 325);
py_str v12 = pyf_from_c((&((v4)[v11])));
pyf_put((&(v1)), v12);
pyf_push_byte((&(v1)), UINT64_C(0));
}
py_nonnull(a1, "compiler/native.pylos", 328);
pyt_33 v13 = ((*a1)).f_argv;
int64_t v14 = py_index(INT64_C(0), (v13).len, "compiler/native.pylos", 328);
uint8_t * v15 = (v13).data[v14];
py_str v16 = pyf_from_c(v15);
py_str v17 = pyf_native_which(a0, v16);
pyf_put((&(v1)), v17);
pyf_push_byte((&(v1)), UINT64_C(0));
py_nonnull(a1, "compiler/native.pylos", 330);
int64_t v18 = ((*a1)).f_count;
for (int64_t v19 = INT64_C(0); v19 < v18; ++v19) {
py_nonnull(a1, "compiler/native.pylos", 331);
pyt_33 v20 = ((*a1)).f_argv;
int64_t v21 = py_index(v19, (v20).len, "compiler/native.pylos", 331);
uint8_t * v22 = (v20).data[v21];
py_str v23 = pyf_from_c(v22);
pyf_put((&(v1)), v23);
pyf_push_byte((&(v1)), UINT64_C(0));
}
for (int64_t v24 = 0; v24 < 9; ++v24) {
py_str v25 = (pyc_native_settings).data[v24];
uint8_t * v26 = pyf_cstr(a0, v25);
uint8_t * v27 = pyf_getenv(v26);
bool v28 = (v27) != (((uint8_t *)NULL));
if (v28) {
pyf_put((&(v1)), v25);
pyf_push_byte((&(v1)), UINT64_C(61));
py_str v29 = pyf_from_c(v27);
pyf_put((&(v1)), v29);
}
pyf_push_byte((&(v1)), UINT64_C(0));
}
pyf_put((&(v1)), a2);
py_str v30 = pyf_content((&(v1)));
return v30;
}

static py_str pyf_native_hash(pyt_10 * a0, py_str a1) {
uint64_t v1 = UINT64_C(14695981039346656037);
for (int64_t v2 = 0; v2 < (a1).len; ++v2) {
uint8_t v3 = (a1).data[v2];
uint64_t v4 = v1;
uint64_t v5 = ((uint64_t)(v3));
uint64_t v6 = (uint64_t)(((uint64_t)(v4) ^ (uint64_t)(v5)));
uint64_t v7 = (uint64_t)(((uint64_t)(v6) * (uint64_t)(UINT64_C(1099511628211))));
v1 = v7;
}
py_str v8 = ((py_str){(const uint8_t *)"0123456789abcdef", 16});
pyt_12 v9 = pyf_buffer(a0);
if ((-INT64_C(4)) == 0) py_fail("compiler/native.pylos", 354, "zero range step");
bool v11 = (-INT64_C(4)) > 0;
bool v12 = v11 ? INT64_C(60) <= INT64_C(0) : INT64_C(0) <= INT64_C(60);
uint64_t v13 = v11 ? (uint64_t)(-INT64_C(4)) : 0 - (uint64_t)(-INT64_C(4));
uint64_t v14 = v11 ? (uint64_t)INT64_C(0) - (uint64_t)INT64_C(60) : (uint64_t)INT64_C(60) - (uint64_t)INT64_C(0);
for (int64_t v10 = INT64_C(60); v12; v12 = v13 <= v14, v14 -= v13, v10 = (int64_t)((uint64_t)v10 + (uint64_t)(-INT64_C(4)))) {
uint64_t v15 = v1;
uint64_t v16 = ((uint64_t)(v10));
uint64_t v17 = v16;
if ((uint64_t)v17 >= 64) py_fail("compiler/native.pylos", 355, "shift count out of range");
uint64_t v18 = (uint64_t)(((uint64_t)(v15) >> v17));
uint64_t v19 = (uint64_t)(((uint64_t)(v18) & (uint64_t)(UINT64_C(15))));
int64_t v20 = ((int64_t)(v19));
int64_t v21 = py_index(v20, (v8).len, "compiler/native.pylos", 355);
uint8_t v22 = (v8).data[v21];
pyf_push_byte((&(v9)), v22);
}
py_str v23 = pyf_content((&(v9)));
return v23;
}

static py_str pyf_native_record(pyt_10 * a0, py_str a1, py_str a2) {
py_str v1 = pyf_join_path(a0, a1, ((py_str){(const uint8_t *)"program", 7}));
uint8_t * v2 = pyf_cstr(a0, v1);
int32_t v3 = pyf_access(v2, INT64_C(1));
bool v4 = (v3) != (INT64_C(0));
if (v4) {
return ((py_str){NULL, 0});
}
uint8_t * v5 = pyf_cstr(a0, ((py_str){(const uint8_t *)"rb", 2}));
uint8_t * v6 = pyf_fopen(v2, v5);
bool v7 = (v6) == (((uint8_t *)NULL));
if (v7) {
return ((py_str){NULL, 0});
}
int64_t v8 = (-INT64_C(1));
int32_t v9 = pyf_fseek(v6, INT64_C(0), INT64_C(2));
bool v10 = (v9) == (INT64_C(0));
if (v10) {
int64_t v11 = pyf_ftell(v6);
v8 = v11;
}
int32_t v12 = pyf_fclose(v6);
int64_t v13 = v8;
bool v14 = (v13) <= (INT64_C(0));
if (v14) {
return ((py_str){NULL, 0});
}
int64_t v15 = v8;
py_str v16 = pyf_number(a0, v15);
py_str v17 = pyf_cat3(a0, v16, ((py_str){(const uint8_t *)"\012", 1}), a2);
return v17;
}

static bool pyf_native_cached(pyt_10 * a0, py_str a1, py_str a2) {
py_str v1 = pyf_native_record(a0, a1, a2);
bool v2 = py_str_eq(v1, ((py_str){NULL, 0}));
if (v2) {
return false;
}
py_str v3 = pyf_join_path(a0, a1, ((py_str){(const uint8_t *)"key", 3}));
uint8_t * v4 = pyf_cstr(a0, v3);
uint8_t * v5 = pyf_cstr(a0, ((py_str){(const uint8_t *)"rb", 2}));
uint8_t * v6 = pyf_fopen(v4, v5);
bool v7 = (v6) == (((uint8_t *)NULL));
if (v7) {
return false;
}
int64_t v8 = (v1).len;
int64_t v9 = (int64_t)(((uint64_t)(v8) + (uint64_t)(INT64_C(1))));
uint8_t * v10 = pyf_take(a0, v9);
if (v9 < 0 || (v9 && !(v10))) py_fail("compiler/native.pylos", 393, "invalid view");
pyt_36 v11 = (pyt_36){v10, v9};
uint8_t * v12 = (v11).data;
uint64_t v13 = ((uint64_t)(v9));
uint64_t v14 = pyf_fread(v12, UINT64_C(1), v13, v6);
int64_t v15 = ((int64_t)(v14));
int32_t v16 = pyf_fclose(v6);
py_bounds(0, v15, (v11).len, "compiler/native.pylos", 396);
pyt_36 v17 = (pyt_36){0 ? (v11).data + 0 : (v11).data, v15 - 0};
py_str v18 = (py_str){(v17).data, (v17).len};
bool v19 = py_str_eq(v18, v1);
return v19;
}

static void pyf_native_prune(pyt_10 * a0, py_str a1) {
pyt_1 v1 = pyf_native_job(a0, INT64_C(4));
pyf_native_arg((&(v1)), ((py_str){(const uint8_t *)"/bin/sh", 7}));
pyf_native_arg((&(v1)), ((py_str){(const uint8_t *)"-c", 2}));
pyf_native_arg((&(v1)), ((py_str){(const uint8_t *)"{ find \"$0\" -mindepth 1 -maxdepth 1 -type d -name 'run-[0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f]' -mtime +7 -exec test -f {}/key ';' -exec rm -rf {} +; find \"$0\" -mindepth 1 -maxdepth 1 -type d -name '.pylos-\077\077\077\077\077\077' -mtime +7 -exec rm -rf {} +; } 2>/dev/null", 345}));
pyf_native_arg((&(v1)), a1);
int64_t v2 = pyf_native_launch((&(v1)), ((py_str){(const uint8_t *)"cannot prune the cache", 22}));
}

static void pyf_native_publish(pyt_10 * a0, py_str a1, py_str a2, py_str a3, py_str a4, bool a5) {
uint8_t * v1 = pyf_cstr(a0, a1);
int32_t v2 = pyf_open(v1, INT64_C(0));
bool v3 = (v2) < (INT64_C(0));
if (v3) {
return;
}
int32_t v5 = pyf_flock(v2, INT64_C(2));
bool v6 = (v5) != (INT64_C(0));
if (v6) {
{
int32_t v4 = pyf_close(v2);
}
return;
}
pyf_native_prune(a0, a1);
bool v7 = pyf_native_cached(a0, a3, a4);
bool v8 = v7;
if (v8) {
bool v9 = ((bool)!(a5));
v8 = v9;
}
if (v8) {
{
int32_t v4 = pyf_close(v2);
}
return;
}
uint8_t * v10 = pyf_cstr(a0, a2);
uint8_t * v11 = pyf_cstr(a0, a3);
int32_t v12 = pyf_rename(v10, v11);
bool v13 = (v12) != (INT64_C(0));
if (v13) {
pyf_native_remove(a0, a3);
uint8_t * v14 = pyf_cstr(a0, a2);
uint8_t * v15 = pyf_cstr(a0, a3);
int32_t v16 = pyf_rename(v14, v15);
}
{
int32_t v4 = pyf_close(v2);
}
}

static int64_t pyf_native_script(pyt_10 * a0, py_str a1, bool a2, int64_t a3) {
py_str v1 = pyf_native_cache(a0);
bool v2 = py_str_eq(v1, ((py_str){NULL, 0}));
if (v2) {
return (-INT64_C(1));
}
pyt_1 v3 = pyf_native_compiler(a0, a2, false, false);
py_str v4 = pyf_native_key(a0, (&(v3)), a1);
py_str v5 = pyf_native_hash(a0, v4);
py_str v6 = pyf_cat(a0, ((py_str){(const uint8_t *)"run-", 4}), v5);
py_str v7 = pyf_join_path(a0, v1, v6);
py_str v8 = pyf_join_path(a0, v7, ((py_str){(const uint8_t *)"program", 7}));
pyt_1 v9 = pyf_native_program(a0, v8, a3);
bool v10 = pyf_native_cached(a0, v7, v4);
if (v10) {
uint8_t * v11 = pyf_cstr(a0, v7);
int32_t v12 = pyf_utimes(v11, ((uint8_t *)NULL));
pyt_33 v13 = (v9).f_argv;
int64_t v14 = py_index(INT64_C(0), (v13).len, "compiler/native.pylos", 450);
uint8_t * v15 = (v13).data[v14];
pyt_33 v16 = (v9).f_argv;
uint8_t * * v17 = (v16).data;
int32_t v18 = pyf_execv(v15, v17);
}
py_str v19 = pyf_join_path(a0, v1, ((py_str){(const uint8_t *)".pylos-XXXXXX", 13}));
uint8_t * v20 = pyf_cstr(a0, v19);
uint8_t * v21 = pyf_mkdtemp(v20);
bool v22 = (v21) == (((uint8_t *)NULL));
if (v22) {
return (-INT64_C(1));
}
py_str v23 = pyf_from_c(v21);
py_str v24 = pyf_join_path(a0, v23, ((py_str){(const uint8_t *)"program.c", 9}));
py_str v25 = pyf_join_path(a0, v23, ((py_str){(const uint8_t *)"program", 7}));
bool v26 = pyf_native_write(a0, v24, a1);
bool v27 = ((bool)!(v26));
if (v27) {
pyf_native_cleanup(a0, v23, v24, v25);
return (-INT64_C(1));
}
pyt_1 v28 = v3;
bool v29 = pyf_native_compile(a0, v28, v24, v25);
bool v30 = ((bool)!(v29));
if (v30) {
pyf_native_cleanup(a0, v23, v24, v25);
return INT64_C(1);
}
uint8_t * v31 = pyf_cstr(a0, v24);
int32_t v32 = pyf_unlink(v31);
py_str v33 = pyf_join_path(a0, v23, ((py_str){(const uint8_t *)"key", 3}));
py_str v34 = pyf_native_record(a0, v23, v4);
bool v35 = pyf_native_write(a0, v33, v34);
if (v35) {
pyf_native_publish(a0, v1, v23, v7, v4, v10);
}
int32_t v36 = pyf_access(v21, INT64_C(0));
bool v37 = (v36) == (INT64_C(0));
if (v37) {
pyf_native_remove(a0, v23);
}
bool v38 = pyf_native_cached(a0, v7, v4);
if (v38) {
pyt_33 v39 = (v9).f_argv;
int64_t v40 = py_index(INT64_C(0), (v39).len, "compiler/native.pylos", 475);
uint8_t * v41 = (v39).data[v40];
pyt_33 v42 = (v9).f_argv;
uint8_t * * v43 = (v42).data;
int32_t v44 = pyf_execv(v41, v43);
}
return (-INT64_C(1));
}

static int64_t pyf_native_stage(pyt_10 * a0, pyt_8 * a1, py_str a2, bool a3, bool a4, bool a5, bool a6, py_str a7, int64_t a8) {
bool v1 = ((bool)!(a6));
bool v2 = v1;
if (v2) {
bool v3 = ((bool)!(a5));
v2 = v3;
}
if (v2) {
int64_t v4 = pyf_native_script(a0, a2, a4, a8);
bool v5 = (v4) >= (INT64_C(0));
if (v5) {
return v4;
}
}
py_str v6 = ((py_str){(const uint8_t *)"/tmp", 4});
py_str v7 = a7;
if (a6) {
py_str v8 = pyf_parent_dir(a7);
v6 = v8;
py_str v9 = v6;
bool v10 = pyf_native_mkdir(a0, v9);
bool v11 = ((bool)!(v10));
if (v11) {
return INT64_C(1);
}
py_str v12 = pyf_canonical(a0, a7);
bool v13 = !py_str_eq(v12, ((py_str){NULL, 0}));
if (v13) {
bool v14 = pyf_native_test(a0, ((py_str){(const uint8_t *)"[ -f \"$0\" ] || [ -d \"$0\" ]", 26}), v12);
bool v15 = ((bool)!(v14));
if (v15) {
py_str v16 = pyf_cat3(a0, ((py_str){(const uint8_t *)"refusing to replace '", 21}), a7, ((py_str){(const uint8_t *)"', which is not a regular file\012", 31}));
pyf_stderr(v16);
return INT64_C(1);
}
v7 = v12;
py_str v17 = pyf_parent_dir(v12);
v6 = v17;
}
pyt_8 * v18 = a1;
for (;;) {
pyt_8 * v19 = v18;
bool v20 = (v19) != (((pyt_8 *)NULL));
if (!(v20)) break;
bool v21 = !py_str_eq(v12, ((py_str){NULL, 0}));
bool v22 = v21;
if (v22) {
pyt_8 * v23 = v18;
py_nonnull(v23, "compiler/native.pylos", 509);
bool v24 = py_str_eq(v12, ((*v23)).f_id);
v22 = v24;
}
if (v22) {
py_str v25 = pyf_cat3(a0, ((py_str){(const uint8_t *)"refusing to overwrite source '", 30}), a7, ((py_str){(const uint8_t *)"'\012", 2}));
pyf_stderr(v25);
return INT64_C(1);
}
pyt_8 * v26 = v18;
py_nonnull(v26, "compiler/native.pylos", 513);
v18 = ((*v26)).f_next;
}
}
else {
uint8_t * v27 = pyf_cstr(a0, ((py_str){(const uint8_t *)"TMPDIR", 6}));
uint8_t * v28 = pyf_getenv(v27);
bool v29 = (v28) != (((uint8_t *)NULL));
if (v29) {
py_str v30 = pyf_from_c(v28);
v6 = v30;
}
}
py_str v31 = v6;
py_str v32 = pyf_canonical(a0, v31);
bool v33 = py_str_eq(v32, ((py_str){NULL, 0}));
if (v33) {
py_str v34 = v6;
py_str v35 = pyf_cat3(a0, ((py_str){(const uint8_t *)"cannot stage output in '", 24}), v34, ((py_str){(const uint8_t *)"'\012", 2}));
pyf_stderr(v35);
return INT64_C(1);
}
py_str v36 = pyf_join_path(a0, v32, ((py_str){(const uint8_t *)".pylos-XXXXXX", 13}));
uint8_t * v37 = pyf_cstr(a0, v36);
uint8_t * v38 = pyf_mkdtemp(v37);
bool v39 = (v38) == (((uint8_t *)NULL));
if (v39) {
py_str v40 = pyf_cat3(a0, ((py_str){(const uint8_t *)"cannot stage output in '", 24}), v32, ((py_str){(const uint8_t *)"'", 1}));
uint8_t * v41 = pyf_cstr(a0, v40);
pyf_perror(v41);
return INT64_C(1);
}
py_str v42 = pyf_from_c(v38);
py_str v43 = pyf_join_path(a0, v42, ((py_str){(const uint8_t *)"program.c", 9}));
py_str v44 = pyf_join_path(a0, v42, ((py_str){(const uint8_t *)"program", 7}));
bool v45 = pyf_native_write(a0, v43, a2);
bool v46 = ((bool)!(v45));
if (v46) {
{
pyf_native_cleanup(a0, v42, v43, v44);
}
return INT64_C(1);
}
bool v47 = ((bool)!(a3));
bool v48 = v47;
if (v48) {
pyt_1 v49 = pyf_native_compiler(a0, a4, a5, true);
bool v50 = pyf_native_compile(a0, v49, v43, v44);
bool v51 = ((bool)!(v50));
v48 = v51;
}
if (v48) {
{
pyf_native_cleanup(a0, v42, v43, v44);
}
return INT64_C(1);
}
if (a6) {
py_str v52 = v44;
if (a3) {
v52 = v43;
}
py_str v53 = pyf_cat3(a0, ((py_str){(const uint8_t *)"cannot write '", 14}), a7, ((py_str){(const uint8_t *)"'", 1}));
uint8_t * v54 = pyf_cstr(a0, v53);
py_str v55 = v52;
uint8_t * v56 = pyf_cstr(a0, v55);
py_str v57 = v7;
uint8_t * v58 = pyf_cstr(a0, v57);
int32_t v59 = pyf_rename(v56, v58);
bool v60 = (v59) != (INT64_C(0));
if (v60) {
pyf_perror(v54);
{
pyf_native_cleanup(a0, v42, v43, v44);
}
return INT64_C(1);
}
{
pyf_native_cleanup(a0, v42, v43, v44);
}
return INT64_C(0);
}
pyt_1 v61 = pyf_native_program(a0, v44, a8);
int64_t v62 = pyf_native_launch((&(v61)), ((py_str){(const uint8_t *)"cannot run program", 18}));
bool v63 = (v62) < (INT64_C(0));
if (v63) {
int64_t v64 = (int64_t)(((uint64_t)(INT64_C(128)) - (uint64_t)(v62)));
{
pyf_native_cleanup(a0, v42, v43, v44);
}
return v64;
}
{
pyf_native_cleanup(a0, v42, v43, v44);
}
return v62;
}

static bool pyf_module_present(pyt_8 * a0, int64_t a1, py_str a2) {
py_nonnull(a0, "compiler/load.pylos", 20);
pyt_10 * v1 = ((*a0)).f_mem;
uint8_t * v2 = pyf_cstr(v1, a2);
int32_t v3 = pyf_access(v2, INT64_C(0));
bool v4 = (v3) == (INT64_C(0));
if (v4) {
return true;
}
uint8_t v5 = UINT64_C(0);
int64_t v6 = pyf_readlink(v2, (&(v5)), UINT64_C(1));
bool v7 = (v6) >= (INT64_C(0));
if (v7) {
py_nonnull(a0, "compiler/load.pylos", 26);
pyt_10 * v8 = ((*a0)).f_mem;
py_str v9 = pyf_cat3(v8, ((py_str){(const uint8_t *)"cannot import '", 15}), a2, ((py_str){(const uint8_t *)"': unresolved symbolic link", 27}));
pyf_fail(a0, a1, v9);
}
return false;
}

static py_str pyf_canonical(pyt_10 * a0, py_str a1) {
uint8_t * v1 = pyf_cstr(a0, a1);
uint8_t * v2 = pyf_realpath(v1, ((uint8_t *)NULL));
bool v3 = (v2) == (((uint8_t *)NULL));
if (v3) {
return ((py_str){NULL, 0});
}
py_str v4 = pyf_from_c(v2);
py_str v5 = pyf_cat(a0, v4, ((py_str){NULL, 0}));
free(v2);
return v5;
}

static py_str pyf_parent_dir(py_str a0) {
int64_t v1 = (a0).len;
for (;;) {
int64_t v2 = v1;
bool v3 = (v2) > (INT64_C(0));
if (!(v3)) break;
int64_t v4 = v1;
int64_t v5 = (int64_t)(((uint64_t)(v4) - (uint64_t)(INT64_C(1))));
v1 = v5;
int64_t v6 = py_index(v1, (a0).len, "compiler/load.pylos", 45);
uint8_t v7 = (a0).data[v6];
bool v8 = (v7) == (UINT64_C(47));
if (v8) {
int64_t v9 = v1;
bool v10 = (v9) == (INT64_C(0));
if (v10) {
return ((py_str){(const uint8_t *)"/", 1});
}
int64_t v11 = v1;
py_bounds(0, v11, (a0).len, "compiler/load.pylos", 49);
py_str v12 = (py_str){0 ? (a0).data + 0 : (a0).data, v11 - 0};
return v12;
}
}
return ((py_str){(const uint8_t *)".", 1});
}

static py_str pyf_join_path(pyt_10 * a0, py_str a1, py_str a2) {
int64_t v1 = (a1).len;
bool v2 = (v1) == (INT64_C(0));
bool v3 = v2;
if (!v3) {
int64_t v4 = (a2).len;
bool v5 = (v4) != (INT64_C(0));
bool v6 = v5;
if (v6) {
int64_t v7 = py_index(INT64_C(0), (a2).len, "compiler/load.pylos", 56);
uint8_t v8 = (a2).data[v7];
bool v9 = (v8) == (UINT64_C(47));
v6 = v9;
}
v3 = v6;
}
if (v3) {
return a2;
}
int64_t v10 = (a1).len;
int64_t v11 = (int64_t)(((uint64_t)(v10) - (uint64_t)(INT64_C(1))));
int64_t v12 = py_index(v11, (a1).len, "compiler/load.pylos", 59);
uint8_t v13 = (a1).data[v12];
bool v14 = (v13) == (UINT64_C(47));
if (v14) {
py_str v15 = pyf_cat(a0, a1, a2);
return v15;
}
py_str v16 = pyf_cat3(a0, a1, ((py_str){(const uint8_t *)"/", 1}), a2);
return v16;
}

static py_str pyf_load_reason(pyt_10 * a0, py_str a1) {
uint8_t * v1 = pyf_cstr(a0, a1);
int32_t v2 = pyf_access(v1, INT64_C(0));
bool v3 = (v2) != (INT64_C(0));
if (v3) {
return ((py_str){(const uint8_t *)"No such file or directory (os error 2)", 38});
}
int32_t v4 = pyf_access(v1, INT64_C(4));
bool v5 = (v4) != (INT64_C(0));
if (v5) {
return ((py_str){(const uint8_t *)"Permission denied (os error 13)", 31});
}
uint8_t * v6 = pyf_opendir(v1);
bool v7 = (v6) != (((uint8_t *)NULL));
if (v7) {
int32_t v8 = pyf_closedir(v6);
return ((py_str){(const uint8_t *)"Is a directory (os error 21)", 28});
}
return ((py_str){(const uint8_t *)"could not read source file", 26});
}

static void pyf_load_error(pyt_10 * a0, py_str a1, bool a2, pyt_8 * a3, int64_t a4, py_str a5) {
bool v1 = (a3) != (((pyt_8 *)NULL));
if (v1) {
py_str v2 = pyf_cat3(a0, ((py_str){(const uint8_t *)"cannot read '", 13}), a1, ((py_str){(const uint8_t *)"': ", 3}));
py_str v3 = pyf_cat(a0, v2, a5);
pyf_fail(a3, a4, v3);
}
bool v4 = py_str_eq(a1, ((py_str){(const uint8_t *)"-", 1}));
if (v4) {
pyf_fatal(a2, a5);
}
py_str v5 = pyf_cat3(a0, a1, ((py_str){(const uint8_t *)": ", 2}), a5);
pyf_fatal(a2, v5);
}

static py_str pyf_load_read(pyt_10 * a0, py_str a1, py_str a2, bool a3, pyt_8 * a4, int64_t a5) {
pyt_12 v1 = pyf_buffer(a0);
bool v2 = (a4) == (((pyt_8 *)NULL));
bool v3 = v2;
if (v3) {
bool v4 = py_str_eq(a1, ((py_str){(const uint8_t *)"-", 1}));
v3 = v4;
}
if (v3) {
for (;;) {
if (!(true)) break;
pyf_reserve((&(v1)), INT64_C(1));
pyt_36 v5 = (v1).f_bytes;
int64_t v6 = (v5).len;
int64_t v7 = (int64_t)(((uint64_t)(v6) - (uint64_t)((v1).f_size)));
pyt_36 v8 = (v1).f_bytes;
int64_t v9 = (v1).f_size;
py_bounds(v9, (v8).len, (v8).len, "compiler/load.pylos", 100);
pyt_36 v10 = (pyt_36){v9 ? (v8).data + v9 : (v8).data, (v8).len - v9};
uint8_t * v11 = (v10).data;
uint64_t v12 = ((uint64_t)(v7));
int64_t v13 = pyf_read(INT64_C(0), v11, v12);
bool v14 = (v13) < (INT64_C(0));
if (v14) {
pyf_fatal(a3, ((py_str){(const uint8_t *)"could not read standard input", 29}));
}
bool v15 = (v13) == (INT64_C(0));
if (v15) {
break;
}
int64_t v16 = (v1).f_size;
int64_t v17 = (int64_t)(((uint64_t)(v16) + (uint64_t)(v13)));
(v1).f_size = v17;
}
py_str v18 = pyf_content((&(v1)));
return v18;
}
uint8_t * v19 = pyf_cstr(a0, a2);
uint8_t * v20 = pyf_cstr(a0, ((py_str){(const uint8_t *)"rb", 2}));
uint8_t * v21 = pyf_fopen(v19, v20);
bool v22 = (v21) == (((uint8_t *)NULL));
if (v22) {
py_str v23 = pyf_load_reason(a0, a2);
pyf_load_error(a0, a1, a3, a4, a5, v23);
}
pyf_reserve((&(v1)), INT64_C(4096));
for (;;) {
if (!(true)) break;
pyf_reserve((&(v1)), INT64_C(1));
pyt_36 v24 = (v1).f_bytes;
int64_t v25 = (v24).len;
int64_t v26 = (int64_t)(((uint64_t)(v25) - (uint64_t)((v1).f_size)));
pyt_36 v27 = (v1).f_bytes;
int64_t v28 = (v1).f_size;
py_bounds(v28, (v27).len, (v27).len, "compiler/load.pylos", 119);
pyt_36 v29 = (pyt_36){v28 ? (v27).data + v28 : (v27).data, (v27).len - v28};
uint8_t * v30 = (v29).data;
uint64_t v31 = ((uint64_t)(v26));
uint64_t v32 = pyf_fread(v30, UINT64_C(1), v31, v21);
int64_t v33 = ((int64_t)(v32));
int64_t v34 = (v1).f_size;
int64_t v35 = (int64_t)(((uint64_t)(v34) + (uint64_t)(v33)));
(v1).f_size = v35;
bool v36 = (v33) < (v26);
if (v36) {
break;
}
}
int32_t v37 = pyf_ferror(v21);
bool v38 = (v37) != (INT64_C(0));
int32_t v39 = pyf_fclose(v21);
bool v40 = (v39) != (INT64_C(0));
bool v41 = v40;
if (!v41) {
v41 = v38;
}
if (v41) {
py_str v42 = pyf_load_reason(a0, a2);
pyf_load_error(a0, a1, a3, a4, a5, v42);
}
py_str v43 = pyf_content((&(v1)));
bool v44 = (a4) != (((pyt_8 *)NULL));
bool v45 = v44;
if (v45) {
bool v46 = pyf_valid_utf8(v43);
bool v47 = ((bool)!(v46));
v45 = v47;
}
if (v45) {
pyf_load_error(a0, a1, a3, a4, a5, ((py_str){(const uint8_t *)"stream did not contain valid UTF-8", 34}));
}
return v43;
}

static py_str pyf_read_source(pyt_10 * a0, py_str a1, bool a2) {
py_str v1 = pyf_load_read(a0, a1, a1, a2, ((pyt_8 *)NULL), INT64_C(0));
return v1;
}

static bool pyf_load_extension(py_str a0) {
int64_t v1 = INT64_C(0);
bool v2 = false;
int64_t v3 = (a0).len;
for (int64_t v4 = INT64_C(0); v4 < v3; ++v4) {
int64_t v5 = py_index(v4, (a0).len, "compiler/load.pylos", 142);
uint8_t v6 = (a0).data[v5];
bool v7 = (v6) == (UINT64_C(47));
if (v7) {
int64_t v8 = (int64_t)(((uint64_t)(v4) + (uint64_t)(INT64_C(1))));
v1 = v8;
v2 = false;
}
else {
int64_t v9 = py_index(v4, (a0).len, "compiler/load.pylos", 145);
uint8_t v10 = (a0).data[v9];
bool v11 = (v10) == (UINT64_C(46));
bool v12 = v11;
if (v12) {
bool v13 = (v4) > (v1);
v12 = v13;
}
if (v12) {
v2 = true;
}
}
}
bool v14 = v2;
return v14;
}

static py_str pyf_load_path(pyt_8 * a0, pyt_7 * a1) {
py_nonnull(a0, "compiler/load.pylos", 153);
pyt_10 * v1 = ((*a0)).f_mem;
py_nonnull(a1, "compiler/load.pylos", 154);
py_str v2 = ((*a1)).f_name;
for (;;) {
py_str v3 = v2;
int64_t v4 = (v3).len;
bool v5 = (v4) > (INT64_C(2));
bool v6 = v5;
if (v6) {
py_str v7 = v2;
py_str v8 = v2;
int64_t v9 = (v8).len;
int64_t v10 = (int64_t)(((uint64_t)(v9) - (uint64_t)(INT64_C(2))));
py_bounds(v10, (v7).len, (v7).len, "compiler/load.pylos", 155);
py_str v11 = (py_str){v10 ? (v7).data + v10 : (v7).data, (v7).len - v10};
bool v12 = py_str_eq(v11, ((py_str){(const uint8_t *)"/.", 2}));
v6 = v12;
}
if (!(v6)) break;
py_str v13 = v2;
py_str v14 = v2;
int64_t v15 = (v14).len;
int64_t v16 = (int64_t)(((uint64_t)(v15) - (uint64_t)(INT64_C(2))));
py_bounds(0, v16, (v13).len, "compiler/load.pylos", 156);
py_str v17 = (py_str){0 ? (v13).data + 0 : (v13).data, v16 - 0};
v2 = v17;
}
py_str v18 = v2;
int64_t v19 = (v18).len;
bool v20 = (v19) == (INT64_C(0));
bool v21 = v20;
if (!v21) {
py_str v22 = v2;
py_str v23 = v2;
int64_t v24 = (v23).len;
int64_t v25 = (int64_t)(((uint64_t)(v24) - (uint64_t)(INT64_C(1))));
int64_t v26 = py_index(v25, (v22).len, "compiler/load.pylos", 158);
uint8_t v27 = (v22).data[v26];
bool v28 = (v27) == (UINT64_C(47));
v21 = v28;
}
bool v29 = v21;
if (!v29) {
py_str v30 = v2;
bool v31 = py_str_eq(v30, ((py_str){(const uint8_t *)".", 1}));
v29 = v31;
}
bool v32 = v29;
if (!v32) {
py_str v33 = v2;
bool v34 = py_str_eq(v33, ((py_str){(const uint8_t *)"..", 2}));
v32 = v34;
}
if (v32) {
py_nonnull(a1, "compiler/load.pylos", 159);
int64_t v35 = ((*a1)).f_at;
pyf_fail(a0, v35, ((py_str){(const uint8_t *)"expected a module name or file path", 35}));
}
py_nonnull(a0, "compiler/load.pylos", 161);
py_str v36 = ((*a0)).f_path;
py_str v37 = pyf_parent_dir(v36);
py_str v38 = v37;
bool v39 = py_str_eq(v38, ((py_str){(const uint8_t *)".", 1}));
bool v40 = v39;
if (v40) {
py_nonnull(a0, "compiler/load.pylos", 162);
py_str v41 = ((*a0)).f_path;
int64_t v42 = (v41).len;
bool v43 = (v42) < (INT64_C(2));
bool v44 = v43;
if (!v44) {
py_nonnull(a0, "compiler/load.pylos", 162);
py_str v45 = ((*a0)).f_path;
py_bounds(0, INT64_C(2), (v45).len, "compiler/load.pylos", 162);
py_str v46 = (py_str){0 ? (v45).data + 0 : (v45).data, INT64_C(2) - 0};
bool v47 = !py_str_eq(v46, ((py_str){(const uint8_t *)"./", 2}));
v44 = v47;
}
v40 = v44;
}
if (v40) {
v37 = ((py_str){NULL, 0});
}
py_str v48 = v37;
py_str v49 = v2;
py_str v50 = pyf_join_path(v1, v48, v49);
bool v51 = pyf_load_extension(v50);
py_str v52 = v2;
for (int64_t v53 = 0; v53 < (v52).len; ++v53) {
uint8_t v54 = (v52).data[v53];
bool v55 = (v54) == (UINT64_C(0));
if (v55) {
py_str v56 = v50;
bool v57 = ((bool)!(v51));
if (v57) {
py_str v58 = pyf_cat(v1, v50, ((py_str){(const uint8_t *)".pylos", 6}));
v56 = v58;
}
py_nonnull(a1, "compiler/load.pylos", 173);
int64_t v59 = ((*a1)).f_at;
py_str v60 = v56;
py_str v61 = pyf_cat3(v1, ((py_str){(const uint8_t *)"cannot import '", 15}), v60, ((py_str){(const uint8_t *)"': file name contained an unexpected NUL byte", 45}));
pyf_fail(a0, v59, v61);
}
}
if (v51) {
return v50;
}
py_str v62 = ((py_str){NULL, 0});
pyt_45 v63;
v63.data[0] = ((py_str){(const uint8_t *)".pylos", 6});
v63.data[1] = ((py_str){(const uint8_t *)".pls", 4});
v63.data[2] = ((py_str){(const uint8_t *)".pyl", 4});
for (int64_t v64 = 0; v64 < 3; ++v64) {
py_str v65 = (v63).data[v64];
py_str v66 = pyf_cat(v1, v50, v65);
py_nonnull(a1, "compiler/load.pylos", 182);
int64_t v67 = ((*a1)).f_at;
bool v68 = pyf_module_present(a0, v67, v66);
if (v68) {
py_str v69 = v62;
bool v70 = !py_str_eq(v69, ((py_str){NULL, 0}));
if (v70) {
py_nonnull(a1, "compiler/load.pylos", 184);
int64_t v71 = ((*a1)).f_at;
py_str v72 = v2;
py_str v73 = pyf_cat3(v1, ((py_str){(const uint8_t *)"ambiguous import '", 18}), v72, ((py_str){(const uint8_t *)"', include the file extension", 29}));
pyf_fail(a0, v71, v73);
}
v62 = v66;
}
}
py_str v74 = v62;
bool v75 = py_str_eq(v74, ((py_str){NULL, 0}));
if (v75) {
py_nonnull(a1, "compiler/load.pylos", 190);
int64_t v76 = ((*a1)).f_at;
py_str v77 = v2;
py_str v78 = pyf_cat3(v1, ((py_str){(const uint8_t *)"cannot import '", 15}), v77, ((py_str){(const uint8_t *)"' (tried .pylos, .pls and .pyl)", 31}));
pyf_fail(a0, v76, v78);
}
py_str v79 = v62;
return v79;
}

static py_str pyf_standard_source(py_str a0) {
py_str v1;
do {
bool v2 = py_str_eq(a0, ((py_str){(const uint8_t *)"std/io", 6}));
if (v2) {
v1 = pyc_std_io;
break;
}
bool v3 = py_str_eq(a0, ((py_str){(const uint8_t *)"std/list", 8}));
if (v3) {
v1 = pyc_std_list;
break;
}
bool v4 = py_str_eq(a0, ((py_str){(const uint8_t *)"std/map", 7}));
if (v4) {
v1 = pyc_std_map;
break;
}
bool v5 = py_str_eq(a0, ((py_str){(const uint8_t *)"std/math", 8}));
if (v5) {
v1 = pyc_std_math;
break;
}
bool v6 = py_str_eq(a0, ((py_str){(const uint8_t *)"std/sort", 8}));
if (v6) {
v1 = pyc_std_sort;
break;
}
bool v7 = py_str_eq(a0, ((py_str){(const uint8_t *)"std/text", 8}));
if (v7) {
v1 = pyc_std_text;
break;
}
bool v8 = py_str_eq(a0, ((py_str){(const uint8_t *)"std/time", 8}));
if (v8) {
v1 = pyc_std_time;
break;
}
{
v1 = ((py_str){NULL, 0});
break;
}
} while (0);
return v1;
}

static void pyf_load_import(pyt_2 * a0, pyt_8 * a1, pyt_7 * a2, int64_t a3) {
py_nonnull(a1, "compiler/load.pylos", 216);
pyt_10 * v1 = ((*a1)).f_mem;
bool v2 = (a3) >= (INT64_C(128));
if (v2) {
py_nonnull(a2, "compiler/load.pylos", 218);
int64_t v3 = ((*a2)).f_at;
pyf_fail(a1, v3, ((py_str){(const uint8_t *)"import nesting exceeds 128 files", 32}));
}
py_nonnull(a2, "compiler/load.pylos", 220);
py_str v4 = ((*a2)).f_name;
py_str v5 = ((py_str){NULL, 0});
py_str v6 = ((py_str){NULL, 0});
py_str v7 = ((py_str){NULL, 0});
int64_t v8 = (v4).len;
bool v9 = (v8) >= (INT64_C(4));
bool v10 = v9;
if (v10) {
py_bounds(0, INT64_C(4), (v4).len, "compiler/load.pylos", 224);
py_str v11 = (py_str){0 ? (v4).data + 0 : (v4).data, INT64_C(4) - 0};
bool v12 = py_str_eq(v11, ((py_str){(const uint8_t *)"std/", 4}));
v10 = v12;
}
if (v10) {
py_str v13 = pyf_standard_source(v4);
v7 = v13;
py_str v14 = v7;
bool v15 = py_str_eq(v14, ((py_str){NULL, 0}));
if (v15) {
py_nonnull(a2, "compiler/load.pylos", 228);
int64_t v16 = ((*a2)).f_at;
py_str v17 = pyf_cat3(v1, ((py_str){(const uint8_t *)"unknown standard module '", 25}), v4, ((py_str){(const uint8_t *)"'. The modules are std/io, std/list, std/map, std/math, std/sort, std/text and std/time", 87}));
pyf_fail(a1, v16, v17);
}
py_str v18 = pyf_cat3(v1, ((py_str){(const uint8_t *)"<", 1}), v4, ((py_str){(const uint8_t *)">", 1}));
v5 = v18;
v6 = v5;
}
else {
py_str v19 = pyf_load_path(a1, a2);
v5 = v19;
py_str v20 = v5;
py_str v21 = pyf_canonical(v1, v20);
v6 = v21;
py_str v22 = v6;
bool v23 = py_str_eq(v22, ((py_str){NULL, 0}));
if (v23) {
py_str v24 = v5;
py_str v25 = pyf_cat3(v1, ((py_str){(const uint8_t *)"cannot import '", 15}), v24, ((py_str){(const uint8_t *)"': ", 3}));
py_nonnull(a2, "compiler/load.pylos", 237);
int64_t v26 = ((*a2)).f_at;
py_str v27 = v5;
py_str v28 = pyf_load_reason(v1, v27);
py_str v29 = pyf_cat(v1, v25, v28);
pyf_fail(a1, v26, v29);
}
}
py_nonnull(a0, "compiler/load.pylos", 240);
pyt_8 * v30 = ((*a0)).f_first;
for (;;) {
pyt_8 * v31 = v30;
bool v32 = (v31) != (((pyt_8 *)NULL));
if (!(v32)) break;
pyt_8 * v33 = v30;
py_nonnull(v33, "compiler/load.pylos", 242);
py_str v34 = ((*v33)).f_id;
bool v35 = py_str_eq(v34, v6);
if (v35) {
pyt_8 * v36 = v30;
py_nonnull(v36, "compiler/load.pylos", 243);
if (((*v36)).f_active) {
py_nonnull(a2, "compiler/load.pylos", 244);
int64_t v37 = ((*a2)).f_at;
py_str v38 = pyf_cat3(v1, ((py_str){(const uint8_t *)"import cycle through '", 22}), v4, ((py_str){(const uint8_t *)"'", 1}));
pyf_fail(a1, v37, v38);
}
return;
}
pyt_8 * v39 = v30;
py_nonnull(v39, "compiler/load.pylos", 248);
v30 = ((*v39)).f_next;
}
bool v40 = ((bool)!(v10));
if (v40) {
py_str v41 = v5;
py_str v42 = v6;
py_nonnull(a1, "compiler/load.pylos", 251);
bool v43 = ((*a1)).f_json;
py_nonnull(a2, "compiler/load.pylos", 251);
int64_t v44 = ((*a2)).f_at;
py_str v45 = pyf_load_read(v1, v41, v42, v43, a1, v44);
v7 = v45;
}
py_str v46 = v5;
py_str v47 = v7;
py_nonnull(a1, "compiler/load.pylos", 253);
bool v48 = ((*a1)).f_json;
pyt_8 * v49 = pyf_source(v1, v46, v47, v48);
py_nonnull(v49, "compiler/load.pylos", 254);
((*v49)).f_id = v6;
py_nonnull(a0, "compiler/load.pylos", 255);
pyt_8 * v50 = ((*a0)).f_last;
py_nonnull(v50, "compiler/load.pylos", 255);
((*v50)).f_next = v49;
py_nonnull(a0, "compiler/load.pylos", 256);
((*a0)).f_last = v49;
int64_t v51 = (int64_t)(((uint64_t)(a3) + (uint64_t)(INT64_C(1))));
pyf_load_visit(a0, v49, v51);
}

static void pyf_load_visit(pyt_2 * a0, pyt_8 * a1, int64_t a2) {
py_nonnull(a1, "compiler/load.pylos", 261);
((*a1)).f_active = true;
py_nonnull(a1, "compiler/load.pylos", 262);
pyt_7 * v1 = pyf_parse(a1);
((*a1)).f_root = v1;
py_nonnull(a1, "compiler/load.pylos", 263);
pyt_7 * v2 = ((*a1)).f_root;
bool v3 = (a2) > (INT64_C(1));
if (v3) {
for (;;) {
pyt_7 * v4 = v2;
bool v5 = (v4) != (((pyt_7 *)NULL));
if (!(v5)) break;
pyt_7 * v6 = v2;
py_nonnull(v6, "compiler/load.pylos", 266);
int32_t v7 = ((*v6)).f_kind;
bool v8 = (v7) != (0);
bool v9 = v8;
if (v9) {
bool v10 = (v7) != (1);
v9 = v10;
}
bool v11 = v9;
if (v11) {
bool v12 = (v7) != (2);
v11 = v12;
}
bool v13 = v11;
if (v13) {
bool v14 = (v7) != (5);
v13 = v14;
}
bool v15 = v13;
if (v15) {
bool v16 = (v7) != (7);
v15 = v16;
}
bool v17 = v15;
if (v17) {
bool v18 = (v7) != (6);
v17 = v18;
}
if (v17) {
pyt_7 * v19 = v2;
py_nonnull(v19, "compiler/load.pylos", 268);
int64_t v20 = ((*v19)).f_at;
pyf_fail(a1, v20, ((py_str){(const uint8_t *)"imported files may only contain declarations and tests", 54}));
}
pyt_7 * v21 = v2;
py_nonnull(v21, "compiler/load.pylos", 270);
v2 = ((*v21)).f_next;
}
}
py_nonnull(a1, "compiler/load.pylos", 273);
v2 = ((*a1)).f_root;
for (;;) {
pyt_7 * v22 = v2;
bool v23 = (v22) != (((pyt_7 *)NULL));
if (!(v23)) break;
pyt_7 * v24 = v2;
py_nonnull(v24, "compiler/load.pylos", 275);
int32_t v25 = ((*v24)).f_kind;
bool v26 = (v25) == (0);
if (v26) {
pyt_7 * v27 = v2;
pyf_load_import(a0, a1, v27, a2);
}
pyt_7 * v28 = v2;
py_nonnull(v28, "compiler/load.pylos", 278);
v2 = ((*v28)).f_next;
}
py_nonnull(a1, "compiler/load.pylos", 280);
((*a1)).f_active = false;
}

static pyt_8 * pyf_load(pyt_10 * a0, py_str a1, bool a2) {
py_str v1 = pyf_read_source(a0, a1, a2);
pyt_8 * v2 = pyf_source(a0, a1, v1, a2);
bool v3 = !py_str_eq(a1, ((py_str){(const uint8_t *)"-", 1}));
if (v3) {
py_nonnull(v2, "compiler/load.pylos", 286);
py_str v4 = pyf_canonical(a0, a1);
((*v2)).f_id = v4;
}
pyt_2 v5 = {0};
v5.f_first = v2;
v5.f_last = v2;
pyf_load_visit((&(v5)), v2, INT64_C(1));
return v2;
}

static void pyf_append_node(pyt_4 * a0, pyt_7 * a1) {
py_nonnull(a0, "compiler/parse.pylos", 19);
pyt_7 * v1 = ((*a0)).f_first;
bool v2 = (v1) == (((pyt_7 *)NULL));
if (v2) {
py_nonnull(a0, "compiler/parse.pylos", 20);
((*a0)).f_first = a1;
}
else {
py_nonnull(a0, "compiler/parse.pylos", 22);
pyt_7 * v3 = ((*a0)).f_last;
py_nonnull(v3, "compiler/parse.pylos", 22);
((*v3)).f_next = a1;
}
py_nonnull(a0, "compiler/parse.pylos", 24);
((*a0)).f_last = a1;
}

static pyt_34 pyf_parse_layout(pyt_8 * a0) {
pyt_34 v1 = pyf_lex(a0);
py_nonnull(a0, "compiler/parse.pylos", 31);
pyt_10 * v2 = ((*a0)).f_mem;
int64_t v3 = (v1).len;
uint8_t * v4 = pyf_take(v2, v3);
int64_t v5 = (v1).len;
if (v5 < 0 || (v5 && !(v4))) py_fail("compiler/parse.pylos", 31, "invalid view");
pyt_36 v6 = (pyt_36){v4, v5};
int64_t v7 = INT64_C(0);
int64_t v8 = INT64_C(0);
for (int64_t v9 = 0; v9 < (v1).len; ++v9) {
pyt_6 v10 = (v1).data[v9];
bool v11 = ((v10).f_kind) == (6);
if (v11) {
continue;
}
int32_t v12 = (v10).f_kind;
int32_t v13 = v12;
bool v14 = (v13) == (7);
if (v14) {
for (int64_t v15 = 0; v15 < ((v10).f_value).len; ++v15) {
uint8_t v16 = ((v10).f_value).data[v15];
bool v17 = (v16) == (UINT64_C(10));
bool v18 = v17;
if (!v18) {
bool v19 = (v16) == (UINT64_C(13));
v18 = v19;
}
if (v18) {
v12 = 5;
break;
}
}
int32_t v20 = v12;
bool v21 = (v20) == (7);
if (v21) {
continue;
}
}
else {
int32_t v22 = v12;
bool v23 = (v22) == (4);
if (v23) {
py_str v24 = (v10).f_value;
bool v25 = py_str_eq(v24, ((py_str){(const uint8_t *)"(", 1}));
bool v26 = v25;
if (!v26) {
bool v27 = py_str_eq(v24, ((py_str){(const uint8_t *)"[", 1}));
v26 = v27;
}
bool v28 = v26;
if (!v28) {
bool v29 = py_str_eq(v24, ((py_str){(const uint8_t *)"{", 1}));
v28 = v29;
}
if (v28) {
int64_t v30 = py_index(v7, (v6).len, "compiler/parse.pylos", 52);
int64_t v31 = py_index(INT64_C(0), (v24).len, "compiler/parse.pylos", 52);
uint8_t v32 = (v24).data[v31];
(v6).data[v30] = v32;
int64_t v33 = v7;
int64_t v34 = (int64_t)(((uint64_t)(v33) + (uint64_t)(INT64_C(1))));
v7 = v34;
}
else {
int64_t v35 = v7;
bool v36 = (v35) > (INT64_C(0));
bool v37 = v36;
if (v37) {
bool v38 = py_str_eq(v24, ((py_str){(const uint8_t *)")", 1}));
bool v39 = v38;
if (!v39) {
bool v40 = py_str_eq(v24, ((py_str){(const uint8_t *)"]", 1}));
v39 = v40;
}
bool v41 = v39;
if (!v41) {
bool v42 = py_str_eq(v24, ((py_str){(const uint8_t *)"}", 1}));
v41 = v42;
}
v37 = v41;
}
if (v37) {
int64_t v43 = v7;
int64_t v44 = (int64_t)(((uint64_t)(v43) - (uint64_t)(INT64_C(1))));
v7 = v44;
}
}
}
}
int32_t v45 = v12;
bool v46 = (v45) == (5);
bool v47 = v46;
if (v47) {
int64_t v48 = v7;
bool v49 = (v48) > (INT64_C(0));
v47 = v49;
}
bool v50 = v47;
if (v50) {
int64_t v51 = v7;
int64_t v52 = (int64_t)(((uint64_t)(v51) - (uint64_t)(INT64_C(1))));
int64_t v53 = py_index(v52, (v6).len, "compiler/parse.pylos", 58);
uint8_t v54 = (v6).data[v53];
bool v55 = (v54) != (UINT64_C(123));
v50 = v55;
}
if (v50) {
continue;
}
int64_t v56 = py_index(v8, (v1).len, "compiler/parse.pylos", 61);
(v1).data[v56] = v10;
int64_t v57 = py_index(v8, (v1).len, "compiler/parse.pylos", 62);
((v1).data[v57]).f_kind = v12;
int64_t v58 = v8;
int64_t v59 = (int64_t)(((uint64_t)(v58) + (uint64_t)(INT64_C(1))));
v8 = v59;
}
int64_t v60 = v8;
py_bounds(0, v60, (v1).len, "compiler/parse.pylos", 65);
pyt_34 v61 = (pyt_34){0 ? (v1).data + 0 : (v1).data, v60 - 0};
return v61;
}

static bool pyf_parse_keyword(py_str a0) {
bool v1 = py_str_eq(a0, ((py_str){(const uint8_t *)"import", 6}));
bool v2 = v1;
if (!v2) {
bool v3 = py_str_eq(a0, ((py_str){(const uint8_t *)"fn", 2}));
v2 = v3;
}
bool v4 = v2;
if (!v4) {
bool v5 = py_str_eq(a0, ((py_str){(const uint8_t *)"extern", 6}));
v4 = v5;
}
bool v6 = v4;
if (!v6) {
bool v7 = py_str_eq(a0, ((py_str){(const uint8_t *)"test", 4}));
v6 = v7;
}
bool v8 = v6;
if (!v8) {
bool v9 = py_str_eq(a0, ((py_str){(const uint8_t *)"struct", 6}));
v8 = v9;
}
bool v10 = v8;
if (!v10) {
bool v11 = py_str_eq(a0, ((py_str){(const uint8_t *)"enum", 4}));
v10 = v11;
}
bool v12 = v10;
if (!v12) {
bool v13 = py_str_eq(a0, ((py_str){(const uint8_t *)"const", 5}));
v12 = v13;
}
bool v14 = v12;
if (!v14) {
bool v15 = py_str_eq(a0, ((py_str){(const uint8_t *)"let", 3}));
v14 = v15;
}
bool v16 = v14;
if (!v16) {
bool v17 = py_str_eq(a0, ((py_str){(const uint8_t *)"var", 3}));
v16 = v17;
}
bool v18 = v16;
if (!v18) {
bool v19 = py_str_eq(a0, ((py_str){(const uint8_t *)"return", 6}));
v18 = v19;
}
bool v20 = v18;
if (!v20) {
bool v21 = py_str_eq(a0, ((py_str){(const uint8_t *)"defer", 5}));
v20 = v21;
}
bool v22 = v20;
if (!v22) {
bool v23 = py_str_eq(a0, ((py_str){(const uint8_t *)"if", 2}));
v22 = v23;
}
bool v24 = v22;
if (!v24) {
bool v25 = py_str_eq(a0, ((py_str){(const uint8_t *)"else", 4}));
v24 = v25;
}
bool v26 = v24;
if (!v26) {
bool v27 = py_str_eq(a0, ((py_str){(const uint8_t *)"while", 5}));
v26 = v27;
}
bool v28 = v26;
if (!v28) {
bool v29 = py_str_eq(a0, ((py_str){(const uint8_t *)"for", 3}));
v28 = v29;
}
bool v30 = v28;
if (!v30) {
bool v31 = py_str_eq(a0, ((py_str){(const uint8_t *)"in", 2}));
v30 = v31;
}
bool v32 = v30;
if (!v32) {
bool v33 = py_str_eq(a0, ((py_str){(const uint8_t *)"break", 5}));
v32 = v33;
}
bool v34 = v32;
if (!v34) {
bool v35 = py_str_eq(a0, ((py_str){(const uint8_t *)"continue", 8}));
v34 = v35;
}
bool v36 = v34;
if (!v36) {
bool v37 = py_str_eq(a0, ((py_str){(const uint8_t *)"match", 5}));
v36 = v37;
}
bool v38 = v36;
if (!v38) {
bool v39 = py_str_eq(a0, ((py_str){(const uint8_t *)"spawn", 5}));
v38 = v39;
}
bool v40 = v38;
if (!v40) {
bool v41 = py_str_eq(a0, ((py_str){(const uint8_t *)"as", 2}));
v40 = v41;
}
bool v42 = v40;
if (!v42) {
bool v43 = py_str_eq(a0, ((py_str){(const uint8_t *)"alloc", 5}));
v42 = v43;
}
bool v44 = v42;
if (!v44) {
bool v45 = py_str_eq(a0, ((py_str){(const uint8_t *)"sizeof", 6}));
v44 = v45;
}
bool v46 = v44;
if (!v46) {
bool v47 = py_str_eq(a0, ((py_str){(const uint8_t *)"true", 4}));
v46 = v47;
}
bool v48 = v46;
if (!v48) {
bool v49 = py_str_eq(a0, ((py_str){(const uint8_t *)"false", 5}));
v48 = v49;
}
bool v50 = v48;
if (!v50) {
bool v51 = py_str_eq(a0, ((py_str){(const uint8_t *)"null", 4}));
v50 = v51;
}
bool v52 = v50;
if (!v52) {
bool v53 = py_str_eq(a0, ((py_str){(const uint8_t *)"and", 3}));
v52 = v53;
}
bool v54 = v52;
if (!v54) {
bool v55 = py_str_eq(a0, ((py_str){(const uint8_t *)"or", 2}));
v54 = v55;
}
bool v56 = v54;
if (!v56) {
bool v57 = py_str_eq(a0, ((py_str){(const uint8_t *)"not", 3}));
v56 = v57;
}
return v56;
}

static void pyf_parse_error(pyt_3 * a0, py_str a1) {
py_nonnull(a0, "compiler/parse.pylos", 78);
pyt_8 * v1 = ((*a0)).f_src;
py_nonnull(a0, "compiler/parse.pylos", 78);
pyt_34 v2 = ((*a0)).f_tokens;
py_nonnull(a0, "compiler/parse.pylos", 78);
int64_t v3 = py_index(((*a0)).f_i, (v2).len, "compiler/parse.pylos", 78);
int64_t v4 = ((v2).data[v3]).f_start;
pyf_fail(v1, v4, a1);
}

static void pyf_parse_enter(pyt_3 * a0) {
py_nonnull(a0, "compiler/parse.pylos", 82);
int64_t v1 = ((*a0)).f_depth;
bool v2 = (v1) >= (INT64_C(64));
if (v2) {
pyf_parse_error(a0, ((py_str){(const uint8_t *)"syntax nesting is too deep", 26}));
}
py_nonnull(a0, "compiler/parse.pylos", 85);
int64_t v3 = ((*a0)).f_depth;
int64_t v4 = (int64_t)(((uint64_t)(v3) + (uint64_t)(INT64_C(1))));
((*a0)).f_depth = v4;
}

static py_str pyf_parse_word(pyt_3 * a0) {
py_nonnull(a0, "compiler/parse.pylos", 89);
pyt_34 v1 = ((*a0)).f_tokens;
py_nonnull(a0, "compiler/parse.pylos", 89);
int64_t v2 = py_index(((*a0)).f_i, (v1).len, "compiler/parse.pylos", 89);
pyt_6 v3 = (v1).data[v2];
bool v4 = ((v3).f_kind) == (4);
bool v5 = v4;
if (!v5) {
bool v6 = ((v3).f_kind) == (0);
v5 = v6;
}
if (v5) {
return (v3).f_value;
}
return ((py_str){NULL, 0});
}

static bool pyf_eat(pyt_3 * a0, py_str a1) {
py_str v1 = pyf_parse_word(a0);
bool v2 = !py_str_eq(v1, a1);
if (v2) {
return false;
}
py_nonnull(a0, "compiler/parse.pylos", 100);
int64_t v3 = ((*a0)).f_i;
int64_t v4 = (int64_t)(((uint64_t)(v3) + (uint64_t)(INT64_C(1))));
((*a0)).f_i = v4;
return true;
}

static void pyf_expect(pyt_3 * a0, py_str a1) {
bool v1 = pyf_eat(a0, a1);
bool v2 = ((bool)!(v1));
if (v2) {
py_nonnull(a0, "compiler/parse.pylos", 106);
pyt_8 * v3 = ((*a0)).f_src;
py_nonnull(v3, "compiler/parse.pylos", 106);
pyt_10 * v4 = ((*v3)).f_mem;
py_str v5 = pyf_cat3(v4, ((py_str){(const uint8_t *)"expected '", 10}), a1, ((py_str){(const uint8_t *)"'", 1}));
pyf_parse_error(a0, v5);
}
}

static void pyf_parse_lines(pyt_3 * a0) {
for (;;) {
py_nonnull(a0, "compiler/parse.pylos", 111);
pyt_34 v1 = ((*a0)).f_tokens;
py_nonnull(a0, "compiler/parse.pylos", 111);
int64_t v2 = py_index(((*a0)).f_i, (v1).len, "compiler/parse.pylos", 111);
int32_t v3 = ((v1).data[v2]).f_kind;
bool v4 = (v3) == (5);
if (!(v4)) break;
py_nonnull(a0, "compiler/parse.pylos", 112);
int64_t v5 = ((*a0)).f_i;
int64_t v6 = (int64_t)(((uint64_t)(v5) + (uint64_t)(INT64_C(1))));
((*a0)).f_i = v6;
}
}

static bool pyf_parse_separators(pyt_3 * a0) {
py_nonnull(a0, "compiler/parse.pylos", 117);
int64_t v1 = ((*a0)).f_i;
for (;;) {
py_nonnull(a0, "compiler/parse.pylos", 118);
pyt_34 v2 = ((*a0)).f_tokens;
py_nonnull(a0, "compiler/parse.pylos", 118);
int64_t v3 = py_index(((*a0)).f_i, (v2).len, "compiler/parse.pylos", 118);
int32_t v4 = ((v2).data[v3]).f_kind;
bool v5 = (v4) == (5);
bool v6 = v5;
if (!v6) {
py_str v7 = pyf_parse_word(a0);
bool v8 = py_str_eq(v7, ((py_str){(const uint8_t *)";", 1}));
v6 = v8;
}
if (!(v6)) break;
py_nonnull(a0, "compiler/parse.pylos", 119);
int64_t v9 = ((*a0)).f_i;
int64_t v10 = (int64_t)(((uint64_t)(v9) + (uint64_t)(INT64_C(1))));
((*a0)).f_i = v10;
}
py_nonnull(a0, "compiler/parse.pylos", 121);
int64_t v11 = ((*a0)).f_i;
bool v12 = (v11) != (v1);
return v12;
}

static bool pyf_statement_end(pyt_3 * a0) {
py_nonnull(a0, "compiler/parse.pylos", 125);
pyt_34 v1 = ((*a0)).f_tokens;
py_nonnull(a0, "compiler/parse.pylos", 125);
int64_t v2 = py_index(((*a0)).f_i, (v1).len, "compiler/parse.pylos", 125);
int32_t v3 = ((v1).data[v2]).f_kind;
bool v4 = (v3) == (8);
bool v5 = v4;
if (!v5) {
bool v6 = (v3) == (5);
v5 = v6;
}
bool v7 = v5;
if (!v7) {
py_str v8 = pyf_parse_word(a0);
bool v9 = py_str_eq(v8, ((py_str){(const uint8_t *)";", 1}));
v7 = v9;
}
bool v10 = v7;
if (!v10) {
py_str v11 = pyf_parse_word(a0);
bool v12 = py_str_eq(v11, ((py_str){(const uint8_t *)"}", 1}));
v10 = v12;
}
return v10;
}

static void pyf_parse_finish(pyt_3 * a0) {
bool v1 = pyf_statement_end(a0);
bool v2 = ((bool)!(v1));
if (v2) {
pyf_parse_error(a0, ((py_str){(const uint8_t *)"expected a newline or ';'", 25}));
}
bool v3 = pyf_parse_separators(a0);
}

static py_str pyf_parse_name(pyt_3 * a0) {
py_nonnull(a0, "compiler/parse.pylos", 137);
pyt_34 v1 = ((*a0)).f_tokens;
py_nonnull(a0, "compiler/parse.pylos", 137);
int64_t v2 = py_index(((*a0)).f_i, (v1).len, "compiler/parse.pylos", 137);
pyt_6 v3 = (v1).data[v2];
bool v4 = ((v3).f_kind) != (0);
if (v4) {
pyf_parse_error(a0, ((py_str){(const uint8_t *)"expected an identifier", 22}));
}
bool v5 = pyf_parse_keyword((v3).f_value);
if (v5) {
py_nonnull(a0, "compiler/parse.pylos", 142);
pyt_8 * v6 = ((*a0)).f_src;
py_nonnull(v6, "compiler/parse.pylos", 142);
pyt_10 * v7 = ((*v6)).f_mem;
py_str v8 = pyf_cat3(v7, ((py_str){(const uint8_t *)"expected an identifier, found keyword '", 39}), (v3).f_value, ((py_str){(const uint8_t *)"'", 1}));
pyf_parse_error(a0, v8);
}
py_nonnull(a0, "compiler/parse.pylos", 144);
int64_t v9 = ((*a0)).f_i;
int64_t v10 = (int64_t)(((uint64_t)(v9) + (uint64_t)(INT64_C(1))));
((*a0)).f_i = v10;
return (v3).f_value;
}

static py_str pyf_parse_label(pyt_3 * a0, py_str a1) {
py_nonnull(a0, "compiler/parse.pylos", 149);
pyt_34 v1 = ((*a0)).f_tokens;
py_nonnull(a0, "compiler/parse.pylos", 149);
int64_t v2 = py_index(((*a0)).f_i, (v1).len, "compiler/parse.pylos", 149);
pyt_6 v3 = (v1).data[v2];
bool v4 = ((v3).f_kind) != (3);
if (v4) {
py_nonnull(a0, "compiler/parse.pylos", 151);
pyt_8 * v5 = ((*a0)).f_src;
py_nonnull(v5, "compiler/parse.pylos", 151);
pyt_10 * v6 = ((*v5)).f_mem;
py_str v7 = pyf_cat(v6, ((py_str){(const uint8_t *)"expected a quoted ", 18}), a1);
pyf_parse_error(a0, v7);
}
bool v8 = pyf_valid_utf8((v3).f_value);
bool v9 = ((bool)!(v8));
if (v9) {
py_nonnull(a0, "compiler/parse.pylos", 154);
pyt_8 * v10 = ((*a0)).f_src;
py_nonnull(v10, "compiler/parse.pylos", 154);
pyt_10 * v11 = ((*v10)).f_mem;
py_str v12 = pyf_cat(v11, a1, ((py_str){(const uint8_t *)" must be valid UTF-8", 20}));
pyf_parse_error(a0, v12);
}
py_nonnull(a0, "compiler/parse.pylos", 156);
int64_t v13 = ((*a0)).f_i;
int64_t v14 = (int64_t)(((uint64_t)(v13) + (uint64_t)(INT64_C(1))));
((*a0)).f_i = v14;
return (v3).f_value;
}

static uint64_t pyf_parse_length(pyt_3 * a0) {
py_nonnull(a0, "compiler/parse.pylos", 161);
pyt_34 v1 = ((*a0)).f_tokens;
py_nonnull(a0, "compiler/parse.pylos", 161);
int64_t v2 = py_index(((*a0)).f_i, (v1).len, "compiler/parse.pylos", 161);
pyt_6 v3 = (v1).data[v2];
bool v4 = ((v3).f_kind) != (1);
if (v4) {
pyf_parse_error(a0, ((py_str){(const uint8_t *)"expected an integer array length", 32}));
}
py_nonnull(a0, "compiler/parse.pylos", 165);
int64_t v5 = ((*a0)).f_i;
int64_t v6 = (int64_t)(((uint64_t)(v5) + (uint64_t)(INT64_C(1))));
((*a0)).f_i = v6;
return (v3).f_number;
}

static pyt_7 * pyf_parse_type(pyt_3 * a0) {
pyf_parse_enter(a0);
py_nonnull(a0, "compiler/parse.pylos", 171);
pyt_8 * v1 = ((*a0)).f_src;
py_nonnull(a0, "compiler/parse.pylos", 171);
pyt_34 v2 = ((*a0)).f_tokens;
py_nonnull(a0, "compiler/parse.pylos", 171);
int64_t v3 = py_index(((*a0)).f_i, (v2).len, "compiler/parse.pylos", 171);
int64_t v4 = ((v2).data[v3]).f_start;
pyt_7 * v5 = pyf_node(v1, 8, v4);
bool v6 = pyf_eat(a0, ((py_str){(const uint8_t *)"*", 1}));
if (v6) {
py_nonnull(v5, "compiler/parse.pylos", 173);
((*v5)).f_kind = 9;
py_nonnull(v5, "compiler/parse.pylos", 174);
pyt_7 * v7 = pyf_parse_type(a0);
((*v5)).f_a = v7;
}
else {
bool v8 = pyf_eat(a0, ((py_str){(const uint8_t *)"[", 1}));
if (v8) {
py_nonnull(v5, "compiler/parse.pylos", 176);
((*v5)).f_kind = 10;
bool v9 = pyf_eat(a0, ((py_str){(const uint8_t *)"]", 1}));
bool v10 = ((bool)!(v9));
if (v10) {
py_nonnull(v5, "compiler/parse.pylos", 178);
((*v5)).f_kind = 11;
py_nonnull(v5, "compiler/parse.pylos", 179);
uint64_t v11 = pyf_parse_length(a0);
((*v5)).f_number = v11;
pyf_expect(a0, ((py_str){(const uint8_t *)"]", 1}));
}
py_nonnull(v5, "compiler/parse.pylos", 182);
pyt_7 * v12 = pyf_parse_type(a0);
((*v5)).f_a = v12;
}
else {
bool v13 = pyf_eat(a0, ((py_str){(const uint8_t *)"\077", 1}));
if (v13) {
py_nonnull(v5, "compiler/parse.pylos", 184);
((*v5)).f_kind = 12;
py_nonnull(v5, "compiler/parse.pylos", 185);
pyt_7 * v14 = pyf_parse_type(a0);
((*v5)).f_a = v14;
}
else {
py_nonnull(a0, "compiler/parse.pylos", 187);
pyt_34 v15 = ((*a0)).f_tokens;
py_nonnull(a0, "compiler/parse.pylos", 187);
int64_t v16 = py_index(((*a0)).f_i, (v15).len, "compiler/parse.pylos", 187);
int32_t v17 = ((v15).data[v16]).f_kind;
bool v18 = (v17) != (0);
if (v18) {
pyf_parse_error(a0, ((py_str){(const uint8_t *)"expected a type", 15}));
}
py_nonnull(v5, "compiler/parse.pylos", 190);
py_str v19 = pyf_parse_name(a0);
((*v5)).f_name = v19;
py_nonnull(v5, "compiler/parse.pylos", 192);
py_str v20 = ((*v5)).f_name;
bool v21 = pyf_scalar_name(v20);
bool v22 = ((bool)!(v21));
bool v23 = v22;
if (v23) {
bool v24 = pyf_eat(a0, ((py_str){(const uint8_t *)"[", 1}));
v23 = v24;
}
if (v23) {
py_nonnull(v5, "compiler/parse.pylos", 193);
pyt_7 * v25 = pyf_parse_types(a0);
((*v5)).f_a = v25;
}
}
}
}
py_nonnull(a0, "compiler/parse.pylos", 196);
int64_t v26 = ((*a0)).f_depth;
int64_t v27 = (int64_t)(((uint64_t)(v26) - (uint64_t)(INT64_C(1))));
((*a0)).f_depth = v27;
return v5;
}

static bool pyf_scalar_name(py_str a0) {
bool v1 = py_str_eq(a0, ((py_str){(const uint8_t *)"int", 3}));
bool v2 = v1;
if (!v2) {
bool v3 = py_str_eq(a0, ((py_str){(const uint8_t *)"uint", 4}));
v2 = v3;
}
bool v4 = v2;
if (!v4) {
bool v5 = py_str_eq(a0, ((py_str){(const uint8_t *)"byte", 4}));
v4 = v5;
}
bool v6 = v4;
if (!v6) {
bool v7 = py_str_eq(a0, ((py_str){(const uint8_t *)"float", 5}));
v6 = v7;
}
bool v8 = v6;
if (!v8) {
bool v9 = py_str_eq(a0, ((py_str){(const uint8_t *)"bool", 4}));
v8 = v9;
}
bool v10 = v8;
if (!v10) {
bool v11 = py_str_eq(a0, ((py_str){(const uint8_t *)"str", 3}));
v10 = v11;
}
bool v12 = v10;
if (!v12) {
bool v13 = py_str_eq(a0, ((py_str){(const uint8_t *)"thread", 6}));
v12 = v13;
}
bool v14 = v12;
if (!v14) {
bool v15 = py_str_eq(a0, ((py_str){(const uint8_t *)"void", 4}));
v14 = v15;
}
bool v16 = v14;
if (!v16) {
bool v17 = py_str_eq(a0, ((py_str){(const uint8_t *)"i8", 2}));
v16 = v17;
}
bool v18 = v16;
if (!v18) {
bool v19 = py_str_eq(a0, ((py_str){(const uint8_t *)"i16", 3}));
v18 = v19;
}
bool v20 = v18;
if (!v20) {
bool v21 = py_str_eq(a0, ((py_str){(const uint8_t *)"i32", 3}));
v20 = v21;
}
bool v22 = v20;
if (!v22) {
bool v23 = py_str_eq(a0, ((py_str){(const uint8_t *)"i64", 3}));
v22 = v23;
}
bool v24 = v22;
if (!v24) {
bool v25 = py_str_eq(a0, ((py_str){(const uint8_t *)"u8", 2}));
v24 = v25;
}
bool v26 = v24;
if (!v26) {
bool v27 = py_str_eq(a0, ((py_str){(const uint8_t *)"u16", 3}));
v26 = v27;
}
bool v28 = v26;
if (!v28) {
bool v29 = py_str_eq(a0, ((py_str){(const uint8_t *)"u32", 3}));
v28 = v29;
}
bool v30 = v28;
if (!v30) {
bool v31 = py_str_eq(a0, ((py_str){(const uint8_t *)"u64", 3}));
v30 = v31;
}
bool v32 = v30;
if (!v32) {
bool v33 = py_str_eq(a0, ((py_str){(const uint8_t *)"f32", 3}));
v32 = v33;
}
bool v34 = v32;
if (!v34) {
bool v35 = py_str_eq(a0, ((py_str){(const uint8_t *)"f64", 3}));
v34 = v35;
}
return v34;
}

static pyt_7 * pyf_parse_types(pyt_3 * a0) {
pyt_4 v1 = {0};
v1.f_first = ((pyt_7 *)NULL);
v1.f_last = ((pyt_7 *)NULL);
pyt_7 * v2 = pyf_parse_type(a0);
pyf_append_node((&(v1)), v2);
for (;;) {
bool v3 = pyf_eat(a0, ((py_str){(const uint8_t *)",", 1}));
if (!(v3)) break;
pyt_7 * v4 = pyf_parse_type(a0);
pyf_append_node((&(v1)), v4);
}
pyf_expect(a0, ((py_str){(const uint8_t *)"]", 1}));
pyt_7 * v5 = (v1).f_first;
return v5;
}

static pyt_7 * pyf_parse_parameters(pyt_3 * a0) {
bool v1 = pyf_eat(a0, ((py_str){(const uint8_t *)"[", 1}));
bool v2 = ((bool)!(v1));
if (v2) {
return ((pyt_7 *)NULL);
}
pyt_7 * v3 = pyf_parse_list(a0, ((py_str){(const uint8_t *)"]", 1}), 3);
bool v4 = (v3) == (((pyt_7 *)NULL));
if (v4) {
pyf_parse_error(a0, ((py_str){(const uint8_t *)"expected a type parameter", 25}));
}
return v3;
}

static pyt_7 * pyf_parse_item(pyt_3 * a0, int32_t a1) {
bool v1 = (a1) == (16);
if (v1) {
pyt_7 * v2 = pyf_parse_expr(a0);
return v2;
}
py_nonnull(a0, "compiler/parse.pylos", 230);
pyt_8 * v3 = ((*a0)).f_src;
py_nonnull(a0, "compiler/parse.pylos", 230);
pyt_34 v4 = ((*a0)).f_tokens;
py_nonnull(a0, "compiler/parse.pylos", 230);
int64_t v5 = py_index(((*a0)).f_i, (v4).len, "compiler/parse.pylos", 230);
int64_t v6 = ((v4).data[v5]).f_start;
pyt_7 * v7 = pyf_node(v3, a1, v6);
bool v8 = (a1) == (46);
if (v8) {
bool v9 = pyf_eat(a0, ((py_str){(const uint8_t *)"_", 1}));
bool v10 = ((bool)!(v9));
if (v10) {
py_nonnull(v7, "compiler/parse.pylos", 233);
pyt_7 * v11 = pyf_parse_expr(a0);
((*v7)).f_a = v11;
}
pyf_expect(a0, ((py_str){(const uint8_t *)"=>", 2}));
py_nonnull(v7, "compiler/parse.pylos", 236);
pyt_7 * v12 = pyf_parse_expr(a0);
((*v7)).f_b = v12;
}
else {
bool v13 = (a1) == (22);
if (v13) {
bool v14 = pyf_eat(a0, ((py_str){(const uint8_t *)"_", 1}));
bool v15 = ((bool)!(v14));
if (v15) {
py_nonnull(v7, "compiler/parse.pylos", 239);
pyt_7 * v16 = pyf_parse_expr(a0);
((*v7)).f_a = v16;
}
pyf_expect(a0, ((py_str){(const uint8_t *)"=>", 2}));
py_nonnull(v7, "compiler/parse.pylos", 242);
py_str v17 = pyf_parse_word(a0);
pyt_7 * v18;
do {
bool v19 = py_str_eq(v17, ((py_str){(const uint8_t *)"{", 1}));
if (v19) {
pyt_7 * v20 = pyf_parse_block(a0);
v18 = v20;
break;
}
{
pyt_7 * v21 = pyf_parse_statement(a0);
v18 = v21;
break;
}
} while (0);
((*v7)).f_b = v18;
}
else {
py_nonnull(v7, "compiler/parse.pylos", 247);
py_str v22 = pyf_parse_name(a0);
((*v7)).f_name = v22;
bool v23 = (a1) == (4);
if (v23) {
bool v24 = pyf_eat(a0, ((py_str){(const uint8_t *)":", 1}));
py_nonnull(v7, "compiler/parse.pylos", 250);
pyt_7 * v25 = pyf_parse_type(a0);
((*v7)).f_a = v25;
}
else {
bool v26 = (a1) == (44);
if (v26) {
pyf_expect(a0, ((py_str){(const uint8_t *)":", 1}));
py_nonnull(v7, "compiler/parse.pylos", 253);
pyt_7 * v27 = pyf_parse_expr(a0);
((*v7)).f_a = v27;
}
}
}
}
return v7;
}

static pyt_7 * pyf_parse_list(pyt_3 * a0, py_str a1, int32_t a2) {
pyt_4 v1 = {0};
v1.f_first = ((pyt_7 *)NULL);
v1.f_last = ((pyt_7 *)NULL);
pyf_parse_lines(a0);
for (;;) {
bool v2 = pyf_eat(a0, a1);
bool v3 = ((bool)!(v2));
if (!(v3)) break;
py_nonnull(a0, "compiler/parse.pylos", 263);
pyt_34 v4 = ((*a0)).f_tokens;
py_nonnull(a0, "compiler/parse.pylos", 263);
int64_t v5 = py_index(((*a0)).f_i, (v4).len, "compiler/parse.pylos", 263);
int32_t v6 = ((v4).data[v5]).f_kind;
bool v7 = (v6) == (8);
if (v7) {
py_nonnull(a0, "compiler/parse.pylos", 264);
pyt_8 * v8 = ((*a0)).f_src;
py_nonnull(v8, "compiler/parse.pylos", 264);
pyt_10 * v9 = ((*v8)).f_mem;
py_str v10 = pyf_cat3(v9, ((py_str){(const uint8_t *)"expected '", 10}), a1, ((py_str){(const uint8_t *)"'", 1}));
pyf_parse_error(a0, v10);
}
pyt_7 * v11 = pyf_parse_item(a0, a2);
pyf_append_node((&(v1)), v11);
bool v12 = (a2) == (3);
bool v13 = v12;
if (v13) {
bool v14 = py_str_eq(a1, ((py_str){(const uint8_t *)"}", 1}));
v13 = v14;
}
bool v15 = v13;
if (v15) {
py_str v16 = pyf_parse_word(a0);
bool v17 = py_str_eq(v16, ((py_str){(const uint8_t *)"(", 1}));
bool v18 = v17;
if (!v18) {
py_str v19 = pyf_parse_word(a0);
bool v20 = py_str_eq(v19, ((py_str){(const uint8_t *)"{", 1}));
v18 = v20;
}
bool v21 = v18;
if (!v21) {
py_str v22 = pyf_parse_word(a0);
bool v23 = py_str_eq(v22, ((py_str){(const uint8_t *)":", 1}));
v21 = v23;
}
v15 = v21;
}
if (v15) {
pyf_parse_error(a0, ((py_str){(const uint8_t *)"enum variants hold no values. Use a struct with an enum field for the kind", 74}));
}
bool v24 = pyf_eat(a0, ((py_str){(const uint8_t *)",", 1}));
if (v24) {
pyf_parse_lines(a0);
}
else {
py_str v25 = pyf_parse_word(a0);
bool v26 = !py_str_eq(v25, a1);
bool v27 = v26;
if (v27) {
bool v28 = !py_str_eq(a1, ((py_str){(const uint8_t *)"}", 1}));
bool v29 = v28;
if (!v29) {
bool v30 = pyf_parse_separators(a0);
bool v31 = ((bool)!(v30));
v29 = v31;
}
v27 = v29;
}
if (v27) {
py_nonnull(a0, "compiler/parse.pylos", 273);
pyt_8 * v32 = ((*a0)).f_src;
py_nonnull(v32, "compiler/parse.pylos", 273);
pyt_10 * v33 = ((*v32)).f_mem;
py_str v34 = pyf_cat3(v33, ((py_str){(const uint8_t *)"expected ',' or '", 17}), a1, ((py_str){(const uint8_t *)"'", 1}));
pyf_parse_error(a0, v34);
}
}
}
pyt_7 * v35 = (v1).f_first;
return v35;
}

static void pyf_parse_binding(pyt_3 * a0, pyt_7 * a1) {
py_str v1 = pyf_parse_word(a0);
bool v2 = py_str_eq(v1, ((py_str){(const uint8_t *)"mut", 3}));
bool v3 = v2;
if (v3) {
py_nonnull(a0, "compiler/parse.pylos", 280);
pyt_34 v4 = ((*a0)).f_tokens;
py_nonnull(a0, "compiler/parse.pylos", 280);
int64_t v5 = ((*a0)).f_i;
int64_t v6 = (int64_t)(((uint64_t)(v5) + (uint64_t)(INT64_C(1))));
int64_t v7 = py_index(v6, (v4).len, "compiler/parse.pylos", 280);
int32_t v8 = ((v4).data[v7]).f_kind;
bool v9 = (v8) == (0);
v3 = v9;
}
if (v3) {
pyf_parse_error(a0, ((py_str){(const uint8_t *)"write var instead of let mut", 28}));
}
py_nonnull(a1, "compiler/parse.pylos", 283);
py_str v10 = pyf_parse_name(a0);
((*a1)).f_name = v10;
bool v11 = pyf_eat(a0, ((py_str){(const uint8_t *)":", 1}));
bool v12 = v11;
if (!v12) {
py_nonnull(a0, "compiler/parse.pylos", 284);
pyt_34 v13 = ((*a0)).f_tokens;
py_nonnull(a0, "compiler/parse.pylos", 284);
int64_t v14 = py_index(((*a0)).f_i, (v13).len, "compiler/parse.pylos", 284);
int32_t v15 = ((v13).data[v14]).f_kind;
bool v16 = (v15) == (0);
v12 = v16;
}
bool v17 = v12;
if (!v17) {
py_str v18 = pyf_parse_word(a0);
bool v19 = py_str_eq(v18, ((py_str){(const uint8_t *)"*", 1}));
v17 = v19;
}
bool v20 = v17;
if (!v20) {
py_str v21 = pyf_parse_word(a0);
bool v22 = py_str_eq(v21, ((py_str){(const uint8_t *)"[", 1}));
v20 = v22;
}
bool v23 = v20;
if (!v23) {
py_str v24 = pyf_parse_word(a0);
bool v25 = py_str_eq(v24, ((py_str){(const uint8_t *)"\077", 1}));
v23 = v25;
}
if (v23) {
py_nonnull(a1, "compiler/parse.pylos", 285);
pyt_7 * v26 = pyf_parse_type(a0);
((*a1)).f_a = v26;
}
pyf_expect(a0, ((py_str){(const uint8_t *)"=", 1}));
py_nonnull(a1, "compiler/parse.pylos", 288);
pyt_7 * v27 = pyf_parse_expr(a0);
((*a1)).f_b = v27;
}

static pyt_7 * pyf_parse(pyt_8 * a0) {
pyt_3 v1 = {0};
v1.f_src = a0;
pyt_34 v2 = pyf_parse_layout(a0);
v1.f_tokens = v2;
v1.f_i = INT64_C(0);
v1.f_depth = INT64_C(0);
v1.f_height = INT64_C(0);
pyt_3 * v3 = (&(v1));
pyt_4 v4 = {0};
v4.f_first = ((pyt_7 *)NULL);
v4.f_last = ((pyt_7 *)NULL);
bool v5 = pyf_parse_separators(v3);
for (;;) {
py_nonnull(v3, "compiler/parse.pylos", 296);
pyt_34 v6 = ((*v3)).f_tokens;
py_nonnull(v3, "compiler/parse.pylos", 296);
int64_t v7 = py_index(((*v3)).f_i, (v6).len, "compiler/parse.pylos", 296);
int32_t v8 = ((v6).data[v7]).f_kind;
bool v9 = (v8) != (8);
if (!(v9)) break;
py_nonnull(v3, "compiler/parse.pylos", 297);
pyt_34 v10 = ((*v3)).f_tokens;
py_nonnull(v3, "compiler/parse.pylos", 297);
int64_t v11 = py_index(((*v3)).f_i, (v10).len, "compiler/parse.pylos", 297);
int64_t v12 = ((v10).data[v11]).f_start;
py_str v13 = pyf_parse_word(v3);
pyt_7 * v14 = ((pyt_7 *)NULL);
bool v15 = pyf_eat(v3, ((py_str){(const uint8_t *)"import", 6}));
if (v15) {
pyt_7 * v16 = pyf_node(a0, 0, v12);
v14 = v16;
pyt_7 * v17 = v14;
py_nonnull(v17, "compiler/parse.pylos", 302);
py_str v18 = pyf_parse_label(v3, ((py_str){(const uint8_t *)"import path", 11}));
((*v17)).f_name = v18;
}
else {
bool v19 = pyf_eat(v3, ((py_str){(const uint8_t *)"struct", 6}));
bool v20 = v19;
if (!v20) {
bool v21 = pyf_eat(v3, ((py_str){(const uint8_t *)"enum", 4}));
v20 = v21;
}
if (v20) {
pyt_7 * v22 = pyf_node(a0, 1, v12);
v14 = v22;
pyt_7 * v23 = v14;
py_nonnull(v23, "compiler/parse.pylos", 305);
py_str v24 = pyf_parse_name(v3);
((*v23)).f_name = v24;
bool v25 = py_str_eq(v13, ((py_str){(const uint8_t *)"struct", 6}));
if (v25) {
pyt_7 * v26 = v14;
py_nonnull(v26, "compiler/parse.pylos", 307);
pyt_7 * v27 = pyf_parse_parameters(v3);
((*v26)).f_d = v27;
}
pyf_parse_lines(v3);
pyf_expect(v3, ((py_str){(const uint8_t *)"{", 1}));
bool v28 = py_str_eq(v13, ((py_str){(const uint8_t *)"enum", 4}));
if (v28) {
pyt_7 * v29 = v14;
py_nonnull(v29, "compiler/parse.pylos", 312);
((*v29)).f_kind = 2;
pyt_7 * v30 = v14;
py_nonnull(v30, "compiler/parse.pylos", 313);
pyt_7 * v31 = pyf_parse_list(v3, ((py_str){(const uint8_t *)"}", 1}), 3);
((*v30)).f_a = v31;
}
else {
pyt_7 * v32 = v14;
py_nonnull(v32, "compiler/parse.pylos", 315);
pyt_7 * v33 = pyf_parse_list(v3, ((py_str){(const uint8_t *)"}", 1}), 4);
((*v32)).f_a = v33;
}
}
else {
bool v34 = pyf_eat(v3, ((py_str){(const uint8_t *)"const", 5}));
if (v34) {
pyt_7 * v35 = pyf_node(a0, 7, v12);
v14 = v35;
pyt_7 * v36 = v14;
pyf_parse_binding(v3, v36);
}
else {
bool v37 = pyf_eat(v3, ((py_str){(const uint8_t *)"test", 4}));
if (v37) {
pyt_7 * v38 = pyf_node(a0, 6, v12);
v14 = v38;
pyt_7 * v39 = v14;
py_nonnull(v39, "compiler/parse.pylos", 322);
py_str v40 = pyf_parse_label(v3, ((py_str){(const uint8_t *)"test name", 9}));
((*v39)).f_name = v40;
pyt_7 * v41 = v14;
py_nonnull(v41, "compiler/parse.pylos", 323);
pyt_7 * v42 = pyf_parse_block(v3);
((*v41)).f_c = v42;
}
else {
bool v43 = py_str_eq(v13, ((py_str){(const uint8_t *)"fn", 2}));
bool v44 = v43;
if (!v44) {
bool v45 = py_str_eq(v13, ((py_str){(const uint8_t *)"extern", 6}));
v44 = v45;
}
if (v44) {
pyt_7 * v46 = pyf_parse_function(v3);
v14 = v46;
}
else {
pyt_7 * v47 = pyf_parse_statement(v3);
v14 = v47;
}
}
}
}
}
pyt_7 * v48 = v14;
pyf_append_node((&(v4)), v48);
pyf_parse_finish(v3);
}
pyt_7 * v49 = (v4).f_first;
return v49;
}

static pyt_7 * pyf_parse_function(pyt_3 * a0) {
py_nonnull(a0, "compiler/parse.pylos", 336);
pyt_8 * v1 = ((*a0)).f_src;
py_nonnull(a0, "compiler/parse.pylos", 336);
pyt_34 v2 = ((*a0)).f_tokens;
py_nonnull(a0, "compiler/parse.pylos", 336);
int64_t v3 = py_index(((*a0)).f_i, (v2).len, "compiler/parse.pylos", 336);
int64_t v4 = ((v2).data[v3]).f_start;
pyt_7 * v5 = pyf_node(v1, 5, v4);
py_nonnull(v5, "compiler/parse.pylos", 337);
bool v6 = pyf_eat(a0, ((py_str){(const uint8_t *)"extern", 6}));
((*v5)).f_flag = v6;
pyf_expect(a0, ((py_str){(const uint8_t *)"fn", 2}));
py_nonnull(v5, "compiler/parse.pylos", 339);
py_str v7 = pyf_parse_name(a0);
((*v5)).f_name = v7;
bool v8 = pyf_eat(a0, ((py_str){(const uint8_t *)".", 1}));
if (v8) {
py_nonnull(v5, "compiler/parse.pylos", 341);
py_nonnull(a0, "compiler/parse.pylos", 341);
pyt_8 * v9 = ((*a0)).f_src;
py_nonnull(v9, "compiler/parse.pylos", 341);
pyt_10 * v10 = ((*v9)).f_mem;
py_nonnull(v5, "compiler/parse.pylos", 341);
py_str v11 = ((*v5)).f_name;
py_str v12 = pyf_parse_name(a0);
py_str v13 = pyf_cat3(v10, v11, ((py_str){(const uint8_t *)".", 1}), v12);
((*v5)).f_name = v13;
}
py_nonnull(v5, "compiler/parse.pylos", 343);
bool v14 = ((bool)!(((*v5)).f_flag));
if (v14) {
py_nonnull(v5, "compiler/parse.pylos", 344);
pyt_7 * v15 = pyf_parse_parameters(a0);
((*v5)).f_d = v15;
}
pyf_expect(a0, ((py_str){(const uint8_t *)"(", 1}));
py_nonnull(v5, "compiler/parse.pylos", 347);
pyt_7 * v16 = pyf_parse_list(a0, ((py_str){(const uint8_t *)")", 1}), 4);
((*v5)).f_a = v16;
bool v17 = pyf_eat(a0, ((py_str){(const uint8_t *)"->", 2}));
if (v17) {
pyf_parse_lines(a0);
py_nonnull(v5, "compiler/parse.pylos", 350);
pyt_7 * v18 = pyf_parse_type(a0);
((*v5)).f_b = v18;
}
py_nonnull(v5, "compiler/parse.pylos", 352);
if (((*v5)).f_flag) {
py_str v19 = pyf_parse_word(a0);
bool v20 = py_str_eq(v19, ((py_str){(const uint8_t *)"{", 1}));
bool v21 = v20;
if (!v21) {
py_str v22 = pyf_parse_word(a0);
bool v23 = py_str_eq(v22, ((py_str){(const uint8_t *)"=>", 2}));
v21 = v23;
}
if (v21) {
pyf_parse_error(a0, ((py_str){(const uint8_t *)"extern functions cannot have bodies", 35}));
}
return v5;
}
py_nonnull(a0, "compiler/parse.pylos", 358);
pyt_34 v24 = ((*a0)).f_tokens;
py_nonnull(a0, "compiler/parse.pylos", 358);
int64_t v25 = py_index(((*a0)).f_i, (v24).len, "compiler/parse.pylos", 358);
pyt_6 v26 = (v24).data[v25];
py_nonnull(v5, "compiler/parse.pylos", 359);
pyt_7 * v27 = ((*v5)).f_b;
bool v28 = (v27) == (((pyt_7 *)NULL));
bool v29 = v28;
if (v29) {
py_str v30 = pyf_parse_word(a0);
bool v31 = py_str_eq(v30, ((py_str){(const uint8_t *)":", 1}));
bool v32 = v31;
if (!v32) {
py_str v33 = pyf_parse_word(a0);
bool v34 = py_str_eq(v33, ((py_str){(const uint8_t *)"[", 1}));
v32 = v34;
}
bool v35 = v32;
if (!v35) {
py_str v36 = pyf_parse_word(a0);
bool v37 = py_str_eq(v36, ((py_str){(const uint8_t *)"\077", 1}));
v35 = v37;
}
bool v38 = v35;
if (!v38) {
py_str v39 = pyf_parse_word(a0);
bool v40 = py_str_eq(v39, ((py_str){(const uint8_t *)"*", 1}));
v38 = v40;
}
bool v41 = v38;
if (!v41) {
bool v42 = ((v26).f_kind) == (0);
bool v43 = v42;
if (v43) {
bool v44 = pyf_parse_keyword((v26).f_value);
bool v45 = ((bool)!(v44));
v43 = v45;
}
v41 = v43;
}
v29 = v41;
}
if (v29) {
pyf_parse_error(a0, ((py_str){(const uint8_t *)"write the result type after ->, as in fn f(x int) -> int", 56}));
}
pyf_parse_lines(a0);
bool v46 = pyf_eat(a0, ((py_str){(const uint8_t *)"=>", 2}));
if (v46) {
pyt_7 * v47 = pyf_parse_expr(a0);
py_nonnull(v5, "compiler/parse.pylos", 365);
py_nonnull(a0, "compiler/parse.pylos", 365);
pyt_8 * v48 = ((*a0)).f_src;
py_nonnull(v47, "compiler/parse.pylos", 365);
int64_t v49 = ((*v47)).f_at;
pyt_7 * v50 = pyf_node(v48, 17, v49);
((*v5)).f_c = v50;
py_nonnull(v5, "compiler/parse.pylos", 366);
pyt_7 * v51 = ((*v5)).f_c;
py_nonnull(v51, "compiler/parse.pylos", 366);
((*v51)).f_a = v47;
}
else {
py_nonnull(v5, "compiler/parse.pylos", 368);
pyt_7 * v52 = pyf_parse_block(a0);
((*v5)).f_c = v52;
}
return v5;
}

static pyt_7 * pyf_parse_block(pyt_3 * a0) {
pyf_parse_lines(a0);
pyf_expect(a0, ((py_str){(const uint8_t *)"{", 1}));
pyt_4 v1 = {0};
v1.f_first = ((pyt_7 *)NULL);
v1.f_last = ((pyt_7 *)NULL);
bool v2 = pyf_parse_separators(a0);
for (;;) {
bool v3 = pyf_eat(a0, ((py_str){(const uint8_t *)"}", 1}));
bool v4 = ((bool)!(v3));
if (!(v4)) break;
py_nonnull(a0, "compiler/parse.pylos", 379);
pyt_34 v5 = ((*a0)).f_tokens;
py_nonnull(a0, "compiler/parse.pylos", 379);
int64_t v6 = py_index(((*a0)).f_i, (v5).len, "compiler/parse.pylos", 379);
int32_t v7 = ((v5).data[v6]).f_kind;
bool v8 = (v7) == (8);
if (v8) {
pyf_parse_error(a0, ((py_str){(const uint8_t *)"expected '}' to close block", 27}));
}
pyt_7 * v9 = pyf_parse_statement(a0);
pyf_append_node((&(v1)), v9);
pyf_parse_finish(a0);
}
pyt_7 * v10 = (v1).f_first;
return v10;
}

static bool pyf_parse_assignment(py_str a0) {
bool v1 = py_str_eq(a0, ((py_str){(const uint8_t *)"=", 1}));
bool v2 = v1;
if (!v2) {
bool v3 = py_str_eq(a0, ((py_str){(const uint8_t *)"+=", 2}));
v2 = v3;
}
bool v4 = v2;
if (!v4) {
bool v5 = py_str_eq(a0, ((py_str){(const uint8_t *)"-=", 2}));
v4 = v5;
}
bool v6 = v4;
if (!v6) {
bool v7 = py_str_eq(a0, ((py_str){(const uint8_t *)"*=", 2}));
v6 = v7;
}
bool v8 = v6;
if (!v8) {
bool v9 = py_str_eq(a0, ((py_str){(const uint8_t *)"/=", 2}));
v8 = v9;
}
bool v10 = v8;
if (!v10) {
bool v11 = py_str_eq(a0, ((py_str){(const uint8_t *)"%=", 2}));
v10 = v11;
}
bool v12 = v10;
if (!v12) {
bool v13 = py_str_eq(a0, ((py_str){(const uint8_t *)"&=", 2}));
v12 = v13;
}
bool v14 = v12;
if (!v14) {
bool v15 = py_str_eq(a0, ((py_str){(const uint8_t *)"|=", 2}));
v14 = v15;
}
bool v16 = v14;
if (!v16) {
bool v17 = py_str_eq(a0, ((py_str){(const uint8_t *)"^=", 2}));
v16 = v17;
}
bool v18 = v16;
if (!v18) {
bool v19 = py_str_eq(a0, ((py_str){(const uint8_t *)"<<=", 3}));
v18 = v19;
}
bool v20 = v18;
if (!v20) {
bool v21 = py_str_eq(a0, ((py_str){(const uint8_t *)">>=", 3}));
v20 = v21;
}
return v20;
}

static void pyf_parse_unwrap(pyt_3 * a0, pyt_7 * a1) {
bool v1 = pyf_eat(a0, ((py_str){(const uint8_t *)"let", 3}));
if (v1) {
py_nonnull(a1, "compiler/parse.pylos", 394);
py_str v2 = pyf_parse_name(a0);
((*a1)).f_name = v2;
pyf_expect(a0, ((py_str){(const uint8_t *)"=", 1}));
}
}

static pyt_7 * pyf_parse_statement(pyt_3 * a0) {
pyf_parse_enter(a0);
py_nonnull(a0, "compiler/parse.pylos", 401);
pyt_34 v1 = ((*a0)).f_tokens;
py_nonnull(a0, "compiler/parse.pylos", 401);
int64_t v2 = py_index(((*a0)).f_i, (v1).len, "compiler/parse.pylos", 401);
pyt_6 v3 = (v1).data[v2];
py_nonnull(a0, "compiler/parse.pylos", 402);
pyt_8 * v4 = ((*a0)).f_src;
pyt_7 * v5 = pyf_node(v4, 16, (v3).f_start);
bool v6 = pyf_eat(a0, ((py_str){(const uint8_t *)"let", 3}));
bool v7 = v6;
if (!v7) {
bool v8 = pyf_eat(a0, ((py_str){(const uint8_t *)"var", 3}));
v7 = v8;
}
if (v7) {
py_nonnull(v5, "compiler/parse.pylos", 404);
((*v5)).f_kind = 13;
bool v9 = py_str_eq((v3).f_value, ((py_str){(const uint8_t *)"var", 3}));
if (v9) {
py_nonnull(v5, "compiler/parse.pylos", 406);
((*v5)).f_kind = 14;
}
pyf_parse_binding(a0, v5);
bool v10 = pyf_eat(a0, ((py_str){(const uint8_t *)"else", 4}));
if (v10) {
py_nonnull(v5, "compiler/parse.pylos", 410);
((*v5)).f_flag = true;
py_nonnull(v5, "compiler/parse.pylos", 411);
pyt_7 * v11 = pyf_parse_block(a0);
((*v5)).f_c = v11;
}
}
else {
bool v12 = ((v3).f_kind) == (0);
bool v13 = v12;
if (v13) {
py_nonnull(a0, "compiler/parse.pylos", 413);
pyt_34 v14 = ((*a0)).f_tokens;
py_nonnull(a0, "compiler/parse.pylos", 413);
int64_t v15 = ((*a0)).f_i;
int64_t v16 = (int64_t)(((uint64_t)(v15) + (uint64_t)(INT64_C(1))));
int64_t v17 = py_index(v16, (v14).len, "compiler/parse.pylos", 413);
int32_t v18 = ((v14).data[v17]).f_kind;
bool v19 = (v18) == (4);
v13 = v19;
}
bool v20 = v13;
if (v20) {
py_nonnull(a0, "compiler/parse.pylos", 413);
pyt_34 v21 = ((*a0)).f_tokens;
py_nonnull(a0, "compiler/parse.pylos", 413);
int64_t v22 = ((*a0)).f_i;
int64_t v23 = (int64_t)(((uint64_t)(v22) + (uint64_t)(INT64_C(1))));
int64_t v24 = py_index(v23, (v21).len, "compiler/parse.pylos", 413);
py_str v25 = ((v21).data[v24]).f_value;
bool v26 = py_str_eq(v25, ((py_str){(const uint8_t *)":=", 2}));
v20 = v26;
}
if (v20) {
py_nonnull(v5, "compiler/parse.pylos", 414);
((*v5)).f_kind = 14;
py_nonnull(v5, "compiler/parse.pylos", 415);
py_str v27 = pyf_parse_name(a0);
((*v5)).f_name = v27;
pyf_expect(a0, ((py_str){(const uint8_t *)":=", 2}));
py_nonnull(v5, "compiler/parse.pylos", 417);
pyt_7 * v28 = pyf_parse_expr(a0);
((*v5)).f_b = v28;
}
else {
bool v29 = pyf_eat(a0, ((py_str){(const uint8_t *)"return", 6}));
if (v29) {
py_nonnull(v5, "compiler/parse.pylos", 419);
((*v5)).f_kind = 17;
bool v30 = pyf_statement_end(a0);
bool v31 = ((bool)!(v30));
bool v32 = v31;
if (v32) {
py_str v33 = pyf_parse_word(a0);
bool v34 = !py_str_eq(v33, ((py_str){(const uint8_t *)",", 1}));
v32 = v34;
}
if (v32) {
py_nonnull(v5, "compiler/parse.pylos", 421);
pyt_7 * v35 = pyf_parse_expr(a0);
((*v5)).f_a = v35;
}
}
else {
bool v36 = pyf_eat(a0, ((py_str){(const uint8_t *)"defer", 5}));
if (v36) {
py_nonnull(v5, "compiler/parse.pylos", 424);
((*v5)).f_kind = 18;
py_nonnull(v5, "compiler/parse.pylos", 425);
pyt_7 * v37 = pyf_parse_expr(a0);
((*v5)).f_a = v37;
}
else {
bool v38 = pyf_eat(a0, ((py_str){(const uint8_t *)"break", 5}));
if (v38) {
py_nonnull(v5, "compiler/parse.pylos", 427);
((*v5)).f_kind = 25;
}
else {
bool v39 = pyf_eat(a0, ((py_str){(const uint8_t *)"continue", 8}));
if (v39) {
py_nonnull(v5, "compiler/parse.pylos", 429);
((*v5)).f_kind = 26;
}
else {
bool v40 = pyf_eat(a0, ((py_str){(const uint8_t *)"while", 5}));
if (v40) {
py_nonnull(v5, "compiler/parse.pylos", 431);
((*v5)).f_kind = 20;
pyf_parse_unwrap(a0, v5);
py_nonnull(v5, "compiler/parse.pylos", 433);
pyt_7 * v41 = pyf_parse_header(a0);
((*v5)).f_a = v41;
py_nonnull(v5, "compiler/parse.pylos", 434);
pyt_7 * v42 = pyf_parse_block(a0);
((*v5)).f_b = v42;
}
else {
bool v43 = pyf_eat(a0, ((py_str){(const uint8_t *)"if", 2}));
if (v43) {
py_nonnull(v5, "compiler/parse.pylos", 436);
((*v5)).f_kind = 19;
pyf_parse_unwrap(a0, v5);
py_nonnull(v5, "compiler/parse.pylos", 438);
pyt_7 * v44 = pyf_parse_header(a0);
((*v5)).f_a = v44;
py_nonnull(v5, "compiler/parse.pylos", 439);
pyt_7 * v45 = pyf_parse_block(a0);
((*v5)).f_b = v45;
py_nonnull(a0, "compiler/parse.pylos", 440);
int64_t v46 = ((*a0)).f_i;
pyf_parse_lines(a0);
bool v47 = pyf_eat(a0, ((py_str){(const uint8_t *)"else", 4}));
if (v47) {
pyf_parse_lines(a0);
py_str v48 = pyf_parse_word(a0);
bool v49 = py_str_eq(v48, ((py_str){(const uint8_t *)"if", 2}));
if (v49) {
py_nonnull(v5, "compiler/parse.pylos", 445);
pyt_7 * v50 = pyf_parse_statement(a0);
((*v5)).f_c = v50;
}
else {
py_nonnull(v5, "compiler/parse.pylos", 447);
pyt_7 * v51 = pyf_parse_block(a0);
((*v5)).f_c = v51;
}
}
else {
py_nonnull(a0, "compiler/parse.pylos", 450);
((*a0)).f_i = v46;
}
}
else {
bool v52 = pyf_eat(a0, ((py_str){(const uint8_t *)"match", 5}));
if (v52) {
py_nonnull(v5, "compiler/parse.pylos", 453);
((*v5)).f_kind = 21;
py_nonnull(v5, "compiler/parse.pylos", 454);
pyt_7 * v53 = pyf_parse_header(a0);
((*v5)).f_a = v53;
pyf_parse_lines(a0);
pyf_expect(a0, ((py_str){(const uint8_t *)"{", 1}));
py_nonnull(v5, "compiler/parse.pylos", 457);
pyt_7 * v54 = pyf_parse_list(a0, ((py_str){(const uint8_t *)"}", 1}), 22);
((*v5)).f_b = v54;
}
else {
bool v55 = pyf_eat(a0, ((py_str){(const uint8_t *)"for", 3}));
if (v55) {
py_nonnull(v5, "compiler/parse.pylos", 459);
py_str v56 = pyf_parse_name(a0);
((*v5)).f_name = v56;
pyf_expect(a0, ((py_str){(const uint8_t *)"in", 2}));
py_nonnull(v5, "compiler/parse.pylos", 461);
pyt_7 * v57 = pyf_parse_header(a0);
((*v5)).f_a = v57;
py_str v58 = pyf_parse_word(a0);
bool v59 = py_str_eq(v58, ((py_str){(const uint8_t *)"..", 2}));
bool v60 = v59;
if (!v60) {
py_str v61 = pyf_parse_word(a0);
bool v62 = py_str_eq(v61, ((py_str){(const uint8_t *)"..=", 3}));
v60 = v62;
}
if (v60) {
py_nonnull(v5, "compiler/parse.pylos", 463);
((*v5)).f_kind = 23;
py_nonnull(v5, "compiler/parse.pylos", 464);
py_str v63 = pyf_parse_word(a0);
bool v64 = py_str_eq(v63, ((py_str){(const uint8_t *)"..=", 3}));
((*v5)).f_flag = v64;
py_nonnull(a0, "compiler/parse.pylos", 465);
int64_t v65 = ((*a0)).f_i;
int64_t v66 = (int64_t)(((uint64_t)(v65) + (uint64_t)(INT64_C(1))));
((*a0)).f_i = v66;
py_nonnull(v5, "compiler/parse.pylos", 466);
pyt_7 * v67 = pyf_parse_header(a0);
((*v5)).f_b = v67;
bool v68 = pyf_eat(a0, ((py_str){(const uint8_t *)"by", 2}));
if (v68) {
py_nonnull(v5, "compiler/parse.pylos", 468);
pyt_7 * v69 = pyf_parse_header(a0);
((*v5)).f_c = v69;
}
py_nonnull(v5, "compiler/parse.pylos", 470);
pyt_7 * v70 = pyf_parse_block(a0);
((*v5)).f_d = v70;
}
else {
py_nonnull(v5, "compiler/parse.pylos", 472);
((*v5)).f_kind = 24;
py_nonnull(v5, "compiler/parse.pylos", 473);
pyt_7 * v71 = pyf_parse_block(a0);
((*v5)).f_b = v71;
}
}
else {
py_nonnull(v5, "compiler/parse.pylos", 476);
pyt_7 * v72 = pyf_parse_expr(a0);
((*v5)).f_a = v72;
py_str v73 = pyf_parse_word(a0);
bool v74 = pyf_parse_assignment(v73);
if (v74) {
py_nonnull(v5, "compiler/parse.pylos", 479);
((*v5)).f_kind = 15;
py_nonnull(v5, "compiler/parse.pylos", 480);
((*v5)).f_name = v73;
py_nonnull(a0, "compiler/parse.pylos", 481);
int64_t v75 = ((*a0)).f_i;
int64_t v76 = (int64_t)(((uint64_t)(v75) + (uint64_t)(INT64_C(1))));
((*a0)).f_i = v76;
py_nonnull(v5, "compiler/parse.pylos", 482);
pyt_7 * v77 = pyf_parse_expr(a0);
((*v5)).f_b = v77;
py_str v78 = pyf_parse_word(a0);
bool v79 = py_str_eq(v78, ((py_str){(const uint8_t *)"else", 4}));
if (v79) {
pyf_parse_error(a0, ((py_str){(const uint8_t *)"only let and var take an else block. Bind the value with let first, then assign it", 82}));
}
}
}
}
}
}
}
}
}
}
}
}
py_nonnull(a0, "compiler/parse.pylos", 488);
int64_t v80 = ((*a0)).f_depth;
int64_t v81 = (int64_t)(((uint64_t)(v80) - (uint64_t)(INT64_C(1))));
((*a0)).f_depth = v81;
return v5;
}

static pyt_7 * pyf_parse_expr(pyt_3 * a0) {
pyt_7 * v1 = pyf_pratt(a0, INT64_C(0), true);
py_nonnull(a0, "compiler/parse.pylos", 494);
pyt_34 v2 = ((*a0)).f_tokens;
py_nonnull(a0, "compiler/parse.pylos", 494);
int64_t v3 = ((*a0)).f_i;
py_nonnull(a0, "compiler/parse.pylos", 494);
pyt_34 v4 = ((*a0)).f_tokens;
py_nonnull(a0, "compiler/parse.pylos", 494);
int64_t v5 = py_index(((*a0)).f_i, (v4).len, "compiler/parse.pylos", 494);
int32_t v6 = ((v4).data[v5]).f_kind;
bool v7 = (v6) == (8);
int64_t v8;
do {
bool v9 = (v7) == (true);
if (v9) {
v8 = INT64_C(0);
break;
}
bool v10 = (v7) == (false);
if (v10) {
v8 = INT64_C(1);
break;
}
py_fail("compiler/parse.pylos", 494, "invalid match value");
} while (0);
int64_t v11 = (int64_t)(((uint64_t)(v3) + (uint64_t)(v8)));
int64_t v12 = py_index(v11, (v2).len, "compiler/parse.pylos", 494);
pyt_6 v13 = (v2).data[v12];
py_str v14 = pyf_parse_word(a0);
bool v15 = !py_str_eq(v14, ((py_str){(const uint8_t *)"else", 4}));
bool v16 = v15;
if (!v16) {
bool v17 = py_str_eq((v13).f_value, ((py_str){(const uint8_t *)"{", 1}));
v16 = v17;
}
bool v18 = v16;
if (!v18) {
bool v19 = ((v13).f_kind) == (5);
v18 = v19;
}
if (v18) {
return v1;
}
py_nonnull(a0, "compiler/parse.pylos", 501);
int64_t v20 = ((*a0)).f_i;
int64_t v21 = (int64_t)(((uint64_t)(v20) + (uint64_t)(INT64_C(1))));
((*a0)).f_i = v21;
py_nonnull(a0, "compiler/parse.pylos", 502);
pyt_8 * v22 = ((*a0)).f_src;
py_nonnull(v1, "compiler/parse.pylos", 502);
int64_t v23 = ((*v1)).f_at;
pyt_7 * v24 = pyf_node(v22, 50, v23);
py_nonnull(v24, "compiler/parse.pylos", 503);
((*v24)).f_a = v1;
py_nonnull(v24, "compiler/parse.pylos", 504);
pyt_7 * v25 = pyf_parse_expr(a0);
((*v24)).f_b = v25;
return v24;
}

static pyt_7 * pyf_parse_header(pyt_3 * a0) {
pyt_7 * v1 = pyf_pratt(a0, INT64_C(0), false);
return v1;
}

static int64_t pyf_parse_precedence(py_str a0) {
bool v1 = py_str_eq(a0, ((py_str){(const uint8_t *)"||", 2}));
if (v1) {
return INT64_C(1);
}
bool v2 = py_str_eq(a0, ((py_str){(const uint8_t *)"&&", 2}));
if (v2) {
return INT64_C(2);
}
bool v3 = py_str_eq(a0, ((py_str){(const uint8_t *)"|", 1}));
if (v3) {
return INT64_C(3);
}
bool v4 = py_str_eq(a0, ((py_str){(const uint8_t *)"^", 1}));
if (v4) {
return INT64_C(4);
}
bool v5 = py_str_eq(a0, ((py_str){(const uint8_t *)"&", 1}));
if (v5) {
return INT64_C(5);
}
bool v6 = py_str_eq(a0, ((py_str){(const uint8_t *)"==", 2}));
bool v7 = v6;
if (!v7) {
bool v8 = py_str_eq(a0, ((py_str){(const uint8_t *)"!=", 2}));
v7 = v8;
}
if (v7) {
return INT64_C(6);
}
bool v9 = py_str_eq(a0, ((py_str){(const uint8_t *)"<", 1}));
bool v10 = v9;
if (!v10) {
bool v11 = py_str_eq(a0, ((py_str){(const uint8_t *)"<=", 2}));
v10 = v11;
}
bool v12 = v10;
if (!v12) {
bool v13 = py_str_eq(a0, ((py_str){(const uint8_t *)">", 1}));
v12 = v13;
}
bool v14 = v12;
if (!v14) {
bool v15 = py_str_eq(a0, ((py_str){(const uint8_t *)">=", 2}));
v14 = v15;
}
if (v14) {
return INT64_C(7);
}
bool v16 = py_str_eq(a0, ((py_str){(const uint8_t *)"<<", 2}));
bool v17 = v16;
if (!v17) {
bool v18 = py_str_eq(a0, ((py_str){(const uint8_t *)">>", 2}));
v17 = v18;
}
if (v17) {
return INT64_C(8);
}
bool v19 = py_str_eq(a0, ((py_str){(const uint8_t *)"+", 1}));
bool v20 = v19;
if (!v20) {
bool v21 = py_str_eq(a0, ((py_str){(const uint8_t *)"-", 1}));
v20 = v21;
}
if (v20) {
return INT64_C(9);
}
bool v22 = py_str_eq(a0, ((py_str){(const uint8_t *)"*", 1}));
bool v23 = v22;
if (!v23) {
bool v24 = py_str_eq(a0, ((py_str){(const uint8_t *)"/", 1}));
v23 = v24;
}
bool v25 = v23;
if (!v25) {
bool v26 = py_str_eq(a0, ((py_str){(const uint8_t *)"%", 1}));
v25 = v26;
}
if (v25) {
return INT64_C(10);
}
return (-INT64_C(1));
}

static void pyf_parse_grow(pyt_3 * a0) {
py_nonnull(a0, "compiler/parse.pylos", 547);
int64_t v1 = ((*a0)).f_height;
int64_t v2 = (int64_t)(((uint64_t)(v1) + (uint64_t)(INT64_C(1))));
((*a0)).f_height = v2;
py_nonnull(a0, "compiler/parse.pylos", 548);
int64_t v3 = ((*a0)).f_height;
bool v4 = (v3) > (INT64_C(64));
if (v4) {
pyf_parse_error(a0, ((py_str){(const uint8_t *)"expression is too deeply nested", 31}));
}
}

static pyt_7 * pyf_pratt(pyt_3 * a0, int64_t a1, bool a2) {
pyf_parse_enter(a0);
pyf_parse_lines(a0);
py_nonnull(a0, "compiler/parse.pylos", 556);
int64_t v1 = ((*a0)).f_height;
py_nonnull(a0, "compiler/parse.pylos", 557);
((*a0)).f_height = INT64_C(0);
py_nonnull(a0, "compiler/parse.pylos", 558);
pyt_34 v2 = ((*a0)).f_tokens;
py_nonnull(a0, "compiler/parse.pylos", 558);
int64_t v3 = py_index(((*a0)).f_i, (v2).len, "compiler/parse.pylos", 558);
int64_t v4 = ((v2).data[v3]).f_start;
pyt_7 * v5 = pyf_parse_prefix(a0, a2);
pyf_parse_grow(a0);
for (;;) {
if (!(true)) break;
py_str v6 = pyf_parse_word(a0);
pyt_7 * v7 = ((pyt_7 *)NULL);
bool v8 = pyf_eat(a0, ((py_str){(const uint8_t *)".", 1}));
if (v8) {
pyf_parse_lines(a0);
py_nonnull(a0, "compiler/parse.pylos", 566);
pyt_8 * v9 = ((*a0)).f_src;
pyt_7 * v10 = pyf_node(v9, 37, v4);
v7 = v10;
pyt_7 * v11 = v7;
py_nonnull(v11, "compiler/parse.pylos", 567);
py_str v12 = pyf_parse_name(a0);
((*v11)).f_name = v12;
bool v13 = pyf_eat(a0, ((py_str){(const uint8_t *)"(", 1}));
if (v13) {
pyt_7 * v14 = v7;
py_nonnull(v14, "compiler/parse.pylos", 570);
((*v14)).f_kind = 36;
pyt_7 * v15 = v5;
py_nonnull(v15, "compiler/parse.pylos", 571);
pyt_7 * v16 = pyf_parse_list(a0, ((py_str){(const uint8_t *)")", 1}), 16);
((*v15)).f_next = v16;
}
}
else {
bool v17 = pyf_eat(a0, ((py_str){(const uint8_t *)"[", 1}));
if (v17) {
pyt_7 * v18 = pyf_parse_index(a0, v4);
v7 = v18;
}
else {
bool v19 = (a1) <= (INT64_C(11));
bool v20 = v19;
if (v20) {
bool v21 = pyf_eat(a0, ((py_str){(const uint8_t *)"as", 2}));
v20 = v21;
}
if (v20) {
pyf_parse_lines(a0);
py_nonnull(a0, "compiler/parse.pylos", 577);
pyt_8 * v22 = ((*a0)).f_src;
pyt_7 * v23 = pyf_node(v22, 40, v4);
v7 = v23;
pyt_7 * v24 = v7;
py_nonnull(v24, "compiler/parse.pylos", 578);
pyt_7 * v25 = pyf_parse_type(a0);
((*v24)).f_b = v25;
}
else {
py_str v26 = v6;
bool v27 = py_str_eq(v26, ((py_str){(const uint8_t *)"or", 2}));
if (v27) {
v6 = ((py_str){(const uint8_t *)"||", 2});
}
py_str v28 = v6;
bool v29 = py_str_eq(v28, ((py_str){(const uint8_t *)"and", 3}));
if (v29) {
v6 = ((py_str){(const uint8_t *)"&&", 2});
}
py_str v30 = v6;
int64_t v31 = pyf_parse_precedence(v30);
bool v32 = (v31) < (a1);
if (v32) {
break;
}
py_nonnull(a0, "compiler/parse.pylos", 590);
int64_t v33 = ((*a0)).f_i;
int64_t v34 = (int64_t)(((uint64_t)(v33) + (uint64_t)(INT64_C(1))));
((*a0)).f_i = v34;
py_str v35 = v6;
bool v36 = py_str_eq(v35, ((py_str){(const uint8_t *)"+", 1}));
bool v37 = v36;
if (!v37) {
py_str v38 = v6;
bool v39 = py_str_eq(v38, ((py_str){(const uint8_t *)"-", 1}));
v37 = v39;
}
bool v40 = v37;
if (v40) {
py_str v41 = pyf_parse_word(a0);
bool v42 = py_str_eq(v41, v6);
v40 = v42;
}
bool v43 = v40;
if (v43) {
py_nonnull(a0, "compiler/parse.pylos", 591);
pyt_34 v44 = ((*a0)).f_tokens;
py_nonnull(a0, "compiler/parse.pylos", 591);
int64_t v45 = py_index(((*a0)).f_i, (v44).len, "compiler/parse.pylos", 591);
int64_t v46 = ((v44).data[v45]).f_start;
py_nonnull(a0, "compiler/parse.pylos", 591);
pyt_34 v47 = ((*a0)).f_tokens;
py_nonnull(a0, "compiler/parse.pylos", 591);
int64_t v48 = ((*a0)).f_i;
int64_t v49 = (int64_t)(((uint64_t)(v48) - (uint64_t)(INT64_C(1))));
int64_t v50 = py_index(v49, (v47).len, "compiler/parse.pylos", 591);
int64_t v51 = ((v47).data[v50]).f_start;
int64_t v52 = (int64_t)(((uint64_t)(v51) + (uint64_t)(INT64_C(1))));
bool v53 = (v46) == (v52);
v43 = v53;
}
if (v43) {
py_nonnull(a0, "compiler/parse.pylos", 592);
pyt_34 v54 = ((*a0)).f_tokens;
py_nonnull(a0, "compiler/parse.pylos", 592);
int64_t v55 = ((*a0)).f_i;
int64_t v56 = (int64_t)(((uint64_t)(v55) + (uint64_t)(INT64_C(1))));
int64_t v57 = py_index(v56, (v54).len, "compiler/parse.pylos", 592);
pyt_6 v58 = (v54).data[v57];
bool v59 = ((v58).f_kind) == (5);
bool v60 = v59;
if (!v60) {
bool v61 = ((v58).f_kind) == (8);
v60 = v61;
}
bool v62 = v60;
if (!v62) {
bool v63 = py_str_eq((v58).f_value, ((py_str){(const uint8_t *)"}", 1}));
v62 = v63;
}
if (v62) {
py_nonnull(a0, "compiler/parse.pylos", 594);
pyt_8 * v64 = ((*a0)).f_src;
py_nonnull(v64, "compiler/parse.pylos", 594);
pyt_10 * v65 = ((*v64)).f_mem;
py_str v66 = v6;
py_str v67 = v6;
py_nonnull(a0, "compiler/parse.pylos", 594);
pyt_8 * v68 = ((*a0)).f_src;
py_nonnull(v68, "compiler/parse.pylos", 594);
pyt_10 * v69 = ((*v68)).f_mem;
py_str v70 = v6;
py_str v71 = pyf_cat3(v69, ((py_str){(const uint8_t *)". Write ", 8}), v70, ((py_str){(const uint8_t *)"= 1", 3}));
py_str v72 = pyf_cat4(v65, ((py_str){(const uint8_t *)"there is no ", 12}), v66, v67, v71);
pyf_parse_error(a0, v72);
}
}
py_nonnull(a0, "compiler/parse.pylos", 597);
pyt_8 * v73 = ((*a0)).f_src;
pyt_7 * v74 = pyf_node(v73, 34, v4);
v7 = v74;
pyt_7 * v75 = v7;
py_nonnull(v75, "compiler/parse.pylos", 598);
((*v75)).f_name = v6;
pyt_7 * v76 = v7;
py_nonnull(v76, "compiler/parse.pylos", 599);
int64_t v77 = (int64_t)(((uint64_t)(v31) + (uint64_t)(INT64_C(1))));
pyt_7 * v78 = pyf_pratt(a0, v77, a2);
((*v76)).f_b = v78;
}
}
}
pyt_7 * v79 = v7;
py_nonnull(v79, "compiler/parse.pylos", 601);
((*v79)).f_a = v5;
v5 = v7;
pyf_parse_grow(a0);
}
py_nonnull(a0, "compiler/parse.pylos", 605);
bool v80 = (v1) > (((*a0)).f_height);
if (v80) {
py_nonnull(a0, "compiler/parse.pylos", 606);
((*a0)).f_height = v1;
}
py_nonnull(a0, "compiler/parse.pylos", 608);
int64_t v81 = ((*a0)).f_depth;
int64_t v82 = (int64_t)(((uint64_t)(v81) - (uint64_t)(INT64_C(1))));
((*a0)).f_depth = v82;
pyt_7 * v83 = v5;
return v83;
}

static pyt_7 * pyf_parse_prefix(pyt_3 * a0, bool a1) {
py_nonnull(a0, "compiler/parse.pylos", 613);
pyt_34 v1 = ((*a0)).f_tokens;
py_nonnull(a0, "compiler/parse.pylos", 613);
int64_t v2 = py_index(((*a0)).f_i, (v1).len, "compiler/parse.pylos", 613);
pyt_6 v3 = (v1).data[v2];
bool v4 = pyf_eat(a0, ((py_str){(const uint8_t *)"(", 1}));
if (v4) {
pyt_7 * v5 = pyf_parse_expr(a0);
py_str v6 = pyf_parse_word(a0);
bool v7 = py_str_eq(v6, ((py_str){(const uint8_t *)",", 1}));
if (v7) {
pyf_parse_error(a0, ((py_str){(const uint8_t *)"there are no tuples. Use a struct", 33}));
}
pyf_expect(a0, ((py_str){(const uint8_t *)")", 1}));
return v5;
}
py_nonnull(a0, "compiler/parse.pylos", 622);
pyt_8 * v8 = ((*a0)).f_src;
pyt_7 * v9 = pyf_node(v8, 32, (v3).f_start);
py_str v10 = (v3).f_value;
bool v11 = ((v3).f_kind) == (1);
if (v11) {
py_nonnull(a0, "compiler/parse.pylos", 625);
int64_t v12 = ((*a0)).f_i;
int64_t v13 = (int64_t)(((uint64_t)(v12) + (uint64_t)(INT64_C(1))));
((*a0)).f_i = v13;
py_nonnull(v9, "compiler/parse.pylos", 626);
((*v9)).f_kind = 27;
py_nonnull(v9, "compiler/parse.pylos", 627);
((*v9)).f_number = (v3).f_number;
}
else {
bool v14 = ((v3).f_kind) == (2);
bool v15 = v14;
if (!v15) {
bool v16 = ((v3).f_kind) == (3);
v15 = v16;
}
if (v15) {
py_nonnull(a0, "compiler/parse.pylos", 629);
int64_t v17 = ((*a0)).f_i;
int64_t v18 = (int64_t)(((uint64_t)(v17) + (uint64_t)(INT64_C(1))));
((*a0)).f_i = v18;
py_nonnull(v9, "compiler/parse.pylos", 630);
((*v9)).f_kind = 29;
bool v19 = ((v3).f_kind) == (2);
if (v19) {
py_nonnull(v9, "compiler/parse.pylos", 632);
((*v9)).f_kind = 28;
}
py_nonnull(v9, "compiler/parse.pylos", 634);
((*v9)).f_name = v10;
}
else {
bool v20 = pyf_eat(a0, ((py_str){(const uint8_t *)"[", 1}));
if (v20) {
pyf_parse_array(a0, v9);
}
else {
bool v21 = py_str_eq(v10, ((py_str){(const uint8_t *)"-", 1}));
bool v22 = v21;
if (!v22) {
bool v23 = py_str_eq(v10, ((py_str){(const uint8_t *)"+", 1}));
v22 = v23;
}
bool v24 = v22;
if (!v24) {
bool v25 = py_str_eq(v10, ((py_str){(const uint8_t *)"!", 1}));
v24 = v25;
}
bool v26 = v24;
if (!v26) {
bool v27 = py_str_eq(v10, ((py_str){(const uint8_t *)"~", 1}));
v26 = v27;
}
bool v28 = v26;
if (!v28) {
bool v29 = py_str_eq(v10, ((py_str){(const uint8_t *)"&", 1}));
v28 = v29;
}
bool v30 = v28;
if (!v30) {
bool v31 = py_str_eq(v10, ((py_str){(const uint8_t *)"*", 1}));
v30 = v31;
}
bool v32 = v30;
if (!v32) {
bool v33 = py_str_eq(v10, ((py_str){(const uint8_t *)"not", 3}));
v32 = v33;
}
if (v32) {
py_nonnull(a0, "compiler/parse.pylos", 638);
int64_t v34 = ((*a0)).f_i;
int64_t v35 = (int64_t)(((uint64_t)(v34) + (uint64_t)(INT64_C(1))));
((*a0)).f_i = v35;
py_nonnull(v9, "compiler/parse.pylos", 639);
((*v9)).f_kind = 33;
py_nonnull(v9, "compiler/parse.pylos", 640);
((*v9)).f_name = v10;
bool v36 = py_str_eq(v10, ((py_str){(const uint8_t *)"not", 3}));
if (v36) {
py_nonnull(v9, "compiler/parse.pylos", 642);
((*v9)).f_name = ((py_str){(const uint8_t *)"!", 1});
}
py_nonnull(v9, "compiler/parse.pylos", 644);
pyt_7 * v37 = pyf_pratt(a0, INT64_C(12), a1);
((*v9)).f_a = v37;
}
else {
bool v38 = ((v3).f_kind) != (0);
if (v38) {
pyf_parse_error(a0, ((py_str){(const uint8_t *)"expected an expression", 22}));
}
else {
bool v39 = py_str_eq(v10, ((py_str){(const uint8_t *)"if", 2}));
if (v39) {
pyf_parse_error(a0, ((py_str){(const uint8_t *)"if is a statement, not a value. Use match cond { true => a, false => b }", 72}));
}
else {
bool v40 = pyf_eat(a0, ((py_str){(const uint8_t *)"true", 4}));
bool v41 = v40;
if (!v41) {
bool v42 = pyf_eat(a0, ((py_str){(const uint8_t *)"false", 5}));
v41 = v42;
}
if (v41) {
py_nonnull(v9, "compiler/parse.pylos", 650);
((*v9)).f_kind = 30;
py_nonnull(v9, "compiler/parse.pylos", 651);
bool v43 = py_str_eq(v10, ((py_str){(const uint8_t *)"true", 4}));
((*v9)).f_flag = v43;
}
else {
bool v44 = pyf_eat(a0, ((py_str){(const uint8_t *)"null", 4}));
if (v44) {
py_nonnull(v9, "compiler/parse.pylos", 653);
((*v9)).f_kind = 31;
}
else {
bool v45 = pyf_eat(a0, ((py_str){(const uint8_t *)"match", 5}));
if (v45) {
py_nonnull(v9, "compiler/parse.pylos", 655);
((*v9)).f_kind = 45;
py_nonnull(v9, "compiler/parse.pylos", 656);
pyt_7 * v46 = pyf_parse_header(a0);
((*v9)).f_a = v46;
pyf_parse_lines(a0);
pyf_expect(a0, ((py_str){(const uint8_t *)"{", 1}));
py_nonnull(v9, "compiler/parse.pylos", 659);
pyt_7 * v47 = pyf_parse_list(a0, ((py_str){(const uint8_t *)"}", 1}), 46);
((*v9)).f_b = v47;
}
else {
bool v48 = pyf_eat(a0, ((py_str){(const uint8_t *)"spawn", 5}));
if (v48) {
pyt_7 * v49 = pyf_pratt(a0, INT64_C(12), false);
py_nonnull(v49, "compiler/parse.pylos", 663);
int32_t v50 = ((*v49)).f_kind;
bool v51 = (v50) != (35);
bool v52 = v51;
if (v52) {
py_nonnull(v49, "compiler/parse.pylos", 663);
int32_t v53 = ((*v49)).f_kind;
bool v54 = (v53) != (36);
v52 = v54;
}
if (v52) {
pyf_parse_error(a0, ((py_str){(const uint8_t *)"expected '('", 12}));
}
py_nonnull(v49, "compiler/parse.pylos", 666);
py_nonnull(v9, "compiler/parse.pylos", 666);
((*v49)).f_at = ((*v9)).f_at;
py_nonnull(v49, "compiler/parse.pylos", 667);
int32_t v55 = ((*v49)).f_kind;
bool v56 = (v55) == (35);
if (v56) {
py_nonnull(v49, "compiler/parse.pylos", 668);
((*v49)).f_kind = 49;
return v49;
}
py_nonnull(v9, "compiler/parse.pylos", 671);
((*v9)).f_kind = 49;
py_nonnull(v9, "compiler/parse.pylos", 672);
((*v9)).f_flag = true;
py_nonnull(v9, "compiler/parse.pylos", 673);
((*v9)).f_a = v49;
}
else {
bool v57 = pyf_eat(a0, ((py_str){(const uint8_t *)"alloc", 5}));
if (v57) {
py_nonnull(v9, "compiler/parse.pylos", 675);
((*v9)).f_kind = 47;
pyf_expect(a0, ((py_str){(const uint8_t *)"(", 1}));
py_nonnull(v9, "compiler/parse.pylos", 677);
pyt_7 * v58 = pyf_parse_type(a0);
((*v9)).f_a = v58;
pyf_expect(a0, ((py_str){(const uint8_t *)",", 1}));
py_nonnull(v9, "compiler/parse.pylos", 679);
pyt_7 * v59 = pyf_parse_expr(a0);
((*v9)).f_b = v59;
bool v60 = pyf_eat(a0, ((py_str){(const uint8_t *)",", 1}));
pyf_expect(a0, ((py_str){(const uint8_t *)")", 1}));
}
else {
bool v61 = pyf_eat(a0, ((py_str){(const uint8_t *)"sizeof", 6}));
if (v61) {
py_nonnull(v9, "compiler/parse.pylos", 683);
((*v9)).f_kind = 48;
pyf_expect(a0, ((py_str){(const uint8_t *)"(", 1}));
py_nonnull(v9, "compiler/parse.pylos", 685);
pyt_7 * v62 = pyf_parse_type(a0);
((*v9)).f_a = v62;
pyf_expect(a0, ((py_str){(const uint8_t *)")", 1}));
}
else {
py_nonnull(v9, "compiler/parse.pylos", 688);
py_str v63 = pyf_parse_name(a0);
((*v9)).f_name = v63;
bool v64 = pyf_eat(a0, ((py_str){(const uint8_t *)"(", 1}));
if (v64) {
py_nonnull(v9, "compiler/parse.pylos", 690);
((*v9)).f_kind = 35;
py_nonnull(v9, "compiler/parse.pylos", 691);
pyt_7 * v65 = pyf_parse_list(a0, ((py_str){(const uint8_t *)")", 1}), 16);
((*v9)).f_a = v65;
}
else {
py_nonnull(a0, "compiler/parse.pylos", 692);
pyt_34 v66 = ((*a0)).f_tokens;
py_nonnull(a0, "compiler/parse.pylos", 692);
int64_t v67 = py_index(((*a0)).f_i, (v66).len, "compiler/parse.pylos", 692);
int32_t v68 = ((v66).data[v67]).f_kind;
bool v69 = (v68) == (3);
if (v69) {
pyf_parse_error(a0, ((py_str){(const uint8_t *)"strings have no prefixes or interpolation. Pass several values to print", 71}));
}
else {
bool v70 = a1;
if (v70) {
bool v71 = pyf_eat(a0, ((py_str){(const uint8_t *)"{", 1}));
v70 = v71;
}
if (v70) {
py_nonnull(v9, "compiler/parse.pylos", 695);
((*v9)).f_kind = 43;
py_nonnull(v9, "compiler/parse.pylos", 696);
pyt_7 * v72 = pyf_parse_list(a0, ((py_str){(const uint8_t *)"}", 1}), 44);
((*v9)).f_a = v72;
}
}
}
}
}
}
}
}
}
}
}
}
}
}
}
return v9;
}

static void pyf_parse_array(pyt_3 * a0, pyt_7 * a1) {
py_nonnull(a1, "compiler/parse.pylos", 703);
((*a1)).f_kind = 41;
bool v1 = pyf_eat(a0, ((py_str){(const uint8_t *)"]", 1}));
if (v1) {
return;
}
py_nonnull(a1, "compiler/parse.pylos", 707);
pyt_7 * v2 = pyf_parse_expr(a0);
((*a1)).f_a = v2;
bool v3 = pyf_eat(a0, ((py_str){(const uint8_t *)";", 1}));
if (v3) {
py_nonnull(a1, "compiler/parse.pylos", 709);
((*a1)).f_kind = 42;
py_nonnull(a1, "compiler/parse.pylos", 710);
uint64_t v4 = pyf_parse_length(a0);
((*a1)).f_number = v4;
pyf_expect(a0, ((py_str){(const uint8_t *)"]", 1}));
return;
}
py_nonnull(a1, "compiler/parse.pylos", 714);
pyt_7 * v5 = ((*a1)).f_a;
for (;;) {
bool v6 = pyf_eat(a0, ((py_str){(const uint8_t *)"]", 1}));
bool v7 = ((bool)!(v6));
if (!(v7)) break;
pyf_expect(a0, ((py_str){(const uint8_t *)",", 1}));
bool v8 = pyf_eat(a0, ((py_str){(const uint8_t *)"]", 1}));
if (v8) {
break;
}
pyt_7 * v9 = v5;
py_nonnull(v9, "compiler/parse.pylos", 720);
pyt_7 * v10 = pyf_parse_expr(a0);
((*v9)).f_next = v10;
pyt_7 * v11 = v5;
py_nonnull(v11, "compiler/parse.pylos", 721);
v5 = ((*v11)).f_next;
}
}

static pyt_7 * pyf_parse_index(pyt_3 * a0, int64_t a1) {
py_nonnull(a0, "compiler/parse.pylos", 726);
pyt_8 * v1 = ((*a0)).f_src;
pyt_7 * v2 = pyf_node(v1, 38, a1);
py_str v3 = pyf_parse_word(a0);
bool v4 = !py_str_eq(v3, ((py_str){(const uint8_t *)"..", 2}));
if (v4) {
py_nonnull(v2, "compiler/parse.pylos", 728);
pyt_7 * v5 = pyf_parse_expr(a0);
((*v2)).f_b = v5;
}
bool v6 = pyf_eat(a0, ((py_str){(const uint8_t *)"..", 2}));
if (v6) {
py_nonnull(v2, "compiler/parse.pylos", 731);
((*v2)).f_kind = 39;
py_str v7 = pyf_parse_word(a0);
bool v8 = !py_str_eq(v7, ((py_str){(const uint8_t *)"]", 1}));
if (v8) {
py_nonnull(v2, "compiler/parse.pylos", 733);
pyt_7 * v9 = pyf_parse_expr(a0);
((*v2)).f_c = v9;
}
}
else {
py_str v10 = pyf_parse_word(a0);
bool v11 = py_str_eq(v10, ((py_str){(const uint8_t *)"..=", 3}));
if (v11) {
pyf_parse_error(a0, ((py_str){(const uint8_t *)"slices use an exclusive '..' upper bound", 40}));
}
}
pyf_expect(a0, ((py_str){(const uint8_t *)"]", 1}));
return v2;
}

static pyt_34 pyf_lex(pyt_8 * a0) {
pyt_5 v1 = {0};
v1.f_src = a0;
py_nonnull(a0, "compiler/lex.pylos", 12);
v1.f_s = ((*a0)).f_text;
v1.f_i = INT64_C(0);
pyt_34 v2 = (pyt_34){py_alloc(sizeof(pyt_6), INT64_C(128), "compiler/lex.pylos", 13), INT64_C(128)};
int64_t v3 = INT64_C(0);
for (;;) {
if (!(true)) break;
int64_t v4 = v3;
pyt_34 v5 = v2;
int64_t v6 = (v5).len;
bool v7 = (v4) == (v6);
if (v7) {
int64_t v8 = v3;
int64_t v9 = (int64_t)(((uint64_t)(v8) * (uint64_t)(INT64_C(2))));
pyt_34 v10 = (pyt_34){py_alloc(sizeof(pyt_6), v9, "compiler/lex.pylos", 17), v9};
pyt_6 * v11 = (v10).data;
uint8_t * v12 = ((uint8_t *)(v11));
pyt_34 v13 = v2;
pyt_6 * v14 = (v13).data;
uint8_t * v15 = ((uint8_t *)(v14));
int64_t v16 = v3;
int64_t v17 = (int64_t)(((uint64_t)(v16) * (uint64_t)(((int64_t)sizeof(pyt_6)))));
uint64_t v18 = ((uint64_t)(v17));
uint8_t * v19 = pyf_memcpy(v12, v15, v18);
pyt_34 v20 = v2;
free((void *)(v20).data);
v2 = v10;
}
pyt_6 v21 = pyf_lex_next((&(v1)));
pyt_34 v22 = v2;
int64_t v23 = py_index(v3, (v22).len, "compiler/lex.pylos", 23);
(v22).data[v23] = v21;
int64_t v24 = v3;
int64_t v25 = (int64_t)(((uint64_t)(v24) + (uint64_t)(INT64_C(1))));
v3 = v25;
bool v26 = ((v21).f_kind) == (8);
if (v26) {
break;
}
}
int64_t v27 = v3;
int64_t v28 = (int64_t)(((uint64_t)(v27) * (uint64_t)(((int64_t)sizeof(pyt_6)))));
py_nonnull(a0, "compiler/lex.pylos", 30);
pyt_10 * v29 = ((*a0)).f_mem;
uint8_t * v30 = pyf_take(v29, v28);
pyt_34 v31 = v2;
pyt_6 * v32 = (v31).data;
uint8_t * v33 = ((uint8_t *)(v32));
uint64_t v34 = ((uint64_t)(v28));
uint8_t * v35 = pyf_memcpy(v30, v33, v34);
pyt_34 v36 = v2;
free((void *)(v36).data);
pyt_6 * v37 = ((pyt_6 *)(v30));
int64_t v38 = v3;
if (v38 < 0 || (v38 && !(v37))) py_fail("compiler/lex.pylos", 33, "invalid view");
pyt_34 v39 = (pyt_34){v37, v38};
return v39;
}

static uint8_t pyf_lex_peek(pyt_5 * a0, int64_t a1) {
py_nonnull(a0, "compiler/lex.pylos", 37);
int64_t v1 = ((*a0)).f_i;
int64_t v2 = (int64_t)(((uint64_t)(v1) + (uint64_t)(a1)));
py_nonnull(a0, "compiler/lex.pylos", 38);
py_str v3 = ((*a0)).f_s;
int64_t v4 = (v3).len;
bool v5 = (v2) >= (v4);
if (v5) {
return UINT64_C(0);
}
py_nonnull(a0, "compiler/lex.pylos", 41);
py_str v6 = ((*a0)).f_s;
int64_t v7 = py_index(v2, (v6).len, "compiler/lex.pylos", 41);
uint8_t v8 = (v6).data[v7];
return v8;
}

static bool pyf_lex_alpha(uint8_t a0) {
bool v1 = (a0) == (UINT64_C(95));
bool v2 = v1;
if (!v2) {
bool v3 = (a0) >= (UINT64_C(97));
bool v4 = v3;
if (v4) {
bool v5 = (a0) <= (UINT64_C(122));
v4 = v5;
}
v2 = v4;
}
bool v6 = v2;
if (!v6) {
bool v7 = (a0) >= (UINT64_C(65));
bool v8 = v7;
if (v8) {
bool v9 = (a0) <= (UINT64_C(90));
v8 = v9;
}
v6 = v8;
}
return v6;
}

static bool pyf_lex_decimal(uint8_t a0) {
bool v1 = (a0) >= (UINT64_C(48));
bool v2 = v1;
if (v2) {
bool v3 = (a0) <= (UINT64_C(57));
v2 = v3;
}
return v2;
}

static pyt_6 pyf_lex_next(pyt_5 * a0) {
py_nonnull(a0, "compiler/lex.pylos", 50);
py_str v1 = ((*a0)).f_s;
for (;;) {
py_nonnull(a0, "compiler/lex.pylos", 51);
int64_t v2 = ((*a0)).f_i;
int64_t v3 = (v1).len;
bool v4 = (v2) < (v3);
if (!(v4)) break;
py_nonnull(a0, "compiler/lex.pylos", 52);
int64_t v5 = py_index(((*a0)).f_i, (v1).len, "compiler/lex.pylos", 52);
uint8_t v6 = (v1).data[v5];
bool v7 = (v6) != (UINT64_C(32));
bool v8 = v7;
if (v8) {
bool v9 = (v6) != (UINT64_C(9));
v8 = v9;
}
bool v10 = v8;
if (v10) {
bool v11 = (v6) != (UINT64_C(11));
v10 = v11;
}
bool v12 = v10;
if (v12) {
bool v13 = (v6) != (UINT64_C(12));
v12 = v13;
}
if (v12) {
break;
}
py_nonnull(a0, "compiler/lex.pylos", 56);
int64_t v14 = ((*a0)).f_i;
int64_t v15 = (int64_t)(((uint64_t)(v14) + (uint64_t)(INT64_C(1))));
((*a0)).f_i = v15;
}
py_nonnull(a0, "compiler/lex.pylos", 58);
int64_t v16 = ((*a0)).f_i;
pyt_6 v17 = {0};
v17.f_kind = 8;
v17.f_start = v16;
v17.f_end = v16;
v17.f_value = ((py_str){NULL, 0});
v17.f_number = UINT64_C(0);
int64_t v18 = (v1).len;
bool v19 = (v16) == (v18);
if (v19) {
pyt_6 v20 = v17;
return v20;
}
int64_t v21 = py_index(v16, (v1).len, "compiler/lex.pylos", 63);
uint8_t v22 = (v1).data[v21];
uint8_t v23 = pyf_lex_peek(a0, INT64_C(1));
py_nonnull(a0, "compiler/lex.pylos", 65);
int64_t v24 = ((*a0)).f_i;
int64_t v25 = (int64_t)(((uint64_t)(v24) + (uint64_t)(INT64_C(1))));
((*a0)).f_i = v25;
bool v26 = (v22) == (UINT64_C(10));
bool v27 = v26;
if (!v27) {
bool v28 = (v22) == (UINT64_C(13));
v27 = v28;
}
if (v27) {
bool v29 = (v22) == (UINT64_C(13));
bool v30 = v29;
if (v30) {
bool v31 = (v23) == (UINT64_C(10));
v30 = v31;
}
if (v30) {
py_nonnull(a0, "compiler/lex.pylos", 68);
int64_t v32 = ((*a0)).f_i;
int64_t v33 = (int64_t)(((uint64_t)(v32) + (uint64_t)(INT64_C(1))));
((*a0)).f_i = v33;
}
(v17).f_kind = 5;
}
else {
bool v34 = (v22) == (UINT64_C(47));
bool v35 = v34;
if (v35) {
bool v36 = (v23) == (UINT64_C(47));
v35 = v36;
}
bool v37 = v35;
if (!v37) {
bool v38 = (v16) == (INT64_C(0));
bool v39 = v38;
if (v39) {
bool v40 = (v22) == (UINT64_C(35));
v39 = v40;
}
bool v41 = v39;
if (v41) {
bool v42 = (v23) == (UINT64_C(33));
v41 = v42;
}
v37 = v41;
}
if (v37) {
for (;;) {
py_nonnull(a0, "compiler/lex.pylos", 72);
int64_t v43 = ((*a0)).f_i;
int64_t v44 = (v1).len;
bool v45 = (v43) < (v44);
bool v46 = v45;
if (v46) {
py_nonnull(a0, "compiler/lex.pylos", 72);
int64_t v47 = py_index(((*a0)).f_i, (v1).len, "compiler/lex.pylos", 72);
uint8_t v48 = (v1).data[v47];
bool v49 = (v48) != (UINT64_C(10));
v46 = v49;
}
bool v50 = v46;
if (v50) {
py_nonnull(a0, "compiler/lex.pylos", 72);
int64_t v51 = py_index(((*a0)).f_i, (v1).len, "compiler/lex.pylos", 72);
uint8_t v52 = (v1).data[v51];
bool v53 = (v52) != (UINT64_C(13));
v50 = v53;
}
if (!(v50)) break;
py_nonnull(a0, "compiler/lex.pylos", 73);
int64_t v54 = ((*a0)).f_i;
int64_t v55 = (int64_t)(((uint64_t)(v54) + (uint64_t)(INT64_C(1))));
((*a0)).f_i = v55;
}
(v17).f_kind = 6;
}
else {
bool v56 = (v22) == (UINT64_C(47));
bool v57 = v56;
if (v57) {
bool v58 = (v23) == (UINT64_C(42));
v57 = v58;
}
if (v57) {
py_nonnull(a0, "compiler/lex.pylos", 77);
int64_t v59 = ((*a0)).f_i;
int64_t v60 = (int64_t)(((uint64_t)(v59) + (uint64_t)(INT64_C(1))));
((*a0)).f_i = v60;
int64_t v61 = INT64_C(1);
for (;;) {
int64_t v62 = v61;
bool v63 = (v62) > (INT64_C(0));
if (!(v63)) break;
py_nonnull(a0, "compiler/lex.pylos", 80);
int64_t v64 = ((*a0)).f_i;
int64_t v65 = (v1).len;
bool v66 = (v64) == (v65);
if (v66) {
py_nonnull(a0, "compiler/lex.pylos", 81);
pyt_8 * v67 = ((*a0)).f_src;
pyf_fail(v67, v16, ((py_str){(const uint8_t *)"unterminated block comment", 26}));
}
py_nonnull(a0, "compiler/lex.pylos", 83);
int64_t v68 = py_index(((*a0)).f_i, (v1).len, "compiler/lex.pylos", 83);
uint8_t v69 = (v1).data[v68];
py_nonnull(a0, "compiler/lex.pylos", 84);
int64_t v70 = ((*a0)).f_i;
int64_t v71 = (int64_t)(((uint64_t)(v70) + (uint64_t)(INT64_C(1))));
((*a0)).f_i = v71;
bool v72 = (v69) == (UINT64_C(47));
bool v73 = v72;
if (v73) {
uint8_t v74 = pyf_lex_peek(a0, INT64_C(0));
bool v75 = (v74) == (UINT64_C(42));
v73 = v75;
}
if (v73) {
int64_t v76 = v61;
int64_t v77 = (int64_t)(((uint64_t)(v76) + (uint64_t)(INT64_C(1))));
v61 = v77;
py_nonnull(a0, "compiler/lex.pylos", 87);
int64_t v78 = ((*a0)).f_i;
int64_t v79 = (int64_t)(((uint64_t)(v78) + (uint64_t)(INT64_C(1))));
((*a0)).f_i = v79;
}
else {
bool v80 = (v69) == (UINT64_C(42));
bool v81 = v80;
if (v81) {
uint8_t v82 = pyf_lex_peek(a0, INT64_C(0));
bool v83 = (v82) == (UINT64_C(47));
v81 = v83;
}
if (v81) {
int64_t v84 = v61;
int64_t v85 = (int64_t)(((uint64_t)(v84) - (uint64_t)(INT64_C(1))));
v61 = v85;
py_nonnull(a0, "compiler/lex.pylos", 90);
int64_t v86 = ((*a0)).f_i;
int64_t v87 = (int64_t)(((uint64_t)(v86) + (uint64_t)(INT64_C(1))));
((*a0)).f_i = v87;
}
}
}
(v17).f_kind = 7;
}
else {
bool v88 = (v22) == (UINT64_C(34));
bool v89 = v88;
if (!v89) {
bool v90 = (v22) == (UINT64_C(39));
v89 = v90;
}
if (v89) {
py_str v91 = pyf_lex_quoted(a0, v16, v22);
bool v92 = (v22) == (UINT64_C(34));
if (v92) {
(v17).f_kind = 3;
(v17).f_value = v91;
}
else {
int64_t v93 = (v91).len;
bool v94 = (v93) != (INT64_C(1));
if (v94) {
py_nonnull(a0, "compiler/lex.pylos", 101);
pyt_8 * v95 = ((*a0)).f_src;
pyf_fail(v95, v16, ((py_str){(const uint8_t *)"a byte literal must contain exactly one byte", 44}));
}
(v17).f_kind = 1;
int64_t v96 = py_index(INT64_C(0), (v91).len, "compiler/lex.pylos", 104);
uint8_t v97 = (v91).data[v96];
uint64_t v98 = ((uint64_t)(v97));
(v17).f_number = v98;
}
}
else {
bool v99 = pyf_lex_decimal(v22);
if (v99) {
pyf_lex_number(a0, (&(v17)), v22, v23);
}
else {
bool v100 = pyf_lex_alpha(v22);
if (v100) {
for (;;) {
py_nonnull(a0, "compiler/lex.pylos", 109);
int64_t v101 = ((*a0)).f_i;
int64_t v102 = (v1).len;
bool v103 = (v101) < (v102);
bool v104 = v103;
if (v104) {
py_nonnull(a0, "compiler/lex.pylos", 109);
int64_t v105 = py_index(((*a0)).f_i, (v1).len, "compiler/lex.pylos", 109);
uint8_t v106 = (v1).data[v105];
bool v107 = pyf_lex_alpha(v106);
bool v108 = v107;
if (!v108) {
py_nonnull(a0, "compiler/lex.pylos", 109);
int64_t v109 = py_index(((*a0)).f_i, (v1).len, "compiler/lex.pylos", 109);
uint8_t v110 = (v1).data[v109];
bool v111 = pyf_lex_decimal(v110);
v108 = v111;
}
v104 = v108;
}
if (!(v104)) break;
py_nonnull(a0, "compiler/lex.pylos", 110);
int64_t v112 = ((*a0)).f_i;
int64_t v113 = (int64_t)(((uint64_t)(v112) + (uint64_t)(INT64_C(1))));
((*a0)).f_i = v113;
}
(v17).f_kind = 0;
}
else {
bool v114 = (v22) >= (UINT64_C(128));
if (v114) {
py_nonnull(a0, "compiler/lex.pylos", 114);
pyt_8 * v115 = ((*a0)).f_src;
pyf_fail(v115, v16, ((py_str){(const uint8_t *)"identifiers currently use ASCII letters, digits, and '_'", 56}));
}
else {
pyf_lex_symbol(a0, v16, v22, v23);
(v17).f_kind = 4;
}
}
}
}
}
}
}
py_nonnull(a0, "compiler/lex.pylos", 119);
(v17).f_end = ((*a0)).f_i;
int32_t v116 = (v17).f_kind;
bool v117 = (v116) != (3);
bool v118 = v117;
if (v118) {
int32_t v119 = (v17).f_kind;
bool v120 = (v119) != (2);
v118 = v120;
}
if (v118) {
py_nonnull(a0, "compiler/lex.pylos", 121);
int64_t v121 = ((*a0)).f_i;
py_bounds(v16, v121, (v1).len, "compiler/lex.pylos", 121);
py_str v122 = (py_str){v16 ? (v1).data + v16 : (v1).data, v121 - v16};
(v17).f_value = v122;
}
pyt_6 v123 = v17;
return v123;
}

static int64_t pyf_lex_digit(uint8_t a0) {
bool v1 = pyf_lex_decimal(a0);
if (v1) {
int64_t v2 = ((int64_t)(a0));
int64_t v3 = (int64_t)(((uint64_t)(v2) - (uint64_t)(INT64_C(48))));
return v3;
}
bool v4 = (a0) >= (UINT64_C(97));
bool v5 = v4;
if (v5) {
bool v6 = (a0) <= (UINT64_C(102));
v5 = v6;
}
if (v5) {
int64_t v7 = ((int64_t)(a0));
int64_t v8 = (int64_t)(((uint64_t)(v7) - (uint64_t)(INT64_C(87))));
return v8;
}
bool v9 = (a0) >= (UINT64_C(65));
bool v10 = v9;
if (v10) {
bool v11 = (a0) <= (UINT64_C(70));
v10 = v11;
}
if (v10) {
int64_t v12 = ((int64_t)(a0));
int64_t v13 = (int64_t)(((uint64_t)(v12) - (uint64_t)(INT64_C(55))));
return v13;
}
return INT64_C(16);
}

static int64_t pyf_lex_hex(pyt_5 * a0, int64_t a1) {
py_nonnull(a0, "compiler/lex.pylos", 140);
int64_t v1 = ((*a0)).f_i;
py_nonnull(a0, "compiler/lex.pylos", 140);
py_str v2 = ((*a0)).f_s;
int64_t v3 = (v2).len;
bool v4 = (v1) == (v3);
if (v4) {
py_nonnull(a0, "compiler/lex.pylos", 141);
pyt_8 * v5 = ((*a0)).f_src;
pyf_fail(v5, a1, ((py_str){(const uint8_t *)"expected two hexadecimal digits after \\x", 40}));
}
py_nonnull(a0, "compiler/lex.pylos", 143);
py_str v6 = ((*a0)).f_s;
py_nonnull(a0, "compiler/lex.pylos", 143);
int64_t v7 = py_index(((*a0)).f_i, (v6).len, "compiler/lex.pylos", 143);
uint8_t v8 = (v6).data[v7];
int64_t v9 = pyf_lex_digit(v8);
bool v10 = (v9) == (INT64_C(16));
if (v10) {
py_nonnull(a0, "compiler/lex.pylos", 145);
pyt_8 * v11 = ((*a0)).f_src;
py_nonnull(a0, "compiler/lex.pylos", 145);
int64_t v12 = ((*a0)).f_i;
pyf_fail(v11, v12, ((py_str){(const uint8_t *)"expected a hexadecimal digit", 28}));
}
py_nonnull(a0, "compiler/lex.pylos", 147);
int64_t v13 = ((*a0)).f_i;
int64_t v14 = (int64_t)(((uint64_t)(v13) + (uint64_t)(INT64_C(1))));
((*a0)).f_i = v14;
return v9;
}

static py_str pyf_lex_quoted(pyt_5 * a0, int64_t a1, uint8_t a2) {
py_nonnull(a0, "compiler/lex.pylos", 152);
pyt_8 * v1 = ((*a0)).f_src;
py_nonnull(v1, "compiler/lex.pylos", 152);
pyt_10 * v2 = ((*v1)).f_mem;
pyt_12 v3 = pyf_buffer(v2);
py_nonnull(a0, "compiler/lex.pylos", 153);
int64_t v4 = ((*a0)).f_i;
for (;;) {
py_nonnull(a0, "compiler/lex.pylos", 154);
int64_t v5 = ((*a0)).f_i;
py_nonnull(a0, "compiler/lex.pylos", 154);
py_str v6 = ((*a0)).f_s;
int64_t v7 = (v6).len;
bool v8 = (v5) < (v7);
if (!(v8)) break;
py_nonnull(a0, "compiler/lex.pylos", 155);
int64_t v9 = ((*a0)).f_i;
py_nonnull(a0, "compiler/lex.pylos", 156);
py_str v10 = ((*a0)).f_s;
int64_t v11 = py_index(v9, (v10).len, "compiler/lex.pylos", 156);
uint8_t v12 = (v10).data[v11];
py_nonnull(a0, "compiler/lex.pylos", 157);
int64_t v13 = ((*a0)).f_i;
int64_t v14 = (int64_t)(((uint64_t)(v13) + (uint64_t)(INT64_C(1))));
((*a0)).f_i = v14;
bool v15 = (v12) == (a2);
if (v15) {
int64_t v16 = v4;
int64_t v17 = (int64_t)(((uint64_t)(a1) + (uint64_t)(INT64_C(1))));
bool v18 = (v16) == (v17);
if (v18) {
py_nonnull(a0, "compiler/lex.pylos", 160);
py_str v19 = ((*a0)).f_s;
int64_t v20 = v4;
py_bounds(v20, v9, (v19).len, "compiler/lex.pylos", 160);
py_str v21 = (py_str){v20 ? (v19).data + v20 : (v19).data, v9 - v20};
return v21;
}
py_nonnull(a0, "compiler/lex.pylos", 162);
py_str v22 = ((*a0)).f_s;
int64_t v23 = v4;
py_bounds(v23, v9, (v22).len, "compiler/lex.pylos", 162);
py_str v24 = (py_str){v23 ? (v22).data + v23 : (v22).data, v9 - v23};
pyf_put((&(v3)), v24);
py_str v25 = pyf_content((&(v3)));
return v25;
}
bool v26 = (v12) == (UINT64_C(10));
bool v27 = v26;
if (!v27) {
bool v28 = (v12) == (UINT64_C(13));
v27 = v28;
}
if (v27) {
break;
}
bool v29 = (v12) != (UINT64_C(92));
if (v29) {
continue;
}
py_nonnull(a0, "compiler/lex.pylos", 171);
py_str v30 = ((*a0)).f_s;
int64_t v31 = v4;
py_bounds(v31, v9, (v30).len, "compiler/lex.pylos", 171);
py_str v32 = (py_str){v31 ? (v30).data + v31 : (v30).data, v9 - v31};
pyf_put((&(v3)), v32);
py_nonnull(a0, "compiler/lex.pylos", 172);
int64_t v33 = ((*a0)).f_i;
py_nonnull(a0, "compiler/lex.pylos", 172);
py_str v34 = ((*a0)).f_s;
int64_t v35 = (v34).len;
bool v36 = (v33) == (v35);
if (v36) {
py_nonnull(a0, "compiler/lex.pylos", 173);
pyt_8 * v37 = ((*a0)).f_src;
pyf_fail(v37, a1, ((py_str){(const uint8_t *)"unterminated escape sequence", 28}));
}
py_nonnull(a0, "compiler/lex.pylos", 175);
py_str v38 = ((*a0)).f_s;
py_nonnull(a0, "compiler/lex.pylos", 175);
int64_t v39 = py_index(((*a0)).f_i, (v38).len, "compiler/lex.pylos", 175);
uint8_t v40 = (v38).data[v39];
py_nonnull(a0, "compiler/lex.pylos", 176);
int64_t v41 = ((*a0)).f_i;
int64_t v42 = (int64_t)(((uint64_t)(v41) + (uint64_t)(INT64_C(1))));
((*a0)).f_i = v42;
bool v43 = (v40) == (UINT64_C(120));
if (v43) {
int64_t v44 = pyf_lex_hex(a0, v9);
int64_t v45 = pyf_lex_hex(a0, v9);
int64_t v46 = (int64_t)(((uint64_t)(v44) * (uint64_t)(INT64_C(16))));
int64_t v47 = (int64_t)(((uint64_t)(v46) + (uint64_t)(v45)));
uint8_t v48 = ((uint8_t)(v47));
pyf_push_byte((&(v3)), v48);
}
else {
bool v49 = (v40) == (UINT64_C(110));
if (v49) {
pyf_push_byte((&(v3)), UINT64_C(10));
}
else {
bool v50 = (v40) == (UINT64_C(114));
if (v50) {
pyf_push_byte((&(v3)), UINT64_C(13));
}
else {
bool v51 = (v40) == (UINT64_C(116));
if (v51) {
pyf_push_byte((&(v3)), UINT64_C(9));
}
else {
bool v52 = (v40) == (UINT64_C(48));
if (v52) {
pyf_push_byte((&(v3)), UINT64_C(0));
}
else {
bool v53 = (v40) == (UINT64_C(92));
bool v54 = v53;
if (!v54) {
bool v55 = (v40) == (UINT64_C(34));
v54 = v55;
}
bool v56 = v54;
if (!v56) {
bool v57 = (v40) == (UINT64_C(39));
v56 = v57;
}
if (v56) {
pyf_push_byte((&(v3)), v40);
}
else {
py_nonnull(a0, "compiler/lex.pylos", 192);
pyt_8 * v58 = ((*a0)).f_src;
py_nonnull(v58, "compiler/lex.pylos", 192);
pyt_10 * v59 = ((*v58)).f_mem;
pyt_12 v60 = pyf_buffer(v59);
pyf_put((&(v60)), ((py_str){(const uint8_t *)"unknown escape sequence '\\", 26}));
bool v61 = (v40) >= (UINT64_C(128));
if (v61) {
uint8_t v62 = UINT64_C(6);
if ((uint64_t)v62 >= 8) py_fail("compiler/lex.pylos", 196, "shift count out of range");
uint8_t v63 = (uint8_t)(((uint64_t)(v40) >> v62));
uint8_t v64 = (uint8_t)(((uint64_t)(UINT64_C(192)) | (uint64_t)(v63)));
pyf_push_byte((&(v60)), v64);
uint8_t v65 = (uint8_t)(((uint64_t)(v40) & (uint64_t)(UINT64_C(63))));
uint8_t v66 = (uint8_t)(((uint64_t)(UINT64_C(128)) | (uint64_t)(v65)));
pyf_push_byte((&(v60)), v66);
}
else {
pyf_push_byte((&(v60)), v40);
}
pyf_push_byte((&(v60)), UINT64_C(39));
py_nonnull(a0, "compiler/lex.pylos", 202);
pyt_8 * v67 = ((*a0)).f_src;
py_str v68 = pyf_content((&(v60)));
pyf_fail(v67, v9, v68);
}
}
}
}
}
}
py_nonnull(a0, "compiler/lex.pylos", 204);
v4 = ((*a0)).f_i;
}
py_nonnull(a0, "compiler/lex.pylos", 206);
pyt_8 * v69 = ((*a0)).f_src;
pyf_fail(v69, a1, ((py_str){(const uint8_t *)"unterminated literal", 20}));
return ((py_str){NULL, 0});
}

static void pyf_lex_digits(pyt_5 * a0, int64_t a1) {
py_nonnull(a0, "compiler/lex.pylos", 211);
int64_t v1 = ((*a0)).f_i;
for (;;) {
py_nonnull(a0, "compiler/lex.pylos", 212);
int64_t v2 = ((*a0)).f_i;
py_nonnull(a0, "compiler/lex.pylos", 212);
py_str v3 = ((*a0)).f_s;
int64_t v4 = (v3).len;
bool v5 = (v2) < (v4);
if (!(v5)) break;
py_nonnull(a0, "compiler/lex.pylos", 213);
py_str v6 = ((*a0)).f_s;
py_nonnull(a0, "compiler/lex.pylos", 213);
int64_t v7 = py_index(((*a0)).f_i, (v6).len, "compiler/lex.pylos", 213);
uint8_t v8 = (v6).data[v7];
bool v9 = (v8) == (UINT64_C(95));
if (v9) {
py_nonnull(a0, "compiler/lex.pylos", 215);
int64_t v10 = ((*a0)).f_i;
bool v11 = (v10) == (v1);
bool v12 = v11;
if (!v12) {
uint8_t v13 = pyf_lex_peek(a0, INT64_C(1));
int64_t v14 = pyf_lex_digit(v13);
bool v15 = (v14) >= (a1);
v12 = v15;
}
if (v12) {
py_nonnull(a0, "compiler/lex.pylos", 216);
pyt_8 * v16 = ((*a0)).f_src;
py_nonnull(a0, "compiler/lex.pylos", 216);
int64_t v17 = ((*a0)).f_i;
pyf_fail(v16, v17, ((py_str){(const uint8_t *)"numeric separators must be between digits", 41}));
}
}
else {
int64_t v18 = pyf_lex_digit(v8);
bool v19 = (v18) >= (a1);
if (v19) {
break;
}
}
py_nonnull(a0, "compiler/lex.pylos", 221);
int64_t v20 = ((*a0)).f_i;
int64_t v21 = (int64_t)(((uint64_t)(v20) + (uint64_t)(INT64_C(1))));
((*a0)).f_i = v21;
}
py_nonnull(a0, "compiler/lex.pylos", 223);
bool v22 = (v1) == (((*a0)).f_i);
if (v22) {
py_nonnull(a0, "compiler/lex.pylos", 224);
pyt_8 * v23 = ((*a0)).f_src;
py_nonnull(v23, "compiler/lex.pylos", 224);
pyt_10 * v24 = ((*v23)).f_mem;
py_nonnull(a0, "compiler/lex.pylos", 225);
pyt_8 * v25 = ((*a0)).f_src;
py_str v26 = pyf_number(v24, a1);
py_str v27 = pyf_cat3(v24, ((py_str){(const uint8_t *)"expected base-", 14}), v26, ((py_str){(const uint8_t *)" digits", 7}));
pyf_fail(v25, v1, v27);
}
}

static void pyf_lex_number(pyt_5 * a0, pyt_6 * a1, uint8_t a2, uint8_t a3) {
int64_t v1 = INT64_C(10);
bool v2 = (a2) == (UINT64_C(48));
if (v2) {
bool v3 = (a3) == (UINT64_C(120));
bool v4 = v3;
if (!v4) {
bool v5 = (a3) == (UINT64_C(88));
v4 = v5;
}
if (v4) {
v1 = INT64_C(16);
}
bool v6 = (a3) == (UINT64_C(98));
bool v7 = v6;
if (!v7) {
bool v8 = (a3) == (UINT64_C(66));
v7 = v8;
}
if (v7) {
v1 = INT64_C(2);
}
bool v9 = (a3) == (UINT64_C(111));
bool v10 = v9;
if (!v10) {
bool v11 = (a3) == (UINT64_C(79));
v10 = v11;
}
if (v10) {
v1 = INT64_C(8);
}
}
py_nonnull(a0, "compiler/lex.pylos", 242);
py_nonnull(a1, "compiler/lex.pylos", 242);
((*a0)).f_i = ((*a1)).f_start;
int64_t v12 = v1;
bool v13 = (v12) != (INT64_C(10));
if (v13) {
py_nonnull(a0, "compiler/lex.pylos", 244);
int64_t v14 = ((*a0)).f_i;
int64_t v15 = (int64_t)(((uint64_t)(v14) + (uint64_t)(INT64_C(2))));
((*a0)).f_i = v15;
}
py_nonnull(a0, "compiler/lex.pylos", 246);
int64_t v16 = ((*a0)).f_i;
int64_t v17 = v1;
pyf_lex_digits(a0, v17);
bool v18 = false;
int64_t v19 = v1;
bool v20 = (v19) == (INT64_C(10));
bool v21 = v20;
if (v21) {
uint8_t v22 = pyf_lex_peek(a0, INT64_C(0));
bool v23 = (v22) == (UINT64_C(46));
v21 = v23;
}
bool v24 = v21;
if (v24) {
uint8_t v25 = pyf_lex_peek(a0, INT64_C(1));
bool v26 = pyf_lex_decimal(v25);
v24 = v26;
}
if (v24) {
v18 = true;
py_nonnull(a0, "compiler/lex.pylos", 251);
int64_t v27 = ((*a0)).f_i;
int64_t v28 = (int64_t)(((uint64_t)(v27) + (uint64_t)(INT64_C(1))));
((*a0)).f_i = v28;
pyf_lex_digits(a0, INT64_C(10));
}
uint8_t v29 = pyf_lex_peek(a0, INT64_C(0));
int64_t v30 = v1;
bool v31 = (v30) == (INT64_C(10));
bool v32 = v31;
if (v32) {
bool v33 = (v29) == (UINT64_C(101));
bool v34 = v33;
if (!v34) {
bool v35 = (v29) == (UINT64_C(69));
v34 = v35;
}
v32 = v34;
}
if (v32) {
v18 = true;
py_nonnull(a0, "compiler/lex.pylos", 257);
int64_t v36 = ((*a0)).f_i;
int64_t v37 = (int64_t)(((uint64_t)(v36) + (uint64_t)(INT64_C(1))));
((*a0)).f_i = v37;
uint8_t v38 = pyf_lex_peek(a0, INT64_C(0));
bool v39 = (v38) == (UINT64_C(43));
bool v40 = v39;
if (!v40) {
uint8_t v41 = pyf_lex_peek(a0, INT64_C(0));
bool v42 = (v41) == (UINT64_C(45));
v40 = v42;
}
if (v40) {
py_nonnull(a0, "compiler/lex.pylos", 259);
int64_t v43 = ((*a0)).f_i;
int64_t v44 = (int64_t)(((uint64_t)(v43) + (uint64_t)(INT64_C(1))));
((*a0)).f_i = v44;
}
pyf_lex_digits(a0, INT64_C(10));
}
uint8_t v45 = pyf_lex_peek(a0, INT64_C(0));
bool v46 = pyf_lex_alpha(v45);
bool v47 = v46;
if (!v47) {
bool v48 = pyf_lex_decimal(v45);
v47 = v48;
}
if (v47) {
py_nonnull(a0, "compiler/lex.pylos", 265);
pyt_8 * v49 = ((*a0)).f_src;
py_nonnull(a0, "compiler/lex.pylos", 265);
int64_t v50 = ((*a0)).f_i;
pyf_fail(v49, v50, ((py_str){(const uint8_t *)"invalid digit or suffix in numeric literal", 42}));
}
if (v18) {
py_nonnull(a1, "compiler/lex.pylos", 268);
((*a1)).f_kind = 2;
py_nonnull(a0, "compiler/lex.pylos", 269);
pyt_8 * v51 = ((*a0)).f_src;
py_nonnull(v51, "compiler/lex.pylos", 269);
pyt_10 * v52 = ((*v51)).f_mem;
pyt_12 v53 = pyf_buffer(v52);
py_nonnull(a0, "compiler/lex.pylos", 270);
py_str v54 = ((*a0)).f_s;
py_nonnull(a0, "compiler/lex.pylos", 270);
int64_t v55 = ((*a0)).f_i;
py_bounds(v16, v55, (v54).len, "compiler/lex.pylos", 270);
py_str v56 = (py_str){v16 ? (v54).data + v16 : (v54).data, v55 - v16};
for (int64_t v57 = 0; v57 < (v56).len; ++v57) {
uint8_t v58 = (v56).data[v57];
bool v59 = (v58) != (UINT64_C(95));
if (v59) {
pyf_push_byte((&(v53)), v58);
}
}
py_nonnull(a1, "compiler/lex.pylos", 275);
py_str v60 = pyf_content((&(v53)));
((*a1)).f_value = v60;
return;
}
py_nonnull(a1, "compiler/lex.pylos", 278);
((*a1)).f_kind = 1;
uint64_t v61 = UINT64_C(18446744073709551615);
py_nonnull(a0, "compiler/lex.pylos", 280);
py_str v62 = ((*a0)).f_s;
py_nonnull(a0, "compiler/lex.pylos", 280);
int64_t v63 = ((*a0)).f_i;
py_bounds(v16, v63, (v62).len, "compiler/lex.pylos", 280);
py_str v64 = (py_str){v16 ? (v62).data + v16 : (v62).data, v63 - v16};
for (int64_t v65 = 0; v65 < (v64).len; ++v65) {
uint8_t v66 = (v64).data[v65];
bool v67 = (v66) == (UINT64_C(95));
if (v67) {
continue;
}
int64_t v68 = pyf_lex_digit(v66);
uint64_t v69 = ((uint64_t)(v68));
py_nonnull(a1, "compiler/lex.pylos", 285);
uint64_t v70 = ((*a1)).f_number;
uint64_t v71 = (uint64_t)(((uint64_t)(v61) - (uint64_t)(v69)));
uint64_t v72 = ((uint64_t)(v1));
uint64_t v73 = v72;
if (v73 == 0) py_fail("compiler/lex.pylos", 285, "division by zero");
uint64_t v74 = (uint64_t)((v71) / v73);
bool v75 = (v70) > (v74);
if (v75) {
py_nonnull(a0, "compiler/lex.pylos", 286);
pyt_8 * v76 = ((*a0)).f_src;
py_nonnull(a1, "compiler/lex.pylos", 286);
int64_t v77 = ((*a1)).f_start;
pyf_fail(v76, v77, ((py_str){(const uint8_t *)"integer literal is out of range", 31}));
}
py_nonnull(a1, "compiler/lex.pylos", 288);
py_nonnull(a1, "compiler/lex.pylos", 288);
uint64_t v78 = ((*a1)).f_number;
uint64_t v79 = ((uint64_t)(v1));
uint64_t v80 = (uint64_t)(((uint64_t)(v78) * (uint64_t)(v79)));
uint64_t v81 = (uint64_t)(((uint64_t)(v80) + (uint64_t)(v69)));
((*a1)).f_number = v81;
}
}

static void pyf_lex_symbol(pyt_5 * a0, int64_t a1, uint8_t a2, uint8_t a3) {
bool v1 = (a2) == (a3);
bool v2 = v1;
if (v2) {
bool v3 = (a2) == (UINT64_C(60));
bool v4 = v3;
if (!v4) {
bool v5 = (a2) == (UINT64_C(62));
v4 = v5;
}
bool v6 = v4;
if (!v6) {
bool v7 = (a2) == (UINT64_C(46));
v6 = v7;
}
v2 = v6;
}
if (v2) {
py_nonnull(a0, "compiler/lex.pylos", 294);
int64_t v8 = ((*a0)).f_i;
int64_t v9 = (int64_t)(((uint64_t)(v8) + (uint64_t)(INT64_C(1))));
((*a0)).f_i = v9;
uint8_t v10 = pyf_lex_peek(a0, INT64_C(0));
bool v11 = (v10) == (UINT64_C(61));
if (v11) {
py_nonnull(a0, "compiler/lex.pylos", 296);
int64_t v12 = ((*a0)).f_i;
int64_t v13 = (int64_t)(((uint64_t)(v12) + (uint64_t)(INT64_C(1))));
((*a0)).f_i = v13;
}
return;
}
bool v14 = (a3) == (UINT64_C(62));
bool v15 = v14;
if (v15) {
bool v16 = (a2) == (UINT64_C(45));
bool v17 = v16;
if (!v17) {
bool v18 = (a2) == (UINT64_C(61));
v17 = v18;
}
v15 = v17;
}
bool v19 = v15;
if (!v19) {
bool v20 = (a2) == (a3);
bool v21 = v20;
if (v21) {
bool v22 = (a2) == (UINT64_C(38));
bool v23 = v22;
if (!v23) {
bool v24 = (a2) == (UINT64_C(124));
v23 = v24;
}
v21 = v23;
}
v19 = v21;
}
if (v19) {
py_nonnull(a0, "compiler/lex.pylos", 301);
int64_t v25 = ((*a0)).f_i;
int64_t v26 = (int64_t)(((uint64_t)(v25) + (uint64_t)(INT64_C(1))));
((*a0)).f_i = v26;
return;
}
for (int64_t v27 = 0; v27 < (((py_str){(const uint8_t *)":=!<>+-*/%&|^", 13})).len; ++v27) {
uint8_t v28 = (((py_str){(const uint8_t *)":=!<>+-*/%&|^", 13})).data[v27];
bool v29 = (v28) == (a2);
if (v29) {
bool v30 = (a3) == (UINT64_C(61));
if (v30) {
py_nonnull(a0, "compiler/lex.pylos", 307);
int64_t v31 = ((*a0)).f_i;
int64_t v32 = (int64_t)(((uint64_t)(v31) + (uint64_t)(INT64_C(1))));
((*a0)).f_i = v32;
}
return;
}
}
for (int64_t v33 = 0; v33 < (((py_str){(const uint8_t *)"(){}[],;.~\077@", 12})).len; ++v33) {
uint8_t v34 = (((py_str){(const uint8_t *)"(){}[],;.~\077@", 12})).data[v33];
bool v35 = (v34) == (a2);
if (v35) {
return;
}
}
py_nonnull(a0, "compiler/lex.pylos", 317);
pyt_8 * v36 = ((*a0)).f_src;
py_nonnull(v36, "compiler/lex.pylos", 317);
pyt_10 * v37 = ((*v36)).f_mem;
pyt_12 v38 = pyf_buffer(v37);
pyf_put((&(v38)), ((py_str){(const uint8_t *)"unexpected character '", 22}));
bool v39 = (a2) == (UINT64_C(0));
if (v39) {
pyf_put((&(v38)), ((py_str){(const uint8_t *)"\\0", 2}));
}
else {
bool v40 = (a2) < (UINT64_C(32));
bool v41 = v40;
if (!v41) {
bool v42 = (a2) == (UINT64_C(127));
v41 = v42;
}
if (v41) {
py_str v43 = ((py_str){(const uint8_t *)"0123456789abcdef", 16});
pyf_put((&(v38)), ((py_str){(const uint8_t *)"\\u{", 3}));
bool v44 = (a2) >= (UINT64_C(16));
if (v44) {
int64_t v45 = ((int64_t)(a2));
int64_t v46 = INT64_C(16);
if (v46 == 0) py_fail("compiler/lex.pylos", 325, "division by zero");
if ((v45) == INT64_MIN && v46 == -1) py_fail("compiler/lex.pylos", 325, "integer division overflow");
int64_t v47 = (int64_t)((v45) / v46);
int64_t v48 = py_index(v47, (v43).len, "compiler/lex.pylos", 325);
uint8_t v49 = (v43).data[v48];
pyf_push_byte((&(v38)), v49);
}
int64_t v50 = ((int64_t)(a2));
int64_t v51 = INT64_C(16);
if (v51 == 0) py_fail("compiler/lex.pylos", 327, "division by zero");
if ((v50) == INT64_MIN && v51 == -1) py_fail("compiler/lex.pylos", 327, "integer division overflow");
int64_t v52 = (int64_t)((v50) % v51);
int64_t v53 = py_index(v52, (v43).len, "compiler/lex.pylos", 327);
uint8_t v54 = (v43).data[v53];
pyf_push_byte((&(v38)), v54);
pyf_push_byte((&(v38)), UINT64_C(125));
}
else {
bool v55 = (a2) == (UINT64_C(92));
if (v55) {
pyf_push_byte((&(v38)), UINT64_C(92));
}
pyf_push_byte((&(v38)), a2);
}
}
pyf_push_byte((&(v38)), UINT64_C(39));
py_nonnull(a0, "compiler/lex.pylos", 336);
pyt_8 * v56 = ((*a0)).f_src;
py_str v57 = pyf_content((&(v38)));
pyf_fail(v56, a1, v57);
}

static pyt_7 * pyf_node(pyt_8 * a0, int32_t a1, int64_t a2) {
py_nonnull(a0, "compiler/ast.pylos", 120);
pyt_10 * v1 = ((*a0)).f_mem;
uint8_t * v2 = pyf_take(v1, ((int64_t)sizeof(pyt_7)));
pyt_7 * v3 = ((pyt_7 *)(v2));
py_nonnull(v3, "compiler/ast.pylos", 121);
((*v3)).f_kind = a1;
py_nonnull(v3, "compiler/ast.pylos", 122);
((*v3)).f_at = a2;
return v3;
}

static bool pyf_newline_at(py_str a0, int64_t a1) {
int64_t v1 = py_index(a1, (a0).len, "compiler/ast.pylos", 127);
uint8_t v2 = (a0).data[v1];
bool v3 = (v2) == (UINT64_C(10));
bool v4 = v3;
if (!v4) {
int64_t v5 = py_index(a1, (a0).len, "compiler/ast.pylos", 127);
uint8_t v6 = (a0).data[v5];
bool v7 = (v6) == (UINT64_C(13));
bool v8 = v7;
if (v8) {
int64_t v9 = (int64_t)(((uint64_t)(a1) + (uint64_t)(INT64_C(1))));
int64_t v10 = (a0).len;
bool v11 = (v9) == (v10);
bool v12 = v11;
if (!v12) {
int64_t v13 = (int64_t)(((uint64_t)(a1) + (uint64_t)(INT64_C(1))));
int64_t v14 = py_index(v13, (a0).len, "compiler/ast.pylos", 127);
uint8_t v15 = (a0).data[v14];
bool v16 = (v15) != (UINT64_C(10));
v12 = v16;
}
v8 = v12;
}
v4 = v8;
}
return v4;
}

static pyt_8 * pyf_source(pyt_10 * a0, py_str a1, py_str a2, bool a3) {
uint8_t * v1 = pyf_take(a0, ((int64_t)sizeof(pyt_8)));
pyt_8 * v2 = ((pyt_8 *)(v1));
py_nonnull(v2, "compiler/ast.pylos", 132);
((*v2)).f_mem = a0;
py_nonnull(v2, "compiler/ast.pylos", 133);
((*v2)).f_path = a1;
py_nonnull(v2, "compiler/ast.pylos", 134);
((*v2)).f_text = a2;
py_nonnull(v2, "compiler/ast.pylos", 135);
((*v2)).f_json = a3;
int64_t v3 = INT64_C(1);
int64_t v4 = INT64_C(0);
for (;;) {
int64_t v5 = v4;
int64_t v6 = (a2).len;
bool v7 = (v5) < (v6);
if (!(v7)) break;
int64_t v8 = py_index(v4, (a2).len, "compiler/ast.pylos", 139);
uint8_t v9 = (a2).data[v8];
bool v10 = (v9) >= (UINT64_C(128));
if (v10) {
int64_t v11 = v4;
int64_t v12 = pyf_utf8_width(a2, v11);
bool v13 = (v12) < (INT64_C(0));
if (v13) {
py_str v14 = ((py_str){(const uint8_t *)"stream did not contain valid UTF-8", 34});
bool v15 = py_str_eq(a1, ((py_str){(const uint8_t *)"-", 1}));
if (v15) {
pyf_fatal(a3, v14);
}
py_str v16 = pyf_cat3(a0, a1, ((py_str){(const uint8_t *)": ", 2}), v14);
pyf_fatal(a3, v16);
}
int64_t v17 = v4;
int64_t v18 = (int64_t)(((uint64_t)(v17) + (uint64_t)(v12)));
v4 = v18;
}
else {
int64_t v19 = v4;
bool v20 = pyf_newline_at(a2, v19);
if (v20) {
int64_t v21 = v3;
int64_t v22 = (int64_t)(((uint64_t)(v21) + (uint64_t)(INT64_C(1))));
v3 = v22;
}
int64_t v23 = v4;
int64_t v24 = (int64_t)(((uint64_t)(v23) + (uint64_t)(INT64_C(1))));
v4 = v24;
}
}
py_nonnull(v2, "compiler/ast.pylos", 156);
int64_t v25 = v3;
int64_t v26 = (int64_t)(((uint64_t)(v25) * (uint64_t)(((int64_t)sizeof(int64_t)))));
uint8_t * v27 = pyf_take(a0, v26);
int64_t * v28 = ((int64_t *)(v27));
int64_t v29 = v3;
if (v29 < 0 || (v29 && !(v28))) py_fail("compiler/ast.pylos", 156, "invalid view");
pyt_35 v30 = (pyt_35){v28, v29};
((*v2)).f_lines = v30;
int64_t v31 = INT64_C(1);
int64_t v32 = (a2).len;
for (int64_t v33 = INT64_C(0); v33 < v32; ++v33) {
bool v34 = pyf_newline_at(a2, v33);
if (v34) {
py_nonnull(v2, "compiler/ast.pylos", 160);
pyt_35 v35 = ((*v2)).f_lines;
int64_t v36 = py_index(v31, (v35).len, "compiler/ast.pylos", 160);
int64_t v37 = (int64_t)(((uint64_t)(v33) + (uint64_t)(INT64_C(1))));
(v35).data[v36] = v37;
int64_t v38 = v31;
int64_t v39 = (int64_t)(((uint64_t)(v38) + (uint64_t)(INT64_C(1))));
v31 = v39;
}
}
return v2;
}

static int64_t pyf_location(pyt_8 * a0, int64_t a1) {
int64_t v1 = INT64_C(0);
py_nonnull(a0, "compiler/ast.pylos", 170);
pyt_35 v2 = ((*a0)).f_lines;
int64_t v3 = (v2).len;
for (;;) {
int64_t v4 = v1;
bool v5 = (v4) < (v3);
if (!(v5)) break;
int64_t v6 = v1;
int64_t v7 = v3;
int64_t v8 = (int64_t)(((uint64_t)(v7) - (uint64_t)(v1)));
int64_t v9 = INT64_C(2);
if (v9 == 0) py_fail("compiler/ast.pylos", 172, "division by zero");
if ((v8) == INT64_MIN && v9 == -1) py_fail("compiler/ast.pylos", 172, "integer division overflow");
int64_t v10 = (int64_t)((v8) / v9);
int64_t v11 = (int64_t)(((uint64_t)(v6) + (uint64_t)(v10)));
py_nonnull(a0, "compiler/ast.pylos", 173);
pyt_35 v12 = ((*a0)).f_lines;
int64_t v13 = py_index(v11, (v12).len, "compiler/ast.pylos", 173);
int64_t v14 = (v12).data[v13];
bool v15 = (v14) <= (a1);
if (v15) {
int64_t v16 = (int64_t)(((uint64_t)(v11) + (uint64_t)(INT64_C(1))));
v1 = v16;
}
else {
v3 = v11;
}
}
int64_t v17 = v1;
return v17;
}

static py_str pyf_diagnostic(pyt_8 * a0, int64_t a1, py_str a2) {
py_nonnull(a0, "compiler/ast.pylos", 183);
pyt_10 * v1 = ((*a0)).f_mem;
int64_t v2 = a1;
int64_t v3 = v2;
bool v4 = (v3) < (INT64_C(0));
if (v4) {
v2 = INT64_C(0);
}
else {
int64_t v5 = v2;
py_nonnull(a0, "compiler/ast.pylos", 187);
py_str v6 = ((*a0)).f_text;
int64_t v7 = (v6).len;
bool v8 = (v5) > (v7);
if (v8) {
py_nonnull(a0, "compiler/ast.pylos", 188);
py_str v9 = ((*a0)).f_text;
int64_t v10 = (v9).len;
v2 = v10;
}
}
for (;;) {
int64_t v11 = v2;
bool v12 = (v11) > (INT64_C(0));
bool v13 = v12;
if (v13) {
int64_t v14 = v2;
py_nonnull(a0, "compiler/ast.pylos", 190);
py_str v15 = ((*a0)).f_text;
int64_t v16 = (v15).len;
bool v17 = (v14) < (v16);
v13 = v17;
}
bool v18 = v13;
if (v18) {
py_nonnull(a0, "compiler/ast.pylos", 190);
py_str v19 = ((*a0)).f_text;
int64_t v20 = py_index(v2, (v19).len, "compiler/ast.pylos", 190);
uint8_t v21 = (v19).data[v20];
uint8_t v22 = (uint8_t)(((uint64_t)(v21) & (uint64_t)(UINT64_C(192))));
bool v23 = (v22) == (UINT64_C(128));
v18 = v23;
}
if (!(v18)) break;
int64_t v24 = v2;
int64_t v25 = (int64_t)(((uint64_t)(v24) - (uint64_t)(INT64_C(1))));
v2 = v25;
}
int64_t v26 = v2;
int64_t v27 = pyf_location(a0, v26);
py_nonnull(a0, "compiler/ast.pylos", 194);
pyt_35 v28 = ((*a0)).f_lines;
int64_t v29 = (int64_t)(((uint64_t)(v27) - (uint64_t)(INT64_C(1))));
int64_t v30 = py_index(v29, (v28).len, "compiler/ast.pylos", 194);
int64_t v31 = (v28).data[v30];
py_nonnull(a0, "compiler/ast.pylos", 195);
py_str v32 = ((*a0)).f_text;
int64_t v33 = v31;
for (;;) {
int64_t v34 = v33;
int64_t v35 = (v32).len;
bool v36 = (v34) < (v35);
bool v37 = v36;
if (v37) {
int64_t v38 = py_index(v33, (v32).len, "compiler/ast.pylos", 197);
uint8_t v39 = (v32).data[v38];
bool v40 = (v39) != (UINT64_C(13));
v37 = v40;
}
bool v41 = v37;
if (v41) {
int64_t v42 = py_index(v33, (v32).len, "compiler/ast.pylos", 197);
uint8_t v43 = (v32).data[v42];
bool v44 = (v43) != (UINT64_C(10));
v41 = v44;
}
if (!(v41)) break;
int64_t v45 = v33;
int64_t v46 = (int64_t)(((uint64_t)(v45) + (uint64_t)(INT64_C(1))));
v33 = v46;
}
pyt_12 v47 = pyf_buffer(v1);
int64_t v48 = v2;
for (int64_t v49 = v31; v49 < v48; ++v49) {
int64_t v50 = py_index(v49, (v32).len, "compiler/ast.pylos", 202);
uint8_t v51 = (v32).data[v50];
bool v52 = (v51) == (UINT64_C(9));
if (v52) {
pyf_push_byte((&(v47)), UINT64_C(9));
}
else {
int64_t v53 = py_index(v49, (v32).len, "compiler/ast.pylos", 204);
uint8_t v54 = (v32).data[v53];
uint8_t v55 = (uint8_t)(((uint64_t)(v54) & (uint64_t)(UINT64_C(192))));
bool v56 = (v55) != (UINT64_C(128));
if (v56) {
pyf_push_byte((&(v47)), UINT64_C(32));
}
}
}
py_str v57 = pyf_number(v1, v27);
int64_t v58 = (v47).f_size;
int64_t v59 = (int64_t)(((uint64_t)(v58) + (uint64_t)(INT64_C(1))));
py_str v60 = pyf_number(v1, v59);
pyt_12 v61 = pyf_buffer(v1);
py_nonnull(a0, "compiler/ast.pylos", 211);
if (((*a0)).f_json) {
pyf_put((&(v61)), ((py_str){(const uint8_t *)"{\"file\":", 8}));
py_nonnull(a0, "compiler/ast.pylos", 213);
py_str v62 = ((*a0)).f_path;
pyf_json_string((&(v61)), v62);
pyf_put((&(v61)), ((py_str){(const uint8_t *)",\"line\":", 8}));
pyf_put((&(v61)), v57);
pyf_put((&(v61)), ((py_str){(const uint8_t *)",\"column\":", 10}));
pyf_put((&(v61)), v60);
pyf_put((&(v61)), ((py_str){(const uint8_t *)",\"message\":", 11}));
pyf_json_string((&(v61)), a2);
pyf_push_byte((&(v61)), UINT64_C(125));
py_str v63 = pyf_content((&(v61)));
return v63;
}
else {
py_nonnull(a0, "compiler/ast.pylos", 223);
py_str v64 = ((*a0)).f_path;
py_str v65 = pyf_display_text(v1, v64);
pyf_put((&(v61)), v65);
pyf_put((&(v61)), ((py_str){(const uint8_t *)":", 1}));
pyf_put((&(v61)), v57);
pyf_put((&(v61)), ((py_str){(const uint8_t *)":", 1}));
pyf_put((&(v61)), v60);
pyf_put((&(v61)), ((py_str){(const uint8_t *)": error: ", 9}));
py_str v66 = pyf_display_text(v1, a2);
pyf_put((&(v61)), v66);
pyf_push_byte((&(v61)), UINT64_C(10));
int64_t v67 = (v57).len;
for (int64_t v68 = INT64_C(0); v68 < v67; ++v68) {
pyf_push_byte((&(v61)), UINT64_C(32));
}
pyf_put((&(v61)), ((py_str){(const uint8_t *)" |\012", 3}));
pyf_put((&(v61)), v57);
pyf_put((&(v61)), ((py_str){(const uint8_t *)" | ", 3}));
int64_t v69 = v33;
py_bounds(v31, v69, (v32).len, "compiler/ast.pylos", 237);
py_str v70 = (py_str){v31 ? (v32).data + v31 : (v32).data, v69 - v31};
pyf_put((&(v61)), v70);
pyf_push_byte((&(v61)), UINT64_C(10));
int64_t v71 = (v57).len;
for (int64_t v72 = INT64_C(0); v72 < v71; ++v72) {
pyf_push_byte((&(v61)), UINT64_C(32));
}
pyf_put((&(v61)), ((py_str){(const uint8_t *)" | ", 3}));
py_str v73 = pyf_content((&(v47)));
pyf_put((&(v61)), v73);
pyf_put((&(v61)), ((py_str){(const uint8_t *)"^", 1}));
py_str v74 = pyf_content((&(v61)));
return v74;
}
}

static py_str pyf_json_report(pyt_10 * a0, py_str a1) {
py_str v1 = pyf_cat3(a0, ((py_str){(const uint8_t *)"{\"ok\":false,\"diagnostics\":[", 27}), a1, ((py_str){(const uint8_t *)"]}\012", 3}));
return v1;
}

static void pyf_fail(pyt_8 * a0, int64_t a1, py_str a2) {
py_str v1 = pyf_diagnostic(a0, a1, a2);
py_nonnull(a0, "compiler/ast.pylos", 255);
if (((*a0)).f_json) {
py_nonnull(a0, "compiler/ast.pylos", 256);
pyt_10 * v2 = ((*a0)).f_mem;
py_str v3 = pyf_json_report(v2, v1);
pyf_stdout(v3);
}
else {
pyf_stderr(v1);
pyf_stderr(((py_str){(const uint8_t *)"\012", 1}));
}
pyf_exit(INT64_C(1));
}

static pyt_10 pyf_arena(void) {
pyt_10 v1 = {0};
v1.f_head = ((pyt_9 *)NULL);
return v1;
}

static uint8_t * pyf_take(pyt_10 * a0, int64_t a1) {
bool v1 = (a1) < (INT64_C(0));
bool v2 = v1;
if (!v2) {
bool v3 = (a1) > (INT64_C(9223372036854775800));
v2 = v3;
}
if (v2) {
py_panic(((py_str){(const uint8_t *)"invalid arena request", 21}), "compiler/core.pylos", 17);
}
int64_t v4 = (int64_t)(((uint64_t)(a1) + (uint64_t)(INT64_C(7))));
int64_t v5 = ((int64_t)~(INT64_C(7)));
int64_t v6 = (int64_t)(((uint64_t)(v4) & (uint64_t)(v5)));
py_nonnull(a0, "compiler/core.pylos", 20);
pyt_9 * v7 = ((*a0)).f_head;
pyt_9 * v8 = v7;
bool v9 = (v8) == (((pyt_9 *)NULL));
bool v10 = v9;
if (!v10) {
pyt_9 * v11 = v7;
py_nonnull(v11, "compiler/core.pylos", 21);
pyt_36 v12 = ((*v11)).f_bytes;
int64_t v13 = (v12).len;
pyt_9 * v14 = v7;
py_nonnull(v14, "compiler/core.pylos", 21);
int64_t v15 = (int64_t)(((uint64_t)(v13) - (uint64_t)(((*v14)).f_used)));
bool v16 = (v6) > (v15);
v10 = v16;
}
if (v10) {
pyt_46 v17 = (pyt_46){py_alloc(sizeof(pyt_9), INT64_C(1), "compiler/core.pylos", 22), INT64_C(1)};
pyt_9 * v18 = (v17).data;
v7 = v18;
pyt_9 * v19 = v7;
py_nonnull(v19, "compiler/core.pylos", 23);
py_nonnull(a0, "compiler/core.pylos", 23);
((*v19)).f_previous = ((*a0)).f_head;
pyt_9 * v20 = v7;
py_nonnull(v20, "compiler/core.pylos", 24);
bool v21 = (v6) > (INT64_C(65536));
int64_t v22;
do {
bool v23 = (v21) == (true);
if (v23) {
v22 = v6;
break;
}
bool v24 = (v21) == (false);
if (v24) {
v22 = INT64_C(65536);
break;
}
py_fail("compiler/core.pylos", 24, "invalid match value");
} while (0);
pyt_36 v25 = (pyt_36){py_alloc(sizeof(uint8_t), v22, "compiler/core.pylos", 24), v22};
((*v20)).f_bytes = v25;
py_nonnull(a0, "compiler/core.pylos", 28);
((*a0)).f_head = v7;
}
pyt_9 * v26 = v7;
py_nonnull(v26, "compiler/core.pylos", 30);
int64_t v27 = ((*v26)).f_used;
pyt_9 * v28 = v7;
py_nonnull(v28, "compiler/core.pylos", 31);
int64_t v29 = ((*v28)).f_used;
int64_t v30 = (int64_t)(((uint64_t)(v29) + (uint64_t)(v6)));
((*v28)).f_used = v30;
pyt_9 * v31 = v7;
py_nonnull(v31, "compiler/core.pylos", 32);
pyt_36 v32 = ((*v31)).f_bytes;
py_bounds(v27, (v32).len, (v32).len, "compiler/core.pylos", 32);
pyt_36 v33 = (pyt_36){v27 ? (v32).data + v27 : (v32).data, (v32).len - v27};
uint8_t * v34 = (v33).data;
return v34;
}

static void pyf_drop_arena(pyt_10 * a0) {
for (;;) {
py_nonnull(a0, "compiler/core.pylos", 36);
pyt_9 * v1 = ((*a0)).f_head;
bool v2 = (v1) != (((pyt_9 *)NULL));
if (!(v2)) break;
py_nonnull(a0, "compiler/core.pylos", 37);
pyt_9 * v3 = ((*a0)).f_head;
py_nonnull(a0, "compiler/core.pylos", 38);
py_nonnull(v3, "compiler/core.pylos", 38);
((*a0)).f_head = ((*v3)).f_previous;
py_nonnull(v3, "compiler/core.pylos", 39);
pyt_36 v4 = ((*v3)).f_bytes;
free((void *)(v4).data);
free(v3);
}
}

static uint8_t * pyf_raw(py_str a0) {
py_str v1 = a0;
pyt_11 * v2 = ((pyt_11 *)((&(v1))));
py_nonnull(v2, "compiler/core.pylos", 58);
uint8_t * v3 = ((*v2)).f_bytes;
return v3;
}

static py_str pyf_from_c(uint8_t * a0) {
bool v1 = (a0) == (((uint8_t *)NULL));
if (v1) {
return ((py_str){NULL, 0});
}
uint64_t v2 = pyf_strlen(a0);
int64_t v3 = ((int64_t)(v2));
if (v3 < 0 || (v3 && !(a0))) py_fail("compiler/core.pylos", 65, "invalid view");
pyt_36 v4 = (pyt_36){a0, v3};
py_str v5 = (py_str){(v4).data, (v4).len};
return v5;
}

static uint8_t * pyf_cstr(pyt_10 * a0, py_str a1) {
int64_t v1 = (a1).len;
int64_t v2 = (int64_t)(((uint64_t)(v1) + (uint64_t)(INT64_C(1))));
uint8_t * v3 = pyf_take(a0, v2);
int64_t v4 = (a1).len;
bool v5 = (v4) != (INT64_C(0));
if (v5) {
uint8_t * v6 = pyf_raw(a1);
int64_t v7 = (a1).len;
uint64_t v8 = ((uint64_t)(v7));
uint8_t * v9 = pyf_memcpy(v3, v6, v8);
}
return v3;
}

static pyt_12 pyf_buffer(pyt_10 * a0) {
uint8_t * v1 = ((uint8_t *)NULL);
pyt_12 v2 = {0};
v2.f_mem = a0;
if (INT64_C(0) < 0 || (INT64_C(0) && !(v1))) py_fail("compiler/core.pylos", 84, "invalid view");
pyt_36 v3 = (pyt_36){v1, INT64_C(0)};
v2.f_bytes = v3;
v2.f_size = INT64_C(0);
return v2;
}

static void pyf_reserve(pyt_12 * a0, int64_t a1) {
py_nonnull(a0, "compiler/core.pylos", 88);
pyt_36 v1 = ((*a0)).f_bytes;
int64_t v2 = (v1).len;
py_nonnull(a0, "compiler/core.pylos", 88);
int64_t v3 = (int64_t)(((uint64_t)(v2) - (uint64_t)(((*a0)).f_size)));
bool v4 = (a1) <= (v3);
if (v4) {
return;
}
py_nonnull(a0, "compiler/core.pylos", 91);
pyt_36 v5 = ((*a0)).f_bytes;
int64_t v6 = (v5).len;
int64_t v7 = (int64_t)(((uint64_t)(v6) * (uint64_t)(INT64_C(2))));
int64_t v8 = v7;
bool v9 = (v8) < (INT64_C(64));
if (v9) {
v7 = INT64_C(64);
}
int64_t v10 = v7;
py_nonnull(a0, "compiler/core.pylos", 95);
int64_t v11 = ((*a0)).f_size;
int64_t v12 = (int64_t)(((uint64_t)(v11) + (uint64_t)(a1)));
bool v13 = (v10) < (v12);
if (v13) {
py_nonnull(a0, "compiler/core.pylos", 96);
int64_t v14 = ((*a0)).f_size;
int64_t v15 = (int64_t)(((uint64_t)(v14) + (uint64_t)(a1)));
v7 = v15;
}
py_nonnull(a0, "compiler/core.pylos", 98);
pyt_10 * v16 = ((*a0)).f_mem;
int64_t v17 = v7;
uint8_t * v18 = pyf_take(v16, v17);
py_nonnull(a0, "compiler/core.pylos", 99);
int64_t v19 = ((*a0)).f_size;
bool v20 = (v19) > (INT64_C(0));
if (v20) {
py_nonnull(a0, "compiler/core.pylos", 100);
pyt_36 v21 = ((*a0)).f_bytes;
uint8_t * v22 = (v21).data;
py_nonnull(a0, "compiler/core.pylos", 100);
uint64_t v23 = ((uint64_t)(((*a0)).f_size));
uint8_t * v24 = pyf_memcpy(v18, v22, v23);
}
py_nonnull(a0, "compiler/core.pylos", 102);
int64_t v25 = v7;
if (v25 < 0 || (v25 && !(v18))) py_fail("compiler/core.pylos", 102, "invalid view");
pyt_36 v26 = (pyt_36){v18, v25};
((*a0)).f_bytes = v26;
}

static void pyf_put(pyt_12 * a0, py_str a1) {
int64_t v1 = (a1).len;
bool v2 = (v1) != (INT64_C(0));
if (v2) {
int64_t v3 = (a1).len;
pyf_reserve(a0, v3);
py_nonnull(a0, "compiler/core.pylos", 108);
pyt_36 v4 = ((*a0)).f_bytes;
py_nonnull(a0, "compiler/core.pylos", 108);
int64_t v5 = ((*a0)).f_size;
py_bounds(v5, (v4).len, (v4).len, "compiler/core.pylos", 108);
pyt_36 v6 = (pyt_36){v5 ? (v4).data + v5 : (v4).data, (v4).len - v5};
uint8_t * v7 = (v6).data;
uint8_t * v8 = pyf_raw(a1);
int64_t v9 = (a1).len;
uint64_t v10 = ((uint64_t)(v9));
uint8_t * v11 = pyf_memcpy(v7, v8, v10);
py_nonnull(a0, "compiler/core.pylos", 109);
int64_t v12 = ((*a0)).f_size;
int64_t v13 = (a1).len;
int64_t v14 = (int64_t)(((uint64_t)(v12) + (uint64_t)(v13)));
((*a0)).f_size = v14;
}
}

static void pyf_push_byte(pyt_12 * a0, uint8_t a1) {
pyf_reserve(a0, INT64_C(1));
py_nonnull(a0, "compiler/core.pylos", 115);
pyt_36 v1 = ((*a0)).f_bytes;
py_nonnull(a0, "compiler/core.pylos", 115);
int64_t v2 = py_index(((*a0)).f_size, (v1).len, "compiler/core.pylos", 115);
(v1).data[v2] = a1;
py_nonnull(a0, "compiler/core.pylos", 116);
int64_t v3 = ((*a0)).f_size;
int64_t v4 = (int64_t)(((uint64_t)(v3) + (uint64_t)(INT64_C(1))));
((*a0)).f_size = v4;
}

static void pyf_insert(pyt_12 * a0, int64_t a1, py_str a2) {
py_nonnull(a0, "compiler/core.pylos", 121);
pyt_10 * v1 = ((*a0)).f_mem;
py_str v2 = pyf_content(a0);
py_bounds(a1, (v2).len, (v2).len, "compiler/core.pylos", 121);
py_str v3 = (py_str){a1 ? (v2).data + a1 : (v2).data, (v2).len - a1};
py_str v4 = pyf_cat(v1, v3, ((py_str){NULL, 0}));
py_nonnull(a0, "compiler/core.pylos", 122);
((*a0)).f_size = a1;
pyf_put(a0, a2);
pyf_put(a0, v4);
}

static py_str pyf_content(pyt_12 * a0) {
py_nonnull(a0, "compiler/core.pylos", 127);
pyt_36 v1 = ((*a0)).f_bytes;
py_nonnull(a0, "compiler/core.pylos", 127);
int64_t v2 = ((*a0)).f_size;
py_bounds(0, v2, (v1).len, "compiler/core.pylos", 127);
pyt_36 v3 = (pyt_36){0 ? (v1).data + 0 : (v1).data, v2 - 0};
py_str v4 = (py_str){(v3).data, (v3).len};
return v4;
}

static py_str pyf_cat3(pyt_10 * a0, py_str a1, py_str a2, py_str a3) {
int64_t v1 = (a1).len;
int64_t v2 = (a2).len;
int64_t v3 = (int64_t)(((uint64_t)(v1) + (uint64_t)(v2)));
int64_t v4 = (a3).len;
int64_t v5 = (int64_t)(((uint64_t)(v3) + (uint64_t)(v4)));
pyt_12 v6 = {0};
v6.f_mem = a0;
uint8_t * v7 = pyf_take(a0, v5);
if (v5 < 0 || (v5 && !(v7))) py_fail("compiler/core.pylos", 131, "invalid view");
pyt_36 v8 = (pyt_36){v7, v5};
v6.f_bytes = v8;
v6.f_size = INT64_C(0);
pyf_put((&(v6)), a1);
pyf_put((&(v6)), a2);
pyf_put((&(v6)), a3);
py_str v9 = pyf_content((&(v6)));
return v9;
}

static py_str pyf_cat(pyt_10 * a0, py_str a1, py_str a2) {
py_str v1 = pyf_cat3(a0, a1, a2, ((py_str){NULL, 0}));
return v1;
}

static py_str pyf_decimal(pyt_10 * a0, uint64_t a1) {
uint64_t v1 = a1;
int64_t v2 = INT64_C(20);
int64_t v3 = v2;
uint8_t * v4 = pyf_take(a0, v3);
int64_t v5 = v2;
if (v5 < 0 || (v5 && !(v4))) py_fail("compiler/core.pylos", 143, "invalid view");
pyt_36 v6 = (pyt_36){v4, v5};
for (;;) {
if (!(true)) break;
int64_t v7 = v2;
int64_t v8 = (int64_t)(((uint64_t)(v7) - (uint64_t)(INT64_C(1))));
v2 = v8;
int64_t v9 = py_index(v2, (v6).len, "compiler/core.pylos", 146);
uint64_t v10 = v1;
uint64_t v11 = UINT64_C(10);
if (v11 == 0) py_fail("compiler/core.pylos", 146, "division by zero");
uint64_t v12 = (uint64_t)((v10) % v11);
uint8_t v13 = ((uint8_t)(v12));
uint8_t v14 = (uint8_t)(((uint64_t)(UINT64_C(48)) + (uint64_t)(v13)));
(v6).data[v9] = v14;
uint64_t v15 = v1;
uint64_t v16 = UINT64_C(10);
if (v16 == 0) py_fail("compiler/core.pylos", 147, "division by zero");
uint64_t v17 = (uint64_t)((v15) / v16);
v1 = v17;
uint64_t v18 = v1;
bool v19 = (v18) == (UINT64_C(0));
if (v19) {
break;
}
}
int64_t v20 = v2;
py_bounds(v20, (v6).len, (v6).len, "compiler/core.pylos", 152);
pyt_36 v21 = (pyt_36){v20 ? (v6).data + v20 : (v6).data, (v6).len - v20};
py_str v22 = (py_str){(v21).data, (v21).len};
return v22;
}

static py_str pyf_number(pyt_10 * a0, int64_t a1) {
bool v1 = (a1) < (INT64_C(0));
if (v1) {
uint64_t v2 = ((uint64_t)(a1));
uint64_t v3 = (uint64_t)(((uint64_t)(UINT64_C(0)) - (uint64_t)(v2)));
py_str v4 = pyf_decimal(a0, v3);
py_str v5 = pyf_cat(a0, ((py_str){(const uint8_t *)"-", 1}), v4);
return v5;
}
uint64_t v6 = ((uint64_t)(a1));
py_str v7 = pyf_decimal(a0, v6);
return v7;
}

static bool pyf_write_all(int32_t a0, py_str a1) {
int64_t v1 = INT64_C(0);
for (;;) {
int64_t v2 = v1;
int64_t v3 = (a1).len;
bool v4 = (v2) < (v3);
if (!(v4)) break;
int64_t v5 = v1;
py_bounds(v5, (a1).len, (a1).len, "compiler/core.pylos", 165);
py_str v6 = (py_str){v5 ? (a1).data + v5 : (a1).data, (a1).len - v5};
uint8_t * v7 = pyf_raw(v6);
int64_t v8 = (a1).len;
int64_t v9 = (int64_t)(((uint64_t)(v8) - (uint64_t)(v1)));
uint64_t v10 = ((uint64_t)(v9));
int64_t v11 = pyf_write(a0, v7, v10);
bool v12 = (v11) <= (INT64_C(0));
if (v12) {
return false;
}
int64_t v13 = v1;
int64_t v14 = (int64_t)(((uint64_t)(v13) + (uint64_t)(v11)));
v1 = v14;
}
return true;
}

static void pyf_stderr(py_str a0) {
bool v1 = pyf_write_all(INT64_C(2), a0);
bool v2 = ((bool)!(v1));
if (v2) {
pyf_exit(INT64_C(1));
}
}

static void pyf_stdout(py_str a0) {
bool v1 = pyf_write_all(INT64_C(1), a0);
bool v2 = ((bool)!(v1));
if (v2) {
pyf_stderr(((py_str){(const uint8_t *)"cannot write standard output\012", 29}));
pyf_exit(INT64_C(1));
}
}

static void pyf_json_string(pyt_12 * a0, py_str a1) {
py_nonnull(a0, "compiler/core.pylos", 190);
pyt_10 * v1 = ((*a0)).f_mem;
py_str v2 = pyf_display_text(v1, a1);
py_str v3 = ((py_str){(const uint8_t *)"0123456789abcdef", 16});
pyf_push_byte(a0, UINT64_C(34));
for (int64_t v4 = 0; v4 < (v2).len; ++v4) {
uint8_t v5 = (v2).data[v4];
bool v6 = (v5) == (UINT64_C(34));
bool v7 = v6;
if (!v7) {
bool v8 = (v5) == (UINT64_C(92));
v7 = v8;
}
if (v7) {
pyf_push_byte(a0, UINT64_C(92));
pyf_push_byte(a0, v5);
}
else {
bool v9 = (v5) < (UINT64_C(32));
if (v9) {
pyf_put(a0, ((py_str){(const uint8_t *)"\\u00", 4}));
uint8_t v10 = UINT64_C(4);
if ((uint64_t)v10 >= 8) py_fail("compiler/core.pylos", 199, "shift count out of range");
uint8_t v11 = (uint8_t)(((uint64_t)(v5) >> v10));
int64_t v12 = ((int64_t)(v11));
int64_t v13 = py_index(v12, (v3).len, "compiler/core.pylos", 199);
uint8_t v14 = (v3).data[v13];
pyf_push_byte(a0, v14);
uint8_t v15 = (uint8_t)(((uint64_t)(v5) & (uint64_t)(UINT64_C(15))));
int64_t v16 = ((int64_t)(v15));
int64_t v17 = py_index(v16, (v3).len, "compiler/core.pylos", 200);
uint8_t v18 = (v3).data[v17];
pyf_push_byte(a0, v18);
}
else {
pyf_push_byte(a0, v5);
}
}
}
pyf_push_byte(a0, UINT64_C(34));
}

static void pyf_fatal(bool a0, py_str a1) {
if (a0) {
pyt_10 v1 = pyf_arena();
pyt_12 v2 = pyf_buffer((&(v1)));
pyf_put((&(v2)), ((py_str){(const uint8_t *)"{\"ok\":false,\"diagnostics\":[{\"file\":null,\"line\":null,\"column\":null,\"message\":", 76}));
pyf_json_string((&(v2)), a1);
pyf_put((&(v2)), ((py_str){(const uint8_t *)"}]}\012", 4}));
py_str v3 = pyf_content((&(v2)));
pyf_stdout(v3);
pyf_drop_arena((&(v1)));
}
else {
pyt_10 v4 = pyf_arena();
py_str v5 = pyf_display_text((&(v4)), a1);
pyf_stderr(v5);
pyf_stderr(((py_str){(const uint8_t *)"\012", 1}));
}
pyf_exit(INT64_C(1));
}

static int64_t pyf_utf8_width(py_str a0, int64_t a1) {
int64_t v1 = py_index(a1, (a0).len, "compiler/core.pylos", 228);
uint8_t v2 = (a0).data[v1];
bool v3 = (v2) < (UINT64_C(128));
if (v3) {
return INT64_C(1);
}
bool v4 = (v2) < (UINT64_C(194));
bool v5 = v4;
if (!v5) {
bool v6 = (v2) > (UINT64_C(244));
v5 = v6;
}
bool v7 = v5;
if (!v7) {
int64_t v8 = (int64_t)(((uint64_t)(a1) + (uint64_t)(INT64_C(1))));
int64_t v9 = (a0).len;
bool v10 = (v8) == (v9);
v7 = v10;
}
if (v7) {
return (-INT64_C(1));
}
int64_t v11 = (int64_t)(((uint64_t)(a1) + (uint64_t)(INT64_C(1))));
int64_t v12 = py_index(v11, (a0).len, "compiler/core.pylos", 235);
uint8_t v13 = (a0).data[v12];
bool v14 = (v2) == (UINT64_C(224));
bool v15 = v14;
if (v15) {
bool v16 = (v13) < (UINT64_C(160));
v15 = v16;
}
bool v17 = v15;
if (!v17) {
bool v18 = (v2) == (UINT64_C(237));
bool v19 = v18;
if (v19) {
bool v20 = (v13) >= (UINT64_C(160));
v19 = v20;
}
v17 = v19;
}
bool v21 = v17;
if (!v21) {
bool v22 = (v2) == (UINT64_C(240));
bool v23 = v22;
if (v23) {
bool v24 = (v13) < (UINT64_C(144));
v23 = v24;
}
v21 = v23;
}
bool v25 = v21;
if (!v25) {
bool v26 = (v2) == (UINT64_C(244));
bool v27 = v26;
if (v27) {
bool v28 = (v13) >= (UINT64_C(144));
v27 = v28;
}
v25 = v27;
}
if (v25) {
return (-INT64_C(1));
}
int64_t v29 = INT64_C(2);
bool v30 = (v2) >= (UINT64_C(224));
if (v30) {
int64_t v31 = v29;
int64_t v32 = (int64_t)(((uint64_t)(v31) + (uint64_t)(INT64_C(1))));
v29 = v32;
}
bool v33 = (v2) >= (UINT64_C(240));
if (v33) {
int64_t v34 = v29;
int64_t v35 = (int64_t)(((uint64_t)(v34) + (uint64_t)(INT64_C(1))));
v29 = v35;
}
int64_t v36 = v29;
for (int64_t v37 = INT64_C(1); v37 < v36; ++v37) {
int64_t v38 = (int64_t)(((uint64_t)(a1) + (uint64_t)(v37)));
int64_t v39 = (a0).len;
bool v40 = (v38) == (v39);
bool v41 = v40;
if (!v41) {
int64_t v42 = (int64_t)(((uint64_t)(a1) + (uint64_t)(v37)));
int64_t v43 = py_index(v42, (a0).len, "compiler/core.pylos", 248);
uint8_t v44 = (a0).data[v43];
uint8_t v45 = (uint8_t)(((uint64_t)(v44) & (uint64_t)(UINT64_C(192))));
bool v46 = (v45) != (UINT64_C(128));
v41 = v46;
}
if (v41) {
int64_t v47 = (int64_t)(((uint64_t)(0) - (uint64_t)(v37)));
return v47;
}
}
int64_t v48 = v29;
return v48;
}

static bool pyf_valid_utf8(py_str a0) {
int64_t v1 = INT64_C(0);
for (;;) {
int64_t v2 = v1;
int64_t v3 = (a0).len;
bool v4 = (v2) < (v3);
if (!(v4)) break;
int64_t v5 = v1;
int64_t v6 = pyf_utf8_width(a0, v5);
bool v7 = (v6) < (INT64_C(0));
if (v7) {
return false;
}
int64_t v8 = v1;
int64_t v9 = (int64_t)(((uint64_t)(v8) + (uint64_t)(v6)));
v1 = v9;
}
return true;
}

static py_str pyf_display_text(pyt_10 * a0, py_str a1) {
pyt_12 v1 = pyf_buffer(a0);
int64_t v2 = INT64_C(0);
int64_t v3 = INT64_C(0);
for (;;) {
int64_t v4 = v3;
int64_t v5 = (a1).len;
bool v6 = (v4) < (v5);
if (!(v6)) break;
int64_t v7 = v3;
int64_t v8 = pyf_utf8_width(a1, v7);
bool v9 = (v8) < (INT64_C(0));
if (v9) {
int64_t v10 = v2;
int64_t v11 = v3;
py_bounds(v10, v11, (a1).len, "compiler/core.pylos", 276);
py_str v12 = (py_str){v10 ? (a1).data + v10 : (a1).data, v11 - v10};
pyf_put((&(v1)), v12);
pyf_put((&(v1)), ((py_str){(const uint8_t *)"\357\277\275", 3}));
int64_t v13 = v3;
int64_t v14 = (int64_t)(((uint64_t)(v13) - (uint64_t)(v8)));
v3 = v14;
v2 = v3;
}
else {
int64_t v15 = v3;
int64_t v16 = (int64_t)(((uint64_t)(v15) + (uint64_t)(v8)));
v3 = v16;
}
}
int64_t v17 = v2;
bool v18 = (v17) == (INT64_C(0));
if (v18) {
return a1;
}
int64_t v19 = v2;
py_bounds(v19, (a1).len, (a1).len, "compiler/core.pylos", 287);
py_str v20 = (py_str){v19 ? (a1).data + v19 : (a1).data, (a1).len - v19};
pyf_put((&(v1)), v20);
py_str v21 = pyf_content((&(v1)));
return v21;
}

static void pyf_emit_body(pyt_12 * a0, py_str a1, pyt_22 * a2) {
py_nonnull(a2, "compiler/program.pylos", 7);
if (((*a2)).f_emit) {
pyf_put(a0, a1);
pyf_put(a0, ((py_str){(const uint8_t *)" {\012", 3}));
py_nonnull(a2, "compiler/program.pylos", 10);
py_str v1 = pyf_content((&(((*a2)).f_out)));
pyf_put(a0, v1);
pyf_put(a0, ((py_str){(const uint8_t *)"}\012\012", 3}));
}
}

static void pyf_function_body(pyt_29 * a0, pyt_28 * a1, pyt_12 * a2, pyt_12 * a3, int64_t a4) {
pyt_10 v1 = pyf_arena();
py_nonnull(a1, "compiler/program.pylos", 18);
pyt_7 * v2 = ((*a1)).f_n;
py_nonnull(a0, "compiler/program.pylos", 19);
py_nonnull(a1, "compiler/program.pylos", 19);
((*a0)).f_args = ((*a1)).f_args;
py_nonnull(a1, "compiler/program.pylos", 20);
pyt_8 * v3 = ((*a1)).f_src;
py_nonnull(a1, "compiler/program.pylos", 20);
pyt_24 * v4 = ((*a1)).f_ty;
pyt_22 * v5 = pyf_new_body((&(v1)), a0, v3, v4);
py_nonnull(v2, "compiler/program.pylos", 21);
int32_t v6 = ((*v2)).f_kind;
bool v7 = (v6) == (6);
if (v7) {
py_nonnull(v5, "compiler/program.pylos", 22);
py_nonnull(v5, "compiler/program.pylos", 22);
bool v8 = ((*v5)).f_emit;
if (v8) {
py_nonnull(a0, "compiler/program.pylos", 22);
v8 = ((*a0)).f_tests;
}
((*v5)).f_emit = v8;
py_nonnull(v5, "compiler/program.pylos", 23);
if (((*v5)).f_emit) {
py_str v9 = pyf_number((&(v1)), a4);
py_nonnull(v2, "compiler/program.pylos", 25);
py_str v10 = ((*v2)).f_name;
py_str v11 = pyf_cat3((&(v1)), ((py_str){(const uint8_t *)"test ", 5}), v10, ((py_str){(const uint8_t *)" ... ", 5}));
py_str v12 = pyf_literal((&(v1)), v11);
py_str v13 = pyf_cat5((&(v1)), ((py_str){(const uint8_t *)"py_test_label(", 14}), v12, ((py_str){(const uint8_t *)");\012fflush(stdout);\012pytest_", 26}), v9, ((py_str){(const uint8_t *)"();\012puts(\"ok\");\012", 16}));
pyf_put(a3, v13);
py_nonnull(a1, "compiler/program.pylos", 27);
py_nonnull(a0, "compiler/program.pylos", 27);
pyt_10 * v14 = ((*a0)).f_mem;
py_str v15 = pyf_cat3(v14, ((py_str){(const uint8_t *)"static void pytest_", 19}), v9, ((py_str){(const uint8_t *)"(void)", 6}));
((*a1)).f_signature = v15;
}
}
py_nonnull(a1, "compiler/program.pylos", 30);
pyt_26 * v16 = ((*a1)).f_params;
for (;;) {
pyt_26 * v17 = v16;
bool v18 = (v17) != (((pyt_26 *)NULL));
if (!(v18)) break;
pyt_26 * v19 = v16;
py_nonnull(v19, "compiler/program.pylos", 32);
pyt_24 * v20 = ((*v19)).f_ty;
pyt_26 * v21 = v16;
py_nonnull(v21, "compiler/program.pylos", 32);
int64_t v22 = ((*v21)).f_index;
py_str v23 = pyf_number((&(v1)), v22);
py_str v24 = pyf_cat((&(v1)), ((py_str){(const uint8_t *)"a", 1}), v23);
pyt_18 v25 = pyf_plain(v20, v24);
(v25).f_storage = 3;
py_str v26 = ((py_str){(const uint8_t *)"a parameter. Copy it into a var", 31});
pyt_26 * v27 = v16;
py_nonnull(v27, "compiler/program.pylos", 35);
pyt_24 * v28 = ((*v27)).f_ty;
py_nonnull(v28, "compiler/program.pylos", 35);
int32_t v29 = ((*v28)).f_kind;
bool v30 = (v29) != (9);
if (v30) {
pyt_26 * v31 = v16;
py_nonnull(v31, "compiler/program.pylos", 36);
pyt_24 * v32 = ((*v31)).f_ty;
py_nonnull(v32, "compiler/program.pylos", 36);
py_str v33 = ((*v32)).f_name;
py_str v34 = pyf_cat3((&(v1)), ((py_str){(const uint8_t *)"a parameter. Take a *", 21}), v33, ((py_str){(const uint8_t *)" to change the caller's value, or copy it into a var", 52}));
v26 = v34;
}
pyt_26 * v35 = v16;
py_nonnull(v35, "compiler/program.pylos", 38);
py_str v36 = ((*v35)).f_name;
pyt_18 v37 = v25;
py_str v38 = v26;
pyf_bind_fixed(v5, v36, v37, v38);
pyt_26 * v39 = v16;
py_nonnull(v39, "compiler/program.pylos", 39);
v16 = ((*v39)).f_next;
}
py_nonnull(v2, "compiler/program.pylos", 41);
pyt_7 * v40 = ((*v2)).f_c;
bool v41 = pyf_statements(v5, v40);
bool v42 = ((bool)!(v41));
bool v43 = v42;
if (v43) {
py_nonnull(a1, "compiler/program.pylos", 42);
pyt_24 * v44 = ((*a1)).f_ty;
py_nonnull(a0, "compiler/program.pylos", 42);
bool v45 = (v44) != (((*a0)).f_void_ty);
v43 = v45;
}
if (v43) {
py_nonnull(a1, "compiler/program.pylos", 43);
pyt_8 * v46 = ((*a1)).f_src;
py_nonnull(v2, "compiler/program.pylos", 43);
int64_t v47 = ((*v2)).f_at;
py_nonnull(v2, "compiler/program.pylos", 43);
py_str v48 = ((*v2)).f_name;
py_nonnull(a1, "compiler/program.pylos", 43);
pyt_24 * v49 = ((*a1)).f_ty;
py_nonnull(v49, "compiler/program.pylos", 43);
py_str v50 = ((*v49)).f_name;
py_str v51 = pyf_cat5((&(v1)), ((py_str){(const uint8_t *)"'", 1}), v48, ((py_str){(const uint8_t *)"' must return ", 14}), v50, ((py_str){(const uint8_t *)" on every path", 14}));
pyf_reject(v46, v47, v51);
}
py_nonnull(a1, "compiler/program.pylos", 45);
py_str v52 = ((*a1)).f_signature;
pyf_emit_body(a2, v52, v5);
{
pyf_drop_arena((&(v1)));
}
}

static void pyf_lower_from(pyt_29 * a0, pyt_28 * a1) {
pyt_28 * v1 = a1;
for (;;) {
if (!(true)) break;
for (;;) {
pyt_28 * v2 = v1;
bool v3 = (v2) != (((pyt_28 *)NULL));
if (!(v3)) break;
py_nonnull(a0, "compiler/program.pylos", 54);
((*a0)).f_current = v1;
pyt_28 * v4 = v1;
py_nonnull(v4, "compiler/program.pylos", 55);
pyt_7 * v5 = ((*v4)).f_n;
py_nonnull(v5, "compiler/program.pylos", 55);
int32_t v6 = ((*v5)).f_kind;
bool v7 = (v6) == (6);
if (v7) {
py_nonnull(a0, "compiler/program.pylos", 57);
int64_t v8 = ((*a0)).f_test_id;
int64_t v9 = (int64_t)(((uint64_t)(v8) + (uint64_t)(INT64_C(1))));
((*a0)).f_test_id = v9;
pyt_28 * v10 = v1;
py_nonnull(a0, "compiler/program.pylos", 58);
pyt_12 * v11 = ((*a0)).f_bodies;
py_nonnull(a0, "compiler/program.pylos", 58);
pyt_12 * v12 = ((*a0)).f_entry;
py_nonnull(a0, "compiler/program.pylos", 58);
int64_t v13 = ((*a0)).f_test_id;
int64_t v14 = (int64_t)(((uint64_t)(v13) - (uint64_t)(INT64_C(1))));
pyf_function_body(a0, v10, v11, v12, v14);
}
else {
bool v15 = (v6) == (5);
bool v16 = v15;
if (v16) {
pyt_28 * v17 = v1;
py_nonnull(v17, "compiler/program.pylos", 59);
pyt_7 * v18 = ((*v17)).f_n;
py_nonnull(v18, "compiler/program.pylos", 59);
bool v19 = ((bool)!(((*v18)).f_flag));
v16 = v19;
}
bool v20 = v16;
if (v20) {
pyt_28 * v21 = v1;
py_nonnull(v21, "compiler/program.pylos", 59);
pyt_7 * v22 = ((*v21)).f_n;
py_nonnull(v22, "compiler/program.pylos", 59);
pyt_7 * v23 = ((*v22)).f_d;
bool v24 = (v23) == (((pyt_7 *)NULL));
bool v25 = v24;
if (!v25) {
pyt_28 * v26 = v1;
py_nonnull(v26, "compiler/program.pylos", 59);
pyt_25 * v27 = ((*v26)).f_args;
bool v28 = (v27) != (((pyt_25 *)NULL));
v25 = v28;
}
v20 = v25;
}
if (v20) {
pyt_28 * v29 = v1;
py_nonnull(a0, "compiler/program.pylos", 60);
pyt_12 * v30 = ((*a0)).f_bodies;
py_nonnull(a0, "compiler/program.pylos", 60);
pyt_12 * v31 = ((*a0)).f_entry;
pyf_function_body(a0, v29, v30, v31, INT64_C(0));
}
}
pyt_28 * v32 = v1;
py_nonnull(v32, "compiler/program.pylos", 62);
v1 = ((*v32)).f_next;
}
py_nonnull(a0, "compiler/program.pylos", 64);
bool v33 = ((*a0)).f_scripted;
if (!v33) {
py_nonnull(a0, "compiler/program.pylos", 64);
pyt_7 * v34 = ((*a0)).f_script;
bool v35 = (v34) == (((pyt_7 *)NULL));
v33 = v35;
}
if (v33) {
break;
}
py_nonnull(a0, "compiler/program.pylos", 67);
((*a0)).f_scripted = true;
py_nonnull(a0, "compiler/program.pylos", 68);
((*a0)).f_scripting = true;
py_nonnull(a0, "compiler/program.pylos", 69);
((*a0)).f_args = ((pyt_25 *)NULL);
py_nonnull(a0, "compiler/program.pylos", 70);
pyt_28 * v36 = ((*a0)).f_last;
py_nonnull(a0, "compiler/program.pylos", 71);
((*a0)).f_current = v36;
pyt_10 v37 = pyf_arena();
py_nonnull(a0, "compiler/program.pylos", 73);
pyt_8 * v38 = ((*a0)).f_files;
py_nonnull(a0, "compiler/program.pylos", 73);
pyt_24 * v39 = ((*a0)).f_void_ty;
pyt_22 * v40 = pyf_new_body((&(v37)), a0, v38, v39);
py_nonnull(v40, "compiler/program.pylos", 74);
((*v40)).f_script = true;
py_nonnull(v40, "compiler/program.pylos", 75);
py_nonnull(v40, "compiler/program.pylos", 75);
bool v41 = ((*v40)).f_emit;
if (v41) {
py_nonnull(a0, "compiler/program.pylos", 75);
bool v42 = ((bool)!(((*a0)).f_tests));
v41 = v42;
}
((*v40)).f_emit = v41;
py_nonnull(a0, "compiler/program.pylos", 76);
pyt_7 * v43 = ((*a0)).f_script;
bool v44 = pyf_statements(v40, v43);
py_nonnull(a0, "compiler/program.pylos", 77);
((*a0)).f_scripting = false;
py_nonnull(a0, "compiler/program.pylos", 78);
pyt_12 * v45 = ((*a0)).f_bodies;
pyf_emit_body(v45, ((py_str){(const uint8_t *)"static void py_script(void)", 27}), v40);
pyf_drop_arena((&(v37)));
py_nonnull(a0, "compiler/program.pylos", 80);
v1 = ((*a0)).f_first;
bool v46 = (v36) != (((pyt_28 *)NULL));
if (v46) {
py_nonnull(v36, "compiler/program.pylos", 82);
v1 = ((*v36)).f_next;
}
}
py_nonnull(a0, "compiler/program.pylos", 85);
((*a0)).f_current = ((pyt_28 *)NULL);
}

static void pyf_finish_errors(pyt_29 * a0) {
py_nonnull(a0, "compiler/program.pylos", 89);
pyt_8 * v1 = ((*a0)).f_files;
py_nonnull(v1, "compiler/program.pylos", 89);
if (((*v1)).f_json) {
py_nonnull(a0, "compiler/program.pylos", 90);
pyt_10 * v2 = ((*a0)).f_mem;
py_nonnull(a0, "compiler/program.pylos", 90);
py_str v3 = pyf_content((&(((*a0)).f_reports)));
py_str v4 = pyf_json_report(v2, v3);
pyf_stdout(v4);
}
pyf_exit(INT64_C(1));
}

static void pyf_reject(pyt_8 * a0, int64_t a1, py_str a2) {
py_nonnull(a0, "compiler/program.pylos", 99);
pyt_29 * v1 = ((pyt_29 *)(((*a0)).f_program));
bool v2 = (v1) == (((pyt_29 *)NULL));
if (v2) {
pyf_fail(a0, a1, a2);
}
py_nonnull(v1, "compiler/program.pylos", 103);
pyt_30 * v3 = ((*v1)).f_reported;
for (;;) {
pyt_30 * v4 = v3;
bool v5 = (v4) != (((pyt_30 *)NULL));
bool v6 = v5;
if (v6) {
pyt_30 * v7 = v3;
py_nonnull(v7, "compiler/program.pylos", 104);
pyt_8 * v8 = ((*v7)).f_src;
bool v9 = (v8) != (a0);
bool v10 = v9;
if (!v10) {
pyt_30 * v11 = v3;
py_nonnull(v11, "compiler/program.pylos", 104);
int64_t v12 = ((*v11)).f_at;
bool v13 = (v12) != (a1);
v10 = v13;
}
v6 = v10;
}
if (!(v6)) break;
pyt_30 * v14 = v3;
py_nonnull(v14, "compiler/program.pylos", 105);
v3 = ((*v14)).f_next;
}
pyt_30 * v15 = v3;
bool v16 = (v15) == (((pyt_30 *)NULL));
if (v16) {
py_nonnull(v1, "compiler/program.pylos", 109);
pyt_10 * v17 = ((*v1)).f_mem;
uint8_t * v18 = pyf_take(v17, ((int64_t)sizeof(pyt_30)));
pyt_30 * v19 = ((pyt_30 *)(v18));
py_nonnull(v19, "compiler/program.pylos", 110);
((*v19)).f_src = a0;
py_nonnull(v19, "compiler/program.pylos", 111);
((*v19)).f_at = a1;
py_nonnull(v19, "compiler/program.pylos", 112);
py_nonnull(v1, "compiler/program.pylos", 112);
((*v19)).f_next = ((*v1)).f_reported;
py_nonnull(v1, "compiler/program.pylos", 113);
((*v1)).f_reported = v19;
py_str v20 = a2;
py_nonnull(v1, "compiler/program.pylos", 115);
pyt_28 * v21 = ((*v1)).f_making;
pyt_28 * v22 = v21;
bool v23 = (v22) == (((pyt_28 *)NULL));
bool v24 = v23;
if (v24) {
py_nonnull(v1, "compiler/program.pylos", 116);
bool v25 = ((bool)!(((*v1)).f_scripting));
v24 = v25;
}
if (v24) {
py_nonnull(v1, "compiler/program.pylos", 117);
v21 = ((*v1)).f_current;
}
pyt_28 * v26 = v21;
bool v27 = (v26) != (((pyt_28 *)NULL));
bool v28 = v27;
if (v28) {
pyt_28 * v29 = v21;
py_nonnull(v29, "compiler/program.pylos", 119);
pyt_25 * v30 = ((*v29)).f_args;
bool v31 = (v30) != (((pyt_25 *)NULL));
v28 = v31;
}
bool v32 = v28;
if (v32) {
pyt_28 * v33 = v21;
py_nonnull(v33, "compiler/program.pylos", 119);
pyt_8 * v34 = ((*v33)).f_site;
bool v35 = (v34) != (((pyt_8 *)NULL));
v32 = v35;
}
if (v32) {
py_nonnull(v1, "compiler/program.pylos", 120);
pyt_10 * v36 = ((*v1)).f_mem;
py_nonnull(v1, "compiler/program.pylos", 120);
pyt_10 * v37 = ((*v1)).f_mem;
pyt_28 * v38 = v21;
py_nonnull(v38, "compiler/program.pylos", 120);
pyt_8 * v39 = ((*v38)).f_site;
py_nonnull(v39, "compiler/program.pylos", 120);
py_str v40 = ((*v39)).f_path;
py_str v41 = pyf_display_text(v37, v40);
py_nonnull(v1, "compiler/program.pylos", 120);
pyt_10 * v42 = ((*v1)).f_mem;
pyt_28 * v43 = v21;
py_nonnull(v43, "compiler/program.pylos", 120);
pyt_8 * v44 = ((*v43)).f_site;
pyt_28 * v45 = v21;
py_nonnull(v45, "compiler/program.pylos", 120);
int64_t v46 = ((*v45)).f_site_at;
int64_t v47 = pyf_location(v44, v46);
py_str v48 = pyf_number(v42, v47);
py_str v49 = pyf_cat3(v36, v41, ((py_str){(const uint8_t *)":", 1}), v48);
py_nonnull(v1, "compiler/program.pylos", 121);
pyt_10 * v50 = ((*v1)).f_mem;
pyt_28 * v51 = v21;
py_nonnull(v51, "compiler/program.pylos", 121);
pyt_7 * v52 = ((*v51)).f_n;
py_nonnull(v52, "compiler/program.pylos", 121);
py_str v53 = ((*v52)).f_name;
pyt_28 * v54 = v21;
py_nonnull(v54, "compiler/program.pylos", 121);
pyt_25 * v55 = ((*v54)).f_args;
py_str v56 = pyf_type_list(v1, v55);
py_str v57 = pyf_cat5(v50, a2, ((py_str){(const uint8_t *)", in ", 5}), v53, ((py_str){(const uint8_t *)"[", 1}), v56);
v20 = v57;
py_nonnull(v1, "compiler/program.pylos", 122);
pyt_10 * v58 = ((*v1)).f_mem;
py_str v59 = v20;
py_str v60 = v49;
py_str v61 = pyf_cat4(v58, v59, ((py_str){(const uint8_t *)"] needed at ", 12}), v60, ((py_str){NULL, 0}));
v20 = v61;
}
py_str v62 = v20;
py_str v63 = pyf_diagnostic(a0, a1, v62);
py_nonnull(a0, "compiler/program.pylos", 125);
if (((*a0)).f_json) {
py_nonnull(v1, "compiler/program.pylos", 126);
int64_t v64 = ((*v1)).f_errors;
bool v65 = (v64) > (INT64_C(0));
if (v65) {
py_nonnull(v1, "compiler/program.pylos", 127);
pyf_push_byte((&(((*v1)).f_reports)), UINT64_C(44));
}
py_nonnull(v1, "compiler/program.pylos", 129);
pyf_put((&(((*v1)).f_reports)), v63);
}
else {
py_nonnull(v1, "compiler/program.pylos", 131);
pyt_10 * v66 = ((*v1)).f_mem;
py_str v67 = pyf_cat(v66, v63, ((py_str){(const uint8_t *)"\012", 1}));
pyf_stderr(v67);
}
py_nonnull(v1, "compiler/program.pylos", 133);
int64_t v68 = ((*v1)).f_errors;
int64_t v69 = (int64_t)(((uint64_t)(v68) + (uint64_t)(INT64_C(1))));
((*v1)).f_errors = v69;
}
pyf_resume(v1);
}

static void pyf_resume(pyt_29 * a0) {
py_nonnull(a0, "compiler/program.pylos", 139);
((*a0)).f_checking = true;
py_nonnull(a0, "compiler/program.pylos", 140);
((*a0)).f_making = ((pyt_28 *)NULL);
py_nonnull(a0, "compiler/program.pylos", 141);
((*a0)).f_scripting = false;
py_nonnull(a0, "compiler/program.pylos", 142);
int64_t v1 = ((*a0)).f_attempts;
int64_t v2 = (int64_t)(((uint64_t)(v1) + (uint64_t)(INT64_C(1))));
((*a0)).f_attempts = v2;
py_nonnull(a0, "compiler/program.pylos", 143);
pyt_28 * v3 = ((*a0)).f_current;
bool v4 = (v3) != (((pyt_28 *)NULL));
bool v5 = v4;
if (v5) {
py_nonnull(a0, "compiler/program.pylos", 143);
int64_t v6 = ((*a0)).f_errors;
bool v7 = (v6) < (INT64_C(20));
v5 = v7;
}
bool v8 = v5;
if (v8) {
py_nonnull(a0, "compiler/program.pylos", 143);
int64_t v9 = ((*a0)).f_attempts;
bool v10 = (v9) < (INT64_C(200));
v8 = v10;
}
if (v8) {
py_nonnull(a0, "compiler/program.pylos", 144);
pyt_28 * v11 = ((*a0)).f_current;
py_nonnull(v11, "compiler/program.pylos", 144);
pyt_28 * v12 = ((*v11)).f_next;
pyf_lower_from(a0, v12);
}
pyf_finish_errors(a0);
}

static py_str pyf_type_list(pyt_29 * a0, pyt_25 * a1) {
py_nonnull(a0, "compiler/program.pylos", 150);
pyt_10 * v1 = ((*a0)).f_mem;
pyt_12 v2 = pyf_buffer(v1);
pyt_25 * v3 = a1;
for (;;) {
pyt_25 * v4 = v3;
bool v5 = (v4) != (((pyt_25 *)NULL));
if (!(v5)) break;
pyt_25 * v6 = v3;
bool v7 = (v6) != (a1);
if (v7) {
pyf_put((&(v2)), ((py_str){(const uint8_t *)", ", 2}));
}
pyt_25 * v8 = v3;
py_nonnull(v8, "compiler/program.pylos", 156);
pyt_24 * v9 = ((*v8)).f_ty;
py_nonnull(v9, "compiler/program.pylos", 156);
py_str v10 = ((*v9)).f_name;
pyf_put((&(v2)), v10);
pyt_25 * v11 = v3;
py_nonnull(v11, "compiler/program.pylos", 157);
v3 = ((*v11)).f_next;
}
int64_t v12 = (v2).f_size;
bool v13 = (v12) > (INT64_C(100));
if (v13) {
py_nonnull(a0, "compiler/program.pylos", 160);
pyt_10 * v14 = ((*a0)).f_mem;
py_str v15 = pyf_content((&(v2)));
py_bounds(0, INT64_C(100), (v15).len, "compiler/program.pylos", 160);
py_str v16 = (py_str){0 ? (v15).data + 0 : (v15).data, INT64_C(100) - 0};
py_str v17 = pyf_cat(v14, v16, ((py_str){(const uint8_t *)"...", 3}));
return v17;
}
py_str v18 = pyf_content((&(v2)));
return v18;
}

static void pyf_functions(pyt_29 * a0, pyt_8 * a1, pyt_12 * a2, pyt_12 * a3) {
py_nonnull(a0, "compiler/program.pylos", 166);
((*a0)).f_files = a1;
py_nonnull(a0, "compiler/program.pylos", 167);
((*a0)).f_bodies = a2;
py_nonnull(a0, "compiler/program.pylos", 168);
((*a0)).f_entry = a3;
py_nonnull(a0, "compiler/program.pylos", 169);
pyt_28 * v1 = ((*a0)).f_first;
pyf_lower_from(a0, v1);
py_nonnull(a0, "compiler/program.pylos", 170);
int64_t v2 = ((*a0)).f_errors;
bool v3 = (v2) > (INT64_C(0));
if (v3) {
pyf_finish_errors(a0);
}
py_nonnull(a0, "compiler/program.pylos", 173);
int64_t v4 = ((*a0)).f_test_id;
py_nonnull(a0, "compiler/program.pylos", 174);
if (((*a0)).f_checking) {
return;
}
pyt_28 * v5 = pyf_global(a0, ((py_str){(const uint8_t *)"main", 4}));
py_nonnull(a0, "compiler/program.pylos", 178);
if (((*a0)).f_tests) {
py_nonnull(a0, "compiler/program.pylos", 179);
pyt_10 * v6 = ((*a0)).f_mem;
py_nonnull(a0, "compiler/program.pylos", 179);
pyt_10 * v7 = ((*a0)).f_mem;
py_str v8 = pyf_number(v7, v4);
py_str v9 = pyf_cat3(v6, ((py_str){(const uint8_t *)"puts(\"", 6}), v8, ((py_str){(const uint8_t *)" passed\");\012", 11}));
pyf_put(a3, v9);
}
else {
bool v10 = (v5) != (((pyt_28 *)NULL));
bool v11 = v10;
if (v11) {
py_nonnull(v5, "compiler/program.pylos", 180);
pyt_7 * v12 = ((*v5)).f_n;
py_nonnull(v12, "compiler/program.pylos", 180);
int32_t v13 = ((*v12)).f_kind;
bool v14 = (v13) == (5);
v11 = v14;
}
if (v11) {
py_nonnull(v5, "compiler/program.pylos", 181);
pyt_24 * v15 = ((*v5)).f_ty;
py_nonnull(a0, "compiler/program.pylos", 181);
bool v16 = (v15) == (((*a0)).f_void_ty);
if (v16) {
pyf_put(a3, ((py_str){(const uint8_t *)"pyf_main();\012", 12}));
}
else {
pyf_put(a3, ((py_str){(const uint8_t *)"return py_finish((int)pyf_main());\012", 35}));
}
}
else {
py_nonnull(a0, "compiler/program.pylos", 186);
pyt_7 * v17 = ((*a0)).f_script;
bool v18 = (v17) != (((pyt_7 *)NULL));
if (v18) {
pyf_put(a3, ((py_str){(const uint8_t *)"py_script();\012", 13}));
}
}
}
}

static py_str pyf_lower(pyt_10 * a0, pyt_8 * a1, bool a2, bool a3) {
int64_t v1 = INT64_C(0);
pyt_8 * v2 = a1;
for (;;) {
pyt_8 * v3 = v2;
bool v4 = (v3) != (((pyt_8 *)NULL));
if (!(v4)) break;
int64_t v5 = v1;
pyt_8 * v6 = v2;
py_nonnull(v6, "compiler/program.pylos", 195);
pyt_7 * v7 = ((*v6)).f_root;
int64_t v8 = pyf_expr_count(v7);
int64_t v9 = (int64_t)(((uint64_t)(v5) + (uint64_t)(v8)));
v1 = v9;
pyt_8 * v10 = v2;
py_nonnull(v10, "compiler/program.pylos", 196);
v2 = ((*v10)).f_next;
}
int64_t v11 = v1;
pyt_29 * v12 = pyf_new_program(a0, v11, a2, a3);
pyt_12 v13 = pyf_buffer(a0);
pyt_12 v14 = pyf_buffer(a0);
pyt_12 v15 = pyf_buffer(a0);
pyt_12 v16 = pyf_buffer(a0);
pyt_12 v17 = pyf_buffer(a0);
py_nonnull(v12, "compiler/program.pylos", 204);
((*v12)).f_files = a1;
py_nonnull(v12, "compiler/program.pylos", 205);
pyt_12 v18 = pyf_buffer(a0);
((*v12)).f_reports = v18;
v2 = a1;
for (;;) {
pyt_8 * v19 = v2;
bool v20 = (v19) != (((pyt_8 *)NULL));
if (!(v20)) break;
pyt_8 * v21 = v2;
py_nonnull(v21, "compiler/program.pylos", 208);
uint8_t * v22 = ((uint8_t *)(v12));
((*v21)).f_program = v22;
pyt_8 * v23 = v2;
py_nonnull(v23, "compiler/program.pylos", 209);
v2 = ((*v23)).f_next;
}
pyf_signatures(v12, a1, (&(v13)));
pyf_constants(v12, (&(v14)), (&(v15)));
pyf_functions(v12, a1, (&(v16)), (&(v17)));
pyt_12 v24 = pyf_buffer(a0);
if (a3) {
pyf_definitions(v12, (&(v24)));
return ((py_str){NULL, 0});
}
int64_t v25 = (pyc_runtime_header).len;
int64_t v26 = (int64_t)(((uint64_t)(v25) + (uint64_t)(INT64_C(1))));
int64_t v27 = (int64_t)(((uint64_t)(v26) + (uint64_t)((v16).f_size)));
int64_t v28 = (int64_t)(((uint64_t)(v27) + (uint64_t)((v13).f_size)));
int64_t v29 = (int64_t)(((uint64_t)(v28) + (uint64_t)((v14).f_size)));
int64_t v30 = (int64_t)(((uint64_t)(v29) + (uint64_t)((v15).f_size)));
int64_t v31 = (int64_t)(((uint64_t)(v30) + (uint64_t)((v17).f_size)));
int64_t v32 = (int64_t)(((uint64_t)(v31) + (uint64_t)(INT64_C(1024))));
pyf_reserve((&(v24)), v32);
pyf_put((&(v24)), pyc_runtime_header);
pyf_push_byte((&(v24)), UINT64_C(10));
pyf_definitions(v12, (&(v24)));
py_str v33 = pyf_content((&(v14)));
pyf_put((&(v24)), v33);
py_str v34 = pyf_content((&(v13)));
pyf_put((&(v24)), v34);
py_nonnull(v12, "compiler/program.pylos", 227);
pyt_28 * v35 = ((*v12)).f_first;
for (;;) {
pyt_28 * v36 = v35;
bool v37 = (v36) != (((pyt_28 *)NULL));
if (!(v37)) break;
pyt_28 * v38 = v35;
py_nonnull(v38, "compiler/program.pylos", 229);
if (((*v38)).f_spawned) {
pyt_28 * v39 = v35;
pyf_wrapper(v39, (&(v24)));
}
pyt_28 * v40 = v35;
py_nonnull(v40, "compiler/program.pylos", 232);
v35 = ((*v40)).f_next;
}
py_str v41 = pyf_content((&(v16)));
pyf_put((&(v24)), v41);
pyf_put((&(v24)), ((py_str){(const uint8_t *)"int main(int argc, char **argv) {\012py_start(argc, argv);\012", 56}));
py_str v42 = pyf_content((&(v15)));
pyf_put((&(v24)), v42);
py_str v43 = pyf_content((&(v17)));
pyf_put((&(v24)), v43);
pyf_put((&(v24)), ((py_str){(const uint8_t *)"return py_finish(0);\012}\012", 23}));
py_str v44 = pyf_content((&(v24)));
return v44;
}

static void pyf_enqueue(pyt_13 * a0, pyt_28 * a1) {
py_nonnull(a0, "compiler/constants.pylos", 11);
pyt_28 * v1 = ((*a0)).f_head;
bool v2 = (v1) == (((pyt_28 *)NULL));
if (v2) {
py_nonnull(a0, "compiler/constants.pylos", 12);
((*a0)).f_head = a1;
}
else {
py_nonnull(a0, "compiler/constants.pylos", 14);
pyt_28 * v3 = ((*a0)).f_tail;
py_nonnull(v3, "compiler/constants.pylos", 14);
((*v3)).f_ready = a1;
}
py_nonnull(a0, "compiler/constants.pylos", 16);
((*a0)).f_tail = a1;
}

static void pyf_dependencies(pyt_29 * a0, pyt_28 * a1, pyt_7 * a2) {
py_nonnull(a2, "compiler/constants.pylos", 20);
int32_t v1 = ((*a2)).f_kind;
bool v2 = (v1) == (32);
if (v2) {
py_nonnull(a2, "compiler/constants.pylos", 22);
py_str v3 = ((*a2)).f_name;
pyt_28 * v4 = pyf_global(a0, v3);
bool v5 = (v4) != (((pyt_28 *)NULL));
bool v6 = v5;
if (v6) {
py_nonnull(v4, "compiler/constants.pylos", 23);
pyt_7 * v7 = ((*v4)).f_n;
py_nonnull(v7, "compiler/constants.pylos", 23);
int32_t v8 = ((*v7)).f_kind;
bool v9 = (v8) == (7);
v6 = v9;
}
if (v6) {
py_nonnull(a0, "compiler/constants.pylos", 24);
pyt_10 * v10 = ((*a0)).f_mem;
uint8_t * v11 = pyf_take(v10, ((int64_t)sizeof(pyt_27)));
pyt_27 * v12 = ((pyt_27 *)(v11));
py_nonnull(v12, "compiler/constants.pylos", 25);
((*v12)).f_user = a1;
py_nonnull(v12, "compiler/constants.pylos", 26);
py_nonnull(v4, "compiler/constants.pylos", 26);
((*v12)).f_next = ((*v4)).f_users;
py_nonnull(v4, "compiler/constants.pylos", 27);
((*v4)).f_users = v12;
py_nonnull(a1, "compiler/constants.pylos", 28);
int64_t v13 = ((*a1)).f_missing;
int64_t v14 = (int64_t)(((uint64_t)(v13) + (uint64_t)(INT64_C(1))));
((*a1)).f_missing = v14;
}
}
else {
bool v15 = (v1) == (27);
bool v16 = v15;
if (!v16) {
bool v17 = (v1) == (28);
v16 = v17;
}
bool v18 = v16;
if (!v18) {
bool v19 = (v1) == (30);
v18 = v19;
}
bool v20 = v18;
if (!v20) {
bool v21 = (v1) == (29);
v20 = v21;
}
bool v22 = v20;
if (!v22) {
bool v23 = (v1) == (48);
v22 = v23;
}
bool v24 = v22;
if (!v24) {
bool v25 = (v1) == (31);
v24 = v25;
}
if (v24) {
return;
}
else {
bool v26 = (v1) == (40);
bool v27 = v26;
if (!v27) {
bool v28 = (v1) == (42);
v27 = v28;
}
bool v29 = v27;
if (!v29) {
bool v30 = (v1) == (37);
v29 = v30;
}
bool v31 = v29;
if (!v31) {
bool v32 = (v1) == (33);
bool v33 = v32;
if (v33) {
py_nonnull(a2, "compiler/constants.pylos", 32);
py_str v34 = ((*a2)).f_name;
bool v35 = !py_str_eq(v34, ((py_str){(const uint8_t *)"*", 1}));
v33 = v35;
}
bool v36 = v33;
if (v36) {
py_nonnull(a2, "compiler/constants.pylos", 32);
py_str v37 = ((*a2)).f_name;
bool v38 = !py_str_eq(v37, ((py_str){(const uint8_t *)"&", 1}));
v36 = v38;
}
v31 = v36;
}
if (v31) {
py_nonnull(a2, "compiler/constants.pylos", 33);
pyt_7 * v39 = ((*a2)).f_a;
pyf_dependencies(a0, a1, v39);
}
else {
bool v40 = (v1) == (34);
if (v40) {
py_nonnull(a2, "compiler/constants.pylos", 35);
pyt_7 * v41 = ((*a2)).f_a;
pyf_dependencies(a0, a1, v41);
py_nonnull(a2, "compiler/constants.pylos", 36);
pyt_7 * v42 = ((*a2)).f_b;
pyf_dependencies(a0, a1, v42);
}
else {
bool v43 = (v1) == (43);
bool v44 = v43;
if (!v44) {
bool v45 = (v1) == (41);
v44 = v45;
}
if (v44) {
py_nonnull(a2, "compiler/constants.pylos", 38);
pyt_7 * v46 = ((*a2)).f_a;
for (;;) {
pyt_7 * v47 = v46;
bool v48 = (v47) != (((pyt_7 *)NULL));
if (!(v48)) break;
bool v49 = (v1) == (41);
if (v49) {
pyt_7 * v50 = v46;
pyf_dependencies(a0, a1, v50);
}
else {
pyt_7 * v51 = v46;
py_nonnull(v51, "compiler/constants.pylos", 43);
pyt_7 * v52 = ((*v51)).f_a;
pyf_dependencies(a0, a1, v52);
}
pyt_7 * v53 = v46;
py_nonnull(v53, "compiler/constants.pylos", 45);
v46 = ((*v53)).f_next;
}
}
else {
py_nonnull(a1, "compiler/constants.pylos", 48);
pyt_8 * v54 = ((*a1)).f_src;
py_nonnull(a2, "compiler/constants.pylos", 48);
int64_t v55 = ((*a2)).f_at;
pyf_reject(v54, v55, ((py_str){(const uint8_t *)"expected a constant expression", 30}));
}
}
}
}
}
}

static void pyf_constants(pyt_29 * a0, pyt_12 * a1, pyt_12 * a2) {
pyt_13 v1 = {0};
v1.f_head = ((pyt_28 *)NULL);
v1.f_tail = ((pyt_28 *)NULL);
py_nonnull(a0, "compiler/constants.pylos", 54);
pyt_28 * v2 = ((*a0)).f_first;
for (;;) {
pyt_28 * v3 = v2;
bool v4 = (v3) != (((pyt_28 *)NULL));
if (!(v4)) break;
pyt_28 * v5 = v2;
py_nonnull(v5, "compiler/constants.pylos", 56);
pyt_7 * v6 = ((*v5)).f_n;
py_nonnull(v6, "compiler/constants.pylos", 56);
int32_t v7 = ((*v6)).f_kind;
bool v8 = (v7) == (7);
if (v8) {
pyt_28 * v9 = v2;
pyt_28 * v10 = v2;
py_nonnull(v10, "compiler/constants.pylos", 57);
pyt_7 * v11 = ((*v10)).f_n;
py_nonnull(v11, "compiler/constants.pylos", 57);
pyt_7 * v12 = ((*v11)).f_b;
pyf_dependencies(a0, v9, v12);
pyt_28 * v13 = v2;
py_nonnull(v13, "compiler/constants.pylos", 58);
int64_t v14 = ((*v13)).f_missing;
bool v15 = (v14) == (INT64_C(0));
if (v15) {
pyt_28 * v16 = v2;
pyf_enqueue((&(v1)), v16);
}
}
pyt_28 * v17 = v2;
py_nonnull(v17, "compiler/constants.pylos", 62);
v2 = ((*v17)).f_next;
}
pyt_10 v18 = pyf_arena();
for (;;) {
pyt_28 * v19 = (v1).f_head;
bool v20 = (v19) != (((pyt_28 *)NULL));
if (!(v20)) break;
v2 = (v1).f_head;
pyt_28 * v21 = v2;
py_nonnull(v21, "compiler/constants.pylos", 68);
(v1).f_head = ((*v21)).f_ready;
pyt_28 * v22 = v2;
py_nonnull(v22, "compiler/constants.pylos", 69);
pyt_7 * v23 = ((*v22)).f_n;
pyt_24 * v24 = ((pyt_24 *)NULL);
py_nonnull(v23, "compiler/constants.pylos", 71);
pyt_7 * v25 = ((*v23)).f_a;
bool v26 = (v25) != (((pyt_7 *)NULL));
if (v26) {
pyt_28 * v27 = v2;
py_nonnull(v27, "compiler/constants.pylos", 72);
pyt_8 * v28 = ((*v27)).f_src;
py_nonnull(v23, "compiler/constants.pylos", 72);
pyt_7 * v29 = ((*v23)).f_a;
py_nonnull(v23, "compiler/constants.pylos", 72);
int64_t v30 = ((*v23)).f_at;
pyt_24 * v31 = pyf_resolve_at(a0, v28, v29, v30);
v24 = v31;
}
pyt_28 * v32 = v2;
py_nonnull(v32, "compiler/constants.pylos", 74);
pyt_8 * v33 = ((*v32)).f_src;
py_nonnull(a0, "compiler/constants.pylos", 74);
pyt_24 * v34 = ((*a0)).f_void_ty;
pyt_22 * v35 = pyf_new_body((&(v18)), a0, v33, v34);
py_nonnull(v35, "compiler/constants.pylos", 75);
((*v35)).f_constant = true;
py_nonnull(v23, "compiler/constants.pylos", 76);
pyt_7 * v36 = ((*v23)).f_b;
pyt_24 * v37 = v24;
pyt_18 v38 = pyf_value(v35, v36, v37);
pyt_28 * v39 = v2;
py_nonnull(v39, "compiler/constants.pylos", 77);
((*v39)).f_ty = (v38).f_ty;
py_nonnull(a0, "compiler/constants.pylos", 78);
bool v40 = ((bool)!(((*a0)).f_checking));
if (v40) {
py_nonnull((v38).f_ty, "compiler/constants.pylos", 79);
py_str v41 = ((*(v38).f_ty)).f_c;
py_nonnull(v23, "compiler/constants.pylos", 79);
py_str v42 = ((*v23)).f_name;
py_str v43 = pyf_cat5((&(v18)), ((py_str){(const uint8_t *)"static ", 7}), v41, ((py_str){(const uint8_t *)" pyc_", 5}), v42, ((py_str){(const uint8_t *)";\012", 2}));
pyf_put(a1, v43);
pyf_put(a2, ((py_str){(const uint8_t *)"{\012", 2}));
py_nonnull(v35, "compiler/constants.pylos", 81);
py_str v44 = pyf_content((&(((*v35)).f_out)));
pyf_put(a2, v44);
py_nonnull(v23, "compiler/constants.pylos", 82);
py_str v45 = ((*v23)).f_name;
py_str v46 = pyf_cat5((&(v18)), ((py_str){(const uint8_t *)"pyc_", 4}), v45, ((py_str){(const uint8_t *)" = ", 3}), (v38).f_code, ((py_str){(const uint8_t *)";\012}\012", 4}));
pyf_put(a2, v46);
}
pyt_28 * v47 = v2;
py_nonnull(v47, "compiler/constants.pylos", 84);
pyt_27 * v48 = ((*v47)).f_users;
for (;;) {
pyt_27 * v49 = v48;
bool v50 = (v49) != (((pyt_27 *)NULL));
if (!(v50)) break;
pyt_27 * v51 = v48;
py_nonnull(v51, "compiler/constants.pylos", 86);
pyt_28 * v52 = ((*v51)).f_user;
py_nonnull(v52, "compiler/constants.pylos", 86);
int64_t v53 = ((*v52)).f_missing;
int64_t v54 = (int64_t)(((uint64_t)(v53) - (uint64_t)(INT64_C(1))));
((*v52)).f_missing = v54;
pyt_27 * v55 = v48;
py_nonnull(v55, "compiler/constants.pylos", 87);
pyt_28 * v56 = ((*v55)).f_user;
py_nonnull(v56, "compiler/constants.pylos", 87);
int64_t v57 = ((*v56)).f_missing;
bool v58 = (v57) == (INT64_C(0));
if (v58) {
pyt_27 * v59 = v48;
py_nonnull(v59, "compiler/constants.pylos", 88);
pyt_28 * v60 = ((*v59)).f_user;
pyf_enqueue((&(v1)), v60);
}
pyt_27 * v61 = v48;
py_nonnull(v61, "compiler/constants.pylos", 90);
v48 = ((*v61)).f_next;
}
}
py_nonnull(a0, "compiler/constants.pylos", 93);
v2 = ((*a0)).f_first;
for (;;) {
pyt_28 * v62 = v2;
bool v63 = (v62) != (((pyt_28 *)NULL));
if (!(v63)) break;
pyt_28 * v64 = v2;
py_nonnull(v64, "compiler/constants.pylos", 95);
int64_t v65 = ((*v64)).f_missing;
bool v66 = (v65) != (INT64_C(0));
if (v66) {
pyt_28 * v67 = v2;
py_nonnull(v67, "compiler/constants.pylos", 96);
pyt_8 * v68 = ((*v67)).f_src;
pyt_28 * v69 = v2;
py_nonnull(v69, "compiler/constants.pylos", 96);
pyt_7 * v70 = ((*v69)).f_n;
py_nonnull(v70, "compiler/constants.pylos", 96);
int64_t v71 = ((*v70)).f_at;
py_nonnull(a0, "compiler/constants.pylos", 96);
pyt_10 * v72 = ((*a0)).f_mem;
pyt_28 * v73 = v2;
py_nonnull(v73, "compiler/constants.pylos", 96);
pyt_7 * v74 = ((*v73)).f_n;
py_nonnull(v74, "compiler/constants.pylos", 96);
py_str v75 = ((*v74)).f_name;
py_str v76 = pyf_cat3(v72, ((py_str){(const uint8_t *)"cyclic constant dependency for '", 32}), v75, ((py_str){(const uint8_t *)"'", 1}));
pyf_reject(v68, v71, v76);
}
pyt_28 * v77 = v2;
py_nonnull(v77, "compiler/constants.pylos", 98);
v2 = ((*v77)).f_next;
}
{
pyf_drop_arena((&(v18)));
}
}

static void pyf_method_name(pyt_29 * a0, pyt_28 * a1) {
py_nonnull(a1, "compiler/decl.pylos", 7);
pyt_7 * v1 = ((*a1)).f_n;
py_nonnull(v1, "compiler/decl.pylos", 8);
py_str v2 = ((*v1)).f_name;
int64_t v3 = pyf_method_dot(v2);
bool v4 = (v3) < (INT64_C(0));
if (v4) {
return;
}
py_nonnull(v1, "compiler/decl.pylos", 12);
py_str v5 = ((*v1)).f_name;
py_bounds(0, v3, (v5).len, "compiler/decl.pylos", 12);
py_str v6 = (py_str){0 ? (v5).data + 0 : (v5).data, v3 - 0};
pyt_24 * v7 = pyf_builtin_type(a0, v6);
bool v8 = (v7) != (((pyt_24 *)NULL));
if (v8) {
py_nonnull(v1, "compiler/decl.pylos", 14);
py_nonnull(a0, "compiler/decl.pylos", 14);
pyt_10 * v9 = ((*a0)).f_mem;
py_nonnull(v7, "compiler/decl.pylos", 14);
py_str v10 = ((*v7)).f_name;
py_nonnull(v1, "compiler/decl.pylos", 14);
py_str v11 = ((*v1)).f_name;
int64_t v12 = (int64_t)(((uint64_t)(v3) + (uint64_t)(INT64_C(1))));
py_bounds(v12, (v11).len, (v11).len, "compiler/decl.pylos", 14);
py_str v13 = (py_str){v12 ? (v11).data + v12 : (v11).data, (v11).len - v12};
py_str v14 = pyf_cat3(v9, v10, ((py_str){(const uint8_t *)".", 1}), v13);
((*v1)).f_name = v14;
}
py_nonnull(a0, "compiler/decl.pylos", 16);
int64_t v15 = ((*a0)).f_type_id;
int64_t v16 = (int64_t)(((uint64_t)(v15) + (uint64_t)(INT64_C(1))));
((*a0)).f_type_id = v16;
py_nonnull(a1, "compiler/decl.pylos", 17);
py_nonnull(v1, "compiler/decl.pylos", 17);
py_str v17 = ((*v1)).f_name;
py_nonnull(a0, "compiler/decl.pylos", 17);
int64_t v18 = ((*a0)).f_type_id;
py_str v19 = pyf_c_symbol(a0, v17, v18);
((*a1)).f_symbol = v19;
}

static void pyf_method_owner(pyt_29 * a0, pyt_28 * a1) {
py_nonnull(a1, "compiler/decl.pylos", 21);
pyt_7 * v1 = ((*a1)).f_n;
py_nonnull(v1, "compiler/decl.pylos", 21);
py_str v2 = ((*v1)).f_name;
int64_t v3 = pyf_method_dot(v2);
bool v4 = (v3) < (INT64_C(0));
if (v4) {
return;
}
py_nonnull(a1, "compiler/decl.pylos", 25);
pyt_7 * v5 = ((*a1)).f_n;
py_nonnull(v5, "compiler/decl.pylos", 25);
py_str v6 = ((*v5)).f_name;
py_bounds(0, v3, (v6).len, "compiler/decl.pylos", 25);
py_str v7 = (py_str){0 ? (v6).data + 0 : (v6).data, v3 - 0};
pyt_28 * v8 = pyf_global(a0, v7);
bool v9 = py_str_eq(v7, ((py_str){(const uint8_t *)"void", 4}));
bool v10 = v9;
if (!v10) {
pyt_24 * v11 = pyf_builtin_type(a0, v7);
bool v12 = (v11) == (((pyt_24 *)NULL));
bool v13 = v12;
if (v13) {
bool v14 = (v8) == (((pyt_28 *)NULL));
bool v15 = v14;
if (!v15) {
py_nonnull(v8, "compiler/decl.pylos", 27);
pyt_7 * v16 = ((*v8)).f_n;
py_nonnull(v16, "compiler/decl.pylos", 27);
int32_t v17 = ((*v16)).f_kind;
bool v18 = (v17) != (1);
bool v19 = v18;
if (v19) {
py_nonnull(v8, "compiler/decl.pylos", 27);
pyt_7 * v20 = ((*v8)).f_n;
py_nonnull(v20, "compiler/decl.pylos", 27);
int32_t v21 = ((*v20)).f_kind;
bool v22 = (v21) != (2);
v19 = v22;
}
v15 = v19;
}
v13 = v15;
}
v10 = v13;
}
if (v10) {
py_nonnull(a1, "compiler/decl.pylos", 28);
pyt_8 * v23 = ((*a1)).f_src;
py_nonnull(a1, "compiler/decl.pylos", 28);
pyt_7 * v24 = ((*a1)).f_n;
py_nonnull(v24, "compiler/decl.pylos", 28);
int64_t v25 = ((*v24)).f_at;
py_nonnull(a0, "compiler/decl.pylos", 28);
pyt_10 * v26 = ((*a0)).f_mem;
py_str v27 = pyf_cat3(v26, ((py_str){(const uint8_t *)"unknown type '", 14}), v7, ((py_str){(const uint8_t *)"'", 1}));
pyf_reject(v23, v25, v27);
}
}

static void pyf_duplicate(pyt_29 * a0, pyt_28 * a1, pyt_28 * a2) {
pyt_28 * v1 = a1;
pyt_28 * v2 = a2;
py_nonnull(a1, "compiler/decl.pylos", 37);
pyt_8 * v3 = ((*a1)).f_src;
py_nonnull(v3, "compiler/decl.pylos", 37);
py_str v4 = ((*v3)).f_path;
int64_t v5 = py_index(INT64_C(0), (v4).len, "compiler/decl.pylos", 37);
uint8_t v6 = (v4).data[v5];
bool v7 = (v6) == (UINT64_C(60));
if (v7) {
v1 = a2;
v2 = a1;
}
py_nonnull(a0, "compiler/decl.pylos", 41);
pyt_10 * v8 = ((*a0)).f_mem;
pyt_28 * v9 = v1;
py_nonnull(v9, "compiler/decl.pylos", 41);
pyt_7 * v10 = ((*v9)).f_n;
py_nonnull(v10, "compiler/decl.pylos", 41);
py_str v11 = ((*v10)).f_name;
py_str v12 = pyf_cat3(v8, ((py_str){(const uint8_t *)"'", 1}), v11, ((py_str){(const uint8_t *)"'", 1}));
py_nonnull(a0, "compiler/decl.pylos", 42);
pyt_10 * v13 = ((*a0)).f_mem;
pyt_28 * v14 = v2;
py_nonnull(v14, "compiler/decl.pylos", 42);
pyt_8 * v15 = ((*v14)).f_src;
py_nonnull(v15, "compiler/decl.pylos", 42);
py_str v16 = ((*v15)).f_path;
py_str v17 = pyf_display_text(v13, v16);
int64_t v18 = py_index(INT64_C(0), (v17).len, "compiler/decl.pylos", 43);
uint8_t v19 = (v17).data[v18];
bool v20 = (v19) == (UINT64_C(60));
if (v20) {
int64_t v21 = (v17).len;
int64_t v22 = (int64_t)(((uint64_t)(v21) - (uint64_t)(INT64_C(1))));
py_bounds(INT64_C(1), v22, (v17).len, "compiler/decl.pylos", 44);
py_str v23 = (py_str){INT64_C(1) ? (v17).data + INT64_C(1) : (v17).data, v22 - INT64_C(1)};
pyt_28 * v24 = v1;
py_nonnull(v24, "compiler/decl.pylos", 45);
pyt_8 * v25 = ((*v24)).f_src;
pyt_28 * v26 = v1;
py_nonnull(v26, "compiler/decl.pylos", 45);
pyt_7 * v27 = ((*v26)).f_n;
py_nonnull(v27, "compiler/decl.pylos", 45);
int64_t v28 = ((*v27)).f_at;
py_nonnull(a0, "compiler/decl.pylos", 45);
pyt_10 * v29 = ((*a0)).f_mem;
py_nonnull(a0, "compiler/decl.pylos", 45);
pyt_10 * v30 = ((*a0)).f_mem;
py_str v31 = pyf_cat3(v30, ((py_str){(const uint8_t *)", ", 2}), v23, ((py_str){(const uint8_t *)" already defines it", 19}));
py_str v32 = pyf_cat4(v29, ((py_str){(const uint8_t *)"duplicate declaration ", 22}), v12, v31, ((py_str){(const uint8_t *)". Choose another name", 21}));
pyf_reject(v25, v28, v32);
}
py_nonnull(a0, "compiler/decl.pylos", 47);
pyt_10 * v33 = ((*a0)).f_mem;
py_nonnull(a0, "compiler/decl.pylos", 47);
pyt_10 * v34 = ((*a0)).f_mem;
pyt_28 * v35 = v2;
py_nonnull(v35, "compiler/decl.pylos", 47);
pyt_8 * v36 = ((*v35)).f_src;
pyt_28 * v37 = v2;
py_nonnull(v37, "compiler/decl.pylos", 47);
pyt_7 * v38 = ((*v37)).f_n;
py_nonnull(v38, "compiler/decl.pylos", 47);
int64_t v39 = ((*v38)).f_at;
int64_t v40 = pyf_location(v36, v39);
py_str v41 = pyf_number(v34, v40);
py_str v42 = pyf_cat3(v33, v17, ((py_str){(const uint8_t *)":", 1}), v41);
pyt_28 * v43 = v1;
py_nonnull(v43, "compiler/decl.pylos", 48);
pyt_8 * v44 = ((*v43)).f_src;
pyt_28 * v45 = v1;
py_nonnull(v45, "compiler/decl.pylos", 48);
pyt_7 * v46 = ((*v45)).f_n;
py_nonnull(v46, "compiler/decl.pylos", 48);
int64_t v47 = ((*v46)).f_at;
py_nonnull(a0, "compiler/decl.pylos", 48);
pyt_10 * v48 = ((*a0)).f_mem;
py_str v49 = pyf_cat4(v48, ((py_str){(const uint8_t *)"duplicate declaration ", 22}), v12, ((py_str){(const uint8_t *)", first declared at ", 20}), v42);
pyf_reject(v44, v47, v49);
}

static pyt_28 * pyf_declaration(pyt_29 * a0, pyt_8 * a1, pyt_7 * a2) {
py_nonnull(a0, "compiler/decl.pylos", 52);
pyt_10 * v1 = ((*a0)).f_mem;
uint8_t * v2 = pyf_take(v1, ((int64_t)sizeof(pyt_28)));
pyt_28 * v3 = ((pyt_28 *)(v2));
py_nonnull(v3, "compiler/decl.pylos", 53);
((*v3)).f_src = a1;
py_nonnull(v3, "compiler/decl.pylos", 54);
((*v3)).f_n = a2;
py_nonnull(v3, "compiler/decl.pylos", 55);
py_nonnull(a2, "compiler/decl.pylos", 55);
((*v3)).f_symbol = ((*a2)).f_name;
py_nonnull(a2, "compiler/decl.pylos", 56);
int32_t v4 = ((*a2)).f_kind;
bool v5 = (v4) == (5);
if (v5) {
pyf_method_name(a0, v3);
}
py_nonnull(a2, "compiler/decl.pylos", 59);
pyt_7 * v6 = ((*a2)).f_d;
py_nonnull(a2, "compiler/decl.pylos", 60);
int32_t v7 = ((*a2)).f_kind;
bool v8 = (v7) == (5);
bool v9 = v8;
if (!v9) {
py_nonnull(a2, "compiler/decl.pylos", 60);
int32_t v10 = ((*a2)).f_kind;
bool v11 = (v10) == (1);
v9 = v11;
}
if (v9) {
for (;;) {
pyt_7 * v12 = v6;
bool v13 = (v12) != (((pyt_7 *)NULL));
if (!(v13)) break;
pyt_7 * v14 = v6;
py_nonnull(v14, "compiler/decl.pylos", 62);
pyt_7 * v15 = ((*v14)).f_next;
for (;;) {
pyt_7 * v16 = v15;
bool v17 = (v16) != (((pyt_7 *)NULL));
if (!(v17)) break;
pyt_7 * v18 = v15;
py_nonnull(v18, "compiler/decl.pylos", 64);
py_str v19 = ((*v18)).f_name;
pyt_7 * v20 = v6;
py_nonnull(v20, "compiler/decl.pylos", 64);
bool v21 = py_str_eq(v19, ((*v20)).f_name);
if (v21) {
pyt_7 * v22 = v15;
py_nonnull(v22, "compiler/decl.pylos", 65);
int64_t v23 = ((*v22)).f_at;
py_nonnull(a0, "compiler/decl.pylos", 65);
pyt_10 * v24 = ((*a0)).f_mem;
pyt_7 * v25 = v15;
py_nonnull(v25, "compiler/decl.pylos", 65);
py_str v26 = ((*v25)).f_name;
py_str v27 = pyf_cat3(v24, ((py_str){(const uint8_t *)"duplicate type parameter '", 26}), v26, ((py_str){(const uint8_t *)"'", 1}));
pyf_reject(a1, v23, v27);
}
pyt_7 * v28 = v15;
py_nonnull(v28, "compiler/decl.pylos", 67);
v15 = ((*v28)).f_next;
}
pyt_7 * v29 = v6;
py_nonnull(v29, "compiler/decl.pylos", 69);
py_str v30 = ((*v29)).f_name;
pyt_24 * v31 = pyf_builtin_type(a0, v30);
bool v32 = (v31) != (((pyt_24 *)NULL));
if (v32) {
pyt_7 * v33 = v6;
py_nonnull(v33, "compiler/decl.pylos", 70);
int64_t v34 = ((*v33)).f_at;
py_nonnull(a0, "compiler/decl.pylos", 70);
pyt_10 * v35 = ((*a0)).f_mem;
pyt_7 * v36 = v6;
py_nonnull(v36, "compiler/decl.pylos", 70);
py_str v37 = ((*v36)).f_name;
py_str v38 = pyf_cat3(v35, ((py_str){(const uint8_t *)"'", 1}), v37, ((py_str){(const uint8_t *)"' is a built-in name", 20}));
pyf_reject(a1, v34, v38);
}
pyt_7 * v39 = v6;
py_nonnull(v39, "compiler/decl.pylos", 72);
v6 = ((*v39)).f_next;
}
}
py_nonnull(a0, "compiler/decl.pylos", 75);
pyt_28 * v40 = ((*a0)).f_first;
bool v41 = (v40) == (((pyt_28 *)NULL));
if (v41) {
py_nonnull(a0, "compiler/decl.pylos", 76);
((*a0)).f_first = v3;
}
else {
py_nonnull(a0, "compiler/decl.pylos", 78);
pyt_28 * v42 = ((*a0)).f_last;
py_nonnull(v42, "compiler/decl.pylos", 78);
((*v42)).f_next = v3;
}
py_nonnull(a0, "compiler/decl.pylos", 80);
((*a0)).f_last = v3;
py_nonnull(a2, "compiler/decl.pylos", 81);
int32_t v43 = ((*a2)).f_kind;
bool v44 = (v43) != (6);
if (v44) {
py_nonnull(a2, "compiler/decl.pylos", 82);
py_str v45 = ((*a2)).f_name;
pyt_24 * v46 = pyf_builtin_type(a0, v45);
bool v47 = (v46) != (((pyt_24 *)NULL));
bool v48 = v47;
if (!v48) {
py_nonnull(a2, "compiler/decl.pylos", 82);
py_str v49 = ((*a2)).f_name;
bool v50 = pyf_intrinsic(v49);
v48 = v50;
}
if (v48) {
py_nonnull(a2, "compiler/decl.pylos", 83);
int64_t v51 = ((*a2)).f_at;
py_nonnull(a0, "compiler/decl.pylos", 83);
pyt_10 * v52 = ((*a0)).f_mem;
py_nonnull(a2, "compiler/decl.pylos", 83);
py_str v53 = ((*a2)).f_name;
py_str v54 = pyf_cat3(v52, ((py_str){(const uint8_t *)"'", 1}), v53, ((py_str){(const uint8_t *)"' is a built-in name", 20}));
pyf_reject(a1, v51, v54);
}
py_nonnull(a2, "compiler/decl.pylos", 85);
py_str v55 = ((*a2)).f_name;
pyt_28 * v56 = pyf_global(a0, v55);
bool v57 = (v56) != (((pyt_28 *)NULL));
bool v58 = v57;
if (v58) {
py_nonnull(v56, "compiler/decl.pylos", 86);
pyt_7 * v59 = ((*v56)).f_n;
py_nonnull(v59, "compiler/decl.pylos", 86);
int32_t v60 = ((*v59)).f_kind;
bool v61 = (v60) == (5);
v58 = v61;
}
bool v62 = v58;
if (v62) {
py_nonnull(v56, "compiler/decl.pylos", 86);
pyt_7 * v63 = ((*v56)).f_n;
py_nonnull(v63, "compiler/decl.pylos", 86);
v62 = ((*v63)).f_flag;
}
bool v64 = v62;
if (v64) {
py_nonnull(a2, "compiler/decl.pylos", 86);
int32_t v65 = ((*a2)).f_kind;
bool v66 = (v65) == (5);
v64 = v66;
}
bool v67 = v64;
if (v67) {
py_nonnull(a2, "compiler/decl.pylos", 86);
v67 = ((*a2)).f_flag;
}
if (v67) {
py_nonnull(v3, "compiler/decl.pylos", 88);
((*v3)).f_instances = v56;
return v3;
}
bool v68 = (v56) != (((pyt_28 *)NULL));
if (v68) {
pyf_duplicate(a0, v3, v56);
}
py_nonnull(a2, "compiler/decl.pylos", 94);
py_str v69 = ((*a2)).f_name;
py_nonnull(a0, "compiler/decl.pylos", 94);
pyt_39 v70 = ((*a0)).f_names;
int64_t v71 = (v70).len;
int64_t v72 = pyf_bucket(v69, v71);
py_nonnull(v3, "compiler/decl.pylos", 95);
py_nonnull(a0, "compiler/decl.pylos", 95);
pyt_39 v73 = ((*a0)).f_names;
int64_t v74 = py_index(v72, (v73).len, "compiler/decl.pylos", 95);
((*v3)).f_chain = (v73).data[v74];
py_nonnull(a0, "compiler/decl.pylos", 96);
pyt_39 v75 = ((*a0)).f_names;
int64_t v76 = py_index(v72, (v75).len, "compiler/decl.pylos", 96);
(v75).data[v76] = v3;
}
return v3;
}

static void pyf_collect(pyt_29 * a0, pyt_8 * a1) {
pyt_4 v1 = {0};
v1.f_first = ((pyt_7 *)NULL);
v1.f_last = ((pyt_7 *)NULL);
pyt_8 * v2 = a1;
for (;;) {
pyt_8 * v3 = v2;
bool v4 = (v3) != (((pyt_8 *)NULL));
if (!(v4)) break;
pyt_8 * v5 = v2;
py_nonnull(v5, "compiler/decl.pylos", 105);
pyt_7 * v6 = ((*v5)).f_root;
for (;;) {
pyt_7 * v7 = v6;
bool v8 = (v7) != (((pyt_7 *)NULL));
if (!(v8)) break;
pyt_7 * v9 = v6;
py_nonnull(v9, "compiler/decl.pylos", 107);
int32_t v10 = ((*v9)).f_kind;
bool v11 = (v10) == (5);
bool v12 = v11;
if (!v12) {
bool v13 = (v10) == (1);
v12 = v13;
}
bool v14 = v12;
if (!v14) {
bool v15 = (v10) == (2);
v14 = v15;
}
bool v16 = v14;
if (!v16) {
bool v17 = (v10) == (6);
v16 = v17;
}
bool v18 = v16;
if (!v18) {
bool v19 = (v10) == (7);
v18 = v19;
}
if (v18) {
pyt_8 * v20 = v2;
pyt_7 * v21 = v6;
pyt_28 * v22 = pyf_declaration(a0, v20, v21);
bool v23 = (v10) == (1);
bool v24 = v23;
if (v24) {
pyt_7 * v25 = v6;
py_nonnull(v25, "compiler/decl.pylos", 110);
pyt_7 * v26 = ((*v25)).f_d;
bool v27 = (v26) == (((pyt_7 *)NULL));
v24 = v27;
}
if (v24) {
py_nonnull(v22, "compiler/decl.pylos", 111);
pyt_7 * v28 = v6;
py_nonnull(v28, "compiler/decl.pylos", 111);
py_str v29 = ((*v28)).f_name;
pyt_24 * v30 = pyf_aggregate(a0, 8, v29, ((pyt_24 *)NULL));
((*v22)).f_ty = v30;
py_nonnull(v22, "compiler/decl.pylos", 112);
pyt_24 * v31 = ((*v22)).f_ty;
py_nonnull(v31, "compiler/decl.pylos", 112);
((*v31)).f_src = v2;
py_nonnull(v22, "compiler/decl.pylos", 113);
pyt_24 * v32 = ((*v22)).f_ty;
py_nonnull(v32, "compiler/decl.pylos", 113);
pyt_7 * v33 = v6;
py_nonnull(v33, "compiler/decl.pylos", 113);
((*v32)).f_at = ((*v33)).f_at;
}
else {
bool v34 = (v10) == (2);
if (v34) {
pyt_7 * v35 = v6;
py_nonnull(v35, "compiler/decl.pylos", 115);
pyt_7 * v36 = ((*v35)).f_a;
bool v37 = (v36) == (((pyt_7 *)NULL));
if (v37) {
pyt_8 * v38 = v2;
pyt_7 * v39 = v6;
py_nonnull(v39, "compiler/decl.pylos", 116);
int64_t v40 = ((*v39)).f_at;
pyf_reject(v38, v40, ((py_str){(const uint8_t *)"an enum needs at least one variant", 34}));
}
py_nonnull(v22, "compiler/decl.pylos", 118);
pyt_7 * v41 = v6;
py_nonnull(v41, "compiler/decl.pylos", 118);
py_str v42 = ((*v41)).f_name;
pyt_24 * v43 = pyf_new_type(a0, 7, v42, ((py_str){(const uint8_t *)"int32_t", 7}), INT64_C(4));
((*v22)).f_ty = v43;
}
else {
bool v44 = (v10) == (5);
bool v45 = v44;
if (v45) {
pyt_7 * v46 = v6;
py_nonnull(v46, "compiler/decl.pylos", 119);
py_str v47 = ((*v46)).f_name;
bool v48 = py_str_eq(v47, ((py_str){(const uint8_t *)"main", 4}));
v45 = v48;
}
bool v49 = v45;
if (v49) {
pyt_7 * v50 = v6;
py_nonnull(v50, "compiler/decl.pylos", 119);
bool v51 = ((*v50)).f_flag;
if (!v51) {
pyt_7 * v52 = v6;
py_nonnull(v52, "compiler/decl.pylos", 119);
pyt_7 * v53 = ((*v52)).f_d;
bool v54 = (v53) != (((pyt_7 *)NULL));
v51 = v54;
}
bool v55 = v51;
if (!v55) {
pyt_8 * v56 = v2;
bool v57 = (v56) != (a1);
v55 = v57;
}
v49 = v55;
}
if (v49) {
pyt_8 * v58 = v2;
pyt_7 * v59 = v6;
py_nonnull(v59, "compiler/decl.pylos", 120);
int64_t v60 = ((*v59)).f_at;
pyf_reject(v58, v60, ((py_str){(const uint8_t *)"main must be an ordinary function defined in the entry file", 59}));
}
}
}
}
else {
bool v61 = (v10) != (0);
if (v61) {
py_nonnull(a0, "compiler/decl.pylos", 124);
pyt_10 * v62 = ((*a0)).f_mem;
uint8_t * v63 = pyf_take(v62, ((int64_t)sizeof(pyt_7)));
pyt_7 * v64 = ((pyt_7 *)(v63));
py_nonnull(v64, "compiler/decl.pylos", 125);
pyt_7 * v65 = v6;
py_nonnull(v65, "compiler/decl.pylos", 125);
(*v64) = (*v65);
py_nonnull(v64, "compiler/decl.pylos", 126);
((*v64)).f_next = ((pyt_7 *)NULL);
pyf_append_node((&(v1)), v64);
}
}
pyt_7 * v66 = v6;
py_nonnull(v66, "compiler/decl.pylos", 129);
v6 = ((*v66)).f_next;
}
pyt_8 * v67 = v2;
py_nonnull(v67, "compiler/decl.pylos", 131);
v2 = ((*v67)).f_next;
}
py_nonnull(a0, "compiler/decl.pylos", 133);
((*a0)).f_script = (v1).f_first;
}

static pyt_26 * pyf_members(pyt_29 * a0, pyt_28 * a1) {
py_nonnull(a1, "compiler/decl.pylos", 137);
pyt_7 * v1 = ((*a1)).f_n;
py_nonnull(v1, "compiler/decl.pylos", 137);
int32_t v2 = ((*v1)).f_kind;
pyt_26 * v3 = ((pyt_26 *)NULL);
pyt_26 * v4 = ((pyt_26 *)NULL);
py_nonnull(a1, "compiler/decl.pylos", 140);
pyt_7 * v5 = ((*a1)).f_n;
py_nonnull(v5, "compiler/decl.pylos", 140);
pyt_7 * v6 = ((*v5)).f_a;
int64_t v7 = INT64_C(0);
for (;;) {
pyt_7 * v8 = v6;
bool v9 = (v8) != (((pyt_7 *)NULL));
if (!(v9)) break;
pyt_26 * v10 = v3;
for (;;) {
pyt_26 * v11 = v10;
bool v12 = (v11) != (((pyt_26 *)NULL));
if (!(v12)) break;
pyt_26 * v13 = v10;
py_nonnull(v13, "compiler/decl.pylos", 145);
py_str v14 = ((*v13)).f_name;
pyt_7 * v15 = v6;
py_nonnull(v15, "compiler/decl.pylos", 145);
bool v16 = py_str_eq(v14, ((*v15)).f_name);
if (v16) {
py_str v17 = ((py_str){(const uint8_t *)"duplicate field '", 17});
bool v18 = (v2) == (5);
if (v18) {
v17 = ((py_str){(const uint8_t *)"duplicate parameter '", 21});
}
bool v19 = (v2) == (2);
if (v19) {
py_nonnull(a1, "compiler/decl.pylos", 151);
pyt_8 * v20 = ((*a1)).f_src;
py_nonnull(a1, "compiler/decl.pylos", 151);
pyt_7 * v21 = ((*a1)).f_n;
py_nonnull(v21, "compiler/decl.pylos", 151);
int64_t v22 = ((*v21)).f_at;
py_nonnull(a0, "compiler/decl.pylos", 151);
pyt_10 * v23 = ((*a0)).f_mem;
pyt_7 * v24 = v6;
py_nonnull(v24, "compiler/decl.pylos", 151);
py_str v25 = ((*v24)).f_name;
py_str v26 = pyf_cat3(v23, ((py_str){(const uint8_t *)"duplicate variant '", 19}), v25, ((py_str){(const uint8_t *)"'", 1}));
pyf_reject(v20, v22, v26);
}
py_nonnull(a1, "compiler/decl.pylos", 153);
pyt_8 * v27 = ((*a1)).f_src;
pyt_7 * v28 = v6;
py_nonnull(v28, "compiler/decl.pylos", 153);
int64_t v29 = ((*v28)).f_at;
py_nonnull(a0, "compiler/decl.pylos", 153);
pyt_10 * v30 = ((*a0)).f_mem;
py_str v31 = v17;
pyt_7 * v32 = v6;
py_nonnull(v32, "compiler/decl.pylos", 153);
py_str v33 = ((*v32)).f_name;
py_str v34 = pyf_cat3(v30, v31, v33, ((py_str){(const uint8_t *)"'", 1}));
pyf_reject(v27, v29, v34);
}
pyt_26 * v35 = v10;
py_nonnull(v35, "compiler/decl.pylos", 155);
v10 = ((*v35)).f_next;
}
py_nonnull(a0, "compiler/decl.pylos", 157);
pyt_10 * v36 = ((*a0)).f_mem;
uint8_t * v37 = pyf_take(v36, ((int64_t)sizeof(pyt_26)));
pyt_26 * v38 = ((pyt_26 *)(v37));
py_nonnull(v38, "compiler/decl.pylos", 158);
pyt_7 * v39 = v6;
py_nonnull(v39, "compiler/decl.pylos", 158);
((*v38)).f_name = ((*v39)).f_name;
py_nonnull(v38, "compiler/decl.pylos", 159);
((*v38)).f_index = v7;
bool v40 = (v2) == (2);
if (v40) {
py_nonnull(v38, "compiler/decl.pylos", 161);
py_nonnull(a1, "compiler/decl.pylos", 161);
((*v38)).f_ty = ((*a1)).f_ty;
}
else {
py_nonnull(v38, "compiler/decl.pylos", 163);
py_nonnull(a1, "compiler/decl.pylos", 163);
pyt_8 * v41 = ((*a1)).f_src;
pyt_7 * v42 = v6;
py_nonnull(v42, "compiler/decl.pylos", 163);
pyt_7 * v43 = ((*v42)).f_a;
pyt_7 * v44 = v6;
py_nonnull(v44, "compiler/decl.pylos", 163);
int64_t v45 = ((*v44)).f_at;
pyt_24 * v46 = pyf_resolve_at(a0, v41, v43, v45);
((*v38)).f_ty = v46;
}
pyt_26 * v47 = v4;
bool v48 = (v47) == (((pyt_26 *)NULL));
if (v48) {
v3 = v38;
}
else {
pyt_26 * v49 = v4;
py_nonnull(v49, "compiler/decl.pylos", 168);
((*v49)).f_next = v38;
}
v4 = v38;
int64_t v50 = v7;
int64_t v51 = (int64_t)(((uint64_t)(v50) + (uint64_t)(INT64_C(1))));
v7 = v51;
pyt_7 * v52 = v6;
py_nonnull(v52, "compiler/decl.pylos", 172);
v6 = ((*v52)).f_next;
}
bool v53 = (v2) != (5);
if (v53) {
py_nonnull(a1, "compiler/decl.pylos", 175);
pyt_24 * v54 = ((*a1)).f_ty;
py_nonnull(v54, "compiler/decl.pylos", 175);
((*v54)).f_count = v7;
}
pyt_26 * v55 = v3;
return v55;
}

static void pyf_parameter_list(pyt_12 * a0, pyt_26 * a1, bool a2) {
bool v1 = (a1) == (((pyt_26 *)NULL));
if (v1) {
if (a2) {
pyf_put(a0, ((py_str){(const uint8_t *)"uint8_t dummy", 13}));
}
else {
pyf_put(a0, ((py_str){(const uint8_t *)"void", 4}));
}
}
pyt_26 * v2 = a1;
for (;;) {
pyt_26 * v3 = v2;
bool v4 = (v3) != (((pyt_26 *)NULL));
if (!(v4)) break;
pyt_26 * v5 = v2;
bool v6 = (v5) != (a1);
if (v6) {
if (a2) {
pyf_put(a0, ((py_str){(const uint8_t *)"; ", 2}));
}
else {
pyf_put(a0, ((py_str){(const uint8_t *)", ", 2}));
}
}
pyt_26 * v7 = v2;
py_nonnull(v7, "compiler/decl.pylos", 197);
pyt_24 * v8 = ((*v7)).f_ty;
py_nonnull(v8, "compiler/decl.pylos", 197);
py_str v9 = ((*v8)).f_c;
pyf_put(a0, v9);
pyf_put(a0, ((py_str){(const uint8_t *)" a", 2}));
py_nonnull(a0, "compiler/decl.pylos", 199);
pyt_10 * v10 = ((*a0)).f_mem;
pyt_26 * v11 = v2;
py_nonnull(v11, "compiler/decl.pylos", 199);
int64_t v12 = ((*v11)).f_index;
py_str v13 = pyf_number(v10, v12);
pyf_put(a0, v13);
pyt_26 * v14 = v2;
py_nonnull(v14, "compiler/decl.pylos", 200);
v2 = ((*v14)).f_next;
}
}

static bool pyf_math_builtin(pyt_29 * a0, pyt_28 * a1) {
py_nonnull(a1, "compiler/decl.pylos", 208);
pyt_24 * v1 = ((*a1)).f_ty;
py_nonnull(a0, "compiler/decl.pylos", 208);
bool v2 = (v1) != (((*a0)).f_float_ty);
bool v3 = v2;
if (!v3) {
py_nonnull(a1, "compiler/decl.pylos", 208);
pyt_26 * v4 = ((*a1)).f_params;
bool v5 = (v4) == (((pyt_26 *)NULL));
v3 = v5;
}
bool v6 = v3;
if (!v6) {
py_nonnull(a1, "compiler/decl.pylos", 208);
pyt_26 * v7 = ((*a1)).f_params;
py_nonnull(v7, "compiler/decl.pylos", 208);
pyt_24 * v8 = ((*v7)).f_ty;
py_nonnull(a0, "compiler/decl.pylos", 208);
bool v9 = (v8) != (((*a0)).f_float_ty);
v6 = v9;
}
bool v10 = v6;
if (!v10) {
py_nonnull(a1, "compiler/decl.pylos", 208);
pyt_26 * v11 = ((*a1)).f_params;
py_nonnull(v11, "compiler/decl.pylos", 208);
pyt_26 * v12 = ((*v11)).f_next;
bool v13 = (v12) != (((pyt_26 *)NULL));
v10 = v13;
}
if (v10) {
return false;
}
for (int64_t v14 = 0; v14 < 5; ++v14) {
py_str v15 = (pyc_math_builtins).data[v14];
py_nonnull(a1, "compiler/decl.pylos", 212);
pyt_7 * v16 = ((*a1)).f_n;
py_nonnull(v16, "compiler/decl.pylos", 212);
py_str v17 = ((*v16)).f_name;
py_nonnull(a1, "compiler/decl.pylos", 212);
pyt_7 * v18 = ((*a1)).f_n;
py_nonnull(v18, "compiler/decl.pylos", 212);
py_str v19 = ((*v18)).f_name;
int64_t v20 = pyf_method_dot(v19);
int64_t v21 = (int64_t)(((uint64_t)(v20) + (uint64_t)(INT64_C(1))));
py_bounds(v21, (v17).len, (v17).len, "compiler/decl.pylos", 212);
py_str v22 = (py_str){v21 ? (v17).data + v21 : (v17).data, (v17).len - v21};
bool v23 = py_str_eq(v15, v22);
if (v23) {
return true;
}
}
return false;
}

static void pyf_signature(pyt_29 * a0, pyt_28 * a1, pyt_12 * a2) {
py_nonnull(a1, "compiler/decl.pylos", 224);
pyt_7 * v1 = ((*a1)).f_n;
py_nonnull(a1, "compiler/decl.pylos", 225);
pyt_26 * v2 = pyf_members(a0, a1);
((*a1)).f_params = v2;
py_nonnull(a1, "compiler/decl.pylos", 226);
py_nonnull(a1, "compiler/decl.pylos", 226);
pyt_8 * v3 = ((*a1)).f_src;
py_nonnull(v1, "compiler/decl.pylos", 226);
pyt_7 * v4 = ((*v1)).f_b;
py_nonnull(v1, "compiler/decl.pylos", 226);
int64_t v5 = ((*v1)).f_at;
pyt_24 * v6 = pyf_result_type(a0, v3, v4, v5);
((*a1)).f_ty = v6;
py_nonnull(v1, "compiler/decl.pylos", 227);
py_str v7 = ((*v1)).f_name;
bool v8 = py_str_eq(v7, ((py_str){(const uint8_t *)"main", 4}));
bool v9 = v8;
if (v9) {
py_nonnull(a1, "compiler/decl.pylos", 227);
pyt_26 * v10 = ((*a1)).f_params;
bool v11 = (v10) != (((pyt_26 *)NULL));
bool v12 = v11;
if (!v12) {
py_nonnull(a1, "compiler/decl.pylos", 227);
pyt_24 * v13 = ((*a1)).f_ty;
py_nonnull(a0, "compiler/decl.pylos", 227);
bool v14 = (v13) != (((*a0)).f_void_ty);
bool v15 = v14;
if (v15) {
py_nonnull(a1, "compiler/decl.pylos", 227);
pyt_24 * v16 = ((*a1)).f_ty;
py_nonnull(a0, "compiler/decl.pylos", 227);
bool v17 = (v16) != (((*a0)).f_int_ty);
v15 = v17;
}
bool v18 = v15;
if (v18) {
py_nonnull(a1, "compiler/decl.pylos", 227);
pyt_24 * v19 = ((*a1)).f_ty;
py_nonnull(v19, "compiler/decl.pylos", 227);
py_str v20 = ((*v19)).f_name;
bool v21 = !py_str_eq(v20, ((py_str){(const uint8_t *)"i32", 3}));
v18 = v21;
}
v12 = v18;
}
v9 = v12;
}
if (v9) {
py_nonnull(a1, "compiler/decl.pylos", 228);
pyt_8 * v22 = ((*a1)).f_src;
py_nonnull(v1, "compiler/decl.pylos", 228);
int64_t v23 = ((*v1)).f_at;
pyf_reject(v22, v23, ((py_str){(const uint8_t *)"main takes no parameters and returns void, i32 or int", 53}));
}
py_nonnull(v1, "compiler/decl.pylos", 230);
if (((*v1)).f_flag) {
py_nonnull(v1, "compiler/decl.pylos", 231);
py_str v24 = ((*v1)).f_name;
py_nonnull(v1, "compiler/decl.pylos", 231);
py_str v25 = ((*v1)).f_name;
int64_t v26 = pyf_method_dot(v25);
int64_t v27 = (int64_t)(((uint64_t)(v26) + (uint64_t)(INT64_C(1))));
py_bounds(v27, (v24).len, (v24).len, "compiler/decl.pylos", 231);
py_str v28 = (py_str){v27 ? (v24).data + v27 : (v24).data, (v24).len - v27};
for (int64_t v29 = 0; v29 < 8; ++v29) {
py_str v30 = (pyc_variadic).data[v29];
bool v31 = py_str_eq(v28, v30);
if (v31) {
py_nonnull(a1, "compiler/decl.pylos", 234);
pyt_8 * v32 = ((*a1)).f_src;
py_nonnull(v1, "compiler/decl.pylos", 234);
int64_t v33 = ((*v1)).f_at;
py_nonnull(a0, "compiler/decl.pylos", 234);
pyt_10 * v34 = ((*a0)).f_mem;
py_str v35 = pyf_cat3(v34, ((py_str){(const uint8_t *)"'", 1}), v30, ((py_str){(const uint8_t *)"' takes variable arguments, which a declaration cannot express. Use print, format_int or format_float", 101}));
pyf_reject(v32, v33, v35);
}
}
py_nonnull(a1, "compiler/decl.pylos", 238);
pyt_26 * v36 = ((*a1)).f_params;
for (;;) {
pyt_26 * v37 = v36;
bool v38 = (v37) != (((pyt_26 *)NULL));
bool v39 = v38;
if (v39) {
pyt_26 * v40 = v36;
py_nonnull(v40, "compiler/decl.pylos", 239);
pyt_24 * v41 = ((*v40)).f_ty;
py_nonnull(v41, "compiler/decl.pylos", 239);
int32_t v42 = ((*v41)).f_kind;
bool v43 = (v42) != (12);
v39 = v43;
}
if (!(v39)) break;
pyt_26 * v44 = v36;
py_nonnull(v44, "compiler/decl.pylos", 240);
v36 = ((*v44)).f_next;
}
pyt_26 * v45 = v36;
bool v46 = (v45) != (((pyt_26 *)NULL));
bool v47 = v46;
if (!v47) {
py_nonnull(a1, "compiler/decl.pylos", 242);
pyt_24 * v48 = ((*a1)).f_ty;
py_nonnull(v48, "compiler/decl.pylos", 242);
int32_t v49 = ((*v48)).f_kind;
bool v50 = (v49) == (12);
v47 = v50;
}
if (v47) {
py_nonnull(a1, "compiler/decl.pylos", 243);
pyt_8 * v51 = ((*a1)).f_src;
py_nonnull(v1, "compiler/decl.pylos", 243);
int64_t v52 = ((*v1)).f_at;
pyf_reject(v51, v52, ((py_str){(const uint8_t *)"C has no optionals. Declare the plain type. A pointer can be null, as in if p == null { ... }", 93}));
}
}
py_nonnull(v1, "compiler/decl.pylos", 246);
bool v53 = ((*v1)).f_flag;
if (v53) {
py_nonnull(a1, "compiler/decl.pylos", 246);
pyt_28 * v54 = ((*a1)).f_instances;
bool v55 = (v54) != (((pyt_28 *)NULL));
v53 = v55;
}
if (v53) {
py_nonnull(a1, "compiler/decl.pylos", 247);
pyt_26 * v56 = ((*a1)).f_params;
py_nonnull(a1, "compiler/decl.pylos", 248);
pyt_28 * v57 = ((*a1)).f_instances;
py_nonnull(v57, "compiler/decl.pylos", 248);
pyt_26 * v58 = ((*v57)).f_params;
for (;;) {
pyt_26 * v59 = v56;
bool v60 = (v59) != (((pyt_26 *)NULL));
bool v61 = v60;
if (v61) {
pyt_26 * v62 = v58;
bool v63 = (v62) != (((pyt_26 *)NULL));
v61 = v63;
}
bool v64 = v61;
if (v64) {
pyt_26 * v65 = v56;
py_nonnull(v65, "compiler/decl.pylos", 249);
pyt_24 * v66 = ((*v65)).f_ty;
pyt_26 * v67 = v58;
py_nonnull(v67, "compiler/decl.pylos", 249);
bool v68 = (v66) == (((*v67)).f_ty);
v64 = v68;
}
if (!(v64)) break;
pyt_26 * v69 = v56;
py_nonnull(v69, "compiler/decl.pylos", 250);
v56 = ((*v69)).f_next;
pyt_26 * v70 = v58;
py_nonnull(v70, "compiler/decl.pylos", 251);
v58 = ((*v70)).f_next;
}
pyt_26 * v71 = v56;
bool v72 = (v71) != (((pyt_26 *)NULL));
bool v73 = v72;
if (!v73) {
pyt_26 * v74 = v58;
bool v75 = (v74) != (((pyt_26 *)NULL));
v73 = v75;
}
bool v76 = v73;
if (!v76) {
py_nonnull(a1, "compiler/decl.pylos", 253);
pyt_24 * v77 = ((*a1)).f_ty;
py_nonnull(a1, "compiler/decl.pylos", 253);
pyt_28 * v78 = ((*a1)).f_instances;
py_nonnull(v78, "compiler/decl.pylos", 253);
bool v79 = (v77) != (((*v78)).f_ty);
v76 = v79;
}
if (v76) {
py_nonnull(a1, "compiler/decl.pylos", 254);
pyt_8 * v80 = ((*a1)).f_src;
py_nonnull(v1, "compiler/decl.pylos", 254);
int64_t v81 = ((*v1)).f_at;
py_nonnull(a0, "compiler/decl.pylos", 254);
pyt_10 * v82 = ((*a0)).f_mem;
py_nonnull(v1, "compiler/decl.pylos", 254);
py_str v83 = ((*v1)).f_name;
py_str v84 = pyf_cat3(v82, ((py_str){(const uint8_t *)"'", 1}), v83, ((py_str){(const uint8_t *)"' is declared elsewhere with different types", 44}));
pyf_reject(v80, v81, v84);
}
return;
}
py_nonnull(a0, "compiler/decl.pylos", 258);
if (((*a0)).f_checking) {
return;
}
py_nonnull(a0, "compiler/decl.pylos", 261);
pyt_10 * v85 = ((*a0)).f_mem;
pyt_12 v86 = pyf_buffer(v85);
py_nonnull(v1, "compiler/decl.pylos", 262);
if (((*v1)).f_flag) {
pyf_put((&(v86)), ((py_str){(const uint8_t *)"extern ", 7}));
}
else {
pyf_put((&(v86)), ((py_str){(const uint8_t *)"static ", 7}));
}
py_nonnull(a1, "compiler/decl.pylos", 267);
pyt_24 * v87 = ((*a1)).f_ty;
py_nonnull(v87, "compiler/decl.pylos", 267);
py_str v88 = ((*v87)).f_c;
pyf_put((&(v86)), v88);
pyf_put((&(v86)), ((py_str){(const uint8_t *)" pyf_", 5}));
py_nonnull(a1, "compiler/decl.pylos", 269);
py_str v89 = ((*a1)).f_symbol;
pyf_put((&(v86)), v89);
pyf_put((&(v86)), ((py_str){(const uint8_t *)"(", 1}));
py_nonnull(a1, "compiler/decl.pylos", 271);
pyt_26 * v90 = ((*a1)).f_params;
pyf_parameter_list((&(v86)), v90, false);
pyf_put((&(v86)), ((py_str){(const uint8_t *)")", 1}));
py_nonnull(a1, "compiler/decl.pylos", 273);
py_str v91 = pyf_content((&(v86)));
((*a1)).f_signature = v91;
py_nonnull(v1, "compiler/decl.pylos", 274);
bool v92 = ((*v1)).f_flag;
if (v92) {
bool v93 = pyf_math_builtin(a0, a1);
v92 = v93;
}
if (v92) {
py_nonnull(a0, "compiler/decl.pylos", 276);
pyt_10 * v94 = ((*a0)).f_mem;
py_nonnull(a1, "compiler/decl.pylos", 276);
py_str v95 = ((*a1)).f_symbol;
py_nonnull(v1, "compiler/decl.pylos", 276);
py_str v96 = ((*v1)).f_name;
py_nonnull(v1, "compiler/decl.pylos", 276);
py_str v97 = ((*v1)).f_name;
int64_t v98 = pyf_method_dot(v97);
int64_t v99 = (int64_t)(((uint64_t)(v98) + (uint64_t)(INT64_C(1))));
py_bounds(v99, (v96).len, (v96).len, "compiler/decl.pylos", 276);
py_str v100 = (py_str){v99 ? (v96).data + v99 : (v96).data, (v96).len - v99};
py_str v101 = pyf_cat5(v94, ((py_str){(const uint8_t *)"static inline double pyf_", 25}), v95, ((py_str){(const uint8_t *)"(double x) { return __builtin_", 30}), v100, ((py_str){(const uint8_t *)"(x); }\012", 7}));
pyf_put(a2, v101);
return;
}
py_nonnull(a1, "compiler/decl.pylos", 279);
py_str v102 = ((*a1)).f_signature;
pyf_put(a2, v102);
py_nonnull(v1, "compiler/decl.pylos", 280);
if (((*v1)).f_flag) {
py_nonnull(a0, "compiler/decl.pylos", 281);
pyt_10 * v103 = ((*a0)).f_mem;
py_nonnull(v1, "compiler/decl.pylos", 281);
py_str v104 = ((*v1)).f_name;
py_nonnull(v1, "compiler/decl.pylos", 281);
py_str v105 = ((*v1)).f_name;
int64_t v106 = pyf_method_dot(v105);
int64_t v107 = (int64_t)(((uint64_t)(v106) + (uint64_t)(INT64_C(1))));
py_bounds(v107, (v104).len, (v104).len, "compiler/decl.pylos", 281);
py_str v108 = (py_str){v107 ? (v104).data + v107 : (v104).data, (v104).len - v107};
py_str v109 = pyf_cat3(v103, ((py_str){(const uint8_t *)" __asm__(PY_SYMBOL \"", 20}), v108, ((py_str){(const uint8_t *)"\")", 2}));
pyf_put(a2, v109);
}
pyf_put(a2, ((py_str){(const uint8_t *)";\012", 2}));
}

static void pyf_signatures(pyt_29 * a0, pyt_8 * a1, pyt_12 * a2) {
pyf_collect(a0, a1);
py_nonnull(a0, "compiler/decl.pylos", 288);
pyt_28 * v1 = ((*a0)).f_first;
py_nonnull(a0, "compiler/decl.pylos", 289);
((*a0)).f_prototypes = a2;
for (;;) {
pyt_28 * v2 = v1;
bool v3 = (v2) != (((pyt_28 *)NULL));
if (!(v3)) break;
pyt_28 * v4 = v1;
py_nonnull(v4, "compiler/decl.pylos", 291);
pyt_7 * v5 = ((*v4)).f_n;
py_nonnull(v5, "compiler/decl.pylos", 291);
int32_t v6 = ((*v5)).f_kind;
bool v7 = (v6) == (5);
if (v7) {
pyt_28 * v8 = v1;
pyf_method_owner(a0, v8);
}
pyt_28 * v9 = v1;
py_nonnull(v9, "compiler/decl.pylos", 295);
pyt_7 * v10 = ((*v9)).f_n;
py_nonnull(v10, "compiler/decl.pylos", 295);
pyt_7 * v11 = ((*v10)).f_d;
bool v12 = (v11) != (((pyt_7 *)NULL));
bool v13 = v12;
if (v13) {
bool v14 = (v6) == (1);
bool v15 = v14;
if (!v15) {
bool v16 = (v6) == (5);
v15 = v16;
}
v13 = v15;
}
bool v17 = v13;
if (!v17) {
pyt_28 * v18 = v1;
py_nonnull(v18, "compiler/decl.pylos", 295);
pyt_25 * v19 = ((*v18)).f_args;
bool v20 = (v19) != (((pyt_25 *)NULL));
v17 = v20;
}
if (v17) {
pyt_28 * v21 = v1;
py_nonnull(v21, "compiler/decl.pylos", 297);
v1 = ((*v21)).f_next;
continue;
}
bool v22 = (v6) == (1);
bool v23 = v22;
if (!v23) {
bool v24 = (v6) == (2);
v23 = v24;
}
if (v23) {
pyt_28 * v25 = v1;
py_nonnull(v25, "compiler/decl.pylos", 301);
pyt_24 * v26 = ((*v25)).f_ty;
py_nonnull(v26, "compiler/decl.pylos", 301);
pyt_28 * v27 = v1;
pyt_26 * v28 = pyf_members(a0, v27);
((*v26)).f_fields = v28;
}
else {
bool v29 = (v6) == (5);
if (v29) {
pyt_28 * v30 = v1;
pyf_signature(a0, v30, a2);
}
else {
bool v31 = (v6) == (6);
if (v31) {
pyt_28 * v32 = v1;
py_nonnull(v32, "compiler/decl.pylos", 305);
py_nonnull(a0, "compiler/decl.pylos", 305);
((*v32)).f_ty = ((*a0)).f_void_ty;
}
}
}
pyt_28 * v33 = v1;
py_nonnull(v33, "compiler/decl.pylos", 307);
v1 = ((*v33)).f_next;
}
pyt_28 * v34 = pyf_global(a0, ((py_str){(const uint8_t *)"main", 4}));
bool v35 = (v34) != (((pyt_28 *)NULL));
bool v36 = v35;
if (v36) {
py_nonnull(v34, "compiler/decl.pylos", 310);
pyt_7 * v37 = ((*v34)).f_n;
py_nonnull(v37, "compiler/decl.pylos", 310);
int32_t v38 = ((*v37)).f_kind;
bool v39 = (v38) == (5);
v36 = v39;
}
bool v40 = v36;
if (v40) {
py_nonnull(a0, "compiler/decl.pylos", 310);
pyt_7 * v41 = ((*a0)).f_script;
bool v42 = (v41) != (((pyt_7 *)NULL));
v40 = v42;
}
if (v40) {
py_nonnull(a0, "compiler/decl.pylos", 311);
pyt_7 * v43 = ((*a0)).f_script;
py_nonnull(v43, "compiler/decl.pylos", 311);
int64_t v44 = ((*v43)).f_at;
pyf_reject(a1, v44, ((py_str){(const uint8_t *)"choose top-level statements or fn main(), not both", 50}));
}
}

static void pyf_wrapper(pyt_28 * a0, pyt_12 * a1) {
py_nonnull(a1, "compiler/decl.pylos", 318);
pyt_10 * v1 = ((*a1)).f_mem;
py_nonnull(a0, "compiler/decl.pylos", 319);
py_str v2 = ((*a0)).f_symbol;
py_str v3 = pyf_cat(v1, ((py_str){(const uint8_t *)"pytask_", 7}), v2);
pyf_put(a1, ((py_str){(const uint8_t *)"typedef struct { ", 17}));
py_nonnull(a0, "compiler/decl.pylos", 322);
pyt_26 * v4 = ((*a0)).f_params;
pyf_parameter_list(a1, v4, true);
py_str v5 = pyf_cat5(v1, ((py_str){(const uint8_t *)"; } ", 4}), v3, ((py_str){(const uint8_t *)";\012static void *pyentry_", 23}), v2, ((py_str){(const uint8_t *)"(void *raw) {\012", 14}));
pyf_put(a1, v5);
py_str v6 = pyf_cat5(v1, v3, ((py_str){(const uint8_t *)" v = *(", 7}), v3, ((py_str){(const uint8_t *)" *)raw;\012free(raw);\012pyf_", 23}), v2);
pyf_put(a1, v6);
pyf_put(a1, ((py_str){(const uint8_t *)"(", 1}));
py_nonnull(a0, "compiler/decl.pylos", 326);
pyt_26 * v7 = ((*a0)).f_params;
for (;;) {
pyt_26 * v8 = v7;
bool v9 = (v8) != (((pyt_26 *)NULL));
if (!(v9)) break;
pyt_26 * v10 = v7;
py_nonnull(a0, "compiler/decl.pylos", 328);
bool v11 = (v10) != (((*a0)).f_params);
if (v11) {
pyf_put(a1, ((py_str){(const uint8_t *)", ", 2}));
}
pyt_26 * v12 = v7;
py_nonnull(v12, "compiler/decl.pylos", 331);
int64_t v13 = ((*v12)).f_index;
py_str v14 = pyf_number(v1, v13);
py_str v15 = pyf_cat(v1, ((py_str){(const uint8_t *)"v.a", 3}), v14);
pyf_put(a1, v15);
pyt_26 * v16 = v7;
py_nonnull(v16, "compiler/decl.pylos", 332);
v7 = ((*v16)).f_next;
}
py_str v17 = pyf_cat3(v1, ((py_str){(const uint8_t *)");\012return NULL;\012}\012static py_thread pyspawn_", 43}), v2, ((py_str){(const uint8_t *)"(", 1}));
pyf_put(a1, v17);
py_nonnull(a0, "compiler/decl.pylos", 335);
pyt_26 * v18 = ((*a0)).f_params;
pyf_parameter_list(a1, v18, false);
py_str v19 = pyf_cat3(v1, ((py_str){(const uint8_t *)") {\012", 4}), v3, ((py_str){(const uint8_t *)" *v = py_alloc(sizeof(*v), 1, \"spawn\", 0);\012", 43}));
pyf_put(a1, v19);
py_nonnull(a0, "compiler/decl.pylos", 337);
v7 = ((*a0)).f_params;
for (;;) {
pyt_26 * v20 = v7;
bool v21 = (v20) != (((pyt_26 *)NULL));
if (!(v21)) break;
pyt_26 * v22 = v7;
py_nonnull(v22, "compiler/decl.pylos", 339);
int64_t v23 = ((*v22)).f_index;
py_str v24 = pyf_number(v1, v23);
py_str v25 = pyf_cat5(v1, ((py_str){(const uint8_t *)"v->a", 4}), v24, ((py_str){(const uint8_t *)" = a", 4}), v24, ((py_str){(const uint8_t *)";\012", 2}));
pyf_put(a1, v25);
pyt_26 * v26 = v7;
py_nonnull(v26, "compiler/decl.pylos", 341);
v7 = ((*v26)).f_next;
}
py_str v27 = pyf_cat3(v1, ((py_str){(const uint8_t *)"return py_spawn(pyentry_", 24}), v2, ((py_str){(const uint8_t *)", v);\012}\012", 8}));
pyf_put(a1, v27);
}

static void pyf_leave(pyt_22 * a0) {
py_nonnull(a0, "compiler/stmt.pylos", 4);
py_nonnull(a0, "compiler/stmt.pylos", 4);
pyt_21 * v1 = ((*a0)).f_scope;
py_nonnull(v1, "compiler/stmt.pylos", 4);
((*a0)).f_scope = ((*v1)).f_prev;
pyf_line(a0, ((py_str){(const uint8_t *)"}", 1}));
}

static void pyf_defer_call(pyt_22 * a0, pyt_7 * a1) {
py_nonnull(a1, "compiler/stmt.pylos", 11);
pyt_7 * v1 = ((*a1)).f_a;
py_nonnull(v1, "compiler/stmt.pylos", 11);
int32_t v2 = ((*v1)).f_kind;
bool v3 = (v2) != (35);
bool v4 = v3;
if (v4) {
py_nonnull(a1, "compiler/stmt.pylos", 11);
pyt_7 * v5 = ((*a1)).f_a;
py_nonnull(v5, "compiler/stmt.pylos", 11);
int32_t v6 = ((*v5)).f_kind;
bool v7 = (v6) != (36);
v4 = v7;
}
if (v4) {
py_nonnull(a0, "compiler/stmt.pylos", 12);
pyt_8 * v8 = ((*a0)).f_src;
py_nonnull(a1, "compiler/stmt.pylos", 12);
pyt_7 * v9 = ((*a1)).f_a;
py_nonnull(v9, "compiler/stmt.pylos", 12);
int64_t v10 = ((*v9)).f_at;
pyf_reject(v8, v10, ((py_str){(const uint8_t *)"defer expects a call", 20}));
}
py_nonnull(a0, "compiler/stmt.pylos", 14);
pyt_12 v11 = ((*a0)).f_out;
py_nonnull(a0, "compiler/stmt.pylos", 15);
py_nonnull(a0, "compiler/stmt.pylos", 15);
pyt_10 * v12 = ((*a0)).f_mem;
pyt_12 v13 = pyf_buffer(v12);
((*a0)).f_out = v13;
pyf_line(a0, ((py_str){(const uint8_t *)"{", 1}));
py_nonnull(a1, "compiler/stmt.pylos", 17);
pyt_7 * v14 = ((*a1)).f_a;
pyt_18 v15 = pyf_expr(a0, v14, ((pyt_24 *)NULL));
pyf_line(a0, ((py_str){(const uint8_t *)"}", 1}));
py_nonnull(a0, "compiler/stmt.pylos", 19);
pyt_10 * v16 = ((*a0)).f_mem;
uint8_t * v17 = pyf_take(v16, ((int64_t)sizeof(pyt_20)));
pyt_20 * v18 = ((pyt_20 *)(v17));
py_nonnull(v18, "compiler/stmt.pylos", 20);
py_nonnull(a0, "compiler/stmt.pylos", 20);
py_str v19 = pyf_content((&(((*a0)).f_out)));
((*v18)).f_code = v19;
py_nonnull(v18, "compiler/stmt.pylos", 21);
py_nonnull(a0, "compiler/stmt.pylos", 21);
pyt_21 * v20 = ((*a0)).f_scope;
py_nonnull(v20, "compiler/stmt.pylos", 21);
((*v18)).f_next = ((*v20)).f_defers;
py_nonnull(a0, "compiler/stmt.pylos", 22);
pyt_21 * v21 = ((*a0)).f_scope;
py_nonnull(v21, "compiler/stmt.pylos", 22);
((*v21)).f_defers = v18;
py_nonnull(a0, "compiler/stmt.pylos", 23);
((*a0)).f_out = v11;
}

static void pyf_cleanup(pyt_22 * a0, pyt_21 * a1) {
py_nonnull(a0, "compiler/stmt.pylos", 27);
pyt_21 * v1 = ((*a0)).f_scope;
for (;;) {
pyt_21 * v2 = v1;
bool v3 = (v2) != (a1);
if (!(v3)) break;
pyt_21 * v4 = v1;
py_nonnull(v4, "compiler/stmt.pylos", 29);
pyt_20 * v5 = ((*v4)).f_defers;
for (;;) {
pyt_20 * v6 = v5;
bool v7 = (v6) != (((pyt_20 *)NULL));
if (!(v7)) break;
py_nonnull(a0, "compiler/stmt.pylos", 31);
pyt_20 * v8 = v5;
py_nonnull(v8, "compiler/stmt.pylos", 31);
py_str v9 = ((*v8)).f_code;
pyf_put((&(((*a0)).f_out)), v9);
pyt_20 * v10 = v5;
py_nonnull(v10, "compiler/stmt.pylos", 32);
v5 = ((*v10)).f_next;
}
pyt_21 * v11 = v1;
py_nonnull(v11, "compiler/stmt.pylos", 34);
v1 = ((*v11)).f_prev;
}
}

static pyt_18 pyf_unwrap_or_leave(pyt_22 * a0, pyt_7 * a1, pyt_24 * a2) {
bool v1 = (a2) != (((pyt_24 *)NULL));
bool v2 = v1;
if (v2) {
py_nonnull(a2, "compiler/stmt.pylos", 40);
int32_t v3 = ((*a2)).f_kind;
bool v4 = (v3) == (12);
v2 = v4;
}
if (v2) {
py_nonnull(a0, "compiler/stmt.pylos", 41);
pyt_8 * v5 = ((*a0)).f_src;
py_nonnull(a1, "compiler/stmt.pylos", 41);
int64_t v6 = ((*a1)).f_at;
pyf_reject(v5, v6, ((py_str){(const uint8_t *)"write the type inside the optional, without the question mark", 61}));
}
py_nonnull(a1, "compiler/stmt.pylos", 43);
pyt_7 * v7 = ((*a1)).f_b;
pyt_18 v8 = pyf_optional(a0, v7, a2);
bool v9 = (a2) != (((pyt_24 *)NULL));
bool v10 = v9;
if (v10) {
py_nonnull((v8).f_ty, "compiler/stmt.pylos", 44);
pyt_24 * v11 = ((*(v8).f_ty)).f_inner;
bool v12 = (v11) != (a2);
v10 = v12;
}
if (v10) {
py_nonnull(a0, "compiler/stmt.pylos", 45);
pyt_8 * v13 = ((*a0)).f_src;
py_nonnull(a1, "compiler/stmt.pylos", 45);
pyt_7 * v14 = ((*a1)).f_b;
py_nonnull(v14, "compiler/stmt.pylos", 45);
int64_t v15 = ((*v14)).f_at;
py_nonnull((v8).f_ty, "compiler/stmt.pylos", 45);
pyt_24 * v16 = ((*(v8).f_ty)).f_inner;
pyf_mismatch(v13, v15, a2, v16);
}
py_nonnull(a0, "compiler/stmt.pylos", 47);
pyt_10 * v17 = ((*a0)).f_mem;
py_str v18 = pyf_cat3(v17, ((py_str){(const uint8_t *)"if (!(", 6}), (v8).f_code, ((py_str){(const uint8_t *)").f_some) {", 11}));
pyf_line(a0, v18);
pyf_enter(a0, false);
py_nonnull(a1, "compiler/stmt.pylos", 49);
pyt_7 * v19 = ((*a1)).f_c;
bool v20 = pyf_statements(a0, v19);
pyf_leave(a0);
bool v21 = ((bool)!(v20));
if (v21) {
py_nonnull(a0, "compiler/stmt.pylos", 52);
pyt_8 * v22 = ((*a0)).f_src;
py_nonnull(a1, "compiler/stmt.pylos", 52);
int64_t v23 = ((*a1)).f_at;
pyf_reject(v22, v23, ((py_str){(const uint8_t *)"this else block must return, break, continue or panic", 53}));
}
pyt_18 v24 = pyf_unwrapped(a0, v8);
return v24;
}

static void pyf_bind_unwrapped(pyt_22 * a0, pyt_7 * a1, pyt_18 a2) {
pyt_18 v1 = pyf_unwrapped(a0, a2);
(v1).f_storage = 3;
py_nonnull(a1, "compiler/stmt.pylos", 60);
py_str v2 = ((*a1)).f_name;
pyt_18 v3 = v1;
pyf_bind(a0, v2, v3);
}

static void pyf_binding(pyt_22 * a0, pyt_7 * a1) {
py_nonnull(a0, "compiler/stmt.pylos", 64);
pyt_21 * v1 = ((*a0)).f_scope;
py_nonnull(a1, "compiler/stmt.pylos", 64);
py_str v2 = ((*a1)).f_name;
pyt_19 * v3 = pyf_local(v1, v2);
bool v4 = (v3) != (((pyt_19 *)NULL));
if (v4) {
py_nonnull(a0, "compiler/stmt.pylos", 65);
pyt_8 * v5 = ((*a0)).f_src;
py_nonnull(a1, "compiler/stmt.pylos", 65);
int64_t v6 = ((*a1)).f_at;
py_nonnull(a0, "compiler/stmt.pylos", 65);
pyt_10 * v7 = ((*a0)).f_mem;
py_nonnull(a1, "compiler/stmt.pylos", 65);
py_str v8 = ((*a1)).f_name;
py_str v9 = pyf_cat3(v7, ((py_str){(const uint8_t *)"duplicate local '", 17}), v8, ((py_str){(const uint8_t *)"'", 1}));
pyf_reject(v5, v6, v9);
}
pyt_24 * v10 = ((pyt_24 *)NULL);
py_nonnull(a1, "compiler/stmt.pylos", 68);
pyt_7 * v11 = ((*a1)).f_a;
bool v12 = (v11) != (((pyt_7 *)NULL));
if (v12) {
py_nonnull(a0, "compiler/stmt.pylos", 69);
pyt_29 * v13 = ((*a0)).f_p;
py_nonnull(a0, "compiler/stmt.pylos", 69);
pyt_8 * v14 = ((*a0)).f_src;
py_nonnull(a1, "compiler/stmt.pylos", 69);
pyt_7 * v15 = ((*a1)).f_a;
py_nonnull(a1, "compiler/stmt.pylos", 69);
int64_t v16 = ((*a1)).f_at;
pyt_24 * v17 = pyf_resolve_at(v13, v14, v15, v16);
v10 = v17;
}
pyt_18 v18 = pyf_plain(((pyt_24 *)NULL), ((py_str){NULL, 0}));
py_nonnull(a1, "compiler/stmt.pylos", 72);
if (((*a1)).f_flag) {
pyt_24 * v19 = v10;
pyt_18 v20 = pyf_unwrap_or_leave(a0, a1, v19);
v18 = v20;
}
else {
py_nonnull(a1, "compiler/stmt.pylos", 75);
pyt_7 * v21 = ((*a1)).f_b;
pyt_24 * v22 = v10;
pyt_18 v23 = pyf_value(a0, v21, v22);
v18 = v23;
}
pyt_18 v24 = v18;
int32_t v25 = (v18).f_storage;
bool v26 = (v25) != (2);
if (v26) {
pyt_24 * v27 = (v18).f_ty;
py_str v28 = (v18).f_code;
pyt_18 v29 = pyf_temp(a0, v27, v28);
v24 = v29;
}
py_nonnull(a1, "compiler/stmt.pylos", 81);
int32_t v30 = ((*a1)).f_kind;
bool v31 = (v30) == (14);
if (v31) {
(v24).f_storage = 4;
(v24).f_origin = 0;
}
else {
(v24).f_storage = 3;
(v24).f_origin = (v18).f_origin;
}
py_nonnull(a1, "compiler/stmt.pylos", 89);
py_str v32 = ((*a1)).f_name;
pyt_18 v33 = v24;
pyf_bind(a0, v32, v33);
}

static void pyf_assign(pyt_22 * a0, pyt_7 * a1) {
py_nonnull(a1, "compiler/stmt.pylos", 93);
pyt_7 * v1 = ((*a1)).f_a;
pyt_18 v2 = pyf_value(a0, v1, ((pyt_24 *)NULL));
bool v3 = pyf_writable(v2);
bool v4 = ((bool)!(v3));
if (v4) {
py_nonnull(a1, "compiler/stmt.pylos", 95);
pyt_7 * v5 = ((*a1)).f_a;
py_nonnull(v5, "compiler/stmt.pylos", 95);
int64_t v6 = ((*v5)).f_at;
py_nonnull(a1, "compiler/stmt.pylos", 95);
pyt_7 * v7 = ((*a1)).f_a;
pyf_need_mutable(a0, v6, v7, ((py_str){(const uint8_t *)"assignment", 10}));
}
pyt_18 v8 = pyf_plain(((pyt_24 *)NULL), ((py_str){NULL, 0}));
py_nonnull(a1, "compiler/stmt.pylos", 98);
py_str v9 = ((*a1)).f_name;
bool v10 = py_str_eq(v9, ((py_str){(const uint8_t *)"=", 1}));
if (v10) {
py_nonnull(a1, "compiler/stmt.pylos", 99);
pyt_7 * v11 = ((*a1)).f_b;
pyt_18 v12 = pyf_value(a0, v11, (v2).f_ty);
v8 = v12;
}
else {
pyt_18 v13 = pyf_freeze(a0, v2);
py_nonnull(a1, "compiler/stmt.pylos", 102);
pyt_7 * v14 = ((*a1)).f_b;
pyt_18 v15 = pyf_value(a0, v14, (v2).f_ty);
py_nonnull(a1, "compiler/stmt.pylos", 103);
int64_t v16 = ((*a1)).f_at;
py_nonnull(a1, "compiler/stmt.pylos", 103);
py_str v17 = ((*a1)).f_name;
py_nonnull(a1, "compiler/stmt.pylos", 103);
py_str v18 = ((*a1)).f_name;
int64_t v19 = (v18).len;
int64_t v20 = (int64_t)(((uint64_t)(v19) - (uint64_t)(INT64_C(1))));
py_bounds(0, v20, (v17).len, "compiler/stmt.pylos", 103);
py_str v21 = (py_str){0 ? (v17).data + 0 : (v17).data, v20 - 0};
pyt_18 v22 = pyf_binary(a0, v16, v21, v13, v15);
v8 = v22;
}
py_nonnull(a0, "compiler/stmt.pylos", 105);
pyt_10 * v23 = ((*a0)).f_mem;
py_str v24 = (v8).f_code;
py_str v25 = pyf_cat4(v23, (v2).f_code, ((py_str){(const uint8_t *)" = ", 3}), v24, ((py_str){(const uint8_t *)";", 1}));
pyf_line(a0, v25);
}

static void pyf_return_value(pyt_22 * a0, pyt_7 * a1) {
py_str v1 = ((py_str){(const uint8_t *)"return;", 7});
py_nonnull(a0, "compiler/stmt.pylos", 110);
pyt_24 * v2 = ((*a0)).f_ret;
py_nonnull(v2, "compiler/stmt.pylos", 110);
int32_t v3 = ((*v2)).f_kind;
bool v4 = (v3) == (0);
if (v4) {
py_nonnull(a1, "compiler/stmt.pylos", 111);
pyt_7 * v5 = ((*a1)).f_a;
bool v6 = (v5) != (((pyt_7 *)NULL));
if (v6) {
py_nonnull(a1, "compiler/stmt.pylos", 112);
pyt_7 * v7 = ((*a1)).f_a;
pyt_18 v8 = pyf_expr(a0, v7, ((pyt_24 *)NULL));
py_nonnull(a0, "compiler/stmt.pylos", 113);
bool v9 = ((v8).f_ty) != (((*a0)).f_ret);
if (v9) {
py_nonnull(a0, "compiler/stmt.pylos", 114);
pyt_8 * v10 = ((*a0)).f_src;
py_nonnull(a1, "compiler/stmt.pylos", 114);
pyt_7 * v11 = ((*a1)).f_a;
py_nonnull(v11, "compiler/stmt.pylos", 114);
int64_t v12 = ((*v11)).f_at;
py_nonnull(a0, "compiler/stmt.pylos", 114);
pyt_24 * v13 = ((*a0)).f_ret;
pyf_mismatch(v10, v12, v13, (v8).f_ty);
}
}
}
else {
py_nonnull(a1, "compiler/stmt.pylos", 118);
pyt_7 * v14 = ((*a1)).f_a;
bool v15 = (v14) == (((pyt_7 *)NULL));
if (v15) {
py_nonnull(a0, "compiler/stmt.pylos", 119);
pyt_8 * v16 = ((*a0)).f_src;
py_nonnull(a1, "compiler/stmt.pylos", 119);
int64_t v17 = ((*a1)).f_at;
py_nonnull(a0, "compiler/stmt.pylos", 119);
pyt_10 * v18 = ((*a0)).f_mem;
py_nonnull(a0, "compiler/stmt.pylos", 119);
pyt_24 * v19 = ((*a0)).f_ret;
py_nonnull(v19, "compiler/stmt.pylos", 119);
py_str v20 = ((*v19)).f_name;
py_str v21 = pyf_cat(v18, ((py_str){(const uint8_t *)"expected a return value of type ", 32}), v20);
pyf_reject(v16, v17, v21);
}
py_nonnull(a1, "compiler/stmt.pylos", 121);
pyt_7 * v22 = ((*a1)).f_a;
py_nonnull(a0, "compiler/stmt.pylos", 121);
pyt_24 * v23 = ((*a0)).f_ret;
pyt_18 v24 = pyf_value(a0, v22, v23);
bool v25 = ((v24).f_origin) == (2);
if (v25) {
py_nonnull(a0, "compiler/stmt.pylos", 123);
pyt_8 * v26 = ((*a0)).f_src;
py_nonnull(a1, "compiler/stmt.pylos", 123);
pyt_7 * v27 = ((*a1)).f_a;
py_nonnull(v27, "compiler/stmt.pylos", 123);
int64_t v28 = ((*v27)).f_at;
pyf_reject(v26, v28, ((py_str){(const uint8_t *)"cannot return a reference to local storage", 42}));
}
py_nonnull(a0, "compiler/stmt.pylos", 125);
pyt_10 * v29 = ((*a0)).f_mem;
pyt_18 v30 = pyf_freeze(a0, v24);
py_str v31 = pyf_cat3(v29, ((py_str){(const uint8_t *)"return ", 7}), (v30).f_code, ((py_str){(const uint8_t *)";", 1}));
v1 = v31;
}
pyf_cleanup(a0, ((pyt_21 *)NULL));
py_str v32 = v1;
pyf_line(a0, v32);
}

static py_str pyf_stepped(pyt_22 * a0, pyt_7 * a1, py_str a2, pyt_18 a3, pyt_18 a4, pyt_18 a5) {
py_nonnull(a0, "compiler/stmt.pylos", 135);
pyt_10 * v1 = ((*a0)).f_mem;
py_str v2 = (a3).f_code;
py_str v3 = (a4).f_code;
py_str v4 = (a5).f_code;
py_str v5 = pyf_fresh(a0);
py_str v6 = pyf_fresh(a0);
py_str v7 = pyf_fresh(a0);
py_str v8 = pyf_fresh(a0);
py_str v9 = ((py_str){(const uint8_t *)" < ", 3});
py_nonnull(a1, "compiler/stmt.pylos", 144);
if (((*a1)).f_flag) {
v9 = ((py_str){(const uint8_t *)" <= ", 4});
}
py_nonnull(a1, "compiler/stmt.pylos", 147);
pyt_7 * v10 = ((*a1)).f_c;
py_nonnull(v10, "compiler/stmt.pylos", 147);
int64_t v11 = ((*v10)).f_at;
py_str v12 = pyf_loc(a0, v11);
py_str v13 = pyf_cat5(v1, ((py_str){(const uint8_t *)"if (", 4}), v4, ((py_str){(const uint8_t *)" == 0) py_fail(", 15}), v12, ((py_str){(const uint8_t *)", \"zero range step\");", 21}));
pyf_line(a0, v13);
py_str v14 = pyf_cat5(v1, ((py_str){(const uint8_t *)"bool ", 5}), v5, ((py_str){(const uint8_t *)" = ", 3}), v4, ((py_str){(const uint8_t *)" > 0;", 5}));
pyf_line(a0, v14);
py_str v15 = v9;
py_str v16 = pyf_cat3(v1, v2, v15, v3);
py_str v17 = v9;
py_str v18 = pyf_cat3(v1, v3, v17, v2);
py_str v19 = pyf_cat5(v1, v5, ((py_str){(const uint8_t *)" \077 ", 3}), v16, ((py_str){(const uint8_t *)" : ", 3}), v18);
py_str v20 = pyf_cat5(v1, ((py_str){(const uint8_t *)"bool ", 5}), v6, ((py_str){(const uint8_t *)" = ", 3}), v19, ((py_str){(const uint8_t *)";", 1}));
pyf_line(a0, v20);
py_str v21 = pyf_cat(v1, ((py_str){(const uint8_t *)" - (uint64_t)", 13}), v2);
py_str v22 = pyf_cat3(v1, ((py_str){(const uint8_t *)"(uint64_t)", 10}), v3, v21);
py_str v23 = pyf_cat(v1, ((py_str){(const uint8_t *)" - (uint64_t)", 13}), v3);
py_str v24 = pyf_cat3(v1, ((py_str){(const uint8_t *)"(uint64_t)", 10}), v2, v23);
py_str v25 = pyf_cat5(v1, ((py_str){(const uint8_t *)"uint64_t ", 9}), v7, ((py_str){(const uint8_t *)" = ", 3}), v5, ((py_str){(const uint8_t *)" \077 (uint64_t)", 13}));
py_str v26 = pyf_cat5(v1, v25, v4, ((py_str){(const uint8_t *)" : 0 - (uint64_t)", 17}), v4, ((py_str){(const uint8_t *)";", 1}));
pyf_line(a0, v26);
py_str v27 = pyf_cat5(v1, ((py_str){(const uint8_t *)"uint64_t ", 9}), v8, ((py_str){(const uint8_t *)" = ", 3}), v5, ((py_str){(const uint8_t *)" \077 ", 3}));
py_str v28 = pyf_cat5(v1, v27, v22, ((py_str){(const uint8_t *)" : ", 3}), v24, ((py_str){(const uint8_t *)";", 1}));
pyf_line(a0, v28);
py_nonnull((a3).f_ty, "compiler/stmt.pylos", 157);
py_str v29 = ((*(a3).f_ty)).f_c;
py_str v30 = pyf_cat5(v1, a2, ((py_str){(const uint8_t *)" = (", 4}), v29, ((py_str){(const uint8_t *)")((uint64_t)", 12}), a2);
py_str v31 = pyf_cat4(v1, v30, ((py_str){(const uint8_t *)" + (uint64_t)", 13}), v4, ((py_str){(const uint8_t *)")) {", 4}));
py_nonnull((a3).f_ty, "compiler/stmt.pylos", 159);
py_str v32 = ((*(a3).f_ty)).f_c;
py_str v33 = pyf_cat3(v1, ((py_str){(const uint8_t *)" = ", 3}), v2, ((py_str){(const uint8_t *)"; ", 2}));
py_str v34 = pyf_cat5(v1, ((py_str){(const uint8_t *)"for (", 5}), v32, ((py_str){(const uint8_t *)" ", 1}), a2, v33);
py_nonnull(a1, "compiler/stmt.pylos", 160);
if (((*a1)).f_flag) {
py_str v35 = pyf_cat5(v1, v34, v6, ((py_str){(const uint8_t *)"; ", 2}), v6, ((py_str){(const uint8_t *)" = ", 3}));
py_str v36 = pyf_cat5(v1, v35, v7, ((py_str){(const uint8_t *)" <= ", 4}), v8, ((py_str){(const uint8_t *)", ", 2}));
py_str v37 = pyf_cat(v1, ((py_str){(const uint8_t *)", ", 2}), v31);
py_str v38 = pyf_cat5(v1, v36, v8, ((py_str){(const uint8_t *)" -= ", 4}), v7, v37);
pyf_line(a0, v38);
}
else {
py_str v39 = pyf_cat5(v1, v8, ((py_str){(const uint8_t *)" = ", 3}), v6, ((py_str){(const uint8_t *)" \077 (", 4}), v8);
py_str v40 = pyf_cat4(v1, v39, ((py_str){(const uint8_t *)" - 1) / ", 8}), v7, ((py_str){(const uint8_t *)" + 1 : 0;", 9}));
pyf_line(a0, v40);
py_str v41 = pyf_cat(v1, ((py_str){(const uint8_t *)", ", 2}), v31);
py_str v42 = pyf_cat5(v1, v34, v8, ((py_str){(const uint8_t *)"; --", 4}), v8, v41);
pyf_line(a0, v42);
}
return v5;
}

static void pyf_range_loop(pyt_22 * a0, pyt_7 * a1) {
py_nonnull(a0, "compiler/stmt.pylos", 173);
pyt_10 * v1 = ((*a0)).f_mem;
pyt_24 * v2 = ((pyt_24 *)NULL);
py_nonnull(a1, "compiler/stmt.pylos", 175);
pyt_7 * v3 = ((*a1)).f_a;
pyt_24 * v4 = pyf_known_type(a0, v3);
bool v5 = (v4) == (((pyt_24 *)NULL));
if (v5) {
py_nonnull(a1, "compiler/stmt.pylos", 176);
pyt_7 * v6 = ((*a1)).f_b;
pyt_24 * v7 = pyf_known_type(a0, v6);
pyt_24 * v8 = v7;
bool v9 = (v8) == (((pyt_24 *)NULL));
bool v10 = v9;
if (v10) {
py_nonnull(a1, "compiler/stmt.pylos", 177);
pyt_7 * v11 = ((*a1)).f_c;
bool v12 = (v11) != (((pyt_7 *)NULL));
v10 = v12;
}
if (v10) {
py_nonnull(a1, "compiler/stmt.pylos", 178);
pyt_7 * v13 = ((*a1)).f_c;
pyt_24 * v14 = pyf_known_type(a0, v13);
v7 = v14;
}
pyt_24 * v15 = v7;
bool v16 = pyf_integer(v15);
if (v16) {
v2 = v7;
}
}
py_nonnull(a1, "compiler/stmt.pylos", 184);
pyt_7 * v17 = ((*a1)).f_a;
pyt_24 * v18 = v2;
pyt_18 v19 = pyf_value(a0, v17, v18);
pyt_18 v20 = pyf_freeze(a0, v19);
bool v21 = pyf_integer((v20).f_ty);
bool v22 = ((bool)!(v21));
if (v22) {
py_nonnull(a0, "compiler/stmt.pylos", 186);
pyt_8 * v23 = ((*a0)).f_src;
py_nonnull(a1, "compiler/stmt.pylos", 186);
pyt_7 * v24 = ((*a1)).f_a;
py_nonnull(v24, "compiler/stmt.pylos", 186);
int64_t v25 = ((*v24)).f_at;
pyf_reject(v23, v25, ((py_str){(const uint8_t *)"range bounds must be integers", 29}));
}
py_nonnull(a1, "compiler/stmt.pylos", 188);
pyt_7 * v26 = ((*a1)).f_b;
pyt_18 v27 = pyf_value(a0, v26, (v20).f_ty);
pyt_18 v28 = pyf_freeze(a0, v27);
py_str v29 = pyf_fresh(a0);
py_str v30 = ((py_str){NULL, 0});
py_nonnull(a1, "compiler/stmt.pylos", 191);
pyt_7 * v31 = ((*a1)).f_c;
bool v32 = (v31) != (((pyt_7 *)NULL));
if (v32) {
py_nonnull(a1, "compiler/stmt.pylos", 192);
pyt_7 * v33 = ((*a1)).f_c;
pyt_18 v34 = pyf_value(a0, v33, (v20).f_ty);
pyt_18 v35 = pyf_freeze(a0, v34);
py_nonnull(a0, "compiler/stmt.pylos", 193);
if (((*a0)).f_emit) {
py_str v36 = pyf_stepped(a0, a1, v29, v20, v28, v35);
v30 = v36;
}
}
else {
py_nonnull(a0, "compiler/stmt.pylos", 196);
if (((*a0)).f_emit) {
py_nonnull((v20).f_ty, "compiler/stmt.pylos", 197);
py_str v37 = ((*(v20).f_ty)).f_c;
py_str v38 = pyf_cat3(v1, ((py_str){(const uint8_t *)" = ", 3}), (v20).f_code, ((py_str){(const uint8_t *)"; ", 2}));
py_str v39 = pyf_cat5(v1, ((py_str){(const uint8_t *)"for (", 5}), v37, ((py_str){(const uint8_t *)" ", 1}), v29, v38);
py_nonnull(a1, "compiler/stmt.pylos", 198);
if (((*a1)).f_flag) {
py_str v40 = pyf_fresh(a0);
py_str v41 = pyf_cat3(v1, (v20).f_code, ((py_str){(const uint8_t *)" <= ", 4}), (v28).f_code);
py_str v42 = pyf_cat5(v1, ((py_str){(const uint8_t *)"bool ", 5}), v40, ((py_str){(const uint8_t *)" = ", 3}), v41, ((py_str){(const uint8_t *)";", 1}));
pyf_line(a0, v42);
py_str v43 = pyf_cat5(v1, v39, v40, ((py_str){(const uint8_t *)"; ", 2}), v40, ((py_str){(const uint8_t *)" = ", 3}));
py_str v44 = pyf_cat5(v1, v29, ((py_str){(const uint8_t *)" != ", 4}), (v28).f_code, ((py_str){(const uint8_t *)", ", 2}), v29);
py_str v45 = pyf_cat5(v1, v43, v44, ((py_str){(const uint8_t *)" += ", 4}), v40, ((py_str){(const uint8_t *)") {", 3}));
pyf_line(a0, v45);
}
else {
py_str v46 = pyf_cat3(v1, v29, ((py_str){(const uint8_t *)" < ", 3}), (v28).f_code);
py_str v47 = pyf_cat5(v1, v39, v46, ((py_str){(const uint8_t *)"; ++", 4}), v29, ((py_str){(const uint8_t *)") {", 3}));
pyf_line(a0, v47);
}
}
}
pyf_enter(a0, true);
py_str v48 = v30;
bool v49 = !py_str_eq(v48, ((py_str){NULL, 0}));
bool v50 = v49;
if (v50) {
py_nonnull(a1, "compiler/stmt.pylos", 211);
bool v51 = ((bool)!(((*a1)).f_flag));
v50 = v51;
}
bool v52 = v50;
if (v52) {
py_nonnull(a0, "compiler/stmt.pylos", 211);
pyt_29 * v53 = ((*a0)).f_p;
py_nonnull(v53, "compiler/stmt.pylos", 211);
bool v54 = ((v20).f_ty) == (((*v53)).f_int_ty);
v52 = v54;
}
if (v52) {
py_nonnull(a0, "compiler/stmt.pylos", 212);
pyt_21 * v55 = ((*a0)).f_scope;
py_nonnull(v55, "compiler/stmt.pylos", 212);
((*v55)).f_index = v29;
py_nonnull(a0, "compiler/stmt.pylos", 213);
pyt_21 * v56 = ((*a0)).f_scope;
py_nonnull(v56, "compiler/stmt.pylos", 213);
((*v56)).f_start = (v20).f_code;
py_nonnull(a0, "compiler/stmt.pylos", 214);
pyt_21 * v57 = ((*a0)).f_scope;
py_nonnull(v57, "compiler/stmt.pylos", 214);
((*v57)).f_stop = (v28).f_code;
py_nonnull(a0, "compiler/stmt.pylos", 215);
pyt_21 * v58 = ((*a0)).f_scope;
py_nonnull(v58, "compiler/stmt.pylos", 215);
((*v58)).f_forward = v30;
}
pyt_18 v59 = pyf_plain((v20).f_ty, v29);
(v59).f_storage = 3;
py_nonnull(a1, "compiler/stmt.pylos", 219);
py_str v60 = ((*a1)).f_name;
pyt_18 v61 = v59;
pyf_bind_fixed(a0, v60, v61, ((py_str){(const uint8_t *)"a loop variable. Copy it into a var, or use while", 49}));
py_nonnull(a1, "compiler/stmt.pylos", 220);
pyt_7 * v62 = ((*a1)).f_d;
bool v63 = pyf_statements(a0, v62);
pyf_leave(a0);
}

static void pyf_each_loop(pyt_22 * a0, pyt_7 * a1) {
py_nonnull(a0, "compiler/stmt.pylos", 225);
pyt_10 * v1 = ((*a0)).f_mem;
py_nonnull(a1, "compiler/stmt.pylos", 226);
pyt_7 * v2 = ((*a1)).f_a;
pyt_18 v3 = pyf_value(a0, v2, ((pyt_24 *)NULL));
pyt_18 v4 = pyf_freeze(a0, v3);
pyt_24 * v5 = (v4).f_ty;
py_nonnull(v5, "compiler/stmt.pylos", 228);
pyt_24 * v6 = ((*v5)).f_inner;
py_str v7 = pyf_cat3(v1, ((py_str){(const uint8_t *)"(", 1}), (v4).f_code, ((py_str){(const uint8_t *)").len", 5}));
py_nonnull(v5, "compiler/stmt.pylos", 230);
int32_t v8 = ((*v5)).f_kind;
bool v9 = (v8) == (2);
if (v9) {
py_nonnull(a0, "compiler/stmt.pylos", 231);
pyt_29 * v10 = ((*a0)).f_p;
py_nonnull(v10, "compiler/stmt.pylos", 231);
v6 = ((*v10)).f_byte_ty;
}
else {
py_nonnull(v5, "compiler/stmt.pylos", 232);
int32_t v11 = ((*v5)).f_kind;
bool v12 = (v11) == (11);
if (v12) {
py_nonnull(v5, "compiler/stmt.pylos", 233);
int64_t v13 = ((*v5)).f_count;
py_str v14 = pyf_number(v1, v13);
v7 = v14;
}
else {
py_nonnull(v5, "compiler/stmt.pylos", 234);
int32_t v15 = ((*v5)).f_kind;
bool v16 = (v15) != (10);
if (v16) {
py_nonnull(a0, "compiler/stmt.pylos", 235);
pyt_8 * v17 = ((*a0)).f_src;
py_nonnull(a1, "compiler/stmt.pylos", 235);
int64_t v18 = ((*a1)).f_at;
py_nonnull(v5, "compiler/stmt.pylos", 235);
py_str v19 = ((*v5)).f_name;
py_str v20 = pyf_use_view(a0, v5);
py_str v21 = pyf_cat3(v1, ((py_str){(const uint8_t *)"cannot iterate over ", 20}), v19, v20);
pyf_reject(v17, v18, v21);
}
}
}
py_str v22 = pyf_fresh(a0);
py_str v23 = pyf_cat5(v1, ((py_str){(const uint8_t *)"for (int64_t ", 13}), v22, ((py_str){(const uint8_t *)" = 0; ", 6}), v22, ((py_str){(const uint8_t *)" < ", 3}));
py_str v24 = v7;
py_str v25 = pyf_cat5(v1, v23, v24, ((py_str){(const uint8_t *)"; ++", 4}), v22, ((py_str){(const uint8_t *)") {", 3}));
pyf_line(a0, v25);
pyf_enter(a0, true);
pyt_24 * v26 = v6;
py_str v27 = pyf_cat5(v1, ((py_str){(const uint8_t *)"(", 1}), (v4).f_code, ((py_str){(const uint8_t *)").data[", 7}), v22, ((py_str){(const uint8_t *)"]", 1}));
pyt_18 v28 = pyf_temp(a0, v26, v27);
(v28).f_storage = 3;
py_nonnull(a1, "compiler/stmt.pylos", 243);
py_str v29 = ((*a1)).f_name;
pyt_18 v30 = v28;
pyf_bind_fixed(a0, v29, v30, ((py_str){(const uint8_t *)"a copy of the element. Loop over the indexes with for i in 0..len(xs) and change xs[i]", 86}));
py_nonnull(a1, "compiler/stmt.pylos", 244);
pyt_7 * v31 = ((*a1)).f_b;
bool v32 = pyf_statements(a0, v31);
pyf_leave(a0);
}

static bool pyf_match_statement(pyt_22 * a0, pyt_7 * a1) {
py_nonnull(a1, "compiler/stmt.pylos", 251);
pyt_7 * v1 = ((*a1)).f_a;
pyt_18 v2 = pyf_value(a0, v1, ((pyt_24 *)NULL));
pyt_18 v3 = pyf_freeze(a0, v2);
pyt_17 v4 = pyf_match_cases(a0, a1);
py_str v5 = pyf_fresh(a0);
bool v6 = true;
py_nonnull(a1, "compiler/stmt.pylos", 255);
pyt_7 * v7 = ((*a1)).f_b;
for (;;) {
pyt_7 * v8 = v7;
bool v9 = (v8) != (((pyt_7 *)NULL));
if (!(v9)) break;
pyt_7 * v10 = v7;
pyf_match_arm(a0, v3, v10, (&(v4)));
pyf_enter(a0, false);
pyt_7 * v11 = v7;
py_nonnull(v11, "compiler/stmt.pylos", 259);
pyt_7 * v12 = ((*v11)).f_b;
bool v13 = pyf_statements(a0, v12);
bool v14 = ((bool)!(v13));
if (v14) {
v6 = false;
py_nonnull(a0, "compiler/stmt.pylos", 261);
pyt_10 * v15 = ((*a0)).f_mem;
py_str v16 = pyf_cat3(v15, ((py_str){(const uint8_t *)"goto ", 5}), v5, ((py_str){(const uint8_t *)";", 1}));
pyf_line(a0, v16);
}
pyf_leave(a0);
pyt_7 * v17 = v7;
py_nonnull(v17, "compiler/stmt.pylos", 264);
v7 = ((*v17)).f_next;
}
pyt_17 v18 = v4;
pyf_match_end(a0, a1, (v3).f_ty, v18);
bool v19 = ((bool)!(v6));
if (v19) {
py_nonnull(a0, "compiler/stmt.pylos", 268);
pyt_10 * v20 = ((*a0)).f_mem;
py_str v21 = pyf_cat(v20, v5, ((py_str){(const uint8_t *)":;", 2}));
pyf_line(a0, v21);
}
bool v22 = v6;
return v22;
}

static bool pyf_statements(pyt_22 * a0, pyt_7 * a1) {
pyt_7 * v1 = a1;
bool v2 = false;
bool v3 = false;
for (;;) {
pyt_7 * v4 = v1;
bool v5 = (v4) != (((pyt_7 *)NULL));
if (!(v5)) break;
if (v2) {
py_nonnull(a0, "compiler/stmt.pylos", 281);
pyt_8 * v6 = ((*a0)).f_src;
pyt_7 * v7 = v1;
py_nonnull(v7, "compiler/stmt.pylos", 281);
int64_t v8 = ((*v7)).f_at;
pyf_reject(v6, v8, ((py_str){(const uint8_t *)"unreachable statement", 21}));
}
pyt_7 * v9 = v1;
py_nonnull(v9, "compiler/stmt.pylos", 283);
int32_t v10 = ((*v9)).f_kind;
py_nonnull(a0, "compiler/stmt.pylos", 284);
int64_t v11 = (((*a0)).f_out).f_size;
py_nonnull(a0, "compiler/stmt.pylos", 285);
pyt_12 v12 = ((*a0)).f_storage;
py_nonnull(a0, "compiler/stmt.pylos", 286);
py_nonnull(a0, "compiler/stmt.pylos", 286);
pyt_10 * v13 = ((*a0)).f_mem;
pyt_12 v14 = pyf_buffer(v13);
((*a0)).f_storage = v14;
bool v15 = (v10) == (13);
bool v16 = v15;
if (!v16) {
bool v17 = (v10) == (14);
v16 = v17;
}
if (v16) {
pyt_7 * v18 = v1;
pyf_binding(a0, v18);
}
else {
bool v19 = (v10) == (15);
if (v19) {
pyt_7 * v20 = v1;
pyf_assign(a0, v20);
}
else {
bool v21 = (v10) == (16);
if (v21) {
pyt_7 * v22 = v1;
py_nonnull(v22, "compiler/stmt.pylos", 292);
pyt_7 * v23 = ((*v22)).f_a;
py_nonnull(v23, "compiler/stmt.pylos", 292);
int32_t v24 = ((*v23)).f_kind;
bool v25 = (v24) != (35);
bool v26 = v25;
if (v26) {
pyt_7 * v27 = v1;
py_nonnull(v27, "compiler/stmt.pylos", 292);
pyt_7 * v28 = ((*v27)).f_a;
py_nonnull(v28, "compiler/stmt.pylos", 292);
int32_t v29 = ((*v28)).f_kind;
bool v30 = (v29) != (36);
v26 = v30;
}
bool v31 = v26;
if (v31) {
pyt_7 * v32 = v1;
py_nonnull(v32, "compiler/stmt.pylos", 292);
pyt_7 * v33 = ((*v32)).f_a;
py_nonnull(v33, "compiler/stmt.pylos", 292);
int32_t v34 = ((*v33)).f_kind;
bool v35 = (v34) != (49);
v31 = v35;
}
if (v31) {
pyt_7 * v36 = v1;
py_nonnull(v36, "compiler/stmt.pylos", 293);
pyt_7 * v37 = ((*v36)).f_next;
bool v38 = (v37) == (((pyt_7 *)NULL));
bool v39 = v38;
if (v39) {
py_nonnull(a0, "compiler/stmt.pylos", 293);
pyt_24 * v40 = ((*a0)).f_ret;
py_nonnull(a0, "compiler/stmt.pylos", 293);
pyt_29 * v41 = ((*a0)).f_p;
py_nonnull(v41, "compiler/stmt.pylos", 293);
bool v42 = (v40) != (((*v41)).f_void_ty);
v39 = v42;
}
if (v39) {
py_nonnull(a0, "compiler/stmt.pylos", 294);
pyt_8 * v43 = ((*a0)).f_src;
pyt_7 * v44 = v1;
py_nonnull(v44, "compiler/stmt.pylos", 294);
pyt_7 * v45 = ((*v44)).f_a;
py_nonnull(v45, "compiler/stmt.pylos", 294);
int64_t v46 = ((*v45)).f_at;
pyf_reject(v43, v46, ((py_str){(const uint8_t *)"expected a call or assignment. Write return before a result", 59}));
}
py_nonnull(a0, "compiler/stmt.pylos", 296);
pyt_8 * v47 = ((*a0)).f_src;
pyt_7 * v48 = v1;
py_nonnull(v48, "compiler/stmt.pylos", 296);
pyt_7 * v49 = ((*v48)).f_a;
py_nonnull(v49, "compiler/stmt.pylos", 296);
int64_t v50 = ((*v49)).f_at;
pyf_reject(v47, v50, ((py_str){(const uint8_t *)"expected a call or assignment", 29}));
}
pyt_7 * v51 = v1;
py_nonnull(v51, "compiler/stmt.pylos", 298);
pyt_7 * v52 = ((*v51)).f_a;
pyt_18 v53 = pyf_expr(a0, v52, ((pyt_24 *)NULL));
pyt_7 * v54 = v1;
py_nonnull(v54, "compiler/stmt.pylos", 299);
pyt_7 * v55 = ((*v54)).f_a;
py_nonnull(v55, "compiler/stmt.pylos", 299);
int32_t v56 = ((*v55)).f_kind;
bool v57 = (v56) == (35);
bool v58 = v57;
if (v58) {
pyt_7 * v59 = v1;
py_nonnull(v59, "compiler/stmt.pylos", 299);
pyt_7 * v60 = ((*v59)).f_a;
py_nonnull(v60, "compiler/stmt.pylos", 299);
py_str v61 = ((*v60)).f_name;
bool v62 = py_str_eq(v61, ((py_str){(const uint8_t *)"panic", 5}));
v58 = v62;
}
v2 = v58;
}
else {
bool v63 = (v10) == (18);
if (v63) {
pyt_7 * v64 = v1;
pyf_defer_call(a0, v64);
}
else {
bool v65 = (v10) == (17);
if (v65) {
pyt_7 * v66 = v1;
pyf_return_value(a0, v66);
v2 = true;
}
else {
bool v67 = (v10) == (19);
if (v67) {
pyt_7 * v68 = v1;
py_nonnull(v68, "compiler/stmt.pylos", 306);
py_str v69 = ((*v68)).f_name;
bool v70 = py_str_eq(v69, ((py_str){NULL, 0}));
if (v70) {
pyt_7 * v71 = v1;
py_nonnull(v71, "compiler/stmt.pylos", 307);
pyt_7 * v72 = ((*v71)).f_a;
py_nonnull(a0, "compiler/stmt.pylos", 307);
pyt_29 * v73 = ((*a0)).f_p;
py_nonnull(v73, "compiler/stmt.pylos", 307);
pyt_24 * v74 = ((*v73)).f_bool_ty;
pyt_18 v75 = pyf_value(a0, v72, v74);
py_nonnull(a0, "compiler/stmt.pylos", 308);
pyt_10 * v76 = ((*a0)).f_mem;
py_str v77 = pyf_cat3(v76, ((py_str){(const uint8_t *)"if (", 4}), (v75).f_code, ((py_str){(const uint8_t *)") {", 3}));
pyf_line(a0, v77);
pyf_enter(a0, false);
}
else {
pyt_7 * v78 = v1;
py_nonnull(v78, "compiler/stmt.pylos", 311);
pyt_7 * v79 = ((*v78)).f_a;
pyt_18 v80 = pyf_optional(a0, v79, ((pyt_24 *)NULL));
py_nonnull(a0, "compiler/stmt.pylos", 312);
pyt_10 * v81 = ((*a0)).f_mem;
py_str v82 = pyf_cat3(v81, ((py_str){(const uint8_t *)"if ((", 5}), (v80).f_code, ((py_str){(const uint8_t *)").f_some) {", 11}));
pyf_line(a0, v82);
pyf_enter(a0, false);
pyt_7 * v83 = v1;
pyf_bind_unwrapped(a0, v83, v80);
}
pyt_7 * v84 = v1;
py_nonnull(v84, "compiler/stmt.pylos", 316);
pyt_7 * v85 = ((*v84)).f_b;
bool v86 = pyf_statements(a0, v85);
pyf_leave(a0);
pyt_7 * v87 = v1;
py_nonnull(v87, "compiler/stmt.pylos", 318);
pyt_7 * v88 = ((*v87)).f_c;
bool v89 = (v88) != (((pyt_7 *)NULL));
if (v89) {
pyf_line(a0, ((py_str){(const uint8_t *)"else {", 6}));
pyf_enter(a0, false);
pyt_7 * v90 = v1;
py_nonnull(v90, "compiler/stmt.pylos", 321);
pyt_7 * v91 = ((*v90)).f_c;
bool v92 = pyf_statements(a0, v91);
pyf_leave(a0);
bool v93 = v86;
if (v93) {
v93 = v92;
}
v2 = v93;
}
}
else {
bool v94 = (v10) == (20);
if (v94) {
pyf_line(a0, ((py_str){(const uint8_t *)"for (;;) {", 10}));
pyf_enter(a0, true);
pyt_7 * v95 = v1;
py_nonnull(v95, "compiler/stmt.pylos", 328);
py_str v96 = ((*v95)).f_name;
bool v97 = py_str_eq(v96, ((py_str){NULL, 0}));
if (v97) {
pyt_7 * v98 = v1;
py_nonnull(v98, "compiler/stmt.pylos", 329);
pyt_7 * v99 = ((*v98)).f_a;
py_nonnull(a0, "compiler/stmt.pylos", 329);
pyt_29 * v100 = ((*a0)).f_p;
py_nonnull(v100, "compiler/stmt.pylos", 329);
pyt_24 * v101 = ((*v100)).f_bool_ty;
pyt_18 v102 = pyf_value(a0, v99, v101);
py_nonnull(a0, "compiler/stmt.pylos", 330);
pyt_10 * v103 = ((*a0)).f_mem;
py_str v104 = pyf_cat3(v103, ((py_str){(const uint8_t *)"if (!(", 6}), (v102).f_code, ((py_str){(const uint8_t *)")) break;", 9}));
pyf_line(a0, v104);
}
else {
pyt_7 * v105 = v1;
py_nonnull(v105, "compiler/stmt.pylos", 332);
pyt_7 * v106 = ((*v105)).f_a;
pyt_18 v107 = pyf_optional(a0, v106, ((pyt_24 *)NULL));
py_nonnull(a0, "compiler/stmt.pylos", 333);
pyt_10 * v108 = ((*a0)).f_mem;
py_str v109 = pyf_cat3(v108, ((py_str){(const uint8_t *)"if (!(", 6}), (v107).f_code, ((py_str){(const uint8_t *)").f_some) break;", 16}));
pyf_line(a0, v109);
pyt_7 * v110 = v1;
pyf_bind_unwrapped(a0, v110, v107);
}
pyt_7 * v111 = v1;
py_nonnull(v111, "compiler/stmt.pylos", 336);
pyt_7 * v112 = ((*v111)).f_b;
bool v113 = pyf_statements(a0, v112);
bool v114 = v3;
if (!v114) {
pyt_7 * v115 = v1;
py_nonnull(v115, "compiler/stmt.pylos", 337);
py_str v116 = ((*v115)).f_name;
bool v117 = py_str_eq(v116, ((py_str){NULL, 0}));
bool v118 = v117;
if (v118) {
pyt_7 * v119 = v1;
py_nonnull(v119, "compiler/stmt.pylos", 337);
pyt_7 * v120 = ((*v119)).f_a;
py_nonnull(v120, "compiler/stmt.pylos", 337);
int32_t v121 = ((*v120)).f_kind;
bool v122 = (v121) == (30);
v118 = v122;
}
bool v123 = v118;
if (v123) {
pyt_7 * v124 = v1;
py_nonnull(v124, "compiler/stmt.pylos", 337);
pyt_7 * v125 = ((*v124)).f_a;
py_nonnull(v125, "compiler/stmt.pylos", 337);
v123 = ((*v125)).f_flag;
}
bool v126 = v123;
if (v126) {
py_nonnull(a0, "compiler/stmt.pylos", 337);
pyt_21 * v127 = ((*a0)).f_scope;
py_nonnull(v127, "compiler/stmt.pylos", 337);
bool v128 = ((bool)!(((*v127)).f_broken));
v126 = v128;
}
v114 = v126;
}
v3 = v114;
pyf_leave(a0);
}
else {
bool v129 = (v10) == (21);
if (v129) {
pyt_7 * v130 = v1;
bool v131 = pyf_match_statement(a0, v130);
v2 = v131;
}
else {
bool v132 = (v10) == (23);
if (v132) {
pyt_7 * v133 = v1;
pyf_range_loop(a0, v133);
}
else {
bool v134 = (v10) == (24);
if (v134) {
pyt_7 * v135 = v1;
pyf_each_loop(a0, v135);
}
else {
py_nonnull(a0, "compiler/stmt.pylos", 346);
pyt_21 * v136 = ((*a0)).f_scope;
for (;;) {
pyt_21 * v137 = v136;
bool v138 = (v137) != (((pyt_21 *)NULL));
bool v139 = v138;
if (v139) {
pyt_21 * v140 = v136;
py_nonnull(v140, "compiler/stmt.pylos", 347);
bool v141 = ((bool)!(((*v140)).f_loop));
v139 = v141;
}
if (!(v139)) break;
pyt_21 * v142 = v136;
py_nonnull(v142, "compiler/stmt.pylos", 348);
v136 = ((*v142)).f_prev;
}
pyt_21 * v143 = v136;
bool v144 = (v143) == (((pyt_21 *)NULL));
if (v144) {
py_nonnull(a0, "compiler/stmt.pylos", 351);
pyt_8 * v145 = ((*a0)).f_src;
pyt_7 * v146 = v1;
py_nonnull(v146, "compiler/stmt.pylos", 351);
int64_t v147 = ((*v146)).f_at;
pyf_reject(v145, v147, ((py_str){(const uint8_t *)"loop control outside a loop", 27}));
}
pyt_21 * v148 = v136;
py_nonnull(v148, "compiler/stmt.pylos", 353);
pyt_21 * v149 = ((*v148)).f_prev;
pyf_cleanup(a0, v149);
bool v150 = (v10) == (25);
if (v150) {
pyt_21 * v151 = v136;
py_nonnull(v151, "compiler/stmt.pylos", 355);
((*v151)).f_broken = true;
pyf_line(a0, ((py_str){(const uint8_t *)"break;", 6}));
}
else {
pyf_line(a0, ((py_str){(const uint8_t *)"continue;", 9}));
}
v2 = true;
}
}
}
}
}
}
}
}
}
}
py_nonnull(a0, "compiler/stmt.pylos", 362);
bool v152 = ((*a0)).f_emit;
if (v152) {
py_nonnull(a0, "compiler/stmt.pylos", 362);
int64_t v153 = (((*a0)).f_storage).f_size;
bool v154 = (v153) > (INT64_C(0));
v152 = v154;
}
if (v152) {
py_nonnull(a0, "compiler/stmt.pylos", 363);
py_nonnull(a0, "compiler/stmt.pylos", 363);
py_str v155 = pyf_content((&(((*a0)).f_storage)));
pyf_insert((&(((*a0)).f_out)), v11, v155);
}
py_nonnull(a0, "compiler/stmt.pylos", 365);
((*a0)).f_storage = v12;
pyt_7 * v156 = v1;
py_nonnull(v156, "compiler/stmt.pylos", 366);
v1 = ((*v156)).f_next;
}
bool v157 = ((bool)!(v2));
if (v157) {
py_nonnull(a0, "compiler/stmt.pylos", 369);
pyt_21 * v158 = ((*a0)).f_scope;
py_nonnull(v158, "compiler/stmt.pylos", 369);
pyt_21 * v159 = ((*v158)).f_prev;
pyf_cleanup(a0, v159);
}
bool v160 = v2;
if (!v160) {
v160 = v3;
}
return v160;
}

static bool pyf_intrinsic(py_str a0) {
for (int64_t v1 = 0; v1 < 24; ++v1) {
py_str v2 = (pyc_intrinsics).data[v1];
bool v3 = py_str_eq(v2, a0);
if (v3) {
return true;
}
}
return false;
}

static pyt_18 pyf_call_invoke(pyt_22 * a0, pyt_24 * a1, py_str a2) {
py_nonnull(a1, "compiler/calls.pylos", 17);
int32_t v1 = ((*a1)).f_kind;
bool v2 = (v1) != (0);
if (v2) {
pyt_18 v3 = pyf_temp(a0, a1, a2);
return v3;
}
py_nonnull(a0, "compiler/calls.pylos", 20);
pyt_10 * v4 = ((*a0)).f_mem;
py_str v5 = pyf_cat(v4, a2, ((py_str){(const uint8_t *)";", 1}));
pyf_line(a0, v5);
pyt_18 v6 = pyf_plain(a1, ((py_str){NULL, 0}));
return v6;
}

static void pyf_call_arity(pyt_22 * a0, pyt_7 * a1, int64_t a2) {
py_nonnull(a1, "compiler/calls.pylos", 25);
pyt_7 * v1 = ((*a1)).f_a;
int64_t v2 = pyf_expr_count(v1);
bool v3 = (v2) != (a2);
if (v3) {
py_nonnull(a0, "compiler/calls.pylos", 27);
pyt_10 * v4 = ((*a0)).f_mem;
py_nonnull(a1, "compiler/calls.pylos", 28);
py_str v5 = ((*a1)).f_name;
py_str v6 = pyf_cat3(v4, ((py_str){(const uint8_t *)"'", 1}), v5, ((py_str){(const uint8_t *)"' expects ", 10}));
py_nonnull(a0, "compiler/calls.pylos", 29);
pyt_8 * v7 = ((*a0)).f_src;
py_nonnull(a1, "compiler/calls.pylos", 29);
int64_t v8 = ((*a1)).f_at;
py_str v9 = pyf_number(v4, a2);
py_str v10 = pyf_number(v4, v2);
py_str v11 = pyf_cat4(v4, v6, v9, ((py_str){(const uint8_t *)" arguments, got ", 16}), v10);
pyf_reject(v7, v8, v11);
}
}

static bool pyf_takes_owner(pyt_7 * a0, py_str a1) {
py_nonnull(a0, "compiler/calls.pylos", 35);
pyt_7 * v1 = ((*a0)).f_a;
bool v2 = (v1) == (((pyt_7 *)NULL));
if (v2) {
return false;
}
py_nonnull(a0, "compiler/calls.pylos", 38);
pyt_7 * v3 = ((*a0)).f_a;
py_nonnull(v3, "compiler/calls.pylos", 38);
pyt_7 * v4 = ((*v3)).f_a;
pyt_7 * v5 = v4;
py_nonnull(v5, "compiler/calls.pylos", 39);
int32_t v6 = ((*v5)).f_kind;
bool v7 = (v6) == (9);
if (v7) {
pyt_7 * v8 = v4;
py_nonnull(v8, "compiler/calls.pylos", 40);
v4 = ((*v8)).f_a;
}
pyt_7 * v9 = v4;
py_nonnull(v9, "compiler/calls.pylos", 42);
int32_t v10 = ((*v9)).f_kind;
bool v11 = (v10) == (8);
bool v12 = v11;
if (v12) {
pyt_7 * v13 = v4;
py_nonnull(v13, "compiler/calls.pylos", 42);
py_str v14 = ((*v13)).f_name;
bool v15 = py_str_eq(v14, a1);
v12 = v15;
}
return v12;
}

static void pyf_unknown_function(pyt_22 * a0, pyt_7 * a1) {
py_nonnull(a0, "compiler/calls.pylos", 46);
pyt_10 * v1 = ((*a0)).f_mem;
py_nonnull(a1, "compiler/calls.pylos", 47);
py_str v2 = ((*a1)).f_name;
py_str v3 = pyf_cat3(v1, ((py_str){(const uint8_t *)"unknown function '", 18}), v2, ((py_str){(const uint8_t *)"'", 1}));
py_nonnull(a1, "compiler/calls.pylos", 48);
py_str v4 = ((*a1)).f_name;
bool v5 = py_str_eq(v4, ((py_str){(const uint8_t *)"exit", 4}));
if (v5) {
py_nonnull(a0, "compiler/calls.pylos", 49);
pyt_8 * v6 = ((*a0)).f_src;
py_nonnull(a1, "compiler/calls.pylos", 49);
int64_t v7 = ((*a1)).f_at;
py_str v8 = pyf_cat(v1, v3, ((py_str){(const uint8_t *)". Return a status from fn main() -> int, or declare extern fn exit(status i32)", 78}));
pyf_reject(v6, v7, v8);
}
py_nonnull(a0, "compiler/calls.pylos", 51);
pyt_29 * v9 = ((*a0)).f_p;
py_nonnull(v9, "compiler/calls.pylos", 51);
pyt_28 * v10 = ((*v9)).f_first;
for (;;) {
pyt_28 * v11 = v10;
bool v12 = (v11) != (((pyt_28 *)NULL));
if (!(v12)) break;
pyt_28 * v13 = v10;
py_nonnull(v13, "compiler/calls.pylos", 53);
pyt_7 * v14 = ((*v13)).f_n;
py_nonnull(v14, "compiler/calls.pylos", 53);
py_str v15 = ((*v14)).f_name;
int64_t v16 = pyf_method_dot(v15);
pyt_28 * v17 = v10;
py_nonnull(v17, "compiler/calls.pylos", 54);
pyt_7 * v18 = ((*v17)).f_n;
py_nonnull(v18, "compiler/calls.pylos", 54);
int32_t v19 = ((*v18)).f_kind;
bool v20 = (v19) == (5);
bool v21 = v20;
if (v21) {
bool v22 = (v16) >= (INT64_C(0));
v21 = v22;
}
bool v23 = v21;
if (v23) {
pyt_28 * v24 = v10;
py_nonnull(v24, "compiler/calls.pylos", 54);
pyt_7 * v25 = ((*v24)).f_n;
py_nonnull(v25, "compiler/calls.pylos", 54);
py_str v26 = ((*v25)).f_name;
int64_t v27 = (int64_t)(((uint64_t)(v16) + (uint64_t)(INT64_C(1))));
py_bounds(v27, (v26).len, (v26).len, "compiler/calls.pylos", 54);
py_str v28 = (py_str){v27 ? (v26).data + v27 : (v26).data, (v26).len - v27};
py_nonnull(a1, "compiler/calls.pylos", 54);
bool v29 = py_str_eq(v28, ((*a1)).f_name);
v23 = v29;
}
if (v23) {
pyt_28 * v30 = v10;
py_nonnull(v30, "compiler/calls.pylos", 55);
pyt_7 * v31 = ((*v30)).f_n;
py_nonnull(v31, "compiler/calls.pylos", 55);
py_str v32 = ((*v31)).f_name;
py_bounds(0, v16, (v32).len, "compiler/calls.pylos", 55);
py_str v33 = (py_str){0 ? (v32).data + 0 : (v32).data, v16 - 0};
py_str v34 = v33;
pyt_28 * v35 = v10;
py_nonnull(v35, "compiler/calls.pylos", 57);
pyt_7 * v36 = ((*v35)).f_n;
bool v37 = pyf_takes_owner(v36, v33);
if (v37) {
v34 = ((py_str){(const uint8_t *)"value", 5});
}
py_nonnull(a0, "compiler/calls.pylos", 60);
pyt_8 * v38 = ((*a0)).f_src;
py_nonnull(a1, "compiler/calls.pylos", 60);
int64_t v39 = ((*a1)).f_at;
py_str v40 = v34;
py_nonnull(a1, "compiler/calls.pylos", 60);
py_str v41 = ((*a1)).f_name;
py_str v42 = pyf_cat4(v1, v40, ((py_str){(const uint8_t *)".", 1}), v41, ((py_str){(const uint8_t *)"(...)", 5}));
py_str v43 = pyf_cat5(v1, v3, ((py_str){(const uint8_t *)", it is a method of ", 20}), v33, ((py_str){(const uint8_t *)". Call it as ", 13}), v42);
pyf_reject(v38, v39, v43);
}
pyt_28 * v44 = v10;
py_nonnull(v44, "compiler/calls.pylos", 62);
v10 = ((*v44)).f_next;
}
py_nonnull(a1, "compiler/calls.pylos", 64);
py_str v45 = ((*a1)).f_name;
py_str v46 = pyf_cat(v1, ((py_str){(const uint8_t *)"fn ", 3}), v45);
py_str v47 = pyf_module_with(a0, v46);
bool v48 = !py_str_eq(v47, ((py_str){NULL, 0}));
if (v48) {
py_nonnull(a0, "compiler/calls.pylos", 66);
pyt_8 * v49 = ((*a0)).f_src;
py_nonnull(a1, "compiler/calls.pylos", 66);
int64_t v50 = ((*a1)).f_at;
py_str v51 = pyf_cat5(v1, v3, ((py_str){(const uint8_t *)". Add import \"", 14}), v47, ((py_str){(const uint8_t *)"\"", 1}), ((py_str){NULL, 0}));
pyf_reject(v49, v50, v51);
}
py_nonnull(a1, "compiler/calls.pylos", 68);
py_str v52 = ((*a1)).f_name;
pyt_23 v53 = pyf_guess(v52);
for (int64_t v54 = 0; v54 < 24; ++v54) {
py_str v55 = (pyc_intrinsics).data[v54];
pyf_consider((&(v53)), v55);
}
pyf_consider((&(v53)), ((py_str){(const uint8_t *)"alloc", 5}));
pyf_consider((&(v53)), ((py_str){(const uint8_t *)"sizeof", 6}));
py_nonnull(a0, "compiler/calls.pylos", 74);
pyt_29 * v56 = ((*a0)).f_p;
py_nonnull(v56, "compiler/calls.pylos", 74);
pyt_28 * v57 = ((*v56)).f_first;
for (;;) {
pyt_28 * v58 = v57;
bool v59 = (v58) != (((pyt_28 *)NULL));
if (!(v59)) break;
pyt_28 * v60 = v57;
py_nonnull(v60, "compiler/calls.pylos", 76);
pyt_7 * v61 = ((*v60)).f_n;
py_nonnull(v61, "compiler/calls.pylos", 76);
int32_t v62 = ((*v61)).f_kind;
bool v63 = (v62) == (5);
if (v63) {
pyt_28 * v64 = v57;
py_nonnull(v64, "compiler/calls.pylos", 77);
pyt_7 * v65 = ((*v64)).f_n;
py_nonnull(v65, "compiler/calls.pylos", 77);
py_str v66 = ((*v65)).f_name;
pyf_consider((&(v53)), v66);
}
pyt_28 * v67 = v57;
py_nonnull(v67, "compiler/calls.pylos", 79);
v57 = ((*v67)).f_next;
}
py_nonnull(a0, "compiler/calls.pylos", 81);
pyt_8 * v68 = ((*a0)).f_src;
py_nonnull(a1, "compiler/calls.pylos", 81);
int64_t v69 = ((*a1)).f_at;
py_str v70 = pyf_did_you_mean(v1, (&(v53)));
py_str v71 = pyf_cat(v1, v3, v70);
pyf_reject(v68, v69, v71);
}

static pyt_18 pyf_call_named(pyt_22 * a0, pyt_7 * a1, pyt_24 * a2) {
py_nonnull(a0, "compiler/calls.pylos", 85);
pyt_29 * v1 = ((*a0)).f_p;
py_nonnull(a1, "compiler/calls.pylos", 85);
py_str v2 = ((*a1)).f_name;
pyt_28 * v3 = pyf_global(v1, v2);
pyt_28 * v4 = v3;
bool v5 = (v4) == (((pyt_28 *)NULL));
bool v6 = v5;
if (!v6) {
pyt_28 * v7 = v3;
py_nonnull(v7, "compiler/calls.pylos", 86);
pyt_7 * v8 = ((*v7)).f_n;
py_nonnull(v8, "compiler/calls.pylos", 86);
int32_t v9 = ((*v8)).f_kind;
bool v10 = (v9) != (5);
v6 = v10;
}
if (v6) {
pyf_unknown_function(a0, a1);
}
pyt_28 * v11 = v3;
py_nonnull(v11, "compiler/calls.pylos", 89);
pyt_7 * v12 = ((*v11)).f_n;
py_nonnull(v12, "compiler/calls.pylos", 89);
pyt_7 * v13 = ((*v12)).f_a;
int64_t v14 = pyf_expr_count(v13);
pyf_call_arity(a0, a1, v14);
pyt_28 * v15 = v3;
pyt_28 * v16 = pyf_instance(a0, a1, v15, a2);
v3 = v16;
py_nonnull(a0, "compiler/calls.pylos", 91);
pyt_10 * v17 = ((*a0)).f_mem;
pyt_12 v18 = pyf_buffer(v17);
py_nonnull(a1, "compiler/calls.pylos", 92);
int32_t v19 = ((*a1)).f_kind;
bool v20 = (v19) == (49);
if (v20) {
pyf_put((&(v18)), ((py_str){(const uint8_t *)"pyspawn_", 8}));
}
else {
pyf_put((&(v18)), ((py_str){(const uint8_t *)"pyf_", 4}));
}
pyt_28 * v21 = v3;
py_nonnull(v21, "compiler/calls.pylos", 97);
py_str v22 = ((*v21)).f_symbol;
pyf_put((&(v18)), v22);
pyf_put((&(v18)), ((py_str){(const uint8_t *)"(", 1}));
pyt_28 * v23 = v3;
py_nonnull(v23, "compiler/calls.pylos", 99);
pyt_26 * v24 = ((*v23)).f_params;
py_nonnull(a1, "compiler/calls.pylos", 100);
pyt_7 * v25 = ((*a1)).f_a;
pyt_28 * v26 = v3;
py_nonnull(v26, "compiler/calls.pylos", 101);
pyt_7 * v27 = ((*v26)).f_n;
py_nonnull(v27, "compiler/calls.pylos", 101);
pyt_7 * v28 = ((*v27)).f_a;
for (;;) {
pyt_26 * v29 = v24;
bool v30 = (v29) != (((pyt_26 *)NULL));
if (!(v30)) break;
pyt_7 * v31 = v25;
pyt_7 * v32 = v28;
py_nonnull(v32, "compiler/calls.pylos", 103);
pyt_7 * v33 = ((*v32)).f_a;
pyt_26 * v34 = v24;
py_nonnull(v34, "compiler/calls.pylos", 103);
pyt_24 * v35 = ((*v34)).f_ty;
pyt_18 v36 = pyf_argument(a0, a1, v31, v33, v35);
pyt_26 * v37 = v24;
pyt_28 * v38 = v3;
py_nonnull(v38, "compiler/calls.pylos", 104);
bool v39 = (v37) != (((*v38)).f_params);
if (v39) {
pyf_put((&(v18)), ((py_str){(const uint8_t *)", ", 2}));
}
pyf_put((&(v18)), (v36).f_code);
pyt_26 * v40 = v24;
py_nonnull(v40, "compiler/calls.pylos", 108);
v24 = ((*v40)).f_next;
pyt_7 * v41 = v25;
py_nonnull(v41, "compiler/calls.pylos", 109);
v25 = ((*v41)).f_next;
pyt_7 * v42 = v28;
py_nonnull(v42, "compiler/calls.pylos", 110);
v28 = ((*v42)).f_next;
}
pyf_put((&(v18)), ((py_str){(const uint8_t *)")", 1}));
py_nonnull(a1, "compiler/calls.pylos", 113);
int32_t v43 = ((*a1)).f_kind;
bool v44 = (v43) == (49);
if (v44) {
pyt_28 * v45 = v3;
py_nonnull(v45, "compiler/calls.pylos", 114);
pyt_24 * v46 = ((*v45)).f_ty;
py_nonnull(v46, "compiler/calls.pylos", 114);
int32_t v47 = ((*v46)).f_kind;
bool v48 = (v47) != (0);
if (v48) {
py_nonnull(a0, "compiler/calls.pylos", 115);
pyt_8 * v49 = ((*a0)).f_src;
py_nonnull(a1, "compiler/calls.pylos", 115);
int64_t v50 = ((*a1)).f_at;
pyf_reject(v49, v50, ((py_str){(const uint8_t *)"spawn expects a function returning void", 39}));
}
pyt_28 * v51 = v3;
py_nonnull(v51, "compiler/calls.pylos", 117);
((*v51)).f_spawned = true;
py_nonnull(a0, "compiler/calls.pylos", 118);
pyt_29 * v52 = ((*a0)).f_p;
py_nonnull(v52, "compiler/calls.pylos", 118);
pyt_24 * v53 = ((*v52)).f_thread_ty;
py_str v54 = pyf_content((&(v18)));
pyt_18 v55 = pyf_temp(a0, v53, v54);
return v55;
}
pyt_28 * v56 = v3;
py_nonnull(v56, "compiler/calls.pylos", 120);
pyt_24 * v57 = ((*v56)).f_ty;
py_str v58 = pyf_content((&(v18)));
pyt_18 v59 = pyf_call_invoke(a0, v57, v58);
return v59;
}

static py_str pyf_printer(pyt_24 * a0) {
py_nonnull(a0, "compiler/calls.pylos", 125);
int32_t v1 = ((*a0)).f_kind;
bool v2 = (v1) == (2);
if (v2) {
return ((py_str){(const uint8_t *)"str", 3});
}
bool v3 = (v1) == (1);
if (v3) {
return ((py_str){(const uint8_t *)"bool", 4});
}
bool v4 = (v1) == (6);
if (v4) {
return ((py_str){(const uint8_t *)"float", 5});
}
bool v5 = (v1) == (5);
if (v5) {
return ((py_str){(const uint8_t *)"digits", 6});
}
bool v6 = (v1) == (4);
bool v7 = v6;
if (!v7) {
bool v8 = (v1) == (7);
v7 = v8;
}
if (v7) {
return ((py_str){(const uint8_t *)"int", 3});
}
bool v9 = (v1) == (9);
if (v9) {
return ((py_str){(const uint8_t *)"ptr", 3});
}
return ((py_str){NULL, 0});
}

static void pyf_print_value(pyt_22 * a0, py_str a1, pyt_18 a2) {
py_str v1 = ((py_str){(const uint8_t *)");", 2});
py_nonnull((a2).f_ty, "compiler/calls.pylos", 149);
int32_t v2 = ((*(a2).f_ty)).f_kind;
bool v3 = (v2) == (5);
bool v4 = v3;
if (!v4) {
py_nonnull((a2).f_ty, "compiler/calls.pylos", 149);
int32_t v5 = ((*(a2).f_ty)).f_kind;
bool v6 = (v5) == (6);
bool v7 = v6;
if (v7) {
py_nonnull((a2).f_ty, "compiler/calls.pylos", 149);
int64_t v8 = ((*(a2).f_ty)).f_bits;
bool v9 = (v8) == (INT64_C(64));
v7 = v9;
}
v4 = v7;
}
if (v4) {
v1 = ((py_str){(const uint8_t *)", false);", 9});
}
else {
py_nonnull((a2).f_ty, "compiler/calls.pylos", 151);
int32_t v10 = ((*(a2).f_ty)).f_kind;
bool v11 = (v10) == (6);
if (v11) {
v1 = ((py_str){(const uint8_t *)", true);", 8});
}
}
py_nonnull(a0, "compiler/calls.pylos", 154);
pyt_10 * v12 = ((*a0)).f_mem;
py_nonnull(a0, "compiler/calls.pylos", 154);
pyt_10 * v13 = ((*a0)).f_mem;
py_str v14 = pyf_printer((a2).f_ty);
py_str v15 = pyf_cat5(v13, ((py_str){(const uint8_t *)"py_out_", 7}), v14, ((py_str){(const uint8_t *)"(&", 2}), a1, ((py_str){(const uint8_t *)", ", 2}));
py_str v16 = v1;
py_str v17 = pyf_cat3(v12, v15, (a2).f_code, v16);
pyf_line(a0, v17);
}

static py_str pyf_print_start(pyt_22 * a0, py_str a1) {
py_nonnull(a0, "compiler/calls.pylos", 158);
pyt_10 * v1 = ((*a0)).f_mem;
py_str v2 = pyf_fresh(a0);
bool v3 = py_str_eq(a1, ((py_str){(const uint8_t *)"stderr", 6}));
if (v3) {
pyf_line(a0, ((py_str){(const uint8_t *)"fflush(stdout);", 15}));
}
py_str v4 = pyf_cat3(v1, ((py_str){(const uint8_t *)"py_out ", 7}), v2, ((py_str){(const uint8_t *)";", 1}));
pyf_line(a0, v4);
py_str v5 = pyf_cat4(v1, v2, ((py_str){(const uint8_t *)".file = ", 8}), a1, ((py_str){(const uint8_t *)";", 1}));
pyf_line(a0, v5);
py_str v6 = pyf_cat4(v1, v2, ((py_str){(const uint8_t *)".len = 0;\012", 10}), v2, ((py_str){(const uint8_t *)".locked = false;", 16}));
pyf_line(a0, v6);
return v2;
}

static pyt_18 pyf_call_print(pyt_22 * a0, pyt_7 * a1) {
py_nonnull(a0, "compiler/calls.pylos", 171);
pyt_10 * v1 = ((*a0)).f_mem;
py_nonnull(a1, "compiler/calls.pylos", 172);
pyt_7 * v2 = ((*a1)).f_a;
int64_t v3 = pyf_expr_count(v2);
int64_t v4 = (int64_t)(((uint64_t)(v3) * (uint64_t)(((int64_t)sizeof(pyt_18)))));
uint8_t * v5 = pyf_take(v1, v4);
pyt_18 * v6 = ((pyt_18 *)(v5));
if (v3 < 0 || (v3 && !(v6))) py_fail("compiler/calls.pylos", 173, "invalid view");
pyt_47 v7 = (pyt_47){v6, v3};
py_nonnull(a1, "compiler/calls.pylos", 174);
pyt_7 * v8 = ((*a1)).f_a;
for (int64_t v9 = INT64_C(0); v9 < v3; ++v9) {
int64_t v10 = py_index(v9, (v7).len, "compiler/calls.pylos", 176);
pyt_7 * v11 = v8;
pyt_18 v12 = pyf_value(a0, v11, ((pyt_24 *)NULL));
pyt_18 v13 = pyf_freeze(a0, v12);
(v7).data[v10] = v13;
int64_t v14 = py_index(v9, (v7).len, "compiler/calls.pylos", 177);
pyt_24 * v15 = ((v7).data[v14]).f_ty;
py_str v16 = pyf_printer(v15);
bool v17 = py_str_eq(v16, ((py_str){NULL, 0}));
if (v17) {
py_nonnull(a0, "compiler/calls.pylos", 178);
pyt_8 * v18 = ((*a0)).f_src;
pyt_7 * v19 = v8;
py_nonnull(v19, "compiler/calls.pylos", 178);
int64_t v20 = ((*v19)).f_at;
int64_t v21 = py_index(v9, (v7).len, "compiler/calls.pylos", 178);
pyt_24 * v22 = ((v7).data[v21]).f_ty;
py_nonnull(v22, "compiler/calls.pylos", 178);
py_str v23 = ((*v22)).f_name;
py_str v24 = pyf_cat3(v1, ((py_str){(const uint8_t *)"cannot print ", 13}), v23, ((py_str){(const uint8_t *)". Print its parts", 17}));
pyf_reject(v18, v20, v24);
}
pyt_7 * v25 = v8;
py_nonnull(v25, "compiler/calls.pylos", 180);
v8 = ((*v25)).f_next;
}
py_str v26 = ((py_str){(const uint8_t *)"stdout", 6});
py_nonnull(a1, "compiler/calls.pylos", 183);
py_str v27 = ((*a1)).f_name;
int64_t v28 = py_index(INT64_C(0), (v27).len, "compiler/calls.pylos", 183);
uint8_t v29 = (v27).data[v28];
bool v30 = (v29) == (UINT64_C(101));
if (v30) {
v26 = ((py_str){(const uint8_t *)"stderr", 6});
}
py_str v31 = v26;
py_str v32 = pyf_print_start(a0, v31);
for (int64_t v33 = 0; v33 < (v7).len; ++v33) {
pyt_18 v34 = (v7).data[v33];
pyf_print_value(a0, v32, v34);
}
py_nonnull(a1, "compiler/calls.pylos", 190);
py_str v35 = ((*a1)).f_name;
bool v36 = py_str_eq(v35, ((py_str){(const uint8_t *)"println", 7}));
bool v37 = v36;
if (!v37) {
py_nonnull(a1, "compiler/calls.pylos", 190);
py_str v38 = ((*a1)).f_name;
bool v39 = py_str_eq(v38, ((py_str){(const uint8_t *)"eprintln", 8}));
v37 = v39;
}
if (v37) {
py_str v40 = pyf_cat3(v1, ((py_str){(const uint8_t *)"py_out_byte(&", 13}), v32, ((py_str){(const uint8_t *)", '\\n');", 8}));
pyf_line(a0, v40);
}
py_str v41 = pyf_cat3(v1, ((py_str){(const uint8_t *)"py_out_end(&", 12}), v32, ((py_str){(const uint8_t *)");", 2}));
pyf_line(a0, v41);
py_nonnull(a0, "compiler/calls.pylos", 194);
pyt_29 * v42 = ((*a0)).f_p;
py_nonnull(v42, "compiler/calls.pylos", 194);
pyt_24 * v43 = ((*v42)).f_void_ty;
pyt_18 v44 = pyf_plain(v43, ((py_str){NULL, 0}));
return v44;
}

static pyt_18 pyf_call_assert(pyt_22 * a0, pyt_7 * a1) {
py_nonnull(a0, "compiler/calls.pylos", 199);
pyt_10 * v1 = ((*a0)).f_mem;
py_nonnull(a1, "compiler/calls.pylos", 200);
int64_t v2 = ((*a1)).f_at;
py_str v3 = pyf_loc(a0, v2);
py_nonnull(a1, "compiler/calls.pylos", 201);
pyt_7 * v4 = ((*a1)).f_a;
py_nonnull(v4, "compiler/calls.pylos", 202);
int32_t v5 = ((*v4)).f_kind;
bool v6 = (v5) == (34);
bool v7 = v6;
if (v7) {
py_nonnull(v4, "compiler/calls.pylos", 202);
py_str v8 = ((*v4)).f_name;
bool v9 = pyf_expr_compare(v8);
v7 = v9;
}
if (v7) {
py_nonnull(v4, "compiler/calls.pylos", 203);
pyt_7 * v10 = ((*v4)).f_a;
pyt_14 v11 = pyf_probe(a0, v10);
py_nonnull(v4, "compiler/calls.pylos", 204);
pyt_7 * v12 = ((*v4)).f_b;
pyt_14 v13 = pyf_probe(a0, v12);
bool v14 = ((v11).f_ty) != (((pyt_24 *)NULL));
bool v15 = v14;
if (v15) {
bool v16 = ((v13).f_ty) != (((pyt_24 *)NULL));
v15 = v16;
}
bool v17 = v15;
if (v17) {
py_str v18 = pyf_printer((v11).f_ty);
bool v19 = !py_str_eq(v18, ((py_str){NULL, 0}));
v17 = v19;
}
bool v20 = v17;
if (v20) {
py_str v21 = pyf_printer((v13).f_ty);
bool v22 = !py_str_eq(v21, ((py_str){NULL, 0}));
v20 = v22;
}
if (v20) {
pyt_16 v23 = pyf_operands(a0, v4, ((pyt_24 *)NULL));
pyt_18 v24 = pyf_freeze(a0, (v23).f_right);
py_nonnull(v4, "compiler/calls.pylos", 208);
int64_t v25 = ((*v4)).f_at;
py_nonnull(v4, "compiler/calls.pylos", 208);
py_str v26 = ((*v4)).f_name;
pyt_18 v27 = pyf_binary(a0, v25, v26, (v23).f_left, v24);
py_str v28 = pyf_cat3(v1, ((py_str){(const uint8_t *)"if (!(", 6}), (v27).f_code, ((py_str){(const uint8_t *)")) {", 4}));
pyf_line(a0, v28);
py_str v29 = pyf_print_start(a0, ((py_str){(const uint8_t *)"stderr", 6}));
py_str v30 = pyf_cat5(v1, ((py_str){(const uint8_t *)"py_out_place(&", 14}), v29, ((py_str){(const uint8_t *)", ", 2}), v3, ((py_str){(const uint8_t *)");", 2}));
pyf_line(a0, v30);
pyf_print_value(a0, v29, (v23).f_left);
py_nonnull(v4, "compiler/calls.pylos", 213);
py_str v31 = ((*v4)).f_name;
py_str v32 = pyf_cat3(v1, ((py_str){(const uint8_t *)" ", 1}), v31, ((py_str){(const uint8_t *)" ", 1}));
py_str v33 = pyf_literal(v1, v32);
py_str v34 = pyf_cat5(v1, ((py_str){(const uint8_t *)"py_out_str(&", 12}), v29, ((py_str){(const uint8_t *)", ", 2}), v33, ((py_str){(const uint8_t *)");", 2}));
pyf_line(a0, v34);
pyf_print_value(a0, v29, v24);
py_str v35 = pyf_cat3(v1, ((py_str){(const uint8_t *)"py_out_byte(&", 13}), v29, ((py_str){(const uint8_t *)", '\\n');", 8}));
pyf_line(a0, v35);
py_str v36 = pyf_cat3(v1, ((py_str){(const uint8_t *)"py_out_end(&", 12}), v29, ((py_str){(const uint8_t *)");\012exit(1);\012}", 13}));
pyf_line(a0, v36);
py_nonnull(a0, "compiler/calls.pylos", 217);
pyt_29 * v37 = ((*a0)).f_p;
py_nonnull(v37, "compiler/calls.pylos", 217);
pyt_24 * v38 = ((*v37)).f_void_ty;
pyt_18 v39 = pyf_plain(v38, ((py_str){NULL, 0}));
return v39;
}
}
py_nonnull(a0, "compiler/calls.pylos", 220);
pyt_29 * v40 = ((*a0)).f_p;
py_nonnull(v40, "compiler/calls.pylos", 220);
pyt_24 * v41 = ((*v40)).f_bool_ty;
pyt_18 v42 = pyf_value(a0, v4, v41);
py_str v43 = pyf_cat5(v1, ((py_str){(const uint8_t *)"if (!(", 6}), (v42).f_code, ((py_str){(const uint8_t *)")) py_fail(", 11}), v3, ((py_str){(const uint8_t *)", \"assertion failed\");", 22}));
pyf_line(a0, v43);
py_nonnull(a0, "compiler/calls.pylos", 222);
pyt_29 * v44 = ((*a0)).f_p;
py_nonnull(v44, "compiler/calls.pylos", 222);
pyt_24 * v45 = ((*v44)).f_void_ty;
pyt_18 v46 = pyf_plain(v45, ((py_str){NULL, 0}));
return v46;
}

static pyt_18 pyf_expr_call(pyt_22 * a0, pyt_7 * a1, pyt_24 * a2) {
py_nonnull(a1, "compiler/calls.pylos", 226);
py_str v1 = ((*a1)).f_name;
bool v2 = pyf_intrinsic(v1);
bool v3 = ((bool)!(v2));
if (v3) {
pyt_18 v4 = pyf_call_named(a0, a1, a2);
return v4;
}
py_nonnull(a1, "compiler/calls.pylos", 230);
int32_t v5 = ((*a1)).f_kind;
bool v6 = (v5) == (49);
if (v6) {
py_nonnull(a0, "compiler/calls.pylos", 231);
pyt_8 * v7 = ((*a0)).f_src;
py_nonnull(a1, "compiler/calls.pylos", 231);
int64_t v8 = ((*a1)).f_at;
pyf_reject(v7, v8, ((py_str){(const uint8_t *)"spawn expects a named function", 30}));
}
bool v9 = py_str_eq(v1, ((py_str){(const uint8_t *)"print", 5}));
bool v10 = v9;
if (!v10) {
bool v11 = py_str_eq(v1, ((py_str){(const uint8_t *)"println", 7}));
v10 = v11;
}
bool v12 = v10;
if (!v12) {
bool v13 = py_str_eq(v1, ((py_str){(const uint8_t *)"eprint", 6}));
v12 = v13;
}
bool v14 = v12;
if (!v14) {
bool v15 = py_str_eq(v1, ((py_str){(const uint8_t *)"eprintln", 8}));
v14 = v15;
}
if (v14) {
pyt_18 v16 = pyf_call_print(a0, a1);
return v16;
}
bool v17 = py_str_eq(v1, ((py_str){(const uint8_t *)"assert", 6}));
if (v17) {
pyf_call_arity(a0, a1, INT64_C(1));
pyt_18 v18 = pyf_call_assert(a0, a1);
return v18;
}
py_nonnull(a0, "compiler/calls.pylos", 240);
pyt_29 * v19 = ((*a0)).f_p;
py_nonnull(a0, "compiler/calls.pylos", 241);
pyt_10 * v20 = ((*a0)).f_mem;
py_nonnull(a1, "compiler/calls.pylos", 242);
int64_t v21 = ((*a1)).f_at;
py_str v22 = pyf_loc(a0, v21);
bool v23 = py_str_eq(v1, ((py_str){(const uint8_t *)"argc", 4}));
bool v24 = v23;
if (!v24) {
bool v25 = py_str_eq(v1, ((py_str){(const uint8_t *)"stdin", 5}));
v24 = v25;
}
bool v26 = v24;
if (!v26) {
bool v27 = py_str_eq(v1, ((py_str){(const uint8_t *)"time", 4}));
v26 = v27;
}
if (v26) {
pyf_call_arity(a0, a1, INT64_C(0));
bool v28 = py_str_eq(v1, ((py_str){(const uint8_t *)"argc", 4}));
if (v28) {
py_nonnull(v19, "compiler/calls.pylos", 246);
pyt_24 * v29 = ((*v19)).f_int_ty;
pyt_18 v30 = pyf_temp(a0, v29, ((py_str){(const uint8_t *)"(int64_t)py_argc - 1", 20}));
return v30;
}
bool v31 = py_str_eq(v1, ((py_str){(const uint8_t *)"time", 4}));
if (v31) {
py_nonnull(v19, "compiler/calls.pylos", 249);
pyt_24 * v32 = ((*v19)).f_float_ty;
pyt_18 v33 = pyf_temp(a0, v32, ((py_str){(const uint8_t *)"py_time()", 9}));
return v33;
}
py_nonnull(v19, "compiler/calls.pylos", 251);
pyt_24 * v34 = ((*v19)).f_str_ty;
py_str v35 = pyf_cat3(v20, ((py_str){(const uint8_t *)"py_read(stdin, ", 15}), v22, ((py_str){(const uint8_t *)")", 1}));
pyt_18 v36 = pyf_temp(a0, v34, v35);
return v36;
}
pyt_24 * v37 = ((pyt_24 *)NULL);
pyt_24 * v38 = ((pyt_24 *)NULL);
bool v39 = py_str_eq(v1, ((py_str){(const uint8_t *)"arg", 3}));
bool v40 = v39;
if (!v40) {
bool v41 = py_str_eq(v1, ((py_str){(const uint8_t *)"format_int", 10}));
v40 = v41;
}
if (v40) {
py_nonnull(v19, "compiler/calls.pylos", 256);
v37 = ((*v19)).f_int_ty;
}
bool v42 = py_str_eq(v1, ((py_str){(const uint8_t *)"panic", 5}));
bool v43 = v42;
if (!v43) {
bool v44 = py_str_eq(v1, ((py_str){(const uint8_t *)"read_file", 9}));
v43 = v44;
}
bool v45 = v43;
if (!v45) {
bool v46 = py_str_eq(v1, ((py_str){(const uint8_t *)"parse_int", 9}));
v45 = v46;
}
if (v45) {
py_nonnull(v19, "compiler/calls.pylos", 259);
v37 = ((*v19)).f_str_ty;
}
bool v47 = py_str_eq(v1, ((py_str){(const uint8_t *)"concat", 6}));
bool v48 = v47;
if (!v48) {
bool v49 = py_str_eq(v1, ((py_str){(const uint8_t *)"write_file", 10}));
v48 = v49;
}
if (v48) {
py_nonnull(v19, "compiler/calls.pylos", 262);
v37 = ((*v19)).f_str_ty;
py_nonnull(v19, "compiler/calls.pylos", 263);
v38 = ((*v19)).f_str_ty;
}
bool v50 = py_str_eq(v1, ((py_str){(const uint8_t *)"sleep", 5}));
if (v50) {
py_nonnull(v19, "compiler/calls.pylos", 266);
v37 = ((*v19)).f_float_ty;
}
bool v51 = py_str_eq(v1, ((py_str){(const uint8_t *)"format_float", 12}));
if (v51) {
py_nonnull(v19, "compiler/calls.pylos", 269);
v37 = ((*v19)).f_float_ty;
py_nonnull(v19, "compiler/calls.pylos", 270);
v38 = ((*v19)).f_int_ty;
}
bool v52 = py_str_eq(v1, ((py_str){(const uint8_t *)"join", 4}));
if (v52) {
py_nonnull(v19, "compiler/calls.pylos", 273);
v37 = ((*v19)).f_thread_ty;
}
bool v53 = py_str_eq(v1, ((py_str){(const uint8_t *)"view", 4}));
if (v53) {
py_nonnull(v19, "compiler/calls.pylos", 276);
v38 = ((*v19)).f_int_ty;
}
bool v54 = py_str_eq(v1, ((py_str){(const uint8_t *)"text", 4}));
if (v54) {
py_nonnull(v19, "compiler/calls.pylos", 279);
pyt_24 * v55 = ((*v19)).f_byte_ty;
pyt_24 * v56 = pyf_slice_type(v19, v55);
v37 = v56;
}
pyt_24 * v57 = v38;
bool v58 = (v57) == (((pyt_24 *)NULL));
if (v58) {
pyf_call_arity(a0, a1, INT64_C(1));
}
else {
pyf_call_arity(a0, a1, INT64_C(2));
}
py_nonnull(a1, "compiler/calls.pylos", 286);
pyt_7 * v59 = ((*a1)).f_a;
pyt_24 * v60 = v37;
pyt_18 v61 = pyf_value(a0, v59, v60);
pyt_24 * v62 = (v61).f_ty;
bool v63 = py_str_eq(v1, ((py_str){(const uint8_t *)"len", 3}));
bool v64 = v63;
if (v64) {
py_nonnull(v62, "compiler/calls.pylos", 288);
int32_t v65 = ((*v62)).f_kind;
bool v66 = (v65) == (11);
v64 = v66;
}
if (v64) {
py_nonnull(v19, "compiler/calls.pylos", 289);
pyt_24 * v67 = ((*v19)).f_int_ty;
py_nonnull(v62, "compiler/calls.pylos", 289);
int64_t v68 = ((*v62)).f_count;
py_str v69 = pyf_number(v20, v68);
py_str v70 = pyf_cat3(v20, ((py_str){(const uint8_t *)"INT64_C(", 8}), v69, ((py_str){(const uint8_t *)")", 1}));
pyt_18 v71 = pyf_plain(v67, v70);
return v71;
}
pyt_18 v72 = pyf_freeze(a0, v61);
py_str v73 = ((py_str){NULL, 0});
pyt_24 * v74 = v38;
bool v75 = (v74) != (((pyt_24 *)NULL));
if (v75) {
py_nonnull(a1, "compiler/calls.pylos", 294);
pyt_7 * v76 = ((*a1)).f_a;
py_nonnull(v76, "compiler/calls.pylos", 294);
pyt_7 * v77 = ((*v76)).f_next;
pyt_24 * v78 = v38;
pyt_18 v79 = pyf_value(a0, v77, v78);
pyt_18 v80 = pyf_freeze(a0, v79);
v73 = (v80).f_code;
}
bool v81 = py_str_eq(v1, ((py_str){(const uint8_t *)"free", 4}));
bool v82 = v81;
if (v82) {
bool v83 = ((v61).f_origin) != (0);
v82 = v83;
}
if (v82) {
py_nonnull(a0, "compiler/calls.pylos", 297);
pyt_8 * v84 = ((*a0)).f_src;
py_nonnull(a1, "compiler/calls.pylos", 297);
pyt_7 * v85 = ((*a1)).f_a;
py_nonnull(v85, "compiler/calls.pylos", 297);
int64_t v86 = ((*v85)).f_at;
pyf_reject(v84, v86, ((py_str){(const uint8_t *)"cannot free borrowed storage, free the original allocation", 58}));
}
py_nonnull(v19, "compiler/calls.pylos", 299);
pyt_24 * v87 = ((*v19)).f_void_ty;
py_str v88 = ((py_str){NULL, 0});
int32_t v89 = 0;
bool v90 = py_str_eq(v1, ((py_str){(const uint8_t *)"arg", 3}));
bool v91 = v90;
if (!v91) {
bool v92 = py_str_eq(v1, ((py_str){(const uint8_t *)"read_file", 9}));
v91 = v92;
}
bool v93 = v91;
if (!v93) {
bool v94 = py_str_eq(v1, ((py_str){(const uint8_t *)"parse_int", 9}));
v93 = v94;
}
bool v95 = v93;
if (!v95) {
bool v96 = py_str_eq(v1, ((py_str){(const uint8_t *)"panic", 5}));
v95 = v96;
}
bool v97 = v95;
if (!v97) {
bool v98 = py_str_eq(v1, ((py_str){(const uint8_t *)"sleep", 5}));
v97 = v98;
}
bool v99 = v97;
if (!v99) {
bool v100 = py_str_eq(v1, ((py_str){(const uint8_t *)"join", 4}));
v99 = v100;
}
if (v99) {
bool v101 = py_str_eq(v1, ((py_str){(const uint8_t *)"arg", 3}));
bool v102 = v101;
if (!v102) {
bool v103 = py_str_eq(v1, ((py_str){(const uint8_t *)"read_file", 9}));
v102 = v103;
}
if (v102) {
py_nonnull(v19, "compiler/calls.pylos", 304);
v87 = ((*v19)).f_str_ty;
}
bool v104 = py_str_eq(v1, ((py_str){(const uint8_t *)"arg", 3}));
if (v104) {
v89 = 1;
}
bool v105 = py_str_eq(v1, ((py_str){(const uint8_t *)"parse_int", 9}));
if (v105) {
py_nonnull(v19, "compiler/calls.pylos", 310);
v87 = ((*v19)).f_int_ty;
}
py_str v106 = pyf_cat3(v20, ((py_str){(const uint8_t *)", ", 2}), v22, ((py_str){(const uint8_t *)")", 1}));
py_str v107 = pyf_cat5(v20, ((py_str){(const uint8_t *)"py_", 3}), v1, ((py_str){(const uint8_t *)"(", 1}), (v72).f_code, v106);
v88 = v107;
}
else {
bool v108 = py_str_eq(v1, ((py_str){(const uint8_t *)"write_file", 10}));
if (v108) {
py_str v109 = v73;
py_str v110 = pyf_cat3(v20, ((py_str){(const uint8_t *)", ", 2}), v22, ((py_str){(const uint8_t *)")", 1}));
py_str v111 = pyf_cat5(v20, ((py_str){(const uint8_t *)"py_write_file(", 14}), (v72).f_code, ((py_str){(const uint8_t *)", ", 2}), v109, v110);
v88 = v111;
}
else {
bool v112 = py_str_eq(v1, ((py_str){(const uint8_t *)"concat", 6}));
if (v112) {
py_nonnull(v19, "compiler/calls.pylos", 316);
v87 = ((*v19)).f_str_ty;
py_str v113 = v73;
py_str v114 = pyf_cat3(v20, ((py_str){(const uint8_t *)", ", 2}), v22, ((py_str){(const uint8_t *)")", 1}));
py_str v115 = pyf_cat5(v20, ((py_str){(const uint8_t *)"py_concat(", 10}), (v72).f_code, ((py_str){(const uint8_t *)", ", 2}), v113, v114);
v88 = v115;
}
else {
bool v116 = py_str_eq(v1, ((py_str){(const uint8_t *)"format_float", 12}));
if (v116) {
py_nonnull(v19, "compiler/calls.pylos", 319);
v87 = ((*v19)).f_str_ty;
py_str v117 = v73;
py_str v118 = pyf_cat3(v20, ((py_str){(const uint8_t *)", ", 2}), v22, ((py_str){(const uint8_t *)")", 1}));
py_str v119 = pyf_cat5(v20, ((py_str){(const uint8_t *)"py_format_float(", 16}), (v72).f_code, ((py_str){(const uint8_t *)", ", 2}), v117, v118);
v88 = v119;
}
else {
bool v120 = py_str_eq(v1, ((py_str){(const uint8_t *)"format_int", 10}));
if (v120) {
py_nonnull(v19, "compiler/calls.pylos", 322);
v87 = ((*v19)).f_str_ty;
py_str v121 = pyf_cat5(v20, ((py_str){(const uint8_t *)"py_format_int(", 14}), (v72).f_code, ((py_str){(const uint8_t *)", ", 2}), v22, ((py_str){(const uint8_t *)")", 1}));
v88 = v121;
}
else {
bool v122 = py_str_eq(v1, ((py_str){(const uint8_t *)"len", 3}));
bool v123 = v122;
if (v123) {
py_nonnull(v62, "compiler/calls.pylos", 324);
int32_t v124 = ((*v62)).f_kind;
bool v125 = (v124) == (2);
bool v126 = v125;
if (!v126) {
py_nonnull(v62, "compiler/calls.pylos", 324);
int32_t v127 = ((*v62)).f_kind;
bool v128 = (v127) == (10);
v126 = v128;
}
v123 = v126;
}
if (v123) {
py_nonnull(v19, "compiler/calls.pylos", 325);
v87 = ((*v19)).f_int_ty;
py_str v129 = pyf_cat3(v20, ((py_str){(const uint8_t *)"(", 1}), (v72).f_code, ((py_str){(const uint8_t *)").len", 5}));
v88 = v129;
}
else {
bool v130 = py_str_eq(v1, ((py_str){(const uint8_t *)"hash_of", 7}));
if (v130) {
py_nonnull(v19, "compiler/calls.pylos", 328);
v87 = ((*v19)).f_uint_ty;
py_nonnull(v62, "compiler/calls.pylos", 329);
int32_t v131 = ((*v62)).f_kind;
bool v132 = (v131) == (2);
if (v132) {
py_str v133 = pyf_cat3(v20, ((py_str){(const uint8_t *)"py_hash_str(", 12}), (v72).f_code, ((py_str){(const uint8_t *)")", 1}));
v88 = v133;
}
else {
bool v134 = pyf_integer(v62);
bool v135 = v134;
if (!v135) {
py_nonnull(v62, "compiler/calls.pylos", 331);
int32_t v136 = ((*v62)).f_kind;
bool v137 = (v136) == (1);
v135 = v137;
}
bool v138 = v135;
if (!v138) {
py_nonnull(v62, "compiler/calls.pylos", 331);
int32_t v139 = ((*v62)).f_kind;
bool v140 = (v139) == (7);
v138 = v140;
}
if (v138) {
py_str v141 = pyf_cat3(v20, ((py_str){(const uint8_t *)"py_hash_int((uint64_t)(", 23}), (v72).f_code, ((py_str){(const uint8_t *)"))", 2}));
v88 = v141;
}
else {
py_nonnull(a0, "compiler/calls.pylos", 334);
pyt_8 * v142 = ((*a0)).f_src;
py_nonnull(a1, "compiler/calls.pylos", 334);
pyt_7 * v143 = ((*a1)).f_a;
py_nonnull(v143, "compiler/calls.pylos", 334);
int64_t v144 = ((*v143)).f_at;
py_nonnull(v62, "compiler/calls.pylos", 334);
py_str v145 = ((*v62)).f_name;
py_str v146 = pyf_cat(v20, ((py_str){(const uint8_t *)"hash_of expects a string, integer, bool or enum, found ", 55}), v145);
pyf_reject(v142, v144, v146);
}
}
}
else {
bool v147 = py_str_eq(v1, ((py_str){(const uint8_t *)"free", 4}));
bool v148 = v147;
if (v148) {
py_nonnull(v62, "compiler/calls.pylos", 336);
int32_t v149 = ((*v62)).f_kind;
bool v150 = (v149) == (9);
v148 = v150;
}
if (v148) {
py_str v151 = pyf_cat3(v20, ((py_str){(const uint8_t *)"free(", 5}), (v72).f_code, ((py_str){(const uint8_t *)")", 1}));
v88 = v151;
}
else {
bool v152 = py_str_eq(v1, ((py_str){(const uint8_t *)"free", 4}));
bool v153 = v152;
if (v153) {
py_nonnull(v62, "compiler/calls.pylos", 338);
int32_t v154 = ((*v62)).f_kind;
bool v155 = (v154) == (2);
bool v156 = v155;
if (!v156) {
py_nonnull(v62, "compiler/calls.pylos", 338);
int32_t v157 = ((*v62)).f_kind;
bool v158 = (v157) == (10);
v156 = v158;
}
v153 = v156;
}
if (v153) {
py_str v159 = pyf_cat3(v20, ((py_str){(const uint8_t *)"free((void *)(", 14}), (v72).f_code, ((py_str){(const uint8_t *)").data)", 7}));
v88 = v159;
}
else {
bool v160 = py_str_eq(v1, ((py_str){(const uint8_t *)"data", 4}));
if (v160) {
v89 = (v61).f_origin;
py_str v161 = pyf_cat3(v20, ((py_str){(const uint8_t *)"(", 1}), (v72).f_code, ((py_str){(const uint8_t *)").data", 6}));
v88 = v161;
py_nonnull(v62, "compiler/calls.pylos", 343);
int32_t v162 = ((*v62)).f_kind;
bool v163 = (v162) == (10);
if (v163) {
py_nonnull(v62, "compiler/calls.pylos", 344);
pyt_24 * v164 = ((*v62)).f_inner;
pyt_24 * v165 = pyf_pointer(v19, v164);
v87 = v165;
}
else {
py_nonnull(v62, "compiler/calls.pylos", 345);
int32_t v166 = ((*v62)).f_kind;
bool v167 = (v166) == (2);
if (v167) {
py_nonnull(v19, "compiler/calls.pylos", 347);
pyt_24 * v168 = ((*v19)).f_byte_ty;
pyt_24 * v169 = pyf_pointer(v19, v168);
v87 = v169;
py_str v170 = pyf_cat3(v20, ((py_str){(const uint8_t *)"(uint8_t *)(", 12}), (v72).f_code, ((py_str){(const uint8_t *)").data", 6}));
v88 = v170;
}
else {
py_nonnull(a0, "compiler/calls.pylos", 350);
pyt_8 * v171 = ((*a0)).f_src;
py_nonnull(a1, "compiler/calls.pylos", 350);
int64_t v172 = ((*a1)).f_at;
py_nonnull(v62, "compiler/calls.pylos", 350);
py_str v173 = ((*v62)).f_name;
py_str v174 = pyf_cat(v20, ((py_str){(const uint8_t *)"data expects a slice or str, found ", 35}), v173);
pyf_reject(v171, v172, v174);
}
}
}
else {
bool v175 = py_str_eq(v1, ((py_str){(const uint8_t *)"view", 4}));
bool v176 = v175;
if (!v176) {
bool v177 = py_str_eq(v1, ((py_str){(const uint8_t *)"text", 4}));
v176 = v177;
}
if (v176) {
v89 = 1;
bool v178 = ((v61).f_origin) == (2);
if (v178) {
v89 = 2;
}
bool v179 = py_str_eq(v1, ((py_str){(const uint8_t *)"text", 4}));
if (v179) {
py_nonnull(v19, "compiler/calls.pylos", 358);
v87 = ((*v19)).f_str_ty;
py_str v180 = pyf_cat5(v20, ((py_str){(const uint8_t *)"(py_str){(", 10}), (v72).f_code, ((py_str){(const uint8_t *)").data, (", 9}), (v72).f_code, ((py_str){(const uint8_t *)").len}", 6}));
v88 = v180;
}
else {
py_nonnull(v62, "compiler/calls.pylos", 361);
int32_t v181 = ((*v62)).f_kind;
bool v182 = (v181) != (9);
if (v182) {
py_nonnull(a0, "compiler/calls.pylos", 362);
pyt_8 * v183 = ((*a0)).f_src;
py_nonnull(a1, "compiler/calls.pylos", 362);
int64_t v184 = ((*a1)).f_at;
pyf_reject(v183, v184, ((py_str){(const uint8_t *)"view expects a pointer and a length", 35}));
}
py_nonnull(v62, "compiler/calls.pylos", 364);
pyt_24 * v185 = ((*v62)).f_inner;
pyt_24 * v186 = pyf_slice_type(v19, v185);
v87 = v186;
py_str v187 = v73;
py_str v188 = v73;
py_str v189 = pyf_cat5(v20, ((py_str){(const uint8_t *)"if (", 4}), v187, ((py_str){(const uint8_t *)" < 0 || (", 9}), v188, ((py_str){(const uint8_t *)" && !(", 6}));
py_str v190 = pyf_cat5(v20, v189, (v72).f_code, ((py_str){(const uint8_t *)"))) py_fail(", 12}), v22, ((py_str){(const uint8_t *)", \"invalid view\");", 18}));
pyf_line(a0, v190);
pyt_24 * v191 = v87;
py_nonnull(v191, "compiler/calls.pylos", 367);
py_str v192 = ((*v191)).f_c;
py_str v193 = pyf_cat3(v20, ((py_str){(const uint8_t *)"(", 1}), v192, ((py_str){(const uint8_t *)"){", 2}));
py_str v194 = v73;
py_str v195 = pyf_cat5(v20, v193, (v72).f_code, ((py_str){(const uint8_t *)", ", 2}), v194, ((py_str){(const uint8_t *)"}", 1}));
v88 = v195;
}
}
else {
py_nonnull(a0, "compiler/calls.pylos", 370);
pyt_8 * v196 = ((*a0)).f_src;
py_nonnull(a1, "compiler/calls.pylos", 370);
int64_t v197 = ((*a1)).f_at;
py_nonnull(v62, "compiler/calls.pylos", 370);
py_str v198 = ((*v62)).f_name;
py_str v199 = pyf_cat4(v20, ((py_str){(const uint8_t *)"cannot apply '", 14}), v1, ((py_str){(const uint8_t *)"' to ", 5}), v198);
pyf_reject(v196, v197, v199);
}
}
}
}
}
}
}
}
}
}
}
pyt_24 * v200 = v87;
py_str v201 = v88;
pyt_18 v202 = pyf_call_invoke(a0, v200, v201);
(v202).f_origin = v89;
pyt_18 v203 = v202;
return v203;
}

static py_str pyf_owner_name(pyt_24 * a0) {
py_nonnull(a0, "compiler/methods.pylos", 6);
pyt_28 * v1 = ((*a0)).f_generic;
bool v2 = (v1) != (((pyt_28 *)NULL));
if (v2) {
py_nonnull(a0, "compiler/methods.pylos", 7);
pyt_28 * v3 = ((*a0)).f_generic;
py_nonnull(v3, "compiler/methods.pylos", 7);
pyt_7 * v4 = ((*v3)).f_n;
py_nonnull(v4, "compiler/methods.pylos", 7);
py_str v5 = ((*v4)).f_name;
return v5;
}
py_nonnull(a0, "compiler/methods.pylos", 9);
py_str v6 = ((*a0)).f_name;
return v6;
}

static py_str pyf_named_type(pyt_22 * a0, pyt_7 * a1) {
py_nonnull(a1, "compiler/methods.pylos", 14);
int32_t v1 = ((*a1)).f_kind;
bool v2 = (v1) != (32);
bool v3 = v2;
if (!v3) {
py_nonnull(a1, "compiler/methods.pylos", 14);
py_str v4 = ((*a1)).f_name;
pyt_18 v5 = pyf_lookup(a0, v4);
bool v6 = ((v5).f_ty) != (((pyt_24 *)NULL));
v3 = v6;
}
if (v3) {
return ((py_str){NULL, 0});
}
py_nonnull(a0, "compiler/methods.pylos", 17);
pyt_29 * v7 = ((*a0)).f_p;
py_nonnull(v7, "compiler/methods.pylos", 17);
pyt_25 * v8 = ((*v7)).f_args;
py_nonnull(a1, "compiler/methods.pylos", 17);
py_str v9 = ((*a1)).f_name;
pyt_25 * v10 = pyf_type_argument(v8, v9);
bool v11 = (v10) != (((pyt_25 *)NULL));
if (v11) {
py_nonnull(v10, "compiler/methods.pylos", 19);
pyt_24 * v12 = ((*v10)).f_ty;
py_str v13 = pyf_owner_name(v12);
return v13;
}
py_nonnull(a0, "compiler/methods.pylos", 21);
pyt_29 * v14 = ((*a0)).f_p;
py_nonnull(a1, "compiler/methods.pylos", 21);
py_str v15 = ((*a1)).f_name;
pyt_24 * v16 = pyf_builtin_type(v14, v15);
bool v17 = (v16) != (((pyt_24 *)NULL));
if (v17) {
py_nonnull(v16, "compiler/methods.pylos", 23);
py_str v18 = ((*v16)).f_name;
return v18;
}
py_nonnull(a0, "compiler/methods.pylos", 25);
pyt_29 * v19 = ((*a0)).f_p;
py_nonnull(a1, "compiler/methods.pylos", 25);
py_str v20 = ((*a1)).f_name;
pyt_28 * v21 = pyf_global(v19, v20);
bool v22 = (v21) != (((pyt_28 *)NULL));
bool v23 = v22;
if (v23) {
py_nonnull(v21, "compiler/methods.pylos", 26);
pyt_7 * v24 = ((*v21)).f_n;
py_nonnull(v24, "compiler/methods.pylos", 26);
int32_t v25 = ((*v24)).f_kind;
bool v26 = (v25) == (1);
bool v27 = v26;
if (!v27) {
py_nonnull(v21, "compiler/methods.pylos", 26);
pyt_7 * v28 = ((*v21)).f_n;
py_nonnull(v28, "compiler/methods.pylos", 26);
int32_t v29 = ((*v28)).f_kind;
bool v30 = (v29) == (2);
v27 = v30;
}
v23 = v27;
}
if (v23) {
py_nonnull(a1, "compiler/methods.pylos", 27);
py_str v31 = ((*a1)).f_name;
return v31;
}
return ((py_str){NULL, 0});
}

static pyt_7 * pyf_wrap(pyt_22 * a0, py_str a1, pyt_7 * a2) {
py_nonnull(a0, "compiler/methods.pylos", 33);
pyt_8 * v1 = ((*a0)).f_src;
py_nonnull(a2, "compiler/methods.pylos", 33);
int64_t v2 = ((*a2)).f_at;
pyt_7 * v3 = pyf_node(v1, 33, v2);
py_nonnull(v3, "compiler/methods.pylos", 34);
((*v3)).f_name = a1;
py_nonnull(v3, "compiler/methods.pylos", 35);
((*v3)).f_a = a2;
py_nonnull(v3, "compiler/methods.pylos", 36);
py_nonnull(a2, "compiler/methods.pylos", 36);
((*v3)).f_next = ((*a2)).f_next;
return v3;
}

static pyt_7 * pyf_method_call(pyt_22 * a0, pyt_7 * a1) {
py_nonnull(a1, "compiler/methods.pylos", 43);
int64_t v1 = ((*a1)).f_call_body;
py_nonnull(a0, "compiler/methods.pylos", 43);
bool v2 = (v1) != (((*a0)).f_id);
if (v2) {
py_nonnull(a1, "compiler/methods.pylos", 44);
pyt_7 * v3 = pyf_find_method(a0, a1);
((*a1)).f_call = v3;
py_nonnull(a1, "compiler/methods.pylos", 45);
py_nonnull(a0, "compiler/methods.pylos", 45);
((*a1)).f_call_body = ((*a0)).f_id;
}
py_nonnull(a1, "compiler/methods.pylos", 47);
pyt_7 * v4 = ((*a1)).f_call;
return v4;
}

static pyt_7 * pyf_find_method(pyt_22 * a0, pyt_7 * a1) {
py_nonnull(a1, "compiler/methods.pylos", 51);
pyt_7 * v1 = ((*a1)).f_a;
py_nonnull(a0, "compiler/methods.pylos", 52);
pyt_8 * v2 = ((*a0)).f_src;
py_nonnull(a1, "compiler/methods.pylos", 52);
int64_t v3 = ((*a1)).f_at;
pyt_7 * v4 = pyf_node(v2, 35, v3);
py_str v5 = pyf_named_type(a0, v1);
bool v6 = !py_str_eq(v5, ((py_str){NULL, 0}));
if (v6) {
py_nonnull(v4, "compiler/methods.pylos", 55);
py_nonnull(a0, "compiler/methods.pylos", 55);
pyt_8 * v7 = ((*a0)).f_src;
py_nonnull(v7, "compiler/methods.pylos", 55);
pyt_10 * v8 = ((*v7)).f_mem;
py_nonnull(a1, "compiler/methods.pylos", 55);
py_str v9 = ((*a1)).f_name;
py_str v10 = pyf_cat3(v8, v5, ((py_str){(const uint8_t *)".", 1}), v9);
((*v4)).f_name = v10;
py_nonnull(v4, "compiler/methods.pylos", 56);
py_nonnull(v1, "compiler/methods.pylos", 56);
((*v4)).f_a = ((*v1)).f_next;
py_nonnull(a0, "compiler/methods.pylos", 57);
pyt_29 * v11 = ((*a0)).f_p;
py_nonnull(v4, "compiler/methods.pylos", 57);
py_str v12 = ((*v4)).f_name;
pyt_28 * v13 = pyf_global(v11, v12);
bool v14 = (v13) == (((pyt_28 *)NULL));
if (v14) {
return ((pyt_7 *)NULL);
}
return v4;
}
pyt_14 v15 = pyf_probe(a0, v1);
py_nonnull(v1, "compiler/methods.pylos", 63);
int32_t v16 = ((*v1)).f_kind;
bool v17 = (v16) == (27);
bool v18 = v17;
if (v18) {
py_nonnull(a0, "compiler/methods.pylos", 63);
pyt_8 * v19 = ((*a0)).f_src;
py_nonnull(v19, "compiler/methods.pylos", 63);
py_str v20 = ((*v19)).f_text;
py_nonnull(v1, "compiler/methods.pylos", 63);
int64_t v21 = py_index(((*v1)).f_at, (v20).len, "compiler/methods.pylos", 63);
uint8_t v22 = (v20).data[v21];
bool v23 = (v22) == (UINT64_C(39));
v18 = v23;
}
if (v18) {
py_nonnull(a0, "compiler/methods.pylos", 65);
pyt_29 * v24 = ((*a0)).f_p;
py_nonnull(v24, "compiler/methods.pylos", 65);
(v15).f_ty = ((*v24)).f_byte_ty;
}
pyt_24 * v25 = (v15).f_ty;
bool v26 = (v25) == (((pyt_24 *)NULL));
if (v26) {
return ((pyt_7 *)NULL);
}
pyt_24 * v27 = (v15).f_ty;
py_nonnull(v27, "compiler/methods.pylos", 70);
int32_t v28 = ((*v27)).f_kind;
bool v29 = (v28) == (9);
if (v29) {
pyt_24 * v30 = (v15).f_ty;
py_nonnull(v30, "compiler/methods.pylos", 72);
(v15).f_ty = ((*v30)).f_inner;
}
py_nonnull(v4, "compiler/methods.pylos", 74);
py_nonnull(a0, "compiler/methods.pylos", 74);
pyt_8 * v31 = ((*a0)).f_src;
py_nonnull(v31, "compiler/methods.pylos", 74);
pyt_10 * v32 = ((*v31)).f_mem;
pyt_24 * v33 = (v15).f_ty;
py_str v34 = pyf_owner_name(v33);
py_nonnull(a1, "compiler/methods.pylos", 74);
py_str v35 = ((*a1)).f_name;
py_str v36 = pyf_cat3(v32, v34, ((py_str){(const uint8_t *)".", 1}), v35);
((*v4)).f_name = v36;
py_nonnull(a0, "compiler/methods.pylos", 75);
pyt_29 * v37 = ((*a0)).f_p;
py_nonnull(v4, "compiler/methods.pylos", 75);
py_str v38 = ((*v4)).f_name;
pyt_28 * v39 = pyf_global(v37, v38);
bool v40 = (v39) == (((pyt_28 *)NULL));
if (v40) {
return ((pyt_7 *)NULL);
}
py_nonnull(v4, "compiler/methods.pylos", 79);
((*v4)).f_a = v1;
py_nonnull(v39, "compiler/methods.pylos", 80);
pyt_7 * v41 = ((*v39)).f_n;
py_nonnull(v41, "compiler/methods.pylos", 80);
pyt_7 * v42 = ((*v41)).f_a;
bool v43 = (v42) != (((pyt_7 *)NULL));
if (v43) {
py_nonnull(v42, "compiler/methods.pylos", 83);
pyt_7 * v44 = ((*v42)).f_a;
py_nonnull(v44, "compiler/methods.pylos", 83);
int32_t v45 = ((*v44)).f_kind;
bool v46 = (v45) == (9);
bool v47 = v46;
if (v47) {
bool v48 = ((bool)!(v29));
v47 = v48;
}
if (v47) {
py_nonnull(v4, "compiler/methods.pylos", 85);
pyt_7 * v49 = pyf_wrap(a0, ((py_str){(const uint8_t *)"&", 1}), v1);
((*v4)).f_a = v49;
}
else {
bool v50 = v29;
if (v50) {
bool v51 = ((bool)!(v46));
v50 = v51;
}
if (v50) {
py_nonnull(v4, "compiler/methods.pylos", 87);
pyt_7 * v52 = pyf_wrap(a0, ((py_str){(const uint8_t *)"*", 1}), v1);
((*v4)).f_a = v52;
}
}
}
return v4;
}

static py_str pyf_module_with(pyt_22 * a0, py_str a1) {
for (int64_t v1 = 0; v1 < 7; ++v1) {
py_str v2 = (pyc_standard_modules).data[v1];
py_str v3 = pyf_standard_source(v2);
bool v4 = pyf_declares(v3, a1);
bool v5 = v4;
if (v5) {
py_nonnull(a0, "compiler/methods.pylos", 96);
pyt_29 * v6 = ((*a0)).f_p;
bool v7 = pyf_imported(v6, v2);
bool v8 = ((bool)!(v7));
v5 = v8;
}
if (v5) {
return v2;
}
}
return ((py_str){NULL, 0});
}

static bool pyf_imported(pyt_29 * a0, py_str a1) {
py_nonnull(a0, "compiler/methods.pylos", 104);
pyt_8 * v1 = ((*a0)).f_files;
for (;;) {
pyt_8 * v2 = v1;
bool v3 = (v2) != (((pyt_8 *)NULL));
if (!(v3)) break;
pyt_8 * v4 = v1;
py_nonnull(v4, "compiler/methods.pylos", 106);
py_str v5 = ((*v4)).f_id;
int64_t v6 = (v5).len;
int64_t v7 = (a1).len;
int64_t v8 = (int64_t)(((uint64_t)(v7) + (uint64_t)(INT64_C(2))));
bool v9 = (v6) == (v8);
bool v10 = v9;
if (v10) {
pyt_8 * v11 = v1;
py_nonnull(v11, "compiler/methods.pylos", 106);
py_str v12 = ((*v11)).f_id;
pyt_8 * v13 = v1;
py_nonnull(v13, "compiler/methods.pylos", 106);
py_str v14 = ((*v13)).f_id;
int64_t v15 = (v14).len;
int64_t v16 = (int64_t)(((uint64_t)(v15) - (uint64_t)(INT64_C(1))));
py_bounds(INT64_C(1), v16, (v12).len, "compiler/methods.pylos", 106);
py_str v17 = (py_str){INT64_C(1) ? (v12).data + INT64_C(1) : (v12).data, v16 - INT64_C(1)};
bool v18 = py_str_eq(v17, a1);
v10 = v18;
}
if (v10) {
return true;
}
pyt_8 * v19 = v1;
py_nonnull(v19, "compiler/methods.pylos", 109);
v1 = ((*v19)).f_next;
}
return false;
}

static bool pyf_declares(py_str a0, py_str a1) {
int64_t v1 = (a1).len;
int64_t v2 = (a0).len;
int64_t v3 = (int64_t)(((uint64_t)(v2) - (uint64_t)(v1)));
for (int64_t v4 = INT64_C(0); v4 < v3; ++v4) {
int64_t v5 = py_index(v4, (a0).len, "compiler/methods.pylos", 117);
uint8_t v6 = (a0).data[v5];
int64_t v7 = py_index(INT64_C(0), (a1).len, "compiler/methods.pylos", 117);
uint8_t v8 = (a1).data[v7];
bool v9 = (v6) == (v8);
bool v10 = v9;
if (v10) {
int64_t v11 = (int64_t)(((uint64_t)(v4) + (uint64_t)(v1)));
py_bounds(v4, v11, (a0).len, "compiler/methods.pylos", 117);
py_str v12 = (py_str){v4 ? (a0).data + v4 : (a0).data, v11 - v4};
bool v13 = py_str_eq(v12, a1);
v10 = v13;
}
if (v10) {
int64_t v14 = (int64_t)(((uint64_t)(v4) + (uint64_t)(v1)));
int64_t v15 = py_index(v14, (a0).len, "compiler/methods.pylos", 118);
uint8_t v16 = (a0).data[v15];
bool v17 = (v16) == (UINT64_C(40));
bool v18 = v17;
if (!v18) {
bool v19 = (v16) == (UINT64_C(91));
v18 = v19;
}
bool v20 = v18;
if (!v20) {
bool v21 = (v16) == (UINT64_C(32));
v20 = v21;
}
if (v20) {
return true;
}
}
}
return false;
}

static void pyf_unknown_type(pyt_29 * a0, pyt_8 * a1, pyt_7 * a2, int64_t a3) {
py_nonnull(a0, "compiler/methods.pylos", 128);
pyt_10 * v1 = ((*a0)).f_mem;
py_nonnull(a2, "compiler/methods.pylos", 128);
py_str v2 = ((*a2)).f_name;
py_str v3 = pyf_cat3(v1, ((py_str){(const uint8_t *)"unknown type '", 14}), v2, ((py_str){(const uint8_t *)"'", 1}));
for (int64_t v4 = 0; v4 < 7; ++v4) {
py_str v5 = (pyc_standard_modules).data[v4];
py_str v6 = pyf_standard_source(v5);
py_nonnull(a0, "compiler/methods.pylos", 130);
pyt_10 * v7 = ((*a0)).f_mem;
py_nonnull(a2, "compiler/methods.pylos", 130);
py_str v8 = ((*a2)).f_name;
py_str v9 = pyf_cat(v7, ((py_str){(const uint8_t *)"struct ", 7}), v8);
bool v10 = pyf_declares(v6, v9);
bool v11 = v10;
if (v11) {
bool v12 = pyf_imported(a0, v5);
bool v13 = ((bool)!(v12));
v11 = v13;
}
if (v11) {
py_nonnull(a0, "compiler/methods.pylos", 131);
pyt_10 * v14 = ((*a0)).f_mem;
py_str v15 = pyf_cat4(v14, v3, ((py_str){(const uint8_t *)". Add import \"", 14}), v5, ((py_str){(const uint8_t *)"\"", 1}));
pyf_reject(a1, a3, v15);
}
}
pyf_reject(a1, a3, v3);
}

static void pyf_unknown_method(pyt_22 * a0, pyt_7 * a1) {
py_nonnull(a0, "compiler/methods.pylos", 138);
pyt_10 * v1 = ((*a0)).f_mem;
py_nonnull(a1, "compiler/methods.pylos", 139);
pyt_7 * v2 = ((*a1)).f_a;
py_str v3 = pyf_named_type(a0, v2);
py_str v4 = v3;
py_str v5 = v3;
bool v6 = py_str_eq(v5, ((py_str){NULL, 0}));
if (v6) {
py_nonnull(a1, "compiler/methods.pylos", 143);
pyt_7 * v7 = ((*a1)).f_a;
pyt_18 v8 = pyf_value(a0, v7, ((pyt_24 *)NULL));
pyt_24 * v9 = (v8).f_ty;
py_nonnull(v9, "compiler/methods.pylos", 144);
int32_t v10 = ((*v9)).f_kind;
bool v11 = (v10) == (9);
if (v11) {
pyt_24 * v12 = (v8).f_ty;
py_nonnull(v12, "compiler/methods.pylos", 145);
(v8).f_ty = ((*v12)).f_inner;
}
pyt_24 * v13 = (v8).f_ty;
py_str v14 = pyf_owner_name(v13);
v3 = v14;
pyt_24 * v15 = (v8).f_ty;
py_nonnull(v15, "compiler/methods.pylos", 148);
v4 = ((*v15)).f_name;
pyt_24 * v16 = (v8).f_ty;
py_nonnull(v16, "compiler/methods.pylos", 149);
int32_t v17 = ((*v16)).f_kind;
bool v18 = (v17) == (12);
if (v18) {
py_nonnull(a0, "compiler/methods.pylos", 150);
pyt_8 * v19 = ((*a0)).f_src;
py_nonnull(a1, "compiler/methods.pylos", 150);
int64_t v20 = ((*a1)).f_at;
py_str v21 = v4;
py_str v22 = pyf_cat(v1, v21, ((py_str){(const uint8_t *)" may be none. Unwrap it first, as in if let x = value { ... }", 61}));
pyf_reject(v19, v20, v22);
}
}
py_str v23 = v4;
py_nonnull(a1, "compiler/methods.pylos", 153);
py_str v24 = ((*a1)).f_name;
py_str v25 = pyf_cat4(v1, v23, ((py_str){(const uint8_t *)" has no method '", 16}), v24, ((py_str){(const uint8_t *)"'", 1}));
py_str v26 = v3;
py_str v27 = v3;
bool v28 = py_str_eq(v27, ((py_str){(const uint8_t *)"u8", 2}));
if (v28) {
v26 = ((py_str){(const uint8_t *)"byte", 4});
}
else {
py_str v29 = v3;
bool v30 = py_str_eq(v29, ((py_str){(const uint8_t *)"f64", 3}));
if (v30) {
v26 = ((py_str){(const uint8_t *)"float", 5});
}
}
py_str v31 = v26;
py_nonnull(a1, "compiler/methods.pylos", 161);
py_str v32 = ((*a1)).f_name;
py_str v33 = pyf_cat4(v1, ((py_str){(const uint8_t *)"fn ", 3}), v31, ((py_str){(const uint8_t *)".", 1}), v32);
py_str v34 = pyf_module_with(a0, v33);
bool v35 = !py_str_eq(v34, ((py_str){NULL, 0}));
if (v35) {
py_nonnull(a0, "compiler/methods.pylos", 163);
pyt_8 * v36 = ((*a0)).f_src;
py_nonnull(a1, "compiler/methods.pylos", 163);
int64_t v37 = ((*a1)).f_at;
py_str v38 = pyf_cat4(v1, v25, ((py_str){(const uint8_t *)". Add import \"", 14}), v34, ((py_str){(const uint8_t *)"\"", 1}));
pyf_reject(v36, v37, v38);
}
py_nonnull(a0, "compiler/methods.pylos", 165);
pyt_29 * v39 = ((*a0)).f_p;
py_nonnull(a1, "compiler/methods.pylos", 165);
py_str v40 = ((*a1)).f_name;
pyt_28 * v41 = pyf_global(v39, v40);
py_nonnull(a1, "compiler/methods.pylos", 166);
py_str v42 = ((*a1)).f_name;
bool v43 = pyf_intrinsic(v42);
bool v44 = v43;
if (!v44) {
bool v45 = (v41) != (((pyt_28 *)NULL));
bool v46 = v45;
if (v46) {
py_nonnull(v41, "compiler/methods.pylos", 166);
pyt_7 * v47 = ((*v41)).f_n;
py_nonnull(v47, "compiler/methods.pylos", 166);
int32_t v48 = ((*v47)).f_kind;
bool v49 = (v48) == (5);
v46 = v49;
}
v44 = v46;
}
if (v44) {
py_nonnull(a0, "compiler/methods.pylos", 167);
pyt_8 * v50 = ((*a0)).f_src;
py_nonnull(a1, "compiler/methods.pylos", 167);
int64_t v51 = ((*a1)).f_at;
py_nonnull(a1, "compiler/methods.pylos", 167);
py_str v52 = ((*a1)).f_name;
py_str v53 = pyf_cat4(v1, v25, ((py_str){(const uint8_t *)". Call the function as ", 23}), v52, ((py_str){(const uint8_t *)"(value)", 7}));
pyf_reject(v50, v51, v53);
}
py_nonnull(a1, "compiler/methods.pylos", 169);
py_str v54 = ((*a1)).f_name;
pyt_23 v55 = pyf_guess(v54);
py_nonnull(a0, "compiler/methods.pylos", 170);
pyt_29 * v56 = ((*a0)).f_p;
py_nonnull(v56, "compiler/methods.pylos", 170);
pyt_28 * v57 = ((*v56)).f_first;
for (;;) {
pyt_28 * v58 = v57;
bool v59 = (v58) != (((pyt_28 *)NULL));
if (!(v59)) break;
pyt_28 * v60 = v57;
py_nonnull(v60, "compiler/methods.pylos", 172);
pyt_7 * v61 = ((*v60)).f_n;
py_nonnull(v61, "compiler/methods.pylos", 172);
py_str v62 = ((*v61)).f_name;
int64_t v63 = pyf_method_dot(v62);
pyt_28 * v64 = v57;
py_nonnull(v64, "compiler/methods.pylos", 173);
pyt_7 * v65 = ((*v64)).f_n;
py_nonnull(v65, "compiler/methods.pylos", 173);
int32_t v66 = ((*v65)).f_kind;
bool v67 = (v66) == (5);
bool v68 = v67;
if (v68) {
bool v69 = (v63) >= (INT64_C(0));
v68 = v69;
}
bool v70 = v68;
if (v70) {
pyt_28 * v71 = v57;
py_nonnull(v71, "compiler/methods.pylos", 173);
pyt_7 * v72 = ((*v71)).f_n;
py_nonnull(v72, "compiler/methods.pylos", 173);
py_str v73 = ((*v72)).f_name;
py_bounds(0, v63, (v73).len, "compiler/methods.pylos", 173);
py_str v74 = (py_str){0 ? (v73).data + 0 : (v73).data, v63 - 0};
bool v75 = py_str_eq(v74, v3);
v70 = v75;
}
if (v70) {
pyt_28 * v76 = v57;
py_nonnull(v76, "compiler/methods.pylos", 174);
pyt_7 * v77 = ((*v76)).f_n;
py_nonnull(v77, "compiler/methods.pylos", 174);
py_str v78 = ((*v77)).f_name;
int64_t v79 = (int64_t)(((uint64_t)(v63) + (uint64_t)(INT64_C(1))));
py_bounds(v79, (v78).len, (v78).len, "compiler/methods.pylos", 174);
py_str v80 = (py_str){v79 ? (v78).data + v79 : (v78).data, (v78).len - v79};
pyf_consider((&(v55)), v80);
}
pyt_28 * v81 = v57;
py_nonnull(v81, "compiler/methods.pylos", 176);
v57 = ((*v81)).f_next;
}
py_nonnull(a0, "compiler/methods.pylos", 178);
pyt_8 * v82 = ((*a0)).f_src;
py_nonnull(a1, "compiler/methods.pylos", 178);
int64_t v83 = ((*a1)).f_at;
py_str v84 = pyf_did_you_mean(v1, (&(v55)));
py_str v85 = pyf_cat(v1, v25, v84);
pyf_reject(v82, v83, v85);
}

static int64_t pyf_expr_count(pyt_7 * a0) {
pyt_7 * v1 = a0;
int64_t v2 = INT64_C(0);
for (;;) {
pyt_7 * v3 = v1;
bool v4 = (v3) != (((pyt_7 *)NULL));
if (!(v4)) break;
int64_t v5 = v2;
int64_t v6 = (int64_t)(((uint64_t)(v5) + (uint64_t)(INT64_C(1))));
v2 = v6;
pyt_7 * v7 = v1;
py_nonnull(v7, "compiler/expr.pylos", 13);
v1 = ((*v7)).f_next;
}
int64_t v8 = v2;
return v8;
}

static bool pyf_is_none(pyt_22 * a0, pyt_7 * a1) {
py_nonnull(a1, "compiler/expr.pylos", 20);
int32_t v1 = ((*a1)).f_kind;
bool v2 = (v1) == (32);
bool v3 = v2;
if (v3) {
py_nonnull(a1, "compiler/expr.pylos", 20);
py_str v4 = ((*a1)).f_name;
bool v5 = py_str_eq(v4, ((py_str){(const uint8_t *)"none", 4}));
v3 = v5;
}
bool v6 = v3;
if (v6) {
py_nonnull(a1, "compiler/expr.pylos", 20);
py_str v7 = ((*a1)).f_name;
pyt_18 v8 = pyf_lookup(a0, v7);
bool v9 = ((v8).f_ty) == (((pyt_24 *)NULL));
v6 = v9;
}
return v6;
}

static pyt_18 pyf_optional_value(pyt_22 * a0, pyt_7 * a1, pyt_24 * a2) {
bool v1 = pyf_is_none(a0, a1);
if (v1) {
py_nonnull(a0, "compiler/expr.pylos", 25);
pyt_10 * v2 = ((*a0)).f_mem;
py_nonnull(a2, "compiler/expr.pylos", 25);
py_str v3 = ((*a2)).f_c;
py_str v4 = pyf_cat3(v2, ((py_str){(const uint8_t *)"((", 2}), v3, ((py_str){(const uint8_t *)"){0})", 5}));
pyt_18 v5 = pyf_plain(a2, v4);
return v5;
}
py_nonnull(a2, "compiler/expr.pylos", 27);
pyt_24 * v6 = ((*a2)).f_inner;
py_nonnull(a1, "compiler/expr.pylos", 28);
int32_t v7 = ((*a1)).f_kind;
bool v8 = (v7) == (45);
bool v9 = v8;
if (!v9) {
pyt_24 * v10 = pyf_known_type(a0, a1);
bool v11 = (v10) == (a2);
v9 = v11;
}
if (v9) {
v6 = a2;
}
pyt_24 * v12 = v6;
pyt_18 v13 = pyf_expr(a0, a1, v12);
py_nonnull(a2, "compiler/expr.pylos", 32);
bool v14 = ((v13).f_ty) != (((*a2)).f_inner);
if (v14) {
return v13;
}
py_nonnull(a0, "compiler/expr.pylos", 35);
pyt_10 * v15 = ((*a0)).f_mem;
py_nonnull(a2, "compiler/expr.pylos", 35);
py_str v16 = ((*a2)).f_c;
py_str v17 = pyf_cat5(v15, ((py_str){(const uint8_t *)"(", 1}), v16, ((py_str){(const uint8_t *)"){.f_value = ", 13}), (v13).f_code, ((py_str){(const uint8_t *)", .f_some = true}", 17}));
pyt_18 v18 = pyf_temp(a0, a2, v17);
(v18).f_origin = (v13).f_origin;
pyt_18 v19 = v18;
return v19;
}

static pyt_18 pyf_value(pyt_22 * a0, pyt_7 * a1, pyt_24 * a2) {
pyt_18 v1 = pyf_plain(((pyt_24 *)NULL), ((py_str){NULL, 0}));
bool v2 = (a2) != (((pyt_24 *)NULL));
bool v3 = v2;
if (v3) {
py_nonnull(a2, "compiler/expr.pylos", 42);
int32_t v4 = ((*a2)).f_kind;
bool v5 = (v4) == (12);
v3 = v5;
}
if (v3) {
pyt_18 v6 = pyf_optional_value(a0, a1, a2);
v1 = v6;
}
else {
pyt_18 v7 = pyf_expr(a0, a1, a2);
v1 = v7;
}
pyt_24 * v8 = (v1).f_ty;
py_nonnull(v8, "compiler/expr.pylos", 47);
int64_t v9 = ((*v8)).f_depth;
bool v10 = (v9) > (INT64_C(128));
if (v10) {
py_nonnull(a0, "compiler/expr.pylos", 48);
pyt_8 * v11 = ((*a0)).f_src;
py_nonnull(a1, "compiler/expr.pylos", 48);
int64_t v12 = ((*a1)).f_at;
pyf_reject(v11, v12, ((py_str){(const uint8_t *)"inferred type nesting exceeds 128 levels", 40}));
}
pyt_24 * v13 = (v1).f_ty;
py_nonnull(v13, "compiler/expr.pylos", 50);
int32_t v14 = ((*v13)).f_kind;
bool v15 = (v14) == (0);
if (v15) {
py_nonnull(a0, "compiler/expr.pylos", 51);
pyt_8 * v16 = ((*a0)).f_src;
py_nonnull(a1, "compiler/expr.pylos", 51);
int64_t v17 = ((*a1)).f_at;
pyf_reject(v16, v17, ((py_str){(const uint8_t *)"expected a value, found void", 28}));
}
bool v18 = (a2) != (((pyt_24 *)NULL));
bool v19 = v18;
if (v19) {
bool v20 = (a2) != ((v1).f_ty);
v19 = v20;
}
if (v19) {
py_nonnull(a0, "compiler/expr.pylos", 54);
pyt_29 * v21 = ((*a0)).f_p;
py_nonnull(v21, "compiler/expr.pylos", 54);
bool v22 = (a2) == (((*v21)).f_str_ty);
bool v23 = v22;
if (v23) {
py_nonnull(a1, "compiler/expr.pylos", 54);
int32_t v24 = ((*a1)).f_kind;
bool v25 = (v24) == (27);
v23 = v25;
}
bool v26 = v23;
if (v26) {
py_nonnull(a0, "compiler/expr.pylos", 54);
pyt_8 * v27 = ((*a0)).f_src;
py_nonnull(v27, "compiler/expr.pylos", 54);
py_str v28 = ((*v27)).f_text;
py_nonnull(a1, "compiler/expr.pylos", 54);
int64_t v29 = py_index(((*a1)).f_at, (v28).len, "compiler/expr.pylos", 54);
uint8_t v30 = (v28).data[v29];
bool v31 = (v30) == (UINT64_C(39));
v26 = v31;
}
if (v26) {
py_nonnull(a0, "compiler/expr.pylos", 55);
pyt_8 * v32 = ((*a0)).f_src;
py_nonnull(a1, "compiler/expr.pylos", 55);
int64_t v33 = ((*a1)).f_at;
pyf_reject(v32, v33, ((py_str){(const uint8_t *)"expected str, found a byte literal. Use double quotes for a string", 66}));
}
py_nonnull(a2, "compiler/expr.pylos", 57);
int32_t v34 = ((*a2)).f_kind;
bool v35 = (v34) == (10);
bool v36 = v35;
if (v36) {
bool v37 = pyf_array_literal(a1);
v36 = v37;
}
if (v36) {
py_nonnull(a0, "compiler/expr.pylos", 58);
pyt_8 * v38 = ((*a0)).f_src;
py_nonnull(a1, "compiler/expr.pylos", 58);
int64_t v39 = ((*a1)).f_at;
py_nonnull(a0, "compiler/expr.pylos", 58);
pyt_10 * v40 = ((*a0)).f_mem;
py_nonnull(a2, "compiler/expr.pylos", 58);
py_str v41 = ((*a2)).f_name;
py_str v42 = pyf_cat4(v40, ((py_str){(const uint8_t *)"expected ", 9}), v41, ((py_str){(const uint8_t *)", found an array. One converts by itself only for a parameter written []T.", 74}), ((py_str){(const uint8_t *)" Slice a var with [..], or use alloc if the slice is kept", 57}));
pyf_reject(v38, v39, v42);
}
py_nonnull(a0, "compiler/expr.pylos", 60);
pyt_8 * v43 = ((*a0)).f_src;
py_nonnull(a1, "compiler/expr.pylos", 60);
int64_t v44 = ((*a1)).f_at;
pyt_24 * v45 = (v1).f_ty;
pyf_mismatch(v43, v44, a2, v45);
}
pyt_18 v46 = v1;
return v46;
}

static bool pyf_expr_compare(py_str a0) {
bool v1 = py_str_eq(a0, ((py_str){(const uint8_t *)"==", 2}));
bool v2 = v1;
if (!v2) {
bool v3 = py_str_eq(a0, ((py_str){(const uint8_t *)"!=", 2}));
v2 = v3;
}
bool v4 = v2;
if (!v4) {
bool v5 = py_str_eq(a0, ((py_str){(const uint8_t *)"<", 1}));
v4 = v5;
}
bool v6 = v4;
if (!v6) {
bool v7 = py_str_eq(a0, ((py_str){(const uint8_t *)">", 1}));
v6 = v7;
}
bool v8 = v6;
if (!v8) {
bool v9 = py_str_eq(a0, ((py_str){(const uint8_t *)"<=", 2}));
v8 = v9;
}
bool v10 = v8;
if (!v10) {
bool v11 = py_str_eq(a0, ((py_str){(const uint8_t *)">=", 2}));
v10 = v11;
}
return v10;
}

static pyt_14 pyf_probe(pyt_22 * a0, pyt_7 * a1) {
bool v1 = (a1) == (((pyt_7 *)NULL));
if (v1) {
pyt_14 v2 = {0};
v2.f_ty = ((pyt_24 *)NULL);
v2.f_firm = false;
return v2;
}
py_nonnull(a1, "compiler/expr.pylos", 80);
int64_t v3 = ((*a1)).f_probe_body;
py_nonnull(a0, "compiler/expr.pylos", 80);
bool v4 = (v3) != (((*a0)).f_id);
if (v4) {
pyt_14 v5 = pyf_probe_node(a0, a1);
py_nonnull(a1, "compiler/expr.pylos", 82);
uint8_t * v6 = ((uint8_t *)((v5).f_ty));
((*a1)).f_probe = v6;
py_nonnull(a1, "compiler/expr.pylos", 83);
bool v7 = (v5).f_firm;
if (v7) {
bool v8 = ((v5).f_ty) != (((pyt_24 *)NULL));
v7 = v8;
}
((*a1)).f_probe_firm = v7;
py_nonnull(a1, "compiler/expr.pylos", 84);
py_nonnull(a0, "compiler/expr.pylos", 84);
((*a1)).f_probe_body = ((*a0)).f_id;
}
pyt_14 v9 = {0};
py_nonnull(a1, "compiler/expr.pylos", 86);
pyt_24 * v10 = ((pyt_24 *)(((*a1)).f_probe));
v9.f_ty = v10;
py_nonnull(a1, "compiler/expr.pylos", 86);
v9.f_firm = ((*a1)).f_probe_firm;
return v9;
}

static pyt_14 pyf_firm(pyt_24 * a0) {
pyt_14 v1 = {0};
v1.f_ty = a0;
v1.f_firm = true;
return v1;
}

static pyt_24 * pyf_known_type(pyt_22 * a0, pyt_7 * a1) {
pyt_14 v1 = pyf_probe(a0, a1);
if ((v1).f_firm) {
return (v1).f_ty;
}
return ((pyt_24 *)NULL);
}

static pyt_14 pyf_better(pyt_14 a0, pyt_14 a1) {
bool v1 = (a0).f_firm;
if (!v1) {
bool v2 = ((a0).f_ty) != (((pyt_24 *)NULL));
bool v3 = v2;
if (v3) {
bool v4 = ((bool)!((a1).f_firm));
v3 = v4;
}
v1 = v3;
}
if (v1) {
return a0;
}
return a1;
}

static pyt_14 pyf_probe_node(pyt_22 * a0, pyt_7 * a1) {
py_nonnull(a1, "compiler/expr.pylos", 107);
int32_t v1 = ((*a1)).f_kind;
py_nonnull(a1, "compiler/expr.pylos", 108);
py_str v2 = ((*a1)).f_name;
py_nonnull(a0, "compiler/expr.pylos", 109);
pyt_29 * v3 = ((*a0)).f_p;
pyt_14 v4 = {0};
v4.f_ty = ((pyt_24 *)NULL);
v4.f_firm = false;
bool v5 = (v1) == (32);
if (v5) {
pyt_18 v6 = pyf_lookup(a0, v2);
pyt_14 v7 = pyf_firm((v6).f_ty);
return v7;
}
bool v8 = (v1) == (29);
if (v8) {
py_nonnull(v3, "compiler/expr.pylos", 115);
pyt_24 * v9 = ((*v3)).f_str_ty;
pyt_14 v10 = pyf_firm(v9);
return v10;
}
bool v11 = (v1) == (30);
bool v12 = v11;
if (!v12) {
bool v13 = (v1) == (33);
bool v14 = v13;
if (v14) {
bool v15 = py_str_eq(v2, ((py_str){(const uint8_t *)"!", 1}));
v14 = v15;
}
v12 = v14;
}
bool v16 = v12;
if (!v16) {
bool v17 = (v1) == (34);
bool v18 = v17;
if (v18) {
bool v19 = pyf_expr_compare(v2);
bool v20 = v19;
if (!v20) {
bool v21 = py_str_eq(v2, ((py_str){(const uint8_t *)"&&", 2}));
v20 = v21;
}
bool v22 = v20;
if (!v22) {
bool v23 = py_str_eq(v2, ((py_str){(const uint8_t *)"||", 2}));
v22 = v23;
}
v18 = v22;
}
v16 = v18;
}
if (v16) {
py_nonnull(v3, "compiler/expr.pylos", 119);
pyt_24 * v24 = ((*v3)).f_bool_ty;
pyt_14 v25 = pyf_firm(v24);
return v25;
}
bool v26 = (v1) == (48);
if (v26) {
py_nonnull(v3, "compiler/expr.pylos", 122);
pyt_24 * v27 = ((*v3)).f_int_ty;
pyt_14 v28 = pyf_firm(v27);
return v28;
}
bool v29 = (v1) == (27);
if (v29) {
pyt_14 v30 = {0};
py_nonnull(v3, "compiler/expr.pylos", 125);
v30.f_ty = ((*v3)).f_int_ty;
v30.f_firm = false;
return v30;
}
bool v31 = (v1) == (28);
if (v31) {
pyt_14 v32 = {0};
py_nonnull(v3, "compiler/expr.pylos", 128);
v32.f_ty = ((*v3)).f_float_ty;
v32.f_firm = false;
return v32;
}
bool v33 = (v1) == (40);
if (v33) {
py_nonnull(a1, "compiler/expr.pylos", 131);
pyt_7 * v34 = ((*a1)).f_b;
pyt_24 * v35 = pyf_try_resolve(v3, v34);
pyt_14 v36 = pyf_firm(v35);
return v36;
}
bool v37 = (v1) == (47);
if (v37) {
py_nonnull(a1, "compiler/expr.pylos", 134);
pyt_7 * v38 = ((*a1)).f_a;
pyt_24 * v39 = pyf_try_resolve(v3, v38);
bool v40 = (v39) == (((pyt_24 *)NULL));
if (v40) {
return v4;
}
pyt_24 * v41 = pyf_slice_type(v3, v39);
pyt_14 v42 = pyf_firm(v41);
return v42;
}
bool v43 = (v1) == (49);
if (v43) {
py_nonnull(v3, "compiler/expr.pylos", 141);
pyt_24 * v44 = ((*v3)).f_thread_ty;
pyt_14 v45 = pyf_firm(v44);
return v45;
}
bool v46 = (v1) == (36);
if (v46) {
pyt_7 * v47 = pyf_method_call(a0, a1);
pyt_14 v48 = pyf_probe(a0, v47);
return v48;
}
bool v49 = (v1) == (35);
bool v50 = v49;
if (v50) {
bool v51 = pyf_intrinsic(v2);
v50 = v51;
}
if (v50) {
pyt_14 v52 = pyf_probe_intrinsic(a0, a1);
return v52;
}
bool v53 = (v1) == (35);
bool v54 = v53;
if (!v54) {
bool v55 = (v1) == (43);
v54 = v55;
}
if (v54) {
pyt_28 * v56 = pyf_global(v3, v2);
bool v57 = (v56) == (((pyt_28 *)NULL));
bool v58 = v57;
if (!v58) {
bool v59 = (v1) == (35);
bool v60 = v59;
if (v60) {
py_nonnull(v56, "compiler/expr.pylos", 151);
pyt_7 * v61 = ((*v56)).f_n;
py_nonnull(v61, "compiler/expr.pylos", 151);
int32_t v62 = ((*v61)).f_kind;
bool v63 = (v62) != (5);
v60 = v63;
}
v58 = v60;
}
bool v64 = v58;
if (!v64) {
bool v65 = (v1) == (43);
bool v66 = v65;
if (v66) {
py_nonnull(v56, "compiler/expr.pylos", 151);
pyt_7 * v67 = ((*v56)).f_n;
py_nonnull(v67, "compiler/expr.pylos", 151);
int32_t v68 = ((*v67)).f_kind;
bool v69 = (v68) != (1);
v66 = v69;
}
v64 = v66;
}
if (v64) {
return v4;
}
py_nonnull(v56, "compiler/expr.pylos", 154);
pyt_7 * v70 = ((*v56)).f_n;
py_nonnull(v70, "compiler/expr.pylos", 154);
pyt_7 * v71 = ((*v70)).f_d;
bool v72 = (v71) == (((pyt_7 *)NULL));
if (v72) {
py_nonnull(v56, "compiler/expr.pylos", 155);
pyt_24 * v73 = ((*v56)).f_ty;
pyt_14 v74 = pyf_firm(v73);
return v74;
}
pyt_15 v75 = pyf_infer(a0, a1, v56, ((pyt_24 *)NULL));
bool v76 = ((v75).f_args) == (((pyt_25 *)NULL));
if (v76) {
return v4;
}
bool v77 = (v1) == (43);
if (v77) {
pyt_14 v78 = {0};
pyt_28 * v79 = pyf_instantiate(v3, v56, (v75).f_args);
py_nonnull(v79, "compiler/expr.pylos", 162);
v78.f_ty = ((*v79)).f_ty;
v78.f_firm = (v75).f_firm;
return v78;
}
py_nonnull(v3, "compiler/expr.pylos", 165);
pyt_24 * v80 = ((*v3)).f_void_ty;
py_nonnull(v56, "compiler/expr.pylos", 166);
pyt_7 * v81 = ((*v56)).f_n;
py_nonnull(v81, "compiler/expr.pylos", 166);
pyt_7 * v82 = ((*v81)).f_b;
bool v83 = (v82) != (((pyt_7 *)NULL));
if (v83) {
py_nonnull(v3, "compiler/expr.pylos", 167);
pyt_25 * v84 = ((*v3)).f_args;
py_nonnull(v3, "compiler/expr.pylos", 168);
((*v3)).f_args = (v75).f_args;
py_nonnull(v56, "compiler/expr.pylos", 169);
pyt_7 * v85 = ((*v56)).f_n;
py_nonnull(v85, "compiler/expr.pylos", 169);
pyt_7 * v86 = ((*v85)).f_b;
py_nonnull(a1, "compiler/expr.pylos", 169);
int64_t v87 = ((*a1)).f_at;
pyt_24 * v88 = pyf_result_type(v3, ((pyt_8 *)NULL), v86, v87);
v80 = v88;
py_nonnull(v3, "compiler/expr.pylos", 170);
((*v3)).f_args = v84;
}
pyt_14 v89 = {0};
v89.f_ty = v80;
v89.f_firm = (v75).f_firm;
return v89;
}
bool v90 = (v1) == (34);
if (v90) {
py_nonnull(a1, "compiler/expr.pylos", 175);
pyt_7 * v91 = ((*a1)).f_a;
pyt_14 v92 = pyf_probe(a0, v91);
py_nonnull(a1, "compiler/expr.pylos", 175);
pyt_7 * v93 = ((*a1)).f_b;
pyt_14 v94 = pyf_probe(a0, v93);
pyt_14 v95 = pyf_better(v92, v94);
return v95;
}
bool v96 = (v1) == (50);
if (v96) {
py_nonnull(a1, "compiler/expr.pylos", 178);
pyt_7 * v97 = ((*a1)).f_a;
pyt_14 v98 = pyf_probe(a0, v97);
pyt_24 * v99 = (v98).f_ty;
bool v100 = (v99) != (((pyt_24 *)NULL));
bool v101 = v100;
if (v101) {
pyt_24 * v102 = (v98).f_ty;
py_nonnull(v102, "compiler/expr.pylos", 179);
int32_t v103 = ((*v102)).f_kind;
bool v104 = (v103) == (12);
v101 = v104;
}
if (v101) {
pyt_24 * v105 = (v98).f_ty;
py_nonnull(v105, "compiler/expr.pylos", 180);
(v98).f_ty = ((*v105)).f_inner;
pyt_14 v106 = v98;
return v106;
}
return v4;
}
bool v107 = (v1) == (45);
if (v107) {
pyt_14 v108 = v4;
py_nonnull(a1, "compiler/expr.pylos", 187);
pyt_7 * v109 = ((*a1)).f_b;
for (;;) {
pyt_7 * v110 = v109;
bool v111 = (v110) != (((pyt_7 *)NULL));
if (!(v111)) break;
pyt_14 v112 = v108;
pyt_7 * v113 = v109;
py_nonnull(v113, "compiler/expr.pylos", 189);
pyt_7 * v114 = ((*v113)).f_b;
pyt_14 v115 = pyf_probe(a0, v114);
pyt_14 v116 = pyf_better(v112, v115);
v108 = v116;
pyt_7 * v117 = v109;
py_nonnull(v117, "compiler/expr.pylos", 190);
v109 = ((*v117)).f_next;
}
pyt_14 v118 = v108;
return v118;
}
bool v119 = (v1) == (41);
bool v120 = v119;
if (!v120) {
bool v121 = (v1) == (42);
v120 = v121;
}
if (v120) {
py_nonnull(a1, "compiler/expr.pylos", 195);
pyt_7 * v122 = ((*a1)).f_a;
pyt_14 v123 = pyf_probe(a0, v122);
py_nonnull(a1, "compiler/expr.pylos", 196);
uint64_t v124 = ((*a1)).f_number;
bool v125 = (v1) == (41);
if (v125) {
py_nonnull(a1, "compiler/expr.pylos", 198);
pyt_7 * v126 = ((*a1)).f_a;
int64_t v127 = pyf_expr_count(v126);
uint64_t v128 = ((uint64_t)(v127));
v124 = v128;
py_nonnull(a1, "compiler/expr.pylos", 199);
pyt_7 * v129 = ((*a1)).f_a;
for (;;) {
pyt_7 * v130 = v129;
bool v131 = (v130) != (((pyt_7 *)NULL));
if (!(v131)) break;
pyt_14 v132 = v123;
pyt_7 * v133 = v129;
pyt_14 v134 = pyf_probe(a0, v133);
pyt_14 v135 = pyf_better(v132, v134);
v123 = v135;
pyt_7 * v136 = v129;
py_nonnull(v136, "compiler/expr.pylos", 202);
v129 = ((*v136)).f_next;
}
}
pyt_24 * v137 = (v123).f_ty;
bool v138 = (v137) == (((pyt_24 *)NULL));
bool v139 = v138;
if (!v139) {
pyt_24 * v140 = (v123).f_ty;
py_nonnull(v140, "compiler/expr.pylos", 205);
int32_t v141 = ((*v140)).f_kind;
bool v142 = (v141) == (0);
v139 = v142;
}
if (v139) {
return v4;
}
pyt_14 v143 = {0};
uint64_t v144 = v124;
pyt_24 * v145 = (v123).f_ty;
pyt_24 * v146 = pyf_array_type(v3, ((pyt_8 *)NULL), INT64_C(0), v144, v145);
v143.f_ty = v146;
v143.f_firm = (v123).f_firm;
return v143;
}
bool v147 = (v1) == (37);
bool v148 = v147;
if (v148) {
py_nonnull(a1, "compiler/expr.pylos", 210);
pyt_7 * v149 = ((*a1)).f_a;
py_nonnull(v149, "compiler/expr.pylos", 210);
int32_t v150 = ((*v149)).f_kind;
bool v151 = (v150) == (32);
v148 = v151;
}
bool v152 = v148;
if (v152) {
py_nonnull(a1, "compiler/expr.pylos", 210);
pyt_7 * v153 = ((*a1)).f_a;
py_nonnull(v153, "compiler/expr.pylos", 210);
py_str v154 = ((*v153)).f_name;
pyt_18 v155 = pyf_lookup(a0, v154);
bool v156 = ((v155).f_ty) == (((pyt_24 *)NULL));
v152 = v156;
}
if (v152) {
py_nonnull(a1, "compiler/expr.pylos", 211);
pyt_7 * v157 = ((*a1)).f_a;
py_nonnull(v157, "compiler/expr.pylos", 211);
py_str v158 = ((*v157)).f_name;
pyt_28 * v159 = pyf_global(v3, v158);
bool v160 = (v159) != (((pyt_28 *)NULL));
bool v161 = v160;
if (v161) {
py_nonnull(v159, "compiler/expr.pylos", 212);
pyt_7 * v162 = ((*v159)).f_n;
py_nonnull(v162, "compiler/expr.pylos", 212);
int32_t v163 = ((*v162)).f_kind;
bool v164 = (v163) == (2);
v161 = v164;
}
if (v161) {
py_nonnull(v159, "compiler/expr.pylos", 213);
pyt_24 * v165 = ((*v159)).f_ty;
pyt_14 v166 = pyf_firm(v165);
return v166;
}
}
bool v167 = (v1) != (33);
bool v168 = v167;
if (v168) {
bool v169 = (v1) != (37);
v168 = v169;
}
bool v170 = v168;
if (v170) {
bool v171 = (v1) != (38);
v170 = v171;
}
bool v172 = v170;
if (v172) {
bool v173 = (v1) != (39);
v172 = v173;
}
if (v172) {
return v4;
}
py_nonnull(a1, "compiler/expr.pylos", 219);
pyt_7 * v174 = ((*a1)).f_a;
pyt_14 v175 = pyf_probe(a0, v174);
pyt_24 * v176 = (v175).f_ty;
bool v177 = (v176) == (((pyt_24 *)NULL));
bool v178 = v177;
if (!v178) {
py_nonnull(v176, "compiler/expr.pylos", 221);
int32_t v179 = ((*v176)).f_kind;
bool v180 = (v179) == (0);
v178 = v180;
}
if (v178) {
return v4;
}
pyt_24 * v181 = ((pyt_24 *)NULL);
bool v182 = (v1) == (33);
if (v182) {
bool v183 = py_str_eq(v2, ((py_str){(const uint8_t *)"&", 1}));
if (v183) {
pyt_24 * v184 = pyf_pointer(v3, v176);
v181 = v184;
}
else {
bool v185 = py_str_eq(v2, ((py_str){(const uint8_t *)"*", 1}));
bool v186 = v185;
if (v186) {
py_nonnull(v176, "compiler/expr.pylos", 228);
int32_t v187 = ((*v176)).f_kind;
bool v188 = (v187) == (9);
v186 = v188;
}
if (v186) {
py_nonnull(v176, "compiler/expr.pylos", 229);
v181 = ((*v176)).f_inner;
}
else {
bool v189 = py_str_eq(v2, ((py_str){(const uint8_t *)"+", 1}));
bool v190 = v189;
if (!v190) {
bool v191 = py_str_eq(v2, ((py_str){(const uint8_t *)"-", 1}));
v190 = v191;
}
bool v192 = v190;
if (!v192) {
bool v193 = py_str_eq(v2, ((py_str){(const uint8_t *)"~", 1}));
v192 = v193;
}
if (v192) {
v181 = v176;
}
}
}
}
else {
bool v194 = (v1) == (39);
if (v194) {
py_nonnull(v176, "compiler/expr.pylos", 234);
int32_t v195 = ((*v176)).f_kind;
bool v196 = (v195) == (11);
if (v196) {
py_nonnull(v176, "compiler/expr.pylos", 235);
pyt_24 * v197 = ((*v176)).f_inner;
pyt_24 * v198 = pyf_slice_type(v3, v197);
v181 = v198;
}
else {
py_nonnull(v176, "compiler/expr.pylos", 236);
int32_t v199 = ((*v176)).f_kind;
bool v200 = (v199) == (10);
bool v201 = v200;
if (!v201) {
py_nonnull(v176, "compiler/expr.pylos", 236);
int32_t v202 = ((*v176)).f_kind;
bool v203 = (v202) == (2);
v201 = v203;
}
if (v201) {
v181 = v176;
}
}
}
else {
bool v204 = (v1) == (38);
if (v204) {
py_nonnull(v176, "compiler/expr.pylos", 240);
int32_t v205 = ((*v176)).f_kind;
bool v206 = (v205) == (11);
bool v207 = v206;
if (!v207) {
py_nonnull(v176, "compiler/expr.pylos", 240);
int32_t v208 = ((*v176)).f_kind;
bool v209 = (v208) == (10);
v207 = v209;
}
bool v210 = v207;
if (!v210) {
py_nonnull(v176, "compiler/expr.pylos", 240);
int32_t v211 = ((*v176)).f_kind;
bool v212 = (v211) == (9);
v210 = v212;
}
if (v210) {
py_nonnull(v176, "compiler/expr.pylos", 241);
v181 = ((*v176)).f_inner;
}
else {
py_nonnull(v176, "compiler/expr.pylos", 242);
int32_t v213 = ((*v176)).f_kind;
bool v214 = (v213) == (2);
if (v214) {
py_nonnull(v3, "compiler/expr.pylos", 243);
v181 = ((*v3)).f_byte_ty;
}
}
}
else {
pyt_24 * v215 = v176;
py_nonnull(v176, "compiler/expr.pylos", 247);
int32_t v216 = ((*v176)).f_kind;
bool v217 = (v216) == (9);
if (v217) {
py_nonnull(v176, "compiler/expr.pylos", 248);
v215 = ((*v176)).f_inner;
}
pyt_24 * v218 = v215;
py_nonnull(v218, "compiler/expr.pylos", 250);
int32_t v219 = ((*v218)).f_kind;
bool v220 = (v219) == (8);
if (v220) {
pyt_24 * v221 = v215;
pyt_26 * v222 = pyf_member(v221, v2);
bool v223 = (v222) != (((pyt_26 *)NULL));
if (v223) {
py_nonnull(v222, "compiler/expr.pylos", 253);
v181 = ((*v222)).f_ty;
}
}
}
}
}
pyt_14 v224 = {0};
v224.f_ty = v181;
v224.f_firm = (v175).f_firm;
return v224;
}

static pyt_14 pyf_probe_intrinsic(pyt_22 * a0, pyt_7 * a1) {
py_nonnull(a0, "compiler/expr.pylos", 261);
pyt_29 * v1 = ((*a0)).f_p;
py_nonnull(a1, "compiler/expr.pylos", 262);
py_str v2 = ((*a1)).f_name;
bool v3 = py_str_eq(v2, ((py_str){(const uint8_t *)"len", 3}));
bool v4 = v3;
if (!v4) {
bool v5 = py_str_eq(v2, ((py_str){(const uint8_t *)"argc", 4}));
v4 = v5;
}
bool v6 = v4;
if (!v6) {
bool v7 = py_str_eq(v2, ((py_str){(const uint8_t *)"parse_int", 9}));
v6 = v7;
}
if (v6) {
py_nonnull(v1, "compiler/expr.pylos", 264);
pyt_24 * v8 = ((*v1)).f_int_ty;
pyt_14 v9 = pyf_firm(v8);
return v9;
}
bool v10 = py_str_eq(v2, ((py_str){(const uint8_t *)"arg", 3}));
bool v11 = v10;
if (!v11) {
bool v12 = py_str_eq(v2, ((py_str){(const uint8_t *)"stdin", 5}));
v11 = v12;
}
bool v13 = v11;
if (!v13) {
bool v14 = py_str_eq(v2, ((py_str){(const uint8_t *)"read_file", 9}));
v13 = v14;
}
bool v15 = v13;
if (!v15) {
bool v16 = py_str_eq(v2, ((py_str){(const uint8_t *)"concat", 6}));
v15 = v16;
}
bool v17 = v15;
if (!v17) {
bool v18 = py_str_eq(v2, ((py_str){(const uint8_t *)"format_int", 10}));
v17 = v18;
}
bool v19 = v17;
if (!v19) {
bool v20 = py_str_eq(v2, ((py_str){(const uint8_t *)"format_float", 12}));
v19 = v20;
}
bool v21 = v19;
if (!v21) {
bool v22 = py_str_eq(v2, ((py_str){(const uint8_t *)"text", 4}));
v21 = v22;
}
if (v21) {
py_nonnull(v1, "compiler/expr.pylos", 267);
pyt_24 * v23 = ((*v1)).f_str_ty;
pyt_14 v24 = pyf_firm(v23);
return v24;
}
bool v25 = py_str_eq(v2, ((py_str){(const uint8_t *)"time", 4}));
if (v25) {
py_nonnull(v1, "compiler/expr.pylos", 270);
pyt_24 * v26 = ((*v1)).f_float_ty;
pyt_14 v27 = pyf_firm(v26);
return v27;
}
bool v28 = py_str_eq(v2, ((py_str){(const uint8_t *)"hash_of", 7}));
if (v28) {
py_nonnull(v1, "compiler/expr.pylos", 273);
pyt_24 * v29 = ((*v1)).f_uint_ty;
pyt_14 v30 = pyf_firm(v29);
return v30;
}
py_nonnull(a1, "compiler/expr.pylos", 275);
pyt_7 * v31 = ((*a1)).f_a;
pyt_14 v32 = pyf_probe(a0, v31);
bool v33 = ((v32).f_ty) != (((pyt_24 *)NULL));
bool v34 = v33;
if (v34) {
bool v35 = py_str_eq(v2, ((py_str){(const uint8_t *)"view", 4}));
v34 = v35;
}
bool v36 = v34;
if (v36) {
py_nonnull((v32).f_ty, "compiler/expr.pylos", 276);
int32_t v37 = ((*(v32).f_ty)).f_kind;
bool v38 = (v37) == (9);
v36 = v38;
}
if (v36) {
pyt_14 v39 = {0};
py_nonnull((v32).f_ty, "compiler/expr.pylos", 277);
pyt_24 * v40 = ((*(v32).f_ty)).f_inner;
pyt_24 * v41 = pyf_slice_type(v1, v40);
v39.f_ty = v41;
v39.f_firm = (v32).f_firm;
return v39;
}
bool v42 = ((v32).f_ty) != (((pyt_24 *)NULL));
bool v43 = v42;
if (v43) {
bool v44 = py_str_eq(v2, ((py_str){(const uint8_t *)"data", 4}));
v43 = v44;
}
bool v45 = v43;
if (v45) {
py_nonnull((v32).f_ty, "compiler/expr.pylos", 279);
int32_t v46 = ((*(v32).f_ty)).f_kind;
bool v47 = (v46) == (10);
v45 = v47;
}
if (v45) {
pyt_14 v48 = {0};
py_nonnull((v32).f_ty, "compiler/expr.pylos", 280);
pyt_24 * v49 = ((*(v32).f_ty)).f_inner;
pyt_24 * v50 = pyf_pointer(v1, v49);
v48.f_ty = v50;
v48.f_firm = (v32).f_firm;
return v48;
}
bool v51 = ((v32).f_ty) != (((pyt_24 *)NULL));
bool v52 = v51;
if (v52) {
bool v53 = py_str_eq(v2, ((py_str){(const uint8_t *)"data", 4}));
v52 = v53;
}
bool v54 = v52;
if (v54) {
py_nonnull((v32).f_ty, "compiler/expr.pylos", 282);
int32_t v55 = ((*(v32).f_ty)).f_kind;
bool v56 = (v55) == (2);
v54 = v56;
}
if (v54) {
py_nonnull(v1, "compiler/expr.pylos", 283);
pyt_24 * v57 = ((*v1)).f_byte_ty;
pyt_24 * v58 = pyf_pointer(v1, v57);
pyt_14 v59 = pyf_firm(v58);
return v59;
}
pyt_14 v60 = {0};
v60.f_ty = ((pyt_24 *)NULL);
v60.f_firm = false;
return v60;
}

static pyt_25 * pyf_unify(pyt_22 * a0, pyt_28 * a1, pyt_25 * a2, pyt_7 * a3, pyt_24 * a4) {
bool v1 = (a3) == (((pyt_7 *)NULL));
bool v2 = v1;
if (!v2) {
bool v3 = (a4) == (((pyt_24 *)NULL));
v2 = v3;
}
bool v4 = v2;
if (!v4) {
py_nonnull(a4, "compiler/expr.pylos", 291);
int32_t v5 = ((*a4)).f_kind;
bool v6 = (v5) == (0);
v4 = v6;
}
if (v4) {
return a2;
}
py_nonnull(a3, "compiler/expr.pylos", 294);
int32_t v7 = ((*a3)).f_kind;
bool v8 = (v7) == (8);
if (v8) {
py_nonnull(a3, "compiler/expr.pylos", 295);
pyt_7 * v9 = ((*a3)).f_a;
bool v10 = (v9) == (((pyt_7 *)NULL));
if (v10) {
py_nonnull(a1, "compiler/expr.pylos", 296);
pyt_7 * v11 = ((*a1)).f_n;
py_nonnull(v11, "compiler/expr.pylos", 296);
pyt_7 * v12 = ((*v11)).f_d;
for (;;) {
pyt_7 * v13 = v12;
bool v14 = (v13) != (((pyt_7 *)NULL));
bool v15 = v14;
if (v15) {
pyt_7 * v16 = v12;
py_nonnull(v16, "compiler/expr.pylos", 297);
py_str v17 = ((*v16)).f_name;
py_nonnull(a3, "compiler/expr.pylos", 297);
bool v18 = !py_str_eq(v17, ((*a3)).f_name);
v15 = v18;
}
if (!(v15)) break;
pyt_7 * v19 = v12;
py_nonnull(v19, "compiler/expr.pylos", 298);
v12 = ((*v19)).f_next;
}
pyt_7 * v20 = v12;
bool v21 = (v20) == (((pyt_7 *)NULL));
bool v22 = v21;
if (!v22) {
pyt_7 * v23 = v12;
py_nonnull(v23, "compiler/expr.pylos", 300);
py_str v24 = ((*v23)).f_name;
pyt_25 * v25 = pyf_type_argument(a2, v24);
bool v26 = (v25) != (((pyt_25 *)NULL));
v22 = v26;
}
if (v22) {
return a2;
}
py_nonnull(a0, "compiler/expr.pylos", 303);
pyt_29 * v27 = ((*a0)).f_p;
pyt_7 * v28 = v12;
py_nonnull(v28, "compiler/expr.pylos", 303);
py_str v29 = ((*v28)).f_name;
pyt_25 * v30 = pyf_append_argument(v27, a2, v29, a4);
return v30;
}
py_nonnull(a4, "compiler/expr.pylos", 305);
pyt_28 * v31 = ((*a4)).f_generic;
bool v32 = (v31) == (((pyt_28 *)NULL));
bool v33 = v32;
if (!v33) {
py_nonnull(a4, "compiler/expr.pylos", 305);
pyt_28 * v34 = ((*a4)).f_generic;
py_nonnull(v34, "compiler/expr.pylos", 305);
pyt_7 * v35 = ((*v34)).f_n;
py_nonnull(v35, "compiler/expr.pylos", 305);
py_str v36 = ((*v35)).f_name;
py_nonnull(a3, "compiler/expr.pylos", 305);
bool v37 = !py_str_eq(v36, ((*a3)).f_name);
v33 = v37;
}
if (v33) {
return a2;
}
pyt_25 * v38 = a2;
py_nonnull(a3, "compiler/expr.pylos", 309);
pyt_7 * v39 = ((*a3)).f_a;
py_nonnull(a4, "compiler/expr.pylos", 310);
pyt_25 * v40 = ((*a4)).f_args;
for (;;) {
pyt_7 * v41 = v39;
bool v42 = (v41) != (((pyt_7 *)NULL));
bool v43 = v42;
if (v43) {
pyt_25 * v44 = v40;
bool v45 = (v44) != (((pyt_25 *)NULL));
v43 = v45;
}
if (!(v43)) break;
pyt_25 * v46 = v38;
pyt_7 * v47 = v39;
pyt_25 * v48 = v40;
py_nonnull(v48, "compiler/expr.pylos", 312);
pyt_24 * v49 = ((*v48)).f_ty;
pyt_25 * v50 = pyf_unify(a0, a1, v46, v47, v49);
v38 = v50;
pyt_7 * v51 = v39;
py_nonnull(v51, "compiler/expr.pylos", 313);
v39 = ((*v51)).f_next;
pyt_25 * v52 = v40;
py_nonnull(v52, "compiler/expr.pylos", 314);
v40 = ((*v52)).f_next;
}
pyt_25 * v53 = v38;
return v53;
}
py_nonnull(a3, "compiler/expr.pylos", 318);
int32_t v54 = ((*a3)).f_kind;
bool v55 = (v54) == (12);
bool v56 = v55;
if (v56) {
py_nonnull(a4, "compiler/expr.pylos", 318);
int32_t v57 = ((*a4)).f_kind;
bool v58 = (v57) != (12);
v56 = v58;
}
if (v56) {
py_nonnull(a3, "compiler/expr.pylos", 319);
pyt_7 * v59 = ((*a3)).f_a;
pyt_25 * v60 = pyf_unify(a0, a1, a2, v59, a4);
return v60;
}
py_nonnull(a3, "compiler/expr.pylos", 321);
int32_t v61 = ((*a3)).f_kind;
bool v62 = (v61) == (9);
bool v63 = v62;
if (v63) {
py_nonnull(a4, "compiler/expr.pylos", 321);
int32_t v64 = ((*a4)).f_kind;
bool v65 = (v64) == (9);
v63 = v65;
}
bool v66 = v63;
if (!v66) {
py_nonnull(a3, "compiler/expr.pylos", 321);
int32_t v67 = ((*a3)).f_kind;
bool v68 = (v67) == (10);
bool v69 = v68;
if (v69) {
py_nonnull(a4, "compiler/expr.pylos", 321);
int32_t v70 = ((*a4)).f_kind;
bool v71 = (v70) == (10);
v69 = v71;
}
v66 = v69;
}
bool v72 = v66;
if (!v72) {
py_nonnull(a3, "compiler/expr.pylos", 322);
int32_t v73 = ((*a3)).f_kind;
bool v74 = (v73) == (12);
bool v75 = v74;
if (v75) {
py_nonnull(a4, "compiler/expr.pylos", 322);
int32_t v76 = ((*a4)).f_kind;
bool v77 = (v76) == (12);
v75 = v77;
}
v72 = v75;
}
bool v78 = v72;
if (!v78) {
py_nonnull(a3, "compiler/expr.pylos", 322);
int32_t v79 = ((*a3)).f_kind;
bool v80 = (v79) == (11);
bool v81 = v80;
if (v81) {
py_nonnull(a4, "compiler/expr.pylos", 322);
int32_t v82 = ((*a4)).f_kind;
bool v83 = (v82) == (11);
v81 = v83;
}
v78 = v81;
}
if (v78) {
py_nonnull(a3, "compiler/expr.pylos", 323);
pyt_7 * v84 = ((*a3)).f_a;
py_nonnull(a4, "compiler/expr.pylos", 323);
pyt_24 * v85 = ((*a4)).f_inner;
pyt_25 * v86 = pyf_unify(a0, a1, a2, v84, v85);
return v86;
}
return a2;
}

static pyt_15 pyf_infer(pyt_22 * a0, pyt_7 * a1, pyt_28 * a2, pyt_24 * a3) {
pyt_25 * v1 = ((pyt_25 *)NULL);
py_nonnull(a1, "compiler/expr.pylos", 338);
int32_t v2 = ((*a1)).f_kind;
bool v3 = (v2) == (43);
bool v4 = v3;
if (v4) {
bool v5 = (a3) != (((pyt_24 *)NULL));
v4 = v5;
}
bool v6 = v4;
if (v6) {
py_nonnull(a3, "compiler/expr.pylos", 338);
pyt_28 * v7 = ((*a3)).f_generic;
bool v8 = (v7) == (a2);
v6 = v8;
}
if (v6) {
pyt_15 v9 = {0};
py_nonnull(a3, "compiler/expr.pylos", 339);
v9.f_args = ((*a3)).f_args;
v9.f_firm = true;
return v9;
}
bool v10 = false;
for (int64_t v11 = INT64_C(0); v11 < INT64_C(2); ++v11) {
py_nonnull(a2, "compiler/expr.pylos", 343);
pyt_7 * v12 = ((*a2)).f_n;
py_nonnull(v12, "compiler/expr.pylos", 343);
pyt_7 * v13 = ((*v12)).f_a;
py_nonnull(a1, "compiler/expr.pylos", 344);
pyt_7 * v14 = ((*a1)).f_a;
for (;;) {
pyt_7 * v15 = v13;
bool v16 = (v15) != (((pyt_7 *)NULL));
bool v17 = v16;
if (v17) {
pyt_7 * v18 = v14;
bool v19 = (v18) != (((pyt_7 *)NULL));
v17 = v19;
}
if (!(v17)) break;
pyt_7 * v20 = v13;
pyt_7 * v21 = v14;
py_nonnull(a1, "compiler/expr.pylos", 348);
int32_t v22 = ((*a1)).f_kind;
bool v23 = (v22) == (43);
if (v23) {
pyt_7 * v24 = v14;
py_nonnull(v24, "compiler/expr.pylos", 349);
v21 = ((*v24)).f_a;
py_nonnull(a2, "compiler/expr.pylos", 350);
pyt_7 * v25 = ((*a2)).f_n;
py_nonnull(v25, "compiler/expr.pylos", 350);
v20 = ((*v25)).f_a;
for (;;) {
pyt_7 * v26 = v20;
bool v27 = (v26) != (((pyt_7 *)NULL));
bool v28 = v27;
if (v28) {
pyt_7 * v29 = v20;
py_nonnull(v29, "compiler/expr.pylos", 351);
py_str v30 = ((*v29)).f_name;
pyt_7 * v31 = v14;
py_nonnull(v31, "compiler/expr.pylos", 351);
bool v32 = !py_str_eq(v30, ((*v31)).f_name);
v28 = v32;
}
if (!(v28)) break;
pyt_7 * v33 = v20;
py_nonnull(v33, "compiler/expr.pylos", 352);
v20 = ((*v33)).f_next;
}
}
pyt_7 * v34 = v21;
pyt_14 v35 = pyf_probe(a0, v34);
pyt_7 * v36 = v20;
bool v37 = (v36) != (((pyt_7 *)NULL));
bool v38 = v37;
if (v38) {
bool v39 = (v35).f_firm;
if (!v39) {
bool v40 = (v11) == (INT64_C(1));
v39 = v40;
}
v38 = v39;
}
if (v38) {
py_nonnull(a1, "compiler/expr.pylos", 357);
int32_t v41 = ((*a1)).f_kind;
bool v42 = (v41) != (43);
bool v43 = v42;
if (v43) {
pyt_7 * v44 = v20;
py_nonnull(v44, "compiler/expr.pylos", 357);
pyt_7 * v45 = ((*v44)).f_a;
py_nonnull(v45, "compiler/expr.pylos", 357);
int32_t v46 = ((*v45)).f_kind;
bool v47 = (v46) == (10);
v43 = v47;
}
bool v48 = v43;
if (v48) {
pyt_7 * v49 = v21;
bool v50 = pyf_array_literal(v49);
v48 = v50;
}
bool v51 = v48;
if (v51) {
bool v52 = ((v35).f_ty) != (((pyt_24 *)NULL));
v51 = v52;
}
if (v51) {
pyt_25 * v53 = v1;
pyt_7 * v54 = v20;
py_nonnull(v54, "compiler/expr.pylos", 358);
pyt_7 * v55 = ((*v54)).f_a;
py_nonnull(v55, "compiler/expr.pylos", 358);
pyt_7 * v56 = ((*v55)).f_a;
py_nonnull((v35).f_ty, "compiler/expr.pylos", 358);
pyt_24 * v57 = ((*(v35).f_ty)).f_inner;
pyt_25 * v58 = pyf_unify(a0, a2, v53, v56, v57);
v1 = v58;
}
else {
pyt_25 * v59 = v1;
pyt_7 * v60 = v20;
py_nonnull(v60, "compiler/expr.pylos", 360);
pyt_7 * v61 = ((*v60)).f_a;
pyt_25 * v62 = pyf_unify(a0, a2, v59, v61, (v35).f_ty);
v1 = v62;
}
}
pyt_7 * v63 = v13;
py_nonnull(v63, "compiler/expr.pylos", 363);
v13 = ((*v63)).f_next;
pyt_7 * v64 = v14;
py_nonnull(v64, "compiler/expr.pylos", 364);
v14 = ((*v64)).f_next;
}
bool v65 = (v11) == (INT64_C(0));
if (v65) {
py_nonnull(a2, "compiler/expr.pylos", 367);
pyt_7 * v66 = ((*a2)).f_n;
py_nonnull(v66, "compiler/expr.pylos", 367);
int32_t v67 = ((*v66)).f_kind;
bool v68 = (v67) == (5);
if (v68) {
pyt_25 * v69 = v1;
py_nonnull(a2, "compiler/expr.pylos", 368);
pyt_7 * v70 = ((*a2)).f_n;
py_nonnull(v70, "compiler/expr.pylos", 368);
pyt_7 * v71 = ((*v70)).f_b;
pyt_25 * v72 = pyf_unify(a0, a2, v69, v71, a3);
v1 = v72;
}
pyt_25 * v73 = v1;
pyt_25 * v74 = pyf_type_arguments(a0, a2, v73);
bool v75 = (v74) != (((pyt_25 *)NULL));
v10 = v75;
if (v10) {
break;
}
}
}
pyt_15 v76 = {0};
pyt_25 * v77 = v1;
pyt_25 * v78 = pyf_type_arguments(a0, a2, v77);
v76.f_args = v78;
v76.f_firm = v10;
return v76;
}

static pyt_25 * pyf_type_arguments(pyt_22 * a0, pyt_28 * a1, pyt_25 * a2) {
pyt_25 * v1 = ((pyt_25 *)NULL);
py_nonnull(a1, "compiler/expr.pylos", 382);
pyt_7 * v2 = ((*a1)).f_n;
py_nonnull(v2, "compiler/expr.pylos", 382);
pyt_7 * v3 = ((*v2)).f_d;
for (;;) {
pyt_7 * v4 = v3;
bool v5 = (v4) != (((pyt_7 *)NULL));
if (!(v5)) break;
pyt_7 * v6 = v3;
py_nonnull(v6, "compiler/expr.pylos", 384);
py_str v7 = ((*v6)).f_name;
pyt_25 * v8 = pyf_type_argument(a2, v7);
bool v9 = (v8) == (((pyt_25 *)NULL));
if (v9) {
return ((pyt_25 *)NULL);
}
py_nonnull(a0, "compiler/expr.pylos", 388);
pyt_29 * v10 = ((*a0)).f_p;
pyt_25 * v11 = v1;
pyt_7 * v12 = v3;
py_nonnull(v12, "compiler/expr.pylos", 388);
py_str v13 = ((*v12)).f_name;
py_nonnull(v8, "compiler/expr.pylos", 388);
pyt_24 * v14 = ((*v8)).f_ty;
pyt_25 * v15 = pyf_append_argument(v10, v11, v13, v14);
v1 = v15;
pyt_7 * v16 = v3;
py_nonnull(v16, "compiler/expr.pylos", 389);
v3 = ((*v16)).f_next;
}
pyt_25 * v17 = v1;
return v17;
}

static pyt_28 * pyf_instance(pyt_22 * a0, pyt_7 * a1, pyt_28 * a2, pyt_24 * a3) {
py_nonnull(a2, "compiler/expr.pylos", 395);
pyt_7 * v1 = ((*a2)).f_n;
py_nonnull(v1, "compiler/expr.pylos", 395);
pyt_7 * v2 = ((*v1)).f_d;
bool v3 = (v2) == (((pyt_7 *)NULL));
if (v3) {
return a2;
}
pyt_15 v4 = pyf_infer(a0, a1, a2, a3);
py_nonnull(a0, "compiler/expr.pylos", 399);
pyt_29 * v5 = ((*a0)).f_p;
bool v6 = ((v4).f_args) != (((pyt_25 *)NULL));
if (v6) {
py_nonnull(v5, "compiler/expr.pylos", 402);
bool v7 = ((*v5)).f_scripting;
if (!v7) {
py_nonnull(v5, "compiler/expr.pylos", 402);
pyt_28 * v8 = ((*v5)).f_current;
bool v9 = (v8) == (((pyt_28 *)NULL));
v7 = v9;
}
bool v10 = v7;
if (!v10) {
py_nonnull(v5, "compiler/expr.pylos", 402);
pyt_28 * v11 = ((*v5)).f_current;
py_nonnull(v11, "compiler/expr.pylos", 402);
pyt_25 * v12 = ((*v11)).f_args;
bool v13 = (v12) == (((pyt_25 *)NULL));
v10 = v13;
}
if (v10) {
py_nonnull(v5, "compiler/expr.pylos", 403);
py_nonnull(a0, "compiler/expr.pylos", 403);
((*v5)).f_site = ((*a0)).f_src;
py_nonnull(v5, "compiler/expr.pylos", 404);
py_nonnull(a1, "compiler/expr.pylos", 404);
((*v5)).f_site_at = ((*a1)).f_at;
}
else {
py_nonnull(v5, "compiler/expr.pylos", 406);
py_nonnull(v5, "compiler/expr.pylos", 406);
pyt_28 * v14 = ((*v5)).f_current;
py_nonnull(v14, "compiler/expr.pylos", 406);
((*v5)).f_site = ((*v14)).f_site;
py_nonnull(v5, "compiler/expr.pylos", 407);
py_nonnull(v5, "compiler/expr.pylos", 407);
pyt_28 * v15 = ((*v5)).f_current;
py_nonnull(v15, "compiler/expr.pylos", 407);
((*v5)).f_site_at = ((*v15)).f_site_at;
}
pyt_28 * v16 = pyf_instantiate(v5, a2, (v4).f_args);
return v16;
}
py_nonnull(a2, "compiler/expr.pylos", 412);
pyt_7 * v17 = ((*a2)).f_n;
py_nonnull(v17, "compiler/expr.pylos", 412);
pyt_7 * v18 = ((*v17)).f_a;
py_nonnull(a1, "compiler/expr.pylos", 413);
pyt_7 * v19 = ((*a1)).f_a;
for (;;) {
pyt_7 * v20 = v19;
bool v21 = (v20) != (((pyt_7 *)NULL));
if (!(v21)) break;
pyt_7 * v22 = v19;
py_nonnull(a1, "compiler/expr.pylos", 416);
int32_t v23 = ((*a1)).f_kind;
bool v24 = (v23) == (43);
if (v24) {
pyt_7 * v25 = v19;
py_nonnull(v25, "compiler/expr.pylos", 417);
v22 = ((*v25)).f_a;
}
pyt_7 * v26 = v22;
bool v27 = pyf_is_none(a0, v26);
bool v28 = ((bool)!(v27));
bool v29 = v28;
if (v29) {
pyt_7 * v30 = v22;
py_nonnull(v30, "compiler/expr.pylos", 419);
int32_t v31 = ((*v30)).f_kind;
bool v32 = (v31) != (31);
v29 = v32;
}
if (v29) {
pyt_7 * v33 = v22;
pyt_18 v34 = pyf_value(a0, v33, ((pyt_24 *)NULL));
py_nonnull(a1, "compiler/expr.pylos", 421);
int32_t v35 = ((*a1)).f_kind;
bool v36 = (v35) == (35);
bool v37 = v36;
if (v37) {
pyt_7 * v38 = v18;
bool v39 = (v38) != (((pyt_7 *)NULL));
v37 = v39;
}
bool v40 = v37;
if (v40) {
pyt_7 * v41 = v18;
py_nonnull(v41, "compiler/expr.pylos", 421);
pyt_7 * v42 = ((*v41)).f_a;
py_nonnull(v42, "compiler/expr.pylos", 421);
int32_t v43 = ((*v42)).f_kind;
bool v44 = (v43) == (10);
v40 = v44;
}
bool v45 = v40;
if (v45) {
py_nonnull((v34).f_ty, "compiler/expr.pylos", 421);
int32_t v46 = ((*(v34).f_ty)).f_kind;
bool v47 = (v46) == (11);
v45 = v47;
}
if (v45) {
py_nonnull(a0, "compiler/expr.pylos", 422);
pyt_8 * v48 = ((*a0)).f_src;
pyt_7 * v49 = v22;
py_nonnull(v49, "compiler/expr.pylos", 422);
int64_t v50 = ((*v49)).f_at;
py_nonnull(a0, "compiler/expr.pylos", 422);
pyt_10 * v51 = ((*a0)).f_mem;
py_nonnull((v34).f_ty, "compiler/expr.pylos", 422);
py_str v52 = ((*(v34).f_ty)).f_name;
py_str v53 = pyf_cat3(v51, ((py_str){(const uint8_t *)"expected a slice, found ", 24}), v52, ((py_str){(const uint8_t *)". Slice it with [..]", 20}));
pyf_reject(v48, v50, v53);
}
}
pyt_7 * v54 = v18;
bool v55 = (v54) != (((pyt_7 *)NULL));
if (v55) {
pyt_7 * v56 = v18;
py_nonnull(v56, "compiler/expr.pylos", 426);
v18 = ((*v56)).f_next;
}
pyt_7 * v57 = v19;
py_nonnull(v57, "compiler/expr.pylos", 428);
v19 = ((*v57)).f_next;
}
py_nonnull(a0, "compiler/expr.pylos", 430);
pyt_8 * v58 = ((*a0)).f_src;
py_nonnull(a1, "compiler/expr.pylos", 430);
int64_t v59 = ((*a1)).f_at;
py_nonnull(a0, "compiler/expr.pylos", 430);
pyt_10 * v60 = ((*a0)).f_mem;
py_nonnull(a1, "compiler/expr.pylos", 430);
py_str v61 = ((*a1)).f_name;
py_str v62 = pyf_cat3(v60, ((py_str){(const uint8_t *)"cannot infer the type parameters of '", 37}), v61, ((py_str){(const uint8_t *)"'. Write the type of the result, as in var xs List[int] = List.new()", 68}));
pyf_reject(v58, v59, v62);
return a2;
}

static pyt_18 pyf_expr_default(pyt_22 * a0, pyt_7 * a1, pyt_24 * a2) {
py_nonnull(a0, "compiler/expr.pylos", 436);
pyt_10 * v1 = ((*a0)).f_mem;
py_nonnull(a1, "compiler/expr.pylos", 437);
pyt_7 * v2 = ((*a1)).f_a;
pyt_18 v3 = pyf_optional(a0, v2, a2);
pyt_18 v4 = pyf_unwrapped(a0, v3);
py_str v5 = pyf_cat3(v1, ((py_str){(const uint8_t *)"if (!(", 6}), (v3).f_code, ((py_str){(const uint8_t *)").f_some) {", 11}));
pyf_line(a0, v5);
py_nonnull(a1, "compiler/expr.pylos", 440);
pyt_7 * v6 = ((*a1)).f_b;
py_nonnull((v3).f_ty, "compiler/expr.pylos", 440);
pyt_24 * v7 = ((*(v3).f_ty)).f_inner;
pyt_18 v8 = pyf_value(a0, v6, v7);
py_str v9 = (v4).f_code;
py_str v10 = pyf_cat4(v1, v9, ((py_str){(const uint8_t *)" = ", 3}), (v8).f_code, ((py_str){(const uint8_t *)";", 1}));
pyf_line(a0, v10);
pyf_line(a0, ((py_str){(const uint8_t *)"}", 1}));
bool v11 = ((v8).f_origin) != ((v4).f_origin);
if (v11) {
(v4).f_origin = 0;
bool v12 = ((v8).f_origin) == (2);
bool v13 = v12;
if (!v13) {
bool v14 = ((v3).f_origin) == (2);
v13 = v14;
}
if (v13) {
(v4).f_origin = 2;
}
}
pyt_18 v15 = v4;
return v15;
}

static pyt_18 pyf_optional(pyt_22 * a0, pyt_7 * a1, pyt_24 * a2) {
pyt_24 * v1 = ((pyt_24 *)NULL);
bool v2 = (a2) != (((pyt_24 *)NULL));
bool v3 = v2;
if (v3) {
py_nonnull(a2, "compiler/expr.pylos", 456);
int32_t v4 = ((*a2)).f_kind;
bool v5 = (v4) != (12);
v3 = v5;
}
bool v6 = v3;
if (v6) {
pyt_14 v7 = pyf_probe(a0, a1);
bool v8 = ((v7).f_ty) == (((pyt_24 *)NULL));
v6 = v8;
}
if (v6) {
py_nonnull(a0, "compiler/expr.pylos", 457);
pyt_29 * v9 = ((*a0)).f_p;
pyt_24 * v10 = pyf_option_type(v9, a2);
v1 = v10;
}
pyt_24 * v11 = v1;
pyt_18 v12 = pyf_value(a0, a1, v11);
pyt_18 v13 = pyf_freeze(a0, v12);
py_nonnull((v13).f_ty, "compiler/expr.pylos", 460);
int32_t v14 = ((*(v13).f_ty)).f_kind;
bool v15 = (v14) != (12);
if (v15) {
py_nonnull(a0, "compiler/expr.pylos", 461);
pyt_8 * v16 = ((*a0)).f_src;
py_nonnull(a1, "compiler/expr.pylos", 461);
int64_t v17 = ((*a1)).f_at;
py_nonnull(a0, "compiler/expr.pylos", 461);
pyt_10 * v18 = ((*a0)).f_mem;
py_nonnull((v13).f_ty, "compiler/expr.pylos", 461);
py_str v19 = ((*(v13).f_ty)).f_name;
py_str v20 = pyf_cat3(v18, ((py_str){(const uint8_t *)"expected an optional value, found ", 34}), v19, ((py_str){(const uint8_t *)". Only optionals need unwrapping", 32}));
pyf_reject(v16, v17, v20);
}
return v13;
}

static pyt_18 pyf_unwrapped(pyt_22 * a0, pyt_18 a1) {
py_nonnull((a1).f_ty, "compiler/expr.pylos", 467);
pyt_24 * v1 = ((*(a1).f_ty)).f_inner;
py_nonnull(a0, "compiler/expr.pylos", 467);
pyt_10 * v2 = ((*a0)).f_mem;
py_str v3 = pyf_cat3(v2, ((py_str){(const uint8_t *)"(", 1}), (a1).f_code, ((py_str){(const uint8_t *)").f_value", 9}));
pyt_18 v4 = pyf_temp(a0, v1, v3);
(v4).f_origin = (a1).f_origin;
pyt_18 v5 = v4;
return v5;
}

static pyt_18 pyf_expr(pyt_22 * a0, pyt_7 * a1, pyt_24 * a2) {
py_nonnull(a1, "compiler/expr.pylos", 473);
int32_t v1 = ((*a1)).f_kind;
py_nonnull(a0, "compiler/expr.pylos", 474);
pyt_10 * v2 = ((*a0)).f_mem;
py_nonnull(a0, "compiler/expr.pylos", 475);
pyt_29 * v3 = ((*a0)).f_p;
bool v4 = (v1) == (27);
if (v4) {
py_nonnull(a1, "compiler/expr.pylos", 477);
int64_t v5 = ((*a1)).f_at;
py_nonnull(a1, "compiler/expr.pylos", 477);
uint64_t v6 = ((*a1)).f_number;
pyt_18 v7 = pyf_expr_int(a0, v5, v6, false, a2);
return v7;
}
bool v8 = (v1) == (28);
if (v8) {
pyt_18 v9 = pyf_expr_float(a0, a1, a2);
return v9;
}
bool v10 = (v1) == (29);
if (v10) {
py_nonnull(v3, "compiler/expr.pylos", 483);
pyt_24 * v11 = ((*v3)).f_str_ty;
py_nonnull(a1, "compiler/expr.pylos", 483);
py_str v12 = ((*a1)).f_name;
py_str v13 = pyf_literal(v2, v12);
pyt_18 v14 = pyf_plain(v11, v13);
(v14).f_origin = 1;
pyt_18 v15 = v14;
return v15;
}
bool v16 = (v1) == (30);
if (v16) {
py_nonnull(a1, "compiler/expr.pylos", 488);
if (((*a1)).f_flag) {
py_nonnull(v3, "compiler/expr.pylos", 489);
pyt_24 * v17 = ((*v3)).f_bool_ty;
pyt_18 v18 = pyf_discriminant(v17, ((py_str){(const uint8_t *)"true", 4}));
return v18;
}
py_nonnull(v3, "compiler/expr.pylos", 491);
pyt_24 * v19 = ((*v3)).f_bool_ty;
pyt_18 v20 = pyf_discriminant(v19, ((py_str){(const uint8_t *)"false", 5}));
return v20;
}
bool v21 = (v1) == (31);
if (v21) {
bool v22 = (a2) == (((pyt_24 *)NULL));
bool v23 = v22;
if (!v23) {
py_nonnull(a2, "compiler/expr.pylos", 494);
int32_t v24 = ((*a2)).f_kind;
bool v25 = (v24) != (9);
v23 = v25;
}
if (v23) {
py_nonnull(a0, "compiler/expr.pylos", 495);
pyt_8 * v26 = ((*a0)).f_src;
py_nonnull(a1, "compiler/expr.pylos", 495);
int64_t v27 = ((*a1)).f_at;
pyf_reject(v26, v27, ((py_str){(const uint8_t *)"null needs a pointer type", 25}));
}
py_nonnull(a2, "compiler/expr.pylos", 497);
py_str v28 = ((*a2)).f_c;
py_str v29 = pyf_cat3(v2, ((py_str){(const uint8_t *)"((", 2}), v28, ((py_str){(const uint8_t *)")NULL)", 6}));
pyt_18 v30 = pyf_plain(a2, v29);
return v30;
}
bool v31 = (v1) == (32);
if (v31) {
py_nonnull(a1, "compiler/expr.pylos", 500);
py_str v32 = ((*a1)).f_name;
pyt_18 v33 = pyf_lookup(a0, v32);
bool v34 = ((v33).f_ty) == (((pyt_24 *)NULL));
if (v34) {
py_nonnull(a1, "compiler/expr.pylos", 502);
py_str v35 = ((*a1)).f_name;
bool v36 = py_str_eq(v35, ((py_str){(const uint8_t *)"none", 4}));
if (v36) {
bool v37 = (a2) != (((pyt_24 *)NULL));
bool v38 = v37;
if (v38) {
py_nonnull(a2, "compiler/expr.pylos", 503);
int32_t v39 = ((*a2)).f_kind;
bool v40 = (v39) == (9);
v38 = v40;
}
if (v38) {
py_nonnull(a0, "compiler/expr.pylos", 504);
pyt_8 * v41 = ((*a0)).f_src;
py_nonnull(a1, "compiler/expr.pylos", 504);
int64_t v42 = ((*a1)).f_at;
py_nonnull(a2, "compiler/expr.pylos", 504);
py_str v43 = ((*a2)).f_name;
py_str v44 = pyf_cat3(v2, ((py_str){(const uint8_t *)"none is for optionals. Use null for a ", 38}), v43, ((py_str){(const uint8_t *)" that points to nothing", 23}));
pyf_reject(v41, v42, v44);
}
py_nonnull(a0, "compiler/expr.pylos", 506);
pyt_8 * v45 = ((*a0)).f_src;
py_nonnull(a1, "compiler/expr.pylos", 506);
int64_t v46 = ((*a1)).f_at;
pyf_reject(v45, v46, ((py_str){(const uint8_t *)"none needs an optional type, as in let x \077int = none", 52}));
}
for (int64_t v47 = 0; v47 < 7; ++v47) {
py_str v48 = (pyc_standard_modules).data[v47];
py_str v49 = pyf_standard_source(v48);
py_nonnull(a1, "compiler/expr.pylos", 509);
py_str v50 = ((*a1)).f_name;
py_str v51 = pyf_cat(v2, ((py_str){(const uint8_t *)"struct ", 7}), v50);
bool v52 = pyf_declares(v49, v51);
bool v53 = v52;
if (v53) {
bool v54 = pyf_imported(v3, v48);
bool v55 = ((bool)!(v54));
v53 = v55;
}
if (v53) {
py_nonnull(a0, "compiler/expr.pylos", 510);
pyt_8 * v56 = ((*a0)).f_src;
py_nonnull(a1, "compiler/expr.pylos", 510);
int64_t v57 = ((*a1)).f_at;
py_nonnull(a1, "compiler/expr.pylos", 510);
py_str v58 = ((*a1)).f_name;
py_str v59 = pyf_cat5(v2, ((py_str){(const uint8_t *)"unknown name '", 14}), v58, ((py_str){(const uint8_t *)"'. Add import \"", 15}), v48, ((py_str){(const uint8_t *)"\"", 1}));
pyf_reject(v56, v57, v59);
}
}
pyf_unknown_name(a0, a1);
}
return v33;
}
bool v60 = (v1) == (36);
if (v60) {
pyt_7 * v61 = pyf_method_call(a0, a1);
bool v62 = (v61) == (((pyt_7 *)NULL));
if (v62) {
pyf_unknown_method(a0, a1);
}
pyt_18 v63 = pyf_expr_call(a0, v61, a2);
return v63;
}
bool v64 = (v1) == (49);
bool v65 = v64;
if (v65) {
py_nonnull(a1, "compiler/expr.pylos", 524);
v65 = ((*a1)).f_flag;
}
if (v65) {
py_nonnull(a1, "compiler/expr.pylos", 525);
pyt_7 * v66 = ((*a1)).f_a;
pyt_7 * v67 = pyf_method_call(a0, v66);
bool v68 = (v67) == (((pyt_7 *)NULL));
if (v68) {
py_nonnull(a1, "compiler/expr.pylos", 527);
pyt_7 * v69 = ((*a1)).f_a;
pyf_unknown_method(a0, v69);
}
py_nonnull(v67, "compiler/expr.pylos", 529);
pyt_7 v70 = (*v67);
(v70).f_kind = 49;
pyt_18 v71 = pyf_expr_call(a0, (&(v70)), a2);
return v71;
}
bool v72 = (v1) == (35);
bool v73 = v72;
if (!v73) {
bool v74 = (v1) == (49);
v73 = v74;
}
if (v73) {
pyt_18 v75 = pyf_expr_call(a0, a1, a2);
return v75;
}
bool v76 = (v1) == (33);
if (v76) {
pyt_18 v77 = pyf_expr_unary(a0, a1, a2);
return v77;
}
bool v78 = (v1) == (34);
if (v78) {
pyt_18 v79 = pyf_expr_binary(a0, a1, a2);
return v79;
}
bool v80 = (v1) == (40);
if (v80) {
pyt_18 v81 = pyf_expr_cast(a0, a1);
return v81;
}
bool v82 = (v1) == (48);
bool v83 = v82;
if (!v83) {
bool v84 = (v1) == (47);
v83 = v84;
}
if (v83) {
py_nonnull(a0, "compiler/expr.pylos", 546);
pyt_8 * v85 = ((*a0)).f_src;
py_nonnull(a1, "compiler/expr.pylos", 546);
pyt_7 * v86 = ((*a1)).f_a;
py_nonnull(a1, "compiler/expr.pylos", 546);
int64_t v87 = ((*a1)).f_at;
pyt_24 * v88 = pyf_resolve_at(v3, v85, v86, v87);
bool v89 = (v1) == (48);
if (v89) {
py_nonnull(v3, "compiler/expr.pylos", 548);
pyt_24 * v90 = ((*v3)).f_int_ty;
py_nonnull(v88, "compiler/expr.pylos", 548);
py_str v91 = ((*v88)).f_c;
py_str v92 = pyf_cat3(v2, ((py_str){(const uint8_t *)"((int64_t)sizeof(", 17}), v91, ((py_str){(const uint8_t *)"))", 2}));
pyt_18 v93 = pyf_plain(v90, v92);
return v93;
}
py_nonnull(a1, "compiler/expr.pylos", 550);
pyt_7 * v94 = ((*a1)).f_b;
py_nonnull(v3, "compiler/expr.pylos", 550);
pyt_24 * v95 = ((*v3)).f_int_ty;
pyt_18 v96 = pyf_value(a0, v94, v95);
pyt_18 v97 = pyf_freeze(a0, v96);
pyt_24 * v98 = pyf_slice_type(v3, v88);
py_nonnull(v98, "compiler/expr.pylos", 552);
py_str v99 = ((*v98)).f_c;
py_nonnull(v88, "compiler/expr.pylos", 552);
py_str v100 = ((*v88)).f_c;
py_str v101 = pyf_cat5(v2, ((py_str){(const uint8_t *)"(", 1}), v99, ((py_str){(const uint8_t *)"){py_alloc(sizeof(", 18}), v100, ((py_str){(const uint8_t *)"), ", 3}));
py_nonnull(a1, "compiler/expr.pylos", 553);
int64_t v102 = ((*a1)).f_at;
py_str v103 = pyf_loc(a0, v102);
py_str v104 = pyf_cat3(v2, ((py_str){(const uint8_t *)", ", 2}), v103, ((py_str){(const uint8_t *)"), ", 3}));
py_str v105 = pyf_cat5(v2, v101, (v97).f_code, v104, (v97).f_code, ((py_str){(const uint8_t *)"}", 1}));
pyt_18 v106 = pyf_temp(a0, v98, v105);
return v106;
}
bool v107 = (v1) == (37);
if (v107) {
pyt_18 v108 = pyf_expr_field(a0, a1);
return v108;
}
bool v109 = (v1) == (38);
bool v110 = v109;
if (!v110) {
bool v111 = (v1) == (39);
v110 = v111;
}
if (v110) {
pyt_18 v112 = pyf_expr_sequence(a0, a1);
return v112;
}
bool v113 = (v1) == (41);
bool v114 = v113;
if (!v114) {
bool v115 = (v1) == (42);
v114 = v115;
}
if (v114) {
pyt_18 v116 = pyf_expr_array(a0, a1, a2);
return v116;
}
bool v117 = (v1) == (43);
if (v117) {
pyt_18 v118 = pyf_expr_record(a0, a1, a2);
return v118;
}
bool v119 = (v1) == (45);
if (v119) {
pyt_18 v120 = pyf_expr_match(a0, a1, a2);
return v120;
}
bool v121 = (v1) == (50);
if (v121) {
pyt_18 v122 = pyf_expr_default(a0, a1, a2);
return v122;
}
py_nonnull(a0, "compiler/expr.pylos", 573);
pyt_8 * v123 = ((*a0)).f_src;
py_nonnull(a1, "compiler/expr.pylos", 573);
int64_t v124 = ((*a1)).f_at;
pyf_reject(v123, v124, ((py_str){(const uint8_t *)"expected an expression", 22}));
py_nonnull(v3, "compiler/expr.pylos", 574);
pyt_24 * v125 = ((*v3)).f_void_ty;
pyt_18 v126 = pyf_plain(v125, ((py_str){NULL, 0}));
return v126;
}

static pyt_18 pyf_expr_int(pyt_22 * a0, int64_t a1, uint64_t a2, bool a3, pyt_24 * a4) {
pyt_24 * v1 = a4;
pyt_24 * v2 = v1;
bool v3 = pyf_integer(v2);
bool v4 = ((bool)!(v3));
if (v4) {
py_nonnull(a0, "compiler/expr.pylos", 580);
pyt_29 * v5 = ((*a0)).f_p;
py_nonnull(v5, "compiler/expr.pylos", 580);
v1 = ((*v5)).f_int_ty;
}
pyt_24 * v6 = v1;
py_nonnull(v6, "compiler/expr.pylos", 582);
int32_t v7 = ((*v6)).f_kind;
bool v8 = (v7) == (4);
uint64_t v9 = UINT64_C(18446744073709551615);
if (v8) {
v9 = UINT64_C(1);
uint64_t v10 = v9;
pyt_24 * v11 = v1;
py_nonnull(v11, "compiler/expr.pylos", 586);
int64_t v12 = ((*v11)).f_bits;
int64_t v13 = (int64_t)(((uint64_t)(v12) - (uint64_t)(INT64_C(1))));
uint64_t v14 = ((uint64_t)(v13));
uint64_t v15 = v14;
if ((uint64_t)v15 >= 64) py_fail("compiler/expr.pylos", 586, "shift count out of range");
uint64_t v16 = (uint64_t)(((uint64_t)(v10) << v15));
v9 = v16;
bool v17 = ((bool)!(a3));
if (v17) {
uint64_t v18 = v9;
uint64_t v19 = (uint64_t)(((uint64_t)(v18) - (uint64_t)(UINT64_C(1))));
v9 = v19;
}
}
else {
pyt_24 * v20 = v1;
py_nonnull(v20, "compiler/expr.pylos", 590);
int64_t v21 = ((*v20)).f_bits;
bool v22 = (v21) < (INT64_C(64));
if (v22) {
v9 = UINT64_C(1);
uint64_t v23 = v9;
pyt_24 * v24 = v1;
py_nonnull(v24, "compiler/expr.pylos", 592);
uint64_t v25 = ((uint64_t)(((*v24)).f_bits));
uint64_t v26 = v25;
if ((uint64_t)v26 >= 64) py_fail("compiler/expr.pylos", 592, "shift count out of range");
uint64_t v27 = (uint64_t)(((uint64_t)(v23) << v26));
v9 = v27;
uint64_t v28 = v9;
uint64_t v29 = (uint64_t)(((uint64_t)(v28) - (uint64_t)(UINT64_C(1))));
v9 = v29;
}
}
bool v30 = a3;
if (v30) {
bool v31 = ((bool)!(v8));
v30 = v31;
}
bool v32 = v30;
if (!v32) {
bool v33 = (a2) > (v9);
v32 = v33;
}
if (v32) {
py_nonnull(a0, "compiler/expr.pylos", 596);
pyt_8 * v34 = ((*a0)).f_src;
py_nonnull(a0, "compiler/expr.pylos", 596);
pyt_10 * v35 = ((*a0)).f_mem;
pyt_24 * v36 = v1;
py_nonnull(v36, "compiler/expr.pylos", 596);
py_str v37 = ((*v36)).f_name;
py_str v38 = pyf_cat(v35, ((py_str){(const uint8_t *)"integer literal out of range for ", 33}), v37);
pyf_reject(v34, a1, v38);
}
py_nonnull(a0, "compiler/expr.pylos", 598);
pyt_10 * v39 = ((*a0)).f_mem;
py_str v40 = pyf_decimal(v39, a2);
if (a3) {
bool v41 = (a2) == (UINT64_C(9223372036854775808));
if (v41) {
pyt_24 * v42 = v1;
pyt_18 v43 = pyf_plain(v42, ((py_str){(const uint8_t *)"INT64_MIN", 9}));
return v43;
}
pyt_24 * v44 = v1;
py_nonnull(a0, "compiler/expr.pylos", 603);
pyt_10 * v45 = ((*a0)).f_mem;
py_str v46 = pyf_cat3(v45, ((py_str){(const uint8_t *)"(-INT64_C(", 10}), v40, ((py_str){(const uint8_t *)"))", 2}));
pyt_18 v47 = pyf_plain(v44, v46);
return v47;
}
if (v8) {
pyt_24 * v48 = v1;
py_nonnull(a0, "compiler/expr.pylos", 606);
pyt_10 * v49 = ((*a0)).f_mem;
py_str v50 = pyf_cat3(v49, ((py_str){(const uint8_t *)"INT64_C(", 8}), v40, ((py_str){(const uint8_t *)")", 1}));
pyt_18 v51 = pyf_plain(v48, v50);
return v51;
}
pyt_24 * v52 = v1;
py_nonnull(a0, "compiler/expr.pylos", 608);
pyt_10 * v53 = ((*a0)).f_mem;
py_str v54 = pyf_cat3(v53, ((py_str){(const uint8_t *)"UINT64_C(", 9}), v40, ((py_str){(const uint8_t *)")", 1}));
pyt_18 v55 = pyf_plain(v52, v54);
return v55;
}

static pyt_18 pyf_expr_float(pyt_22 * a0, pyt_7 * a1, pyt_24 * a2) {
pyt_24 * v1 = a2;
pyt_24 * v2 = v1;
bool v3 = (v2) == (((pyt_24 *)NULL));
bool v4 = v3;
if (!v4) {
pyt_24 * v5 = v1;
py_nonnull(v5, "compiler/expr.pylos", 615);
int32_t v6 = ((*v5)).f_kind;
bool v7 = (v6) != (6);
v4 = v7;
}
if (v4) {
py_nonnull(a0, "compiler/expr.pylos", 616);
pyt_29 * v8 = ((*a0)).f_p;
py_nonnull(v8, "compiler/expr.pylos", 616);
v1 = ((*v8)).f_float_ty;
}
py_nonnull(a0, "compiler/expr.pylos", 618);
pyt_10 * v9 = ((*a0)).f_mem;
py_nonnull(a1, "compiler/expr.pylos", 618);
py_str v10 = ((*a1)).f_name;
uint8_t * v11 = pyf_cstr(v9, v10);
double v12 = pyf_strtod(v11, ((uint8_t * *)NULL));
pyt_24 * v13 = v1;
py_nonnull(v13, "compiler/expr.pylos", 619);
int64_t v14 = ((*v13)).f_bits;
bool v15 = (v14) == (INT64_C(32));
if (v15) {
py_nonnull(a0, "compiler/expr.pylos", 621);
pyt_10 * v16 = ((*a0)).f_mem;
py_nonnull(a1, "compiler/expr.pylos", 621);
py_str v17 = ((*a1)).f_name;
uint8_t * v18 = pyf_cstr(v16, v17);
float v19 = pyf_strtof(v18, ((uint8_t * *)NULL));
double v20 = ((double)(v19));
v12 = v20;
}
uint64_t v21 = UINT64_C(0);
uint8_t * v22 = ((uint8_t *)((&(v21))));
uint8_t * v23 = ((uint8_t *)((&(v12))));
uint8_t * v24 = pyf_memcpy(v22, v23, UINT64_C(8));
uint64_t v25 = v21;
uint64_t v26 = UINT64_C(52);
if ((uint64_t)v26 >= 64) py_fail("compiler/expr.pylos", 625, "shift count out of range");
uint64_t v27 = (uint64_t)(((uint64_t)(v25) >> v26));
int64_t v28 = ((int64_t)(v27));
bool v29 = (v28) >= (INT64_C(2047));
if (v29) {
py_nonnull(a0, "compiler/expr.pylos", 627);
pyt_8 * v30 = ((*a0)).f_src;
py_nonnull(a1, "compiler/expr.pylos", 627);
int64_t v31 = ((*a1)).f_at;
py_nonnull(a0, "compiler/expr.pylos", 627);
pyt_10 * v32 = ((*a0)).f_mem;
pyt_24 * v33 = v1;
py_nonnull(v33, "compiler/expr.pylos", 627);
py_str v34 = ((*v33)).f_name;
py_str v35 = pyf_cat(v32, ((py_str){(const uint8_t *)"literal out of range for ", 25}), v34);
pyf_reject(v30, v31, v35);
}
py_nonnull(a0, "compiler/expr.pylos", 629);
pyt_10 * v36 = ((*a0)).f_mem;
pyt_12 v37 = pyf_buffer(v36);
pyf_put((&(v37)), ((py_str){(const uint8_t *)"((", 2}));
pyt_24 * v38 = v1;
py_nonnull(v38, "compiler/expr.pylos", 631);
py_str v39 = ((*v38)).f_c;
pyf_put((&(v37)), v39);
int64_t v40 = (int64_t)(((uint64_t)(v28) - (uint64_t)(INT64_C(1023))));
bool v41 = (v28) == (INT64_C(0));
if (v41) {
pyf_put((&(v37)), ((py_str){(const uint8_t *)")0x0.", 5}));
v40 = (-INT64_C(1022));
}
else {
pyf_put((&(v37)), ((py_str){(const uint8_t *)")0x1.", 5}));
}
py_str v42 = ((py_str){(const uint8_t *)"0123456789abcdef", 16});
for (int64_t v43 = INT64_C(0); v43 < INT64_C(13); ++v43) {
uint64_t v44 = v21;
int64_t v45 = (int64_t)(((uint64_t)(v43) * (uint64_t)(INT64_C(4))));
int64_t v46 = (int64_t)(((uint64_t)(INT64_C(48)) - (uint64_t)(v45)));
uint64_t v47 = ((uint64_t)(v46));
uint64_t v48 = v47;
if ((uint64_t)v48 >= 64) py_fail("compiler/expr.pylos", 641, "shift count out of range");
uint64_t v49 = (uint64_t)(((uint64_t)(v44) >> v48));
uint64_t v50 = (uint64_t)(((uint64_t)(v49) & (uint64_t)(UINT64_C(15))));
int64_t v51 = ((int64_t)(v50));
int64_t v52 = py_index(v51, (v42).len, "compiler/expr.pylos", 642);
uint8_t v53 = (v42).data[v52];
pyf_push_byte((&(v37)), v53);
}
pyf_put((&(v37)), ((py_str){(const uint8_t *)"p", 1}));
py_nonnull(a0, "compiler/expr.pylos", 645);
pyt_10 * v54 = ((*a0)).f_mem;
int64_t v55 = v40;
py_str v56 = pyf_number(v54, v55);
pyf_put((&(v37)), v56);
pyf_put((&(v37)), ((py_str){(const uint8_t *)")", 1}));
pyt_24 * v57 = v1;
py_str v58 = pyf_content((&(v37)));
pyt_18 v59 = pyf_plain(v57, v58);
return v59;
}

static pyt_18 pyf_expr_deref(pyt_22 * a0, int64_t a1, pyt_18 a2) {
pyt_18 v1 = pyf_freeze(a0, a2);
py_nonnull(a0, "compiler/expr.pylos", 652);
pyt_10 * v2 = ((*a0)).f_mem;
py_str v3 = pyf_loc(a0, a1);
py_str v4 = pyf_cat5(v2, ((py_str){(const uint8_t *)"py_nonnull(", 11}), (v1).f_code, ((py_str){(const uint8_t *)", ", 2}), v3, ((py_str){(const uint8_t *)");", 2}));
pyf_line(a0, v4);
py_nonnull((a2).f_ty, "compiler/expr.pylos", 653);
pyt_24 * v5 = ((*(a2).f_ty)).f_inner;
py_nonnull(a0, "compiler/expr.pylos", 653);
pyt_10 * v6 = ((*a0)).f_mem;
py_str v7 = pyf_cat3(v6, ((py_str){(const uint8_t *)"(*", 2}), (v1).f_code, ((py_str){(const uint8_t *)")", 1}));
pyt_18 v8 = pyf_plain(v5, v7);
(v8).f_storage = 5;
bool v9 = ((a2).f_origin) == (2);
if (v9) {
(v8).f_storage = 4;
}
pyt_18 v10 = v8;
return v10;
}

static pyt_18 pyf_expr_unary(pyt_22 * a0, pyt_7 * a1, pyt_24 * a2) {
py_nonnull(a1, "compiler/expr.pylos", 662);
py_str v1 = ((*a1)).f_name;
bool v2 = py_str_eq(v1, ((py_str){(const uint8_t *)"-", 1}));
bool v3 = v2;
if (v3) {
py_nonnull(a1, "compiler/expr.pylos", 663);
pyt_7 * v4 = ((*a1)).f_a;
py_nonnull(v4, "compiler/expr.pylos", 663);
int32_t v5 = ((*v4)).f_kind;
bool v6 = (v5) == (27);
v3 = v6;
}
if (v3) {
py_nonnull(a1, "compiler/expr.pylos", 664);
int64_t v7 = ((*a1)).f_at;
py_nonnull(a1, "compiler/expr.pylos", 664);
pyt_7 * v8 = ((*a1)).f_a;
py_nonnull(v8, "compiler/expr.pylos", 664);
uint64_t v9 = ((*v8)).f_number;
pyt_18 v10 = pyf_expr_int(a0, v7, v9, true, a2);
return v10;
}
pyt_24 * v11 = ((pyt_24 *)NULL);
bool v12 = py_str_eq(v1, ((py_str){(const uint8_t *)"!", 1}));
if (v12) {
py_nonnull(a0, "compiler/expr.pylos", 668);
pyt_29 * v13 = ((*a0)).f_p;
py_nonnull(v13, "compiler/expr.pylos", 668);
v11 = ((*v13)).f_bool_ty;
}
bool v14 = py_str_eq(v1, ((py_str){(const uint8_t *)"-", 1}));
bool v15 = v14;
if (!v15) {
bool v16 = py_str_eq(v1, ((py_str){(const uint8_t *)"~", 1}));
v15 = v16;
}
bool v17 = v15;
if (!v17) {
bool v18 = py_str_eq(v1, ((py_str){(const uint8_t *)"+", 1}));
v17 = v18;
}
if (v17) {
v11 = a2;
}
py_nonnull(a1, "compiler/expr.pylos", 673);
pyt_7 * v19 = ((*a1)).f_a;
pyt_24 * v20 = v11;
pyt_18 v21 = pyf_value(a0, v19, v20);
pyt_24 * v22 = (v21).f_ty;
bool v23 = py_str_eq(v1, ((py_str){(const uint8_t *)"&", 1}));
if (v23) {
bool v24 = pyf_writable(v21);
bool v25 = ((bool)!(v24));
if (v25) {
py_nonnull(a1, "compiler/expr.pylos", 677);
int64_t v26 = ((*a1)).f_at;
py_nonnull(a1, "compiler/expr.pylos", 677);
pyt_7 * v27 = ((*a1)).f_a;
pyf_need_mutable(a0, v26, v27, ((py_str){(const uint8_t *)"taking an address", 17}));
}
py_nonnull(a0, "compiler/expr.pylos", 679);
pyt_29 * v28 = ((*a0)).f_p;
pyt_24 * v29 = pyf_pointer(v28, v22);
py_nonnull(a0, "compiler/expr.pylos", 679);
pyt_10 * v30 = ((*a0)).f_mem;
py_str v31 = pyf_cat3(v30, ((py_str){(const uint8_t *)"(&(", 3}), (v21).f_code, ((py_str){(const uint8_t *)"))", 2}));
pyt_18 v32 = pyf_plain(v29, v31);
bool v33 = ((v21).f_storage) == (4);
if (v33) {
(v32).f_origin = 2;
}
pyt_18 v34 = v32;
return v34;
}
bool v35 = py_str_eq(v1, ((py_str){(const uint8_t *)"*", 1}));
bool v36 = v35;
if (v36) {
py_nonnull(v22, "compiler/expr.pylos", 685);
int32_t v37 = ((*v22)).f_kind;
bool v38 = (v37) == (9);
v36 = v38;
}
if (v36) {
py_nonnull(a1, "compiler/expr.pylos", 686);
int64_t v39 = ((*a1)).f_at;
pyt_18 v40 = pyf_expr_deref(a0, v39, v21);
return v40;
}
bool v41 = py_str_eq(v1, ((py_str){(const uint8_t *)"-", 1}));
bool v42 = v41;
if (v42) {
bool v43 = pyf_integer(v22);
v42 = v43;
}
if (v42) {
py_nonnull(a1, "compiler/expr.pylos", 689);
int64_t v44 = ((*a1)).f_at;
pyt_18 v45 = pyf_plain(v22, ((py_str){(const uint8_t *)"0", 1}));
pyt_18 v46 = pyf_binary(a0, v44, ((py_str){(const uint8_t *)"-", 1}), v45, v21);
return v46;
}
bool v47 = py_str_eq(v1, ((py_str){(const uint8_t *)"+", 1}));
bool v48 = v47;
if (!v48) {
bool v49 = py_str_eq(v1, ((py_str){(const uint8_t *)"-", 1}));
v48 = v49;
}
bool v50 = v48;
if (v50) {
bool v51 = pyf_numeric(v22);
v50 = v51;
}
bool v52 = v50;
if (!v52) {
bool v53 = py_str_eq(v1, ((py_str){(const uint8_t *)"!", 1}));
v52 = v53;
}
bool v54 = v52;
if (!v54) {
bool v55 = py_str_eq(v1, ((py_str){(const uint8_t *)"~", 1}));
bool v56 = v55;
if (v56) {
bool v57 = pyf_integer(v22);
v56 = v57;
}
v54 = v56;
}
if (v54) {
py_nonnull(a0, "compiler/expr.pylos", 693);
pyt_10 * v58 = ((*a0)).f_mem;
py_nonnull(v22, "compiler/expr.pylos", 693);
py_str v59 = ((*v22)).f_c;
py_nonnull(a0, "compiler/expr.pylos", 693);
pyt_10 * v60 = ((*a0)).f_mem;
py_str v61 = pyf_cat3(v60, ((py_str){(const uint8_t *)")", 1}), v1, ((py_str){(const uint8_t *)"(", 1}));
py_str v62 = pyf_cat5(v58, ((py_str){(const uint8_t *)"((", 2}), v59, v61, (v21).f_code, ((py_str){(const uint8_t *)"))", 2}));
pyt_18 v63 = pyf_temp(a0, v22, v62);
return v63;
}
py_nonnull(a0, "compiler/expr.pylos", 695);
pyt_8 * v64 = ((*a0)).f_src;
py_nonnull(a1, "compiler/expr.pylos", 695);
int64_t v65 = ((*a1)).f_at;
py_nonnull(a0, "compiler/expr.pylos", 695);
pyt_10 * v66 = ((*a0)).f_mem;
py_nonnull(v22, "compiler/expr.pylos", 695);
py_str v67 = ((*v22)).f_name;
py_str v68 = pyf_cat4(v66, ((py_str){(const uint8_t *)"cannot apply '", 14}), v1, ((py_str){(const uint8_t *)"' to ", 5}), v67);
pyf_reject(v64, v65, v68);
return v21;
}

static pyt_18 pyf_expr_cast(pyt_22 * a0, pyt_7 * a1) {
py_nonnull(a0, "compiler/expr.pylos", 700);
pyt_10 * v1 = ((*a0)).f_mem;
py_nonnull(a0, "compiler/expr.pylos", 701);
pyt_29 * v2 = ((*a0)).f_p;
py_nonnull(a0, "compiler/expr.pylos", 701);
pyt_8 * v3 = ((*a0)).f_src;
py_nonnull(a1, "compiler/expr.pylos", 701);
pyt_7 * v4 = ((*a1)).f_b;
py_nonnull(a1, "compiler/expr.pylos", 701);
int64_t v5 = ((*a1)).f_at;
pyt_24 * v6 = pyf_resolve_at(v2, v3, v4, v5);
pyt_24 * v7 = ((pyt_24 *)NULL);
py_nonnull(a1, "compiler/expr.pylos", 703);
pyt_7 * v8 = ((*a1)).f_a;
py_nonnull(v8, "compiler/expr.pylos", 703);
int32_t v9 = ((*v8)).f_kind;
bool v10 = (v9) == (31);
if (v10) {
v7 = v6;
}
py_nonnull(a1, "compiler/expr.pylos", 706);
pyt_7 * v11 = ((*a1)).f_a;
py_nonnull(v11, "compiler/expr.pylos", 706);
int32_t v12 = ((*v11)).f_kind;
bool v13 = (v12) == (27);
bool v14 = v13;
if (v14) {
py_nonnull(a1, "compiler/expr.pylos", 706);
pyt_7 * v15 = ((*a1)).f_a;
py_nonnull(v15, "compiler/expr.pylos", 706);
uint64_t v16 = ((*v15)).f_number;
bool v17 = (v16) > (UINT64_C(9223372036854775807));
v14 = v17;
}
if (v14) {
py_nonnull(a0, "compiler/expr.pylos", 707);
pyt_29 * v18 = ((*a0)).f_p;
py_nonnull(v18, "compiler/expr.pylos", 707);
v7 = ((*v18)).f_uint_ty;
}
py_nonnull(a1, "compiler/expr.pylos", 709);
pyt_7 * v19 = ((*a1)).f_a;
pyt_24 * v20 = v7;
pyt_18 v21 = pyf_value(a0, v19, v20);
pyt_24 * v22 = (v21).f_ty;
bool v23 = (v22) == (v6);
if (v23) {
pyt_18 v24 = pyf_freeze(a0, v21);
return v24;
}
bool v25 = pyf_numeric(v22);
bool v26 = v25;
if (v26) {
bool v27 = pyf_numeric(v6);
v26 = v27;
}
bool v28 = v26;
if (!v28) {
py_nonnull(v22, "compiler/expr.pylos", 715);
int32_t v29 = ((*v22)).f_kind;
bool v30 = (v29) == (9);
bool v31 = v30;
if (v31) {
py_nonnull(v6, "compiler/expr.pylos", 715);
int32_t v32 = ((*v6)).f_kind;
bool v33 = (v32) == (9);
v31 = v33;
}
v28 = v31;
}
bool v34 = v28;
if (!v34) {
bool v35 = pyf_integer(v6);
bool v36 = v35;
if (v36) {
py_nonnull(v22, "compiler/expr.pylos", 716);
int32_t v37 = ((*v22)).f_kind;
bool v38 = (v37) == (1);
bool v39 = v38;
if (!v39) {
py_nonnull(v22, "compiler/expr.pylos", 716);
int32_t v40 = ((*v22)).f_kind;
bool v41 = (v40) == (9);
v39 = v41;
}
bool v42 = v39;
if (!v42) {
py_nonnull(v22, "compiler/expr.pylos", 716);
int32_t v43 = ((*v22)).f_kind;
bool v44 = (v43) == (7);
v42 = v44;
}
v36 = v42;
}
v34 = v36;
}
bool v45 = v34;
if (!v45) {
bool v46 = pyf_integer(v22);
bool v47 = v46;
if (v47) {
py_nonnull(v6, "compiler/expr.pylos", 717);
int32_t v48 = ((*v6)).f_kind;
bool v49 = (v48) == (1);
bool v50 = v49;
if (!v50) {
py_nonnull(v6, "compiler/expr.pylos", 717);
int32_t v51 = ((*v6)).f_kind;
bool v52 = (v51) == (9);
v50 = v52;
}
v47 = v50;
}
v45 = v47;
}
bool v53 = ((bool)!(v45));
if (v53) {
py_nonnull(a0, "compiler/expr.pylos", 718);
pyt_8 * v54 = ((*a0)).f_src;
py_nonnull(a1, "compiler/expr.pylos", 718);
int64_t v55 = ((*a1)).f_at;
py_nonnull(v22, "compiler/expr.pylos", 718);
py_str v56 = ((*v22)).f_name;
py_nonnull(v6, "compiler/expr.pylos", 718);
py_str v57 = ((*v6)).f_name;
py_str v58 = pyf_cat4(v1, ((py_str){(const uint8_t *)"cannot cast ", 12}), v56, ((py_str){(const uint8_t *)" to ", 4}), v57);
pyf_reject(v54, v55, v58);
}
py_nonnull(v22, "compiler/expr.pylos", 720);
int32_t v59 = ((*v22)).f_kind;
bool v60 = (v59) == (6);
bool v61 = v60;
if (v61) {
bool v62 = pyf_integer(v6);
v61 = v62;
}
if (v61) {
py_nonnull(v6, "compiler/expr.pylos", 721);
int64_t v63 = ((*v6)).f_bits;
py_str v64 = ((py_str){(const uint8_t *)"0.0", 3});
py_nonnull(v6, "compiler/expr.pylos", 723);
int32_t v65 = ((*v6)).f_kind;
bool v66 = (v65) == (4);
if (v66) {
int64_t v67 = v63;
int64_t v68 = (int64_t)(((uint64_t)(v67) - (uint64_t)(INT64_C(1))));
v63 = v68;
int64_t v69 = v63;
py_str v70 = pyf_number(v1, v69);
py_str v71 = pyf_cat(v1, ((py_str){(const uint8_t *)"-0x1p", 5}), v70);
v64 = v71;
}
py_str v72 = v64;
py_str v73 = pyf_cat5(v1, ((py_str){(const uint8_t *)"if (!(", 6}), (v21).f_code, ((py_str){(const uint8_t *)" >= ", 4}), v72, ((py_str){(const uint8_t *)" && ", 4}));
int64_t v74 = v63;
py_str v75 = pyf_number(v1, v74);
py_str v76 = pyf_cat5(v1, v73, (v21).f_code, ((py_str){(const uint8_t *)" < 0x1p", 7}), v75, ((py_str){(const uint8_t *)")) py_fail(", 11}));
py_nonnull(a1, "compiler/expr.pylos", 729);
int64_t v77 = ((*a1)).f_at;
py_str v78 = pyf_loc(a0, v77);
py_str v79 = pyf_cat3(v1, v76, v78, ((py_str){(const uint8_t *)", \"float outside integer range\");", 33}));
pyf_line(a0, v79);
}
py_str v80 = ((py_str){(const uint8_t *)")(", 2});
py_nonnull(v22, "compiler/expr.pylos", 732);
int32_t v81 = ((*v22)).f_kind;
bool v82 = (v81) == (9);
py_nonnull(v6, "compiler/expr.pylos", 732);
int32_t v83 = ((*v6)).f_kind;
bool v84 = (v83) == (9);
bool v85 = (v82) != (v84);
if (v85) {
v80 = ((py_str){(const uint8_t *)")(uintptr_t)(", 13});
}
py_nonnull(v6, "compiler/expr.pylos", 735);
py_str v86 = ((*v6)).f_c;
py_str v87 = v80;
py_str v88 = pyf_cat5(v1, ((py_str){(const uint8_t *)"((", 2}), v86, v87, (v21).f_code, ((py_str){(const uint8_t *)"))", 2}));
pyt_18 v89 = pyf_temp(a0, v6, v88);
py_nonnull(v6, "compiler/expr.pylos", 736);
int32_t v90 = ((*v6)).f_kind;
bool v91 = (v90) == (9);
if (v91) {
(v89).f_origin = (v21).f_origin;
}
pyt_18 v92 = v89;
return v92;
}

static pyt_18 pyf_expr_binary(pyt_22 * a0, pyt_7 * a1, pyt_24 * a2) {
py_nonnull(a1, "compiler/expr.pylos", 743);
py_str v1 = ((*a1)).f_name;
py_nonnull(a0, "compiler/expr.pylos", 744);
pyt_10 * v2 = ((*a0)).f_mem;
bool v3 = py_str_eq(v1, ((py_str){(const uint8_t *)"&&", 2}));
bool v4 = v3;
if (!v4) {
bool v5 = py_str_eq(v1, ((py_str){(const uint8_t *)"||", 2}));
v4 = v5;
}
if (v4) {
py_nonnull(a0, "compiler/expr.pylos", 746);
pyt_29 * v6 = ((*a0)).f_p;
py_nonnull(v6, "compiler/expr.pylos", 746);
pyt_24 * v7 = ((*v6)).f_bool_ty;
py_nonnull(a1, "compiler/expr.pylos", 747);
pyt_7 * v8 = ((*a1)).f_a;
pyt_18 v9 = pyf_value(a0, v8, v7);
pyt_18 v10 = pyf_temp(a0, v7, (v9).f_code);
py_str v11 = ((py_str){(const uint8_t *)"if (", 4});
bool v12 = py_str_eq(v1, ((py_str){(const uint8_t *)"||", 2}));
if (v12) {
v11 = ((py_str){(const uint8_t *)"if (!", 5});
}
py_str v13 = v11;
py_str v14 = pyf_cat3(v2, v13, (v10).f_code, ((py_str){(const uint8_t *)") {", 3}));
pyf_line(a0, v14);
py_nonnull(a1, "compiler/expr.pylos", 754);
pyt_7 * v15 = ((*a1)).f_b;
pyt_18 v16 = pyf_value(a0, v15, v7);
py_str v17 = pyf_cat4(v2, (v10).f_code, ((py_str){(const uint8_t *)" = ", 3}), (v16).f_code, ((py_str){(const uint8_t *)";", 1}));
pyf_line(a0, v17);
pyf_line(a0, ((py_str){(const uint8_t *)"}", 1}));
return v10;
}
bool v18 = py_str_eq(v1, ((py_str){(const uint8_t *)"==", 2}));
bool v19 = v18;
if (!v19) {
bool v20 = py_str_eq(v1, ((py_str){(const uint8_t *)"!=", 2}));
v19 = v20;
}
bool v21 = v19;
if (v21) {
py_nonnull(a1, "compiler/expr.pylos", 759);
pyt_7 * v22 = ((*a1)).f_a;
bool v23 = pyf_is_none(a0, v22);
bool v24 = v23;
if (!v24) {
py_nonnull(a1, "compiler/expr.pylos", 759);
pyt_7 * v25 = ((*a1)).f_b;
bool v26 = pyf_is_none(a0, v25);
v24 = v26;
}
v21 = v24;
}
if (v21) {
py_nonnull(a1, "compiler/expr.pylos", 760);
pyt_7 * v27 = ((*a1)).f_a;
pyt_7 * v28 = v27;
bool v29 = pyf_is_none(a0, v28);
if (v29) {
py_nonnull(a1, "compiler/expr.pylos", 762);
v27 = ((*a1)).f_b;
}
pyt_7 * v30 = v27;
bool v31 = pyf_is_none(a0, v30);
if (v31) {
py_nonnull(a0, "compiler/expr.pylos", 765);
pyt_8 * v32 = ((*a0)).f_src;
py_nonnull(a1, "compiler/expr.pylos", 765);
int64_t v33 = ((*a1)).f_at;
pyf_reject(v32, v33, ((py_str){(const uint8_t *)"none needs an optional type, as in let x \077int = none", 52}));
}
pyt_7 * v34 = v27;
pyt_18 v35 = pyf_value(a0, v34, ((pyt_24 *)NULL));
py_nonnull((v35).f_ty, "compiler/expr.pylos", 768);
int32_t v36 = ((*(v35).f_ty)).f_kind;
bool v37 = (v36) != (12);
if (v37) {
py_nonnull(a0, "compiler/expr.pylos", 769);
pyt_8 * v38 = ((*a0)).f_src;
pyt_7 * v39 = v27;
py_nonnull(v39, "compiler/expr.pylos", 769);
int64_t v40 = ((*v39)).f_at;
py_nonnull((v35).f_ty, "compiler/expr.pylos", 769);
py_str v41 = ((*(v35).f_ty)).f_name;
py_str v42 = pyf_cat(v2, ((py_str){(const uint8_t *)"only an optional can be none, found ", 36}), v41);
pyf_reject(v38, v40, v42);
}
py_str v43 = ((py_str){(const uint8_t *)"!", 1});
bool v44 = py_str_eq(v1, ((py_str){(const uint8_t *)"!=", 2}));
if (v44) {
v43 = ((py_str){NULL, 0});
}
py_nonnull(a0, "compiler/expr.pylos", 775);
pyt_29 * v45 = ((*a0)).f_p;
py_nonnull(v45, "compiler/expr.pylos", 775);
pyt_24 * v46 = ((*v45)).f_bool_ty;
py_str v47 = v43;
py_str v48 = pyf_cat4(v2, v47, ((py_str){(const uint8_t *)"(", 1}), (v35).f_code, ((py_str){(const uint8_t *)").f_some", 8}));
pyt_18 v49 = pyf_temp(a0, v46, v48);
return v49;
}
bool v50 = py_str_eq(v1, ((py_str){(const uint8_t *)"==", 2}));
bool v51 = v50;
if (!v51) {
bool v52 = py_str_eq(v1, ((py_str){(const uint8_t *)"!=", 2}));
v51 = v52;
}
if (v51) {
py_nonnull(a1, "compiler/expr.pylos", 778);
pyt_7 * v53 = ((*a1)).f_a;
pyt_14 v54 = pyf_probe(a0, v53);
py_nonnull(a1, "compiler/expr.pylos", 779);
pyt_7 * v55 = ((*a1)).f_b;
pyt_14 v56 = pyf_probe(a0, v55);
bool v57 = ((v54).f_ty) != (((pyt_24 *)NULL));
bool v58 = v57;
if (v58) {
py_nonnull((v54).f_ty, "compiler/expr.pylos", 780);
int32_t v59 = ((*(v54).f_ty)).f_kind;
bool v60 = (v59) == (12);
v58 = v60;
}
bool v61 = ((v56).f_ty) != (((pyt_24 *)NULL));
bool v62 = v61;
if (v62) {
py_nonnull((v56).f_ty, "compiler/expr.pylos", 781);
int32_t v63 = ((*(v56).f_ty)).f_kind;
bool v64 = (v63) == (12);
v62 = v64;
}
bool v65 = (v58) != (v62);
if (v65) {
pyt_18 v66 = pyf_compare_optional(a0, a1, v58, (v56).f_ty);
return v66;
}
}
pyt_24 * v67 = a2;
bool v68 = pyf_expr_compare(v1);
if (v68) {
v67 = ((pyt_24 *)NULL);
}
pyt_24 * v69 = v67;
pyt_16 v70 = pyf_operands(a0, a1, v69);
py_nonnull(a1, "compiler/expr.pylos", 790);
int64_t v71 = ((*a1)).f_at;
pyt_18 v72 = pyf_binary(a0, v71, v1, (v70).f_left, (v70).f_right);
return v72;
}

static pyt_16 pyf_operands(pyt_22 * a0, pyt_7 * a1, pyt_24 * a2) {
pyt_24 * v1 = a2;
pyt_24 * v2 = v1;
bool v3 = (v2) == (((pyt_24 *)NULL));
bool v4 = v3;
if (v4) {
py_nonnull(a1, "compiler/expr.pylos", 801);
pyt_7 * v5 = ((*a1)).f_a;
pyt_24 * v6 = pyf_known_type(a0, v5);
bool v7 = (v6) == (((pyt_24 *)NULL));
v4 = v7;
}
if (v4) {
py_nonnull(a1, "compiler/expr.pylos", 802);
pyt_7 * v8 = ((*a1)).f_b;
pyt_24 * v9 = pyf_known_type(a0, v8);
v1 = v9;
}
py_nonnull(a1, "compiler/expr.pylos", 804);
pyt_7 * v10 = ((*a1)).f_a;
pyt_24 * v11 = v1;
pyt_18 v12 = pyf_value(a0, v10, v11);
pyt_18 v13 = pyf_freeze(a0, v12);
pyt_16 v14 = {0};
v14.f_left = v13;
py_nonnull(a1, "compiler/expr.pylos", 805);
pyt_7 * v15 = ((*a1)).f_b;
pyt_18 v16 = pyf_value(a0, v15, (v13).f_ty);
v14.f_right = v16;
return v14;
}

static pyt_18 pyf_compare_optional(pyt_22 * a0, pyt_7 * a1, bool a2, pyt_24 * a3) {
py_nonnull(a0, "compiler/expr.pylos", 810);
pyt_10 * v1 = ((*a0)).f_mem;
pyt_18 v2 = pyf_plain(((pyt_24 *)NULL), ((py_str){NULL, 0}));
pyt_18 v3 = pyf_plain(((pyt_24 *)NULL), ((py_str){NULL, 0}));
if (a2) {
py_nonnull(a1, "compiler/expr.pylos", 814);
pyt_7 * v4 = ((*a1)).f_a;
pyt_18 v5 = pyf_value(a0, v4, ((pyt_24 *)NULL));
pyt_18 v6 = pyf_freeze(a0, v5);
v2 = v6;
py_nonnull(a1, "compiler/expr.pylos", 815);
pyt_7 * v7 = ((*a1)).f_b;
pyt_24 * v8 = (v2).f_ty;
py_nonnull(v8, "compiler/expr.pylos", 815);
pyt_24 * v9 = ((*v8)).f_inner;
pyt_18 v10 = pyf_value(a0, v7, v9);
pyt_18 v11 = pyf_freeze(a0, v10);
v3 = v11;
}
else {
py_nonnull(a1, "compiler/expr.pylos", 817);
pyt_7 * v12 = ((*a1)).f_a;
py_nonnull(a3, "compiler/expr.pylos", 817);
pyt_24 * v13 = ((*a3)).f_inner;
pyt_18 v14 = pyf_value(a0, v12, v13);
pyt_18 v15 = pyf_freeze(a0, v14);
v3 = v15;
py_nonnull(a1, "compiler/expr.pylos", 818);
pyt_7 * v16 = ((*a1)).f_b;
pyt_18 v17 = pyf_value(a0, v16, ((pyt_24 *)NULL));
pyt_18 v18 = pyf_freeze(a0, v17);
v2 = v18;
}
py_nonnull(a0, "compiler/expr.pylos", 820);
pyt_29 * v19 = ((*a0)).f_p;
py_nonnull(v19, "compiler/expr.pylos", 820);
pyt_24 * v20 = ((*v19)).f_bool_ty;
py_str v21 = (v2).f_code;
py_str v22 = pyf_cat3(v1, ((py_str){(const uint8_t *)"(", 1}), v21, ((py_str){(const uint8_t *)").f_some", 8}));
pyt_18 v23 = pyf_temp(a0, v20, v22);
py_str v24 = pyf_cat3(v1, ((py_str){(const uint8_t *)"if (", 4}), (v23).f_code, ((py_str){(const uint8_t *)") {", 3}));
pyf_line(a0, v24);
py_nonnull(a1, "compiler/expr.pylos", 822);
int64_t v25 = ((*a1)).f_at;
pyt_24 * v26 = (v3).f_ty;
py_str v27 = (v2).f_code;
py_str v28 = pyf_cat3(v1, ((py_str){(const uint8_t *)"(", 1}), v27, ((py_str){(const uint8_t *)").f_value", 9}));
pyt_18 v29 = pyf_plain(v26, v28);
pyt_18 v30 = v3;
pyt_18 v31 = pyf_binary(a0, v25, ((py_str){(const uint8_t *)"==", 2}), v29, v30);
py_str v32 = pyf_cat4(v1, (v23).f_code, ((py_str){(const uint8_t *)" = ", 3}), (v31).f_code, ((py_str){(const uint8_t *)";", 1}));
pyf_line(a0, v32);
pyf_line(a0, ((py_str){(const uint8_t *)"}", 1}));
py_nonnull(a1, "compiler/expr.pylos", 825);
py_str v33 = ((*a1)).f_name;
bool v34 = py_str_eq(v33, ((py_str){(const uint8_t *)"!=", 2}));
if (v34) {
py_nonnull(a0, "compiler/expr.pylos", 826);
pyt_29 * v35 = ((*a0)).f_p;
py_nonnull(v35, "compiler/expr.pylos", 826);
pyt_24 * v36 = ((*v35)).f_bool_ty;
py_str v37 = pyf_cat(v1, ((py_str){(const uint8_t *)"!", 1}), (v23).f_code);
pyt_18 v38 = pyf_temp(a0, v36, v37);
return v38;
}
return v23;
}

static void pyf_expr_unsupported(pyt_22 * a0, int64_t a1, py_str a2, pyt_24 * a3) {
bool v1 = py_str_eq(a2, ((py_str){(const uint8_t *)"+", 1}));
bool v2 = v1;
if (v2) {
py_nonnull(a3, "compiler/expr.pylos", 832);
int32_t v3 = ((*a3)).f_kind;
bool v4 = (v3) == (2);
v2 = v4;
}
if (v2) {
py_nonnull(a0, "compiler/expr.pylos", 833);
pyt_8 * v5 = ((*a0)).f_src;
pyf_reject(v5, a1, ((py_str){(const uint8_t *)"operator '+' is not defined for str. Use concat(a, b), or pass several values to print", 86}));
}
py_nonnull(a0, "compiler/expr.pylos", 835);
pyt_10 * v6 = ((*a0)).f_mem;
py_nonnull(a3, "compiler/expr.pylos", 835);
py_str v7 = ((*a3)).f_name;
py_str v8 = pyf_cat4(v6, ((py_str){(const uint8_t *)"operator '", 10}), a2, ((py_str){(const uint8_t *)"' is not defined for ", 21}), v7);
py_nonnull(a3, "compiler/expr.pylos", 836);
int32_t v9 = ((*a3)).f_kind;
bool v10 = (v9) == (12);
if (v10) {
py_nonnull(a0, "compiler/expr.pylos", 837);
pyt_8 * v11 = ((*a0)).f_src;
py_nonnull(a0, "compiler/expr.pylos", 837);
pyt_10 * v12 = ((*a0)).f_mem;
py_str v13 = pyf_cat(v12, v8, ((py_str){(const uint8_t *)". Unwrap it with (value else default) or if let x = value { }", 61}));
pyf_reject(v11, a1, v13);
}
py_nonnull(a0, "compiler/expr.pylos", 839);
pyt_8 * v14 = ((*a0)).f_src;
pyf_reject(v14, a1, v8);
}

static pyt_18 pyf_binary(pyt_22 * a0, int64_t a1, py_str a2, pyt_18 a3, pyt_18 a4) {
py_nonnull(a0, "compiler/expr.pylos", 843);
pyt_10 * v1 = ((*a0)).f_mem;
pyt_24 * v2 = (a3).f_ty;
bool v3 = (v2) != ((a4).f_ty);
if (v3) {
py_nonnull(a0, "compiler/expr.pylos", 846);
pyt_8 * v4 = ((*a0)).f_src;
pyf_mismatch(v4, a1, v2, (a4).f_ty);
}
py_str v5 = (a3).f_code;
py_str v6 = (a4).f_code;
bool v7 = py_str_eq(a2, ((py_str){(const uint8_t *)"==", 2}));
bool v8 = v7;
if (!v8) {
bool v9 = py_str_eq(a2, ((py_str){(const uint8_t *)"!=", 2}));
v8 = v9;
}
bool v10 = v8;
if (v10) {
py_nonnull(v2, "compiler/expr.pylos", 851);
int32_t v11 = ((*v2)).f_kind;
bool v12 = (v11) == (2);
v10 = v12;
}
if (v10) {
py_str v13 = ((py_str){(const uint8_t *)"py_str_eq(", 10});
bool v14 = py_str_eq(a2, ((py_str){(const uint8_t *)"!=", 2}));
if (v14) {
v13 = ((py_str){(const uint8_t *)"!py_str_eq(", 11});
}
py_nonnull(a0, "compiler/expr.pylos", 856);
pyt_29 * v15 = ((*a0)).f_p;
py_nonnull(v15, "compiler/expr.pylos", 856);
pyt_24 * v16 = ((*v15)).f_bool_ty;
py_str v17 = v13;
py_str v18 = pyf_cat5(v1, v17, v5, ((py_str){(const uint8_t *)", ", 2}), v6, ((py_str){(const uint8_t *)")", 1}));
pyt_18 v19 = pyf_temp(a0, v16, v18);
return v19;
}
bool v20 = pyf_expr_compare(a2);
bool v21 = v20;
if (v21) {
py_nonnull(v2, "compiler/expr.pylos", 858);
int32_t v22 = ((*v2)).f_kind;
bool v23 = (v22) == (2);
v21 = v23;
}
if (v21) {
py_nonnull(a0, "compiler/expr.pylos", 859);
pyt_29 * v24 = ((*a0)).f_p;
py_nonnull(v24, "compiler/expr.pylos", 859);
pyt_24 * v25 = ((*v24)).f_bool_ty;
py_str v26 = pyf_cat3(v1, ((py_str){(const uint8_t *)"py_str_cmp(", 11}), v5, ((py_str){(const uint8_t *)", ", 2}));
py_str v27 = pyf_cat5(v1, v26, v6, ((py_str){(const uint8_t *)") ", 2}), a2, ((py_str){(const uint8_t *)" 0", 2}));
pyt_18 v28 = pyf_temp(a0, v25, v27);
return v28;
}
bool v29 = pyf_numeric(v2);
bool v30 = ((bool)!(v29));
bool v31 = v30;
if (v31) {
bool v32 = v8;
if (v32) {
py_nonnull(v2, "compiler/expr.pylos", 861);
int32_t v33 = ((*v2)).f_kind;
bool v34 = (v33) == (1);
bool v35 = v34;
if (!v35) {
py_nonnull(v2, "compiler/expr.pylos", 861);
int32_t v36 = ((*v2)).f_kind;
bool v37 = (v36) == (9);
v35 = v37;
}
bool v38 = v35;
if (!v38) {
py_nonnull(v2, "compiler/expr.pylos", 861);
int32_t v39 = ((*v2)).f_kind;
bool v40 = (v39) == (7);
v38 = v40;
}
v32 = v38;
}
bool v41 = ((bool)!(v32));
v31 = v41;
}
if (v31) {
pyf_expr_unsupported(a0, a1, a2, v2);
}
bool v42 = pyf_expr_compare(a2);
bool v43 = v42;
if (!v43) {
py_nonnull(v2, "compiler/expr.pylos", 864);
int32_t v44 = ((*v2)).f_kind;
bool v45 = (v44) == (6);
v43 = v45;
}
if (v43) {
py_nonnull(a0, "compiler/expr.pylos", 865);
pyt_29 * v46 = ((*a0)).f_p;
py_nonnull(v46, "compiler/expr.pylos", 865);
pyt_24 * v47 = ((*v46)).f_bool_ty;
bool v48 = pyf_expr_compare(a2);
bool v49 = ((bool)!(v48));
if (v49) {
bool v50 = !py_str_eq(a2, ((py_str){(const uint8_t *)"+", 1}));
bool v51 = v50;
if (v51) {
bool v52 = !py_str_eq(a2, ((py_str){(const uint8_t *)"-", 1}));
v51 = v52;
}
bool v53 = v51;
if (v53) {
bool v54 = !py_str_eq(a2, ((py_str){(const uint8_t *)"*", 1}));
v53 = v54;
}
bool v55 = v53;
if (v55) {
bool v56 = !py_str_eq(a2, ((py_str){(const uint8_t *)"/", 1}));
v55 = v56;
}
if (v55) {
pyf_expr_unsupported(a0, a1, a2, v2);
}
v47 = v2;
}
pyt_24 * v57 = v47;
py_str v58 = pyf_cat3(v1, ((py_str){(const uint8_t *)") ", 2}), a2, ((py_str){(const uint8_t *)" (", 2}));
py_str v59 = pyf_cat5(v1, ((py_str){(const uint8_t *)"(", 1}), v5, v58, v6, ((py_str){(const uint8_t *)")", 1}));
pyt_18 v60 = pyf_temp(a0, v57, v59);
return v60;
}
py_str v61 = ((py_str){NULL, 0});
bool v62 = py_str_eq(a2, ((py_str){(const uint8_t *)"+", 1}));
bool v63 = v62;
if (!v63) {
bool v64 = py_str_eq(a2, ((py_str){(const uint8_t *)"-", 1}));
v63 = v64;
}
bool v65 = v63;
if (!v65) {
bool v66 = py_str_eq(a2, ((py_str){(const uint8_t *)"*", 1}));
v65 = v66;
}
bool v67 = v65;
if (!v67) {
bool v68 = py_str_eq(a2, ((py_str){(const uint8_t *)"&", 1}));
v67 = v68;
}
bool v69 = v67;
if (!v69) {
bool v70 = py_str_eq(a2, ((py_str){(const uint8_t *)"|", 1}));
v69 = v70;
}
bool v71 = v69;
if (!v71) {
bool v72 = py_str_eq(a2, ((py_str){(const uint8_t *)"^", 1}));
v71 = v72;
}
if (v71) {
py_str v73 = pyf_cat3(v1, ((py_str){(const uint8_t *)") ", 2}), a2, ((py_str){(const uint8_t *)" (uint64_t)(", 12}));
py_str v74 = pyf_cat5(v1, ((py_str){(const uint8_t *)"((uint64_t)(", 12}), v5, v73, v6, ((py_str){(const uint8_t *)"))", 2}));
v61 = v74;
}
else {
bool v75 = py_str_eq(a2, ((py_str){(const uint8_t *)"/", 1}));
bool v76 = v75;
if (!v76) {
bool v77 = py_str_eq(a2, ((py_str){(const uint8_t *)"%", 1}));
v76 = v77;
}
if (v76) {
pyt_18 v78 = pyf_temp(a0, v2, v6);
py_str v79 = pyf_loc(a0, a1);
py_str v80 = pyf_cat5(v1, ((py_str){(const uint8_t *)"if (", 4}), (v78).f_code, ((py_str){(const uint8_t *)" == 0) py_fail(", 15}), v79, ((py_str){(const uint8_t *)", \"division by zero\");", 22}));
pyf_line(a0, v80);
py_nonnull(v2, "compiler/expr.pylos", 883);
int32_t v81 = ((*v2)).f_kind;
bool v82 = (v81) == (4);
if (v82) {
py_nonnull(v2, "compiler/expr.pylos", 884);
int64_t v83 = ((*v2)).f_bits;
py_str v84 = pyf_number(v1, v83);
py_str v85 = pyf_cat5(v1, ((py_str){(const uint8_t *)"if ((", 5}), v5, ((py_str){(const uint8_t *)") == INT", 8}), v84, ((py_str){(const uint8_t *)"_MIN && ", 8}));
py_str v86 = pyf_cat5(v1, v85, (v78).f_code, ((py_str){(const uint8_t *)" == -1) py_fail(", 16}), v79, ((py_str){(const uint8_t *)", \"integer division overflow\");", 31}));
pyf_line(a0, v86);
}
py_str v87 = pyf_cat(v1, ((py_str){(const uint8_t *)" ", 1}), (v78).f_code);
py_str v88 = pyf_cat5(v1, ((py_str){(const uint8_t *)"(", 1}), v5, ((py_str){(const uint8_t *)") ", 2}), a2, v87);
v61 = v88;
}
else {
bool v89 = py_str_eq(a2, ((py_str){(const uint8_t *)"<<", 2}));
bool v90 = v89;
if (!v90) {
bool v91 = py_str_eq(a2, ((py_str){(const uint8_t *)">>", 2}));
v90 = v91;
}
if (v90) {
pyt_18 v92 = pyf_temp(a0, v2, v6);
py_nonnull(v2, "compiler/expr.pylos", 890);
int64_t v93 = ((*v2)).f_bits;
py_str v94 = pyf_number(v1, v93);
py_str v95 = pyf_cat5(v1, ((py_str){(const uint8_t *)"if ((uint64_t)", 14}), (v92).f_code, ((py_str){(const uint8_t *)" >= ", 4}), v94, ((py_str){(const uint8_t *)") py_fail(", 10}));
py_str v96 = pyf_loc(a0, a1);
py_str v97 = pyf_cat3(v1, v95, v96, ((py_str){(const uint8_t *)", \"shift count out of range\");", 30}));
pyf_line(a0, v97);
py_str v98 = ((py_str){(const uint8_t *)"((uint64_t)(", 12});
bool v99 = py_str_eq(a2, ((py_str){(const uint8_t *)">>", 2}));
bool v100 = v99;
if (v100) {
py_nonnull(v2, "compiler/expr.pylos", 893);
int32_t v101 = ((*v2)).f_kind;
bool v102 = (v101) == (4);
v100 = v102;
}
if (v100) {
v98 = ((py_str){(const uint8_t *)"((int64_t)(", 11});
}
py_str v103 = v98;
py_str v104 = pyf_cat3(v1, ((py_str){(const uint8_t *)") ", 2}), a2, ((py_str){(const uint8_t *)" ", 1}));
py_str v105 = pyf_cat5(v1, v103, v5, v104, (v92).f_code, ((py_str){(const uint8_t *)")", 1}));
v61 = v105;
}
else {
pyf_expr_unsupported(a0, a1, a2, v2);
}
}
}
py_nonnull(v2, "compiler/expr.pylos", 900);
py_str v106 = ((*v2)).f_c;
py_str v107 = v61;
py_str v108 = pyf_cat5(v1, ((py_str){(const uint8_t *)"(", 1}), v106, ((py_str){(const uint8_t *)")(", 2}), v107, ((py_str){(const uint8_t *)")", 1}));
pyt_18 v109 = pyf_temp(a0, v2, v108);
return v109;
}

static py_str pyf_use_view(pyt_22 * a0, pyt_24 * a1) {
py_nonnull(a0, "compiler/expr.pylos", 905);
pyt_29 * v1 = ((*a0)).f_p;
py_nonnull(v1, "compiler/expr.pylos", 905);
pyt_28 * v2 = ((*v1)).f_first;
for (;;) {
py_nonnull(a1, "compiler/expr.pylos", 906);
int32_t v3 = ((*a1)).f_kind;
bool v4 = (v3) == (8);
bool v5 = v4;
if (v5) {
py_nonnull(a1, "compiler/expr.pylos", 906);
pyt_28 * v6 = ((*a1)).f_generic;
bool v7 = (v6) != (((pyt_28 *)NULL));
v5 = v7;
}
bool v8 = v5;
if (v8) {
pyt_28 * v9 = v2;
bool v10 = (v9) != (((pyt_28 *)NULL));
v8 = v10;
}
if (!(v8)) break;
pyt_28 * v11 = v2;
py_nonnull(v11, "compiler/expr.pylos", 907);
pyt_7 * v12 = ((*v11)).f_n;
py_nonnull(v12, "compiler/expr.pylos", 907);
int32_t v13 = ((*v12)).f_kind;
bool v14 = (v13) == (5);
bool v15 = v14;
if (v15) {
pyt_28 * v16 = v2;
py_nonnull(v16, "compiler/expr.pylos", 907);
pyt_7 * v17 = ((*v16)).f_n;
py_nonnull(v17, "compiler/expr.pylos", 907);
py_str v18 = ((*v17)).f_name;
py_nonnull(a0, "compiler/expr.pylos", 907);
pyt_10 * v19 = ((*a0)).f_mem;
py_nonnull(a1, "compiler/expr.pylos", 907);
pyt_28 * v20 = ((*a1)).f_generic;
py_nonnull(v20, "compiler/expr.pylos", 907);
pyt_7 * v21 = ((*v20)).f_n;
py_nonnull(v21, "compiler/expr.pylos", 907);
py_str v22 = ((*v21)).f_name;
py_str v23 = pyf_cat(v19, v22, ((py_str){(const uint8_t *)".view", 5}));
bool v24 = py_str_eq(v18, v23);
v15 = v24;
}
if (v15) {
return ((py_str){(const uint8_t *)". Use value.view()", 18});
}
pyt_28 * v25 = v2;
py_nonnull(v25, "compiler/expr.pylos", 910);
v2 = ((*v25)).f_next;
}
return ((py_str){NULL, 0});
}

static pyt_18 pyf_expr_field(pyt_22 * a0, pyt_7 * a1) {
py_nonnull(a0, "compiler/expr.pylos", 916);
pyt_10 * v1 = ((*a0)).f_mem;
py_nonnull(a1, "compiler/expr.pylos", 917);
pyt_7 * v2 = ((*a1)).f_a;
py_nonnull(v2, "compiler/expr.pylos", 917);
int32_t v3 = ((*v2)).f_kind;
bool v4 = (v3) == (32);
bool v5 = v4;
if (v5) {
py_nonnull(a1, "compiler/expr.pylos", 917);
pyt_7 * v6 = ((*a1)).f_a;
py_nonnull(v6, "compiler/expr.pylos", 917);
py_str v7 = ((*v6)).f_name;
pyt_18 v8 = pyf_lookup(a0, v7);
bool v9 = ((v8).f_ty) == (((pyt_24 *)NULL));
v5 = v9;
}
if (v5) {
py_nonnull(a0, "compiler/expr.pylos", 918);
pyt_29 * v10 = ((*a0)).f_p;
py_nonnull(a1, "compiler/expr.pylos", 918);
pyt_7 * v11 = ((*a1)).f_a;
py_nonnull(v11, "compiler/expr.pylos", 918);
py_str v12 = ((*v11)).f_name;
pyt_28 * v13 = pyf_global(v10, v12);
bool v14 = (v13) != (((pyt_28 *)NULL));
bool v15 = v14;
if (v15) {
py_nonnull(v13, "compiler/expr.pylos", 919);
pyt_7 * v16 = ((*v13)).f_n;
py_nonnull(v16, "compiler/expr.pylos", 919);
int32_t v17 = ((*v16)).f_kind;
bool v18 = (v17) == (2);
v15 = v18;
}
if (v15) {
py_nonnull(v13, "compiler/expr.pylos", 920);
pyt_24 * v19 = ((*v13)).f_ty;
py_nonnull(a1, "compiler/expr.pylos", 920);
py_str v20 = ((*a1)).f_name;
pyt_26 * v21 = pyf_member(v19, v20);
bool v22 = (v21) == (((pyt_26 *)NULL));
if (v22) {
py_nonnull(a0, "compiler/expr.pylos", 922);
pyt_8 * v23 = ((*a0)).f_src;
py_nonnull(a1, "compiler/expr.pylos", 922);
int64_t v24 = ((*a1)).f_at;
py_nonnull(a1, "compiler/expr.pylos", 922);
pyt_7 * v25 = ((*a1)).f_a;
py_nonnull(v25, "compiler/expr.pylos", 922);
py_str v26 = ((*v25)).f_name;
py_nonnull(a1, "compiler/expr.pylos", 922);
py_str v27 = ((*a1)).f_name;
py_str v28 = pyf_cat5(v1, ((py_str){(const uint8_t *)"unknown variant '", 17}), v26, ((py_str){(const uint8_t *)".", 1}), v27, ((py_str){(const uint8_t *)"'", 1}));
pyf_reject(v23, v24, v28);
}
py_nonnull(v13, "compiler/expr.pylos", 924);
pyt_24 * v29 = ((*v13)).f_ty;
py_nonnull(v21, "compiler/expr.pylos", 924);
int64_t v30 = ((*v21)).f_index;
py_str v31 = pyf_number(v1, v30);
pyt_18 v32 = pyf_discriminant(v29, v31);
return v32;
}
}
py_nonnull(a1, "compiler/expr.pylos", 927);
pyt_7 * v33 = ((*a1)).f_a;
pyt_18 v34 = pyf_value(a0, v33, ((pyt_24 *)NULL));
pyt_24 * v35 = (v34).f_ty;
py_nonnull(v35, "compiler/expr.pylos", 928);
int32_t v36 = ((*v35)).f_kind;
bool v37 = (v36) == (9);
if (v37) {
py_nonnull(a0, "compiler/expr.pylos", 929);
if (((*a0)).f_constant) {
py_nonnull(a0, "compiler/expr.pylos", 930);
pyt_8 * v38 = ((*a0)).f_src;
py_nonnull(a1, "compiler/expr.pylos", 930);
int64_t v39 = ((*a1)).f_at;
pyf_reject(v38, v39, ((py_str){(const uint8_t *)"cannot dereference a pointer in a constant expression", 53}));
}
py_nonnull(a1, "compiler/expr.pylos", 932);
int64_t v40 = ((*a1)).f_at;
pyt_18 v41 = v34;
pyt_18 v42 = pyf_expr_deref(a0, v40, v41);
v34 = v42;
}
pyt_24 * v43 = (v34).f_ty;
py_nonnull(v43, "compiler/expr.pylos", 934);
int32_t v44 = ((*v43)).f_kind;
bool v45 = (v44) == (12);
if (v45) {
py_nonnull(a0, "compiler/expr.pylos", 935);
pyt_8 * v46 = ((*a0)).f_src;
py_nonnull(a1, "compiler/expr.pylos", 935);
int64_t v47 = ((*a1)).f_at;
pyt_24 * v48 = (v34).f_ty;
py_nonnull(v48, "compiler/expr.pylos", 935);
py_str v49 = ((*v48)).f_name;
py_str v50 = pyf_cat(v1, v49, ((py_str){(const uint8_t *)" may be none. Unwrap it first, as in if let x = value { ... }", 61}));
pyf_reject(v46, v47, v50);
}
pyt_24 * v51 = (v34).f_ty;
py_nonnull(a1, "compiler/expr.pylos", 937);
py_str v52 = ((*a1)).f_name;
pyt_26 * v53 = pyf_member(v51, v52);
pyt_24 * v54 = (v34).f_ty;
py_nonnull(v54, "compiler/expr.pylos", 938);
int32_t v55 = ((*v54)).f_kind;
bool v56 = (v55) != (8);
bool v57 = v56;
if (!v57) {
bool v58 = (v53) == (((pyt_26 *)NULL));
v57 = v58;
}
if (v57) {
py_nonnull(a1, "compiler/expr.pylos", 939);
py_str v59 = ((*a1)).f_name;
pyt_23 v60 = pyf_guess(v59);
pyt_24 * v61 = (v34).f_ty;
py_nonnull(v61, "compiler/expr.pylos", 940);
pyt_26 * v62 = ((*v61)).f_fields;
for (;;) {
pyt_26 * v63 = v62;
bool v64 = (v63) != (((pyt_26 *)NULL));
if (!(v64)) break;
pyt_26 * v65 = v62;
py_nonnull(v65, "compiler/expr.pylos", 942);
py_str v66 = ((*v65)).f_name;
pyf_consider((&(v60)), v66);
pyt_26 * v67 = v62;
py_nonnull(v67, "compiler/expr.pylos", 943);
v62 = ((*v67)).f_next;
}
py_str v68 = pyf_did_you_mean(v1, (&(v60)));
py_nonnull(a1, "compiler/expr.pylos", 946);
py_str v69 = ((*a1)).f_name;
bool v70 = py_str_eq(v69, ((py_str){(const uint8_t *)"len", 3}));
bool v71 = v70;
if (!v71) {
py_nonnull(a1, "compiler/expr.pylos", 946);
py_str v72 = ((*a1)).f_name;
bool v73 = py_str_eq(v72, ((py_str){(const uint8_t *)"length", 6}));
v71 = v73;
}
bool v74 = v71;
if (!v74) {
py_nonnull(a1, "compiler/expr.pylos", 946);
py_str v75 = ((*a1)).f_name;
bool v76 = py_str_eq(v75, ((py_str){(const uint8_t *)"size", 4}));
v74 = v76;
}
if (v74) {
pyt_24 * v77 = (v34).f_ty;
py_nonnull(v77, "compiler/expr.pylos", 947);
int32_t v78 = ((*v77)).f_kind;
bool v79 = (v78) == (2);
bool v80 = v79;
if (!v80) {
pyt_24 * v81 = (v34).f_ty;
py_nonnull(v81, "compiler/expr.pylos", 947);
int32_t v82 = ((*v81)).f_kind;
bool v83 = (v82) == (10);
v80 = v83;
}
bool v84 = v80;
if (!v84) {
pyt_24 * v85 = (v34).f_ty;
py_nonnull(v85, "compiler/expr.pylos", 947);
int32_t v86 = ((*v85)).f_kind;
bool v87 = (v86) == (11);
v84 = v87;
}
if (v84) {
v68 = ((py_str){(const uint8_t *)". Use len(value)", 16});
}
else {
pyt_24 * v88 = (v34).f_ty;
pyt_26 * v89 = pyf_member(v88, ((py_str){(const uint8_t *)"count", 5}));
bool v90 = (v89) != (((pyt_26 *)NULL));
if (v90) {
v68 = ((py_str){(const uint8_t *)". Use count", 11});
}
}
}
py_nonnull(a0, "compiler/expr.pylos", 953);
pyt_8 * v91 = ((*a0)).f_src;
py_nonnull(a1, "compiler/expr.pylos", 953);
int64_t v92 = ((*a1)).f_at;
pyt_24 * v93 = (v34).f_ty;
py_nonnull(v93, "compiler/expr.pylos", 953);
py_str v94 = ((*v93)).f_name;
py_nonnull(a1, "compiler/expr.pylos", 953);
py_str v95 = ((*a1)).f_name;
py_str v96 = v68;
py_str v97 = pyf_cat5(v1, v94, ((py_str){(const uint8_t *)" has no field '", 15}), v95, ((py_str){(const uint8_t *)"'", 1}), v96);
pyf_reject(v91, v92, v97);
}
py_nonnull(v53, "compiler/expr.pylos", 955);
pyt_24 * v98 = ((*v53)).f_ty;
py_str v99 = (v34).f_code;
py_nonnull(a1, "compiler/expr.pylos", 955);
py_str v100 = ((*a1)).f_name;
py_str v101 = pyf_cat4(v1, ((py_str){(const uint8_t *)"(", 1}), v99, ((py_str){(const uint8_t *)").f_", 4}), v100);
pyt_18 v102 = pyf_plain(v98, v101);
(v102).f_storage = (v34).f_storage;
pyt_18 v103 = v102;
return v103;
}

static py_str pyf_expr_index_check(pyt_22 * a0, int64_t a1, py_str a2, py_str a3) {
py_nonnull(a0, "compiler/expr.pylos", 963);
pyt_10 * v1 = ((*a0)).f_mem;
py_str v2 = pyf_cat5(v1, ((py_str){(const uint8_t *)"py_index(", 9}), a2, ((py_str){(const uint8_t *)", ", 2}), a3, ((py_str){(const uint8_t *)", ", 2}));
py_str v3 = pyf_loc(a0, a1);
py_str v4 = pyf_cat3(v1, v2, v3, ((py_str){(const uint8_t *)")", 1}));
py_nonnull(a0, "compiler/expr.pylos", 966);
pyt_21 * v5 = ((*a0)).f_scope;
for (;;) {
pyt_21 * v6 = v5;
bool v7 = (v6) != (((pyt_21 *)NULL));
if (!(v7)) break;
pyt_21 * v8 = v5;
py_nonnull(v8, "compiler/expr.pylos", 968);
py_str v9 = ((*v8)).f_index;
bool v10 = py_str_eq(v9, a2);
bool v11 = v10;
if (v11) {
int64_t v12 = (a2).len;
bool v13 = (v12) > (INT64_C(0));
v11 = v13;
}
if (v11) {
pyt_12 v14 = pyf_buffer(v1);
pyt_21 * v15 = v5;
py_nonnull(v15, "compiler/expr.pylos", 970);
py_str v16 = ((*v15)).f_forward;
pyt_21 * v17 = v5;
py_nonnull(v17, "compiler/expr.pylos", 970);
py_str v18 = ((*v17)).f_start;
py_str v19 = pyf_cat5(v1, ((py_str){(const uint8_t *)"((", 2}), v16, ((py_str){(const uint8_t *)" && ", 4}), v18, ((py_str){(const uint8_t *)" >= 0 && ", 9}));
pyf_put((&(v14)), v19);
pyt_21 * v20 = v5;
py_nonnull(v20, "compiler/expr.pylos", 971);
py_str v21 = ((*v20)).f_stop;
pyt_21 * v22 = v5;
py_nonnull(v22, "compiler/expr.pylos", 971);
py_str v23 = ((*v22)).f_forward;
py_str v24 = pyf_cat5(v1, v21, ((py_str){(const uint8_t *)" <= ", 4}), a3, ((py_str){(const uint8_t *)") || (!", 7}), v23);
pyf_put((&(v14)), v24);
pyt_21 * v25 = v5;
py_nonnull(v25, "compiler/expr.pylos", 972);
py_str v26 = ((*v25)).f_stop;
pyt_21 * v27 = v5;
py_nonnull(v27, "compiler/expr.pylos", 972);
py_str v28 = ((*v27)).f_start;
py_str v29 = pyf_cat5(v1, ((py_str){(const uint8_t *)" && ", 4}), v26, ((py_str){(const uint8_t *)" >= -1 && ", 10}), v28, ((py_str){(const uint8_t *)" < ", 3}));
pyf_put((&(v14)), v29);
py_str v30 = pyf_cat5(v1, a3, ((py_str){(const uint8_t *)")) \077 ", 5}), a2, ((py_str){(const uint8_t *)" : ", 3}), v4);
pyf_put((&(v14)), v30);
py_str v31 = pyf_content((&(v14)));
return v31;
}
pyt_21 * v32 = v5;
py_nonnull(v32, "compiler/expr.pylos", 976);
v5 = ((*v32)).f_prev;
}
return v4;
}

static pyt_18 pyf_expr_sequence(pyt_22 * a0, pyt_7 * a1) {
py_nonnull(a0, "compiler/expr.pylos", 982);
pyt_10 * v1 = ((*a0)).f_mem;
py_nonnull(a0, "compiler/expr.pylos", 983);
pyt_29 * v2 = ((*a0)).f_p;
py_nonnull(v2, "compiler/expr.pylos", 983);
pyt_24 * v3 = ((*v2)).f_int_ty;
py_nonnull(a1, "compiler/expr.pylos", 984);
pyt_7 * v4 = ((*a1)).f_a;
pyt_18 v5 = pyf_value(a0, v4, ((pyt_24 *)NULL));
pyt_24 * v6 = (v5).f_ty;
py_nonnull(v6, "compiler/expr.pylos", 986);
int32_t v7 = ((*v6)).f_kind;
bool v8 = (v7) == (9);
bool v9 = v8;
if (v9) {
py_nonnull(a1, "compiler/expr.pylos", 986);
int32_t v10 = ((*a1)).f_kind;
bool v11 = (v10) == (38);
v9 = v11;
}
if (v9) {
pyt_18 v12 = v5;
pyt_18 v13 = pyf_freeze(a0, v12);
py_nonnull(a1, "compiler/expr.pylos", 988);
pyt_7 * v14 = ((*a1)).f_b;
pyt_18 v15 = pyf_value(a0, v14, v3);
pyt_18 v16 = pyf_freeze(a0, v15);
py_nonnull(a1, "compiler/expr.pylos", 989);
int64_t v17 = ((*a1)).f_at;
py_str v18 = pyf_loc(a0, v17);
py_str v19 = pyf_cat5(v1, ((py_str){(const uint8_t *)"py_nonnull(", 11}), (v13).f_code, ((py_str){(const uint8_t *)", ", 2}), v18, ((py_str){(const uint8_t *)");", 2}));
pyf_line(a0, v19);
py_nonnull(v6, "compiler/expr.pylos", 990);
pyt_24 * v20 = ((*v6)).f_inner;
py_str v21 = pyf_cat5(v1, ((py_str){(const uint8_t *)"(", 1}), (v13).f_code, ((py_str){(const uint8_t *)")[", 2}), (v16).f_code, ((py_str){(const uint8_t *)"]", 1}));
pyt_18 v22 = pyf_plain(v20, v21);
(v22).f_storage = 5;
bool v23 = ((v13).f_origin) == (2);
if (v23) {
(v22).f_storage = 4;
}
pyt_18 v24 = v22;
return v24;
}
py_str v25 = ((py_str){NULL, 0});
int32_t v26 = (v5).f_storage;
py_nonnull(v6, "compiler/expr.pylos", 999);
pyt_24 * v27 = ((*v6)).f_inner;
py_nonnull(v6, "compiler/expr.pylos", 1000);
int32_t v28 = ((*v6)).f_kind;
bool v29 = (v28) == (11);
if (v29) {
py_nonnull(a1, "compiler/expr.pylos", 1001);
int32_t v30 = ((*a1)).f_kind;
bool v31 = (v30) == (39);
bool v32 = v31;
if (v32) {
pyt_18 v33 = v5;
bool v34 = pyf_writable(v33);
bool v35 = ((bool)!(v34));
v32 = v35;
}
if (v32) {
py_nonnull(a0, "compiler/expr.pylos", 1002);
pyt_8 * v36 = ((*a0)).f_src;
py_nonnull(a1, "compiler/expr.pylos", 1002);
int64_t v37 = ((*a1)).f_at;
pyf_reject(v36, v37, ((py_str){(const uint8_t *)"a writable slice requires a var array", 37}));
}
py_nonnull(v6, "compiler/expr.pylos", 1004);
int64_t v38 = ((*v6)).f_count;
py_str v39 = pyf_number(v1, v38);
v25 = v39;
}
else {
py_nonnull(v6, "compiler/expr.pylos", 1005);
int32_t v40 = ((*v6)).f_kind;
bool v41 = (v40) == (10);
bool v42 = v41;
if (!v42) {
py_nonnull(v6, "compiler/expr.pylos", 1005);
int32_t v43 = ((*v6)).f_kind;
bool v44 = (v43) == (2);
v42 = v44;
}
if (v42) {
pyt_18 v45 = v5;
pyt_18 v46 = pyf_freeze(a0, v45);
v5 = v46;
py_str v47 = (v5).f_code;
py_str v48 = pyf_cat3(v1, ((py_str){(const uint8_t *)"(", 1}), v47, ((py_str){(const uint8_t *)").len", 5}));
v25 = v48;
v26 = 5;
int32_t v49 = (v5).f_origin;
bool v50 = (v49) == (2);
if (v50) {
v26 = 4;
}
py_nonnull(v6, "compiler/expr.pylos", 1012);
int32_t v51 = ((*v6)).f_kind;
bool v52 = (v51) == (2);
if (v52) {
py_nonnull(a0, "compiler/expr.pylos", 1013);
pyt_29 * v53 = ((*a0)).f_p;
py_nonnull(v53, "compiler/expr.pylos", 1013);
v27 = ((*v53)).f_byte_ty;
}
}
else {
py_nonnull(a0, "compiler/expr.pylos", 1016);
pyt_8 * v54 = ((*a0)).f_src;
py_nonnull(a1, "compiler/expr.pylos", 1016);
int64_t v55 = ((*a1)).f_at;
py_nonnull(v6, "compiler/expr.pylos", 1016);
py_str v56 = ((*v6)).f_name;
py_str v57 = pyf_use_view(a0, v6);
py_str v58 = pyf_cat3(v1, ((py_str){(const uint8_t *)"cannot index ", 13}), v56, v57);
pyf_reject(v54, v55, v58);
}
}
py_nonnull(a1, "compiler/expr.pylos", 1018);
int32_t v59 = ((*a1)).f_kind;
bool v60 = (v59) == (38);
if (v60) {
py_nonnull(a1, "compiler/expr.pylos", 1019);
pyt_7 * v61 = ((*a1)).f_b;
pyt_18 v62 = pyf_value(a0, v61, v3);
py_nonnull(a1, "compiler/expr.pylos", 1020);
int64_t v63 = ((*a1)).f_at;
py_str v64 = v25;
py_str v65 = pyf_expr_index_check(a0, v63, (v62).f_code, v64);
pyt_18 v66 = pyf_temp(a0, v3, v65);
py_str v67 = (v5).f_code;
py_str v68 = pyf_cat5(v1, ((py_str){(const uint8_t *)"(", 1}), v67, ((py_str){(const uint8_t *)").data[", 7}), (v66).f_code, ((py_str){(const uint8_t *)"]", 1}));
py_nonnull(v6, "compiler/expr.pylos", 1023);
int32_t v69 = ((*v6)).f_kind;
bool v70 = (v69) == (2);
if (v70) {
pyt_24 * v71 = v27;
pyt_18 v72 = pyf_temp(a0, v71, v68);
return v72;
}
pyt_24 * v73 = v27;
pyt_18 v74 = pyf_plain(v73, v68);
(v74).f_storage = v26;
pyt_18 v75 = v74;
return v75;
}
py_str v76 = ((py_str){(const uint8_t *)"0", 1});
py_str v77 = v25;
py_nonnull(a1, "compiler/expr.pylos", 1032);
pyt_7 * v78 = ((*a1)).f_b;
bool v79 = (v78) != (((pyt_7 *)NULL));
if (v79) {
py_nonnull(a1, "compiler/expr.pylos", 1033);
pyt_7 * v80 = ((*a1)).f_b;
pyt_18 v81 = pyf_value(a0, v80, v3);
pyt_18 v82 = pyf_freeze(a0, v81);
v76 = (v82).f_code;
}
py_nonnull(a1, "compiler/expr.pylos", 1035);
pyt_7 * v83 = ((*a1)).f_c;
bool v84 = (v83) != (((pyt_7 *)NULL));
if (v84) {
py_nonnull(a1, "compiler/expr.pylos", 1036);
pyt_7 * v85 = ((*a1)).f_c;
pyt_18 v86 = pyf_value(a0, v85, v3);
pyt_18 v87 = pyf_freeze(a0, v86);
v77 = (v87).f_code;
}
py_str v88 = v76;
py_str v89 = v77;
py_str v90 = pyf_cat5(v1, ((py_str){(const uint8_t *)"py_bounds(", 10}), v88, ((py_str){(const uint8_t *)", ", 2}), v89, ((py_str){(const uint8_t *)", ", 2}));
py_str v91 = v25;
py_nonnull(a1, "compiler/expr.pylos", 1039);
int64_t v92 = ((*a1)).f_at;
py_str v93 = pyf_loc(a0, v92);
py_str v94 = pyf_cat5(v1, v90, v91, ((py_str){(const uint8_t *)", ", 2}), v93, ((py_str){(const uint8_t *)");", 2}));
pyf_line(a0, v94);
pyt_24 * v95 = v6;
py_nonnull(v6, "compiler/expr.pylos", 1041);
int32_t v96 = ((*v6)).f_kind;
bool v97 = (v96) != (2);
if (v97) {
py_nonnull(a0, "compiler/expr.pylos", 1042);
pyt_29 * v98 = ((*a0)).f_p;
pyt_24 * v99 = v27;
pyt_24 * v100 = pyf_slice_type(v98, v99);
v95 = v100;
}
py_str v101 = (v5).f_code;
py_str v102 = pyf_cat3(v1, ((py_str){(const uint8_t *)"(", 1}), v101, ((py_str){(const uint8_t *)").data", 6}));
pyt_12 v103 = pyf_buffer(v1);
pyt_24 * v104 = v95;
py_nonnull(v104, "compiler/expr.pylos", 1046);
py_str v105 = ((*v104)).f_c;
py_str v106 = v76;
py_str v107 = pyf_cat5(v1, ((py_str){(const uint8_t *)"(", 1}), v105, ((py_str){(const uint8_t *)"){", 2}), v106, ((py_str){(const uint8_t *)" \077 ", 3}));
pyf_put((&(v103)), v107);
py_str v108 = v76;
py_str v109 = pyf_cat5(v1, v102, ((py_str){(const uint8_t *)" + ", 3}), v108, ((py_str){(const uint8_t *)" : ", 3}), v102);
pyf_put((&(v103)), v109);
py_str v110 = v77;
py_str v111 = v76;
py_str v112 = pyf_cat5(v1, ((py_str){(const uint8_t *)", ", 2}), v110, ((py_str){(const uint8_t *)" - ", 3}), v111, ((py_str){(const uint8_t *)"}", 1}));
pyf_put((&(v103)), v112);
pyt_24 * v113 = v95;
py_str v114 = pyf_content((&(v103)));
pyt_18 v115 = pyf_temp(a0, v113, v114);
(v115).f_origin = 1;
int32_t v116 = (v5).f_origin;
bool v117 = (v116) == (2);
bool v118 = v117;
if (!v118) {
py_nonnull(v6, "compiler/expr.pylos", 1051);
int32_t v119 = ((*v6)).f_kind;
bool v120 = (v119) == (11);
bool v121 = v120;
if (v121) {
int32_t v122 = (v5).f_storage;
bool v123 = (v122) == (4);
v121 = v123;
}
v118 = v121;
}
if (v118) {
(v115).f_origin = 2;
}
pyt_18 v124 = v115;
return v124;
}

static bool pyf_array_literal(pyt_7 * a0) {
py_nonnull(a0, "compiler/expr.pylos", 1057);
int32_t v1 = ((*a0)).f_kind;
bool v2 = (v1) == (41);
bool v3 = v2;
if (!v3) {
py_nonnull(a0, "compiler/expr.pylos", 1057);
int32_t v4 = ((*a0)).f_kind;
bool v5 = (v4) == (42);
v3 = v5;
}
return v3;
}

static pyt_18 pyf_argument(pyt_22 * a0, pyt_7 * a1, pyt_7 * a2, pyt_7 * a3, pyt_24 * a4) {
py_nonnull(a3, "compiler/expr.pylos", 1063);
int32_t v1 = ((*a3)).f_kind;
bool v2 = (v1) != (10);
bool v3 = v2;
if (!v3) {
bool v4 = pyf_array_literal(a2);
bool v5 = ((bool)!(v4));
v3 = v5;
}
bool v6 = v3;
if (!v6) {
py_nonnull(a2, "compiler/expr.pylos", 1063);
pyt_7 * v7 = ((*a2)).f_a;
bool v8 = (v7) == (((pyt_7 *)NULL));
v6 = v8;
}
if (v6) {
pyt_18 v9 = pyf_value(a0, a2, a4);
pyt_18 v10 = pyf_freeze(a0, v9);
return v10;
}
py_nonnull(a1, "compiler/expr.pylos", 1066);
int32_t v11 = ((*a1)).f_kind;
bool v12 = (v11) == (49);
if (v12) {
py_nonnull(a0, "compiler/expr.pylos", 1067);
pyt_8 * v13 = ((*a0)).f_src;
py_nonnull(a2, "compiler/expr.pylos", 1067);
int64_t v14 = ((*a2)).f_at;
pyf_reject(v13, v14, ((py_str){(const uint8_t *)"a thread can outlive an array literal. Pass memory from alloc, or a slice of a var that lives until join", 104}));
}
py_nonnull(a0, "compiler/expr.pylos", 1069);
pyt_29 * v15 = ((*a0)).f_p;
py_nonnull(a0, "compiler/expr.pylos", 1069);
pyt_8 * v16 = ((*a0)).f_src;
py_nonnull(a2, "compiler/expr.pylos", 1069);
int64_t v17 = ((*a2)).f_at;
uint64_t v18 = pyf_array_count(a2);
py_nonnull(a4, "compiler/expr.pylos", 1069);
pyt_24 * v19 = ((*a4)).f_inner;
pyt_24 * v20 = pyf_array_type(v15, v16, v17, v18, v19);
py_str v21 = pyf_fresh(a0);
py_nonnull(a0, "compiler/expr.pylos", 1071);
py_nonnull(a0, "compiler/expr.pylos", 1071);
pyt_10 * v22 = ((*a0)).f_mem;
py_nonnull(v20, "compiler/expr.pylos", 1071);
py_str v23 = ((*v20)).f_c;
py_str v24 = pyf_cat4(v22, v23, ((py_str){(const uint8_t *)" ", 1}), v21, ((py_str){(const uint8_t *)";\012", 2}));
pyf_put((&(((*a0)).f_storage)), v24);
pyt_18 v25 = pyf_fill_array(a0, a2, v20, v21);
bool v26 = ((v25).f_ty) != (v20);
if (v26) {
py_nonnull(a0, "compiler/expr.pylos", 1074);
pyt_8 * v27 = ((*a0)).f_src;
py_nonnull(a2, "compiler/expr.pylos", 1074);
int64_t v28 = ((*a2)).f_at;
pyf_mismatch(v27, v28, v20, (v25).f_ty);
}
py_nonnull(a0, "compiler/expr.pylos", 1076);
pyt_10 * v29 = ((*a0)).f_mem;
py_nonnull(a4, "compiler/expr.pylos", 1076);
py_str v30 = ((*a4)).f_c;
py_nonnull(a0, "compiler/expr.pylos", 1076);
pyt_10 * v31 = ((*a0)).f_mem;
py_nonnull(a0, "compiler/expr.pylos", 1076);
pyt_10 * v32 = ((*a0)).f_mem;
py_nonnull(v20, "compiler/expr.pylos", 1076);
int64_t v33 = ((*v20)).f_count;
py_str v34 = pyf_number(v32, v33);
py_str v35 = pyf_cat3(v31, ((py_str){(const uint8_t *)".data, ", 7}), v34, ((py_str){(const uint8_t *)"}", 1}));
py_str v36 = pyf_cat5(v29, ((py_str){(const uint8_t *)"(", 1}), v30, ((py_str){(const uint8_t *)"){", 2}), v21, v35);
pyt_18 v37 = pyf_temp(a0, a4, v36);
return v37;
}

static uint64_t pyf_array_count(pyt_7 * a0) {
py_nonnull(a0, "compiler/expr.pylos", 1080);
int32_t v1 = ((*a0)).f_kind;
bool v2 = (v1) == (41);
if (v2) {
py_nonnull(a0, "compiler/expr.pylos", 1081);
pyt_7 * v3 = ((*a0)).f_a;
int64_t v4 = pyf_expr_count(v3);
uint64_t v5 = ((uint64_t)(v4));
return v5;
}
py_nonnull(a0, "compiler/expr.pylos", 1083);
uint64_t v6 = ((*a0)).f_number;
return v6;
}

static void pyf_store_element(pyt_22 * a0, py_str a1, int64_t a2, py_str a3) {
py_nonnull(a0, "compiler/expr.pylos", 1087);
pyt_10 * v1 = ((*a0)).f_mem;
py_nonnull(a0, "compiler/expr.pylos", 1087);
pyt_10 * v2 = ((*a0)).f_mem;
py_str v3 = pyf_number(v2, a2);
py_nonnull(a0, "compiler/expr.pylos", 1087);
pyt_10 * v4 = ((*a0)).f_mem;
py_str v5 = pyf_cat(v4, a3, ((py_str){(const uint8_t *)";", 1}));
py_str v6 = pyf_cat5(v1, a1, ((py_str){(const uint8_t *)".data[", 6}), v3, ((py_str){(const uint8_t *)"] = ", 4}), v5);
pyf_line(a0, v6);
}

static pyt_18 pyf_expr_array(pyt_22 * a0, pyt_7 * a1, pyt_24 * a2) {
pyt_18 v1 = pyf_fill_array(a0, a1, a2, ((py_str){NULL, 0}));
return v1;
}

static pyt_18 pyf_fill_array(pyt_22 * a0, pyt_7 * a1, pyt_24 * a2, py_str a3) {
py_nonnull(a0, "compiler/expr.pylos", 1095);
pyt_10 * v1 = ((*a0)).f_mem;
py_nonnull(a1, "compiler/expr.pylos", 1096);
pyt_7 * v2 = ((*a1)).f_a;
bool v3 = (v2) == (((pyt_7 *)NULL));
if (v3) {
bool v4 = (a2) != (((pyt_24 *)NULL));
bool v5 = v4;
if (v5) {
py_nonnull(a2, "compiler/expr.pylos", 1097);
int32_t v6 = ((*a2)).f_kind;
bool v7 = (v6) == (8);
v5 = v7;
}
bool v8 = v5;
if (v8) {
py_nonnull(a2, "compiler/expr.pylos", 1097);
pyt_28 * v9 = ((*a2)).f_generic;
bool v10 = (v9) != (((pyt_28 *)NULL));
v8 = v10;
}
bool v11 = v8;
if (v11) {
py_nonnull(a2, "compiler/expr.pylos", 1097);
pyt_28 * v12 = ((*a2)).f_generic;
py_nonnull(v12, "compiler/expr.pylos", 1097);
pyt_7 * v13 = ((*v12)).f_n;
py_nonnull(v13, "compiler/expr.pylos", 1097);
py_str v14 = ((*v13)).f_name;
bool v15 = py_str_eq(v14, ((py_str){(const uint8_t *)"List", 4}));
v11 = v15;
}
if (v11) {
py_nonnull(a0, "compiler/expr.pylos", 1098);
pyt_8 * v16 = ((*a0)).f_src;
py_nonnull(a1, "compiler/expr.pylos", 1098);
int64_t v17 = ((*a1)).f_at;
pyf_reject(v16, v17, ((py_str){(const uint8_t *)"[] is not a list. Use List.new()", 32}));
}
py_nonnull(a0, "compiler/expr.pylos", 1100);
pyt_8 * v18 = ((*a0)).f_src;
py_nonnull(a1, "compiler/expr.pylos", 1100);
int64_t v19 = ((*a1)).f_at;
pyf_reject(v18, v19, ((py_str){(const uint8_t *)"fixed arrays cannot be empty", 28}));
}
pyt_24 * v20 = ((pyt_24 *)NULL);
bool v21 = (a2) != (((pyt_24 *)NULL));
bool v22 = v21;
if (v22) {
py_nonnull(a2, "compiler/expr.pylos", 1103);
int32_t v23 = ((*a2)).f_kind;
bool v24 = (v23) == (11);
v22 = v24;
}
if (v22) {
py_nonnull(a2, "compiler/expr.pylos", 1104);
v20 = ((*a2)).f_inner;
}
pyt_24 * v25 = v20;
bool v26 = (v25) == (((pyt_24 *)NULL));
bool v27 = v26;
if (v27) {
py_nonnull(a1, "compiler/expr.pylos", 1106);
pyt_7 * v28 = ((*a1)).f_a;
pyt_24 * v29 = pyf_known_type(a0, v28);
bool v30 = (v29) == (((pyt_24 *)NULL));
v27 = v30;
}
if (v27) {
py_nonnull(a1, "compiler/expr.pylos", 1107);
pyt_7 * v31 = ((*a1)).f_a;
py_nonnull(v31, "compiler/expr.pylos", 1107);
pyt_7 * v32 = ((*v31)).f_next;
for (;;) {
pyt_7 * v33 = v32;
bool v34 = (v33) != (((pyt_7 *)NULL));
bool v35 = v34;
if (v35) {
pyt_24 * v36 = v20;
bool v37 = (v36) == (((pyt_24 *)NULL));
v35 = v37;
}
if (!(v35)) break;
pyt_7 * v38 = v32;
pyt_24 * v39 = pyf_known_type(a0, v38);
v20 = v39;
pyt_7 * v40 = v32;
py_nonnull(v40, "compiler/expr.pylos", 1110);
v32 = ((*v40)).f_next;
}
}
py_nonnull(a1, "compiler/expr.pylos", 1113);
pyt_7 * v41 = ((*a1)).f_a;
pyt_24 * v42 = v20;
pyt_18 v43 = pyf_value(a0, v41, v42);
py_nonnull(a0, "compiler/expr.pylos", 1114);
pyt_29 * v44 = ((*a0)).f_p;
py_nonnull(a0, "compiler/expr.pylos", 1114);
pyt_8 * v45 = ((*a0)).f_src;
py_nonnull(a1, "compiler/expr.pylos", 1114);
int64_t v46 = ((*a1)).f_at;
uint64_t v47 = pyf_array_count(a1);
pyt_24 * v48 = (v43).f_ty;
pyt_24 * v49 = pyf_array_type(v44, v45, v46, v47, v48);
py_str v50 = a3;
py_str v51 = v50;
bool v52 = py_str_eq(v51, ((py_str){NULL, 0}));
if (v52) {
py_str v53 = pyf_fresh(a0);
v50 = v53;
py_nonnull(v49, "compiler/expr.pylos", 1118);
py_str v54 = ((*v49)).f_c;
py_str v55 = v50;
py_str v56 = pyf_cat4(v1, v54, ((py_str){(const uint8_t *)" ", 1}), v55, ((py_str){(const uint8_t *)";", 1}));
pyf_line(a0, v56);
}
else {
pyt_18 v57 = v43;
pyt_18 v58 = pyf_freeze(a0, v57);
v43 = v58;
}
py_nonnull(a1, "compiler/expr.pylos", 1122);
int32_t v59 = ((*a1)).f_kind;
bool v60 = (v59) == (42);
if (v60) {
py_str v61 = pyf_fresh(a0);
py_str v62 = pyf_cat5(v1, ((py_str){(const uint8_t *)"for (int64_t ", 13}), v61, ((py_str){(const uint8_t *)" = 0; ", 6}), v61, ((py_str){(const uint8_t *)" < ", 3}));
py_nonnull(a1, "compiler/expr.pylos", 1125);
uint64_t v63 = ((*a1)).f_number;
py_str v64 = pyf_decimal(v1, v63);
py_str v65 = v50;
py_str v66 = pyf_cat5(v1, v64, ((py_str){(const uint8_t *)"; ++", 4}), v61, ((py_str){(const uint8_t *)") ", 2}), v65);
py_str v67 = (v43).f_code;
py_str v68 = pyf_cat3(v1, ((py_str){(const uint8_t *)"] = ", 4}), v67, ((py_str){(const uint8_t *)";", 1}));
py_str v69 = pyf_cat5(v1, v62, v66, ((py_str){(const uint8_t *)".data[", 6}), v61, v68);
pyf_line(a0, v69);
py_str v70 = v50;
pyt_18 v71 = pyf_temporary(v49, v70);
return v71;
}
py_nonnull(a1, "compiler/expr.pylos", 1129);
pyt_7 * v72 = ((*a1)).f_a;
int64_t v73 = pyf_expr_count(v72);
int64_t v74 = (int64_t)(((uint64_t)(v73) * (uint64_t)(((int64_t)sizeof(py_str)))));
uint8_t * v75 = pyf_take(v1, v74);
py_str * v76 = ((py_str *)(v75));
if (v73 < 0 || (v73 && !(v76))) py_fail("compiler/expr.pylos", 1130, "invalid view");
pyt_37 v77 = (pyt_37){v76, v73};
py_nonnull(a1, "compiler/expr.pylos", 1131);
pyt_7 * v78 = ((*a1)).f_a;
for (int64_t v79 = INT64_C(0); v79 < v73; ++v79) {
bool v80 = (v79) == (INT64_C(0));
if (v80) {
int64_t v81 = py_index(v79, (v77).len, "compiler/expr.pylos", 1134);
(v77).data[v81] = (v43).f_code;
}
else {
pyt_7 * v82 = v78;
pyt_24 * v83 = (v43).f_ty;
pyt_18 v84 = pyf_value(a0, v82, v83);
int64_t v85 = py_index(v79, (v77).len, "compiler/expr.pylos", 1137);
(v77).data[v85] = (v84).f_code;
bool v86 = !py_str_eq(a3, ((py_str){NULL, 0}));
if (v86) {
int64_t v87 = py_index(v79, (v77).len, "compiler/expr.pylos", 1139);
pyt_18 v88 = pyf_freeze(a0, v84);
(v77).data[v87] = (v88).f_code;
}
}
pyt_7 * v89 = v78;
py_nonnull(v89, "compiler/expr.pylos", 1142);
v78 = ((*v89)).f_next;
bool v90 = py_str_eq(a3, ((py_str){NULL, 0}));
if (v90) {
py_str v91 = v50;
int64_t v92 = py_index(v79, (v77).len, "compiler/expr.pylos", 1144);
py_str v93 = (v77).data[v92];
pyf_store_element(a0, v91, v79, v93);
}
}
bool v94 = !py_str_eq(a3, ((py_str){NULL, 0}));
if (v94) {
for (int64_t v95 = INT64_C(0); v95 < v73; ++v95) {
py_str v96 = v50;
int64_t v97 = py_index(v95, (v77).len, "compiler/expr.pylos", 1149);
py_str v98 = (v77).data[v97];
pyf_store_element(a0, v96, v95, v98);
}
}
py_str v99 = v50;
pyt_18 v100 = pyf_temporary(v49, v99);
return v100;
}

static pyt_18 pyf_expr_record(pyt_22 * a0, pyt_7 * a1, pyt_24 * a2) {
py_nonnull(a0, "compiler/expr.pylos", 1156);
pyt_10 * v1 = ((*a0)).f_mem;
py_nonnull(a0, "compiler/expr.pylos", 1157);
pyt_29 * v2 = ((*a0)).f_p;
py_nonnull(a1, "compiler/expr.pylos", 1157);
py_str v3 = ((*a1)).f_name;
pyt_28 * v4 = pyf_global(v2, v3);
pyt_28 * v5 = v4;
bool v6 = (v5) == (((pyt_28 *)NULL));
bool v7 = v6;
if (!v7) {
pyt_28 * v8 = v4;
py_nonnull(v8, "compiler/expr.pylos", 1158);
pyt_7 * v9 = ((*v8)).f_n;
py_nonnull(v9, "compiler/expr.pylos", 1158);
int32_t v10 = ((*v9)).f_kind;
bool v11 = (v10) != (1);
v7 = v11;
}
if (v7) {
py_nonnull(a0, "compiler/expr.pylos", 1159);
pyt_8 * v12 = ((*a0)).f_src;
py_nonnull(a1, "compiler/expr.pylos", 1159);
int64_t v13 = ((*a1)).f_at;
py_nonnull(a1, "compiler/expr.pylos", 1159);
py_str v14 = ((*a1)).f_name;
py_str v15 = pyf_cat3(v1, ((py_str){(const uint8_t *)"unknown struct '", 16}), v14, ((py_str){(const uint8_t *)"'", 1}));
pyf_reject(v12, v13, v15);
}
pyt_28 * v16 = v4;
pyt_28 * v17 = pyf_instance(a0, a1, v16, a2);
v4 = v17;
pyt_28 * v18 = v4;
py_nonnull(v18, "compiler/expr.pylos", 1162);
pyt_24 * v19 = ((*v18)).f_ty;
pyt_18 v20 = pyf_temp(a0, v19, ((py_str){(const uint8_t *)"{0}", 3}));
pyt_28 * v21 = v4;
py_nonnull(v21, "compiler/expr.pylos", 1163);
pyt_24 * v22 = ((*v21)).f_ty;
py_nonnull(v22, "compiler/expr.pylos", 1163);
int64_t v23 = ((*v22)).f_count;
uint8_t * v24 = pyf_take(v1, v23);
pyt_28 * v25 = v4;
py_nonnull(v25, "compiler/expr.pylos", 1163);
pyt_24 * v26 = ((*v25)).f_ty;
py_nonnull(v26, "compiler/expr.pylos", 1163);
int64_t v27 = ((*v26)).f_count;
if (v27 < 0 || (v27 && !(v24))) py_fail("compiler/expr.pylos", 1163, "invalid view");
pyt_36 v28 = (pyt_36){v24, v27};
py_nonnull(a1, "compiler/expr.pylos", 1164);
pyt_7 * v29 = ((*a1)).f_a;
for (;;) {
pyt_7 * v30 = v29;
bool v31 = (v30) != (((pyt_7 *)NULL));
if (!(v31)) break;
pyt_28 * v32 = v4;
py_nonnull(v32, "compiler/expr.pylos", 1166);
pyt_24 * v33 = ((*v32)).f_ty;
pyt_7 * v34 = v29;
py_nonnull(v34, "compiler/expr.pylos", 1166);
py_str v35 = ((*v34)).f_name;
pyt_26 * v36 = pyf_member(v33, v35);
bool v37 = (v36) == (((pyt_26 *)NULL));
if (v37) {
py_nonnull(a0, "compiler/expr.pylos", 1168);
pyt_8 * v38 = ((*a0)).f_src;
pyt_7 * v39 = v29;
py_nonnull(v39, "compiler/expr.pylos", 1168);
pyt_7 * v40 = ((*v39)).f_a;
py_nonnull(v40, "compiler/expr.pylos", 1168);
int64_t v41 = ((*v40)).f_at;
py_nonnull(a1, "compiler/expr.pylos", 1168);
py_str v42 = ((*a1)).f_name;
pyt_7 * v43 = v29;
py_nonnull(v43, "compiler/expr.pylos", 1168);
py_str v44 = ((*v43)).f_name;
py_str v45 = pyf_cat4(v1, v42, ((py_str){(const uint8_t *)" has no field '", 15}), v44, ((py_str){(const uint8_t *)"'", 1}));
pyf_reject(v38, v41, v45);
}
py_nonnull(v36, "compiler/expr.pylos", 1170);
int64_t v46 = py_index(((*v36)).f_index, (v28).len, "compiler/expr.pylos", 1170);
uint8_t v47 = (v28).data[v46];
bool v48 = (v47) != (UINT64_C(0));
if (v48) {
py_nonnull(a0, "compiler/expr.pylos", 1171);
pyt_8 * v49 = ((*a0)).f_src;
pyt_7 * v50 = v29;
py_nonnull(v50, "compiler/expr.pylos", 1171);
pyt_7 * v51 = ((*v50)).f_a;
py_nonnull(v51, "compiler/expr.pylos", 1171);
int64_t v52 = ((*v51)).f_at;
pyt_7 * v53 = v29;
py_nonnull(v53, "compiler/expr.pylos", 1171);
py_str v54 = ((*v53)).f_name;
py_str v55 = pyf_cat3(v1, ((py_str){(const uint8_t *)"duplicate field '", 17}), v54, ((py_str){(const uint8_t *)"'", 1}));
pyf_reject(v49, v52, v55);
}
py_nonnull(v36, "compiler/expr.pylos", 1173);
int64_t v56 = py_index(((*v36)).f_index, (v28).len, "compiler/expr.pylos", 1173);
(v28).data[v56] = UINT64_C(1);
pyt_7 * v57 = v29;
py_nonnull(v57, "compiler/expr.pylos", 1174);
pyt_7 * v58 = ((*v57)).f_a;
py_nonnull(v36, "compiler/expr.pylos", 1174);
pyt_24 * v59 = ((*v36)).f_ty;
pyt_18 v60 = pyf_value(a0, v58, v59);
pyt_7 * v61 = v29;
py_nonnull(v61, "compiler/expr.pylos", 1175);
py_str v62 = ((*v61)).f_name;
py_str v63 = pyf_cat3(v1, (v20).f_code, ((py_str){(const uint8_t *)".f_", 3}), v62);
py_str v64 = pyf_cat4(v1, v63, ((py_str){(const uint8_t *)" = ", 3}), (v60).f_code, ((py_str){(const uint8_t *)";", 1}));
pyf_line(a0, v64);
pyt_7 * v65 = v29;
py_nonnull(v65, "compiler/expr.pylos", 1177);
v29 = ((*v65)).f_next;
}
pyt_28 * v66 = v4;
py_nonnull(v66, "compiler/expr.pylos", 1179);
pyt_24 * v67 = ((*v66)).f_ty;
py_nonnull(v67, "compiler/expr.pylos", 1179);
pyt_26 * v68 = ((*v67)).f_fields;
for (;;) {
pyt_26 * v69 = v68;
bool v70 = (v69) != (((pyt_26 *)NULL));
if (!(v70)) break;
pyt_26 * v71 = v68;
py_nonnull(v71, "compiler/expr.pylos", 1181);
int64_t v72 = py_index(((*v71)).f_index, (v28).len, "compiler/expr.pylos", 1181);
uint8_t v73 = (v28).data[v72];
bool v74 = (v73) == (UINT64_C(0));
if (v74) {
py_nonnull(a0, "compiler/expr.pylos", 1182);
pyt_8 * v75 = ((*a0)).f_src;
py_nonnull(a1, "compiler/expr.pylos", 1182);
int64_t v76 = ((*a1)).f_at;
pyt_26 * v77 = v68;
py_nonnull(v77, "compiler/expr.pylos", 1182);
py_str v78 = ((*v77)).f_name;
py_nonnull(a1, "compiler/expr.pylos", 1182);
py_str v79 = ((*a1)).f_name;
py_str v80 = pyf_cat4(v1, ((py_str){(const uint8_t *)"missing field '", 15}), v78, ((py_str){(const uint8_t *)"' for ", 6}), v79);
pyf_reject(v75, v76, v80);
}
pyt_26 * v81 = v68;
py_nonnull(v81, "compiler/expr.pylos", 1184);
v68 = ((*v81)).f_next;
}
return v20;
}

static bool pyf_expr_pattern(pyt_37 a0, py_str a1) {
uint64_t v1 = UINT64_C(0);
for (int64_t v2 = 0; v2 < (a1).len; ++v2) {
uint8_t v3 = (a1).data[v2];
uint64_t v4 = v1;
uint64_t v5 = (uint64_t)(((uint64_t)(v4) * (uint64_t)(UINT64_C(31))));
uint64_t v6 = ((uint64_t)(v3));
uint64_t v7 = (uint64_t)(((uint64_t)(v5) + (uint64_t)(v6)));
v1 = v7;
}
uint64_t v8 = v1;
int64_t v9 = (a0).len;
uint64_t v10 = ((uint64_t)(v9));
uint64_t v11 = v10;
if (v11 == 0) py_fail("compiler/expr.pylos", 1196, "division by zero");
uint64_t v12 = (uint64_t)((v8) % v11);
int64_t v13 = ((int64_t)(v12));
for (;;) {
int64_t v14 = py_index(v13, (a0).len, "compiler/expr.pylos", 1197);
py_str v15 = (a0).data[v14];
int64_t v16 = (v15).len;
bool v17 = (v16) > (INT64_C(0));
if (!(v17)) break;
int64_t v18 = py_index(v13, (a0).len, "compiler/expr.pylos", 1198);
py_str v19 = (a0).data[v18];
bool v20 = py_str_eq(v19, a1);
if (v20) {
return false;
}
int64_t v21 = v13;
int64_t v22 = (int64_t)(((uint64_t)(v21) + (uint64_t)(INT64_C(1))));
int64_t v23 = (a0).len;
int64_t v24 = v23;
if (v24 == 0) py_fail("compiler/expr.pylos", 1201, "division by zero");
if ((v22) == INT64_MIN && v24 == -1) py_fail("compiler/expr.pylos", 1201, "integer division overflow");
int64_t v25 = (int64_t)((v22) % v24);
v13 = v25;
}
int64_t v26 = py_index(v13, (a0).len, "compiler/expr.pylos", 1203);
(a0).data[v26] = a1;
return true;
}

static pyt_17 pyf_match_cases(pyt_22 * a0, pyt_7 * a1) {
py_nonnull(a1, "compiler/expr.pylos", 1215);
pyt_7 * v1 = ((*a1)).f_b;
int64_t v2 = pyf_expr_count(v1);
int64_t v3 = (int64_t)(((uint64_t)(INT64_C(2)) * (uint64_t)(v2)));
int64_t v4 = (int64_t)(((uint64_t)(v3) + (uint64_t)(INT64_C(1))));
py_nonnull(a0, "compiler/expr.pylos", 1216);
pyt_10 * v5 = ((*a0)).f_mem;
int64_t v6 = (int64_t)(((uint64_t)(((int64_t)sizeof(py_str))) * (uint64_t)(v4)));
uint8_t * v7 = pyf_take(v5, v6);
py_str * v8 = ((py_str *)(v7));
if (v4 < 0 || (v4 && !(v8))) py_fail("compiler/expr.pylos", 1216, "invalid view");
pyt_37 v9 = (pyt_37){v8, v4};
pyt_17 v10 = {0};
v10.f_seen = v9;
v10.f_covered = INT64_C(0);
v10.f_wildcard = false;
return v10;
}

static void pyf_match_arm(pyt_22 * a0, pyt_18 a1, pyt_7 * a2, pyt_17 * a3) {
py_nonnull(a3, "compiler/expr.pylos", 1222);
if (((*a3)).f_wildcard) {
py_nonnull(a0, "compiler/expr.pylos", 1223);
pyt_8 * v1 = ((*a0)).f_src;
py_nonnull(a2, "compiler/expr.pylos", 1223);
int64_t v2 = ((*a2)).f_at;
pyf_reject(v1, v2, ((py_str){(const uint8_t *)"unreachable arm after '_'", 25}));
}
py_nonnull(a2, "compiler/expr.pylos", 1225);
pyt_7 * v3 = ((*a2)).f_a;
bool v4 = (v3) == (((pyt_7 *)NULL));
if (v4) {
py_nonnull(a3, "compiler/expr.pylos", 1226);
((*a3)).f_wildcard = true;
pyf_line(a0, ((py_str){(const uint8_t *)"{", 1}));
return;
}
py_nonnull(a2, "compiler/expr.pylos", 1230);
pyt_7 * v5 = ((*a2)).f_a;
pyt_18 v6 = pyf_value(a0, v5, (a1).f_ty);
bool v7 = ((v6).f_storage) == (0);
bool v8 = v7;
if (!v8) {
bool v9 = ((v6).f_storage) == (1);
v8 = v9;
}
if (v8) {
py_nonnull(a3, "compiler/expr.pylos", 1232);
pyt_37 v10 = ((*a3)).f_seen;
bool v11 = pyf_expr_pattern(v10, (v6).f_code);
bool v12 = ((bool)!(v11));
if (v12) {
py_nonnull(a0, "compiler/expr.pylos", 1233);
pyt_8 * v13 = ((*a0)).f_src;
py_nonnull(a2, "compiler/expr.pylos", 1233);
pyt_7 * v14 = ((*a2)).f_a;
py_nonnull(v14, "compiler/expr.pylos", 1233);
int64_t v15 = ((*v14)).f_at;
pyf_reject(v13, v15, ((py_str){(const uint8_t *)"duplicate match pattern", 23}));
}
bool v16 = ((v6).f_storage) == (1);
if (v16) {
py_nonnull(a3, "compiler/expr.pylos", 1236);
int64_t v17 = ((*a3)).f_covered;
int64_t v18 = (int64_t)(((uint64_t)(v17) + (uint64_t)(INT64_C(1))));
((*a3)).f_covered = v18;
}
}
py_nonnull(a2, "compiler/expr.pylos", 1239);
pyt_7 * v19 = ((*a2)).f_a;
py_nonnull(v19, "compiler/expr.pylos", 1239);
int64_t v20 = ((*v19)).f_at;
pyt_18 v21 = pyf_binary(a0, v20, ((py_str){(const uint8_t *)"==", 2}), a1, v6);
py_nonnull(a0, "compiler/expr.pylos", 1240);
pyt_10 * v22 = ((*a0)).f_mem;
py_str v23 = pyf_cat3(v22, ((py_str){(const uint8_t *)"if (", 4}), (v21).f_code, ((py_str){(const uint8_t *)") {", 3}));
pyf_line(a0, v23);
}

static void pyf_match_end(pyt_22 * a0, pyt_7 * a1, pyt_24 * a2, pyt_17 a3) {
py_nonnull(a1, "compiler/expr.pylos", 1244);
pyt_7 * v1 = ((*a1)).f_b;
bool v2 = (v1) == (((pyt_7 *)NULL));
if (v2) {
py_nonnull(a0, "compiler/expr.pylos", 1245);
pyt_8 * v3 = ((*a0)).f_src;
py_nonnull(a1, "compiler/expr.pylos", 1245);
int64_t v4 = ((*a1)).f_at;
pyf_reject(v3, v4, ((py_str){(const uint8_t *)"empty match", 11}));
}
if ((a3).f_wildcard) {
return;
}
py_nonnull(a2, "compiler/expr.pylos", 1250);
int32_t v5 = ((*a2)).f_kind;
bool v6 = (v5) == (1);
bool v7 = v6;
if (v7) {
bool v8 = ((a3).f_covered) == (INT64_C(2));
v7 = v8;
}
bool v9 = v7;
if (!v9) {
py_nonnull(a2, "compiler/expr.pylos", 1250);
int32_t v10 = ((*a2)).f_kind;
bool v11 = (v10) == (7);
bool v12 = v11;
if (v12) {
py_nonnull(a2, "compiler/expr.pylos", 1250);
bool v13 = ((a3).f_covered) == (((*a2)).f_count);
v12 = v13;
}
v9 = v12;
}
bool v14 = ((bool)!(v9));
if (v14) {
py_nonnull(a0, "compiler/expr.pylos", 1251);
pyt_8 * v15 = ((*a0)).f_src;
py_nonnull(a1, "compiler/expr.pylos", 1251);
int64_t v16 = ((*a1)).f_at;
pyf_reject(v15, v16, ((py_str){(const uint8_t *)"non-exhaustive match, add a '_ => ...' arm", 42}));
}
py_nonnull(a0, "compiler/expr.pylos", 1253);
pyt_10 * v17 = ((*a0)).f_mem;
py_nonnull(a1, "compiler/expr.pylos", 1253);
int64_t v18 = ((*a1)).f_at;
py_str v19 = pyf_loc(a0, v18);
py_str v20 = pyf_cat3(v17, ((py_str){(const uint8_t *)"py_fail(", 8}), v19, ((py_str){(const uint8_t *)", \"invalid match value\");", 25}));
pyf_line(a0, v20);
}

static pyt_18 pyf_expr_match(pyt_22 * a0, pyt_7 * a1, pyt_24 * a2) {
py_nonnull(a0, "compiler/expr.pylos", 1257);
pyt_10 * v1 = ((*a0)).f_mem;
py_nonnull(a1, "compiler/expr.pylos", 1258);
pyt_7 * v2 = ((*a1)).f_a;
pyt_18 v3 = pyf_value(a0, v2, ((pyt_24 *)NULL));
pyt_18 v4 = pyf_freeze(a0, v3);
pyt_17 v5 = pyf_match_cases(a0, a1);
py_str v6 = pyf_fresh(a0);
pyt_24 * v7 = a2;
pyt_24 * v8 = v7;
bool v9 = (v8) == (((pyt_24 *)NULL));
if (v9) {
pyt_24 * v10 = pyf_known_type(a0, a1);
v7 = v10;
}
py_nonnull(a0, "compiler/expr.pylos", 1265);
pyt_12 v11 = ((*a0)).f_out;
py_nonnull(a0, "compiler/expr.pylos", 1266);
pyt_12 v12 = pyf_buffer(v1);
((*a0)).f_out = v12;
pyf_line(a0, ((py_str){(const uint8_t *)"do {", 4}));
py_nonnull(a1, "compiler/expr.pylos", 1270);
pyt_7 * v13 = ((*a1)).f_b;
int32_t v14 = 1;
for (;;) {
pyt_7 * v15 = v13;
bool v16 = (v15) != (((pyt_7 *)NULL));
if (!(v16)) break;
pyt_7 * v17 = v13;
pyf_match_arm(a0, v4, v17, (&(v5)));
pyt_7 * v18 = v13;
py_nonnull(v18, "compiler/expr.pylos", 1274);
pyt_7 * v19 = ((*v18)).f_b;
pyt_24 * v20 = v7;
pyt_18 v21 = pyf_value(a0, v19, v20);
bool v22 = ((v21).f_origin) == (2);
if (v22) {
v14 = 2;
}
bool v23 = ((v21).f_origin) == (0);
bool v24 = v23;
if (v24) {
int32_t v25 = v14;
bool v26 = (v25) != (2);
v24 = v26;
}
if (v24) {
v14 = 0;
}
v7 = (v21).f_ty;
py_str v27 = pyf_cat4(v1, v6, ((py_str){(const uint8_t *)" = ", 3}), (v21).f_code, ((py_str){(const uint8_t *)";", 1}));
pyf_line(a0, v27);
pyf_line(a0, ((py_str){(const uint8_t *)"break;", 6}));
pyf_line(a0, ((py_str){(const uint8_t *)"}", 1}));
pyt_7 * v28 = v13;
py_nonnull(v28, "compiler/expr.pylos", 1285);
v13 = ((*v28)).f_next;
}
pyt_17 v29 = v5;
pyf_match_end(a0, a1, (v4).f_ty, v29);
pyf_line(a0, ((py_str){(const uint8_t *)"} while (0);", 12}));
py_nonnull(a0, "compiler/expr.pylos", 1289);
py_str v30 = pyf_content((&(((*a0)).f_out)));
py_nonnull(a0, "compiler/expr.pylos", 1290);
((*a0)).f_out = v11;
pyt_24 * v31 = v7;
py_nonnull(v31, "compiler/expr.pylos", 1291);
py_str v32 = ((*v31)).f_c;
py_str v33 = pyf_cat4(v1, v32, ((py_str){(const uint8_t *)" ", 1}), v6, ((py_str){(const uint8_t *)";", 1}));
pyf_line(a0, v33);
py_nonnull(a0, "compiler/expr.pylos", 1292);
if (((*a0)).f_emit) {
py_nonnull(a0, "compiler/expr.pylos", 1293);
pyf_put((&(((*a0)).f_out)), v30);
}
pyt_24 * v34 = v7;
pyt_18 v35 = pyf_temporary(v34, v6);
(v35).f_origin = v14;
pyt_18 v36 = v35;
return v36;
}

static void pyf_enter(pyt_22 * a0, bool a1) {
py_nonnull(a0, "compiler/body.pylos", 71);
pyt_10 * v1 = ((*a0)).f_mem;
uint8_t * v2 = pyf_take(v1, ((int64_t)sizeof(pyt_21)));
pyt_21 * v3 = ((pyt_21 *)(v2));
py_nonnull(v3, "compiler/body.pylos", 72);
py_nonnull(a0, "compiler/body.pylos", 72);
((*v3)).f_prev = ((*a0)).f_scope;
py_nonnull(v3, "compiler/body.pylos", 73);
((*v3)).f_loop = a1;
py_nonnull(a0, "compiler/body.pylos", 74);
((*a0)).f_scope = v3;
}

static pyt_22 * pyf_new_body(pyt_10 * a0, pyt_29 * a1, pyt_8 * a2, pyt_24 * a3) {
uint8_t * v1 = pyf_take(a0, ((int64_t)sizeof(pyt_22)));
pyt_22 * v2 = ((pyt_22 *)(v1));
py_nonnull(v2, "compiler/body.pylos", 79);
((*v2)).f_mem = a0;
py_nonnull(v2, "compiler/body.pylos", 80);
((*v2)).f_p = a1;
py_nonnull(a1, "compiler/body.pylos", 81);
int64_t v3 = ((*a1)).f_body_id;
int64_t v4 = (int64_t)(((uint64_t)(v3) + (uint64_t)(INT64_C(1))));
((*a1)).f_body_id = v4;
py_nonnull(v2, "compiler/body.pylos", 82);
py_nonnull(a1, "compiler/body.pylos", 82);
((*v2)).f_id = ((*a1)).f_body_id;
py_nonnull(v2, "compiler/body.pylos", 83);
((*v2)).f_src = a2;
py_nonnull(v2, "compiler/body.pylos", 84);
((*v2)).f_ret = a3;
py_nonnull(v2, "compiler/body.pylos", 85);
pyt_12 v5 = pyf_buffer(a0);
((*v2)).f_out = v5;
py_nonnull(v2, "compiler/body.pylos", 86);
pyt_12 v6 = pyf_buffer(a0);
((*v2)).f_storage = v6;
py_nonnull(v2, "compiler/body.pylos", 87);
py_nonnull(a1, "compiler/body.pylos", 87);
bool v7 = ((bool)!(((*a1)).f_checking));
((*v2)).f_emit = v7;
pyf_enter(v2, false);
return v2;
}

static pyt_18 pyf_plain(pyt_24 * a0, py_str a1) {
pyt_18 v1 = {0};
v1.f_ty = a0;
v1.f_code = a1;
v1.f_storage = 0;
v1.f_origin = 0;
return v1;
}

static pyt_18 pyf_discriminant(pyt_24 * a0, py_str a1) {
pyt_18 v1 = {0};
v1.f_ty = a0;
v1.f_code = a1;
v1.f_storage = 1;
v1.f_origin = 0;
return v1;
}

static pyt_18 pyf_temporary(pyt_24 * a0, py_str a1) {
pyt_18 v1 = {0};
v1.f_ty = a0;
v1.f_code = a1;
v1.f_storage = 2;
v1.f_origin = 0;
return v1;
}

static bool pyf_writable(pyt_18 a0) {
bool v1 = ((a0).f_storage) == (4);
bool v2 = v1;
if (!v2) {
bool v3 = ((a0).f_storage) == (5);
v2 = v3;
}
return v2;
}

static void pyf_link_binding(pyt_38 a0, pyt_19 * a1) {
py_nonnull(a1, "compiler/body.pylos", 109);
py_str v1 = ((*a1)).f_name;
int64_t v2 = (a0).len;
int64_t v3 = pyf_bucket(v1, v2);
py_nonnull(a1, "compiler/body.pylos", 110);
int64_t v4 = py_index(v3, (a0).len, "compiler/body.pylos", 110);
((*a1)).f_next = (a0).data[v4];
int64_t v5 = py_index(v3, (a0).len, "compiler/body.pylos", 111);
(a0).data[v5] = a1;
}

static void pyf_bind(pyt_22 * a0, py_str a1, pyt_18 a2) {
pyf_bind_fixed(a0, a1, a2, ((py_str){NULL, 0}));
}

static void pyf_bind_fixed(pyt_22 * a0, py_str a1, pyt_18 a2, py_str a3) {
py_nonnull(a0, "compiler/body.pylos", 119);
pyt_21 * v1 = ((*a0)).f_scope;
py_nonnull(v1, "compiler/body.pylos", 120);
int64_t v2 = ((*v1)).f_count;
py_nonnull(v1, "compiler/body.pylos", 120);
pyt_38 v3 = ((*v1)).f_bindings;
int64_t v4 = (v3).len;
bool v5 = (v2) == (v4);
if (v5) {
py_nonnull(v1, "compiler/body.pylos", 121);
int64_t v6 = ((*v1)).f_count;
int64_t v7 = (int64_t)(((uint64_t)(v6) * (uint64_t)(INT64_C(2))));
int64_t v8 = v7;
bool v9 = (v8) == (INT64_C(0));
if (v9) {
v7 = INT64_C(8);
}
py_nonnull(a0, "compiler/body.pylos", 125);
pyt_10 * v10 = ((*a0)).f_mem;
int64_t v11 = v7;
int64_t v12 = (int64_t)(((uint64_t)(v11) * (uint64_t)(((int64_t)sizeof(pyt_19 *)))));
uint8_t * v13 = pyf_take(v10, v12);
pyt_19 * * v14 = ((pyt_19 * *)(v13));
int64_t v15 = v7;
if (v15 < 0 || (v15 && !(v14))) py_fail("compiler/body.pylos", 125, "invalid view");
pyt_38 v16 = (pyt_38){v14, v15};
py_nonnull(v1, "compiler/body.pylos", 126);
pyt_38 v17 = ((*v1)).f_bindings;
for (int64_t v18 = 0; v18 < (v17).len; ++v18) {
pyt_19 * v19 = (v17).data[v18];
pyt_19 * v20 = v19;
for (;;) {
pyt_19 * v21 = v20;
bool v22 = (v21) != (((pyt_19 *)NULL));
if (!(v22)) break;
pyt_19 * v23 = v20;
py_nonnull(v23, "compiler/body.pylos", 129);
pyt_19 * v24 = ((*v23)).f_next;
pyt_19 * v25 = v20;
pyf_link_binding(v16, v25);
v20 = v24;
}
}
py_nonnull(v1, "compiler/body.pylos", 134);
((*v1)).f_bindings = v16;
}
py_nonnull(a0, "compiler/body.pylos", 136);
pyt_10 * v26 = ((*a0)).f_mem;
uint8_t * v27 = pyf_take(v26, ((int64_t)sizeof(pyt_19)));
pyt_19 * v28 = ((pyt_19 *)(v27));
py_nonnull(v28, "compiler/body.pylos", 137);
((*v28)).f_name = a1;
py_nonnull(v28, "compiler/body.pylos", 138);
((*v28)).f_v = a2;
py_nonnull(v28, "compiler/body.pylos", 139);
((*v28)).f_advice = a3;
py_nonnull(v1, "compiler/body.pylos", 140);
pyt_38 v29 = ((*v1)).f_bindings;
pyf_link_binding(v29, v28);
py_nonnull(v1, "compiler/body.pylos", 141);
int64_t v30 = ((*v1)).f_count;
int64_t v31 = (int64_t)(((uint64_t)(v30) + (uint64_t)(INT64_C(1))));
((*v1)).f_count = v31;
}

static pyt_19 * pyf_local(pyt_21 * a0, py_str a1) {
py_nonnull(a0, "compiler/body.pylos", 145);
int64_t v1 = ((*a0)).f_count;
bool v2 = (v1) == (INT64_C(0));
if (v2) {
return ((pyt_19 *)NULL);
}
py_nonnull(a0, "compiler/body.pylos", 148);
pyt_38 v3 = ((*a0)).f_bindings;
py_nonnull(a0, "compiler/body.pylos", 148);
pyt_38 v4 = ((*a0)).f_bindings;
int64_t v5 = (v4).len;
int64_t v6 = pyf_bucket(a1, v5);
int64_t v7 = py_index(v6, (v3).len, "compiler/body.pylos", 148);
pyt_19 * v8 = (v3).data[v7];
for (;;) {
pyt_19 * v9 = v8;
bool v10 = (v9) != (((pyt_19 *)NULL));
bool v11 = v10;
if (v11) {
pyt_19 * v12 = v8;
py_nonnull(v12, "compiler/body.pylos", 149);
py_str v13 = ((*v12)).f_name;
bool v14 = !py_str_eq(v13, a1);
v11 = v14;
}
if (!(v11)) break;
pyt_19 * v15 = v8;
py_nonnull(v15, "compiler/body.pylos", 150);
v8 = ((*v15)).f_next;
}
pyt_19 * v16 = v8;
return v16;
}

static void pyf_need_mutable(pyt_22 * a0, int64_t a1, pyt_7 * a2, py_str a3) {
pyt_7 * v1 = a2;
for (;;) {
pyt_7 * v2 = v1;
py_nonnull(v2, "compiler/body.pylos", 159);
int32_t v3 = ((*v2)).f_kind;
bool v4 = (v3) == (37);
bool v5 = v4;
if (!v5) {
pyt_7 * v6 = v1;
py_nonnull(v6, "compiler/body.pylos", 159);
int32_t v7 = ((*v6)).f_kind;
bool v8 = (v7) == (38);
v5 = v8;
}
bool v9 = v5;
if (!v9) {
pyt_7 * v10 = v1;
py_nonnull(v10, "compiler/body.pylos", 159);
int32_t v11 = ((*v10)).f_kind;
bool v12 = (v11) == (39);
v9 = v12;
}
if (!(v9)) break;
pyt_7 * v13 = v1;
py_nonnull(v13, "compiler/body.pylos", 160);
v1 = ((*v13)).f_a;
}
py_nonnull(a2, "compiler/body.pylos", 162);
int32_t v14 = ((*a2)).f_kind;
bool v15 = (v14) == (38);
if (v15) {
py_nonnull(a2, "compiler/body.pylos", 163);
pyt_7 * v16 = ((*a2)).f_a;
pyt_24 * v17 = pyf_known_type(a0, v16);
bool v18 = (v17) != (((pyt_24 *)NULL));
bool v19 = v18;
if (v19) {
py_nonnull(v17, "compiler/body.pylos", 164);
int32_t v20 = ((*v17)).f_kind;
bool v21 = (v20) == (2);
v19 = v21;
}
if (v19) {
py_nonnull(a0, "compiler/body.pylos", 165);
pyt_8 * v22 = ((*a0)).f_src;
pyf_reject(v22, a1, ((py_str){(const uint8_t *)"a str is read-only. Copy it into bytes from alloc, or build a new one with Builder from std/text", 96}));
}
}
py_str v23 = ((py_str){(const uint8_t *)"Declare it with var", 19});
py_nonnull(a0, "compiler/body.pylos", 169);
pyt_21 * v24 = ((*a0)).f_scope;
for (;;) {
pyt_7 * v25 = v1;
py_nonnull(v25, "compiler/body.pylos", 170);
int32_t v26 = ((*v25)).f_kind;
bool v27 = (v26) == (32);
bool v28 = v27;
if (v28) {
pyt_21 * v29 = v24;
bool v30 = (v29) != (((pyt_21 *)NULL));
v28 = v30;
}
if (!(v28)) break;
pyt_21 * v31 = v24;
pyt_7 * v32 = v1;
py_nonnull(v32, "compiler/body.pylos", 171);
py_str v33 = ((*v32)).f_name;
pyt_19 * v34 = pyf_local(v31, v33);
bool v35 = (v34) != (((pyt_19 *)NULL));
if (v35) {
py_nonnull(v34, "compiler/body.pylos", 173);
py_str v36 = ((*v34)).f_advice;
bool v37 = !py_str_eq(v36, ((py_str){NULL, 0}));
if (v37) {
py_nonnull(a0, "compiler/body.pylos", 174);
pyt_10 * v38 = ((*a0)).f_mem;
pyt_7 * v39 = v1;
py_nonnull(v39, "compiler/body.pylos", 174);
py_str v40 = ((*v39)).f_name;
py_nonnull(v34, "compiler/body.pylos", 174);
py_str v41 = ((*v34)).f_advice;
py_str v42 = pyf_cat4(v38, ((py_str){(const uint8_t *)"'", 1}), v40, ((py_str){(const uint8_t *)"' is ", 5}), v41);
v23 = v42;
}
break;
}
pyt_21 * v43 = v24;
py_nonnull(v43, "compiler/body.pylos", 178);
v24 = ((*v43)).f_prev;
}
py_nonnull(a0, "compiler/body.pylos", 180);
pyt_8 * v44 = ((*a0)).f_src;
py_nonnull(a0, "compiler/body.pylos", 180);
pyt_10 * v45 = ((*a0)).f_mem;
py_str v46 = v23;
py_str v47 = pyf_cat4(v45, a3, ((py_str){(const uint8_t *)" requires a mutable place. ", 27}), v46, ((py_str){NULL, 0}));
pyf_reject(v44, a1, v47);
}

static pyt_18 pyf_lookup(pyt_22 * a0, py_str a1) {
py_nonnull(a0, "compiler/body.pylos", 184);
pyt_21 * v1 = ((*a0)).f_scope;
for (;;) {
pyt_21 * v2 = v1;
bool v3 = (v2) != (((pyt_21 *)NULL));
if (!(v3)) break;
pyt_21 * v4 = v1;
pyt_19 * v5 = pyf_local(v4, a1);
bool v6 = (v5) != (((pyt_19 *)NULL));
if (v6) {
py_nonnull(v5, "compiler/body.pylos", 188);
pyt_18 v7 = ((*v5)).f_v;
return v7;
}
pyt_21 * v8 = v1;
py_nonnull(v8, "compiler/body.pylos", 190);
v1 = ((*v8)).f_prev;
}
py_nonnull(a0, "compiler/body.pylos", 192);
pyt_29 * v9 = ((*a0)).f_p;
pyt_28 * v10 = pyf_global(v9, a1);
bool v11 = (v10) != (((pyt_28 *)NULL));
bool v12 = v11;
if (v12) {
py_nonnull(v10, "compiler/body.pylos", 193);
pyt_7 * v13 = ((*v10)).f_n;
py_nonnull(v13, "compiler/body.pylos", 193);
int32_t v14 = ((*v13)).f_kind;
bool v15 = (v14) == (7);
v12 = v15;
}
bool v16 = v12;
if (v16) {
py_nonnull(v10, "compiler/body.pylos", 193);
pyt_24 * v17 = ((*v10)).f_ty;
bool v18 = (v17) != (((pyt_24 *)NULL));
v16 = v18;
}
if (v16) {
py_nonnull(v10, "compiler/body.pylos", 194);
pyt_24 * v19 = ((*v10)).f_ty;
py_nonnull(a0, "compiler/body.pylos", 194);
pyt_10 * v20 = ((*a0)).f_mem;
py_str v21 = pyf_cat(v20, ((py_str){(const uint8_t *)"pyc_", 4}), a1);
pyt_18 v22 = pyf_plain(v19, v21);
(v22).f_storage = 3;
py_nonnull(v10, "compiler/body.pylos", 196);
pyt_24 * v23 = ((*v10)).f_ty;
py_nonnull(a0, "compiler/body.pylos", 196);
pyt_29 * v24 = ((*a0)).f_p;
py_nonnull(v24, "compiler/body.pylos", 196);
bool v25 = (v23) == (((*v24)).f_str_ty);
if (v25) {
(v22).f_origin = 1;
}
pyt_18 v26 = v22;
return v26;
}
pyt_18 v27 = pyf_plain(((pyt_24 *)NULL), ((py_str){NULL, 0}));
return v27;
}

static int64_t pyf_name_distance(py_str a0, py_str a1) {
int64_t v1 = INT64_C(32);
int64_t v2 = (a0).len;
bool v3 = (v2) >= (v1);
bool v4 = v3;
if (!v4) {
int64_t v5 = (a1).len;
bool v6 = (v5) >= (v1);
v4 = v6;
}
if (v4) {
return v1;
}
pyt_48 v7;
for (int64_t v8 = 0; v8 < 32; ++v8) v7.data[v8] = INT64_C(0);
pyt_48 v9;
for (int64_t v10 = 0; v10 < 32; ++v10) v9.data[v10] = INT64_C(0);
pyt_48 v11;
for (int64_t v12 = 0; v12 < 32; ++v12) v11.data[v12] = INT64_C(0);
int64_t v13 = (a1).len;
bool v15 = INT64_C(0) <= v13;
for (int64_t v14 = INT64_C(0); v15; v15 = v14 != v13, v14 += v15) {
int64_t v16 = py_index(v14, 32, "compiler/body.pylos", 214);
(v9).data[v16] = v14;
}
int64_t v17 = (a0).len;
bool v19 = INT64_C(1) <= v17;
for (int64_t v18 = INT64_C(1); v19; v19 = v18 != v17, v18 += v19) {
int64_t v20 = py_index(INT64_C(0), 32, "compiler/body.pylos", 217);
(v11).data[v20] = v18;
int64_t v21 = (a1).len;
bool v23 = INT64_C(1) <= v21;
for (int64_t v22 = INT64_C(1); v23; v23 = v22 != v21, v22 += v23) {
int64_t v24 = (int64_t)(((uint64_t)(v22) - (uint64_t)(INT64_C(1))));
int64_t v25 = py_index(v24, 32, "compiler/body.pylos", 219);
int64_t v26 = (v9).data[v25];
int64_t v27 = (int64_t)(((uint64_t)(v18) - (uint64_t)(INT64_C(1))));
int64_t v28 = py_index(v27, (a0).len, "compiler/body.pylos", 220);
uint8_t v29 = (a0).data[v28];
int64_t v30 = (int64_t)(((uint64_t)(v22) - (uint64_t)(INT64_C(1))));
int64_t v31 = py_index(v30, (a1).len, "compiler/body.pylos", 220);
uint8_t v32 = (a1).data[v31];
bool v33 = (v29) != (v32);
if (v33) {
int64_t v34 = v26;
int64_t v35 = (int64_t)(((uint64_t)(v34) + (uint64_t)(INT64_C(1))));
v26 = v35;
}
int64_t v36 = py_index(v22, 32, "compiler/body.pylos", 223);
int64_t v37 = (v9).data[v36];
int64_t v38 = (int64_t)(((uint64_t)(v37) + (uint64_t)(INT64_C(1))));
bool v39 = (v38) < (v26);
if (v39) {
int64_t v40 = py_index(v22, 32, "compiler/body.pylos", 224);
int64_t v41 = (v9).data[v40];
int64_t v42 = (int64_t)(((uint64_t)(v41) + (uint64_t)(INT64_C(1))));
v26 = v42;
}
int64_t v43 = (int64_t)(((uint64_t)(v22) - (uint64_t)(INT64_C(1))));
int64_t v44 = py_index(v43, 32, "compiler/body.pylos", 226);
int64_t v45 = (v11).data[v44];
int64_t v46 = (int64_t)(((uint64_t)(v45) + (uint64_t)(INT64_C(1))));
bool v47 = (v46) < (v26);
if (v47) {
int64_t v48 = (int64_t)(((uint64_t)(v22) - (uint64_t)(INT64_C(1))));
int64_t v49 = py_index(v48, 32, "compiler/body.pylos", 227);
int64_t v50 = (v11).data[v49];
int64_t v51 = (int64_t)(((uint64_t)(v50) + (uint64_t)(INT64_C(1))));
v26 = v51;
}
bool v52 = (v18) > (INT64_C(1));
bool v53 = v52;
if (v53) {
bool v54 = (v22) > (INT64_C(1));
v53 = v54;
}
bool v55 = v53;
if (v55) {
int64_t v56 = (int64_t)(((uint64_t)(v18) - (uint64_t)(INT64_C(1))));
int64_t v57 = py_index(v56, (a0).len, "compiler/body.pylos", 229);
uint8_t v58 = (a0).data[v57];
int64_t v59 = (int64_t)(((uint64_t)(v22) - (uint64_t)(INT64_C(2))));
int64_t v60 = py_index(v59, (a1).len, "compiler/body.pylos", 229);
uint8_t v61 = (a1).data[v60];
bool v62 = (v58) == (v61);
v55 = v62;
}
bool v63 = v55;
if (v63) {
int64_t v64 = (int64_t)(((uint64_t)(v18) - (uint64_t)(INT64_C(2))));
int64_t v65 = py_index(v64, (a0).len, "compiler/body.pylos", 229);
uint8_t v66 = (a0).data[v65];
int64_t v67 = (int64_t)(((uint64_t)(v22) - (uint64_t)(INT64_C(1))));
int64_t v68 = py_index(v67, (a1).len, "compiler/body.pylos", 229);
uint8_t v69 = (a1).data[v68];
bool v70 = (v66) == (v69);
v63 = v70;
}
bool v71 = v63;
if (v71) {
int64_t v72 = (int64_t)(((uint64_t)(v22) - (uint64_t)(INT64_C(2))));
int64_t v73 = py_index(v72, 32, "compiler/body.pylos", 229);
int64_t v74 = (v7).data[v73];
int64_t v75 = (int64_t)(((uint64_t)(v74) + (uint64_t)(INT64_C(1))));
bool v76 = (v75) < (v26);
v71 = v76;
}
if (v71) {
int64_t v77 = (int64_t)(((uint64_t)(v22) - (uint64_t)(INT64_C(2))));
int64_t v78 = py_index(v77, 32, "compiler/body.pylos", 230);
int64_t v79 = (v7).data[v78];
int64_t v80 = (int64_t)(((uint64_t)(v79) + (uint64_t)(INT64_C(1))));
v26 = v80;
}
int64_t v81 = py_index(v22, 32, "compiler/body.pylos", 232);
(v11).data[v81] = v26;
}
v7 = v9;
v9 = v11;
}
int64_t v82 = (a1).len;
int64_t v83 = py_index(v82, 32, "compiler/body.pylos", 237);
int64_t v84 = (v9).data[v83];
return v84;
}

static pyt_23 pyf_guess(py_str a0) {
int64_t v1 = (a0).len;
bool v2 = (v1) < (INT64_C(4));
int64_t v3;
do {
bool v4 = (v2) == (true);
if (v4) {
v3 = INT64_C(1);
break;
}
bool v5 = (v2) == (false);
if (v5) {
v3 = INT64_C(2);
break;
}
py_fail("compiler/body.pylos", 248, "invalid match value");
} while (0);
pyt_23 v6 = {0};
v6.f_name = a0;
v6.f_best = ((py_str){NULL, 0});
v6.f_distance = v3;
return v6;
}

static void pyf_consider(pyt_23 * a0, py_str a1) {
py_nonnull(a0, "compiler/body.pylos", 256);
py_str v1 = ((*a0)).f_name;
int64_t v2 = pyf_name_distance(v1, a1);
py_nonnull(a0, "compiler/body.pylos", 257);
bool v3 = (v2) <= (((*a0)).f_distance);
bool v4 = v3;
if (v4) {
py_nonnull(a0, "compiler/body.pylos", 257);
py_str v5 = ((*a0)).f_name;
int64_t v6 = (v5).len;
bool v7 = (v2) < (v6);
v4 = v7;
}
bool v8 = v4;
if (v8) {
py_nonnull(a0, "compiler/body.pylos", 257);
py_str v9 = ((*a0)).f_best;
bool v10 = py_str_eq(v9, ((py_str){NULL, 0}));
bool v11 = v10;
if (!v11) {
py_nonnull(a0, "compiler/body.pylos", 257);
bool v12 = (v2) < (((*a0)).f_distance);
v11 = v12;
}
v8 = v11;
}
if (v8) {
py_nonnull(a0, "compiler/body.pylos", 258);
((*a0)).f_best = a1;
py_nonnull(a0, "compiler/body.pylos", 259);
((*a0)).f_distance = v2;
}
}

static py_str pyf_did_you_mean(pyt_10 * a0, pyt_23 * a1) {
py_nonnull(a1, "compiler/body.pylos", 264);
py_str v1 = ((*a1)).f_best;
bool v2 = py_str_eq(v1, ((py_str){NULL, 0}));
if (v2) {
return ((py_str){NULL, 0});
}
py_nonnull(a1, "compiler/body.pylos", 267);
py_str v3 = ((*a1)).f_best;
py_str v4 = pyf_cat3(a0, ((py_str){(const uint8_t *)", did you mean '", 16}), v3, ((py_str){(const uint8_t *)"'\077", 2}));
return v4;
}

static void pyf_unknown_name(pyt_22 * a0, pyt_7 * a1) {
py_nonnull(a0, "compiler/body.pylos", 271);
pyt_10 * v1 = ((*a0)).f_mem;
py_nonnull(a1, "compiler/body.pylos", 272);
py_str v2 = ((*a1)).f_name;
py_str v3 = pyf_cat3(v1, ((py_str){(const uint8_t *)"unknown name '", 14}), v2, ((py_str){(const uint8_t *)"'", 1}));
py_nonnull(a0, "compiler/body.pylos", 273);
pyt_29 * v4 = ((*a0)).f_p;
py_nonnull(v4, "compiler/body.pylos", 273);
pyt_7 * v5 = ((*v4)).f_script;
for (;;) {
pyt_7 * v6 = v5;
bool v7 = (v6) != (((pyt_7 *)NULL));
bool v8 = v7;
if (v8) {
py_nonnull(a0, "compiler/body.pylos", 274);
bool v9 = ((bool)!(((*a0)).f_script));
v8 = v9;
}
if (!(v8)) break;
pyt_7 * v10 = v5;
py_nonnull(v10, "compiler/body.pylos", 275);
int32_t v11 = ((*v10)).f_kind;
bool v12 = (v11) == (13);
bool v13 = v12;
if (!v13) {
pyt_7 * v14 = v5;
py_nonnull(v14, "compiler/body.pylos", 275);
int32_t v15 = ((*v14)).f_kind;
bool v16 = (v15) == (14);
v13 = v16;
}
bool v17 = v13;
if (v17) {
pyt_7 * v18 = v5;
py_nonnull(v18, "compiler/body.pylos", 275);
py_str v19 = ((*v18)).f_name;
py_nonnull(a1, "compiler/body.pylos", 275);
bool v20 = py_str_eq(v19, ((*a1)).f_name);
v17 = v20;
}
if (v17) {
py_nonnull(a0, "compiler/body.pylos", 276);
pyt_8 * v21 = ((*a0)).f_src;
py_nonnull(a1, "compiler/body.pylos", 276);
int64_t v22 = ((*a1)).f_at;
py_str v23 = pyf_cat(v1, v3, ((py_str){(const uint8_t *)", a top-level variable is only visible to top-level statements. Pass it as an argument or declare a const", 105}));
pyf_reject(v21, v22, v23);
}
pyt_7 * v24 = v5;
py_nonnull(v24, "compiler/body.pylos", 278);
v5 = ((*v24)).f_next;
}
py_nonnull(a0, "compiler/body.pylos", 280);
pyt_29 * v25 = ((*a0)).f_p;
py_nonnull(a1, "compiler/body.pylos", 280);
py_str v26 = ((*a1)).f_name;
pyt_28 * v27 = pyf_global(v25, v26);
bool v28 = (v27) != (((pyt_28 *)NULL));
bool v29 = v28;
if (v29) {
py_nonnull(v27, "compiler/body.pylos", 281);
pyt_7 * v30 = ((*v27)).f_n;
py_nonnull(v30, "compiler/body.pylos", 281);
int32_t v31 = ((*v30)).f_kind;
bool v32 = (v31) == (1);
v29 = v32;
}
bool v33 = v29;
if (v33) {
py_nonnull(v27, "compiler/body.pylos", 281);
pyt_7 * v34 = ((*v27)).f_n;
py_nonnull(v34, "compiler/body.pylos", 281);
pyt_7 * v35 = ((*v34)).f_d;
bool v36 = (v35) == (((pyt_7 *)NULL));
v33 = v36;
}
if (v33) {
py_nonnull(a0, "compiler/body.pylos", 282);
pyt_8 * v37 = ((*a0)).f_src;
py_nonnull(a1, "compiler/body.pylos", 282);
int64_t v38 = ((*a1)).f_at;
py_nonnull(a1, "compiler/body.pylos", 282);
py_str v39 = ((*a1)).f_name;
py_str v40 = pyf_cat4(v1, v3, ((py_str){(const uint8_t *)", it is a type. Create a value with ", 36}), v39, ((py_str){(const uint8_t *)" { ... }", 8}));
pyf_reject(v37, v38, v40);
}
bool v41 = (v27) != (((pyt_28 *)NULL));
bool v42 = v41;
if (v42) {
py_nonnull(v27, "compiler/body.pylos", 284);
pyt_7 * v43 = ((*v27)).f_n;
py_nonnull(v43, "compiler/body.pylos", 284);
int32_t v44 = ((*v43)).f_kind;
bool v45 = (v44) == (1);
v42 = v45;
}
if (v42) {
py_nonnull(a0, "compiler/body.pylos", 285);
pyt_8 * v46 = ((*a0)).f_src;
py_nonnull(a1, "compiler/body.pylos", 285);
int64_t v47 = ((*a1)).f_at;
py_nonnull(a1, "compiler/body.pylos", 285);
py_str v48 = ((*a1)).f_name;
py_nonnull(a1, "compiler/body.pylos", 285);
py_str v49 = ((*a1)).f_name;
py_str v50 = pyf_cat(v1, v49, ((py_str){(const uint8_t *)".new()", 6}));
py_str v51 = pyf_cat5(v1, v3, ((py_str){(const uint8_t *)", it is a type. Type arguments go on the variable, as in var x ", 63}), v48, ((py_str){(const uint8_t *)"[int] = ", 8}), v50);
pyf_reject(v46, v47, v51);
}
bool v52 = (v27) != (((pyt_28 *)NULL));
bool v53 = v52;
if (v53) {
py_nonnull(v27, "compiler/body.pylos", 287);
pyt_7 * v54 = ((*v27)).f_n;
py_nonnull(v54, "compiler/body.pylos", 287);
int32_t v55 = ((*v54)).f_kind;
bool v56 = (v55) == (5);
v53 = v56;
}
if (v53) {
py_nonnull(a0, "compiler/body.pylos", 288);
pyt_8 * v57 = ((*a0)).f_src;
py_nonnull(a1, "compiler/body.pylos", 288);
int64_t v58 = ((*a1)).f_at;
py_str v59 = pyf_cat(v1, v3, ((py_str){(const uint8_t *)", functions are not values. Call it with parentheses", 52}));
pyf_reject(v57, v58, v59);
}
py_nonnull(a1, "compiler/body.pylos", 290);
py_str v60 = ((*a1)).f_name;
pyt_23 v61 = pyf_guess(v60);
py_nonnull(a0, "compiler/body.pylos", 291);
pyt_21 * v62 = ((*a0)).f_scope;
for (;;) {
pyt_21 * v63 = v62;
bool v64 = (v63) != (((pyt_21 *)NULL));
if (!(v64)) break;
pyt_21 * v65 = v62;
py_nonnull(v65, "compiler/body.pylos", 293);
pyt_38 v66 = ((*v65)).f_bindings;
for (int64_t v67 = 0; v67 < (v66).len; ++v67) {
pyt_19 * v68 = (v66).data[v67];
pyt_19 * v69 = v68;
for (;;) {
pyt_19 * v70 = v69;
bool v71 = (v70) != (((pyt_19 *)NULL));
if (!(v71)) break;
pyt_19 * v72 = v69;
py_nonnull(v72, "compiler/body.pylos", 296);
py_str v73 = ((*v72)).f_name;
pyf_consider((&(v61)), v73);
pyt_19 * v74 = v69;
py_nonnull(v74, "compiler/body.pylos", 297);
v69 = ((*v74)).f_next;
}
}
pyt_21 * v75 = v62;
py_nonnull(v75, "compiler/body.pylos", 300);
v62 = ((*v75)).f_prev;
}
py_nonnull(a0, "compiler/body.pylos", 302);
pyt_29 * v76 = ((*a0)).f_p;
py_nonnull(v76, "compiler/body.pylos", 302);
pyt_28 * v77 = ((*v76)).f_first;
for (;;) {
pyt_28 * v78 = v77;
bool v79 = (v78) != (((pyt_28 *)NULL));
if (!(v79)) break;
pyt_28 * v80 = v77;
py_nonnull(v80, "compiler/body.pylos", 304);
pyt_7 * v81 = ((*v80)).f_n;
py_nonnull(v81, "compiler/body.pylos", 304);
int32_t v82 = ((*v81)).f_kind;
bool v83 = (v82) == (7);
bool v84 = v83;
if (!v84) {
pyt_28 * v85 = v77;
py_nonnull(v85, "compiler/body.pylos", 304);
pyt_7 * v86 = ((*v85)).f_n;
py_nonnull(v86, "compiler/body.pylos", 304);
int32_t v87 = ((*v86)).f_kind;
bool v88 = (v87) == (2);
v84 = v88;
}
if (v84) {
pyt_28 * v89 = v77;
py_nonnull(v89, "compiler/body.pylos", 305);
pyt_7 * v90 = ((*v89)).f_n;
py_nonnull(v90, "compiler/body.pylos", 305);
py_str v91 = ((*v90)).f_name;
pyf_consider((&(v61)), v91);
}
pyt_28 * v92 = v77;
py_nonnull(v92, "compiler/body.pylos", 307);
v77 = ((*v92)).f_next;
}
py_nonnull(a0, "compiler/body.pylos", 309);
pyt_8 * v93 = ((*a0)).f_src;
py_nonnull(a1, "compiler/body.pylos", 309);
int64_t v94 = ((*a1)).f_at;
py_str v95 = pyf_did_you_mean(v1, (&(v61)));
py_str v96 = pyf_cat(v1, v3, v95);
pyf_reject(v93, v94, v96);
}

static py_str pyf_fresh(pyt_22 * a0) {
py_nonnull(a0, "compiler/body.pylos", 313);
int64_t v1 = ((*a0)).f_serial;
int64_t v2 = (int64_t)(((uint64_t)(v1) + (uint64_t)(INT64_C(1))));
((*a0)).f_serial = v2;
py_nonnull(a0, "compiler/body.pylos", 314);
pyt_10 * v3 = ((*a0)).f_mem;
py_nonnull(a0, "compiler/body.pylos", 314);
pyt_10 * v4 = ((*a0)).f_mem;
py_nonnull(a0, "compiler/body.pylos", 314);
int64_t v5 = ((*a0)).f_serial;
py_str v6 = pyf_number(v4, v5);
py_str v7 = pyf_cat(v3, ((py_str){(const uint8_t *)"v", 1}), v6);
return v7;
}

static void pyf_line(pyt_22 * a0, py_str a1) {
py_nonnull(a0, "compiler/body.pylos", 318);
if (((*a0)).f_emit) {
py_nonnull(a0, "compiler/body.pylos", 319);
pyf_put((&(((*a0)).f_out)), a1);
py_nonnull(a0, "compiler/body.pylos", 320);
pyf_push_byte((&(((*a0)).f_out)), UINT64_C(10));
}
}

static pyt_18 pyf_temp(pyt_22 * a0, pyt_24 * a1, py_str a2) {
py_str v1 = pyf_fresh(a0);
py_nonnull(a0, "compiler/body.pylos", 326);
if (((*a0)).f_emit) {
py_nonnull(a0, "compiler/body.pylos", 327);
py_nonnull(a1, "compiler/body.pylos", 327);
py_str v2 = ((*a1)).f_c;
pyf_put((&(((*a0)).f_out)), v2);
py_nonnull(a0, "compiler/body.pylos", 328);
pyf_push_byte((&(((*a0)).f_out)), UINT64_C(32));
py_nonnull(a0, "compiler/body.pylos", 329);
pyf_put((&(((*a0)).f_out)), v1);
py_nonnull(a0, "compiler/body.pylos", 330);
pyf_put((&(((*a0)).f_out)), ((py_str){(const uint8_t *)" = ", 3}));
py_nonnull(a0, "compiler/body.pylos", 331);
pyf_put((&(((*a0)).f_out)), a2);
py_nonnull(a0, "compiler/body.pylos", 332);
pyf_put((&(((*a0)).f_out)), ((py_str){(const uint8_t *)";\012", 2}));
}
pyt_18 v3 = pyf_temporary(a1, v1);
return v3;
}

static pyt_18 pyf_freeze(pyt_22 * a0, pyt_18 a1) {
bool v1 = pyf_writable(a1);
if (v1) {
pyt_18 v2 = pyf_temp(a0, (a1).f_ty, (a1).f_code);
(v2).f_origin = (a1).f_origin;
pyt_18 v3 = v2;
return v3;
}
return a1;
}

static py_str pyf_c_quote(pyt_10 * a0, py_str a1) {
pyt_12 v1 = pyf_buffer(a0);
int64_t v2 = (a1).len;
int64_t v3 = (int64_t)(((uint64_t)(v2) + (uint64_t)(INT64_C(2))));
pyf_reserve((&(v1)), v3);
pyf_push_byte((&(v1)), UINT64_C(34));
for (int64_t v4 = 0; v4 < (a1).len; ++v4) {
uint8_t v5 = (a1).data[v4];
bool v6 = (v5) == (UINT64_C(34));
bool v7 = v6;
if (!v7) {
bool v8 = (v5) == (UINT64_C(92));
v7 = v8;
}
if (v7) {
pyf_push_byte((&(v1)), UINT64_C(92));
pyf_push_byte((&(v1)), v5);
}
else {
bool v9 = (v5) >= (UINT64_C(32));
bool v10 = v9;
if (v10) {
bool v11 = (v5) <= (UINT64_C(126));
v10 = v11;
}
bool v12 = v10;
if (v12) {
bool v13 = (v5) != (UINT64_C(63));
v12 = v13;
}
if (v12) {
pyf_push_byte((&(v1)), v5);
}
else {
pyf_push_byte((&(v1)), UINT64_C(92));
uint8_t v14 = UINT64_C(6);
if ((uint64_t)v14 >= 8) py_fail("compiler/body.pylos", 361, "shift count out of range");
uint8_t v15 = (uint8_t)(((uint64_t)(v5) >> v14));
uint8_t v16 = (uint8_t)(((uint64_t)(UINT64_C(48)) + (uint64_t)(v15)));
pyf_push_byte((&(v1)), v16);
uint8_t v17 = UINT64_C(3);
if ((uint64_t)v17 >= 8) py_fail("compiler/body.pylos", 362, "shift count out of range");
uint8_t v18 = (uint8_t)(((uint64_t)(v5) >> v17));
uint8_t v19 = (uint8_t)(((uint64_t)(v18) & (uint64_t)(UINT64_C(7))));
uint8_t v20 = (uint8_t)(((uint64_t)(UINT64_C(48)) + (uint64_t)(v19)));
pyf_push_byte((&(v1)), v20);
uint8_t v21 = (uint8_t)(((uint64_t)(v5) & (uint64_t)(UINT64_C(7))));
uint8_t v22 = (uint8_t)(((uint64_t)(UINT64_C(48)) + (uint64_t)(v21)));
pyf_push_byte((&(v1)), v22);
}
}
}
pyf_push_byte((&(v1)), UINT64_C(34));
py_str v23 = pyf_content((&(v1)));
return v23;
}

static py_str pyf_literal(pyt_10 * a0, py_str a1) {
int64_t v1 = (a1).len;
bool v2 = (v1) == (INT64_C(0));
if (v2) {
return ((py_str){(const uint8_t *)"((py_str){NULL, 0})", 19});
}
py_str v3 = pyf_c_quote(a0, a1);
int64_t v4 = (a1).len;
py_str v5 = pyf_number(a0, v4);
py_str v6 = pyf_cat5(a0, ((py_str){(const uint8_t *)"((py_str){(const uint8_t *)", 27}), v3, ((py_str){(const uint8_t *)", ", 2}), v5, ((py_str){(const uint8_t *)"})", 2}));
return v6;
}

static py_str pyf_loc(pyt_22 * a0, int64_t a1) {
py_nonnull(a0, "compiler/body.pylos", 380);
bool v1 = ((bool)!(((*a0)).f_emit));
if (v1) {
return ((py_str){NULL, 0});
}
py_nonnull(a0, "compiler/body.pylos", 383);
py_str v2 = ((*a0)).f_path;
bool v3 = py_str_eq(v2, ((py_str){NULL, 0}));
if (v3) {
py_nonnull(a0, "compiler/body.pylos", 384);
py_nonnull(a0, "compiler/body.pylos", 384);
pyt_10 * v4 = ((*a0)).f_mem;
py_nonnull(a0, "compiler/body.pylos", 384);
pyt_10 * v5 = ((*a0)).f_mem;
py_nonnull(a0, "compiler/body.pylos", 384);
pyt_8 * v6 = ((*a0)).f_src;
py_nonnull(v6, "compiler/body.pylos", 384);
py_str v7 = ((*v6)).f_path;
py_str v8 = pyf_display_text(v5, v7);
py_str v9 = pyf_c_quote(v4, v8);
((*a0)).f_path = v9;
}
py_nonnull(a0, "compiler/body.pylos", 386);
pyt_10 * v10 = ((*a0)).f_mem;
py_nonnull(a0, "compiler/body.pylos", 386);
py_str v11 = ((*a0)).f_path;
py_nonnull(a0, "compiler/body.pylos", 386);
pyt_10 * v12 = ((*a0)).f_mem;
py_nonnull(a0, "compiler/body.pylos", 386);
pyt_8 * v13 = ((*a0)).f_src;
int64_t v14 = pyf_location(v13, a1);
py_str v15 = pyf_number(v12, v14);
py_str v16 = pyf_cat3(v10, v11, ((py_str){(const uint8_t *)", ", 2}), v15);
return v16;
}

static py_str pyf_cat5(pyt_10 * a0, py_str a1, py_str a2, py_str a3, py_str a4, py_str a5) {
int64_t v1 = (a1).len;
int64_t v2 = (a2).len;
int64_t v3 = (int64_t)(((uint64_t)(v1) + (uint64_t)(v2)));
int64_t v4 = (a3).len;
int64_t v5 = (int64_t)(((uint64_t)(v3) + (uint64_t)(v4)));
int64_t v6 = (a4).len;
int64_t v7 = (int64_t)(((uint64_t)(v5) + (uint64_t)(v6)));
int64_t v8 = (a5).len;
int64_t v9 = (int64_t)(((uint64_t)(v7) + (uint64_t)(v8)));
pyt_12 v10 = {0};
v10.f_mem = a0;
uint8_t * v11 = pyf_take(a0, v9);
if (v9 < 0 || (v9 && !(v11))) py_fail("compiler/types.pylos", 135, "invalid view");
pyt_36 v12 = (pyt_36){v11, v9};
v10.f_bytes = v12;
v10.f_size = INT64_C(0);
pyf_put((&(v10)), a1);
pyf_put((&(v10)), a2);
pyf_put((&(v10)), a3);
pyf_put((&(v10)), a4);
pyf_put((&(v10)), a5);
py_str v13 = pyf_content((&(v10)));
return v13;
}

static py_str pyf_cat4(pyt_10 * a0, py_str a1, py_str a2, py_str a3, py_str a4) {
py_str v1 = pyf_cat5(a0, a1, a2, a3, a4, ((py_str){NULL, 0}));
return v1;
}

static int64_t pyf_bucket(py_str a0, int64_t a1) {
uint64_t v1 = UINT64_C(14695981039346656037);
for (int64_t v2 = 0; v2 < (a0).len; ++v2) {
uint8_t v3 = (a0).data[v2];
uint64_t v4 = v1;
uint64_t v5 = ((uint64_t)(v3));
uint64_t v6 = (uint64_t)(((uint64_t)(v4) ^ (uint64_t)(v5)));
uint64_t v7 = (uint64_t)(((uint64_t)(v6) * (uint64_t)(UINT64_C(1099511628211))));
v1 = v7;
}
uint64_t v8 = v1;
int64_t v9 = (int64_t)(((uint64_t)(a1) - (uint64_t)(INT64_C(1))));
uint64_t v10 = ((uint64_t)(v9));
uint64_t v11 = (uint64_t)(((uint64_t)(v8) & (uint64_t)(v10)));
int64_t v12 = ((int64_t)(v11));
return v12;
}

static pyt_28 * pyf_global(pyt_29 * a0, py_str a1) {
py_nonnull(a0, "compiler/types.pylos", 155);
pyt_39 v1 = ((*a0)).f_names;
py_nonnull(a0, "compiler/types.pylos", 155);
pyt_39 v2 = ((*a0)).f_names;
int64_t v3 = (v2).len;
int64_t v4 = pyf_bucket(a1, v3);
int64_t v5 = py_index(v4, (v1).len, "compiler/types.pylos", 155);
pyt_28 * v6 = (v1).data[v5];
for (;;) {
pyt_28 * v7 = v6;
bool v8 = (v7) != (((pyt_28 *)NULL));
bool v9 = v8;
if (v9) {
pyt_28 * v10 = v6;
py_nonnull(v10, "compiler/types.pylos", 156);
pyt_7 * v11 = ((*v10)).f_n;
py_nonnull(v11, "compiler/types.pylos", 156);
py_str v12 = ((*v11)).f_name;
bool v13 = !py_str_eq(v12, a1);
v9 = v13;
}
if (!(v9)) break;
pyt_28 * v14 = v6;
py_nonnull(v14, "compiler/types.pylos", 157);
v6 = ((*v14)).f_chain;
}
pyt_28 * v15 = v6;
return v15;
}

static pyt_26 * pyf_member(pyt_24 * a0, py_str a1) {
py_nonnull(a0, "compiler/types.pylos", 163);
pyt_26 * v1 = ((*a0)).f_fields;
for (;;) {
pyt_26 * v2 = v1;
bool v3 = (v2) != (((pyt_26 *)NULL));
bool v4 = v3;
if (v4) {
pyt_26 * v5 = v1;
py_nonnull(v5, "compiler/types.pylos", 164);
py_str v6 = ((*v5)).f_name;
bool v7 = !py_str_eq(v6, a1);
v4 = v7;
}
if (!(v4)) break;
pyt_26 * v8 = v1;
py_nonnull(v8, "compiler/types.pylos", 165);
v1 = ((*v8)).f_next;
}
pyt_26 * v9 = v1;
return v9;
}

static bool pyf_integer(pyt_24 * a0) {
bool v1 = (a0) != (((pyt_24 *)NULL));
bool v2 = v1;
if (v2) {
py_nonnull(a0, "compiler/types.pylos", 170);
int32_t v3 = ((*a0)).f_kind;
bool v4 = (v3) == (4);
bool v5 = v4;
if (!v5) {
py_nonnull(a0, "compiler/types.pylos", 170);
int32_t v6 = ((*a0)).f_kind;
bool v7 = (v6) == (5);
v5 = v7;
}
v2 = v5;
}
return v2;
}

static bool pyf_numeric(pyt_24 * a0) {
bool v1 = pyf_integer(a0);
bool v2 = v1;
if (!v2) {
bool v3 = (a0) != (((pyt_24 *)NULL));
bool v4 = v3;
if (v4) {
py_nonnull(a0, "compiler/types.pylos", 171);
int32_t v5 = ((*a0)).f_kind;
bool v6 = (v5) == (6);
v4 = v6;
}
v2 = v4;
}
return v2;
}

static pyt_24 * pyf_new_type(pyt_29 * a0, int32_t a1, py_str a2, py_str a3, int64_t a4) {
py_nonnull(a0, "compiler/types.pylos", 174);
pyt_10 * v1 = ((*a0)).f_mem;
uint8_t * v2 = pyf_take(v1, ((int64_t)sizeof(pyt_24)));
pyt_24 * v3 = ((pyt_24 *)(v2));
py_nonnull(v3, "compiler/types.pylos", 175);
((*v3)).f_kind = a1;
py_nonnull(v3, "compiler/types.pylos", 176);
((*v3)).f_name = a2;
py_nonnull(v3, "compiler/types.pylos", 177);
((*v3)).f_c = a3;
py_nonnull(v3, "compiler/types.pylos", 178);
((*v3)).f_size = a4;
py_nonnull(v3, "compiler/types.pylos", 179);
((*v3)).f_align = a4;
bool v4 = (a4) > (INT64_C(8));
if (v4) {
py_nonnull(v3, "compiler/types.pylos", 181);
((*v3)).f_align = INT64_C(8);
}
py_nonnull(v3, "compiler/types.pylos", 183);
int64_t v5 = (int64_t)(((uint64_t)(a4) * (uint64_t)(INT64_C(8))));
((*v3)).f_bits = v5;
return v3;
}

static pyt_24 * pyf_scalar(pyt_29 * a0, int32_t a1, py_str a2, py_str a3, int64_t a4) {
pyt_24 * v1 = pyf_new_type(a0, a1, a2, a3, a4);
py_nonnull(v1, "compiler/types.pylos", 189);
py_nonnull(a0, "compiler/types.pylos", 189);
((*v1)).f_next = ((*a0)).f_scalars;
py_nonnull(a0, "compiler/types.pylos", 190);
((*a0)).f_scalars = v1;
return v1;
}

static pyt_29 * pyf_new_program(pyt_10 * a0, int64_t a1, bool a2, bool a3) {
uint8_t * v1 = pyf_take(a0, ((int64_t)sizeof(pyt_29)));
pyt_29 * v2 = ((pyt_29 *)(v1));
py_nonnull(v2, "compiler/types.pylos", 196);
((*v2)).f_mem = a0;
py_nonnull(v2, "compiler/types.pylos", 197);
((*v2)).f_tests = a2;
py_nonnull(v2, "compiler/types.pylos", 198);
((*v2)).f_checking = a3;
int64_t v3 = INT64_C(16);
for (;;) {
int64_t v4 = v3;
int64_t v5 = (int64_t)(((uint64_t)(a1) * (uint64_t)(INT64_C(2))));
bool v6 = (v4) < (v5);
if (!(v6)) break;
int64_t v7 = v3;
int64_t v8 = (int64_t)(((uint64_t)(v7) * (uint64_t)(INT64_C(2))));
v3 = v8;
}
py_nonnull(v2, "compiler/types.pylos", 203);
int64_t v9 = v3;
int64_t v10 = (int64_t)(((uint64_t)(v9) * (uint64_t)(((int64_t)sizeof(pyt_28 *)))));
uint8_t * v11 = pyf_take(a0, v10);
pyt_28 * * v12 = ((pyt_28 * *)(v11));
int64_t v13 = v3;
if (v13 < 0 || (v13 && !(v12))) py_fail("compiler/types.pylos", 203, "invalid view");
pyt_39 v14 = (pyt_39){v12, v13};
((*v2)).f_names = v14;
py_nonnull(v2, "compiler/types.pylos", 204);
pyt_24 * v15 = pyf_scalar(v2, 0, ((py_str){(const uint8_t *)"void", 4}), ((py_str){(const uint8_t *)"void", 4}), INT64_C(0));
((*v2)).f_void_ty = v15;
py_nonnull(v2, "compiler/types.pylos", 205);
pyt_24 * v16 = pyf_scalar(v2, 3, ((py_str){(const uint8_t *)"thread", 6}), ((py_str){(const uint8_t *)"py_thread", 9}), INT64_C(8));
((*v2)).f_thread_ty = v16;
pyt_24 * v17 = pyf_scalar(v2, 4, ((py_str){(const uint8_t *)"i8", 2}), ((py_str){(const uint8_t *)"int8_t", 6}), INT64_C(1));
pyt_24 * v18 = pyf_scalar(v2, 4, ((py_str){(const uint8_t *)"i16", 3}), ((py_str){(const uint8_t *)"int16_t", 7}), INT64_C(2));
pyt_24 * v19 = pyf_scalar(v2, 4, ((py_str){(const uint8_t *)"i32", 3}), ((py_str){(const uint8_t *)"int32_t", 7}), INT64_C(4));
pyt_24 * v20 = pyf_scalar(v2, 5, ((py_str){(const uint8_t *)"u16", 3}), ((py_str){(const uint8_t *)"uint16_t", 8}), INT64_C(2));
pyt_24 * v21 = pyf_scalar(v2, 5, ((py_str){(const uint8_t *)"u32", 3}), ((py_str){(const uint8_t *)"uint32_t", 8}), INT64_C(4));
pyt_24 * v22 = pyf_scalar(v2, 6, ((py_str){(const uint8_t *)"f32", 3}), ((py_str){(const uint8_t *)"float", 5}), INT64_C(4));
py_nonnull(v2, "compiler/types.pylos", 212);
pyt_24 * v23 = pyf_scalar(v2, 6, ((py_str){(const uint8_t *)"f64", 3}), ((py_str){(const uint8_t *)"double", 6}), INT64_C(8));
((*v2)).f_float_ty = v23;
py_nonnull(v2, "compiler/types.pylos", 213);
pyt_24 * v24 = pyf_scalar(v2, 5, ((py_str){(const uint8_t *)"u64", 3}), ((py_str){(const uint8_t *)"uint64_t", 8}), INT64_C(8));
((*v2)).f_uint_ty = v24;
py_nonnull(v2, "compiler/types.pylos", 214);
pyt_24 * v25 = pyf_scalar(v2, 5, ((py_str){(const uint8_t *)"u8", 2}), ((py_str){(const uint8_t *)"uint8_t", 7}), INT64_C(1));
((*v2)).f_byte_ty = v25;
py_nonnull(v2, "compiler/types.pylos", 215);
pyt_24 * v26 = pyf_scalar(v2, 1, ((py_str){(const uint8_t *)"bool", 4}), ((py_str){(const uint8_t *)"bool", 4}), INT64_C(1));
((*v2)).f_bool_ty = v26;
py_nonnull(v2, "compiler/types.pylos", 216);
pyt_24 * v27 = pyf_scalar(v2, 2, ((py_str){(const uint8_t *)"str", 3}), ((py_str){(const uint8_t *)"py_str", 6}), INT64_C(16));
((*v2)).f_str_ty = v27;
py_nonnull(v2, "compiler/types.pylos", 217);
pyt_24 * v28 = pyf_scalar(v2, 4, ((py_str){(const uint8_t *)"i64", 3}), ((py_str){(const uint8_t *)"int64_t", 7}), INT64_C(8));
((*v2)).f_int_ty = v28;
return v2;
}

static pyt_24 * pyf_builtin_type(pyt_29 * a0, py_str a1) {
bool v1 = py_str_eq(a1, ((py_str){(const uint8_t *)"int", 3}));
if (v1) {
py_nonnull(a0, "compiler/types.pylos", 223);
pyt_24 * v2 = ((*a0)).f_int_ty;
return v2;
}
bool v3 = py_str_eq(a1, ((py_str){(const uint8_t *)"byte", 4}));
if (v3) {
py_nonnull(a0, "compiler/types.pylos", 226);
pyt_24 * v4 = ((*a0)).f_byte_ty;
return v4;
}
bool v5 = py_str_eq(a1, ((py_str){(const uint8_t *)"uint", 4}));
if (v5) {
py_nonnull(a0, "compiler/types.pylos", 229);
pyt_24 * v6 = ((*a0)).f_uint_ty;
return v6;
}
bool v7 = py_str_eq(a1, ((py_str){(const uint8_t *)"float", 5}));
if (v7) {
py_nonnull(a0, "compiler/types.pylos", 232);
pyt_24 * v8 = ((*a0)).f_float_ty;
return v8;
}
py_nonnull(a0, "compiler/types.pylos", 234);
pyt_24 * v9 = ((*a0)).f_scalars;
for (;;) {
pyt_24 * v10 = v9;
bool v11 = (v10) != (((pyt_24 *)NULL));
bool v12 = v11;
if (v12) {
pyt_24 * v13 = v9;
py_nonnull(v13, "compiler/types.pylos", 235);
py_str v14 = ((*v13)).f_name;
bool v15 = !py_str_eq(v14, a1);
v12 = v15;
}
if (!(v12)) break;
pyt_24 * v16 = v9;
py_nonnull(v16, "compiler/types.pylos", 236);
v9 = ((*v16)).f_next;
}
pyt_24 * v17 = v9;
return v17;
}

static pyt_24 * pyf_aggregate(pyt_29 * a0, int32_t a1, py_str a2, pyt_24 * a3) {
py_nonnull(a0, "compiler/types.pylos", 242);
int64_t v1 = ((*a0)).f_type_id;
int64_t v2 = (int64_t)(((uint64_t)(v1) + (uint64_t)(INT64_C(1))));
((*a0)).f_type_id = v2;
py_nonnull(a0, "compiler/types.pylos", 243);
pyt_10 * v3 = ((*a0)).f_mem;
py_nonnull(a0, "compiler/types.pylos", 243);
pyt_10 * v4 = ((*a0)).f_mem;
py_nonnull(a0, "compiler/types.pylos", 243);
int64_t v5 = ((*a0)).f_type_id;
py_str v6 = pyf_number(v4, v5);
py_str v7 = pyf_cat(v3, ((py_str){(const uint8_t *)"pyt_", 4}), v6);
pyt_24 * v8 = pyf_new_type(a0, a1, a2, v7, INT64_C(0));
py_nonnull(v8, "compiler/types.pylos", 244);
py_nonnull(a0, "compiler/types.pylos", 244);
((*v8)).f_next = ((*a0)).f_aggregates;
py_nonnull(a0, "compiler/types.pylos", 245);
((*a0)).f_aggregates = v8;
py_nonnull(v8, "compiler/types.pylos", 246);
((*v8)).f_inner = a3;
bool v9 = (a3) != (((pyt_24 *)NULL));
if (v9) {
py_nonnull(v8, "compiler/types.pylos", 248);
py_nonnull(a3, "compiler/types.pylos", 248);
int64_t v10 = ((*a3)).f_depth;
int64_t v11 = (int64_t)(((uint64_t)(v10) + (uint64_t)(INT64_C(1))));
((*v8)).f_depth = v11;
}
return v8;
}

static pyt_24 * pyf_pointer(pyt_29 * a0, pyt_24 * a1) {
py_nonnull(a1, "compiler/types.pylos", 254);
pyt_24 * v1 = ((*a1)).f_ptr;
bool v2 = (v1) == (((pyt_24 *)NULL));
if (v2) {
py_nonnull(a0, "compiler/types.pylos", 255);
pyt_10 * v3 = ((*a0)).f_mem;
py_nonnull(a1, "compiler/types.pylos", 255);
py_str v4 = ((*a1)).f_name;
py_str v5 = pyf_cat(v3, ((py_str){(const uint8_t *)"*", 1}), v4);
py_nonnull(a0, "compiler/types.pylos", 255);
pyt_10 * v6 = ((*a0)).f_mem;
py_nonnull(a1, "compiler/types.pylos", 255);
py_str v7 = ((*a1)).f_c;
py_str v8 = pyf_cat(v6, v7, ((py_str){(const uint8_t *)" *", 2}));
pyt_24 * v9 = pyf_new_type(a0, 9, v5, v8, INT64_C(8));
py_nonnull(v9, "compiler/types.pylos", 256);
((*v9)).f_inner = a1;
py_nonnull(v9, "compiler/types.pylos", 257);
py_nonnull(a1, "compiler/types.pylos", 257);
int64_t v10 = ((*a1)).f_depth;
int64_t v11 = (int64_t)(((uint64_t)(v10) + (uint64_t)(INT64_C(1))));
((*v9)).f_depth = v11;
py_nonnull(a1, "compiler/types.pylos", 258);
((*a1)).f_ptr = v9;
}
py_nonnull(a1, "compiler/types.pylos", 260);
pyt_24 * v12 = ((*a1)).f_ptr;
return v12;
}

static pyt_24 * pyf_slice_type(pyt_29 * a0, pyt_24 * a1) {
py_nonnull(a1, "compiler/types.pylos", 264);
pyt_24 * v1 = ((*a1)).f_slice;
bool v2 = (v1) == (((pyt_24 *)NULL));
if (v2) {
py_nonnull(a1, "compiler/types.pylos", 265);
py_nonnull(a0, "compiler/types.pylos", 265);
pyt_10 * v3 = ((*a0)).f_mem;
py_nonnull(a1, "compiler/types.pylos", 265);
py_str v4 = ((*a1)).f_name;
py_str v5 = pyf_cat(v3, ((py_str){(const uint8_t *)"[]", 2}), v4);
pyt_24 * v6 = pyf_aggregate(a0, 10, v5, a1);
((*a1)).f_slice = v6;
}
py_nonnull(a1, "compiler/types.pylos", 267);
pyt_24 * v7 = ((*a1)).f_slice;
return v7;
}

static pyt_24 * pyf_option_type(pyt_29 * a0, pyt_24 * a1) {
py_nonnull(a1, "compiler/types.pylos", 272);
pyt_24 * v1 = ((*a1)).f_option;
bool v2 = (v1) == (((pyt_24 *)NULL));
if (v2) {
py_nonnull(a0, "compiler/types.pylos", 273);
pyt_10 * v3 = ((*a0)).f_mem;
py_nonnull(a1, "compiler/types.pylos", 273);
py_str v4 = ((*a1)).f_name;
py_str v5 = pyf_cat(v3, ((py_str){(const uint8_t *)"\077", 1}), v4);
pyt_24 * v6 = pyf_aggregate(a0, 12, v5, a1);
py_nonnull(v6, "compiler/types.pylos", 274);
py_nonnull(a0, "compiler/types.pylos", 274);
pyt_10 * v7 = ((*a0)).f_mem;
uint8_t * v8 = pyf_take(v7, ((int64_t)sizeof(pyt_26)));
pyt_26 * v9 = ((pyt_26 *)(v8));
((*v6)).f_fields = v9;
py_nonnull(v6, "compiler/types.pylos", 275);
pyt_26 * v10 = ((*v6)).f_fields;
py_nonnull(v10, "compiler/types.pylos", 275);
((*v10)).f_name = ((py_str){(const uint8_t *)"value", 5});
py_nonnull(v6, "compiler/types.pylos", 276);
pyt_26 * v11 = ((*v6)).f_fields;
py_nonnull(v11, "compiler/types.pylos", 276);
((*v11)).f_ty = a1;
py_nonnull(v6, "compiler/types.pylos", 277);
pyt_26 * v12 = ((*v6)).f_fields;
py_nonnull(v12, "compiler/types.pylos", 277);
py_nonnull(a0, "compiler/types.pylos", 277);
pyt_10 * v13 = ((*a0)).f_mem;
uint8_t * v14 = pyf_take(v13, ((int64_t)sizeof(pyt_26)));
pyt_26 * v15 = ((pyt_26 *)(v14));
((*v12)).f_next = v15;
py_nonnull(v6, "compiler/types.pylos", 278);
pyt_26 * v16 = ((*v6)).f_fields;
py_nonnull(v16, "compiler/types.pylos", 278);
pyt_26 * v17 = ((*v16)).f_next;
py_nonnull(v17, "compiler/types.pylos", 278);
((*v17)).f_name = ((py_str){(const uint8_t *)"some", 4});
py_nonnull(v6, "compiler/types.pylos", 279);
pyt_26 * v18 = ((*v6)).f_fields;
py_nonnull(v18, "compiler/types.pylos", 279);
pyt_26 * v19 = ((*v18)).f_next;
py_nonnull(v19, "compiler/types.pylos", 279);
py_nonnull(a0, "compiler/types.pylos", 279);
((*v19)).f_ty = ((*a0)).f_bool_ty;
py_nonnull(a1, "compiler/types.pylos", 280);
((*a1)).f_option = v6;
}
py_nonnull(a1, "compiler/types.pylos", 282);
pyt_24 * v20 = ((*a1)).f_option;
return v20;
}

static int64_t pyf_method_dot(py_str a0) {
int64_t v1 = (a0).len;
for (int64_t v2 = INT64_C(0); v2 < v1; ++v2) {
int64_t v3 = py_index(v2, (a0).len, "compiler/types.pylos", 288);
uint8_t v4 = (a0).data[v3];
bool v5 = (v4) == (UINT64_C(46));
if (v5) {
return v2;
}
}
return (-INT64_C(1));
}

static py_str pyf_c_symbol(pyt_29 * a0, py_str a1, int64_t a2) {
py_nonnull(a0, "compiler/types.pylos", 296);
pyt_10 * v1 = ((*a0)).f_mem;
pyt_12 v2 = pyf_buffer(v1);
py_nonnull(a0, "compiler/types.pylos", 297);
pyt_10 * v3 = ((*a0)).f_mem;
py_str v4 = pyf_number(v3, a2);
pyf_put((&(v2)), v4);
pyf_push_byte((&(v2)), UINT64_C(95));
for (int64_t v5 = 0; v5 < (a1).len; ++v5) {
uint8_t v6 = (a1).data[v5];
bool v7 = (v6) == (UINT64_C(46));
if (v7) {
pyf_push_byte((&(v2)), UINT64_C(95));
}
else {
pyf_push_byte((&(v2)), v6);
}
}
py_str v8 = pyf_content((&(v2)));
return v8;
}

static pyt_25 * pyf_type_argument(pyt_25 * a0, py_str a1) {
pyt_25 * v1 = a0;
for (;;) {
pyt_25 * v2 = v1;
bool v3 = (v2) != (((pyt_25 *)NULL));
bool v4 = v3;
if (v4) {
pyt_25 * v5 = v1;
py_nonnull(v5, "compiler/types.pylos", 311);
py_str v6 = ((*v5)).f_name;
bool v7 = !py_str_eq(v6, a1);
v4 = v7;
}
if (!(v4)) break;
pyt_25 * v8 = v1;
py_nonnull(v8, "compiler/types.pylos", 312);
v1 = ((*v8)).f_next;
}
pyt_25 * v9 = v1;
return v9;
}

static pyt_25 * pyf_append_argument(pyt_29 * a0, pyt_25 * a1, py_str a2, pyt_24 * a3) {
py_nonnull(a0, "compiler/types.pylos", 318);
pyt_10 * v1 = ((*a0)).f_mem;
uint8_t * v2 = pyf_take(v1, ((int64_t)sizeof(pyt_25)));
pyt_25 * v3 = ((pyt_25 *)(v2));
py_nonnull(v3, "compiler/types.pylos", 319);
((*v3)).f_name = a2;
py_nonnull(v3, "compiler/types.pylos", 320);
((*v3)).f_ty = a3;
bool v4 = (a1) == (((pyt_25 *)NULL));
if (v4) {
return v3;
}
pyt_25 * v5 = a1;
for (;;) {
pyt_25 * v6 = v5;
py_nonnull(v6, "compiler/types.pylos", 325);
pyt_25 * v7 = ((*v6)).f_next;
bool v8 = (v7) != (((pyt_25 *)NULL));
if (!(v8)) break;
pyt_25 * v9 = v5;
py_nonnull(v9, "compiler/types.pylos", 326);
v5 = ((*v9)).f_next;
}
pyt_25 * v10 = v5;
py_nonnull(v10, "compiler/types.pylos", 328);
((*v10)).f_next = v3;
return a1;
}

static pyt_28 * pyf_instantiate(pyt_29 * a0, pyt_28 * a1, pyt_25 * a2) {
py_nonnull(a1, "compiler/types.pylos", 336);
pyt_28 * v1 = ((*a1)).f_instances;
for (;;) {
pyt_28 * v2 = v1;
bool v3 = (v2) != (((pyt_28 *)NULL));
if (!(v3)) break;
pyt_25 * v4 = a2;
pyt_28 * v5 = v1;
py_nonnull(v5, "compiler/types.pylos", 339);
pyt_25 * v6 = ((*v5)).f_args;
for (;;) {
pyt_25 * v7 = v4;
bool v8 = (v7) != (((pyt_25 *)NULL));
bool v9 = v8;
if (v9) {
pyt_25 * v10 = v4;
py_nonnull(v10, "compiler/types.pylos", 340);
pyt_24 * v11 = ((*v10)).f_ty;
pyt_25 * v12 = v6;
py_nonnull(v12, "compiler/types.pylos", 340);
bool v13 = (v11) == (((*v12)).f_ty);
v9 = v13;
}
if (!(v9)) break;
pyt_25 * v14 = v4;
py_nonnull(v14, "compiler/types.pylos", 341);
v4 = ((*v14)).f_next;
pyt_25 * v15 = v6;
py_nonnull(v15, "compiler/types.pylos", 342);
v6 = ((*v15)).f_next;
}
pyt_25 * v16 = v4;
bool v17 = (v16) == (((pyt_25 *)NULL));
if (v17) {
pyt_28 * v18 = v1;
py_nonnull(v18, "compiler/types.pylos", 345);
bool v19 = ((*v18)).f_pending;
if (v19) {
pyt_28 * v20 = v1;
py_nonnull(v20, "compiler/types.pylos", 345);
pyt_28 * v21 = ((*v20)).f_creator;
py_nonnull(a0, "compiler/types.pylos", 345);
bool v22 = (v21) != (((*a0)).f_current);
v19 = v22;
}
if (v19) {
pyf_resume(a0);
}
pyt_28 * v23 = v1;
return v23;
}
pyt_28 * v24 = v1;
py_nonnull(v24, "compiler/types.pylos", 351);
v1 = ((*v24)).f_sibling;
}
py_nonnull(a0, "compiler/types.pylos", 353);
pyt_10 * v25 = ((*a0)).f_mem;
pyt_12 v26 = pyf_buffer(v25);
pyt_25 * v27 = a2;
for (;;) {
pyt_25 * v28 = v27;
bool v29 = (v28) != (((pyt_25 *)NULL));
if (!(v29)) break;
pyt_25 * v30 = v27;
py_nonnull(v30, "compiler/types.pylos", 356);
pyt_24 * v31 = ((*v30)).f_ty;
py_nonnull(v31, "compiler/types.pylos", 356);
int64_t v32 = ((*v31)).f_depth;
bool v33 = (v32) > (INT64_C(32));
bool v34 = v33;
if (!v34) {
int64_t v35 = (v26).f_size;
pyt_25 * v36 = v27;
py_nonnull(v36, "compiler/types.pylos", 356);
pyt_24 * v37 = ((*v36)).f_ty;
py_nonnull(v37, "compiler/types.pylos", 356);
py_str v38 = ((*v37)).f_name;
int64_t v39 = (v38).len;
int64_t v40 = (int64_t)(((uint64_t)(v35) + (uint64_t)(v39)));
bool v41 = (v40) > (INT64_C(2000));
v34 = v41;
}
if (v34) {
py_nonnull(a1, "compiler/types.pylos", 357);
pyt_8 * v42 = ((*a1)).f_src;
py_nonnull(a1, "compiler/types.pylos", 357);
pyt_7 * v43 = ((*a1)).f_n;
py_nonnull(v43, "compiler/types.pylos", 357);
int64_t v44 = ((*v43)).f_at;
py_nonnull(a0, "compiler/types.pylos", 357);
pyt_10 * v45 = ((*a0)).f_mem;
py_nonnull(a1, "compiler/types.pylos", 357);
pyt_7 * v46 = ((*a1)).f_n;
py_nonnull(v46, "compiler/types.pylos", 357);
py_str v47 = ((*v46)).f_name;
py_str v48 = pyf_cat3(v45, ((py_str){(const uint8_t *)"'", 1}), v47, ((py_str){(const uint8_t *)"' keeps creating larger generic types", 37}));
pyf_reject(v42, v44, v48);
}
pyt_25 * v49 = v27;
bool v50 = (v49) != (a2);
if (v50) {
pyf_put((&(v26)), ((py_str){(const uint8_t *)", ", 2}));
}
pyt_25 * v51 = v27;
py_nonnull(v51, "compiler/types.pylos", 362);
pyt_24 * v52 = ((*v51)).f_ty;
py_nonnull(v52, "compiler/types.pylos", 362);
py_str v53 = ((*v52)).f_name;
pyf_put((&(v26)), v53);
pyt_25 * v54 = v27;
py_nonnull(v54, "compiler/types.pylos", 363);
v27 = ((*v54)).f_next;
}
py_nonnull(a0, "compiler/types.pylos", 365);
pyt_10 * v55 = ((*a0)).f_mem;
uint8_t * v56 = pyf_take(v55, ((int64_t)sizeof(pyt_28)));
pyt_28 * v57 = ((pyt_28 *)(v56));
v1 = v57;
pyt_28 * v58 = v1;
py_nonnull(v58, "compiler/types.pylos", 366);
py_nonnull(a1, "compiler/types.pylos", 366);
((*v58)).f_src = ((*a1)).f_src;
pyt_28 * v59 = v1;
py_nonnull(v59, "compiler/types.pylos", 367);
py_nonnull(a1, "compiler/types.pylos", 367);
((*v59)).f_n = ((*a1)).f_n;
pyt_28 * v60 = v1;
py_nonnull(v60, "compiler/types.pylos", 368);
((*v60)).f_args = a2;
pyt_28 * v61 = v1;
py_nonnull(v61, "compiler/types.pylos", 369);
((*v61)).f_pending = true;
pyt_28 * v62 = v1;
py_nonnull(v62, "compiler/types.pylos", 370);
py_nonnull(a0, "compiler/types.pylos", 370);
((*v62)).f_creator = ((*a0)).f_current;
pyt_28 * v63 = v1;
py_nonnull(v63, "compiler/types.pylos", 371);
py_nonnull(a0, "compiler/types.pylos", 371);
((*v63)).f_site = ((*a0)).f_site;
pyt_28 * v64 = v1;
py_nonnull(v64, "compiler/types.pylos", 372);
py_nonnull(a0, "compiler/types.pylos", 372);
((*v64)).f_site_at = ((*a0)).f_site_at;
pyt_28 * v65 = v1;
py_nonnull(v65, "compiler/types.pylos", 373);
py_nonnull(a1, "compiler/types.pylos", 373);
((*v65)).f_sibling = ((*a1)).f_instances;
py_nonnull(a1, "compiler/types.pylos", 374);
((*a1)).f_instances = v1;
py_nonnull(a0, "compiler/types.pylos", 375);
pyt_25 * v66 = ((*a0)).f_args;
py_nonnull(a0, "compiler/types.pylos", 376);
pyt_28 * v67 = ((*a0)).f_making;
py_nonnull(a0, "compiler/types.pylos", 377);
((*a0)).f_args = a2;
py_nonnull(a0, "compiler/types.pylos", 378);
((*a0)).f_making = v1;
py_nonnull(a1, "compiler/types.pylos", 379);
pyt_7 * v68 = ((*a1)).f_n;
py_nonnull(v68, "compiler/types.pylos", 379);
int32_t v69 = ((*v68)).f_kind;
bool v70 = (v69) == (1);
if (v70) {
pyt_28 * v71 = v1;
py_nonnull(v71, "compiler/types.pylos", 380);
py_nonnull(a0, "compiler/types.pylos", 380);
pyt_10 * v72 = ((*a0)).f_mem;
py_nonnull(a1, "compiler/types.pylos", 380);
pyt_7 * v73 = ((*a1)).f_n;
py_nonnull(v73, "compiler/types.pylos", 380);
py_str v74 = ((*v73)).f_name;
py_str v75 = pyf_content((&(v26)));
py_str v76 = pyf_cat4(v72, v74, ((py_str){(const uint8_t *)"[", 1}), v75, ((py_str){(const uint8_t *)"]", 1}));
pyt_24 * v77 = pyf_aggregate(a0, 8, v76, ((pyt_24 *)NULL));
((*v71)).f_ty = v77;
pyt_28 * v78 = v1;
py_nonnull(v78, "compiler/types.pylos", 381);
pyt_24 * v79 = ((*v78)).f_ty;
py_nonnull(v79, "compiler/types.pylos", 381);
py_nonnull(a1, "compiler/types.pylos", 381);
((*v79)).f_src = ((*a1)).f_src;
pyt_28 * v80 = v1;
py_nonnull(v80, "compiler/types.pylos", 382);
pyt_24 * v81 = ((*v80)).f_ty;
py_nonnull(v81, "compiler/types.pylos", 382);
py_nonnull(a1, "compiler/types.pylos", 382);
pyt_7 * v82 = ((*a1)).f_n;
py_nonnull(v82, "compiler/types.pylos", 382);
((*v81)).f_at = ((*v82)).f_at;
pyt_28 * v83 = v1;
py_nonnull(v83, "compiler/types.pylos", 383);
pyt_24 * v84 = ((*v83)).f_ty;
py_nonnull(v84, "compiler/types.pylos", 383);
((*v84)).f_generic = a1;
pyt_28 * v85 = v1;
py_nonnull(v85, "compiler/types.pylos", 384);
pyt_24 * v86 = ((*v85)).f_ty;
py_nonnull(v86, "compiler/types.pylos", 384);
((*v86)).f_args = a2;
v27 = a2;
for (;;) {
pyt_25 * v87 = v27;
bool v88 = (v87) != (((pyt_25 *)NULL));
if (!(v88)) break;
pyt_25 * v89 = v27;
py_nonnull(v89, "compiler/types.pylos", 387);
pyt_24 * v90 = ((*v89)).f_ty;
py_nonnull(v90, "compiler/types.pylos", 387);
int64_t v91 = ((*v90)).f_depth;
pyt_28 * v92 = v1;
py_nonnull(v92, "compiler/types.pylos", 387);
pyt_24 * v93 = ((*v92)).f_ty;
py_nonnull(v93, "compiler/types.pylos", 387);
bool v94 = (v91) >= (((*v93)).f_depth);
if (v94) {
pyt_28 * v95 = v1;
py_nonnull(v95, "compiler/types.pylos", 388);
pyt_24 * v96 = ((*v95)).f_ty;
py_nonnull(v96, "compiler/types.pylos", 388);
pyt_25 * v97 = v27;
py_nonnull(v97, "compiler/types.pylos", 388);
pyt_24 * v98 = ((*v97)).f_ty;
py_nonnull(v98, "compiler/types.pylos", 388);
int64_t v99 = ((*v98)).f_depth;
int64_t v100 = (int64_t)(((uint64_t)(v99) + (uint64_t)(INT64_C(1))));
((*v96)).f_depth = v100;
}
pyt_25 * v101 = v27;
py_nonnull(v101, "compiler/types.pylos", 390);
v27 = ((*v101)).f_next;
}
pyt_28 * v102 = v1;
py_nonnull(v102, "compiler/types.pylos", 392);
pyt_24 * v103 = ((*v102)).f_ty;
py_nonnull(v103, "compiler/types.pylos", 392);
pyt_28 * v104 = v1;
pyt_26 * v105 = pyf_members(a0, v104);
((*v103)).f_fields = v105;
}
else {
py_nonnull(a0, "compiler/types.pylos", 394);
int64_t v106 = ((*a0)).f_type_id;
int64_t v107 = (int64_t)(((uint64_t)(v106) + (uint64_t)(INT64_C(1))));
((*a0)).f_type_id = v107;
pyt_28 * v108 = v1;
py_nonnull(v108, "compiler/types.pylos", 396);
py_nonnull(a1, "compiler/types.pylos", 396);
pyt_7 * v109 = ((*a1)).f_n;
py_nonnull(v109, "compiler/types.pylos", 396);
py_str v110 = ((*v109)).f_name;
py_nonnull(a0, "compiler/types.pylos", 396);
int64_t v111 = ((*a0)).f_type_id;
py_str v112 = pyf_c_symbol(a0, v110, v111);
((*v108)).f_symbol = v112;
pyt_28 * v113 = v1;
py_nonnull(a0, "compiler/types.pylos", 397);
pyt_12 * v114 = ((*a0)).f_prototypes;
pyf_signature(a0, v113, v114);
py_nonnull(a0, "compiler/types.pylos", 398);
pyt_28 * v115 = ((*a0)).f_last;
py_nonnull(v115, "compiler/types.pylos", 398);
((*v115)).f_next = v1;
py_nonnull(a0, "compiler/types.pylos", 399);
((*a0)).f_last = v1;
}
py_nonnull(a0, "compiler/types.pylos", 401);
((*a0)).f_args = v66;
py_nonnull(a0, "compiler/types.pylos", 402);
((*a0)).f_making = v67;
pyt_28 * v116 = v1;
py_nonnull(v116, "compiler/types.pylos", 403);
((*v116)).f_pending = false;
pyt_28 * v117 = v1;
return v117;
}

static pyt_24 * pyf_generic_type(pyt_29 * a0, pyt_8 * a1, pyt_7 * a2, int64_t a3) {
py_nonnull(a2, "compiler/types.pylos", 408);
py_str v1 = ((*a2)).f_name;
pyt_28 * v2 = pyf_global(a0, v1);
bool v3 = (v2) == (((pyt_28 *)NULL));
bool v4 = v3;
if (v4) {
bool v5 = (a1) != (((pyt_8 *)NULL));
v4 = v5;
}
if (v4) {
pyf_unknown_type(a0, a1, a2, a3);
}
bool v6 = (v2) == (((pyt_28 *)NULL));
bool v7 = v6;
if (!v7) {
py_nonnull(v2, "compiler/types.pylos", 412);
pyt_7 * v8 = ((*v2)).f_n;
py_nonnull(v8, "compiler/types.pylos", 412);
int32_t v9 = ((*v8)).f_kind;
bool v10 = (v9) != (1);
v7 = v10;
}
bool v11 = v7;
if (!v11) {
py_nonnull(v2, "compiler/types.pylos", 412);
pyt_7 * v12 = ((*v2)).f_n;
py_nonnull(v12, "compiler/types.pylos", 412);
pyt_7 * v13 = ((*v12)).f_d;
bool v14 = (v13) == (((pyt_7 *)NULL));
v11 = v14;
}
if (v11) {
bool v15 = (a1) != (((pyt_8 *)NULL));
if (v15) {
py_nonnull(a0, "compiler/types.pylos", 414);
pyt_10 * v16 = ((*a0)).f_mem;
py_nonnull(a2, "compiler/types.pylos", 414);
py_str v17 = ((*a2)).f_name;
py_str v18 = pyf_cat3(v16, ((py_str){(const uint8_t *)"'", 1}), v17, ((py_str){(const uint8_t *)"' is not a generic struct", 25}));
pyf_reject(a1, a3, v18);
}
return ((pyt_24 *)NULL);
}
pyt_25 * v19 = ((pyt_25 *)NULL);
py_nonnull(v2, "compiler/types.pylos", 419);
pyt_7 * v20 = ((*v2)).f_n;
py_nonnull(v20, "compiler/types.pylos", 419);
pyt_7 * v21 = ((*v20)).f_d;
py_nonnull(a2, "compiler/types.pylos", 420);
pyt_7 * v22 = ((*a2)).f_a;
for (;;) {
pyt_7 * v23 = v21;
bool v24 = (v23) != (((pyt_7 *)NULL));
bool v25 = v24;
if (v25) {
pyt_7 * v26 = v22;
bool v27 = (v26) != (((pyt_7 *)NULL));
v25 = v27;
}
if (!(v25)) break;
pyt_7 * v28 = v22;
pyt_24 * v29 = pyf_resolve_at(a0, a1, v28, a3);
bool v30 = (v29) == (((pyt_24 *)NULL));
if (v30) {
return ((pyt_24 *)NULL);
}
pyt_25 * v31 = v19;
pyt_7 * v32 = v21;
py_nonnull(v32, "compiler/types.pylos", 426);
py_str v33 = ((*v32)).f_name;
pyt_25 * v34 = pyf_append_argument(a0, v31, v33, v29);
v19 = v34;
pyt_7 * v35 = v21;
py_nonnull(v35, "compiler/types.pylos", 427);
v21 = ((*v35)).f_next;
pyt_7 * v36 = v22;
py_nonnull(v36, "compiler/types.pylos", 428);
v22 = ((*v36)).f_next;
}
pyt_7 * v37 = v21;
bool v38 = (v37) != (((pyt_7 *)NULL));
bool v39 = v38;
if (!v39) {
pyt_7 * v40 = v22;
bool v41 = (v40) != (((pyt_7 *)NULL));
v39 = v41;
}
if (v39) {
bool v42 = (a1) != (((pyt_8 *)NULL));
if (v42) {
py_nonnull(a0, "compiler/types.pylos", 432);
pyt_10 * v43 = ((*a0)).f_mem;
py_nonnull(a2, "compiler/types.pylos", 432);
py_str v44 = ((*a2)).f_name;
py_str v45 = pyf_cat3(v43, ((py_str){(const uint8_t *)"wrong number of type arguments for '", 36}), v44, ((py_str){(const uint8_t *)"'", 1}));
pyf_reject(a1, a3, v45);
}
return ((pyt_24 *)NULL);
}
pyt_25 * v46 = v19;
pyt_28 * v47 = pyf_instantiate(a0, v2, v46);
py_nonnull(v47, "compiler/types.pylos", 436);
pyt_24 * v48 = ((*v47)).f_ty;
return v48;
}

static bool pyf_valid_length(pyt_8 * a0, int64_t a1, uint64_t a2) {
bool v1 = (a2) > (UINT64_C(0));
bool v2 = v1;
if (v2) {
bool v3 = (a2) <= (UINT64_C(2147483647));
v2 = v3;
}
if (v2) {
return true;
}
bool v4 = (a0) != (((pyt_8 *)NULL));
if (v4) {
pyf_reject(a0, a1, ((py_str){(const uint8_t *)"array length must be in 1..=2147483647", 38}));
}
return false;
}

static pyt_24 * pyf_array_type(pyt_29 * a0, pyt_8 * a1, int64_t a2, uint64_t a3, pyt_24 * a4) {
bool v1 = pyf_valid_length(a1, a2, a3);
bool v2 = ((bool)!(v1));
if (v2) {
return ((pyt_24 *)NULL);
}
pyt_24 * v3 = pyf_intern_array(a0, a1, a2, a3, a4);
return v3;
}

static pyt_24 * pyf_intern_array(pyt_29 * a0, pyt_8 * a1, int64_t a2, uint64_t a3, pyt_24 * a4) {
py_nonnull(a4, "compiler/types.pylos", 457);
pyt_24 * v1 = ((*a4)).f_arrays;
for (;;) {
pyt_24 * v2 = v1;
bool v3 = (v2) != (((pyt_24 *)NULL));
if (!(v3)) break;
pyt_24 * v4 = v1;
py_nonnull(v4, "compiler/types.pylos", 459);
int64_t v5 = ((*v4)).f_count;
int64_t v6 = ((int64_t)(a3));
bool v7 = (v5) == (v6);
if (v7) {
pyt_24 * v8 = v1;
py_nonnull(v8, "compiler/types.pylos", 460);
pyt_8 * v9 = ((*v8)).f_src;
bool v10 = (v9) == (((pyt_8 *)NULL));
bool v11 = v10;
if (v11) {
bool v12 = (a1) != (((pyt_8 *)NULL));
v11 = v12;
}
if (v11) {
pyt_24 * v13 = v1;
py_nonnull(v13, "compiler/types.pylos", 461);
((*v13)).f_src = a1;
pyt_24 * v14 = v1;
py_nonnull(v14, "compiler/types.pylos", 462);
((*v14)).f_at = a2;
}
pyt_24 * v15 = v1;
return v15;
}
pyt_24 * v16 = v1;
py_nonnull(v16, "compiler/types.pylos", 466);
v1 = ((*v16)).f_sibling;
}
py_nonnull(a0, "compiler/types.pylos", 468);
pyt_10 * v17 = ((*a0)).f_mem;
py_nonnull(a0, "compiler/types.pylos", 468);
pyt_10 * v18 = ((*a0)).f_mem;
py_str v19 = pyf_decimal(v18, a3);
py_nonnull(a4, "compiler/types.pylos", 468);
py_str v20 = ((*a4)).f_name;
py_str v21 = pyf_cat4(v17, ((py_str){(const uint8_t *)"[", 1}), v19, ((py_str){(const uint8_t *)"]", 1}), v20);
pyt_24 * v22 = pyf_aggregate(a0, 11, v21, a4);
v1 = v22;
pyt_24 * v23 = v1;
py_nonnull(v23, "compiler/types.pylos", 470);
((*v23)).f_src = a1;
pyt_24 * v24 = v1;
py_nonnull(v24, "compiler/types.pylos", 471);
((*v24)).f_at = a2;
pyt_24 * v25 = v1;
py_nonnull(v25, "compiler/types.pylos", 472);
int64_t v26 = ((int64_t)(a3));
((*v25)).f_count = v26;
pyt_24 * v27 = v1;
py_nonnull(v27, "compiler/types.pylos", 473);
py_nonnull(a4, "compiler/types.pylos", 473);
((*v27)).f_sibling = ((*a4)).f_arrays;
py_nonnull(a4, "compiler/types.pylos", 474);
((*a4)).f_arrays = v1;
pyt_24 * v28 = v1;
return v28;
}

static pyt_24 * pyf_resolve_at(pyt_29 * a0, pyt_8 * a1, pyt_7 * a2, int64_t a3) {
py_nonnull(a2, "compiler/types.pylos", 481);
int32_t v1 = ((*a2)).f_kind;
bool v2 = (v1) == (8);
if (v2) {
py_nonnull(a0, "compiler/types.pylos", 482);
pyt_25 * v3 = ((*a0)).f_args;
py_nonnull(a2, "compiler/types.pylos", 482);
py_str v4 = ((*a2)).f_name;
pyt_25 * v5 = pyf_type_argument(v3, v4);
bool v6 = (v5) != (((pyt_25 *)NULL));
bool v7 = v6;
if (v7) {
py_nonnull(a2, "compiler/types.pylos", 483);
pyt_7 * v8 = ((*a2)).f_a;
bool v9 = (v8) == (((pyt_7 *)NULL));
v7 = v9;
}
if (v7) {
py_nonnull(v5, "compiler/types.pylos", 484);
pyt_24 * v10 = ((*v5)).f_ty;
return v10;
}
py_nonnull(a2, "compiler/types.pylos", 486);
pyt_7 * v11 = ((*a2)).f_a;
bool v12 = (v11) != (((pyt_7 *)NULL));
if (v12) {
pyt_24 * v13 = pyf_generic_type(a0, a1, a2, a3);
return v13;
}
py_nonnull(a2, "compiler/types.pylos", 489);
py_str v14 = ((*a2)).f_name;
pyt_24 * v15 = pyf_builtin_type(a0, v14);
pyt_24 * v16 = v15;
bool v17 = (v16) == (((pyt_24 *)NULL));
if (v17) {
py_nonnull(a2, "compiler/types.pylos", 491);
py_str v18 = ((*a2)).f_name;
pyt_28 * v19 = pyf_global(a0, v18);
bool v20 = (v19) != (((pyt_28 *)NULL));
bool v21 = v20;
if (v21) {
py_nonnull(v19, "compiler/types.pylos", 492);
pyt_7 * v22 = ((*v19)).f_n;
py_nonnull(v22, "compiler/types.pylos", 492);
int32_t v23 = ((*v22)).f_kind;
bool v24 = (v23) == (1);
v21 = v24;
}
bool v25 = v21;
if (v25) {
py_nonnull(v19, "compiler/types.pylos", 492);
pyt_7 * v26 = ((*v19)).f_n;
py_nonnull(v26, "compiler/types.pylos", 492);
pyt_7 * v27 = ((*v26)).f_d;
bool v28 = (v27) != (((pyt_7 *)NULL));
v25 = v28;
}
if (v25) {
bool v29 = (a1) != (((pyt_8 *)NULL));
if (v29) {
py_nonnull(a0, "compiler/types.pylos", 494);
pyt_10 * v30 = ((*a0)).f_mem;
py_nonnull(a2, "compiler/types.pylos", 494);
py_str v31 = ((*a2)).f_name;
py_nonnull(a2, "compiler/types.pylos", 494);
py_str v32 = ((*a2)).f_name;
py_str v33 = pyf_cat5(v30, ((py_str){(const uint8_t *)"'", 1}), v31, ((py_str){(const uint8_t *)"' needs type arguments, such as ", 32}), v32, ((py_str){(const uint8_t *)"[int]", 5}));
pyf_reject(a1, a3, v33);
}
}
else {
bool v34 = (v19) != (((pyt_28 *)NULL));
bool v35 = v34;
if (v35) {
py_nonnull(v19, "compiler/types.pylos", 496);
pyt_7 * v36 = ((*v19)).f_n;
py_nonnull(v36, "compiler/types.pylos", 496);
int32_t v37 = ((*v36)).f_kind;
bool v38 = (v37) == (1);
bool v39 = v38;
if (!v39) {
py_nonnull(v19, "compiler/types.pylos", 496);
pyt_7 * v40 = ((*v19)).f_n;
py_nonnull(v40, "compiler/types.pylos", 496);
int32_t v41 = ((*v40)).f_kind;
bool v42 = (v41) == (2);
v39 = v42;
}
v35 = v39;
}
if (v35) {
py_nonnull(v19, "compiler/types.pylos", 497);
v15 = ((*v19)).f_ty;
}
else {
bool v43 = (a1) != (((pyt_8 *)NULL));
if (v43) {
pyf_unknown_type(a0, a1, a2, a3);
}
}
}
}
pyt_24 * v44 = v15;
py_nonnull(a0, "compiler/types.pylos", 502);
bool v45 = (v44) == (((*a0)).f_void_ty);
if (v45) {
bool v46 = (a1) != (((pyt_8 *)NULL));
if (v46) {
pyf_reject(a1, a3, ((py_str){(const uint8_t *)"expected a value type, found void", 33}));
}
return ((pyt_24 *)NULL);
}
pyt_24 * v47 = v15;
return v47;
}
py_nonnull(a2, "compiler/types.pylos", 510);
int32_t v48 = ((*a2)).f_kind;
bool v49 = (v48) == (11);
bool v50 = v49;
if (v50) {
py_nonnull(a2, "compiler/types.pylos", 510);
uint64_t v51 = ((*a2)).f_number;
bool v52 = pyf_valid_length(a1, a3, v51);
bool v53 = ((bool)!(v52));
v50 = v53;
}
if (v50) {
return ((pyt_24 *)NULL);
}
py_nonnull(a2, "compiler/types.pylos", 513);
pyt_7 * v54 = ((*a2)).f_a;
pyt_24 * v55 = pyf_resolve_at(a0, a1, v54, a3);
bool v56 = (v55) == (((pyt_24 *)NULL));
if (v56) {
return ((pyt_24 *)NULL);
}
py_nonnull(a2, "compiler/types.pylos", 517);
int32_t v57 = ((*a2)).f_kind;
bool v58 = (v57) == (9);
if (v58) {
pyt_24 * v59 = pyf_pointer(a0, v55);
return v59;
}
py_nonnull(a2, "compiler/types.pylos", 520);
int32_t v60 = ((*a2)).f_kind;
bool v61 = (v60) == (10);
if (v61) {
pyt_24 * v62 = pyf_slice_type(a0, v55);
return v62;
}
py_nonnull(a2, "compiler/types.pylos", 523);
int32_t v63 = ((*a2)).f_kind;
bool v64 = (v63) == (12);
if (v64) {
py_nonnull(v55, "compiler/types.pylos", 524);
int32_t v65 = ((*v55)).f_kind;
bool v66 = (v65) == (12);
if (v66) {
bool v67 = (a1) != (((pyt_8 *)NULL));
if (v67) {
pyf_reject(a1, a3, ((py_str){(const uint8_t *)"an optional cannot hold another optional", 40}));
}
return ((pyt_24 *)NULL);
}
pyt_24 * v68 = pyf_option_type(a0, v55);
py_nonnull(v68, "compiler/types.pylos", 531);
pyt_8 * v69 = ((*v68)).f_src;
bool v70 = (v69) == (((pyt_8 *)NULL));
if (v70) {
py_nonnull(v68, "compiler/types.pylos", 532);
((*v68)).f_src = a1;
py_nonnull(v68, "compiler/types.pylos", 533);
((*v68)).f_at = a3;
}
return v68;
}
py_nonnull(a2, "compiler/types.pylos", 537);
uint64_t v71 = ((*a2)).f_number;
pyt_24 * v72 = pyf_intern_array(a0, a1, a3, v71, v55);
return v72;
}

static pyt_24 * pyf_try_resolve(pyt_29 * a0, pyt_7 * a1) {
py_nonnull(a1, "compiler/types.pylos", 540);
int64_t v1 = ((*a1)).f_at;
pyt_24 * v2 = pyf_resolve_at(a0, ((pyt_8 *)NULL), a1, v1);
return v2;
}

static pyt_24 * pyf_result_type(pyt_29 * a0, pyt_8 * a1, pyt_7 * a2, int64_t a3) {
bool v1 = (a2) == (((pyt_7 *)NULL));
bool v2 = v1;
if (!v2) {
py_nonnull(a2, "compiler/types.pylos", 544);
int32_t v3 = ((*a2)).f_kind;
bool v4 = (v3) == (8);
bool v5 = v4;
if (v5) {
py_nonnull(a2, "compiler/types.pylos", 544);
py_str v6 = ((*a2)).f_name;
bool v7 = py_str_eq(v6, ((py_str){(const uint8_t *)"void", 4}));
v5 = v7;
}
v2 = v5;
}
if (v2) {
py_nonnull(a0, "compiler/types.pylos", 545);
pyt_24 * v8 = ((*a0)).f_void_ty;
return v8;
}
pyt_24 * v9 = pyf_resolve_at(a0, a1, a2, a3);
return v9;
}

static void pyf_mismatch(pyt_8 * a0, int64_t a1, pyt_24 * a2, pyt_24 * a3) {
py_nonnull(a0, "compiler/types.pylos", 551);
pyt_10 * v1 = ((*a0)).f_mem;
py_nonnull(a2, "compiler/types.pylos", 551);
py_str v2 = ((*a2)).f_name;
py_nonnull(a3, "compiler/types.pylos", 551);
py_str v3 = ((*a3)).f_name;
py_str v4 = pyf_cat4(v1, ((py_str){(const uint8_t *)"expected ", 9}), v2, ((py_str){(const uint8_t *)", found ", 8}), v3);
py_nonnull(a3, "compiler/types.pylos", 552);
int32_t v5 = ((*a3)).f_kind;
bool v6 = (v5) == (12);
bool v7 = v6;
if (v7) {
py_nonnull(a3, "compiler/types.pylos", 552);
pyt_24 * v8 = ((*a3)).f_inner;
bool v9 = (v8) == (a2);
v7 = v9;
}
if (v7) {
py_nonnull(a0, "compiler/types.pylos", 553);
pyt_10 * v10 = ((*a0)).f_mem;
py_str v11 = pyf_cat(v10, v4, ((py_str){(const uint8_t *)". Unwrap it with let x = value else { return }, let x = value else default, or if let x = value { }", 99}));
pyf_reject(a0, a1, v11);
}
py_nonnull(a3, "compiler/types.pylos", 555);
int32_t v12 = ((*a3)).f_kind;
bool v13 = (v12) == (11);
bool v14 = v13;
if (v14) {
py_nonnull(a2, "compiler/types.pylos", 555);
int32_t v15 = ((*a2)).f_kind;
bool v16 = (v15) == (10);
v14 = v16;
}
bool v17 = v14;
if (v17) {
py_nonnull(a3, "compiler/types.pylos", 555);
pyt_24 * v18 = ((*a3)).f_inner;
py_nonnull(a2, "compiler/types.pylos", 555);
bool v19 = (v18) == (((*a2)).f_inner);
v17 = v19;
}
if (v17) {
py_nonnull(a0, "compiler/types.pylos", 556);
pyt_10 * v20 = ((*a0)).f_mem;
py_str v21 = pyf_cat(v20, v4, ((py_str){(const uint8_t *)". Slice it with [..]", 20}));
pyf_reject(a0, a1, v21);
}
bool v22 = pyf_numeric(a2);
bool v23 = v22;
if (v23) {
bool v24 = pyf_numeric(a3);
v23 = v24;
}
if (v23) {
py_nonnull(a0, "compiler/types.pylos", 559);
pyt_10 * v25 = ((*a0)).f_mem;
py_nonnull(a2, "compiler/types.pylos", 559);
py_str v26 = ((*a2)).f_name;
py_str v27 = pyf_cat3(v25, v4, ((py_str){(const uint8_t *)". Convert with as ", 18}), v26);
pyf_reject(a0, a1, v27);
}
pyf_reject(a0, a1, v4);
}

static void pyf_layout_error(pyt_29 * a0, pyt_24 * a1, py_str a2) {
py_nonnull(a1, "compiler/types.pylos", 567);
pyt_8 * v1 = ((*a1)).f_src;
bool v2 = (v1) != (((pyt_8 *)NULL));
if (v2) {
py_nonnull(a1, "compiler/types.pylos", 568);
pyt_8 * v3 = ((*a1)).f_src;
py_nonnull(a1, "compiler/types.pylos", 568);
int64_t v4 = ((*a1)).f_at;
pyf_reject(v3, v4, a2);
}
py_nonnull(a0, "compiler/types.pylos", 570);
pyt_28 * v5 = ((*a0)).f_first;
bool v6 = (v5) != (((pyt_28 *)NULL));
bool v7 = v6;
if (v7) {
py_nonnull(a0, "compiler/types.pylos", 570);
pyt_28 * v8 = ((*a0)).f_first;
py_nonnull(v8, "compiler/types.pylos", 570);
pyt_8 * v9 = ((*v8)).f_src;
py_nonnull(v9, "compiler/types.pylos", 570);
v7 = ((*v9)).f_json;
}
pyf_fatal(v7, a2);
}

static void pyf_too_large(pyt_29 * a0, pyt_24 * a1) {
py_nonnull(a0, "compiler/types.pylos", 574);
pyt_10 * v1 = ((*a0)).f_mem;
py_nonnull(a1, "compiler/types.pylos", 574);
py_str v2 = ((*a1)).f_name;
py_str v3 = pyf_cat3(v1, ((py_str){(const uint8_t *)"type '", 6}), v2, ((py_str){(const uint8_t *)"' is too large for the 64-bit C backend", 39}));
pyf_layout_error(a0, a1, v3);
}

static int64_t pyf_align_size(int64_t a0, int64_t a1) {
int64_t v1 = (int64_t)(((uint64_t)(a0) + (uint64_t)(a1)));
int64_t v2 = (int64_t)(((uint64_t)(v1) - (uint64_t)(INT64_C(1))));
int64_t v3 = (int64_t)(((uint64_t)(0) - (uint64_t)(a1)));
int64_t v4 = (int64_t)(((uint64_t)(v2) & (uint64_t)(v3)));
return v4;
}

static void pyf_layout(pyt_29 * a0, pyt_24 * a1, int64_t a2, pyt_24 * a3, pyt_12 * a4) {
py_nonnull(a1, "compiler/types.pylos", 582);
int64_t v1 = ((*a1)).f_size;
bool v2 = (v1) != (INT64_C(0));
bool v3 = v2;
if (v3) {
py_nonnull(a1, "compiler/types.pylos", 582);
bool v4 = ((bool)!(((*a1)).f_visiting));
v3 = v4;
}
bool v5 = v3;
if (v5) {
py_nonnull(a1, "compiler/types.pylos", 582);
int64_t v6 = (int64_t)(((uint64_t)(a2) + (uint64_t)(((*a1)).f_height)));
bool v7 = (v6) <= (INT64_C(129));
v5 = v7;
}
if (v5) {
return;
}
py_nonnull(a1, "compiler/types.pylos", 585);
bool v8 = ((*a1)).f_visiting;
if (!v8) {
bool v9 = (a2) > (INT64_C(128));
v8 = v9;
}
if (v8) {
py_nonnull(a0, "compiler/types.pylos", 586);
pyt_10 * v10 = ((*a0)).f_mem;
py_nonnull(a1, "compiler/types.pylos", 586);
py_str v11 = ((*a1)).f_name;
py_str v12 = pyf_cat3(v10, ((py_str){(const uint8_t *)"recursive or excessively nested value type '", 44}), v11, ((py_str){(const uint8_t *)"', use a pointer to break cycles", 32}));
pyf_layout_error(a0, a3, v12);
}
py_nonnull(a1, "compiler/types.pylos", 588);
int64_t v13 = ((*a1)).f_size;
bool v14 = (v13) != (INT64_C(0));
if (v14) {
py_nonnull(a1, "compiler/types.pylos", 589);
int32_t v15 = ((*a1)).f_kind;
bool v16 = (v15) == (11);
if (v16) {
py_nonnull(a1, "compiler/types.pylos", 590);
pyt_24 * v17 = ((*a1)).f_inner;
int64_t v18 = (int64_t)(((uint64_t)(a2) + (uint64_t)(INT64_C(1))));
pyf_layout(a0, v17, v18, a3, a4);
}
else {
py_nonnull(a1, "compiler/types.pylos", 592);
pyt_26 * v19 = ((*a1)).f_fields;
for (;;) {
pyt_26 * v20 = v19;
bool v21 = (v20) != (((pyt_26 *)NULL));
if (!(v21)) break;
pyt_26 * v22 = v19;
py_nonnull(v22, "compiler/types.pylos", 594);
pyt_24 * v23 = ((*v22)).f_ty;
int64_t v24 = (int64_t)(((uint64_t)(a2) + (uint64_t)(INT64_C(1))));
pyf_layout(a0, v23, v24, a3, a4);
pyt_26 * v25 = v19;
py_nonnull(v25, "compiler/types.pylos", 595);
v19 = ((*v25)).f_next;
}
}
return;
}
py_nonnull(a1, "compiler/types.pylos", 600);
((*a1)).f_visiting = true;
py_nonnull(a1, "compiler/types.pylos", 601);
((*a1)).f_height = INT64_C(1);
int64_t v26 = INT64_C(60);
if ((uint64_t)v26 >= 64) py_fail("compiler/types.pylos", 602, "shift count out of range");
int64_t v27 = (int64_t)(((uint64_t)(INT64_C(1)) << v26));
py_nonnull(a1, "compiler/types.pylos", 603);
int32_t v28 = ((*a1)).f_kind;
bool v29 = (v28) == (11);
if (v29) {
py_nonnull(a1, "compiler/types.pylos", 604);
pyt_24 * v30 = ((*a1)).f_inner;
int64_t v31 = (int64_t)(((uint64_t)(a2) + (uint64_t)(INT64_C(1))));
pyf_layout(a0, v30, v31, a3, a4);
py_nonnull(a1, "compiler/types.pylos", 605);
int64_t v32 = ((*a1)).f_height;
py_nonnull(a1, "compiler/types.pylos", 605);
pyt_24 * v33 = ((*a1)).f_inner;
py_nonnull(v33, "compiler/types.pylos", 605);
int64_t v34 = (int64_t)(((uint64_t)(v32) + (uint64_t)(((*v33)).f_height)));
((*a1)).f_height = v34;
py_nonnull(a1, "compiler/types.pylos", 606);
pyt_24 * v35 = ((*a1)).f_inner;
py_nonnull(v35, "compiler/types.pylos", 606);
int64_t v36 = ((*v35)).f_size;
int64_t v37 = (int64_t)(((uint64_t)(v27) - (uint64_t)(INT64_C(1))));
py_nonnull(a1, "compiler/types.pylos", 606);
int64_t v38 = ((*a1)).f_count;
if (v38 == 0) py_fail("compiler/types.pylos", 606, "division by zero");
if ((v37) == INT64_MIN && v38 == -1) py_fail("compiler/types.pylos", 606, "integer division overflow");
int64_t v39 = (int64_t)((v37) / v38);
bool v40 = (v36) > (v39);
if (v40) {
pyf_too_large(a0, a1);
}
py_nonnull(a1, "compiler/types.pylos", 609);
py_nonnull(a1, "compiler/types.pylos", 609);
int64_t v41 = ((*a1)).f_count;
py_nonnull(a1, "compiler/types.pylos", 609);
pyt_24 * v42 = ((*a1)).f_inner;
py_nonnull(v42, "compiler/types.pylos", 609);
int64_t v43 = (int64_t)(((uint64_t)(v41) * (uint64_t)(((*v42)).f_size)));
((*a1)).f_size = v43;
py_nonnull(a1, "compiler/types.pylos", 610);
py_nonnull(a1, "compiler/types.pylos", 610);
pyt_24 * v44 = ((*a1)).f_inner;
py_nonnull(v44, "compiler/types.pylos", 610);
((*a1)).f_align = ((*v44)).f_align;
}
else {
py_nonnull(a1, "compiler/types.pylos", 611);
int32_t v45 = ((*a1)).f_kind;
bool v46 = (v45) == (10);
if (v46) {
py_nonnull(a1, "compiler/types.pylos", 612);
((*a1)).f_size = INT64_C(16);
py_nonnull(a1, "compiler/types.pylos", 613);
((*a1)).f_align = INT64_C(8);
}
else {
py_nonnull(a1, "compiler/types.pylos", 615);
((*a1)).f_align = INT64_C(1);
py_nonnull(a1, "compiler/types.pylos", 616);
pyt_26 * v47 = ((*a1)).f_fields;
pyt_26 * v48 = v47;
bool v49 = (v48) == (((pyt_26 *)NULL));
if (v49) {
py_nonnull(a1, "compiler/types.pylos", 618);
((*a1)).f_size = INT64_C(1);
}
for (;;) {
pyt_26 * v50 = v47;
bool v51 = (v50) != (((pyt_26 *)NULL));
if (!(v51)) break;
pyt_26 * v52 = v47;
py_nonnull(v52, "compiler/types.pylos", 621);
pyt_24 * v53 = ((*v52)).f_ty;
int64_t v54 = (int64_t)(((uint64_t)(a2) + (uint64_t)(INT64_C(1))));
pyf_layout(a0, v53, v54, a3, a4);
pyt_26 * v55 = v47;
py_nonnull(v55, "compiler/types.pylos", 622);
pyt_24 * v56 = ((*v55)).f_ty;
py_nonnull(v56, "compiler/types.pylos", 622);
int64_t v57 = ((*v56)).f_height;
py_nonnull(a1, "compiler/types.pylos", 622);
bool v58 = (v57) >= (((*a1)).f_height);
if (v58) {
py_nonnull(a1, "compiler/types.pylos", 623);
pyt_26 * v59 = v47;
py_nonnull(v59, "compiler/types.pylos", 623);
pyt_24 * v60 = ((*v59)).f_ty;
py_nonnull(v60, "compiler/types.pylos", 623);
int64_t v61 = (int64_t)(((uint64_t)(INT64_C(1)) + (uint64_t)(((*v60)).f_height)));
((*a1)).f_height = v61;
}
pyt_26 * v62 = v47;
py_nonnull(v62, "compiler/types.pylos", 625);
pyt_24 * v63 = ((*v62)).f_ty;
py_nonnull(v63, "compiler/types.pylos", 625);
int64_t v64 = ((*v63)).f_align;
py_nonnull(a1, "compiler/types.pylos", 626);
bool v65 = (v64) > (((*a1)).f_align);
if (v65) {
py_nonnull(a1, "compiler/types.pylos", 627);
((*a1)).f_align = v64;
}
py_nonnull(a1, "compiler/types.pylos", 629);
py_nonnull(a1, "compiler/types.pylos", 629);
int64_t v66 = ((*a1)).f_size;
int64_t v67 = pyf_align_size(v66, v64);
pyt_26 * v68 = v47;
py_nonnull(v68, "compiler/types.pylos", 629);
pyt_24 * v69 = ((*v68)).f_ty;
py_nonnull(v69, "compiler/types.pylos", 629);
int64_t v70 = (int64_t)(((uint64_t)(v67) + (uint64_t)(((*v69)).f_size)));
((*a1)).f_size = v70;
py_nonnull(a1, "compiler/types.pylos", 630);
int64_t v71 = ((*a1)).f_size;
bool v72 = (v71) >= (v27);
if (v72) {
pyf_too_large(a0, a1);
}
pyt_26 * v73 = v47;
py_nonnull(v73, "compiler/types.pylos", 633);
v47 = ((*v73)).f_next;
}
py_nonnull(a1, "compiler/types.pylos", 635);
py_nonnull(a1, "compiler/types.pylos", 635);
int64_t v74 = ((*a1)).f_size;
py_nonnull(a1, "compiler/types.pylos", 635);
int64_t v75 = ((*a1)).f_align;
int64_t v76 = pyf_align_size(v74, v75);
((*a1)).f_size = v76;
py_nonnull(a1, "compiler/types.pylos", 636);
int64_t v77 = ((*a1)).f_size;
bool v78 = (v77) >= (v27);
if (v78) {
pyf_too_large(a0, a1);
}
}
}
py_nonnull(a1, "compiler/types.pylos", 640);
((*a1)).f_visiting = false;
py_nonnull(a0, "compiler/types.pylos", 641);
if (((*a0)).f_checking) {
return;
}
py_nonnull(a0, "compiler/types.pylos", 644);
pyt_10 * v79 = ((*a0)).f_mem;
py_nonnull(a1, "compiler/types.pylos", 644);
py_str v80 = ((*a1)).f_c;
py_str v81 = pyf_cat3(v79, ((py_str){(const uint8_t *)"struct ", 7}), v80, ((py_str){(const uint8_t *)" {\012", 3}));
pyf_put(a4, v81);
py_nonnull(a1, "compiler/types.pylos", 645);
int32_t v82 = ((*a1)).f_kind;
bool v83 = (v82) == (11);
if (v83) {
py_nonnull(a0, "compiler/types.pylos", 646);
pyt_10 * v84 = ((*a0)).f_mem;
py_nonnull(a1, "compiler/types.pylos", 646);
pyt_24 * v85 = ((*a1)).f_inner;
py_nonnull(v85, "compiler/types.pylos", 646);
py_str v86 = ((*v85)).f_c;
py_nonnull(a0, "compiler/types.pylos", 646);
pyt_10 * v87 = ((*a0)).f_mem;
py_nonnull(a1, "compiler/types.pylos", 646);
int64_t v88 = ((*a1)).f_count;
py_str v89 = pyf_number(v87, v88);
py_str v90 = pyf_cat4(v84, v86, ((py_str){(const uint8_t *)" data[", 6}), v89, ((py_str){(const uint8_t *)"];\012", 3}));
pyf_put(a4, v90);
}
else {
py_nonnull(a1, "compiler/types.pylos", 647);
int32_t v91 = ((*a1)).f_kind;
bool v92 = (v91) == (10);
if (v92) {
py_nonnull(a0, "compiler/types.pylos", 648);
pyt_10 * v93 = ((*a0)).f_mem;
py_nonnull(a1, "compiler/types.pylos", 648);
pyt_24 * v94 = ((*a1)).f_inner;
py_nonnull(v94, "compiler/types.pylos", 648);
py_str v95 = ((*v94)).f_c;
py_str v96 = pyf_cat(v93, v95, ((py_str){(const uint8_t *)" *data;\012int64_t len;\012", 21}));
pyf_put(a4, v96);
}
else {
py_nonnull(a1, "compiler/types.pylos", 650);
pyt_26 * v97 = ((*a1)).f_fields;
pyt_26 * v98 = v97;
bool v99 = (v98) == (((pyt_26 *)NULL));
if (v99) {
pyf_put(a4, ((py_str){(const uint8_t *)"uint8_t empty;\012", 15}));
}
for (;;) {
pyt_26 * v100 = v97;
bool v101 = (v100) != (((pyt_26 *)NULL));
if (!(v101)) break;
py_nonnull(a0, "compiler/types.pylos", 655);
pyt_10 * v102 = ((*a0)).f_mem;
pyt_26 * v103 = v97;
py_nonnull(v103, "compiler/types.pylos", 655);
pyt_24 * v104 = ((*v103)).f_ty;
py_nonnull(v104, "compiler/types.pylos", 655);
py_str v105 = ((*v104)).f_c;
pyt_26 * v106 = v97;
py_nonnull(v106, "compiler/types.pylos", 655);
py_str v107 = ((*v106)).f_name;
py_str v108 = pyf_cat4(v102, v105, ((py_str){(const uint8_t *)" f_", 3}), v107, ((py_str){(const uint8_t *)";\012", 2}));
pyf_put(a4, v108);
pyt_26 * v109 = v97;
py_nonnull(v109, "compiler/types.pylos", 656);
v97 = ((*v109)).f_next;
}
}
}
pyf_put(a4, ((py_str){(const uint8_t *)"};\012", 3}));
}

static void pyf_definitions(pyt_29 * a0, pyt_12 * a1) {
py_nonnull(a0, "compiler/types.pylos", 663);
pyt_24 * v1 = ((*a0)).f_aggregates;
py_nonnull(a0, "compiler/types.pylos", 664);
bool v2 = ((bool)!(((*a0)).f_checking));
if (v2) {
for (;;) {
pyt_24 * v3 = v1;
bool v4 = (v3) != (((pyt_24 *)NULL));
if (!(v4)) break;
py_nonnull(a0, "compiler/types.pylos", 666);
pyt_10 * v5 = ((*a0)).f_mem;
pyt_24 * v6 = v1;
py_nonnull(v6, "compiler/types.pylos", 666);
py_str v7 = ((*v6)).f_c;
pyt_24 * v8 = v1;
py_nonnull(v8, "compiler/types.pylos", 666);
py_str v9 = ((*v8)).f_c;
py_str v10 = pyf_cat5(v5, ((py_str){(const uint8_t *)"typedef struct ", 15}), v7, ((py_str){(const uint8_t *)" ", 1}), v9, ((py_str){(const uint8_t *)";\012", 2}));
pyf_put(a1, v10);
pyt_24 * v11 = v1;
py_nonnull(v11, "compiler/types.pylos", 667);
v1 = ((*v11)).f_next;
}
}
py_nonnull(a0, "compiler/types.pylos", 670);
v1 = ((*a0)).f_aggregates;
for (;;) {
pyt_24 * v12 = v1;
bool v13 = (v12) != (((pyt_24 *)NULL));
if (!(v13)) break;
pyt_24 * v14 = v1;
pyt_24 * v15 = v1;
pyf_layout(a0, v14, INT64_C(0), v15, a1);
pyt_24 * v16 = v1;
py_nonnull(v16, "compiler/types.pylos", 673);
v1 = ((*v16)).f_next;
}
}

static bool pyf_braced_list(int32_t a0) {
bool v1 = (a0) == (2);
bool v2 = v1;
if (!v2) {
bool v3 = (a0) == (3);
v2 = v3;
}
bool v4 = v2;
if (!v4) {
bool v5 = (a0) == (4);
v4 = v5;
}
return v4;
}

static bool pyf_expanded(int32_t a0) {
bool v1 = (a0) == (1);
bool v2 = v1;
if (!v2) {
bool v3 = pyf_braced_list(a0);
v2 = v3;
}
return v2;
}

static py_str pyf_delimiter(int32_t a0) {
bool v1 = (a0) == (0);
if (v1) {
return ((py_str){NULL, 0});
}
bool v2 = (a0) == (6);
bool v3 = v2;
if (!v3) {
bool v4 = (a0) == (7);
v3 = v4;
}
bool v5 = v3;
if (!v5) {
bool v6 = (a0) == (8);
v5 = v6;
}
if (v5) {
return ((py_str){(const uint8_t *)")", 1});
}
bool v7 = (a0) == (9);
bool v8 = v7;
if (!v8) {
bool v9 = (a0) == (10);
v8 = v9;
}
bool v10 = v8;
if (!v10) {
bool v11 = (a0) == (11);
v10 = v11;
}
if (v10) {
return ((py_str){(const uint8_t *)"]", 1});
}
return ((py_str){(const uint8_t *)"}", 1});
}

static bool pyf_dot_operator(py_str a0) {
bool v1 = py_str_eq(a0, ((py_str){(const uint8_t *)".", 1}));
bool v2 = v1;
if (!v2) {
bool v3 = py_str_eq(a0, ((py_str){(const uint8_t *)"..", 2}));
v2 = v3;
}
bool v4 = v2;
if (!v4) {
bool v5 = py_str_eq(a0, ((py_str){(const uint8_t *)"..=", 3}));
v4 = v5;
}
return v4;
}

static bool pyf_needs_space(pyt_32 a0, py_str a1) {
py_str v1 = (a0).f_spelling;
bool v2 = py_str_eq(a1, ((py_str){(const uint8_t *)",", 1}));
bool v3 = v2;
if (!v3) {
bool v4 = py_str_eq(a1, ((py_str){(const uint8_t *)";", 1}));
v3 = v4;
}
bool v5 = v3;
if (!v5) {
bool v6 = py_str_eq(a1, ((py_str){(const uint8_t *)":", 1}));
v5 = v6;
}
bool v7 = v5;
if (!v7) {
bool v8 = py_str_eq(a1, ((py_str){(const uint8_t *)")", 1}));
v7 = v8;
}
bool v9 = v7;
if (!v9) {
bool v10 = py_str_eq(a1, ((py_str){(const uint8_t *)"]", 1}));
v9 = v10;
}
bool v11 = v9;
if (!v11) {
bool v12 = py_str_eq(v1, ((py_str){(const uint8_t *)"(", 1}));
v11 = v12;
}
bool v13 = v11;
if (!v13) {
bool v14 = py_str_eq(v1, ((py_str){(const uint8_t *)"[", 1}));
v13 = v14;
}
if (v13) {
return false;
}
bool v15 = py_str_eq(a1, ((py_str){(const uint8_t *)"}", 1}));
if (v15) {
bool v16 = !py_str_eq(v1, ((py_str){(const uint8_t *)"{", 1}));
return v16;
}
bool v17 = pyf_dot_operator(v1);
bool v18 = v17;
if (!v18) {
bool v19 = pyf_dot_operator(a1);
v18 = v19;
}
if (v18) {
int64_t v20 = (v1).len;
int64_t v21 = (int64_t)(((uint64_t)(v20) - (uint64_t)(INT64_C(1))));
int64_t v22 = py_index(v21, (v1).len, "compiler/fmt.pylos", 65);
uint8_t v23 = (v1).data[v22];
bool v24 = (v23) == (UINT64_C(46));
bool v25 = v24;
if (v25) {
int64_t v26 = py_index(INT64_C(0), (a1).len, "compiler/fmt.pylos", 65);
uint8_t v27 = (a1).data[v26];
bool v28 = (v27) == (UINT64_C(46));
v25 = v28;
}
bool v29 = v25;
if (!v29) {
bool v30 = py_str_eq(v1, ((py_str){(const uint8_t *)".", 1}));
bool v31 = v30;
if (v31) {
int64_t v32 = py_index(INT64_C(0), (a1).len, "compiler/fmt.pylos", 66);
uint8_t v33 = (a1).data[v32];
bool v34 = pyf_lex_decimal(v33);
v31 = v34;
}
v29 = v31;
}
bool v35 = v29;
if (!v35) {
bool v36 = py_str_eq(v1, ((py_str){(const uint8_t *)"..", 2}));
bool v37 = v36;
if (v37) {
int64_t v38 = py_index(INT64_C(0), (a1).len, "compiler/fmt.pylos", 66);
uint8_t v39 = (a1).data[v38];
bool v40 = (v39) == (UINT64_C(61));
v37 = v40;
}
v35 = v37;
}
return v35;
}
if ((a0).f_prefix) {
bool v41 = py_str_eq(v1, ((py_str){(const uint8_t *)"&", 1}));
bool v42 = v41;
if (v42) {
int64_t v43 = py_index(INT64_C(0), (a1).len, "compiler/fmt.pylos", 69);
uint8_t v44 = (a1).data[v43];
bool v45 = (v44) == (UINT64_C(38));
v42 = v45;
}
bool v46 = v42;
if (!v46) {
int64_t v47 = py_index(INT64_C(0), (a1).len, "compiler/fmt.pylos", 69);
uint8_t v48 = (a1).data[v47];
bool v49 = (v48) == (UINT64_C(61));
v46 = v49;
}
return v46;
}
bool v50 = py_str_eq(a1, ((py_str){(const uint8_t *)"(", 1}));
bool v51 = v50;
if (!v51) {
bool v52 = py_str_eq(a1, ((py_str){(const uint8_t *)"[", 1}));
v51 = v52;
}
bool v53 = v51;
if (v53) {
v53 = (a0).f_operand;
}
bool v54 = v53;
if (v54) {
bool v55 = ((bool)!((a0).f_ty));
v54 = v55;
}
bool v56 = ((bool)!(v54));
return v56;
}

static bool pyf_operand_word(py_str a0) {
bool v1;
do {
bool v2 = py_str_eq(a0, ((py_str){(const uint8_t *)"return", 6}));
if (v2) {
v1 = false;
break;
}
bool v3 = py_str_eq(a0, ((py_str){(const uint8_t *)"defer", 5}));
if (v3) {
v1 = false;
break;
}
bool v4 = py_str_eq(a0, ((py_str){(const uint8_t *)"if", 2}));
if (v4) {
v1 = false;
break;
}
bool v5 = py_str_eq(a0, ((py_str){(const uint8_t *)"else", 4}));
if (v5) {
v1 = false;
break;
}
bool v6 = py_str_eq(a0, ((py_str){(const uint8_t *)"while", 5}));
if (v6) {
v1 = false;
break;
}
bool v7 = py_str_eq(a0, ((py_str){(const uint8_t *)"for", 3}));
if (v7) {
v1 = false;
break;
}
bool v8 = py_str_eq(a0, ((py_str){(const uint8_t *)"in", 2}));
if (v8) {
v1 = false;
break;
}
bool v9 = py_str_eq(a0, ((py_str){(const uint8_t *)"match", 5}));
if (v9) {
v1 = false;
break;
}
bool v10 = py_str_eq(a0, ((py_str){(const uint8_t *)"spawn", 5}));
if (v10) {
v1 = false;
break;
}
bool v11 = py_str_eq(a0, ((py_str){(const uint8_t *)"as", 2}));
if (v11) {
v1 = false;
break;
}
bool v12 = py_str_eq(a0, ((py_str){(const uint8_t *)"and", 3}));
if (v12) {
v1 = false;
break;
}
bool v13 = py_str_eq(a0, ((py_str){(const uint8_t *)"or", 2}));
if (v13) {
v1 = false;
break;
}
bool v14 = py_str_eq(a0, ((py_str){(const uint8_t *)"not", 3}));
if (v14) {
v1 = false;
break;
}
bool v15 = py_str_eq(a0, ((py_str){(const uint8_t *)"by", 2}));
if (v15) {
v1 = false;
break;
}
{
v1 = true;
break;
}
} while (0);
return v1;
}

static int32_t pyf_next_group(pyt_31 * a0, py_str a1, py_str a2, bool a3, bool a4) {
bool v1 = py_str_eq(a1, ((py_str){(const uint8_t *)"else", 4}));
bool v2 = v1;
if (v2) {
bool v3 = !py_str_eq(a2, ((py_str){(const uint8_t *)"{", 1}));
v2 = v3;
}
bool v4 = v2;
if (v4) {
bool v5 = !py_str_eq(a2, ((py_str){(const uint8_t *)"if", 2}));
v4 = v5;
}
if (v4) {
py_nonnull(a0, "compiler/fmt.pylos", 97);
((*a0)).f_header = 0;
}
bool v6 = py_str_eq(a2, ((py_str){(const uint8_t *)"struct", 6}));
if (v6) {
py_nonnull(a0, "compiler/fmt.pylos", 100);
((*a0)).f_header = 2;
}
else {
bool v7 = py_str_eq(a2, ((py_str){(const uint8_t *)"enum", 4}));
if (v7) {
py_nonnull(a0, "compiler/fmt.pylos", 102);
((*a0)).f_header = 3;
}
else {
bool v8 = py_str_eq(a2, ((py_str){(const uint8_t *)"match", 5}));
if (v8) {
py_nonnull(a0, "compiler/fmt.pylos", 104);
int64_t v9 = ((*a0)).f_matches;
int64_t v10 = (int64_t)(((uint64_t)(v9) + (uint64_t)(INT64_C(1))));
((*a0)).f_matches = v10;
}
else {
bool v11 = py_str_eq(a2, ((py_str){(const uint8_t *)"fn", 2}));
if (v11) {
py_nonnull(a0, "compiler/fmt.pylos", 106);
((*a0)).f_header = 6;
bool v12 = py_str_eq(a1, ((py_str){(const uint8_t *)"extern", 6}));
if (v12) {
py_nonnull(a0, "compiler/fmt.pylos", 108);
((*a0)).f_header = 7;
}
}
else {
bool v13 = py_str_eq(a2, ((py_str){(const uint8_t *)"if", 2}));
bool v14 = v13;
if (!v14) {
bool v15 = py_str_eq(a2, ((py_str){(const uint8_t *)"else", 4}));
v14 = v15;
}
bool v16 = v14;
if (!v16) {
bool v17 = py_str_eq(a2, ((py_str){(const uint8_t *)"while", 5}));
v16 = v17;
}
bool v18 = v16;
if (!v18) {
bool v19 = py_str_eq(a2, ((py_str){(const uint8_t *)"for", 3}));
v18 = v19;
}
bool v20 = v18;
if (!v20) {
bool v21 = py_str_eq(a2, ((py_str){(const uint8_t *)"test", 4}));
v20 = v21;
}
if (v20) {
py_nonnull(a0, "compiler/fmt.pylos", 111);
((*a0)).f_header = 1;
}
else {
bool v22 = py_str_eq(a2, ((py_str){(const uint8_t *)"(", 1}));
if (v22) {
py_nonnull(a0, "compiler/fmt.pylos", 113);
int32_t v23 = ((*a0)).f_header;
bool v24 = (v23) == (6);
if (v24) {
py_nonnull(a0, "compiler/fmt.pylos", 114);
((*a0)).f_header = 1;
return 6;
}
py_nonnull(a0, "compiler/fmt.pylos", 117);
int32_t v25 = ((*a0)).f_header;
bool v26 = (v25) == (7);
if (v26) {
py_nonnull(a0, "compiler/fmt.pylos", 118);
((*a0)).f_header = 0;
return 7;
}
return 8;
}
else {
bool v27 = py_str_eq(a2, ((py_str){(const uint8_t *)"[", 1}));
if (v27) {
if (a3) {
return 9;
}
if (a4) {
return 10;
}
return 11;
}
else {
bool v28 = py_str_eq(a2, ((py_str){(const uint8_t *)"{", 1}));
if (v28) {
py_nonnull(a0, "compiler/fmt.pylos", 131);
int64_t v29 = ((*a0)).f_matches;
bool v30 = (v29) > (INT64_C(0));
if (v30) {
py_nonnull(a0, "compiler/fmt.pylos", 132);
int64_t v31 = ((*a0)).f_matches;
int64_t v32 = (int64_t)(((uint64_t)(v31) - (uint64_t)(INT64_C(1))));
((*a0)).f_matches = v32;
return 4;
}
py_nonnull(a0, "compiler/fmt.pylos", 135);
int32_t v33 = ((*a0)).f_header;
py_nonnull(a0, "compiler/fmt.pylos", 136);
((*a0)).f_header = 0;
bool v34 = (v33) == (0);
if (v34) {
return 5;
}
return v33;
}
else {
bool v35 = py_str_eq(a2, ((py_str){(const uint8_t *)"=>", 2}));
bool v36 = v35;
if (!v36) {
bool v37 = py_str_eq(a2, ((py_str){(const uint8_t *)";", 1}));
v36 = v37;
}
if (v36) {
py_nonnull(a0, "compiler/fmt.pylos", 142);
((*a0)).f_header = 0;
}
}
}
}
}
}
}
}
}
return 0;
}

static py_str pyf_format_source(pyt_8 * a0) {
pyt_34 v1 = pyf_lex(a0);
py_nonnull(a0, "compiler/fmt.pylos", 149);
pyt_10 * v2 = ((*a0)).f_mem;
pyt_12 v3 = pyf_buffer(v2);
py_nonnull(a0, "compiler/fmt.pylos", 150);
py_str v4 = ((*a0)).f_text;
int64_t v5 = (v4).len;
pyf_reserve((&(v3)), v5);
pyt_49 v6 = (pyt_49){py_alloc(sizeof(pyt_31), INT64_C(257), "compiler/fmt.pylos", 151), INT64_C(257)};
int64_t v7 = INT64_C(0);
pyt_32 v8 = {0};
v8.f_spelling = ((py_str){NULL, 0});
v8.f_operand = false;
v8.f_prefix = false;
v8.f_ty = false;
v8.f_type_name = false;
int64_t v9 = INT64_C(0);
bool v10 = false;
bool v11 = false;
for (int64_t v12 = 0; v12 < (v1).len; ++v12) {
pyt_6 v13 = (v1).data[v12];
bool v14 = ((v13).f_kind) == (8);
if (v14) {
break;
}
bool v15 = ((v13).f_kind) == (5);
if (v15) {
int64_t v16 = v9;
bool v17 = (v16) < (INT64_C(2));
if (v17) {
int64_t v18 = v9;
int64_t v19 = (int64_t)(((uint64_t)(v18) + (uint64_t)(INT64_C(1))));
v9 = v19;
}
continue;
}
py_nonnull(a0, "compiler/fmt.pylos", 168);
py_str v20 = ((*a0)).f_text;
py_bounds((v13).f_start, (v13).f_end, (v20).len, "compiler/fmt.pylos", 168);
py_str v21 = (py_str){(v13).f_start ? (v20).data + (v13).f_start : (v20).data, (v13).f_end - (v13).f_start};
bool v22 = ((v13).f_kind) == (6);
bool v23 = v22;
if (!v23) {
bool v24 = ((v13).f_kind) == (7);
v23 = v24;
}
bool v25 = py_str_eq(v21, ((py_str){(const uint8_t *)")", 1}));
bool v26 = v25;
if (!v26) {
bool v27 = py_str_eq(v21, ((py_str){(const uint8_t *)"]", 1}));
v26 = v27;
}
bool v28 = v26;
if (!v28) {
bool v29 = py_str_eq(v21, ((py_str){(const uint8_t *)"}", 1}));
v28 = v29;
}
int64_t v30 = py_index(v7, (v6).len, "compiler/fmt.pylos", 171);
int32_t v31 = ((v6).data[v30]).f_group;
if (v28) {
py_str v32 = pyf_delimiter(v31);
bool v33 = !py_str_eq(v32, v21);
if (v33) {
py_nonnull(a0, "compiler/fmt.pylos", 174);
pyt_10 * v34 = ((*a0)).f_mem;
py_str v35 = pyf_cat3(v34, ((py_str){(const uint8_t *)"unexpected '", 12}), v21, ((py_str){(const uint8_t *)"'", 1}));
pyf_fail(a0, (v13).f_start, v35);
}
int64_t v36 = v7;
int64_t v37 = (int64_t)(((uint64_t)(v36) - (uint64_t)(INT64_C(1))));
v7 = v37;
}
py_str v38 = (v8).f_spelling;
bool v39 = v28;
if (v39) {
bool v40 = pyf_expanded(v31);
v39 = v40;
}
bool v41 = v39;
if (v41) {
bool v42 = !py_str_eq(v38, ((py_str){(const uint8_t *)"{", 1}));
bool v43 = v42;
if (!v43) {
v43 = v11;
}
v41 = v43;
}
int64_t v44 = (v3).f_size;
bool v45 = (v44) != (INT64_C(0));
if (v45) {
int64_t v46 = v9;
bool v47 = (v46) > (INT64_C(0));
bool v48 = v47;
if (!v48) {
v48 = v41;
}
bool v49 = v48;
if (!v49) {
bool v50 = v10;
if (v50) {
bool v51 = ((bool)!(v23));
v50 = v51;
}
bool v52 = v50;
if (v52) {
bool v53 = ((bool)!(v28));
v52 = v53;
}
v49 = v52;
}
if (v49) {
pyf_push_byte((&(v3)), UINT64_C(10));
int64_t v54 = v9;
bool v55 = (v54) == (INT64_C(2));
if (v55) {
pyf_push_byte((&(v3)), UINT64_C(10));
}
int64_t v56 = v7;
for (int64_t v57 = INT64_C(0); v57 < v56; ++v57) {
pyf_put((&(v3)), ((py_str){(const uint8_t *)"    ", 4}));
}
}
else {
bool v58 = v23;
if (!v58) {
bool v59 = v11;
if (v59) {
bool v60 = !py_str_eq(v21, ((py_str){(const uint8_t *)",", 1}));
v59 = v60;
}
bool v61 = v59;
if (v61) {
bool v62 = !py_str_eq(v21, ((py_str){(const uint8_t *)";", 1}));
v61 = v62;
}
bool v63 = v61;
if (v63) {
bool v64 = !py_str_eq(v21, ((py_str){(const uint8_t *)")", 1}));
v63 = v64;
}
bool v65 = v63;
if (v65) {
bool v66 = !py_str_eq(v21, ((py_str){(const uint8_t *)"]", 1}));
v65 = v66;
}
v58 = v65;
}
bool v67 = v58;
if (!v67) {
bool v68 = ((bool)!(v11));
bool v69 = v68;
if (v69) {
pyt_32 v70 = v8;
bool v71 = pyf_needs_space(v70, v21);
v69 = v71;
}
v67 = v69;
}
if (v67) {
pyf_push_byte((&(v3)), UINT64_C(32));
}
}
}
int64_t v72 = v9;
bool v73 = (v72) > (INT64_C(0));
v9 = INT64_C(0);
pyf_put((&(v3)), v21);
v11 = v23;
if (v11) {
continue;
}
int64_t v74 = py_index(v7, (v6).len, "compiler/fmt.pylos", 202);
bool v75 = (v8).f_ty;
bool v76 = (v8).f_type_name;
int32_t v77 = pyf_next_group((&((v6).data[v74])), v38, v21, v75, v76);
bool v78 = (v77) != (0);
if (v78) {
int64_t v79 = v7;
bool v80 = (v79) == (INT64_C(256));
if (v80) {
pyf_fail(a0, (v13).f_start, ((py_str){(const uint8_t *)"nesting too deep", 16}));
}
int64_t v81 = v7;
int64_t v82 = (int64_t)(((uint64_t)(v81) + (uint64_t)(INT64_C(1))));
v7 = v82;
int64_t v83 = py_index(v7, (v6).len, "compiler/fmt.pylos", 208);
pyt_31 v84 = {0};
v84.f_group = v77;
v84.f_header = 0;
v84.f_matches = INT64_C(0);
(v6).data[v83] = v84;
}
bool v85 = pyf_expanded(v77);
bool v86 = v85;
if (!v86) {
bool v87 = py_str_eq(v21, ((py_str){(const uint8_t *)",", 1}));
bool v88 = v87;
if (v88) {
bool v89 = pyf_braced_list(v31);
v88 = v89;
}
v86 = v88;
}
bool v90 = v86;
if (!v90) {
bool v91 = py_str_eq(v21, ((py_str){(const uint8_t *)";", 1}));
bool v92 = v91;
if (v92) {
bool v93 = (v31) == (0);
bool v94 = v93;
if (!v94) {
bool v95 = pyf_expanded(v31);
v94 = v95;
}
v92 = v94;
}
v90 = v92;
}
v10 = v90;
bool v96 = ((v13).f_kind) == (0);
bool v97 = (v31) == (6);
bool v98 = v97;
if (!v98) {
bool v99 = (v31) == (7);
v98 = v99;
}
bool v100 = v98;
if (!v100) {
bool v101 = (v31) == (2);
v100 = v101;
}
bool v102 = v96;
if (v102) {
bool v103 = py_str_eq(v38, ((py_str){(const uint8_t *)"let", 3}));
bool v104 = v103;
if (!v104) {
bool v105 = py_str_eq(v38, ((py_str){(const uint8_t *)"var", 3}));
v104 = v105;
}
bool v106 = v104;
if (!v106) {
bool v107 = py_str_eq(v38, ((py_str){(const uint8_t *)"const", 5}));
v106 = v107;
}
bool v108 = v106;
if (!v108) {
bool v109 = v100;
if (v109) {
bool v110 = py_str_eq(v38, ((py_str){(const uint8_t *)"(", 1}));
bool v111 = v110;
if (!v111) {
bool v112 = py_str_eq(v38, ((py_str){(const uint8_t *)"{", 1}));
v111 = v112;
}
bool v113 = v111;
if (!v113) {
bool v114 = py_str_eq(v38, ((py_str){(const uint8_t *)",", 1}));
v113 = v114;
}
bool v115 = v113;
if (!v115) {
bool v116 = py_str_eq(v38, ((py_str){(const uint8_t *)";", 1}));
v115 = v116;
}
bool v117 = v115;
if (!v117) {
v117 = v73;
}
v109 = v117;
}
v108 = v109;
}
v102 = v108;
}
bool v118 = py_str_eq(v21, ((py_str){(const uint8_t *)"!", 1}));
bool v119 = v118;
if (!v119) {
bool v120 = py_str_eq(v21, ((py_str){(const uint8_t *)"~", 1}));
v119 = v120;
}
bool v121 = v119;
if (!v121) {
bool v122 = py_str_eq(v21, ((py_str){(const uint8_t *)"@", 1}));
v121 = v122;
}
bool v123 = v121;
if (!v123) {
bool v124 = py_str_eq(v21, ((py_str){(const uint8_t *)"\077", 1}));
v123 = v124;
}
bool v125 = v123;
if (!v125) {
bool v126 = py_str_eq(v21, ((py_str){(const uint8_t *)"-", 1}));
bool v127 = v126;
if (!v127) {
bool v128 = py_str_eq(v21, ((py_str){(const uint8_t *)"+", 1}));
v127 = v128;
}
bool v129 = v127;
if (!v129) {
bool v130 = py_str_eq(v21, ((py_str){(const uint8_t *)"&", 1}));
v129 = v130;
}
bool v131 = v129;
if (!v131) {
bool v132 = py_str_eq(v21, ((py_str){(const uint8_t *)"*", 1}));
v131 = v132;
}
bool v133 = v131;
if (v133) {
bool v134 = v73;
if (!v134) {
bool v135 = ((bool)!((v8).f_operand));
v134 = v135;
}
bool v136 = v134;
if (!v136) {
v136 = (v8).f_ty;
}
v133 = v136;
}
v125 = v133;
}
bool v137 = py_str_eq(v21, ((py_str){(const uint8_t *)"]", 1}));
bool v138 = v137;
if (v138) {
bool v139 = (v31) == (9);
v138 = v139;
}
bool v140 = v96;
if (v140) {
bool v141 = pyf_operand_word(v21);
v140 = v141;
}
bool v142 = v140;
if (!v142) {
bool v143 = ((v13).f_kind) == (1);
v142 = v143;
}
bool v144 = v142;
if (!v144) {
bool v145 = ((v13).f_kind) == (2);
v144 = v145;
}
bool v146 = v144;
if (!v146) {
bool v147 = ((v13).f_kind) == (3);
v146 = v147;
}
bool v148 = v146;
if (!v148) {
bool v149 = py_str_eq(v21, ((py_str){(const uint8_t *)")", 1}));
v148 = v149;
}
bool v150 = v148;
if (!v150) {
bool v151 = py_str_eq(v21, ((py_str){(const uint8_t *)"]", 1}));
v150 = v151;
}
bool v152 = v150;
if (!v152) {
bool v153 = py_str_eq(v21, ((py_str){(const uint8_t *)"}", 1}));
v152 = v153;
}
bool v154 = v102;
if (!v154) {
v154 = v138;
}
bool v155 = v154;
if (!v155) {
bool v156 = py_str_eq(v21, ((py_str){(const uint8_t *)"->", 2}));
v155 = v156;
}
bool v157 = v155;
if (!v157) {
bool v158 = py_str_eq(v21, ((py_str){(const uint8_t *)"as", 2}));
v157 = v158;
}
bool v159 = v157;
if (!v159) {
bool v160 = py_str_eq(v21, ((py_str){(const uint8_t *)":", 1}));
v159 = v160;
}
bool v161 = v159;
if (!v161) {
bool v162 = py_str_eq(v21, ((py_str){(const uint8_t *)"(", 1}));
bool v163 = v162;
if (v163) {
bool v164 = py_str_eq(v38, ((py_str){(const uint8_t *)"alloc", 5}));
bool v165 = v164;
if (!v165) {
bool v166 = py_str_eq(v38, ((py_str){(const uint8_t *)"sizeof", 6}));
v165 = v166;
}
v163 = v165;
}
v161 = v163;
}
bool v167 = v161;
if (!v167) {
bool v168 = py_str_eq(v21, ((py_str){(const uint8_t *)"*", 1}));
bool v169 = v168;
if (!v169) {
bool v170 = py_str_eq(v21, ((py_str){(const uint8_t *)"\077", 1}));
v169 = v170;
}
bool v171 = v169;
if (v171) {
v171 = (v8).f_ty;
}
v167 = v171;
}
bool v172 = v167;
if (!v172) {
bool v173 = (v77) == (10);
v172 = v173;
}
bool v174 = v172;
if (!v174) {
bool v175 = py_str_eq(v21, ((py_str){(const uint8_t *)",", 1}));
bool v176 = v175;
if (v176) {
bool v177 = (v31) == (10);
v176 = v177;
}
v174 = v176;
}
pyt_32 v178 = {0};
v178.f_spelling = v21;
v178.f_operand = v152;
bool v179 = v125;
if (!v179) {
v179 = v138;
}
v178.f_prefix = v179;
v178.f_ty = v174;
bool v180 = v96;
if (v180) {
v180 = (v8).f_ty;
}
bool v181 = v180;
if (v181) {
bool v182 = ((bool)!(v102));
v181 = v182;
}
v178.f_type_name = v181;
v8 = v178;
}
int64_t v183 = v7;
bool v184 = (v183) != (INT64_C(0));
if (v184) {
py_nonnull(a0, "compiler/fmt.pylos", 227);
py_str v185 = ((*a0)).f_text;
int64_t v186 = (v185).len;
py_nonnull(a0, "compiler/fmt.pylos", 227);
pyt_10 * v187 = ((*a0)).f_mem;
int64_t v188 = py_index(v7, (v6).len, "compiler/fmt.pylos", 227);
int32_t v189 = ((v6).data[v188]).f_group;
py_str v190 = pyf_delimiter(v189);
py_str v191 = pyf_cat3(v187, ((py_str){(const uint8_t *)"expected '", 10}), v190, ((py_str){(const uint8_t *)"'", 1}));
pyf_fail(a0, v186, v191);
}
int64_t v192 = (v3).f_size;
bool v193 = (v192) > (INT64_C(0));
if (v193) {
pyf_push_byte((&(v3)), UINT64_C(10));
}
py_str v194 = pyf_content((&(v3)));
{
free((void *)(v6).data);
}
return v194;
}

int main(int argc, char **argv) {
py_start(argc, argv);
{
pyc_driver_help = ((py_str){(const uint8_t *)"Pylos \342\200\224 scripts and native programs\012\012  pylos guide                      Learn the whole language on one page. Start here\012  pylos FILE [ARGS...]             Run a script\012  pylos check [--json] FILE        Check types and imports without a C compiler\012  pylos build FILE [-o PATH]       Build an optimized executable in build/\012  pylos test FILE                  Run tests in the file and its imports\012  pylos fmt [--check] FILE...      Format source or report changes\012  pylos emit-c FILE [-o PATH]      Write self-contained C11\012\012Start with pylos hello.pylos or pipe source to pylos -\012Use pylos COMMAND --help for options or pylos --version for the version.", 654});
}
{
pyt_40 v1;
v1.data[0] = ((py_str){(const uint8_t *)"SDKROOT", 7});
v1.data[1] = ((py_str){(const uint8_t *)"DEVELOPER_DIR", 13});
v1.data[2] = ((py_str){(const uint8_t *)"MACOSX_DEPLOYMENT_TARGET", 24});
v1.data[3] = ((py_str){(const uint8_t *)"CPATH", 5});
v1.data[4] = ((py_str){(const uint8_t *)"C_INCLUDE_PATH", 14});
v1.data[5] = ((py_str){(const uint8_t *)"LIBRARY_PATH", 12});
v1.data[6] = ((py_str){(const uint8_t *)"COMPILER_PATH", 13});
v1.data[7] = ((py_str){(const uint8_t *)"GCC_EXEC_PREFIX", 15});
v1.data[8] = ((py_str){(const uint8_t *)"CCC_OVERRIDE_OPTIONS", 20});
pyc_native_settings = v1;
}
{
pyt_41 v1;
v1.data[0] = ((py_str){(const uint8_t *)"std/io", 6});
v1.data[1] = ((py_str){(const uint8_t *)"std/list", 8});
v1.data[2] = ((py_str){(const uint8_t *)"std/map", 7});
v1.data[3] = ((py_str){(const uint8_t *)"std/math", 8});
v1.data[4] = ((py_str){(const uint8_t *)"std/sort", 8});
v1.data[5] = ((py_str){(const uint8_t *)"std/text", 8});
v1.data[6] = ((py_str){(const uint8_t *)"std/time", 8});
pyc_standard_modules = v1;
}
{
pyc_runtime_header = ((py_str){(const uint8_t *)"/* Embedded POSIX runtime. Strings and slices are borrowed (pointer, length)\012 * views. Only the original allocation can be passed to free. */\012#ifndef _POSIX_C_SOURCE\012#define _POSIX_C_SOURCE 200809L\012#endif\012#include <errno.h>\012#include <inttypes.h>\012#include <limits.h>\012#include <math.h>\012#include <pthread.h>\012#include <stdbool.h>\012#include <stdint.h>\012#include <stdio.h>\012#include <stdlib.h>\012#include <string.h>\012#include <time.h>\012#include <unistd.h>\012\012/* A sanitized run looks for invalid memory use on every platform. Leaks would\012 * replace the program's own exit status, so finding them is a separate choice. */\012#if defined(__has_feature)\012#if __has_feature(address_sanitizer)\012#define PY_ASAN 1\012#endif\012#endif\012#if defined(__SANITIZE_ADDRESS__) || defined(PY_ASAN)\012const char *__asan_default_options(void);\012const char *__asan_default_options(void) { return \"detect_leaks=0\"; }\012#endif\012\012typedef struct { const uint8_t *data; int64_t len; } py_str;\012typedef pthread_t py_thread;\012static int py_argc;\012static char **py_argv;\012\012static void py_start(int argc, char **argv) {\012    static char buffer[1 << 16];\012    py_argc = argc;\012    py_argv = argv;\012    // A terminal keeps its line buffering, and stdbuf has made its own choice.\012    if (!isatty(1) && !getenv(\"_STDBUF_O\")) setvbuf(stdout, buffer, _IOFBF, sizeof(buffer));\012}\012\012static _Noreturn void py_fail(const char *file, int line, const char *message) {\012    fflush(stdout);\012    fprintf(stderr, \"%s:%d: runtime error: %s\\n\", file, line, message);\012    exit(1);\012}\012static _Noreturn void py_panic(py_str msg, const char *file, int line) {\012    fflush(stdout);\012    fprintf(stderr, \"%s:%d: panic: \", file, line);\012    if (msg.len) fwrite(msg.data, 1, (size_t)msg.len, stderr);\012    fputc('\\n', stderr);\012    exit(1);\012}\012static inline void *py_alloc(size_t size, int64_t count, const char *file, int line) {\012    if (count < 0 || (size && (uint64_t)count > SIZE_MAX / size))\012        py_fail(file, line, \"invalid allocation size\");\012    void *p = calloc(count \077 (size_t)count : 1, size);\012    if (!p) py_fail(file, line, \"out of memory\");\012    return p;\012}\012static inline uint64_t py_load64(const uint8_t *p) {\012    uint64_t x;\012    memcpy(&x, p, 8);\012    return x;\012}\012static inline uint32_t py_load32(const uint8_t *p) {\012    uint32_t x;\012    memcpy(&x, p, 4);\012    return x;\012}\012/* Short strings are compared and hashed through two loads that may overlap. */\012static inline bool py_str_eq(py_str a, py_str b) {\012    int64_t n = a.len;\012    if (n != b.len) return false;\012    const uint8_t *p = a.data, *q = b.data;\012    if (n > 16) return memcmp(p, q, (size_t)n) == 0;\012    if (n >= 8) return ((py_load64(p) ^ py_load64(q)) | (py_load64(p + n - 8) ^ py_load64(q + n - 8))) == 0;\012    if (n >= 4) return ((py_load32(p) ^ py_load32(q)) | (py_load32(p + n - 4) ^ py_load32(q + n - 4))) == 0;\012    return !n || (p[0] == q[0] && p[n / 2] == q[n / 2] && p[n - 1] == q[n - 1]);\012}\012/* Fold a full product so that every input bit reaches the low bits. */\012static inline uint64_t py_mix(uint64_t a, uint64_t b) {\012    unsigned __int128 product = (unsigned __int128)a * b;\012    return (uint64_t)product ^ (uint64_t)(product >> 64);\012}\012static inline uint64_t py_hash_int(uint64_t x) {\012    return py_mix(x ^ UINT64_C(0x2d358dccaa6c78a5), UINT64_C(0x8bb84b93962eacc9));\012}\012static inline uint64_t py_hash_str(py_str s) {\012    const uint8_t *p = s.data;\012    int64_t n = s.len;\012    uint64_t h = (uint64_t)n ^ UINT64_C(0x4b33a62ed433d4a3), first = 0, last = 0;\012    for (; n > 16; p += 16, n -= 16)\012        h = py_mix(py_load64(p) ^ h, py_load64(p + 8) ^ UINT64_C(0x2d358dccaa6c78a5));\012    if (n >= 8) {\012        first = py_load64(p);\012        last = py_load64(p + n - 8);\012    } else if (n >= 4) {\012        first = py_load32(p);\012        last = py_load32(p + n - 4);\012    } else if (n > 0) {\012        first = (uint64_t)p[0] << 16 | (uint64_t)p[n / 2] << 8 | p[n - 1];\012    }\012    return py_mix(py_mix(first ^ h, last ^ UINT64_C(0x8bb84b93962eacc9)), UINT64_C(0x2d358dccaa6c78a5));\012}\012static inline int py_str_cmp(py_str a, py_str b) {\012    size_t shared = (size_t)(a.len < b.len \077 a.len : b.len);\012    int order = shared \077 memcmp(a.data, b.data, shared) : 0;\012    return order \077 order : (a.len > b.len) - (a.len < b.len);\012}\012/* One print call collects its text here and reaches the stream as a single\012 * write, which keeps lines from different threads whole. Text that does not\012 * fit holds the stream lock until the call ends. */\012typedef struct {\012    FILE *file;\012    size_t len;\012    bool locked;\012    char text[256];\012} py_out;\012static inline void py_out_room(py_out *out, size_t need) {\012    if (sizeof(out->text) - out->len < need) {\012        if (!out->locked) flockfile(out->file);\012        out->locked = true;\012        fwrite(out->text, 1, out->len, out->file);\012        out->len = 0;\012    }\012}\012static inline void py_out_str(py_out *out, py_str s) {\012    if (!s.len) return;\012    size_t size = (size_t)s.len;\012    py_out_room(out, size);\012    if (size > sizeof(out->text)) {\012        fwrite(s.data, 1, size, out->file);\012    } else {\012        memcpy(out->text + out->len, s.data, size);\012        out->len += size;\012    }\012}\012static inline void py_out_byte(py_out *out, char c) {\012    py_out_room(out, 1);\012    out->text[out->len++] = c;\012}\012static inline void py_out_end(py_out *out) {\012    if (out->len) fwrite(out->text, 1, out->len, out->file);\012    if (out->locked) funlockfile(out->file);\012}\012static inline void py_out_digits(py_out *out, uint64_t n, bool neg) {\012    static const char pairs[] =\012        \"0001020304050607080910111213141516171819\"\012        \"2021222324252627282930313233343536373839\"\012        \"4041424344454647484950515253545556575859\"\012        \"6061626364656667686970717273747576777879\"\012        \"8081828384858687888990919293949596979899\";\012    char buf[21];\012    size_t i = sizeof(buf);\012    for (; n >= 100; n /= 100) {\012        i -= 2;\012        memcpy(buf + i, pairs + n % 100 * 2, 2);\012    }\012    if (n >= 10) {\012        i -= 2;\012        memcpy(buf + i, pairs + n * 2, 2);\012    } else {\012        buf[--i] = (char)('0' + n);\012    }\012    if (neg) buf[--i] = '-';\012    size_t size = sizeof(buf) - i;\012    py_out_room(out, size);\012    memcpy(out->text + out->len, buf + i, size);\012    out->len += size;\012}\012static inline void py_out_int(py_out *out, int64_t n) {\012    py_out_digits(out, n < 0 \077 0 - (uint64_t)n : (uint64_t)n, n < 0);\012}\012static inline void py_out_bool(py_out *out, bool b) {\012    py_out_str(out, b \077 (py_str){(const uint8_t *)\"true\", 4} : (py_str){(const uint8_t *)\"false\", 5});\012}\012static inline void py_out_place(py_out *out, const char *file, int line) {\012    char buf[64];\012    int size = snprintf(buf, sizeof(buf), \":%d: runtime error: assertion failed: \", line);\012    py_out_str(out, (py_str){(const uint8_t *)file, (int64_t)strlen(file)});\012    py_out_str(out, (py_str){(const uint8_t *)buf, size});\012}\012static inline void py_out_ptr(py_out *out, const void *p) {\012    char buf[32];\012    int size = snprintf(buf, sizeof(buf), \"%p\", p);\012    py_out_str(out, (py_str){(const uint8_t *)buf, size});\012}\012// Add digits until the text reads back as the same value at its own width.\012static inline void py_out_float(py_out *out, double x, bool narrow) {\012    char buf[32];\012    int size = 0, last = narrow \077 9 : 17;\012    for (int digits = narrow \077 6 : 15; digits <= last; ++digits) {\012        size = snprintf(buf, sizeof(buf), \"%.*g\", digits, x);\012        if (narrow \077 strtof(buf, NULL) == (float)x : strtod(buf, NULL) == x) break;\012    }\012    py_out_str(out, (py_str){(const uint8_t *)buf, size});\012}\012static inline void py_test_label(py_str s) {\012    fwrite(s.data, 1, (size_t)s.len, stdout);\012}\012// A short fwrite can set the error flag before the final flush. A small\012// buffered write can instead fail only at exit. Check both before success.\012static inline int py_finish(int status) {\012    if (fflush(stdout) == EOF || ferror(stdout)) {\012        fputs(\"cannot write standard output\\n\", stderr);\012        // Callers see the low eight bits. Keep a failure the program chose.\012        return (status & 0xff) \077 status : 1;\012    }\012    return status;\012}\012static inline py_str py_arg(int64_t i, const char *file, int line) {\012    if (i < 0 || i >= py_argc - 1) py_fail(file, line, \"argument index out of bounds\");\012    const char *s = py_argv[i + 1];\012    return (py_str){(const uint8_t *)s, (int64_t)strlen(s)};\012}\012static inline py_str py_concat(py_str a, py_str b, const char *file, int line) {\012    if (a.len > INT64_MAX - b.len) py_fail(file, line, \"string too long\");\012    uint8_t *buf = py_alloc(1, a.len + b.len, file, line);\012    if (a.len) memcpy(buf, a.data, (size_t)a.len);\012    if (b.len) memcpy(buf + a.len, b.data, (size_t)b.len);\012    return (py_str){buf, a.len + b.len};\012}\012static inline int64_t py_parse_int(py_str s, const char *file, int line) {\012    bool neg = s.len && s.data[0] == '-';\012    int64_t i = neg || (s.len && s.data[0] == '+');\012    if (i >= s.len) py_fail(file, line, \"expected a decimal integer\");\012    uint64_t n = 0, limit = (uint64_t)INT64_MAX + neg;\012    for (; i < s.len; ++i) {\012        unsigned digit = (unsigned)s.data[i] - '0';\012        if (digit > 9 || n > (limit - digit) / 10)\012            py_fail(file, line, \"invalid or out-of-range decimal integer\");\012        n = n * 10 + digit;\012    }\012    if (neg && n == limit) return INT64_MIN;\012    return neg \077 -(int64_t)n : (int64_t)n;\012}\012static inline py_str py_format_int(int64_t n, const char *file, int line) {\012    char *buf = py_alloc(1, 22, file, line);\012    int len = snprintf(buf, 22, \"%\" PRId64, n);\012    return (py_str){(uint8_t *)buf, len};\012}\012static inline py_str py_format_float(double x, int64_t places, const char *file, int line) {\012    if (places < 0 || places > 100) py_fail(file, line, \"decimal places outside 0..=100\");\012    int size = snprintf(NULL, 0, \"%.*f\", (int)places, x);\012    char *buf = py_alloc(1, (int64_t)size + 1, file, line);\012    snprintf(buf, (size_t)size + 1, \"%.*f\", (int)places, x);\012    return (py_str){(uint8_t *)buf, size};\012}\012static py_str py_read(FILE *in, const char *file, int line) {\012    size_t n = 0, cap = 8192;\012    uint8_t *buf = py_alloc(1, cap, file, line);\012    for (;;) {\012        n += fread(buf + n, 1, cap - n, in);\012        if (ferror(in)) py_fail(file, line, \"read failed\");\012        if (feof(in)) break;\012        if (n == cap) {\012            if (cap > INT64_MAX / 2) py_fail(file, line, \"input too large\");\012            size_t next = cap * 2;\012            uint8_t *grown = realloc(buf, next);\012            if (!grown) {\012                free(buf);\012                py_fail(file, line, \"out of memory\");\012            }\012            buf = grown;\012            cap = next;\012        }\012    }\012    return (py_str){buf, (int64_t)n};\012}\012static inline FILE *py_open(py_str path, const char *mode, const char *file, int line) {\012    if (!path.len || path.len == INT64_MAX || memchr(path.data, 0, (size_t)path.len))\012        py_fail(file, line, \"invalid file path\");\012    char *name = py_alloc(1, path.len + 1, file, line);\012    memcpy(name, path.data, (size_t)path.len);\012    FILE *fp = fopen(name, mode);\012    if (!fp) {\012        fflush(stdout);\012        fprintf(stderr, \"%s:%d: runtime error: cannot open '%s': %s\\n\", file, line, name, strerror(errno));\012        exit(1);\012    }\012    free(name);\012    return fp;\012}\012static inline py_str py_read_file(py_str path, const char *file, int line) {\012    FILE *fp = py_open(path, \"rb\", file, line);\012    py_str s = py_read(fp, file, line);\012    fclose(fp);\012    return s;\012}\012static inline void py_write_file(py_str path, py_str s, const char *file, int line) {\012    FILE *fp = py_open(path, \"wb\", file, line);\012    size_t written = s.len \077 fwrite(s.data, 1, (size_t)s.len, fp) : 0;\012    if (fclose(fp) || written != (size_t)s.len) py_fail(file, line, \"write failed\");\012}\012static inline double py_time(void) {\012    struct timespec t;\012    if (clock_gettime(CLOCK_MONOTONIC, &t)) py_fail(\"time\", 0, \"clock failed\");\012    return (double)t.tv_sec + (double)t.tv_nsec / 1e9;\012}\012static inline void py_sleep(double seconds, const char *file, int line) {\012    if (!(seconds >= 0.0 && seconds < 0x1p63)) py_fail(file, line, \"invalid sleep duration\");\012    time_t whole = (time_t)seconds;\012    struct timespec t = {whole, (long)((seconds - (double)whole) * 1e9)};\012    while (nanosleep(&t, &t)) if (errno != EINTR) py_fail(file, line, \"sleep failed\");\012}\012static inline py_thread py_spawn(void *(*fn)(void *), void *arg) {\012    pthread_t t;\012    int error = pthread_create(&t, NULL, fn, arg);\012    if (error) py_fail(\"spawn\", 0, strerror(error));\012    return t;\012}\012static inline void py_join(py_thread t, const char *file, int line) {\012    int error = pthread_join(t, NULL);\012    if (error) py_fail(file, line, strerror(error));\012}\012/* Checks used by generated code. */\012#if defined(__APPLE__)\012#define PY_SYMBOL \"_\"\012#else\012#define PY_SYMBOL \"\"\012#endif\012_Static_assert(sizeof(void *) == 8, \"Pylos requires a 64-bit target\");\012static inline void py_nonnull(const void *p, const char *file, int line) {\012    if (!p) py_fail(file, line, \"null pointer\");\012}\012\012static inline int64_t py_index(int64_t i, int64_t len, const char *file, int line) {\012    if ((uint64_t)i >= (uint64_t)len) py_fail(file, line, \"index out of bounds\");\012    return i;\012}\012static inline void py_bounds(int64_t start, int64_t end, int64_t len, const char *file, int line) {\012    if (start < 0 || end < start || end > len) py_fail(file, line, \"invalid slice bounds\");\012}\012", 13215});
}
{
pyc_std_math = ((py_str){(const uint8_t *)"// A foreign method calls the C function named after the dot.\012extern fn float.sqrt(x float) -> float\012extern fn float.fabs(x float) -> float\012extern fn float.floor(x float) -> float\012extern fn float.ceil(x float) -> float\012extern fn float.sin(x float) -> float\012extern fn float.cos(x float) -> float\012extern fn float.exp(x float) -> float\012extern fn float.log(x float) -> float\012extern fn float.pow(x float, y float) -> float\012\012fn float.abs(x float) -> float => x.fabs()\012\012// min, max and clamp work for any type that supports <.\012fn min[T](a T, b T) -> T {\012    if b < a {\012        return b\012    }\012    return a\012}\012\012fn max[T](a T, b T) -> T {\012    if a < b {\012        return b\012    }\012    return a\012}\012\012fn clamp[T](x T, low T, high T) -> T {\012    assert(not (high < low))\012    return min(max(x, low), high)\012}\012\012// The greatest common divisor of two nonnegative integers.\012fn gcd(a int, b int) -> int {\012    assert(a >= 0 and b >= 0)\012    var x = a\012    var y = b\012    while y != 0 {\012        let next = x % y\012        x = y\012        y = next\012    }\012    return x\012}\012", 1031});
}
{
pyc_std_list = ((py_str){(const uint8_t *)"// A growable array. The list owns its storage. Release it with free.\012struct List[T] {\012    items []T\012    count int\012}\012\012fn List.new[T]() -> List[T] {\012    let empty *T = null\012    return List { items: view(empty, 0), count: 0 }\012}\012\012fn List.reserve[T](xs *List[T], capacity int) {\012    if capacity <= len(xs.items) {\012        return\012    }\012    let bigger = alloc(T, capacity)\012    for i in 0..xs.count {\012        bigger[i] = xs.items[i]\012    }\012    free(xs.items)\012    xs.items = bigger\012}\012\012fn List.push[T](xs *List[T], item T) {\012    if xs.count == len(xs.items) {\012        xs.reserve(2 * xs.count + 8)\012    }\012    xs.items[xs.count] = item\012    xs.count += 1\012}\012\012fn List.pop[T](xs *List[T]) -> \077T {\012    if xs.count == 0 {\012        return none\012    }\012    xs.count -= 1\012    return xs.items[xs.count]\012}\012\012// Put an item before position at, or at the end when at equals count.\012fn List.insert[T](xs *List[T], at int, item T) {\012    assert(at >= 0 and at <= xs.count)\012    xs.push(item)\012    for i in xs.count - 1..at by -1 {\012        xs.items[i] = xs.items[i - 1]\012    }\012    xs.items[at] = item\012}\012\012// Take out the item at a position and close the gap.\012fn List.remove[T](xs *List[T], at int) -> T {\012    assert(at >= 0 and at < xs.count)\012    let item = xs.items[at]\012    for i in at..xs.count - 1 {\012        xs.items[i] = xs.items[i + 1]\012    }\012    xs.count -= 1\012    return item\012}\012\012// Borrow the elements. Adding to the list can move them.\012fn List.view[T](xs *List[T]) -> []T => xs.items[..xs.count]\012\012fn List.free[T](xs *List[T]) {\012    free(xs.items)\012    *xs = List.new()\012}\012", 1537});
}
{
pyc_std_map = ((py_str){(const uint8_t *)"// A hash map that keeps insertion order. Keys are strings, integers, bools or\012// enums. The map stores a string key's view, so the bytes must outlive it.\012// The hash is fast and unseeded. Do not fill a map with keys chosen by an attacker.\012extern fn byte.memset(p *byte, value i32, size uint) -> *byte\012\012struct Entry[K, V] {\012    key K\012    value V\012}\012\012struct Map[K, V] {\012    entries []Entry[K, V]\012    count int\012    slots []int\012}\012\012fn Map.new[K, V]() -> Map[K, V] {\012    let entries *Entry[K, V] = null\012    let slots *int = null\012    return Map { entries: view(entries, 0), count: 0, slots: view(slots, 0) }\012}\012\012// The slot holding this key, or the empty slot where it belongs. A slot\012// stores an entry's index plus one. Zero means empty.\012fn Map.slot[K, V](m *Map[K, V], key K) -> int {\012    let mask = (len(m.slots) - 1) as uint\012    var slot = hash_of(key) & mask\012    while true {\012        let index = m.slots[slot as int]\012        if index == 0 or m.entries[index - 1].key == key {\012            return slot as int\012        }\012        slot = (slot + 1) & mask\012    }\012}\012\012fn Map.grow[K, V](m *Map[K, V]) {\012    let size = match len(m.slots) {\012        0 => 16,\012        _ => 2 * len(m.slots)\012    }\012    let entries = alloc(Entry[K, V], size / 2)\012    for i in 0..m.count {\012        entries[i] = m.entries[i]\012    }\012    free(m.entries)\012    free(m.slots)\012    m.entries = entries\012    m.slots = alloc(int, size)\012    for i in 0..m.count {\012        m.slots[m.slot(entries[i].key)] = i + 1\012    }\012}\012\012// A pointer to the value for this key, adding a zeroed one when it is new.\012// The next addition can move it.\012fn Map.at[K, V](m *Map[K, V], key K) -> *V {\012    if m.count == 0 and len(m.slots) == 0 {\012        m.grow()\012    }\012    var slot = m.slot(key)\012    if m.slots[slot] == 0 {\012        // Grow only for a new key, so an update never moves the entries.\012        if m.count == len(m.entries) {\012            m.grow()\012            slot = m.slot(key)\012        }\012        m.entries[m.count].key = key\012        m.count += 1\012        m.slots[slot] = m.count\012    }\012    return &m.entries[m.slots[slot] - 1].value\012}\012\012fn Map.set[K, V](m *Map[K, V], key K, value V) {\012    *m.at(key) = value\012}\012\012fn Map.get[K, V](m *Map[K, V], key K) -> \077V {\012    if m.count == 0 {\012        return none\012    }\012    let index = m.slots[m.slot(key)]\012    if index == 0 {\012        return none\012    }\012    return m.entries[index - 1].value\012}\012\012fn Map.has[K, V](m *Map[K, V], key K) -> bool => m.count > 0 and m.slots[m.slot(key)] != 0\012\012// Remove a key and return its value. The last entry takes its place.\012fn Map.remove[K, V](m *Map[K, V], key K) -> \077V {\012    if m.count == 0 {\012        return none\012    }\012    let mask = (len(m.slots) - 1) as uint\012    var gap = m.slot(key) as uint\012    let index = m.slots[gap as int] - 1\012    if index < 0 {\012        return none\012    }\012    // Close the gap, so later searches still reach every key.\012    var slot = gap\012    while true {\012        slot = (slot + 1) & mask\012        let other = m.slots[slot as int]\012        if other == 0 {\012            break\012        }\012        let home = hash_of(m.entries[other - 1].key) & mask\012        if ((slot - home) & mask) >= ((slot - gap) & mask) {\012            m.slots[gap as int] = other\012            gap = slot\012        }\012    }\012    m.slots[gap as int] = 0\012    let value = m.entries[index].value\012    let last = m.count - 1\012    if index != last {\012        m.slots[m.slot(m.entries[last].key)] = index + 1\012        m.entries[index] = m.entries[last]\012    }\012    // A new key expects a zeroed value here.\012    byte.memset(&m.entries[last] as *byte, 0, sizeof(Entry[K, V]) as uint)\012    m.count = last\012    return value\012}\012\012// Borrow the entries in insertion order. Do not reorder them or change a key.\012fn Map.view[K, V](m *Map[K, V]) -> []Entry[K, V] => m.entries[..m.count]\012\012// A copy of the entries, which can be sorted. Free it.\012fn Map.entries[K, V](m *Map[K, V]) -> []Entry[K, V] {\012    let copy = alloc(Entry[K, V], m.count)\012    for i in 0..m.count {\012        copy[i] = m.entries[i]\012    }\012    return copy\012}\012\012fn Map.free[K, V](m *Map[K, V]) {\012    free(m.entries)\012    free(m.slots)\012    *m = Map.new()\012}\012", 4069});
}
{
pyc_std_sort = ((py_str){(const uint8_t *)"// Stable sorting in ascending order for any type that supports <.\012fn sort[T](xs []T) {\012    let nothing *int = null\012    sort_start(xs, view(nothing, 0))\012}\012\012// Reorder both slices so that the keys ascend. Equal keys keep their order.\012// Sort by the least important key first to order by several.\012fn sort_by[K, V](keys []K, values []V) {\012    let count = len(keys)\012    assert(count == len(values))\012    let order = alloc(int, count)\012    defer free(order)\012    let old = alloc(V, count)\012    defer free(old)\012    for i in 0..count {\012        order[i] = i\012        old[i] = values[i]\012    }\012    sort_start(keys, order)\012    for i in 0..count {\012        values[i] = old[order[i]]\012    }\012}\012\012// Turn ascending order into descending, or the reverse.\012fn reverse[T](xs []T) {\012    let count = len(xs)\012    for i in 0..count / 2 {\012        let item = xs[i]\012        xs[i] = xs[count - 1 - i]\012        xs[count - 1 - i] = item\012    }\012}\012\012// The keys being sorted, scratch space of the same size and, for sort_by, the\012// original position of each key. The loops below use raw pointers. Their\012// indexes stay under the count that sort_start checked.\012struct SortSpan[K] {\012    keys *K\012    spare *K\012    order *int\012    spare_order *int\012    paired bool\012}\012\012fn SortSpan.skip[K](s SortSpan[K], count int) -> SortSpan[K] {\012    if not s.paired {\012        return SortSpan { keys: &s.keys[count], spare: s.spare, order: s.order, spare_order: s.order, paired: false }\012    }\012    return SortSpan { keys: &s.keys[count], spare: s.spare, order: &s.order[count], spare_order: s.spare_order, paired: true }\012}\012\012fn sort_start[K](keys []K, order []int) {\012    let count = len(keys)\012    var sorted = true\012    for i in 1..count {\012        if keys[i] < keys[i - 1] {\012            sorted = false\012            break\012        }\012    }\012    if sorted {\012        return\012    }\012    let spare = alloc(K, count)\012    defer free(spare)\012    let spare_order = alloc(int, len(order))\012    defer free(spare_order)\012    var limit = 0\012    var size = count\012    while size > 0 {\012        limit += 2\012        size /= 2\012    }\012    let span = SortSpan { keys: data(keys), spare: data(spare), order: data(order), spare_order: data(spare_order), paired: len(order) > 0 }\012    span.quick(count, limit)\012}\012\012// Partition around a pivot until a span is short. Repeated bad pivots use up\012// the limit and hand the span to a merge sort, which has no bad case.\012fn SortSpan.quick[K](whole SortSpan[K], total int, depth int) {\012    var s = whole\012    var count = total\012    var limit = depth\012    while count > 20 {\012        if limit == 0 {\012            s.merge(count)\012            return\012        }\012        limit -= 1\012        let pivot = s.pivot(count)\012        var left = s.partition(count, pivot)\012        if left == 0 {\012            left = s.partition_equal(count, pivot)\012        } else {\012            s.quick(left, limit)\012        }\012        s = s.skip(left)\012        count -= left\012    }\012    s.insert(count)\012}\012\012fn sort_middle[K](a K, b K, c K) -> K {\012    if a < b {\012        if b < c {\012            return b\012        }\012        if a < c {\012            return c\012        }\012        return a\012    }\012    if a < c {\012        return a\012    }\012    if b < c {\012        return c\012    }\012    return b\012}\012\012fn SortSpan.pivot[K](s SortSpan[K], count int) -> K {\012    let k = s.keys\012    let step = count / 8\012    if count < 200 {\012        return sort_middle(k[step], k[4 * step], k[7 * step])\012    }\012    let low = sort_middle(k[0], k[step], k[2 * step])\012    let middle = sort_middle(k[3 * step], k[4 * step], k[5 * step])\012    let high = sort_middle(k[6 * step], k[7 * step], k[count - 1])\012    return sort_middle(low, middle, high)\012}\012\012// Move the keys below the pivot to the front, in order, and return their\012// count. Writing every key to both places avoids a branch per key.\012fn SortSpan.partition[K](s SortSpan[K], count int, pivot K) -> int {\012    let keys = s.keys\012    let spare = s.spare\012    var left = 0\012    if s.paired {\012        let order = s.order\012        let spare_order = s.spare_order\012        for i in 0..count {\012            let key = keys[i]\012            let id = order[i]\012            keys[left] = key\012            spare[i - left] = key\012            order[left] = id\012            spare_order[i - left] = id\012            left += (key < pivot) as int\012        }\012        for i in 0..count - left {\012            order[left + i] = spare_order[i]\012        }\012    } else {\012        for i in 0..count {\012            let key = keys[i]\012            keys[left] = key\012            spare[i - left] = key\012            left += (key < pivot) as int\012        }\012    }\012    for i in 0..count - left {\012        keys[left + i] = spare[i]\012    }\012    return left\012}\012\012// When no key is below the pivot, move the equal ones to the front.\012fn SortSpan.partition_equal[K](s SortSpan[K], count int, pivot K) -> int {\012    var left = 0\012    for i in 0..count {\012        let key = s.keys[i]\012        s.keys[left] = key\012        s.spare[i - left] = key\012        if s.paired {\012            let id = s.order[i]\012            s.order[left] = id\012            s.spare_order[i - left] = id\012        }\012        if not (pivot < key) {\012            left += 1\012        }\012    }\012    for i in 0..count - left {\012        s.keys[left + i] = s.spare[i]\012        if s.paired {\012            s.order[left + i] = s.spare_order[i]\012        }\012    }\012    return left\012}\012\012fn SortSpan.insert[K](s SortSpan[K], count int) {\012    let keys = s.keys\012    for i in 1..count {\012        let key = keys[i]\012        var j = i\012        while j > 0 and key < keys[j - 1] {\012            keys[j] = keys[j - 1]\012            j -= 1\012        }\012        keys[j] = key\012        if s.paired {\012            let id = s.order[i]\012            for k in i..j by -1 {\012                s.order[k] = s.order[k - 1]\012            }\012            s.order[j] = id\012        }\012    }\012}\012\012fn SortSpan.merge[K](s SortSpan[K], count int) {\012    var width = 1\012    while width < count {\012        for start in 0..count by 2 * width {\012            let middle = sort_least(start + width, count)\012            let end = sort_least(start + 2 * width, count)\012            var a = start\012            var b = middle\012            for out in start..end {\012                var pick = a\012                if a == middle or (b < end and s.keys[b] < s.keys[a]) {\012                    pick = b\012                    b += 1\012                } else {\012                    a += 1\012                }\012                s.spare[out] = s.keys[pick]\012                if s.paired {\012                    s.spare_order[out] = s.order[pick]\012                }\012            }\012        }\012        for i in 0..count {\012            s.keys[i] = s.spare[i]\012            if s.paired {\012                s.order[i] = s.spare_order[i]\012            }\012        }\012        width *= 2\012    }\012}\012\012fn sort_least(a int, b int) -> int {\012    if a < b {\012        return a\012    }\012    return b\012}\012", 6720});
}
{
pyc_std_text = ((py_str){(const uint8_t *)"// Text is bytes. Character tests and case cover ASCII only. Results borrow the\012// input unless they say otherwise.\012extern fn memcpy(dst *byte, src *byte, n uint) -> *byte\012extern fn strtod(s *byte, end **byte) -> float\012\012fn byte.is_digit(c byte) -> bool => c >= '0' and c <= '9'\012\012fn byte.is_letter(c byte) -> bool => (c >= 'a' and c <= 'z') or (c >= 'A' and c <= 'Z')\012\012fn byte.is_space(c byte) -> bool => c == ' ' or (c >= '\\t' and c <= '\\r')\012\012fn byte.to_lower(c byte) -> byte {\012    if c >= 'A' and c <= 'Z' {\012        return c + 32\012    }\012    return c\012}\012\012fn str.starts_with(s str, prefix str) -> bool {\012    return len(s) >= len(prefix) and s[..len(prefix)] == prefix\012}\012\012fn str.ends_with(s str, suffix str) -> bool {\012    return len(s) >= len(suffix) and s[len(s) - len(suffix)..] == suffix\012}\012\012// The byte offset of the first match.\012fn str.find(s str, needle str) -> \077int {\012    for i in 0..=len(s) - len(needle) {\012        if s[i..i + len(needle)] == needle {\012            return i\012        }\012    }\012    return none\012}\012\012fn str.contains(s str, needle str) -> bool => s.find(needle) != none\012\012// The part of s without spaces at either end.\012fn str.trim(s str) -> str {\012    var start = 0\012    var end = len(s)\012    while start < end and s[start].is_space() {\012        start += 1\012    }\012    while start < end and s[end - 1].is_space() {\012        end -= 1\012    }\012    return s[start..end]\012}\012\012// A signed decimal integer with no surrounding space, or none.\012fn str.to_int(s str) -> \077int {\012    if len(s) == 0 {\012        return none\012    }\012    let negative = s[0] == '-'\012    var start = 0\012    if negative or s[0] == '+' {\012        start = 1\012    }\012    if start == len(s) {\012        return none\012    }\012    // Count down, because the negative range is one larger.\012    let low = -9223372036854775808\012    var n = 0\012    for c in s[start..] {\012        if not c.is_digit() {\012            return none\012        }\012        let digit = (c - '0') as int\012        if n < (low + digit) / 10 {\012            return none\012        }\012        n = n * 10 - digit\012    }\012    if negative {\012        return n\012    }\012    if n == low {\012        return none\012    }\012    return -n\012}\012\012// A decimal number such as -2.5 or 1e9 with no surrounding space, or none.\012fn str.to_float(s str) -> \077float {\012    var digits = 0\012    for i in 0..len(s) {\012        let c = s[i]\012        if c.is_digit() {\012            digits += 1\012        } else if c != '.' and c != '-' and c != '+' and c != 'e' and c != 'E' {\012            return none\012        }\012    }\012    if digits == 0 {\012        return none\012    }\012    let copy = alloc(byte, len(s) + 1)\012    defer free(copy)\012    memcpy(data(copy), data(s), len(s) as uint)\012    var end = data(copy)\012    let value = strtod(data(copy), &end)\012    // Too large for a float is not a number the caller wrote.\012    if end != &copy[len(s)] or value - value != 0.0 {\012        return none\012    }\012    return value\012}\012\012struct Split {\012    rest str\012    separator byte\012    done bool\012}\012\012// Pieces borrow the input. An empty string has one empty piece.\012fn str.split(s str, separator byte) -> Split => Split { rest: s, separator: separator, done: false }\012\012fn Split.next(it *Split) -> \077str {\012    if it.done {\012        return none\012    }\012    for i in 0..len(it.rest) {\012        if it.rest[i] == it.separator {\012            let piece = it.rest[..i]\012            it.rest = it.rest[i + 1..]\012            return piece\012        }\012    }\012    it.done = true\012    return it.rest\012}\012\012struct Words {\012    rest str\012}\012\012// Runs of bytes that are not space. There are no empty words.\012fn str.words(s str) -> Words => Words { rest: s }\012\012fn Words.next(it *Words) -> \077str {\012    let s = it.rest.trim()\012    if len(s) == 0 {\012        return none\012    }\012    var end = 0\012    while end < len(s) and not s[end].is_space() {\012        end += 1\012    }\012    it.rest = s[end..]\012    return s[..end]\012}\012\012struct Lines {\012    pieces Split\012}\012\012// Lines end at \\n or \\r\\n. A final newline does not start another line.\012fn str.lines(s str) -> Lines {\012    return Lines { pieces: Split { rest: s, separator: '\\n', done: len(s) == 0 } }\012}\012\012fn Lines.next(it *Lines) -> \077str {\012    let line = it.pieces.next() else {\012        return none\012    }\012    let ended = not it.pieces.done\012    it.pieces.done = it.pieces.done or len(it.pieces.rest) == 0\012    if ended and len(line) > 0 and line[len(line) - 1] == '\\r' {\012        return line[..len(line) - 1]\012    }\012    return line\012}\012\012// A growable string. It owns its storage. Release it with free.\012struct Builder {\012    bytes []byte\012    count int\012}\012\012fn Builder.new() -> Builder {\012    let empty *byte = null\012    return Builder { bytes: view(empty, 0), count: 0 }\012}\012\012// s may be a view of this builder. Release the old storage after copying.\012fn Builder.add(b *Builder, s str) {\012    if len(s) == 0 {\012        return\012    }\012    let old = b.bytes\012    if len(s) > len(old) - b.count {\012        b.bytes = alloc(byte, 2 * len(old) + len(s) + 32)\012        if b.count > 0 {\012            memcpy(data(b.bytes), data(old), b.count as uint)\012        }\012    }\012    memcpy(&b.bytes[b.count], data(s), len(s) as uint)\012    b.count += len(s)\012    if data(old) != data(b.bytes) {\012        free(old)\012    }\012}\012\012fn Builder.add_byte(b *Builder, c byte) {\012    var one = [c]\012    b.add(text(one[..]))\012}\012\012fn Builder.add_int(b *Builder, n int) {\012    let digits = format_int(n)\012    defer free(digits)\012    b.add(digits)\012}\012\012// Add x with a fixed number of decimal places.\012fn Builder.add_float(b *Builder, x float, places int) {\012    let digits = format_float(x, places)\012    defer free(digits)\012    b.add(digits)\012}\012\012// Borrow the text. Adding more can move it.\012fn Builder.view(b *Builder) -> str => text(b.bytes[..b.count])\012\012fn Builder.free(b *Builder) {\012    free(b.bytes)\012    *b = Builder.new()\012}\012", 5638});
}
{
pyc_std_time = ((py_str){(const uint8_t *)"// Dates in the Gregorian calendar and the wall clock, both in UTC. To measure\012// how long something takes, use the built-in time() instead.\012import \"std/text\"\012\012struct Date {\012    year int\012    month int\012    day int\012}\012\012extern fn Date.time(result *int) -> int\012\012// Seconds since the start of 1970.\012fn unix_time() -> int => Date.time(null)\012\012fn Date.today() -> Date => Date.from_days(unix_time() / 86400)\012\012// Days since the start of 1970, for arithmetic and comparison. A month or day\012// past the end carries over.\012fn Date.days(d Date) -> int {\012    // Count years from March, so a leap day is the last day of its year.\012    let months = d.year * 12 + d.month - 3\012    let year = Date.floor(months, 12)\012    let start = ((months - year * 12) * 153 + 2) / 5\012    return year * 365 + Date.floor(year, 4) - Date.floor(year, 100) + Date.floor(year, 400) + start + d.day - 719469\012}\012\012fn Date.from_days(days int) -> Date {\012    let shifted = days + 719468\012    let era = Date.floor(shifted, 146097)\012    let left = shifted - era * 146097\012    let year = (left - left / 1460 + left / 36524 - left / 146096) / 365\012    let day = left - (year * 365 + year / 4 - year / 100)\012    let month = (5 * day + 2) / 153\012    return Date {\012        year: era * 400 + year + (month + 2) / 12,\012        month: (month + 2) % 12 + 1,\012        day: day - (153 * month + 2) / 5 + 1\012    }\012}\012\012fn Date.floor(a int, b int) -> int {\012    if a < 0 {\012        return -((b - 1 - a) / b)\012    }\012    return a / b\012}\012\012// A real date written as YYYY-MM-DD, or none.\012fn str.to_date(s str) -> \077Date {\012    if len(s) != 10 or s[4] != '-' or s[7] != '-' {\012        return none\012    }\012    for i in 0..10 {\012        if i != 4 and i != 7 and not s[i].is_digit() {\012            return none\012        }\012    }\012    let d = Date { year: parse_int(s[..4]), month: parse_int(s[5..7]), day: parse_int(s[8..]) }\012    let real = Date.from_days(d.days())\012    if real.month != d.month or real.day != d.day {\012        return none\012    }\012    return d\012}\012\012// Add a date as YYYY-MM-DD.\012fn Builder.add_date(b *Builder, d Date) {\012    let places = [1000, 100, 10, 1]\012    for place in places {\012        b.add_int(d.year / place % 10)\012    }\012    for part in [d.month, d.day] {\012        b.add_byte('-')\012        b.add_int(part / 10)\012        b.add_int(part % 10)\012    }\012}\012", 2262});
}
{
pyc_std_io = ((py_str){(const uint8_t *)"// File and environment access that reports failure instead of stopping.\012extern fn fopen(path *byte, mode *byte) -> *byte\012extern fn fclose(file *byte) -> i32\012extern fn fread(bytes *byte, size uint, count uint, file *byte) -> uint\012extern fn fwrite(bytes *byte, size uint, count uint, file *byte) -> uint\012extern fn ferror(file *byte) -> i32\012extern fn fflush(file *byte) -> i32\012extern fn getenv(name *byte) -> *byte\012extern fn strlen(s *byte) -> uint\012\012// C strings end at the first zero byte, so a name containing one is invalid.\012fn io_name(s str) -> \077[]byte {\012    for c in s {\012        if c == 0 {\012            return none\012        }\012    }\012    let name = alloc(byte, len(s) + 1)\012    for i in 0..len(s) {\012        name[i] = s[i]\012    }\012    return name\012}\012\012fn io_open(path str, mode byte) -> \077*byte {\012    let name = io_name(path) else {\012        return none\012    }\012    defer free(name)\012    var flags = [mode, 'b', 0]\012    let file = fopen(data(name), data(flags[..]))\012    if file == null {\012        return none\012    }\012    return file\012}\012\012// The whole file, or none when it cannot be read. Free the result.\012fn io_read(path str) -> \077str {\012    let file = io_open(path, 'r') else {\012        return none\012    }\012    defer fclose(file)\012    var bytes = alloc(byte, 4096)\012    var count = 0\012    while true {\012        let space = len(bytes) - count\012        let got = fread(&bytes[count], 1, space as uint, file) as int\012        count += got\012        if got < space {\012            break\012        }\012        let bigger = alloc(byte, 2 * len(bytes))\012        for i in 0..count {\012            bigger[i] = bytes[i]\012        }\012        free(bytes)\012        bytes = bigger\012    }\012    if ferror(file) != 0 {\012        free(bytes)\012        return none\012    }\012    return text(bytes[..count])\012}\012\012// Replace a file. False means it may be missing or incomplete.\012fn io_write(path str, s str) -> bool {\012    let file = io_open(path, 'w') else {\012        return false\012    }\012    let count = len(s) as uint\012    let wrote = count == 0 or fwrite(data(s), 1, count, file) == count\012    return fclose(file) == 0 and wrote\012}\012\012// An environment variable, borrowed from the process.\012fn io_env(name str) -> \077str {\012    let key = io_name(name) else {\012        return none\012    }\012    defer free(key)\012    let found = getenv(data(key))\012    if found == null {\012        return none\012    }\012    return text(view(found, strlen(found) as int))\012}\012\012// Output to a file or pipe is held back until a buffer fills or the program\012// ends. Send it now, so a waiting process can read it.\012fn io_flush() -> bool => fflush(null) == 0\012", 2533});
}
{
pyc_language_guide = ((py_str){(const uint8_t *)"# Pylos in one page\012\012Pylos is a small, statically typed language that compiles to native code through C. Memory is managed by hand. Failure is an optional value. There are no classes, closures, exceptions, string interpolation or garbage collector.\012\012## Loop\012\012```sh\012pylos check --json FILE   # types only, a few ms, errors as JSON on stdout\012pylos FILE ARGS...        # compile without optimizing and run, cached when unchanged\012pylos test FILE           # run test blocks in the file and its imports\012pylos run --sanitize FILE # find invalid memory use, not races or leaks\012pylos fmt FILE            # format in place, one field or statement per line\012pylos build FILE -o PATH  # optimized executable\012```\012\012`check --json` prints `{\"ok\":true,\"diagnostics\":[]}` or up to 20 errors, each with `file`, `line`, `column` and `message`. Lines and columns start at 1. It reports one error per function, so fix them all and check again. Many messages name the fix.\012\012## A complete program\012\012```pylos\012import \"std/io\"\012import \"std/map\"\012import \"std/sort\"\012import \"std/text\"\012\012fn count_words(s str, counts *Map[str, int]) {\012    var rows = s.lines()\012    while let row = rows.next() {\012        var words = row.split(' ')\012        while let word = words.next() {\012            if word != \"\" {\012                *counts.at(word) += 1\012            }\012        }\012    }\012}\012\012fn main() -> int {\012    if argc() == 0 {\012        eprintln(\"usage: words FILE [LIMIT]\")\012        return 2\012    }\012    var limit = 10\012    if argc() > 1 {\012        let n = arg(1).to_int() else {\012            eprintln(\"not a number: \", arg(1))\012            return 2\012        }\012        limit = n\012    }\012    let s = io_read(arg(0)) else {\012        eprintln(\"cannot read \", arg(0))\012        return 2\012    }\012    defer free(s)\012    var counts Map[str, int] = Map.new()\012    defer counts.free()\012    count_words(s, &counts)\012    let entries = counts.entries()\012    defer free(entries)\012    let order = alloc(int, len(entries))\012    defer free(order)\012    for i in 0..len(entries) {\012        order[i] = -entries[i].value\012    }\012    sort_by(order, entries)\012    for i in 0..len(entries) {\012        if i == limit {\012            break\012        }\012        println(entries[i].key, \" \", entries[i].value)\012    }\012    return 0\012}\012\012test \"words are counted across lines\" {\012    var counts Map[str, int] = Map.new()\012    defer counts.free()\012    count_words(\"b a\\r\\nb\", &counts)\012    let b = counts.get(\"b\") else 0\012    assert(b == 2 and counts.count == 2)\012}\012```\012\012A file has either top-level statements or `fn main`, never both. `main` takes no parameters and returns nothing, `i32` or `int`. Top-level variables are invisible inside functions. Pass them as arguments or use `const`.\012\012## Syntax\012\012```pylos\012let fixed = 7                    // immutable\012var count i32 = 0                // mutable, the type follows the name\012count += 1\012let ratio = (fixed as float) / 2.0\012var grid [4]int = [0; 4]         // fixed array, copied on assignment\012let part = grid[1..3]            // []int slice, shares storage, also [1..] and [..3]\012part[0] = 9\012if fixed > 5 and not (count == 0) {\012    println(\"yes\")\012} else {\012    println(\"no\")\012}\012for i in 0..4 { print(grid[i], \" \") }\012for i in 6..=0 by -2 { print(i, \" \") }\012for item in grid { print(item, \" \") }\012while count < 3 { count += 1 }\012let size = match fixed { 0 => \"none\", 7 => \"seven\", _ => \"many\" }\012println(size)\012let name = \"pylos\"\012if name[0] == 'p' and name[1..3] == \"yl\" and name < \"z\" { println(len(name)) }\012```\012\012- Types: `int` (i64), `uint` (u64), `byte` (u8), `i8 i16 i32 u16 u32`, `float` (f64), `f32`, `bool`, `str`, `thread`, `[]T`, `[N]T`, `*T`. N is a literal.\012- Widths never mix. Convert with `as`. A literal takes the width beside it, but `1` is never a float. Write `1.0`. `+ - *` wrap. Integer division by zero, division overflow and shifts out of range stop the program.\012- `'a'` is a byte value, but `let c = 'a'` makes an `int`. Write `let c byte = 'a'`. `\"a\"` is a string. Escapes are `\\n \\r \\t \\0 \\\\ \\\" \\' \\xNN`.\012- Operators: `+ - * / %`, `& | ^ ~ << >>`, `== != < <= > >=`, `and or not`. Strings compare by bytes. `break`, `continue` and `else if` work as usual.\012- `match` must cover every case or end with `_`. Each arm has one pattern. As a value its arms are expressions. As a statement each arm is one statement or a block, as in `match op { Op.Add => { total += n }, _ => return }`. `if` is only a statement. A function needs `return`.\012- `fn f(x int) -> int => x * 2` is a one-expression function. Parameters are immutable. Functions are not values.\012- `enum Color { Red, Green }` defines `Color.Red`. Enums and bytes print as numbers, and `4.0` prints as `4`.\012- A function taking `[]T` also accepts an array literal, as in `total([1, 2, 3])`. An array variable needs `xs[..]`. The literal lasts until the enclosing block ends, so use `alloc` for a slice that is kept.\012- Records name every field: `Point { x: 1, y: 2 }`. `p.x` also works through a pointer. `&v` needs a `var`.\012- A statement ends at the line break, except inside `(` or `[` and after an operator.\012- `defer call(...)` runs at the end of the block and evaluates its arguments then.\012- Conditions must be `bool`. There is no truthiness, `++`, ternary or implicit conversion.\012\012## Optionals\012\012`\077T` is a `T` or `none`. A `T` converts to `\077T` by itself. Going back is always explicit. `maybe == 3` is true when it holds 3.\012\012```pylos\012import \"std/text\"\012\012struct User { name str, age \077int }\012\012fn next_age(u User) -> \077int {\012    let age = u.age else { return none }    // the block must leave\012    return age + 1\012}\012\012let ann = User { name: \"Ann\", age: \"41\".to_int() }\012if let age = next_age(ann) { println(age) } else { println(\"unknown\") }\012let port = \"x\".to_int() else 8080            // a default, computed only for none\012println(port, \" \", (\"7\".to_int() else 0) + 1, \" \", next_age(User { name: \"Bo\", age: none }) == none)\012```\012\012`while let item = next(&it) { ... }` repeats until `none`.\012\012## Generics\012\012```pylos\012struct Pair[A, B] { left A, right B }\012\012fn swap[A, B](p Pair[A, B]) -> Pair[B, A] => Pair { left: p.right, right: p.left }\012\012let p = swap(Pair { left: 1, right: \"one\" })\012println(p.left, \" \", p.right)\012```\012\012Type arguments appear only in types. Calls and record literals infer them from their arguments or the expected type, as in `var xs List[int] = List.new()`. A generic body is checked for each set of types that is used.\012\012## Built-in functions\012\012| Call | Result |\012| --- | --- |\012| `print(...)`, `println(...)` | Write values with no separators. Records, arrays, slices and optionals cannot be printed. |\012| `eprint(...)`, `eprintln(...)` | The same on stderr |\012| `len(x)`, `argc()`, `arg(i)` | Length, argument count, argument. The program name is excluded. |\012| `stdin()`, `concat(a, b)`, `format_int(n)`, `format_float(x, places)` | A new `str`. Free it. `concat(s, \"\")` copies. `format_float(2.0 / 3.0, 2)` is `0.67`. |\012| `read_file(path)`, `write_file(path, s)`, `parse_int(s)` | Stop the program on failure. Prefer `io_read`, `io_write` and `to_int`. |\012| `alloc(T, n)`, `free(x)` | A zeroed `[]T`. Free the original once, never a literal, argument or subslice. |\012| `text(bytes)`, `data(slice)`, `view(p, n)`, `sizeof(T)` | `[]byte` to `str`, slice or `str` to pointer, pointer to slice, size in bytes |\012| `hash_of(x)` | A `uint` hash of a string, integer, bool or enum |\012| `assert(cond)`, `panic(msg)` | Stop with status 1 and a source line on stderr. A failed comparison shows both sides. |\012| `spawn f(...)`, `join(t)` | Run a void function or method on a thread, then wait for it. Keep several in `alloc(thread, n)`. |\012| `time()`, `sleep(s)` | Seconds as `float`. `time()` only measures elapsed time. It is not the date, which is in `std/time`. |\012\012## Methods\012\012```pylos\012struct Counter { count int }\012\012fn Counter.new() -> Counter => Counter { count: 0 }\012fn Counter.add(c *Counter, n int) { c.count += n }\012fn int.is_even(n int) -> bool => n % 2 == 0\012\012var c = Counter.new()\012c.add(4)\012println(c.count, \" \", c.count.is_even())\012```\012\012A function named `Type.name` belongs to a type. `value.name(args)` passes the value as the first argument, or its address when the method takes a pointer, which needs a `var`. `Type.name(args)` calls it directly. Generic methods put type parameters after the name, as in `fn List.push[T](xs *List[T], item T)`.\012\012## Standard modules\012\012| Import | Adds |\012| --- | --- |\012| `std/text` | On `str`: `s.trim()`, `s.starts_with(p)`, `s.ends_with(p)`, `s.contains(p)`, `s.find(p) -> \077int`, `s.to_int() -> \077int`, `s.to_float() -> \077float`, and `s.split(',')`, `s.lines()` and `s.words()`, whose `it.next()` returns `\077str`. On `byte`, for ASCII: `is_digit is_letter is_space to_lower`. `Builder` makes strings: `Builder.new()`, `b.add(s)`, `b.add_byte(c)`, `b.add_int(n)`, `b.add_float(x, places)`, `b.view()`, `b.free()`. |\012| `std/list` | `List[T]`: `List.new()`, `xs.push(x)`, `xs.pop() -> \077T`, `xs.insert(at, x)`, `xs.remove(at) -> T`, `xs.view() -> []T`, `xs.count`, `xs.reserve(n)`, `xs.free()` |\012| `std/map` | `Map[K, V]` in insertion order: `Map.new()`, `m.set(k, v)`, `m.get(k) -> \077V`, `m.has(k)`, `m.remove(k) -> \077V` (the last entry takes its place), `m.at(k) -> *V` (adds a zero), `m.count`, `m.view()` for read-only `[]Entry[K, V]` with `key` and `value`, `m.entries()` for a copy to sort (free it), `m.free()`. String keys are borrowed. Not for keys chosen by an attacker. |\012| `std/sort` | `sort(slice)` ascending, `sort_by(keys, values)` reorders both by key, `reverse(slice)`. Sorting is stable. For two orders, sort by the less important key first. |\012| `std/io` | `io_read(path) -> \077str` (free it), `io_write(path, s) -> bool`, `io_env(name) -> \077str`, `io_flush() -> bool`. Output to a pipe is held until exit, so a server or a child process must flush. |\012| `std/time` | `unix_time() -> int` seconds since 1970, `Date.today()` in UTC, `Date { year: 2026, month: 1, day: 31 }`, `d.days() -> int` since 1970 to compare or subtract, `Date.from_days(n)`, `s.to_date() -> \077Date` for `YYYY-MM-DD`, `b.add_date(d)` on a `Builder` |\012| `std/math` | `min(a, b)`, `max(a, b)`, `clamp(x, low, high)`, `gcd(a, b)`. On `float`: `x.sqrt()`, `x.abs()`, `x.floor()`, `x.ceil()`, `x.sin()`, `x.cos()`, `x.exp()`, `x.log()`, `x.pow(y)`. |\012\012`to_int` and `to_float` return `none` unless the entire string is a number in range, so trim it first. A result of `view` or `at` is invalid after the next addition. `import \"helpers\"` loads `helpers.pylos` beside the importer, and `\"../lib/helpers\"` also works. All imports share one namespace.\012\012Declare C functions with `extern fn puts(s *byte) -> i32`. libc, libm and pthreads are linked. A missing pointer is `null`, not `none`: `if p == null { ... }`. `*p` reads through a pointer and `p as *int` casts it. A `struct` has the layout of the same C struct, so `&record` can be passed. Function pointers, callbacks and variadic functions such as `printf` cannot be declared. A `str` is a pointer and a length without a terminating zero. Pass `data(s)` and `len(s)` separately, or `data(\"literal\\0\")` where C expects a terminated string.\012", 10978});
}
{
pyt_42 v1;
v1.data[0] = ((py_str){(const uint8_t *)"sqrt", 4});
v1.data[1] = ((py_str){(const uint8_t *)"fabs", 4});
v1.data[2] = ((py_str){(const uint8_t *)"floor", 5});
v1.data[3] = ((py_str){(const uint8_t *)"ceil", 4});
v1.data[4] = ((py_str){(const uint8_t *)"trunc", 5});
pyc_math_builtins = v1;
}
{
pyt_43 v1;
v1.data[0] = ((py_str){(const uint8_t *)"printf", 6});
v1.data[1] = ((py_str){(const uint8_t *)"fprintf", 7});
v1.data[2] = ((py_str){(const uint8_t *)"dprintf", 7});
v1.data[3] = ((py_str){(const uint8_t *)"sprintf", 7});
v1.data[4] = ((py_str){(const uint8_t *)"snprintf", 8});
v1.data[5] = ((py_str){(const uint8_t *)"scanf", 5});
v1.data[6] = ((py_str){(const uint8_t *)"fscanf", 6});
v1.data[7] = ((py_str){(const uint8_t *)"sscanf", 6});
pyc_variadic = v1;
}
{
pyt_44 v1;
v1.data[0] = ((py_str){(const uint8_t *)"print", 5});
v1.data[1] = ((py_str){(const uint8_t *)"println", 7});
v1.data[2] = ((py_str){(const uint8_t *)"eprint", 6});
v1.data[3] = ((py_str){(const uint8_t *)"eprintln", 8});
v1.data[4] = ((py_str){(const uint8_t *)"assert", 6});
v1.data[5] = ((py_str){(const uint8_t *)"panic", 5});
v1.data[6] = ((py_str){(const uint8_t *)"len", 3});
v1.data[7] = ((py_str){(const uint8_t *)"argc", 4});
v1.data[8] = ((py_str){(const uint8_t *)"arg", 3});
v1.data[9] = ((py_str){(const uint8_t *)"join", 4});
v1.data[10] = ((py_str){(const uint8_t *)"free", 4});
v1.data[11] = ((py_str){(const uint8_t *)"read_file", 9});
v1.data[12] = ((py_str){(const uint8_t *)"write_file", 10});
v1.data[13] = ((py_str){(const uint8_t *)"stdin", 5});
v1.data[14] = ((py_str){(const uint8_t *)"parse_int", 9});
v1.data[15] = ((py_str){(const uint8_t *)"format_int", 10});
v1.data[16] = ((py_str){(const uint8_t *)"format_float", 12});
v1.data[17] = ((py_str){(const uint8_t *)"concat", 6});
v1.data[18] = ((py_str){(const uint8_t *)"time", 4});
v1.data[19] = ((py_str){(const uint8_t *)"sleep", 5});
v1.data[20] = ((py_str){(const uint8_t *)"data", 4});
v1.data[21] = ((py_str){(const uint8_t *)"view", 4});
v1.data[22] = ((py_str){(const uint8_t *)"text", 4});
v1.data[23] = ((py_str){(const uint8_t *)"hash_of", 7});
pyc_intrinsics = v1;
}
return py_finish((int)pyf_main());
return py_finish(0);
}
