"""Create actors and customer-scoped idempotent orders."""
from alembic import op

revision = "0002_actors_orders"
down_revision = "0001_enable_postgis"


def upgrade():
    op.execute("""
        CREATE TABLE actors (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            role text NOT NULL CHECK (role IN ('customer','restaurant','rider','admin')),
            capacity integer,
            seed_location geography(Point,4326),
            CHECK ((role = 'rider') = (capacity IS NOT NULL)),
            CHECK (capacity > 0)
        )
    """)
    op.execute("""
        CREATE TABLE orders (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            customer_id uuid NOT NULL REFERENCES actors(id),
            restaurant_id uuid NOT NULL REFERENCES actors(id),
            total integer NOT NULL CHECK (total > 0),
            status text NOT NULL DEFAULT 'PLACED' CHECK (status = 'PLACED'),
            idempotency_key text NOT NULL,
            created_at timestamptz NOT NULL DEFAULT now(),
            UNIQUE (customer_id, idempotency_key)
        )
    """)


def downgrade():
    op.drop_table("orders")
    op.drop_table("actors")
