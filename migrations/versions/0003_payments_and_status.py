"""Record a single successful payment and enable the order lifecycle."""
from alembic import op

revision = "0003_payments_and_status"
down_revision = "0002_actors_orders"


def upgrade():
    op.execute("""
        ALTER TABLE orders
            DROP CONSTRAINT orders_status_check,
            ADD COLUMN payment_event_id text,
            ADD COLUMN paid_at timestamptz,
            ADD COLUMN rider_id uuid REFERENCES actors(id),
            ADD CONSTRAINT orders_payment_event_unique UNIQUE (payment_event_id),
            ADD CONSTRAINT orders_payment_complete CHECK (
                (paid_at IS NULL) = (payment_event_id IS NULL)
            ),
            ADD CONSTRAINT orders_status_check CHECK (status IN (
                'PLACED', 'ACCEPTED', 'READY', 'PICKED_UP', 'DELIVERED', 'CANCELLED'
            )),
            ADD CONSTRAINT orders_requires_payment CHECK (
                status IN ('PLACED', 'CANCELLED') OR paid_at IS NOT NULL
            )
    """)


def downgrade():
    # Refuse to discard payment or assignment records, or non-PLACED statuses.
    op.execute("""
        ALTER TABLE orders ADD CHECK (
            status = 'PLACED' AND paid_at IS NULL AND rider_id IS NULL
        )
    """)
    op.execute("""
        ALTER TABLE orders DROP CONSTRAINT orders_status_check,
            DROP COLUMN payment_event_id, DROP COLUMN paid_at, DROP COLUMN rider_id,
            ADD CONSTRAINT orders_status_check CHECK (status = 'PLACED')
    """)
