//! Prime sieve and Mandelbrot escape counts, each split across threads.
use std::io::{self, BufWriter, Write};
use std::process::ExitCode;
use std::thread;

const BLOCK: usize = 32768; // odd numbers sieved at a time
const MODULUS: usize = 1_000_000_007;
const LIMIT: usize = 200;

struct Primes {
    count: usize,
    sum: usize,
}

struct Escapes {
    total: usize,
    inside: usize,
}

/// The odd primes p with p * p < n.
fn base_primes(n: usize) -> Vec<usize> {
    let mut root = 1;
    while root * root < n {
        root += 1;
    }
    let mut composite = vec![false; root + 1];
    let mut primes = Vec::new();
    for p in (3..=root).step_by(2) {
        if composite[p] {
            continue;
        }
        primes.push(p);
        for m in (p * p..=root).step_by(p) {
            composite[m] = true;
        }
    }
    primes
}

/// Sieve the odd numbers 2 * i + 1 for i in first..last.
fn sieve(base: &[usize], first: usize, last: usize) -> Primes {
    let mut composite = vec![false; BLOCK];
    // Where each prime next strikes, relative to the current block.
    let mut next: Vec<usize> = base
        .iter()
        .map(|&p| {
            let square = p * p / 2;
            if square >= first {
                square - first
            } else {
                (p - (first - square) % p) % p
            }
        })
        .collect();
    let mut count = 0;
    let mut sum = 0;
    let mut low = first;
    while low < last {
        let size = BLOCK.min(last - low);
        let part = &mut composite[..size];
        part.fill(false);
        for (&p, start) in base.iter().zip(&mut next) {
            let mut i = *start;
            while i < part.len() {
                part[i] = true;
                i += p;
            }
            *start = i - size;
        }
        for (i, &c) in part.iter().enumerate() {
            if !c {
                count += 1;
                sum += 2 * (low + i) + 1;
            }
        }
        sum %= MODULUS;
        low += size;
    }
    Primes { count, sum }
}

fn mandelbrot(side: usize, first: usize, last: usize) -> Escapes {
    let step = 2.5 / side as f64;
    let mut total = 0;
    let mut inside = 0;
    for row in first..last {
        let ci = -1.25 + row as f64 * step;
        for column in 0..side {
            let cr = -2.0 + column as f64 * step;
            let (mut zr, mut zi) = (0.0, 0.0);
            let mut n = 0;
            while n < LIMIT {
                let rr = zr * zr;
                let ii = zi * zi;
                if rr + ii > 4.0 {
                    break;
                }
                zi = 2.0 * zr * zi + ci;
                zr = rr - ii + cr;
                n += 1;
            }
            total += n;
            if n == LIMIT {
                inside += 1;
            }
        }
    }
    Escapes { total, inside }
}

fn count_primes(threads: usize, n: usize) -> Primes {
    let base = &base_primes(n)[..];
    // Index 0 is the number 1, which is not prime.
    let odds = n / 2 - 1;
    thread::scope(|scope| {
        let handles: Vec<_> = (0..threads)
            .map(|t| {
                let first = 1 + odds * t / threads;
                let last = 1 + odds * (t + 1) / threads;
                scope.spawn(move || sieve(base, first, last))
            })
            .collect();
        let mut all = Primes { count: 1, sum: 2 }; // the prime 2
        for handle in handles {
            let r = handle.join().unwrap();
            all.count += r.count;
            all.sum = (all.sum + r.sum) % MODULUS;
        }
        all
    })
}

fn count_escapes(threads: usize, side: usize) -> Escapes {
    thread::scope(|scope| {
        let handles: Vec<_> = (0..threads)
            .map(|t| {
                let first = side * t / threads;
                let last = side * (t + 1) / threads;
                scope.spawn(move || mandelbrot(side, first, last))
            })
            .collect();
        let mut all = Escapes { total: 0, inside: 0 };
        for handle in handles {
            let r = handle.join().unwrap();
            all.total += r.total;
            all.inside += r.inside;
        }
        all
    })
}

fn positive(s: &str) -> Option<usize> {
    s.parse().ok().filter(|&n| n > 0)
}

fn parse(args: &[String]) -> Option<(usize, usize, &str)> {
    let (threads, size, part) = match args {
        [threads, size] => (threads, size, "both"),
        [threads, size, part] => (threads, size, part.as_str()),
        _ => return None,
    };
    if !["both", "primes", "mandelbrot"].contains(&part) {
        return None;
    }
    Some((positive(threads)?, positive(size)?, part))
}

fn main() -> ExitCode {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let Some((threads, size, part)) = parse(&args) else {
        eprintln!("usage: parallel THREADS SIZE [primes | mandelbrot]");
        return ExitCode::from(2);
    };
    let mut out = BufWriter::new(io::stdout().lock());
    if part != "mandelbrot" {
        let p = count_primes(threads, size * 1_000_000);
        writeln!(out, "primes {} {}", p.count, p.sum).unwrap();
    }
    if part != "primes" {
        let e = count_escapes(threads, size * 4);
        writeln!(out, "mandelbrot {} {}", e.total, e.inside).unwrap();
    }
    ExitCode::SUCCESS
}
