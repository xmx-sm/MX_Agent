"""用户独立 API Key：创建/列表/撤销与外部调用鉴权。"""

from __future__ import annotations

import hashlib
import secrets
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import ApiError
from app.models import User, UserApiKey
from app.services.account.user.common import clean_optional
from app.services.agent.structured_profiles import async_resolve_structured_profile


def _hash_key(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _public_key(row: UserApiKey) -> dict:
    return {
        "id": row.id,
        "name": row.name,
        "key_prefix": row.key_prefix,
        "profile_id": row.profile_id or "",
        "is_active": row.is_active,
        "last_used_at": row.last_used_at.isoformat() if row.last_used_at else None,
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


async def async_list_api_keys(params: dict) -> list[dict]:
    """列出当前用户的独立 API Key（不返回明文）。"""
    session: AsyncSession = params["session"]
    user: User = params["user"]
    rows = (
        await session.execute(
            select(UserApiKey)
            .where(UserApiKey.user_id == user.id)
            .order_by(UserApiKey.created_at.desc())
        )
    ).scalars().all()
    return [_public_key(row) for row in rows]


async def async_create_api_key(params: dict) -> dict:
    """创建独立 API Key；明文只在创建响应中返回一次。"""
    session: AsyncSession = params["session"]
    user: User = params["user"]
    data: dict = params.get("data") or {}
    name = clean_optional({"value": data.get("name")}) or "外部调用"
    if len(name) > 100:
        raise ApiError("Key 名称不能超过 100 个字符")
    profile_id = str(data.get("profile_id") or "").strip()
    if profile_id:
        profile = await async_resolve_structured_profile(
            {"session": session, "user_id": user.id, "profile_id": profile_id}
        )
        if profile is None:
            raise ApiError("结构化配置快照不存在")
    raw = "mxk_" + secrets.token_urlsafe(32)
    row = UserApiKey(
        user_id=user.id,
        name=name,
        key_prefix=raw[:12],
        key_hash=_hash_key(raw),
        profile_id=profile_id,
        is_active=True,
    )
    session.add(row)
    await session.commit()
    await session.refresh(row)
    result = _public_key(row)
    result["key"] = raw
    return result


async def async_revoke_api_key(params: dict) -> dict:
    """撤销/删除当前用户指定 API Key。"""
    session: AsyncSession = params["session"]
    user: User = params["user"]
    key_id = str(params.get("key_id") or "")
    row = await session.get(UserApiKey, key_id)
    if row is None or row.user_id != user.id:
        raise ApiError("API Key 不存在", code=404)
    await session.delete(row)
    await session.commit()
    return {"id": key_id, "revoked": True}


async def async_rotate_api_key(params: dict) -> dict:
    """轮换 API Key：旧 Key 立即失效，返回新明文一次。"""
    session: AsyncSession = params["session"]
    user: User = params["user"]
    key_id = str(params.get("key_id") or "")
    row = await session.get(UserApiKey, key_id)
    if row is None or row.user_id != user.id:
        raise ApiError("API Key 不存在", code=404)
    raw = "mxk_" + secrets.token_urlsafe(32)
    row.key_prefix = raw[:12]
    row.key_hash = _hash_key(raw)
    row.is_active = True
    await session.commit()
    result = _public_key(row)
    result["key"] = raw
    return result


async def async_resolve_api_key(params: dict) -> tuple[UserApiKey, User] | None:
    """按明文 Key 查有效 Key 与所属用户（用于外部调用鉴权）。"""
    session: AsyncSession = params["session"]
    raw = str(params.get("api_key") or "").strip()
    if not raw:
        return None
    row = (
        await session.execute(
            select(UserApiKey).where(
                UserApiKey.key_hash == _hash_key(raw),
                UserApiKey.is_active.is_(True),
            )
        )
    ).scalar_one_or_none()
    if row is None:
        return None
    user = await session.get(User, row.user_id)
    if user is None or not user.is_active:
        return None
    row.last_used_at = datetime.now(timezone.utc)
    await session.commit()
    return row, user


__all__ = [
    "async_list_api_keys",
    "async_create_api_key",
    "async_revoke_api_key",
    "async_rotate_api_key",
    "async_resolve_api_key",
]
