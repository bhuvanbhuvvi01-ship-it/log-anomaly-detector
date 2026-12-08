from fastapi import APIRouter, Depends, Response
from sqlalchemy import func, select

from app.core.config import get_settings
from app.core.errors import AppError, conflict
from app.core.ratelimit import rate_limit
from app.core.security import SESSION_COOKIE, TOKEN_TTL, create_token, hash_password, verify_password
from app.deps import CurrentUser, DbSession
from app.models import Role, User
from app.schemas import LoginIn, RegisterIn, SessionOut, UserOut

router = APIRouter(prefix="/auth", tags=["auth"])
# Brute-force protection on credential endpoints (per client IP).
auth_limit = Depends(rate_limit("auth", lambda: get_settings().auth_rate_limit_per_minute))


def _session(response: Response, user: User) -> SessionOut:
    token = create_token(user.id, user.role.value)
    response.set_cookie(
        SESSION_COOKIE,
        token,
        httponly=True,
        samesite="lax",
        secure=get_settings().environment == "production",
        max_age=int(TOKEN_TTL.total_seconds()),
        path="/",
    )
    return SessionOut(token=token, user=UserOut.model_validate(user))


@router.post("/register", status_code=201, response_model=SessionOut, dependencies=[auth_limit])
def register(body: RegisterIn, response: Response, db: DbSession) -> SessionOut:
    if db.scalar(select(User).where(User.email == body.email)):
        raise conflict("An account with this email already exists")
    # The first account bootstraps the workspace as ADMIN; later sign-ups are VIEWERs.
    first = (db.scalar(select(func.count()).select_from(User)) or 0) == 0
    user = User(email=body.email, name=body.name, password_hash=hash_password(body.password), role=Role.ADMIN if first else Role.VIEWER)
    db.add(user)
    db.commit()
    return _session(response, user)


@router.post("/login", response_model=SessionOut, dependencies=[auth_limit])
def login(body: LoginIn, response: Response, db: DbSession) -> SessionOut:
    user = db.scalar(select(User).where(User.email == body.email.lower()))
    if not verify_password(body.password, user.password_hash if user else None) or user is None:
        raise AppError(401, "UNAUTHORIZED", "Invalid email or password")
    return _session(response, user)


@router.post("/logout")
def logout(response: Response) -> dict[str, bool]:
    response.delete_cookie(SESSION_COOKIE, path="/")
    return {"ok": True}


@router.get("/me")
def me(user: CurrentUser) -> dict[str, UserOut]:
    return {"user": UserOut.model_validate(user)}
