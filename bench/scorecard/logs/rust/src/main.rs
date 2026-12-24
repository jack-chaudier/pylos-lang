//! Statistics over a web access log. SPEC.md describes the input and the output.
use std::cmp::Reverse;
use std::collections::HashMap;
use std::io::{self, BufWriter, Write};
use std::process::ExitCode;
use std::{env, fs};

const TOP_COUNT: usize = 20;

struct Request<'a> {
    ip: &'a str,
    method: &'a str,
    path: &'a str,
    status: i64,
    bytes: i64,
    latency: i64,
}

#[derive(Default)]
struct Stats<'a> {
    lines: usize,
    statuses: HashMap<i64, i64>,
    paths: HashMap<&'a str, i64>,
    ips: HashMap<&'a str, i64>,
    latencies: HashMap<&'a str, Vec<i64>>,
}

/// The fields of a line, or None when it does not have exactly seven valid ones.
fn parse_request(line: &str) -> Option<Request<'_>> {
    let mut fields = line.split(' ');
    let ip = fields.next()?;
    let _time = fields.next()?;
    let request = Request {
        ip,
        method: fields.next()?,
        path: fields.next()?,
        status: fields.next()?.parse().ok()?,
        bytes: fields.next()?.parse().ok()?,
        latency: fields.next()?.parse().ok()?,
    };
    fields.next().is_none().then_some(request)
}

/// Count every line. The error is the number of the first bad line.
fn count_requests<'a>(log: &'a str, stats: &mut Stats<'a>) -> Result<(), usize> {
    for line in log.lines() {
        stats.lines += 1;
        let r = parse_request(line).ok_or(stats.lines)?;
        *stats.statuses.entry(r.status).or_default() += 1;
        *stats.paths.entry(r.path).or_default() += 1;
        *stats.ips.entry(r.ip).or_default() += r.bytes;
        stats.latencies.entry(r.method).or_default().push(r.latency);
    }
    Ok(())
}

fn print_top(w: &mut impl Write, title: &str, counts: &HashMap<&str, i64>) -> io::Result<()> {
    writeln!(w, "\n{title}")?;
    let mut entries: Vec<(&str, i64)> = counts.iter().map(|(k, v)| (*k, *v)).collect();
    entries.sort_by_key(|&(key, value)| (Reverse(value), key));
    for (key, value) in entries.iter().take(TOP_COUNT) {
        writeln!(w, "{key} {value}")?;
    }
    Ok(())
}

/// The nearest-rank percentile of at least one sorted value.
fn percentile(sorted: &[i64], percent: usize) -> i64 {
    sorted[(percent * sorted.len()).div_ceil(100) - 1]
}

fn print_latencies(w: &mut impl Write, latencies: HashMap<&str, Vec<i64>>) -> io::Result<()> {
    writeln!(w, "\nlatency by method: p50 p95 p99 mean")?;
    let mut entries: Vec<_> = latencies.into_iter().collect();
    entries.sort();
    for (method, mut values) in entries {
        values.sort();
        let (p50, p95, p99) =
            (percentile(&values, 50), percentile(&values, 95), percentile(&values, 99));
        let mean = values.iter().sum::<i64>() / values.len() as i64;
        writeln!(w, "{method} {p50} {p95} {p99} {mean}")?;
    }
    Ok(())
}

fn print_report(w: &mut impl Write, stats: Stats) -> io::Result<()> {
    writeln!(w, "lines {}\n\nrequests by status", stats.lines)?;
    let mut statuses: Vec<_> = stats.statuses.iter().collect();
    statuses.sort();
    for (status, count) in statuses {
        writeln!(w, "{status} {count}")?;
    }
    print_top(w, "top paths by requests", &stats.paths)?;
    print_top(w, "top clients by bytes", &stats.ips)?;
    writeln!(w, "\ndistinct clients {}", stats.ips.len())?;
    print_latencies(w, stats.latencies)?;
    w.flush()
}

fn main() -> ExitCode {
    let args: Vec<String> = env::args().skip(1).collect();
    let [path] = args.as_slice() else {
        eprintln!("usage: logs FILE");
        return ExitCode::from(2);
    };
    let Ok(log) = fs::read_to_string(path) else {
        eprintln!("cannot read {path}");
        return ExitCode::FAILURE;
    };
    let mut stats = Stats::default();
    if let Err(line) = count_requests(&log, &mut stats) {
        eprintln!("bad line {line}");
        return ExitCode::FAILURE;
    }
    if print_report(&mut BufWriter::new(io::stdout().lock()), stats).is_err() {
        return ExitCode::FAILURE;
    }
    ExitCode::SUCCESS
}
