fn escape(cx: f64, cy: f64) -> i64 {
    let (mut x, mut y, mut i) = (0.0, 0.0, 0);
    while i < 128 && x * x + y * y <= 4.0 {
        let next = x * x - y * y + cx;
        y = 2.0 * x * y + cy;
        x = next;
        i += 1;
    }
    i
}

fn main() {
    let n: i64 = std::env::args().nth(1).unwrap().parse().unwrap();
    let step = 3.0 / n as f64;
    let mut total = 0;
    for row in 0..n {
        let cy = row as f64 * step - 1.5;
        for col in 0..n {
            total += escape(col as f64 * step - 2.0, cy);
        }
    }
    println!("{total}");
}
