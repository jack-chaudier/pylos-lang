package main

import (
	"bufio"
	"fmt"
	"os"
	"strconv"
)

const (
	lcgMul    uint64 = 6364136223846793005
	lcgAdd    uint64 = 1442695040888963407
	modulus          = 1_000_000_007
	unreached        = -1
)

type rng struct{ state uint64 }

func (r *rng) next() uint64 {
	r.state = r.state*lcgMul + lcgAdd
	return r.state >> 33
}

func (r *rng) below(n int) int { return int(r.next() % uint64(n)) }

type item struct{ dist, node int }

func (a item) before(b item) bool {
	return a.dist < b.dist || (a.dist == b.dist && a.node < b.node)
}

type heap struct{ items []item }

func (h *heap) push(it item) {
	h.items = append(h.items, it)
	i := len(h.items) - 1
	for i > 0 {
		parent := (i - 1) / 2
		if !it.before(h.items[parent]) {
			break
		}
		h.items[i] = h.items[parent]
		i = parent
	}
	h.items[i] = it
}

func (h *heap) pop() (item, bool) {
	if len(h.items) == 0 {
		return item{}, false
	}
	last := h.items[len(h.items)-1]
	h.items = h.items[:len(h.items)-1]
	n := len(h.items)
	if n == 0 {
		return last, true
	}
	top := h.items[0]
	i := 0
	for {
		child := 2*i + 1
		if child >= n {
			break
		}
		if child+1 < n && h.items[child+1].before(h.items[child]) {
			child++
		}
		if !h.items[child].before(last) {
			break
		}
		h.items[i] = h.items[child]
		i = child
	}
	h.items[i] = last
	return top, true
}

type graph struct{ offsets, targets, weights []int32 }

func randomGraph(n, m int, seed uint64) graph {
	r := rng{seed}
	from := make([]int32, m)
	to := make([]int32, m)
	cost := make([]int32, m)
	for e := 0; e < m; e++ {
		from[e] = int32(r.below(n))
		to[e] = int32(r.below(n))
		cost[e] = int32(r.below(1000) + 1)
	}
	g := graph{make([]int32, n+1), make([]int32, m), make([]int32, m)}
	for e := 0; e < m; e++ {
		g.offsets[int(from[e])+1]++
	}
	for v := 0; v < n; v++ {
		g.offsets[v+1] += g.offsets[v]
	}
	at := make([]int32, n)
	for v := 0; v < n; v++ {
		at[v] = g.offsets[v]
	}
	for e := 0; e < m; e++ {
		slot := int(at[from[e]])
		g.targets[slot] = to[e]
		g.weights[slot] = cost[e]
		at[from[e]]++
	}
	return g
}

func dijkstra(g graph, source int, dist []int, h *heap) {
	for v := range dist {
		dist[v] = unreached
	}
	dist[source] = 0
	h.push(item{0, source})
	for {
		it, ok := h.pop()
		if !ok {
			break
		}
		if it.dist > dist[it.node] {
			continue
		}
		first := int(g.offsets[it.node])
		last := int(g.offsets[it.node+1])
		for e := first; e < last; e++ {
			v := int(g.targets[e])
			d := it.dist + int(g.weights[e])
			if dist[v] == unreached || d < dist[v] {
				dist[v] = d
				h.push(item{d, v})
			}
		}
	}
}

func graphPart(out *bufio.Writer, n int) {
	g := randomGraph(n, 5*n, 12345)
	dist := make([]int, n)
	var h heap
	for k := 0; k < 4; k++ {
		source := k * (n / 4)
		dijkstra(g, source, dist, &h)
		reachable, farthest, sum := 0, 0, 0
		for _, d := range dist {
			if d != unreached {
				reachable++
				if d > farthest {
					farthest = d
				}
				sum = (sum + d) % modulus
			}
		}
		fmt.Fprintln(out, "source", source, "reachable", reachable, "max", farthest, "sum", sum)
	}
}

type node struct {
	value       int
	left, right *node
}

func build(depth int, r *rng) *node {
	n := &node{value: int(r.next()) >> 7}
	if depth > 0 {
		n.left = build(depth-1, r)
		n.right = build(depth-1, r)
	}
	return n
}

func checksum(n *node) int {
	if n == nil {
		return 0
	}
	return n.value + checksum(n.left) + checksum(n.right)
}

func treePart(out *bufio.Writer, depth int) {
	r := rng{67890}
	big := build(depth, &r)
	fmt.Fprintln(out, "depth", depth, "checksum", checksum(big))
	big = nil
	for d := 4; d <= depth; d += 4 {
		trees := 1 << (depth - d + 4)
		sum := 0
		for i := 0; i < trees; i++ {
			sum += checksum(build(d, &r))
		}
		fmt.Fprintln(out, "trees", trees, "depth", d, "checksum", sum)
	}
}

func run() int {
	args := os.Args[1:]
	if len(args) < 2 {
		fmt.Fprintln(os.Stderr, "usage: graph N D [1|2|both]")
		return 2
	}
	n, err := strconv.Atoi(args[0])
	if err != nil {
		return 2
	}
	depth, err := strconv.Atoi(args[1])
	if err != nil {
		return 2
	}
	part := "both"
	if len(args) > 2 {
		part = args[2]
	}
	out := bufio.NewWriter(os.Stdout)
	defer out.Flush()
	if part == "1" || part == "both" {
		graphPart(out, n)
	}
	if part == "2" || part == "both" {
		treePart(out, depth)
	}
	return 0
}

func main() { os.Exit(run()) }
