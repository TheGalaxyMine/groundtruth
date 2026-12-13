"""Generate the GroundTruth simulated supply chain dataset for Mesquite Supply Co.,
a fictional Texas distributor, covering calendar year 2025.

Writes two folders next to this script's parent:
  data/raw/           clean data for 2025 (8 CSV files)
  data/planted_bugs/  the same data with known problems inserted,
                      listed exactly in data/planted_bugs/manifest.json

Every company, supplier, customer and product name is fictional.
The output is the same every time because the random seed is fixed.

Run from the repository root:
    python scripts/generate_data.py
"""

import json
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

SEED = 2025
START = date(2025, 1, 1)
END = date(2025, 12, 31)
PROMISE_DAYS = 4  # customers are promised delivery within 4 days of ordering
SAFETY_DAYS = 4   # safety stock, in days of average demand
CYCLE_DAYS = 35   # each purchase order covers about this many days of demand
CARRIER_DELAY = 0.05  # chance a shipment hits a carrier exception

ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / "data" / "raw"
BUGS = ROOT / "data" / "planted_bugs"

rng = np.random.default_rng(SEED)

# ---------------------------------------------------------------------------
# Reference data
# ---------------------------------------------------------------------------

WAREHOUSES = [
    # id, name, city, state, demand scale
    ("W01", "Dallas DC", "Dallas", "TX", 1.00),
    ("W02", "Houston DC", "Houston", "TX", 0.75),
]

SUPPLIERS = [
    # id, name, location, promised lead time (days), lead time spread, chance of a long delay
    ("S01", "Bluebonnet Packaging Co.", "Texas, USA", 7, 1.0, 0.00),
    ("S02", "Prairie Safety Supply", "Illinois, USA", 10, 1.5, 0.00),
    ("S03", "Coastline Electronics", "California, USA", 14, 2.5, 0.00),
    ("S04", "Bayou Components", "Louisiana, USA", 9, 3.0, 0.18),
    ("S05", "Northfield Tools", "Ontario, Canada", 12, 2.0, 0.00),
    ("S06", "Sierra Madre Home Goods", "Nuevo Leon, Mexico", 15, 3.0, 0.03),
]
FREIGHT_BASE = {"S01": 45, "S02": 60, "S03": 120, "S04": 55, "S05": 140, "S06": 160}

PRODUCTS = [
    # name, category, supplier
    ("Corrugated Box 12x12x12", "Packaging", "S01"),
    ("Stretch Wrap Roll 18in", "Packaging", "S01"),
    ("Packing Tape 3in 6pk", "Packaging", "S01"),
    ("Bubble Mailer 10x13 25pk", "Packaging", "S01"),
    ("Pallet Label Roll", "Packaging", "S01"),
    ("Void Fill Air Pillows", "Packaging", "S01"),
    ("LED Shop Light 4ft", "Electrical", "S03"),
    ("Extension Cord 25ft", "Electrical", "S03"),
    ("Power Strip 6-Outlet", "Electrical", "S03"),
    ("Wire Connectors Assorted", "Electrical", "S04"),
    ("GFCI Outlet 15A", "Electrical", "S04"),
    ("Cable Ties 200pk", "Electrical", "S04"),
    ("Cordless Drill 20V", "Tools", "S05"),
    ("Socket Set 40pc", "Tools", "S05"),
    ("Utility Knife", "Tools", "S05"),
    ("Tape Measure 25ft", "Tools", "S05"),
    ("Claw Hammer 16oz", "Tools", "S05"),
    ("Screwdriver Set 6pc", "Tools", "S05"),
    ("Storage Bin 40qt", "Home Goods", "S06"),
    ("Shelf Liner Roll", "Home Goods", "S06"),
    ("Trash Bags 50ct", "Home Goods", "S06"),
    ("Mop and Bucket Set", "Home Goods", "S06"),
    ("Microfiber Cloths 24pk", "Home Goods", "S06"),
    ("Folding Step Stool", "Home Goods", "S06"),
    ("Nitrile Gloves 100ct", "Safety", "S02"),
    ("Safety Glasses", "Safety", "S02"),
    ("Hi-Vis Vest", "Safety", "S02"),
    ("Ear Plugs 50pr", "Safety", "S04"),
    ("First Aid Kit 100pc", "Safety", "S04"),
    ("Hard Hat", "Safety", "S04"),
]

