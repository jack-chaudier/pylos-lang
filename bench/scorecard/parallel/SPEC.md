# parallel

`parallel THREADS SIZE [primes | mandelbrot]`

`THREADS` (T) and `SIZE` (S) are positive integers. There is no input file. The optional third argument runs one part only; without it both run, primes first. Bad arguments print a usage line on stderr and exit with status 2.

Each part is split into T contiguous chunks, `[N*t/T, N*(t+1)/T)` for t in 0..T, with one new thread per chunk (also when T is 1). The main thread waits for all of them and combines the results in chunk order.

## Primes

Counts the primes below n = S * 1,000,000 and sums them modulo 1,000,000,007.

1. The main thread finds the odd primes p with p * p < n using a plain sieve, one `bool` per number.
2. Index i stands for the odd number 2i + 1. The indices 1..n/2 are split between the threads. The main thread adds the prime 2.
3. Each thread owns a `bool` buffer of 32,768 entries and an array with the next index to strike for each base prime. It clears the buffer, strikes, then counts and sums, block by block. The sum is reduced modulo 1,000,000,007 once per block.

## Mandelbrot

A grid of side 4S over x in [-2, 0.5) and y in [-1.25, 1.25), so `step = 2.5 / side`, `cr = -2.0 + column * step`, `ci = -1.25 + row * step`. From z = 0 and n = 0, while n < 200: `rr = zr*zr; ii = zi*zi;` stop if `rr + ii > 4.0`; `zi = 2.0*zr*zi + ci; zr = rr - ii + cr; n += 1`. All in 64-bit floats, in this order, with no fused multiply-add. Threads own bands of rows. The output is the sum of all n and the number of points where n reached 200.

The bands are not equally expensive: the middle rows hold most of the set. With T = 4 the best possible speedup is about 2.2 (T = 2: 1.98), in every language.

## Output

```
primes COUNT SUM
mandelbrot TOTAL INSIDE
```

For S = 800: `primes 41146179 369788110` and `mandelbrot 550699637 2501535`.
`run.txt` is T = 4 and `run-single.txt` is T = 1. Both must give `expected.sha256`.
