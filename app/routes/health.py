import logging
from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app.db import engine

router = APIRouter()
logger = logging.getLogger(__name__)


class Health(BaseModel):
    status: Literal["ok"]
    database: Literal["ready"]


@router.get("/health", tags=["Operations"], responses={503: {"description": "Database unavailable"}})
def check_health() -> Health:
    """Check that the API can query its PostgreSQL database and use PostGIS."""
    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT PostGIS_Version()")).scalar_one()
    except SQLAlchemyError:
        logger.exception("Database readiness check failed")
        raise HTTPException(status_code=503, detail="Database unavailable") from None
    return Health(status="ok", database="ready")