CATEGORY = {
    # unit cost range ($), average units per order line
    "Packaging": ((2.0, 25.0), 6.0),
    "Electrical": ((3.0, 40.0), 3.0),
    "Tools": ((8.0, 90.0), 1.5),
    "Home Goods": ((4.0, 45.0), 2.0),
    "Safety": ((2.0, 35.0), 4.0),
}

# Month demand multipliers: a holiday peak in November and December
SEASON = {1: 0.85, 2: 0.90, 3: 1.00, 4: 1.00, 5: 1.05, 6: 1.10,
          7: 1.05, 8: 1.00, 9: 0.95, 10: 1.05, 11: 1.30, 12: 1.45}
WEEKDAY = [1.0, 1.0, 1.0, 1.0, 1.0, 0.5, 0.3]  # Monday ... Sunday
ORDERS_PER_DAY = 13.0  # Dallas weekday baseline; Houston is scaled by its demand scale

HOUSTON_DISRUPTION = (date(2025, 8, 25), date(2025, 9, 7))  # inbound and delivery delays
PEAK = (date(2025, 11, 15), date(2025, 12, 31))
S03_PRICE_RISE = date(2025, 7, 1)  # Coastline Electronics raises prices 8%


def days(start, end):
    d = start
    while d <= end:
        yield d
        d += timedelta(days=1)


def build_products():
    rows = []
    for i, (name, cat, sup) in enumerate(PRODUCTS, start=1):
        (lo, hi), _ = CATEGORY[cat]
        cost = round(float(rng.uniform(lo, hi)), 2)
        price = round(cost * float(rng.uniform(1.35, 1.90)), 2)
        rows.append({"product_id": f"P{i:03d}", "product_name": name, "category": cat,
                     "supplier_id": sup, "unit_cost": cost, "unit_price": price})
    df = pd.DataFrame(rows)
    df["popularity"] = rng.lognormal(0.0, 0.45, len(df))
    # Yearly trend: a few products grow or shrink through the year, which the
    # fixed reorder points do not anticipate.
    trend = np.zeros(len(df))
    movers = rng.choice(len(df), size=8, replace=False)
    trend[movers[:5]] = rng.uniform(0.35, 0.60, 5)
    trend[movers[5:]] = rng.uniform(-0.30, -0.15, 3)
    df["trend"] = trend
    return df


def build_customers():
    first = ["Redbird", "Trinity", "Lakeside", "Brazos", "Cedar", "Summit", "Pioneer",
             "Bayshore", "Ironwood", "Harbor", "Prairie", "Canyon", "Riverbend", "Lone Oak"]
    second = ["Facilities", "Builders", "Supply", "Property Group", "Retail", "Logistics",
              "Contracting", "Hardware", "Services", "Market"]
    suffix = ["LLC", "Inc.", "Co.", "Partners"]
    segments = ["Retail", "Contractor", "Facilities", "E-commerce"]
    rows, used = [], set()
    for i in range(1, 161):
        while True:
            name = f"{rng.choice(first)} {rng.choice(second)} {rng.choice(suffix)}"
            if name not in used:
                used.add(name)
                break
        wh = "W01" if i <= 92 else "W02"
        rows.append({"customer_id": f"C{i:04d}", "customer_name": name,
                     "segment": str(rng.choice(segments, p=[0.3, 0.3, 0.25, 0.15])),
                     "home_warehouse_id": wh})
    return pd.DataFrame(rows)


