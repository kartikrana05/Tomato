from uuid import UUID

from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text
from sqlalchemy.engine import Connection

from app.auth import Actor, Role, issue_token
from app.db import engine

router = APIRouter(prefix="/api/eval", tags=["Evaluation"])


class Point(BaseModel):
    lat: float = Field(ge=-90, le=90)
    lng: float = Field(ge=-180, le=180)


class ActorBatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    riders: int = Field(ge=0, le=1000, strict=True)
    restaurants: int = Field(ge=0, le=1000, strict=True)
    customers: int = Field(ge=0, le=1000, strict=True)
    near: Point
    rider_capacity: int = Field(default=2, ge=1, le=1000, strict=True)


class Credential(BaseModel):
    id: UUID
    token: str


class RiderCredential(Credential):
    capacity: int


class BatchResult(BaseModel):
    riders: list[RiderCredential]
    restaurants: list[Credential]
    customers: list[Credential]


def create_group(db: Connection, role: Role, count: int, batch: ActorBatch):
    capacity = batch.rider_capacity if role == "rider" else None
    ids = db.scalars(text("""
        INSERT INTO actors (role, capacity, seed_location)
        SELECT :role, :capacity, ST_SetSRID(ST_MakePoint(:lng, :lat), 4326)::geography
        FROM generate_series(1, :count)
        RETURNING id
    """), {"role": role, "capacity": capacity, "lng": batch.near.lng,
           "lat": batch.near.lat, "count": count})
    credentials = []
    for actor_id in ids:
        token = issue_token(Actor(id=actor_id, role=role))
        if capacity is None:
            credentials.append(Credential(id=actor_id, token=token))
        else:
            credentials.append(RiderCredential(id=actor_id, token=token, capacity=capacity))
    return credentials


@router.post("/actors", response_model=BatchResult)
def create_actors(batch: ActorBatch):
    """Create test identities at the supplied coordinates and issue bearer tokens."""
    with engine.begin() as db:
        return BatchResult(
            riders=create_group(db, "rider", batch.riders, batch),
            restaurants=create_group(db, "restaurant", batch.restaurants, batch),
            customers=create_group(db, "customer", batch.customers, batch),
        )
