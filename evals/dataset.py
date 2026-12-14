"""
The evaluation database: a small, deterministic shop (customers, products,
orders, order lines), with table and column comments so the semantic
context (audit FEAT-3) has something to show the model.

Seeded through its own (writable) engine; the app's engine is read-only.

The orders cover January to December 2025 and tell a known story, so the
agent's analyses have answers to check against (agent backlog BASE-3):

- Uganda's revenue falls every month from July to December: the largest
  decline over the second half. Tanzania falls less; Kenya grows.
- Home is the fastest-growing category from July to December.
- Tanzania has no completed order in April 2025 (a gap in the series).
- Cancelled and pending decoys would reverse those findings if a query
  forgot that only completed orders count.

evals/facts.toml holds reference queries for these answers;
tests/test_evals.py checks that the data still tells the story.
"""

from collections.abc import Iterable
from datetime import date
from decimal import Decimal

from sqlalchemy import (
    Column,
    Date,
    Engine,
    ForeignKey,
    Integer,
    MetaData,
    Numeric,
    String,
    Table,
    text,
)

TABLES = ("customers", "products", "orders", "order_items")

CUSTOMERS = [
    (1, "Acme Corp", "Kenya", "Enterprise"),
    (2, "Bolt Ltd", "Kenya", "SMB"),
    (3, "Cora Shop", "Uganda", "SMB"),
    (4, "Dana Mwangi", "Kenya", "Consumer"),
    (5, "Eko Retail", "Tanzania", "Enterprise"),
    (6, "Faith Otieno", "Uganda", "Consumer"),
    (7, "Gemma Labs", "Tanzania", "SMB"),
    (8, "Hassan Ali", "Kenya", "Consumer"),  # never ordered
]

PRODUCTS = [
    (1, "Laptop", "Electronics", Decimal("1200.00")),
    (2, "Phone", "Electronics", Decimal("800.00")),
    (3, "Headphones", "Electronics", Decimal("150.00")),
    (4, "T-shirt", "Fashion", Decimal("25.00")),
    (5, "Sneakers", "Fashion", Decimal("90.00")),
    (6, "Jacket", "Fashion", Decimal("120.00")),
    (7, "Blender", "Home", Decimal("60.00")),
    (8, "Lamp", "Home", Decimal("35.00")),
    (9, "Novel", "Books", Decimal("15.00")),
    (10, "Cookbook", "Books", Decimal("30.00")),  # never ordered
]

_HAND_WRITTEN_ORDERS = [
    (1, 1, date(2025, 1, 5), "completed"),
    (2, 2, date(2025, 1, 12), "completed"),
    (3, 3, date(2025, 1, 20), "cancelled"),
    (4, 4, date(2025, 2, 2), "completed"),
    (5, 1, date(2025, 2, 14), "completed"),
    (6, 5, date(2025, 2, 21), "completed"),
    (7, 6, date(2025, 3, 3), "pending"),
    (8, 7, date(2025, 3, 15), "completed"),
    (9, 2, date(2025, 3, 28), "completed"),
    (10, 3, date(2025, 4, 2), "completed"),
    (11, 5, date(2025, 4, 18), "cancelled"),
    (12, 4, date(2025, 5, 6), "completed"),
    (13, 1, date(2025, 5, 22), "completed"),
    (14, 6, date(2025, 6, 9), "completed"),
    (15, 7, date(2025, 6, 30), "pending"),
    (16, 5, date(2025, 7, 11), "completed"),
]

# (order_id, product_id, quantity); unit_price is the product's.
_HAND_WRITTEN_LINES = [
    (1, 1, 2),
    (1, 3, 2),
    (2, 2, 1),
    (2, 4, 5),
    (3, 1, 1),
    (4, 5, 1),
    (4, 9, 3),
    (5, 1, 3),
    (5, 2, 2),
    (6, 6, 4),
    (6, 7, 2),
    (7, 8, 1),
    (8, 3, 5),
    (8, 4, 10),
    (9, 7, 1),
    (10, 2, 1),
    (10, 8, 2),
    (11, 1, 1),
    (12, 9, 4),
    (12, 5, 2),
    (13, 6, 1),
    (14, 4, 2),
    (14, 9, 1),
    (15, 2, 1),
    (16, 1, 1),
    (16, 3, 1),
]


COUNTRY_CUSTOMERS = {
    "Kenya": (1, 2, 4),  # never customer 8: "customers without orders"
    "Uganda": (3, 6),
    "Tanzania": (5, 7),
}

# Completed orders generated per country per month, January to December
# 2025, on top of the hand-written ones above. 0 is the planted gap.
ORDERS_PER_MONTH = {
    "Kenya": (3, 3, 3, 3, 3, 3, 3, 3, 4, 4, 5, 5),
    "Uganda": (3, 3, 3, 3, 3, 3, 6, 5, 4, 3, 2, 1),
    "Tanzania": (2, 2, 2, 0, 2, 2, 3, 3, 3, 2, 2, 2),
}

