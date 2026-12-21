struct Node {
    key: i64,
    left: Option<Box<Node>>,
    right: Option<Box<Node>>,
}

fn insert(root: &mut Option<Box<Node>>, key: i64) {
    let mut at = root;
    while let Some(n) = at {
        if key == n.key {
            return;
        }
        at = if key < n.key {
            &mut n.left
        } else {
            &mut n.right
        };
    }
    *at = Some(Box::new(Node {
        key,
        left: None,
        right: None,
    }));
}

fn sum(n: &Option<Box<Node>>, depth: i64) -> i64 {
    match n {
        None => 0,
        Some(n) => (n.key * depth)
            .wrapping_add(sum(&n.left, depth + 1))
            .wrapping_add(sum(&n.right, depth + 1)),
    }
}

fn main() {
    let count: i64 = std::env::args().nth(1).unwrap().parse().unwrap();
    let mut root = None;
    let mut x = 42;
    for _ in 0..count {
        x = x * 48271 % 2147483647;
        insert(&mut root, x);
    }
    println!("{}", sum(&root, 1));
}