def processing_days(d):
    if PEAK[0] <= d <= PEAK[1]:
        return int(rng.choice([0, 1, 2, 3], p=[0.40, 0.35, 0.20, 0.05]))
    return int(rng.choice([0, 1, 2], p=[0.65, 0.28, 0.07]))


def transit_days(wh, ship):
    t = int(rng.choice([1, 2, 3], p=[0.4, 0.4, 0.2])) if wh == "W01" else \
        int(rng.choice([1, 2, 3, 4], p=[0.3, 0.35, 0.25, 0.1]))
    if PEAK[0] <= ship <= PEAK[1] and rng.random() < 0.30:
        t += 1
    if wh == "W02" and HOUSTON_DISRUPTION[0] <= ship <= HOUSTON_DISRUPTION[1]:
        t += int(rng.integers(2, 5))
    if rng.random() < CARRIER_DELAY:
        t += int(rng.integers(2, 5))
    return t


def simulate(products, customers):
    sup = {s[0]: s for s in SUPPLIERS}
    prod_ids = products["product_id"].tolist()
    cost = dict(zip(products.product_id, products.unit_cost))
    price = dict(zip(products.product_id, products.unit_price))
    pcat = dict(zip(products.product_id, products.category))
    psup = dict(zip(products.product_id, products.supplier_id))
    qty_mean = {p: CATEGORY[pcat[p]][1] for p in prod_ids}
    base_w = products["popularity"].to_numpy() / products["popularity"].sum()

    avg_season = np.mean(list(SEASON.values()))
    avg_weekday = np.mean(WEEKDAY)
    lines_per_order = 1.0 + 0.9

    policy_rows, orders, lines, pos, inv_rows = [], [], [], [], []
    order_seq, po_seq = 0, 0

    for wh, _, _, _, scale in WAREHOUSES:
        cust = customers.loc[customers.home_warehouse_id == wh, "customer_id"].tolist()
        orders_avg = ORDERS_PER_DAY * scale * avg_season * avg_weekday
        policy = {}
        for j, p in enumerate(prod_ids):
            daily = orders_avg * lines_per_order * base_w[j] * qty_mean[p]
            lead = sup[psup[p]][3]
            safety = max(2, round(daily * SAFETY_DAYS))
            rop = max(5, round(daily * lead) + safety)
            out = rop + max(10, round(daily * CYCLE_DAYS))
            policy[p] = (rop, safety, out)
            policy_rows.append({"warehouse_id": wh, "product_id": p, "reorder_point": rop,
                                "safety_stock": safety, "order_up_to": out})

        on_hand = {p: policy[p][2] for p in prod_ids}
        on_order = {p: 0 for p in prod_ids}
        arrivals = {}  # date -> list of (product, units_received, units_ordered)

        for d in days(START, END):
            received = {p: 0 for p in prod_ids}
            shipped = {p: 0 for p in prod_ids}
            for p, got, ordered in arrivals.pop(d, []):
                on_hand[p] += got
                on_order[p] -= ordered
                received[p] += got

            # Customer orders. Home goods sell harder in the holiday peak.
            w = base_w * (1 + products["trend"].to_numpy() * (d.timetuple().tm_yday / 365))
            w = w / w.sum()
            if d.month in (11, 12):
                w = np.where(products.category == "Home Goods", w * 1.4, w)
                w = w / w.sum()
            n = rng.poisson(ORDERS_PER_DAY * scale * SEASON[d.month] * WEEKDAY[d.weekday()])
            for _ in range(n):
                order_seq += 1
                oid = f"SO-{order_seq:06d}"
                orders.append({"order_id": oid, "order_date": d, "customer_id": str(rng.choice(cust)),
                               "warehouse_id": wh,
                               "channel": str(rng.choice(["Web", "Sales rep", "EDI"], p=[0.45, 0.35, 0.20])),
                               "promised_delivery_date": d + timedelta(days=PROMISE_DAYS)})
                k = min(5, 1 + rng.poisson(0.9))
                picks = rng.choice(len(prod_ids), size=k, replace=False, p=w)
                for li, j in enumerate(picks, start=1):
                    p = prod_ids[j]
                    want = 1 + int(rng.poisson(max(qty_mean[p] - 1, 0.2)))
                    got = min(want, on_hand[p])
                    on_hand[p] -= got
                    shipped[p] += got
                    ship = deliver = None
                    if got > 0:
                        ship = d + timedelta(days=processing_days(d))
                        deliver = ship + timedelta(days=transit_days(wh, ship))
                    lines.append({"order_line_id": f"{oid}-{li}", "order_id": oid, "product_id": p,
                                  "units_ordered": want, "units_shipped": got,
                                  "unit_price": price[p], "ship_date": ship, "delivery_date": deliver})

            for p in prod_ids:
                inv_rows.append({"date": d, "warehouse_id": wh, "product_id": p,
                                 "on_hand_units": on_hand[p], "units_received": received[p],
                                 "units_shipped": shipped[p]})

            # Replenishment: one open purchase order per product and warehouse.
            for p in prod_ids:
                rop, _, out = policy[p]
                if on_order[p] == 0 and on_hand[p] <= rop:
                    qty = int(np.ceil((out - on_hand[p]) / 10.0) * 10)
                    s = sup[psup[p]]
                    lead = max(2, int(round(s[3] + rng.normal(-1.2, s[4]))))
                    if rng.random() < s[5]:
                        lead += int(rng.integers(7, 17))
                    rec = d + timedelta(days=lead)
                    if wh == "W02" and HOUSTON_DISRUPTION[0] <= rec <= HOUSTON_DISRUPTION[1]:
                        rec = HOUSTON_DISRUPTION[1] + timedelta(days=1)
                    got = qty if rng.random() > 0.05 else int(qty * rng.uniform(0.80, 0.95))
                    unit_cost = cost[p] * (1 + rng.normal(0, 0.02))
                    if s[0] == "S03" and d >= S03_PRICE_RISE:
                        unit_cost *= 1.08
                    po_seq += 1
                    open_at_year_end = rec > END
                    pos.append({"po_id": f"PO-{po_seq:05d}", "supplier_id": s[0], "product_id": p,
                                "warehouse_id": wh, "order_date": d,
                                "expected_date": d + timedelta(days=s[3]),
                                "received_date": None if open_at_year_end else rec,
                                "units_ordered": qty,
                                "units_received": None if open_at_year_end else got,
                                "unit_cost": round(unit_cost, 2),
                                "freight_cost": round(FREIGHT_BASE[s[0]] + 0.12 * qty, 2)})
                    on_order[p] += qty
                    if not open_at_year_end:
                        arrivals.setdefault(rec, []).append((p, got, qty))

    return (pd.DataFrame(policy_rows), pd.DataFrame(orders), pd.DataFrame(lines),
            pd.DataFrame(pos), pd.DataFrame(inv_rows))


