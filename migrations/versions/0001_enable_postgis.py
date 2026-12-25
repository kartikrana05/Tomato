"""Enable geographic queries for rider dispatch."""
from alembic import op

revision = "0001_enable_postgis"
down_revision = None


def upgrade():
    op.execute("CREATE EXTENSION IF NOT EXISTS postgis")


def downgrade():
    # A shared extension can own types used by other tables in this database.
    # Keep it installed when rolling back Tomato's migration history.
    pass
