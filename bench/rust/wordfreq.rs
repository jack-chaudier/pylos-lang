use std::collections::HashMap;

fn main() {
    let text = std::fs::read(std::env::args().nth(1).unwrap()).unwrap();
    let mut counts: HashMap<&[u8], i64> = HashMap::new();
    for word in text.split(|&b| b == b' ' || b == b'\n') {
        if !word.is_empty() {
            *counts.entry(word).or_insert(0) += 1;
        }
    }
    let mut words: Vec<_> = counts.into_iter().collect();
    words.sort_by(|a, b| b.1.cmp(&a.1).then(a.0.cmp(b.0)));
    for (word, count) in words.iter().take(10) {
        println!("{} {count}", std::str::from_utf8(word).unwrap());
    }
}
