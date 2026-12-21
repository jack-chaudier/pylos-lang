fn main() {
    let n: i64 = std::env::args().nth(1).unwrap().parse().unwrap();
    let mut x: u64 = 42;
    for _ in 0..n {
        x ^= x << 13;
        x ^= x >> 7;
        x ^= x << 17;
    }
    println!("{x}");
}
