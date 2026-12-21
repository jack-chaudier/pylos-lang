fn main() {
    let n: usize = std::env::args().nth(1).unwrap().parse().unwrap();
    let mut composite = vec![0u8; n];
    let mut p = 2;
    while p * p < n {
        if composite[p] == 0 {
            let mut j = p * p;
            while j < n {
                composite[j] = 1;
                j += p;
            }
        }
        p += 1;
    }
    let mut count = 0;
    for i in 2..n {
        if composite[i] == 0 {
            count += 1;
        }
    }
    println!("{count}");
}
