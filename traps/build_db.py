"""Build traps/shop.db: a small, deterministic e-commerce database full of
ordinary data quirks (split shipments, NULLs, timestamps stored as text...).

Nothing here is exotic. Every quirk below exists in most production databases,
and each one turns a plausible-looking SQL query into a confident wrong answer.

    python traps/build_db.py            # writes traps/shop.db
"""

import random
import sqlite3
import sys
from datetime import datetime, timedelta
from pathlib import Path

SEED = 7
COUNTRIES = ["France", "Germany", "Spain", "Italy", "Belgium", "Netherlands"]
CATEGORIES = {
    "Electronics": [("Headphones", 8900), ("USB-C Hub", 3900), ("Webcam", 6400), ("Keyboard", 7900)],
    "Books": [("SQL for Humans", 2900), ("Agents in Practice", 3500), ("Data Cooking", 2400)],
    "Home": [("Desk Lamp", 4500), ("Mug", 1200), ("Plant Pot", 1800), ("Chair Cushion", 2600)],
}
FIRST = ["Alice", "Bruno", "Chloé", "David", "Emma", "Farid", "Greta", "Hugo", "Inès", "Jonas",
         "Karim", "Léa", "Marco", "Nina", "Omar", "Paula", "Quentin", "Rosa", "Sven", "Talia"]
LAST = ["Martin", "Schmidt", "García", "Rossi", "Dubois", "Jansen", "Peeters", "Bernard",
        "Müller", "López", "Bianchi", "Lambert", "de Vries", "Moreau", "Weber"]

SCHEMA = """
CREATE TABLE customers (
    id          INTEGER PRIMARY KEY,
    name        TEXT NOT NULL,
    email       TEXT NOT NULL,
    country     TEXT,              -- NULL when unknown
    referred_by INTEGER REFERENCES customers(id),  -- NULL when organic
    created_at  TEXT NOT NULL
);
CREATE TABLE products (
    id          INTEGER PRIMARY KEY,
    name        TEXT NOT NULL,
    category    TEXT NOT NULL,
    price_cents INTEGER NOT NULL
);
CREATE TABLE orders (
    id          INTEGER PRIMARY KEY,
    customer_id INTEGER NOT NULL REFERENCES customers(id),
    ordered_at  TEXT NOT NULL,     -- 'YYYY-MM-DD HH:MM:SS'
    status      TEXT NOT NULL,     -- paid | refunded | cancelled
    total_cents INTEGER NOT NULL
);
CREATE TABLE order_items (
    id               INTEGER PRIMARY KEY,
    order_id         INTEGER NOT NULL REFERENCES orders(id),
    product_id       INTEGER NOT NULL REFERENCES products(id),
    quantity         INTEGER NOT NULL,
    unit_price_cents INTEGER NOT NULL
);
CREATE TABLE shipments (            -- an order can ship in several parcels
    id         INTEGER PRIMARY KEY,
    order_id   INTEGER NOT NULL REFERENCES orders(id),
    carrier    TEXT NOT NULL,
    shipped_at TEXT NOT NULL
);
"""


def build(path: Path) -> None:
    rng = random.Random(SEED)
    if path.exists():
        path.unlink()
    con = sqlite3.connect(path)
    con.executescript(SCHEMA)

    # products
    pid = 0
    products = []
    for cat, items in CATEGORIES.items():
        for name, price in items:
            pid += 1
            products.append((pid, name, cat, price))
    con.executemany("INSERT INTO products VALUES (?,?,?,?)", products)

    # customers: ~8% unknown country, ~30% referred by an earlier customer
    customers = []
    start = datetime(2023, 1, 1)
    for cid in range(1, 241):
        name = f"{rng.choice(FIRST)} {rng.choice(LAST)}"
        email = f"{name.lower().replace(' ', '.')}.{cid}@example.com"
        country = None if rng.random() < 0.08 else rng.choice(COUNTRIES)
        referred = rng.randint(1, cid - 1) if cid > 10 and rng.random() < 0.30 else None
        created = (start + timedelta(days=rng.randint(0, 540))).strftime("%Y-%m-%d %H:%M:%S")
        customers.append((cid, name, email, country, referred, created))
    con.executemany("INSERT INTO customers VALUES (?,?,?,?,?,?)", customers)

    # orders, items, shipments
    oid = iid = sid = 0
    orders, items, ships = [], [], []
    for cid in range(1, 241):
        if rng.random() < 0.15:          # some customers never order
            continue
        for _ in range(rng.randint(1, 6)):
            oid += 1
            day = datetime(2024, 1, 1) + timedelta(days=rng.randint(0, 365),
                                                   seconds=rng.randint(0, 86399))
            if oid % 23 == 0:            # a few orders land on the evening of Dec 31
                day = datetime(2024, 12, 31, rng.randint(9, 23), rng.randint(0, 59), rng.randint(0, 59))
            r = rng.random()
            status = "paid" if r < 0.82 else ("refunded" if r < 0.92 else "cancelled")
            total = 0
            for p in rng.sample(products, rng.randint(1, 4)):
                iid += 1
                qty = rng.randint(1, 3)
                items.append((iid, oid, p[0], qty, p[3]))
                total += qty * p[3]
            orders.append((oid, cid, day.strftime("%Y-%m-%d %H:%M:%S"), status, total))
            if status != "cancelled":
                for k in range(1 if rng.random() < 0.6 else rng.randint(2, 3)):  # split parcels
                    sid += 1
                    shipped = day + timedelta(days=1 + k, hours=rng.randint(0, 12))
                    ships.append((sid, oid, rng.choice(["DHL", "UPS", "Colissimo"]),
                                  shipped.strftime("%Y-%m-%d %H:%M:%S")))
    con.executemany("INSERT INTO orders VALUES (?,?,?,?,?)", orders)
    con.executemany("INSERT INTO order_items VALUES (?,?,?,?,?)", items)
    con.executemany("INSERT INTO shipments VALUES (?,?,?,?)", ships)
    con.commit()
    con.close()


if __name__ == "__main__":
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).with_name("shop.db")
    build(out)
    print(f"wrote {out}")
