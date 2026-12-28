package main

import (
	"bufio"
	"bytes"
	"cmp"
	"encoding/json"
	"fmt"
	"os"
	"slices"
	"time"
)

const topCount = 1000

type top struct {
	total, id int
	order     map[string]any
}

type entry struct {
	key   string
	value int
}

func toInt(v any) int {
	f, _ := v.(float64)
	return int(f)
}

func orderTotal(order map[string]any) int {
	total := 0
	items, _ := order["items"].([]any)
	for _, item := range items {
		o, _ := item.(map[string]any)
		total += toInt(o["qty"]) * toInt(o["price"])
	}
	return total
}

func entries(m map[string]int) []entry {
	out := make([]entry, 0, len(m))
	for k, v := range m {
		out = append(out, entry{k, v})
	}
	return out
}

// With timing, say on stderr how long a phase took and start the next one.
func lap(timing bool, name string, start *time.Time) {
	if timing {
		now := time.Now()
		fmt.Fprintf(os.Stderr, "%s %.3f\n", name, now.Sub(*start).Seconds())
		*start = now
	}
}

func report(out *bufio.Writer, orders []any, timing bool) error {
	start := time.Now()
	revenue := 0
	countries := map[string]int{}
	tags := map[string]int{}
	nullNotes := 0
	var best []top
	for _, raw := range orders {
		order, _ := raw.(map[string]any)
		total := orderTotal(order)
		revenue += total
		customer, _ := order["customer"].(map[string]any)
		country, ok := customer["country"].(string)
		if !ok {
			country = "??"
		}
		countries[country] += total
		if list, ok := order["tags"].([]any); ok {
			for _, tag := range list {
				if name, ok := tag.(string); ok {
					tags[name]++
				}
			}
		}
		if note, ok := order["note"]; ok && note == nil {
			nullNotes++
		}
		best = append(best, top{total, toInt(order["id"]), order})
	}

	fmt.Fprintln(out, "orders", len(orders))
	fmt.Fprintln(out, "revenue", revenue)
	codes := entries(countries)
	slices.SortFunc(codes, func(a, b entry) int { return cmp.Compare(a.key, b.key) })
	for _, e := range codes {
		fmt.Fprintln(out, "country", e.key, e.value)
	}
	names := entries(tags)
	slices.SortFunc(names, func(a, b entry) int {
		return cmp.Or(cmp.Compare(b.value, a.value), cmp.Compare(a.key, b.key))
	})
	for i := 0; i < len(names) && i < 10; i++ {
		fmt.Fprintln(out, "tag", names[i].key, names[i].value)
	}
	fmt.Fprintln(out, "null_notes", nullNotes)

	slices.SortStableFunc(best, func(a, b top) int {
		return cmp.Or(cmp.Compare(b.total, a.total), cmp.Compare(a.id, b.id))
	})
	if len(best) > topCount {
		best = best[:topCount]
	}
	lap(timing, "query", &start)
	fmt.Fprintln(out, "[")
	// Encoder writes map keys sorted. HTML escaping is off so that <, > and & stay raw.
	var buf bytes.Buffer
	enc := json.NewEncoder(&buf)
	enc.SetEscapeHTML(false)
	for i, t := range best {
		delete(t.order, "tags")
		t.order["total"] = t.total
		buf.Reset()
		if err := enc.Encode(t.order); err != nil {
			return err
		}
		line := buf.Bytes()
		out.Write(line[:len(line)-1])
		if i+1 < len(best) {
			out.WriteByte(',')
		}
		out.WriteByte('\n')
	}
	fmt.Fprintln(out, "]")
	if err := out.Flush(); err != nil {
		return err
	}
	lap(timing, "write", &start)
	return nil
}

func run() error {
	if len(os.Args) < 2 {
		return fmt.Errorf("usage: orders FILE [parse|time]")
	}
	timing := len(os.Args) > 2 && os.Args[2] == "time"
	start := time.Now()
	source, err := os.ReadFile(os.Args[1])
	if err != nil {
		return err
	}
	lap(timing, "read", &start)
	var root any
	if err := json.Unmarshal(source, &root); err != nil {
		return err
	}
	lap(timing, "parse", &start)
	orders, ok := root.([]any)
	if !ok {
		return fmt.Errorf("expected an array")
	}
	out := bufio.NewWriter(os.Stdout)
	if len(os.Args) > 2 && os.Args[2] == "parse" {
		fmt.Fprintln(out, "orders", len(orders))
	} else if err := report(out, orders, timing); err != nil {
		return err
	}
	return out.Flush()
}

func main() {
	if err := run(); err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
}
