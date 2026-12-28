#!/usr/bin/env python3
"""Write data/orders.json (or argv[1]) with argv[2] orders, from a fixed seed."""
import json
import os
import random
import sys

SEED = 20260101
FIRST = ["Ada", "Zoë", "José", "Björn", "Chloé", "Łukasz", "Søren", "Mina", "李", "Ólafur", "Grace", "Alan"]
LAST = ["Lovelace", "Müller", "O'Brien", "Nuñez", "Ångström", 'Smith "Smitty"', "山田", "Dvořák", "Hopper", "Back\\slash"]
COUNTRIES = ["US", "DE", "GB", "FR", "JP", "BR", "IN", "CA", "AU", "SE", "NO", "PL", "ES", "IT", "NL", "MX", "ZA", "KR", "CN", "CH"]
TAGS = ["gift", "rush", "fragile", "bulk", "promo", "repeat", "wholesale", "café", "R&D", "<vip>", "a>b", "intl", "eco", "return", "preorder",
        "backorder", "clearance", "seasonal", "b2b", "b2c", "paid", "cod", "heavy", "cold", "digital", "sample", "new", "flagged", "überraschung", "日本"]
# Pieces of a note, already written as the inside of a JSON string.
NOTE = ["leave at door", "ring twice", r"line one\nline two", r"col\tumn", r"C:\\tmp\\x", r"caf\u00e9", r"\u00fcber \u4e2d", r"\ud83d\ude00", "if x < y && y > z", r"say \"hi\"", "naïve résumé", "a/b", r"a\/b", r"\b\f\r", r"\u0001"]
STREETS = ["Main St", "Rue de l'Église", "Hauptstraße", "Calle Peña", "Elm <Court>", "R&D Park"]


def dumps(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def main():
    out = sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "orders.json")
    count = int(sys.argv[2]) if len(sys.argv) > 2 else 130000
    rng = random.Random(SEED)
    weights = [1.0 / (i + 2) for i in range(len(TAGS))]
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    with open(out, "w", encoding="utf-8", newline="\n") as f:
        f.write("[\n")
        for n in range(count):
            customer = {"name": rng.choice(FIRST) + " " + rng.choice(LAST), "country": rng.choice(COUNTRIES), "member": rng.random() < 0.3}
            items = [{"sku": "SKU-%06d" % rng.randrange(1000000), "qty": rng.randint(1, 9), "price": rng.randint(50, 50000)} for _ in range(rng.randint(1, 8))]
            tags = rng.choices(TAGS, weights, k=rng.randint(0, 5))
            parts = ['"id":%d' % (n + 1), '"customer":' + dumps(customer), '"items":' + dumps(items), '"tags":' + dumps(tags)]
            roll = rng.random()
            if roll < 0.25:
                parts.append('"note":null')
            elif roll < 0.75:
                parts.append('"note":"' + " ".join(rng.choices(NOTE, k=rng.randint(1, 4))) + '"')
            shipping = {"street": "%d %s" % (rng.randint(1, 999), rng.choice(STREETS)), "zip": "%05d" % rng.randrange(100000), "express": rng.random() < 0.2, "cost": rng.randrange(0, 3000)}
            parts.append('"shipping":' + dumps(shipping))
            f.write("{" + ",".join(parts) + "}" + (",\n" if n + 1 < count else "\n"))
        f.write("]\n")


if __name__ == "__main__":
    main()
