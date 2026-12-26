# logs: statistics over a web access log

## Input

One argument, the path of the log. `python3 gen.py` writes `data/access.log`
(1,500,000 lines, 109,069,453 bytes, fixed seed, about 5 s): 49,890 distinct
paths and 193,307 distinct client addresses, both Zipf-like. Lines end with
`\n` and have seven fields separated by one space:

    203.0.113.7 2026-03-14T09:26:53Z GET /api/v2/items/4821 200 5123 37

client, time, method, path, status, response bytes, latency in ms. The last
three are decimal integers. The time is not used.

## Output

Sections separated by an empty line, values separated by one space:

    lines N

    requests by status
    STATUS COUNT                  ascending by status

    top paths by requests
    PATH COUNT                    20 rows, count descending, then path ascending

    top clients by bytes
    IP BYTES                      20 rows, bytes descending, then address ascending

    distinct clients N

    latency by method: p50 p95 p99 mean
    METHOD P50 P95 P99 MEAN       ascending by method

A percentile is the nearest rank: item ceil(p * n / 100), counted from 1, of the
sorted latencies. The mean is the sum divided by the count, rounded down.

A line without exactly the fields above stops the program with `bad line N` on
stderr and status 1. An unreadable file gives `cannot read PATH` and status 1,
and a wrong number of arguments a usage line and status 2.

## Algorithm, the same in all three

1. Read the whole file into memory as one string.
2. In one pass over the lines, take the fields as slices of that string without
   copying, parse three integers, and update four hash maps: requests by status
   (integer key), requests by path, bytes by address, and a growing array of
   latencies by method (string keys that borrow the file's text).
3. Copy each map to an array and sort all of it by comparison. Sort the
   latencies of each method.
