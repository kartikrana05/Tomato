import os
from datetime import datetime, timedelta, timezone
from typing import Annotated, Literal
from uuid import UUID

import jwt
from fastapi import Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ValidationError

Role = Literal["customer", "restaurant", "rider", "admin"]
secret = os.environ["JWT_SECRET"]
if len(secret.encode()) < 32:
    raise ValueError("JWT_SECRET must contain at least 32 bytes")

bearer = HTTPBearer(auto_error=False)
issuer = "tomato-live"


class Actor(BaseModel):
    id: UUID
    role: Role


def issue_token(actor: Actor) -> str:
    now = datetime.now(timezone.utc)
    return jwt.encode(
        {"sub": str(actor.id), "role": actor.role, "iss": issuer,
         "iat": now, "exp": now + timedelta(hours=24)},
        secret, algorithm="HS256",
    )


def current_actor(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
) -> Actor:
    unauthorized = HTTPException(401, "Valid bearer token required", headers={"WWW-Authenticate": "Bearer"})
    if credentials is None:
        raise unauthorized
    try:
        claims = jwt.decode(
            credentials.credentials, secret, algorithms=["HS256"], issuer=issuer,
            options={"require": ["sub", "role", "iss", "iat", "exp"]},
        )
        return Actor(id=claims["sub"], role=claims["role"])
    except (jwt.InvalidTokenError, ValidationError):
        raise unauthorized from None


CurrentActor = Annotated[Actor, Depends(current_actor)]
