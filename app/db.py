import os

from sqlalchemy import create_engine
from sqlalchemy.engine import make_url


def database_url():
    url = make_url(os.environ["DATABASE_URL"])
    if url.get_backend_name() not in {"postgres", "postgresql"}:
        raise ValueError("DATABASE_URL must point to PostgreSQL")
    return url.set(drivername="postgresql+psycopg")


engine = create_engine(
    database_url(),
    pool_size=5,
    max_overflow=0,
    pool_timeout=3,
    connect_args={"connect_timeout": 3},
)
