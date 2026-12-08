from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.core.errors import AppError, forbidden
from app.core.security import API_KEY_PREFIX, SESSION_COOKIE, decode_token, hash_api_key
from app.models import ROLE_RANK, ApiKey, Role, User, utcnow

DbSession = Annotated[Session, Depends(get_db)]


def _bearer(request: Request) -> str | None:
    auth = request.headers.get("authorization", "")
    return auth[7:].strip() if auth.lower().startswith("bearer ") else None


def user_from_request(request: Request, db: Session) -> User | None:
    token = _bearer(request)
    if token and token.startswith(API_KEY_PREFIX):
        token = None
    token = token or request.cookies.get(SESSION_COOKIE)
    payload = decode_token(token) if token else None
    if not payload:
        return None
    return db.get(User, payload.get("sub"))


def current_user(request: Request, db: DbSession) -> User:
    """Authenticates via `Authorization: Bearer <jwt>` or the httpOnly session cookie."""
    user = user_from_request(request, db)
    if user is None:
        raise AppError(401, "UNAUTHORIZED", "Authentication required")
    return user


CurrentUser = Annotated[User, Depends(current_user)]


def require_role(minimum: Role) -> Callable[[User], User]:
    """Role hierarchy: ADMIN ⊇ ANALYST ⊇ VIEWER. Roles are read from the database, so changes apply immediately."""

    def dependency(user: CurrentUser) -> User:
        if ROLE_RANK[user.role] < ROLE_RANK[minimum]:
            raise forbidden()
        return user

    return dependency


Analyst = Annotated[User, Depends(require_role(Role.ANALYST))]
Admin = Annotated[User, Depends(require_role(Role.ADMIN))]


@dataclass(frozen=True)
class IngestPrincipal:
    id: str  # api key id or user id: the rate-limit identity
    kind: str  # "api_key" | "user"


def ingest_principal(request: Request, db: DbSession) -> IngestPrincipal:
    """Ingestion accepts an API key (`X-API-Key` or `Authorization: Bearer lad_…`) or an ANALYST+ session."""
    raw = request.headers.get("x-api-key") or _bearer(request)
    if raw and raw.startswith(API_KEY_PREFIX):
        key = db.scalar(select(ApiKey).where(ApiKey.key_hash == hash_api_key(raw)))
        if key is None or key.revoked_at is not None:
            raise AppError(401, "INVALID_API_KEY", "Invalid or revoked API key")
        now = utcnow()
        if key.last_used_at is None or now - key.last_used_at > timedelta(seconds=60):
            key.last_used_at = now
            db.commit()
        return IngestPrincipal(id=key.id, kind="api_key")
    user = user_from_request(request, db)
    if user is None:
        raise AppError(401, "UNAUTHORIZED", "An API key or a signed-in session is required")
    if ROLE_RANK[user.role] < ROLE_RANK[Role.ANALYST]:
        raise forbidden("Sending logs requires the ANALYST role or an API key")
    return IngestPrincipal(id=user.id, kind="user")
