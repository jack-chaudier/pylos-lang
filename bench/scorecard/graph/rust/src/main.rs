use std::io::Write;

const LCG_MUL: u64 = 6364136223846793005;
const LCG_ADD: u64 = 1442695040888963407;
const MODULUS: i64 = 1_000_000_007;
const UNREACHED: i64 = -1;

struct Rng {
    state: u64,
}

impl Rng {
    fn next(&mut self) -> u64 {
        self.state = self.state.wrapping_mul(LCG_MUL).wrapping_add(LCG_ADD);
        self.state >> 33
    }

    fn below(&mut self, n: usize) -> usize {
        (self.next() % n as u64) as usize
    }
}

#[derive(Clone, Copy)]
struct Item {
    dist: i64,
    node: usize,
}

impl Item {
    fn before(&self, b: &Item) -> bool {
        self.dist < b.dist || (self.dist == b.dist && self.node < b.node)
    }
}

struct Heap {
    items: Vec<Item>,
}

impl Heap {
    fn push(&mut self, item: Item) {
        self.items.push(item);
        let mut i = self.items.len() - 1;
        while i > 0 {
            let parent = (i - 1) / 2;
            if !item.before(&self.items[parent]) {
                break;
            }
            self.items[i] = self.items[parent];
            i = parent;
        }
        self.items[i] = item;
    }

    fn pop(&mut self) -> Option<Item> {
        let last = self.items.pop()?;
        let n = self.items.len();
        if n == 0 {
            return Some(last);
        }
        let top = self.items[0];
        let mut i = 0;
        loop {
            let mut child = 2 * i + 1;
            if child >= n {
                break;
            }
            if child + 1 < n && self.items[child + 1].before(&self.items[child]) {
                child += 1;
            }
            if !self.items[child].before(&last) {
                break;
            }
            self.items[i] = self.items[child];
            i = child;
        }
        self.items[i] = last;
        Some(top)
    }
}

struct Graph {
    offsets: Vec<i32>,
    targets: Vec<i32>,
    weights: Vec<i32>,
}

impl Graph {
    fn random(n: usize, m: usize, seed: u64) -> Graph {
        let mut rng = Rng { state: seed };
        let mut from = vec![0i32; m];
        let mut to = vec![0i32; m];
        let mut cost = vec![0i32; m];
        for e in 0..m {
            from[e] = rng.below(n) as i32;
            to[e] = rng.below(n) as i32;
            cost[e] = (rng.below(1000) + 1) as i32;
        }
        let mut g = Graph {
            offsets: vec![0; n + 1],
            targets: vec![0; m],
            weights: vec![0; m],
        };
        for e in 0..m {
            g.offsets[from[e] as usize + 1] += 1;
        }
        for v in 0..n {
            g.offsets[v + 1] += g.offsets[v];
        }
        let mut at = vec![0i32; n];
        for v in 0..n {
            at[v] = g.offsets[v];
        }
        for e in 0..m {
            let slot = at[from[e] as usize] as usize;
            g.targets[slot] = to[e];
            g.weights[slot] = cost[e];
            at[from[e] as usize] += 1;
        }
        g
    }
}

fn dijkstra(g: &Graph, source: usize, dist: &mut [i64], heap: &mut Heap) {
    for d in dist.iter_mut() {
        *d = UNREACHED;
    }
    dist[source] = 0;
    heap.push(Item { dist: 0, node: source });
    while let Some(item) = heap.pop() {
        if item.dist > dist[item.node] {
            continue;
        }
        let first = g.offsets[item.node] as usize;
        let last = g.offsets[item.node + 1] as usize;
        for e in first..last {
            let v = g.targets[e] as usize;
            let d = item.dist + g.weights[e] as i64;
            if dist[v] == UNREACHED || d < dist[v] {
                dist[v] = d;
                heap.push(Item { dist: d, node: v });
            }
        }
    }
}

fn graph_part(out: &mut impl Write, n: usize) {
    let g = Graph::random(n, 5 * n, 12345);
    let mut dist = vec![0i64; n];
    let mut heap = Heap { items: Vec::new() };
    for k in 0..4 {
        let source = k * (n / 4);
        dijkstra(&g, source, &mut dist, &mut heap);
        let mut reachable = 0;
        let mut farthest = 0;
        let mut sum = 0;
        for &d in &dist {
            if d != UNREACHED {
                reachable += 1;
                if d > farthest {
                    farthest = d;
                }
                sum = (sum + d) % MODULUS;
            }
        }
        writeln!(out, "source {source} reachable {reachable} max {farthest} sum {sum}").unwrap();
    }
}

struct Node {
    value: i64,
    left: Option<Box<Node>>,
    right: Option<Box<Node>>,
}

fn build(depth: u32, rng: &mut Rng) -> Box<Node> {
    let value = (rng.next() >> 7) as i64;
    let mut node = Box::new(Node { value, left: None, right: None });
    if depth > 0 {
        node.left = Some(build(depth - 1, rng));
        node.right = Some(build(depth - 1, rng));
    }
    node
}

fn checksum(node: &Option<Box<Node>>) -> i64 {
    match node {
        None => 0,
        Some(n) => n.value + checksum(&n.left) + checksum(&n.right),
    }
}

fn tree_part(out: &mut impl Write, depth: u32) {
    let mut rng = Rng { state: 67890 };
    let big = Some(build(depth, &mut rng));
    writeln!(out, "depth {depth} checksum {}", checksum(&big)).unwrap();
    drop(big);
    for d in (4..=depth).step_by(4) {
        let trees = 1u64 << (depth - d + 4);
        let mut sum = 0;
        for _ in 0..trees {
            let tree = Some(build(d, &mut rng));
            sum += checksum(&tree);
        }
        writeln!(out, "trees {trees} depth {d} checksum {sum}").unwrap();
    }
}

fn main() {
    let args: Vec<String> = std::env::args().skip(1).collect();
    if args.len() < 2 {
        eprintln!("usage: graph N D [1|2|both]");
        std::process::exit(2);
    }
    let n: usize = args[0].parse().unwrap_or_else(|_| std::process::exit(2));
    let depth: u32 = args[1].parse().unwrap_or_else(|_| std::process::exit(2));
    let part = args.get(2).map_or("both", |s| s.as_str());
    let mut out = std::io::BufWriter::new(std::io::stdout().lock());
    if part == "1" || part == "both" {
        graph_part(&mut out, n);
    }
    if part == "2" || part == "both" {
        tree_part(&mut out, depth);
    }
    out.flush().unwrap();
}
