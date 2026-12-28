// Statistics over a web access log. SPEC.md describes the input and the output.
package main

import (
	"bufio"
	"cmp"
	"fmt"
	"io"
	"os"
	"slices"
	"strconv"
	"strings"
)

const topCount = 20

type request struct {
	ip, method, path       string
	status, bytes, latency int
}

type stats struct {
	lines     int
	statuses  map[int]int
	paths     map[string]int
	ips       map[string]int
	latencies map[string][]int
}

func newStats() *stats {
	return &stats{
		statuses:  map[int]int{},
		paths:     map[string]int{},
		ips:       map[string]int{},
		latencies: map[string][]int{},
	}
}

// parseRequest reports false when the line does not have exactly seven valid fields.
func parseRequest(line string) (r request, ok bool) {
	r.ip, line, _ = strings.Cut(line, " ")
	_, line, _ = strings.Cut(line, " ")
	r.method, line, _ = strings.Cut(line, " ")
	r.path, line, _ = strings.Cut(line, " ")
	status, line, _ := strings.Cut(line, " ")
	bytes, line, _ := strings.Cut(line, " ")
	latency, _, more := strings.Cut(line, " ")
	if more {
		return r, false
	}
	var err error
	if r.status, err = strconv.Atoi(status); err != nil {
		return r, false
	}
	if r.bytes, err = strconv.Atoi(bytes); err != nil {
		return r, false
	}
	if r.latency, err = strconv.Atoi(latency); err != nil {
		return r, false
	}
	return r, true
}

// countRequests counts every line and stops at the first bad one.
func countRequests(log string, s *stats) error {
	for line := range strings.Lines(log) {
		s.lines++
		r, ok := parseRequest(strings.TrimSuffix(line, "\n"))
		if !ok {
			return fmt.Errorf("bad line %d", s.lines)
		}
		s.statuses[r.status]++
		s.paths[r.path]++
		s.ips[r.ip] += r.bytes
		s.latencies[r.method] = append(s.latencies[r.method], r.latency)
	}
	return nil
}

type entry[K cmp.Ordered, V any] struct {
	key   K
	value V
}

func entries[K cmp.Ordered, V any](m map[K]V) []entry[K, V] {
	list := make([]entry[K, V], 0, len(m))
	for k, v := range m {
		list = append(list, entry[K, V]{k, v})
	}
	return list
}

func byKey[K cmp.Ordered, V any](a, b entry[K, V]) int { return cmp.Compare(a.key, b.key) }

func printTop(w io.Writer, title string, counts map[string]int) {
	fmt.Fprintf(w, "\n%s\n", title)
	list := entries(counts)
	slices.SortFunc(list, func(a, b entry[string, int]) int {
		return cmp.Or(cmp.Compare(b.value, a.value), cmp.Compare(a.key, b.key))
	})
	for _, e := range list[:min(topCount, len(list))] {
		fmt.Fprintln(w, e.key, e.value)
	}
}

// percentile is the nearest-rank percentile of at least one sorted value.
func percentile(sorted []int, percent int) int {
	return sorted[(percent*len(sorted)+99)/100-1]
}

func printLatencies(w io.Writer, latencies map[string][]int) {
	fmt.Fprint(w, "\nlatency by method: p50 p95 p99 mean\n")
	list := entries(latencies)
	slices.SortFunc(list, byKey)
	for _, e := range list {
		slices.Sort(e.value)
		sum := 0
		for _, v := range e.value {
			sum += v
		}
		fmt.Fprintln(w, e.key, percentile(e.value, 50), percentile(e.value, 95),
			percentile(e.value, 99), sum/len(e.value))
	}
}

func printReport(w io.Writer, s *stats) {
	fmt.Fprintf(w, "lines %d\n\nrequests by status\n", s.lines)
	statuses := entries(s.statuses)
	slices.SortFunc(statuses, byKey)
	for _, e := range statuses {
		fmt.Fprintln(w, e.key, e.value)
	}
	printTop(w, "top paths by requests", s.paths)
	printTop(w, "top clients by bytes", s.ips)
	fmt.Fprintf(w, "\ndistinct clients %d\n", len(s.ips))
	printLatencies(w, s.latencies)
}

func main() {
	if len(os.Args) != 2 {
		fmt.Fprintln(os.Stderr, "usage: logs FILE")
		os.Exit(2)
	}
	data, err := os.ReadFile(os.Args[1])
	if err != nil {
		fmt.Fprintln(os.Stderr, "cannot read", os.Args[1])
		os.Exit(1)
	}
	s := newStats()
	if err := countRequests(string(data), s); err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
	w := bufio.NewWriter(os.Stdout)
	defer w.Flush()
	printReport(w, s)
}
