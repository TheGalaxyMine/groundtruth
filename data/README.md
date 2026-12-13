# GroundTruth dataset

Simulated 2025 operations for **Mesquite Supply Co.**, a fictional Texas distributor of packaging, electrical, tools, home goods and safety products. Every company, supplier, customer and product name in these files is made up.

The data covers January 1 to December 31, 2025, two warehouses (Dallas and Houston), 30 products, 6 suppliers and 160 business customers. It holds everything needed for the six supply chain KPIs: inventory turnover, order fill rate, supplier lead time, on-time delivery, cost per unit and stockout rate.

## Folders

| Folder | What it is |
|---|---|
| `data/raw/` | Clean data. GroundTruth's answer key is computed from these files. |
| `data/planted_bugs/` | The same data with 137 known problems added on purpose. `manifest.json` lists every one by ID. The data checks should find all of them. |

## Rebuilding the files

```bash
pip install numpy pandas
python scripts/generate_data.py
```

The random seed is fixed (2025), so the script writes the same files every time.

## Tables

| File | Rows | One row is |
|---|---:|---|
| `warehouses.csv` | 2 | a warehouse |
| `suppliers.csv` | 6 | a supplier |
| `products.csv` | 30 | a product |
| `customers.csv` | 160 | a business customer |
| `inventory_policy.csv` | 60 | the reorder settings for one product at one warehouse |
| `inventory_daily.csv` | 21,900 | one product at one warehouse at the end of one day |
| `orders.csv` | 7,138 | a customer order |
| `order_lines.csv` | 13,551 | one product on one order |
| `purchase_orders.csv` | 526 | a purchase order to a supplier for one product |

### Columns

**warehouses**: `warehouse_id` (W01, W02), `warehouse_name`, `city`, `state`

**suppliers**: `supplier_id` (S01 to S06), `supplier_name`, `location`, `promised_lead_time_days` (days the supplier promises between order and delivery)

**products**: `product_id` (P001 to P030), `product_name`, `category`, `supplier_id`, `unit_cost` (standard cost in dollars), `unit_price` (selling price in dollars)

**customers**: `customer_id`, `customer_name`, `segment` (Retail, Contractor, Facilities, E-commerce), `home_warehouse_id` (the warehouse that ships to them)

**inventory_policy**: `warehouse_id`, `product_id`, `reorder_point` (order more when stock falls to this level), `safety_stock`, `order_up_to` (target stock level after a purchase order arrives)

**inventory_daily**: `date`, `warehouse_id`, `product_id`, `on_hand_units` (stock at the end of the day), `units_received` (from suppliers that day), `units_shipped` (to customers that day). Each day's stock equals the previous day's stock plus units received minus units shipped.

**orders**: `order_id`, `order_date`, `customer_id`, `warehouse_id`, `channel` (Web, Sales rep, EDI), `promised_delivery_date` (order date plus 4 days)

**order_lines**: `order_line_id`, `order_id`, `product_id`, `units_ordered`, `units_shipped`, `unit_price`, `ship_date`, `delivery_date`. If stock ran short, `units_shipped` is less than `units_ordered` and the rest is a lost sale (no backorders). A line with 0 units shipped has no ship or delivery date.

