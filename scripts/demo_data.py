"""
Loads the demo shop (evals/dataset.py: customers, products, orders and
order_items, with the planted decline) into the database the API queries,
so that `make docker-up` plus this reproduces the README's demo with a real
model.

    make demo-data      # SEED_DATABASE_URL: an owner role; default compose's

Replaces those four tables in QUERYABLE_SCHEMA (default public), including
the `products` table of example/gen_test_table_data.py. The read-only role
can read them through the default privileges of example/readonly_role.sql.
"""

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from evals import dataset  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402

DEFAULT_URL = "postgresql+psycopg2://test_user:test_pwd@localhost:5433/ai_bi_db"


def main() -> None:
    url = os.environ.get("SEED_DATABASE_URL", DEFAULT_URL)
    schema = os.environ.get("QUERYABLE_SCHEMA", "public")
    engine = create_engine(url)
    dataset.seed(engine, schema)
    engine.dispose()
    print(f"demo-data: {', '.join(dataset.TABLES)} loaded into schema {schema}")


if __name__ == "__main__":
    main()
