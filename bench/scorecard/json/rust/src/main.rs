use serde_json::Value;
use std::collections::HashMap;
use std::error::Error;
use std::io::{BufWriter, Write};
use std::time::Instant;

const TOP_COUNT: usize = 1000;

struct Top {
    total: i64,
    id: i64,
    index: usize,
}

fn order_total(order: &Value) -> i64 {
    let Some(items) = order["items"].as_array() else {
        return 0;
    };
    items
        .iter()
        .map(|item| item["qty"].as_i64().unwrap_or(0) * item["price"].as_i64().unwrap_or(0))
        .sum()
}

/// With timing, say on stderr how long a phase took and start the next one.
fn lap(timing: bool, name: &str, start: &mut Instant) {
    if timing {
        eprintln!("{name} {:.3}", start.elapsed().as_secs_f64());
        *start = Instant::now();
    }
}

fn report(out: &mut impl Write, orders: &mut [Value], timing: bool) -> Result<(), Box<dyn Error>> {
    let mut start = Instant::now();
    let mut revenue = 0;
    let mut countries: HashMap<&str, i64> = HashMap::new();
    let mut tags: HashMap<&str, i64> = HashMap::new();
    let mut null_notes = 0;
    let mut best = Vec::new();
    for (index, order) in orders.iter().enumerate() {
        let total = order_total(order);
        revenue += total;
        let country = order["customer"]["country"].as_str().unwrap_or("??");
        *countries.entry(country).or_insert(0) += total;
        if let Some(list) = order["tags"].as_array() {
            for name in list.iter().filter_map(Value::as_str) {
                *tags.entry(name).or_insert(0) += 1;
            }
        }
        if order.get("note").is_some_and(Value::is_null) {
            null_notes += 1;
        }
        let id = order["id"].as_i64().unwrap_or(0);
        best.push(Top { total, id, index });
    }

    writeln!(out, "orders {}", orders.len())?;
    writeln!(out, "revenue {revenue}")?;
    let mut codes: Vec<_> = countries.into_iter().collect();
    codes.sort_by(|a, b| a.0.cmp(b.0));
    for (code, total) in codes {
        writeln!(out, "country {code} {total}")?;
    }
    let mut names: Vec<_> = tags.into_iter().collect();
    names.sort_by(|a, b| b.1.cmp(&a.1).then_with(|| a.0.cmp(b.0)));
    for (name, count) in names.iter().take(10) {
        writeln!(out, "tag {name} {count}")?;
    }
    writeln!(out, "null_notes {null_notes}")?;

    best.sort_by(|a, b| b.total.cmp(&a.total).then(a.id.cmp(&b.id)));
    best.truncate(TOP_COUNT);
    lap(timing, "query", &mut start);
    writeln!(out, "[")?;
    for (i, top) in best.iter().enumerate() {
        // Value's Map is a BTreeMap (no preserve_order), so keys are written sorted.
        if let Some(order) = orders[top.index].as_object_mut() {
            order.remove("tags");
            order.insert("total".to_string(), Value::from(top.total));
        }
        serde_json::to_writer(&mut *out, &orders[top.index])?;
        if i + 1 < best.len() {
            out.write_all(b",")?;
        }
        out.write_all(b"\n")?;
    }
    writeln!(out, "]")?;
    out.flush()?;
    lap(timing, "write", &mut start);
    Ok(())
}

fn main() -> Result<(), Box<dyn Error>> {
    let args: Vec<String> = std::env::args().collect();
    let Some(path) = args.get(1) else {
        return Err("usage: orders FILE [parse|time]".into());
    };
    let timing = args.get(2).is_some_and(|a| a == "time");
    let mut start = Instant::now();
    let source = std::fs::read_to_string(path)?;
    lap(timing, "read", &mut start);
    let mut root: Value = serde_json::from_str(&source)?;
    drop(source);
    lap(timing, "parse", &mut start);
    let Some(orders) = root.as_array_mut() else {
        return Err("expected an array".into());
    };
    let mut out = BufWriter::new(std::io::stdout().lock());
    if args.get(2).is_some_and(|a| a == "parse") {
        writeln!(out, "orders {}", orders.len())?;
    } else {
        report(&mut out, orders, timing)?;
    }
    out.flush()?;
    Ok(())
}
