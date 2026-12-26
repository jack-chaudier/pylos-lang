"""Writes data/access.log (deterministic). Usage: python3 gen.py [LINES] [OUTPUT]"""
import datetime
import os
import random
import sys
from itertools import accumulate

LINES = int(sys.argv[1]) if len(sys.argv) > 1 else 1_500_000
HERE = os.path.dirname(os.path.abspath(__file__))
OUT = sys.argv[2] if len(sys.argv) > 2 else os.path.join(HERE, "data", "access.log")
PATHS, IPS, CHUNK = 50_000, 200_000, 100_000
rng = random.Random(20260314)

SECTIONS = ["items", "users", "orders", "search", "images", "reports", "sessions", "carts"]
paths = []
for i in range(PATHS):
    kind = i % 10
    if kind < 7:
        paths.append(f"/api/v{1 + i % 3}/{SECTIONS[i % 8]}/{i}")
    elif kind < 9:
        paths.append(f"/static/{SECTIONS[i % 8]}/{i:06x}.js")
    else:
        paths.append(f"/{SECTIONS[i % 8]}/{i}/details")
rng.shuffle(paths)

# Distinct addresses: sample 32-bit integers in 11.0.0.0 to 203.255.255.255.
ips = [".".join(str(n >> s & 255) for s in (24, 16, 8, 0))
       for n in rng.sample(range(11 << 24, 204 << 24), IPS)]

path_weights = list(accumulate(1 / (r + 1) ** 0.9 for r in range(PATHS)))
ip_weights = list(accumulate(1 / (r + 1) ** 0.7 for r in range(IPS)))
METHODS, METHOD_W = ["GET", "POST", "PUT", "DELETE", "HEAD"], [78, 12, 5, 3, 2]
STATUS = [200, 201, 204, 301, 304, 400, 401, 403, 404, 429, 500, 502, 503]
STATUS_W = [700, 40, 20, 25, 90, 15, 12, 8, 60, 10, 10, 5, 5]
SCALE = {"GET": 3.3, "POST": 4.2, "PUT": 4.0, "DELETE": 3.7, "HEAD": 2.3}

os.makedirs(os.path.dirname(os.path.abspath(OUT)), exist_ok=True)
clock = datetime.datetime(2026, 3, 14, 0, 0, 0)
second = datetime.timedelta(seconds=1)
stamp = clock.strftime("%Y-%m-%dT%H:%M:%SZ")
with open(OUT, "w", encoding="ascii", newline="\n") as f:
    left = LINES
    while left:
        n = min(CHUNK, left)
        left -= n
        rows = []
        for ip, path, method, status in zip(
                rng.choices(ips, cum_weights=ip_weights, k=n),
                rng.choices(paths, cum_weights=path_weights, k=n),
                rng.choices(METHODS, METHOD_W, k=n),
                rng.choices(STATUS, STATUS_W, k=n)):
            if rng.random() < 0.06:
                clock += second
                stamp = clock.strftime("%Y-%m-%dT%H:%M:%SZ")
            size = 0 if method == "HEAD" or status in (204, 304) else int(rng.lognormvariate(8, 1.4))
            ms = 1 + int(rng.lognormvariate(SCALE[method], 0.8))
            rows.append(f"{ip} {stamp} {method} {path} {status} {size} {ms}\n")
        f.write("".join(rows))
