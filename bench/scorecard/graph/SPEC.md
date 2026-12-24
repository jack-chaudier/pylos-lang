# Workload `graph`: data structures and allocation

Usage: `prog N D [1|2|both]` (default `both`). No input file. `run.txt`: `300000 18`.

Generator (all arithmetic wrapping u64): `state = state * 6364136223846793005 + 1442695040888963407; output = state >> 33`.
`below(n) = output % n`. Each part has its own generator, so a part prints the same alone or together.

Part 1 (seed 12345): for each of `M = 5N` edges draw `from = below(N)`, `to = below(N)`, `weight = below(1000) + 1`.
Build CSR arrays (offsets, targets, weights; 32-bit) by counting sort, stable in edge order.
Run Dijkstra from sources `k*(N/4)`, k = 0..3, with a hand-written binary min-heap of (distance, node) pairs, lazy deletion.
Line per source: `source S reachable R max M sum X` (X = sum of finite distances mod 1000000007).

Part 2 (seed 67890): a depth-d tree has 2^(d+1)-1 nodes. A node's value is `output >> 7`, drawn in preorder.
Build depth D, checksum (sum of values), free: `depth D checksum C`.
Then for d = 4, 8, ... <= D: build, checksum and free `2^(D-d+4)` trees: `trees T depth d checksum C`.
No sum reaches 2^63.