# Every generated order: a phone, two T-shirts and a novel (865.00).
# Never the cookbook: "products never ordered".
BASKET = ((2, 1), (4, 2), (9, 1))
BLENDER = 7

# (month, customer_id, status, lines): orders that must not count.
DECOYS = [
    (12, 3, "cancelled", ((1, 5),)),  # would lift Uganda's December
    (11, 6, "pending", ((2, 3),)),  # would lift Uganda's November
    (7, 1, "cancelled", ((BLENDER, 20),)),  # would flatten Home's growth
    (4, 5, "pending", ((3, 1),)),  # an April order for Tanzania, not completed
    (12, 7, "cancelled", ((3, 4),)),  # would lift Tanzania's December
    (10, 2, "pending", ((6, 2),)),
]


def _generated() -> tuple[list[tuple], list[tuple]]:
    orders: list[tuple] = []
    lines: list[tuple] = []
    next_id = len(_HAND_WRITTEN_ORDERS) + 1

    def add(
        customer: int, day: date, status: str, basket: Iterable[tuple[int, int]]
    ) -> None:
        nonlocal next_id
        orders.append((next_id, customer, day, status))
        lines.extend((next_id, product, qty) for product, qty in basket)
        next_id += 1

    for month in range(1, 13):
        for country, per_month in ORDERS_PER_MONTH.items():
            customers = COUNTRY_CUSTOMERS[country]
            for k in range(per_month[month - 1]):
                basket = list(BASKET)
                if country == "Kenya" and month >= 7:
                    # Home grows: one more blender per Kenyan order each month.
                    basket.append((BLENDER, month - 6))
                add(
                    customers[k % len(customers)],
                    date(2025, month, 3 + 4 * k),
                    "completed",
                    basket,
                )
    for month, customer, status, decoy in DECOYS:
        add(customer, date(2025, month, 28), status, decoy)
    return orders, lines


_GENERATED_ORDERS, _GENERATED_LINES = _generated()
ORDERS = _HAND_WRITTEN_ORDERS + _GENERATED_ORDERS
ORDER_LINES = _HAND_WRITTEN_LINES + _GENERATED_LINES


def build_metadata(schema: str | None) -> MetaData:
    metadata = MetaData(schema=schema)
    prefix = f"{schema}." if schema else ""
    Table(
        "customers",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("name", String(100), nullable=False),
        Column("country", String(50), nullable=False),
        Column(
            "segment",
            String(20),
            nullable=False,
            comment="Customer size: Enterprise, SMB or Consumer.",
        ),
        comment="People and companies that buy from the shop.",
    )
    Table(
        "products",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("name", String(100), nullable=False),
        Column("category", String(50), nullable=False),
        Column("unit_price", Numeric(10, 2), nullable=False, comment="List price."),
        comment="Products in the catalogue.",
    )
    Table(
        "orders",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("customer_id", Integer, ForeignKey(f"{prefix}customers.id")),
        Column("order_date", Date, nullable=False),
        Column(
            "status",
            String(20),
            nullable=False,
            comment="Only completed orders count towards sales and revenue.",
        ),
        comment="One row per checkout.",
    )
    Table(
        "order_items",
        metadata,
        Column("order_id", Integer, ForeignKey(f"{prefix}orders.id"), primary_key=True),
        Column(
            "product_id",
            Integer,
            ForeignKey(f"{prefix}products.id"),
            primary_key=True,
        ),
        Column("quantity", Integer, nullable=False),
        Column(
            "unit_price",
            Numeric(10, 2),
            nullable=False,
            comment="Price paid per unit on this order.",
        ),
        comment="Order lines: which products an order contains.",
    )
    return metadata


def seed(engine: Engine, schema: str | None) -> None:
    """(Re)creates the tables and loads the data. Idempotent."""
    metadata = build_metadata(schema)
    with engine.begin() as conn:
        if schema:  # pragma: no cover - Postgres only; tests/integration runs it
            conn.execute(text(f'CREATE SCHEMA IF NOT EXISTS "{schema}"'))
        metadata.drop_all(conn)
        metadata.create_all(conn)
        tables = metadata.tables
        key = (lambda t: f"{schema}.{t}") if schema else (lambda t: t)
        prices = {p[0]: p[3] for p in PRODUCTS}
        conn.execute(
            tables[key("customers")].insert(),
            [
                dict(zip(("id", "name", "country", "segment"), c, strict=True))
                for c in CUSTOMERS
            ],
        )
        conn.execute(
            tables[key("products")].insert(),
            [
                dict(zip(("id", "name", "category", "unit_price"), p, strict=True))
                for p in PRODUCTS
            ],
        )
        conn.execute(
            tables[key("orders")].insert(),
            [
                dict(zip(("id", "customer_id", "order_date", "status"), o, strict=True))
                for o in ORDERS
            ],
        )
        conn.execute(
            tables[key("order_items")].insert(),
            [
                {
                    "order_id": order_id,
                    "product_id": product_id,
                    "quantity": quantity,
                    "unit_price": prices[product_id],
                }
                for order_id, product_id, quantity in ORDER_LINES
            ],
        )
