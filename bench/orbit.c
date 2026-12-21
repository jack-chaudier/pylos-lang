#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>

static int64_t escape(double cx, double cy) {
    double x = 0, y = 0;
    int64_t i = 0;
    while (i < 128 && x * x + y * y <= 4.0) {
        double next = x * x - y * y + cx;
        y = 2.0 * x * y + cy;
        x = next;
        ++i;
    }
    return i;
}

int main(int argc, char **argv) {
    int64_t n = strtoll(argv[1], NULL, 10);
    double step = 3.0 / (double)n;
    int64_t total = 0;
    for (int64_t row = 0; row < n; ++row) {
        double cy = (double)row * step - 1.5;
        for (int64_t col = 0; col < n; ++col)
            total += escape((double)col * step - 2.0, cy);
    }
    printf("%" PRId64 "\n", total);
}
