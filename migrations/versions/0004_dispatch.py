"""Add indexed rider positions, durable dispatch timers and offer history."""
from alembic import op

revision = "0004_dispatch"
down_revision = "0003_payments_and_status"


def upgrade():
    op.execute("""
        CREATE TABLE rider_locations (
            rider_id uuid PRIMARY KEY REFERENCES actors(id),
            position geography(Point,4326) NOT NULL,
            seen_at timestamptz NOT NULL DEFAULT clock_timestamp()
        );
        CREATE INDEX rider_positions ON rider_locations USING gist(position);
        ALTER TABLE orders ADD COLUMN dispatch_at timestamptz,
            ADD COLUMN delivery_point geography(Point,4326),
            ADD COLUMN status_at timestamptz NOT NULL DEFAULT now();
        UPDATE orders SET dispatch_at = now() WHERE status='READY' AND rider_id IS NULL;
        CREATE INDEX dispatch_queue ON orders(dispatch_at) WHERE dispatch_at IS NOT NULL;
        CREATE INDEX rider_load ON orders(rider_id) WHERE status IN ('READY','PICKED_UP');
        CREATE TABLE offers (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            order_id uuid NOT NULL REFERENCES orders(id),
            rider_id uuid NOT NULL REFERENCES actors(id),
            expires_at timestamptz NOT NULL DEFAULT clock_timestamp() + interval '30 seconds',
            state text NOT NULL DEFAULT 'open' CHECK (state IN ('open','accepted','closed'))
        );
        CREATE UNIQUE INDEX one_open_offer ON offers(order_id) WHERE state='open';
        CREATE UNIQUE INDEX one_accepted_offer ON offers(order_id) WHERE state='accepted';
        CREATE INDEX rider_offers ON offers(rider_id, expires_at) WHERE state='open';
        CREATE INDEX offer_history ON offers(order_id,rider_id,expires_at);
    """)


def downgrade():
    op.execute("""
        DROP TABLE offers, rider_locations;
        DROP INDEX rider_load;
        ALTER TABLE orders DROP COLUMN dispatch_at, DROP COLUMN delivery_point, DROP COLUMN status_at;
    """)
