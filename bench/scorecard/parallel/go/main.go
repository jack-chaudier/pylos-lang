// Prime sieve and Mandelbrot escape counts, each split across goroutines.
package main

import (
	"bufio"
	"fmt"
	"os"
	"strconv"
	"sync"
)

const (
	block   = 32768 // odd numbers sieved at a time
	modulus = 1_000_000_007
	limit   = 200
)

type primes struct {
	count, sum int
}

type escapes struct {
	total, inside int
}

// basePrimes returns the odd primes p with p*p < n.
func basePrimes(n int) []int {
	root := 1
	for root*root < n {
		root++
	}
	composite := make([]bool, root+1)
	var base []int
	for p := 3; p <= root; p += 2 {
		if composite[p] {
			continue
		}
		base = append(base, p)
		for m := p * p; m <= root; m += p {
			composite[m] = true
		}
	}
	return base
}

// sieve handles the odd numbers 2*i+1 for i in [first, last).
func sieve(base []int, first, last int) primes {
	composite := make([]bool, block)
	// Where each prime next strikes, relative to the current block.
	next := make([]int, len(base))
	for k, p := range base {
		square := p * p / 2
		if square >= first {
			next[k] = square - first
		} else {
			next[k] = (p - (first-square)%p) % p
		}
	}
	count, sum := 0, 0
	for low := first; low < last; {
		size := min(block, last-low)
		part := composite[:size]
		clear(part)
		for k, p := range base {
			i := next[k]
			for i < len(part) {
				part[i] = true
				i += p
			}
			next[k] = i - size
		}
		for i, c := range part {
			if !c {
				count++
				sum += 2*(low+i) + 1
			}
		}
		sum %= modulus
		low += size
	}
	return primes{count, sum}
}

func mandelbrot(side, first, last int) escapes {
	step := 2.5 / float64(side)
	total, inside := 0, 0
	for row := first; row < last; row++ {
		// float64(a * b) keeps Go from fusing a multiply and an add.
		ci := -1.25 + float64(float64(row)*step)
		for column := 0; column < side; column++ {
			cr := -2.0 + float64(float64(column)*step)
			zr, zi := 0.0, 0.0
			n := 0
			for n < limit {
				rr := float64(zr * zr)
				ii := float64(zi * zi)
				if rr+ii > 4.0 {
					break
				}
				zi = float64(2.0*zr*zi) + ci
				zr = rr - ii + cr
				n++
			}
			total += n
			if n == limit {
				inside++
			}
		}
	}
	return escapes{total, inside}
}

func countPrimes(threads, n int) primes {
	base := basePrimes(n)
	results := make([]primes, threads)
	var wg sync.WaitGroup
	// Index 0 is the number 1, which is not prime.
	odds := n/2 - 1
	for t := range threads {
		first := 1 + odds*t/threads
		last := 1 + odds*(t+1)/threads
		wg.Go(func() { results[t] = sieve(base, first, last) })
	}
	wg.Wait()
	all := primes{1, 2} // the prime 2
	for _, r := range results {
		all.count += r.count
		all.sum = (all.sum + r.sum) % modulus
	}
	return all
}

func countEscapes(threads, side int) escapes {
	results := make([]escapes, threads)
	var wg sync.WaitGroup
	for t := range threads {
		wg.Go(func() { results[t] = mandelbrot(side, side*t/threads, side*(t+1)/threads) })
	}
	wg.Wait()
	var all escapes
	for _, r := range results {
		all.total += r.total
		all.inside += r.inside
	}
	return all
}

func usage() {
	fmt.Fprintln(os.Stderr, "usage: parallel THREADS SIZE [primes | mandelbrot]")
	os.Exit(2)
}

func positive(s string) int {
	n, err := strconv.Atoi(s)
	if err != nil || n < 1 {
		usage()
	}
	return n
}

func main() {
	args := os.Args[1:]
	if len(args) < 2 || len(args) > 3 {
		usage()
	}
	threads, size := positive(args[0]), positive(args[1])
	part := "both"
	if len(args) == 3 {
		part = args[2]
	}
	if part != "both" && part != "primes" && part != "mandelbrot" {
		usage()
	}
	out := bufio.NewWriter(os.Stdout)
	defer out.Flush()
	if part != "mandelbrot" {
		p := countPrimes(threads, size*1_000_000)
		fmt.Fprintln(out, "primes", p.count, p.sum)
	}
	if part != "primes" {
		e := countEscapes(threads, size*4)
		fmt.Fprintln(out, "mandelbrot", e.total, e.inside)
	}
}
