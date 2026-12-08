from fastapi import APIRouter
from sqlalchemy import select

from app.core.errors import not_found
from app.core.security import generate_api_key
from app.deps import Admin, DbSession
from app.models import ApiKey, utcnow
from app.schemas import ApiKeyCreated, ApiKeyIn, ApiKeyOut

router = APIRouter(prefix="/api-keys", tags=["api keys"])


@router.get("")
def list_keys(_: Admin, db: DbSession) -> dict[str, list[ApiKeyOut]]:
    keys = db.scalars(select(ApiKey).order_by(ApiKey.created_at.desc())).all()
    return {"data": [ApiKeyOut.model_validate(k) for k in keys]}


@router.post("", status_code=201, response_model=ApiKeyCreated)
def create_key(body: ApiKeyIn, admin: Admin, db: DbSession) -> ApiKeyCreated:
    plaintext, prefix, digest = generate_api_key()
    key = ApiKey(name=body.name, prefix=prefix, key_hash=digest, created_by=admin.id)
    db.add(key)
    db.commit()
    return ApiKeyCreated(api_key=ApiKeyOut.model_validate(key), key=plaintext)


@router.delete("/{key_id}")
def revoke_key(key_id: str, _: Admin, db: DbSession) -> dict[str, ApiKeyOut]:
    key = db.get(ApiKey, key_id)
    if key is None:
        raise not_found("API key")
    if key.revoked_at is None:
        key.revoked_at = utcnow()
        db.commit()
    return {"apiKey": ApiKeyOut.model_validate(key)}
