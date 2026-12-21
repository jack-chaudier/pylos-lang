fn main() {
    let n: usize = std::env::args().nth(1).unwrap().parse().unwrap();
    let mut x: i64 = 42;
    let mut xs = Vec::new();
    for _ in 0..n {
        x = x * 48271 % 2147483647;
        xs.push(x);
    }
    xs.sort();
    let mut sum: i64 = 0;
    for i in 0..xs.len() {
        sum = sum.wrapping_mul(31).wrapping_add(xs[i]);
    }
    println!("{sum}");
}
