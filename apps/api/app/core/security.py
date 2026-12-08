import hashlib
import secrets
from datetime import UTC, datetime, timedelta
from typing import Any

import bcrypt
import jwt

from app.core.config import get_settings

SESSION_COOKIE = "lad_session"
TOKEN_TTL = timedelta(hours=12)
_ALGORITHM = "HS256"
API_KEY_PREFIX = "lad_"


def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode(), bcrypt.gensalt(rounds=12)).decode()


# Compared against when an email is unknown so login timing doesn't reveal which accounts exist.
_DUMMY_HASH = hash_password("timing-equaliser-not-a-real-password")


def verify_password(password: str, password_hash: str | None) -> bool:
    candidate = password_hash or _DUMMY_HASH
    ok = bcrypt.checkpw(password.encode(), candidate.encode())
    return ok and password_hash is not None


def create_token(user_id: str, role: str) -> str:
    now = datetime.now(UTC)
    payload = {"sub": user_id, "role": role, "iat": now, "exp": now + TOKEN_TTL}
    return jwt.encode(payload, get_settings().jwt_secret, algorithm=_ALGORITHM)


def decode_token(token: str) -> dict[str, Any] | None:
    try:
        return jwt.decode(token, get_settings().jwt_secret, algorithms=[_ALGORITHM])
    except jwt.PyJWTError:
        return None


def generate_api_key() -> tuple[str, str, str]:
    """Returns (plaintext key, display prefix, sha256 hash). Only the hash is stored.

    Keys carry 256 bits of entropy, so a fast hash is appropriate (unlike passwords).
    """
    secret = secrets.token_urlsafe(32)
    key = f"{API_KEY_PREFIX}{secret}"
    return key, key[: len(API_KEY_PREFIX) + 6], hash_api_key(key)


def hash_api_key(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()
