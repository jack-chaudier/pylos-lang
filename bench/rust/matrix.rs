fn multiply(a: &[f64], b: &[f64], out: &mut [f64], n: usize) {
    for i in 0..n {
        for k in 0..n {
            let scale = a[i * n + k];
            for j in 0..n {
                out[i * n + j] += scale * b[k * n + j];
            }
        }
    }
}

fn main() {
    let n: usize = std::env::args().nth(1).unwrap().parse().unwrap();
    let a: Vec<f64> = (0..n * n).map(|i| (i % 7) as f64).collect();
    let b: Vec<f64> = (0..n * n).map(|i| (i % 5) as f64).collect();
    let mut out = vec![0.0; n * n];
    multiply(&a, &b, &mut out, n);
    let mut trace = 0.0;
    for i in 0..n {
        trace += out[i * n + i];
    }
    println!("{}", trace as i64);
}
