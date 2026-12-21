// Same growing read buffer and byte-by-byte word count as examples/words.pylos.
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>

int main(int argc, char **argv) {
    if (argc != 2) return 2;
    FILE *input = fopen(argv[1], "rb");
    if (!input) return 1;
    size_t n = 0, capacity = 8192;
    uint8_t *bytes = calloc(capacity, 1);
    if (!bytes) return 1;
    for (;;) {
        n += fread(bytes + n, 1, capacity - n, input);
        if (ferror(input)) return 1;
        if (feof(input)) break;
        if (n == capacity) {
            if (capacity > INT64_MAX / 2) return 1;
            capacity *= 2;
            uint8_t *next = realloc(bytes, capacity);
            if (!next) return 1;
            bytes = next;
        }
    }
    if (fclose(input)) return 1;
    size_t count = 0;
    bool inside = false;
    for (size_t i = 0; i < n; ++i) {
        uint8_t b = bytes[i];
        bool space = b == ' ' || (b >= '\t' && b <= '\r');
        if (!inside && !space) ++count;
        inside = !space;
    }
    printf("%zu\n", count);
    free(bytes);
    return 0;
}
