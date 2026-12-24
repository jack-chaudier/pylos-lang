# json: parse, query and write JSON with the dynamic tree

Run: `bin/X data/orders.json` (a second argument `parse` parses and prints only the
order count; `time` also prints phase times to stderr).

Input (`python3 gen.py [PATH [COUNT]]`, default `data/orders.json`, 130000 orders,
seed 20260101): one array of objects
`{id, customer:{name,country,member}, items:[{sku,qty,price}] (1..8), tags:[str] (0..5),
note: absent|null|str, shipping:{street,zip,express,cost}}`. All numbers are integers.

total = sum over items of qty*price (cents; shipping cost is not included).

Output, all lines ending in `\n`:

    orders <count>
    revenue <sum of totals>
    country <CC> <sum of totals>          one per country, sorted by code
    tag <name> <count>                    10 most frequent, by count desc, then name by bytes
    null_notes <orders whose note key is present and null>
    [
    <object>,                             the 1000 orders with the highest total
    ...                                   (total desc, then id asc), one per line,
    <object>                              no comma after the last
    ]

Each object is the input order with `tags` removed and `total` added, compact, with
the keys of every object sorted by bytes. Strings: `"` and `\` escaped, `\b \t \n \f \r`
short, other bytes below 0x20 as `\u00xx` (lowercase), everything else raw, including
non-ASCII, `<`, `>`, `&`, `/`. The data has no U+2028/U+2029 (Go always escapes those).