**purchase_orders**: `po_id`, `supplier_id`, `product_id`, `warehouse_id`, `order_date`, `expected_date` (order date plus the supplier's promised lead time), `received_date`, `units_ordered`, `units_received`, `unit_cost` (what this PO actually paid per unit), `freight_cost` (dollars for the whole PO). About 5% of POs arrive short. The 24 POs still open on December 31 have no received date or units received.

### How the tables connect

| From | Column | To |
|---|---|---|
| order_lines | `order_id` | orders |
| orders | `customer_id` | customers |
| orders, inventory_daily, inventory_policy, purchase_orders | `warehouse_id` | warehouses |
| order_lines, inventory_daily, inventory_policy, purchase_orders | `product_id` | products |
| products, purchase_orders | `supplier_id` | suppliers |
| customers | `home_warehouse_id` | warehouses |

## The six KPIs

Values are for the full year on the clean data in `data/raw/`. The SQL runs in DuckDB with each CSV loaded as a table of the same name.

| KPI | 2025 value | Definition |
|---|---:|---|
| Stockout rate | 2.54% | Share of product-warehouse-days that ended with zero stock |
| Order fill rate | 97.75% | Units shipped ÷ units ordered |
| Supplier lead time | 10.34 days | Average days from PO order date to received date, received POs only |
| On-time delivery | 90.77% | Share of shipped order lines delivered on or before the promised date |
| Cost per unit | $24.68 | Landed cost (product cost plus freight) ÷ units received, received POs only |
| Inventory turnover | 13.52 | Cost of goods sold ÷ average daily inventory value, both at standard cost |

```sql
-- Stockout rate
SELECT AVG(CASE WHEN on_hand_units = 0 THEN 1 ELSE 0 END) FROM inventory_daily;

-- Order fill rate
SELECT SUM(units_shipped) / SUM(units_ordered) FROM order_lines;

-- Supplier lead time (days)
SELECT AVG(DATEDIFF('day', order_date, received_date))
FROM purchase_orders WHERE received_date IS NOT NULL;

-- On-time delivery
SELECT AVG(CASE WHEN l.delivery_date <= o.promised_delivery_date THEN 1 ELSE 0 END)
FROM order_lines l JOIN orders o USING (order_id)
WHERE l.delivery_date IS NOT NULL;

-- Cost per unit (landed)
SELECT (SUM(unit_cost * units_received) + SUM(freight_cost)) / SUM(units_received)
FROM purchase_orders WHERE received_date IS NOT NULL;

-- Inventory turnover
WITH cogs AS (
  SELECT SUM(l.units_shipped * p.unit_cost) AS c
  FROM order_lines l JOIN products p USING (product_id)
), avg_inv AS (
  SELECT AVG(v) AS a FROM (
    SELECT date, SUM(i.on_hand_units * p.unit_cost) AS v
    FROM inventory_daily i JOIN products p USING (product_id)
    GROUP BY date)
)
SELECT c / a FROM cogs, avg_inv;
```

### Extra metrics

| Metric | 2025 value | Definition |
|---|---:|---|
| Revenue | $1,646,171 | Units shipped × unit price |
| Gross margin | 40.67% | 1 − (cost of goods sold ÷ revenue) |
| Average order value | $232.35 | Revenue ÷ orders that shipped at least one unit |
| Supplier on-time rate | 78.88% | Share of received POs that arrived by the expected date |
| Days of supply | 26.7 days | Average total units on hand ÷ average units shipped per day |
| Line fill rate | 97.35% | Share of order lines shipped in full |

### A definition question worth knowing about

On-time delivery can be measured per line (90.77%) or per order, where an order counts as on time only if every shipped line arrived by the promised date (84.47%). Both are reasonable readings of "on-time delivery," and they give different answers. The line version above is the official one. The gap is useful test material for GroundTruth's "Unclear definition" label.

## What happens in the data

These patterns are built in, so there is something real to find:

- **Holiday peak.** Orders rise about 30% in November and 45% in December. The reorder points are set from average demand and do not plan for the peak, so stockouts climb to 9.3% in December (16% for Home Goods) and fill rate falls to 93.3%. This is the gap a demand forecast should close.
- **Houston disruption, August 25 to September 7.** Supplier deliveries to Houston are held until September 8 and customer deliveries from Houston slow down. Houston stockouts reach 12% in early September, and Houston on-time delivery drops to about 75% in August and September.
- **Unreliable supplier.** Bayou Components (S04) has the widest lead time swings and occasional long delays, with a 63% on-time rate. Bluebonnet Packaging (S01) is the most reliable at 94%.
- **Price increase.** Coastline Electronics (S03) raises prices about 8% starting July 1.
- **Shifting product mix.** Five products grow 35% to 60% over the year and three shrink, so fixed reorder points fit some products worse as the year goes on.
- **Late shipping.** Delivery slows in the peak season, so on-time delivery falls to about 86% (Dallas) and 80% (Houston) in December.

## Planted bugs

`data/planted_bugs/` has the same tables with these problems added. `manifest.json` lists the exact IDs for each one.

| Bug | Table | Count | How to find it |
|---|---|---:|---|
| Duplicate rows | order_lines | 60 | Repeated `order_line_id` |
| Missing product | order_lines | 25 | `product_id` is blank |
| Unknown product | order_lines | 15 | `product_id` is P999, which is not in products |
| Delivered before shipped | order_lines | 10 | `delivery_date` < `ship_date` |
| Negative stock | inventory_daily | 12 | `on_hand_units` < 0 (also breaks the day-to-day stock balance) |
| Received before ordered | purchase_orders | 8 | `received_date` < `order_date` |
| Cost entered in cents | purchase_orders | 7 | Coastline Electronics October POs have `unit_cost` 100 times too high |

The bugs move some KPIs and leave others alone. Cost per unit jumps from $24.68 to $41.71 because of the cents error. Supplier lead time drops from 10.34 to 10.11 days because of the impossible receive dates. Revenue rises because duplicate lines are counted twice. A grader that only checks the final number would miss why these answers are wrong, which is why GroundTruth labels a miss caused by bad input as a data error.

## Notes

- `inventory_daily` is end-of-day stock. The year starts with every product at its order-up-to level.
- Orders placed in the last days of December can have ship and delivery dates in January 2026.
- Purchase orders are placed when stock falls to the reorder point, with at most one open PO per product per warehouse.
