#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>

int main(int argc, char **argv) {
    int64_t n = strtoll(argv[1], NULL, 10);
    uint8_t *composite = calloc(n, 1);
    if (!composite) return 1;
    for (int64_t p = 2; p * p < n; ++p) {
        if (!composite[p]) {
            for (int64_t j = p * p; j < n; j += p) composite[j] = 1;
        }
    }
    int64_t count = 0;
    for (int64_t i = 2; i < n; ++i) {
        if (!composite[i]) ++count;
    }
    printf("%" PRId64 "\n", count);
    free(composite);
}
