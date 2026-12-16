"""通用响应、异常与鉴权依赖。"""

from typing import Annotated, Any

from fastapi import Depends, Request
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import AsyncSessionLocal, get_db
from app.models import User
from app.core.security import decode_token
from app.core.tenancy import set_context, reset_context

bearer_scheme = HTTPBearer(auto_error=False)


async def get_bypass_db():
    """跨租户会话：登录/注册/刷新/后台任务用（RLS bypass）。"""
    tokens = set_context(None, True)
    try:
        async with AsyncSessionLocal() as session:
            yield session
    finally:
        reset_context(tokens)


class ApiError(Exception):
    """业务异常：HTTP 状态码与业务 code 默认保持一致。"""

    def __init__(self, msg: str, code: int = 400, status_code: int | None = None):
        super().__init__(msg)
        self.msg = msg
        self.code = code
        self.status_code = status_code if status_code is not None else code


def ok(data: Any = None, msg: str = "success") -> dict[str, Any]:
    return {"code": 200, "data": data, "msg": msg}


async def api_error_handler(request: Request, exc: ApiError) -> JSONResponse:
    return JSONResponse(
        status_code=exc.status_code,
        content={"code": exc.code, "data": None, "msg": exc.msg},
    )


def user_public(user: User) -> dict[str, Any]:
    return {
        "id": user.id,
        "username": user.username,
        "nickname": user.nickname,
        "email": user.email,
        "phone": user.phone,
        "avatar": user.avatar,
        "role": user.role,
        "is_platform_admin": user.is_platform_admin,
        "tenant_id": user.tenant_id,
        "department_id": user.department_id,
        "leader_id": user.leader_id,
        "is_active": user.is_active,
        "created_at": user.created_at.isoformat() if user.created_at else None,
        "updated_at": user.updated_at.isoformat() if user.updated_at else None,
    }


async def get_current_user(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> User:
    if credentials is None or not credentials.credentials:
        raise ApiError("未登录或登录已过期", code=401)
    payload = decode_token(credentials.credentials)
    if not payload:
        raise ApiError("未登录或登录已过期", code=401)
    user = (await db.execute(select(User).where(User.id == payload.get("sub")))).scalar_one_or_none()
    if user is None:
        raise ApiError("账号不存在", code=401)
    if not user.is_active:
        raise ApiError("账号已被禁用", code=403)
    if int(payload.get("ver") or 0) != int(user.token_version or 0):
        raise ApiError("登录状态已失效，请重新登录", code=401)
    if bool(payload.get("plat")) != bool(user.is_platform_admin):
        raise ApiError("登录状态已失效，请重新登录", code=401)
    if (payload.get("tid") or None) != (user.tenant_id or None):
        raise ApiError("登录状态已失效，请重新登录", code=401)
    return user


CurrentUser = Annotated[User, Depends(get_current_user)]


async def require_super_admin(user: CurrentUser) -> User:
    if not user.is_platform_admin:
        raise ApiError("仅平台超级管理员可操作", code=403)
    return user


SuperAdmin = Annotated[User, Depends(require_super_admin)]


def require_permission(permission: str):
    """按「用户有效权限」校验；超级管理员始终放行。"""

    async def dependency(
        user: CurrentUser, db: Annotated[AsyncSession, Depends(get_db)]
    ) -> User:
        if user.role == "super_admin":
            return user
        from app.services.access.permissions.evaluate import async_effective_permissions

        if permission not in await async_effective_permissions({"session": db, "user": user}):
            raise ApiError("没有访问该功能的权限", code=403)
        return user

    return dependency


UsersAdmin = Annotated[User, Depends(require_super_admin)]