def plant_bugs(tables):
    """Copy every table and insert known problems. Returns the copies and a manifest."""
    t = {k: v.copy() for k, v in tables.items()}
    bugs = []
    lines = t["order_lines"]
    shipped_idx = lines.index[lines.ship_date.notna()].to_numpy()
    all_idx = lines.index.to_numpy()

    pick = rng.choice(all_idx, size=60 + 25 + 15, replace=False)
    dup, missing, orphan = pick[:60], pick[60:85], pick[85:]
    later = rng.choice(np.setdiff1d(shipped_idx, pick), size=10, replace=False)

    bugs.append({"bug": "duplicate_order_lines", "table": "order_lines.csv", "count": 60,
                 "what": "Exact duplicate rows of 60 order lines",
                 "ids": sorted(lines.loc[dup, "order_line_id"].tolist())})
    lines.loc[missing, "product_id"] = None
    bugs.append({"bug": "missing_product_id", "table": "order_lines.csv", "count": 25,
                 "what": "product_id left blank",
                 "ids": sorted(lines.loc[missing, "order_line_id"].tolist())})
    lines.loc[orphan, "product_id"] = "P999"
    bugs.append({"bug": "unknown_product_id", "table": "order_lines.csv", "count": 15,
                 "what": "product_id P999 does not exist in products.csv",
                 "ids": sorted(lines.loc[orphan, "order_line_id"].tolist())})
    for i in later:
        lines.at[i, "delivery_date"] = lines.at[i, "ship_date"] - timedelta(days=int(rng.integers(1, 4)))
    bugs.append({"bug": "delivered_before_shipped", "table": "order_lines.csv", "count": 10,
                 "what": "delivery_date is earlier than ship_date",
                 "ids": sorted(lines.loc[later, "order_line_id"].tolist())})
    t["order_lines"] = pd.concat([lines, lines.loc[dup]]).sort_values("order_line_id", kind="stable")

    inv = t["inventory_daily"]
    neg = rng.choice(inv.index[inv.on_hand_units > 0].to_numpy(), size=12, replace=False)
    inv.loc[neg, "on_hand_units"] = -rng.integers(1, 21, size=12)
    bugs.append({"bug": "negative_on_hand", "table": "inventory_daily.csv", "count": 12,
                 "what": "on_hand_units below zero",
                 "ids": [f"{inv.at[i, 'date']}|{inv.at[i, 'warehouse_id']}|{inv.at[i, 'product_id']}"
                         for i in sorted(neg)]})

    po = t["purchase_orders"]
    done = po.index[po.received_date.notna()].to_numpy()
    early = rng.choice(done, size=8, replace=False)
    for i in early:
        po.at[i, "received_date"] = po.at[i, "order_date"] - timedelta(days=int(rng.integers(1, 6)))
    bugs.append({"bug": "received_before_ordered", "table": "purchase_orders.csv", "count": 8,
                 "what": "received_date is earlier than order_date",
                 "ids": sorted(po.loc[early, "po_id"].tolist())})
    oct_s03 = po.index[(po.supplier_id == "S03") &
                       (pd.to_datetime(po.order_date).dt.month == 10)].difference(early)
    po.loc[oct_s03, "unit_cost"] = (po.loc[oct_s03, "unit_cost"] * 100).round(2)
    bugs.append({"bug": "unit_cost_in_cents", "table": "purchase_orders.csv", "count": int(len(oct_s03)),
                 "what": "Coastline Electronics (S03) October POs have unit_cost entered in cents",
                 "ids": sorted(po.loc[oct_s03, "po_id"].tolist())})
    return t, bugs


