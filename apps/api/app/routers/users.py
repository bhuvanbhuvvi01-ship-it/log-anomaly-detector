from fastapi import APIRouter
from sqlalchemy import func, select

from app.core.errors import bad_request, not_found
from app.deps import Admin, DbSession
from app.models import Role, User
from app.schemas import RoleIn, UserOut

router = APIRouter(prefix="/users", tags=["users"])


@router.get("")
def list_users(_: Admin, db: DbSession) -> dict[str, list[UserOut]]:
    users = db.scalars(select(User).order_by(User.created_at)).all()
    return {"data": [UserOut.model_validate(u) for u in users]}


@router.patch("/{user_id}/role")
def change_role(user_id: str, body: RoleIn, _: Admin, db: DbSession) -> dict[str, UserOut]:
    user = db.get(User, user_id)
    if user is None:
        raise not_found("User")
    if user.role == Role.ADMIN and body.role != Role.ADMIN:
        admins = db.scalar(select(func.count()).select_from(User).where(User.role == Role.ADMIN, User.id != user_id)) or 0
        if admins == 0:
            raise bad_request("Cannot demote the last remaining admin")
    user.role = body.role
    db.commit()
    return {"user": UserOut.model_validate(user)}
