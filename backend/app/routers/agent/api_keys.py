"""独立 API Key 管理与外部调用入口。"""

from fastapi import APIRouter, Depends, Security
from fastapi.security import APIKeyHeader
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.deps import ApiError, CurrentUser, get_bypass_db, ok, require_permission
from app.models import User
from app.schemas import AgentInvokeIn, ApiKeyCreateIn, StructuredProfileIn
from app.services.agent import api_keys as api_key_service
from app.services.agent import invoke as invoke_service
from app.services.agent import structured_profiles as profile_service

router = APIRouter()
invoke_router = APIRouter(prefix="/agent", tags=["Agent 外部调用"])
invoke_key_header = APIKeyHeader(name="X-Api-Key", auto_error=False)


@router.get("/structured-profiles")
async def list_structured_profiles(
    user: User = Depends(require_permission("ai.use")),
    db: AsyncSession = Depends(get_db),
):
    return ok(
        await profile_service.async_list_structured_profiles({"session": db, "user": user})
    )


@router.post("/structured-profiles")
async def save_structured_profile(
    body: StructuredProfileIn,
    user: User = Depends(require_permission("ai.use")),
    db: AsyncSession = Depends(get_db),
):
    return ok(
        await profile_service.async_save_structured_profile(
            {"session": db, "user": user, "data": body.model_dump()}
        )
    )


@router.delete("/structured-profiles/{profile_id}")
async def delete_structured_profile(
    profile_id: str,
    user: User = Depends(require_permission("ai.use")),
    db: AsyncSession = Depends(get_db),
):
    return ok(
        await profile_service.async_delete_structured_profile(
            {"session": db, "user": user, "profile_id": profile_id}
        ),
        "结构化配置快照已删除",
    )


@router.get("/api-keys")
async def list_api_keys(
    user: User = Depends(require_permission("ai.use")),
    db: AsyncSession = Depends(get_db),
):
    return ok(await api_key_service.async_list_api_keys({"session": db, "user": user}))


@router.post("/api-keys")
async def create_api_key(
    body: ApiKeyCreateIn,
    user: User = Depends(require_permission("ai.use")),
    db: AsyncSession = Depends(get_db),
):
    return ok(
        await api_key_service.async_create_api_key(
            {"session": db, "user": user, "data": body.model_dump()}
        ),
        "API Key 已创建，请妥善保存明文（仅显示一次）",
    )


@router.post("/api-keys/{key_id}/rotate")
async def rotate_api_key(
    key_id: str,
    user: User = Depends(require_permission("ai.use")),
    db: AsyncSession = Depends(get_db),
):
    return ok(
        await api_key_service.async_rotate_api_key(
            {"session": db, "user": user, "key_id": key_id}
        ),
        "API Key 已轮换，旧 Key 立即失效",
    )


@router.delete("/api-keys/{key_id}")
async def revoke_api_key(
    key_id: str,
    user: User = Depends(require_permission("ai.use")),
    db: AsyncSession = Depends(get_db),
):
    return ok(
        await api_key_service.async_revoke_api_key(
            {"session": db, "user": user, "key_id": key_id}
        ),
        "API Key 已撤销",
    )


@invoke_router.post("/invoke")
async def invoke_agent(
    body: AgentInvokeIn,
    db: AsyncSession = Depends(get_bypass_db),
    api_key: str | None = Security(invoke_key_header),
):
    """外部系统调用入口：Header 传 X-Api-Key，按 Key 所属用户的模型与结构化配置执行。"""
    if not api_key:
        raise ApiError("缺少 X-Api-Key", code=401)
    return ok(
        await invoke_service.async_invoke_agent(
            {"session": db, "api_key": api_key, "data": body.model_dump()}
        )
    )