def main():
    products = build_products()
    customers = build_customers()
    policy, orders, lines, pos, inv = simulate(products, customers)
    tables = {
        "warehouses": pd.DataFrame([w[:4] for w in WAREHOUSES],
                                   columns=["warehouse_id", "warehouse_name", "city", "state"]),
        "suppliers": pd.DataFrame([s[:4] for s in SUPPLIERS],
                                  columns=["supplier_id", "supplier_name", "location",
                                           "promised_lead_time_days"]),
        "products": products.drop(columns=["popularity", "trend"]),
        "customers": customers,
        "inventory_policy": policy,
        "inventory_daily": inv,
        "orders": orders,
        "order_lines": lines,
        "purchase_orders": pos,
    }
    tables["purchase_orders"]["units_received"] = tables["purchase_orders"]["units_received"].astype("Int64")
    RAW.mkdir(parents=True, exist_ok=True)
    BUGS.mkdir(parents=True, exist_ok=True)
    for name, df in tables.items():
        df.to_csv(RAW / f"{name}.csv", index=False)
    buggy, manifest = plant_bugs(tables)
    for name, df in buggy.items():
        df.to_csv(BUGS / f"{name}.csv", index=False)
    (BUGS / "manifest.json").write_text(json.dumps({"seed": SEED, "bugs": manifest}, indent=2))
    for name, df in tables.items():
        print(f"{name:18s} {len(df):>7,d} rows")


if __name__ == "__main__":
    main()
