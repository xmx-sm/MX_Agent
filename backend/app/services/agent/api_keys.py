"""用户独立 API Key：创建/列表/更新/撤销与外部调用鉴权、作用域与限流。"""

from __future__ import annotations

import hashlib
import json
import secrets
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import ApiError
from app.models import User, UserApiKey
from app.services.account.user.common import clean_optional
from app.services.agent.structured_profiles import async_resolve_structured_profile
from app.utils.rate_limiter import rate_limiter


def _hash_key(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _load_list(raw: str | None) -> list[str]:
    try:
        data = json.loads(raw or "[]")
        return [str(item) for item in data if str(item).strip()] if isinstance(data, list) else []
    except (TypeError, ValueError):
        return []


def _clean_list(raw) -> list[str]:
    if not isinstance(raw, list):
        raise ApiError("列表参数必须是字符串数组")
    result: list[str] = []
    for item in raw:
        text = str(item or "").strip()
        if text and text not in result:
            result.append(text[:120])
        if len(result) >= 200:
            break
    return result


def _public_key(row: UserApiKey) -> dict:
    return {
        "id": row.id,
        "name": row.name,
        "key_prefix": row.key_prefix,
        "profile_id": row.profile_id or "",
        "allow_tools": bool(getattr(row, "allow_tools", True)),
        "allowed_tools": _load_list(getattr(row, "allowed_tools", "[]")),
        "allow_structured_output": bool(
            getattr(row, "allow_structured_output", True)
        ),
        "allowed_profile_ids": _load_list(
            getattr(row, "allowed_profile_ids", "[]")
        ),
        "rate_limit_per_minute": int(getattr(row, "rate_limit_per_minute", 0) or 0),
        "is_active": row.is_active,
        "last_used_at": row.last_used_at.isoformat() if row.last_used_at else None,
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


def _validate_rate_limit(value) -> int:
    try:
        limit = int(value or 0)
    except (TypeError, ValueError):
        raise ApiError("rate_limit_per_minute 必须是整数")
    if limit < 0 or limit > 100000:
        raise ApiError("rate_limit_per_minute 范围 0-100000（0 表示不限制）")
    return limit


async def _validate_profile_id(
    session: AsyncSession, user: User, profile_id: str
) -> str:
    if not profile_id:
        return ""
    profile = await async_resolve_structured_profile(
        {"session": session, "user_id": user.id, "profile_id": profile_id}
    )
    if profile is None:
        raise ApiError("结构化配置快照不存在")
    return profile_id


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
    profile_id = await _validate_profile_id(
        session, user, str(data.get("profile_id") or "").strip()
    )
    raw = "mxk_" + secrets.token_urlsafe(32)
    row = UserApiKey(
        user_id=user.id,
        name=name,
        key_prefix=raw[:12],
        key_hash=_hash_key(raw),
        profile_id=profile_id,
        allow_tools=bool(data.get("allow_tools", True)),
        allowed_tools=json.dumps(_clean_list(data.get("allowed_tools") or []), ensure_ascii=False),
        allow_structured_output=bool(data.get("allow_structured_output", True)),
        allowed_profile_ids=json.dumps(
            _clean_list(data.get("allowed_profile_ids") or []), ensure_ascii=False
        ),
        rate_limit_per_minute=_validate_rate_limit(data.get("rate_limit_per_minute")),
        is_active=True,
    )
    session.add(row)
    await session.commit()
    await session.refresh(row)
    result = _public_key(row)
    result["key"] = raw
    return result


async def async_update_api_key(params: dict) -> dict:
    """更新 API Key 名称/绑定快照/作用域/限流策略（不改变明文）。"""
    session: AsyncSession = params["session"]
    user: User = params["user"]
    key_id = str(params.get("key_id") or "")
    data: dict = params.get("data") or {}
    row = await session.get(UserApiKey, key_id)
    if row is None or row.user_id != user.id:
        raise ApiError("API Key 不存在", code=404)
    if data.get("name") is not None:
        name = clean_optional({"value": data.get("name")}) or "外部调用"
        if len(name) > 100:
            raise ApiError("Key 名称不能超过 100 个字符")
        row.name = name
    if data.get("profile_id") is not None:
        row.profile_id = await _validate_profile_id(
            session, user, str(data.get("profile_id") or "").strip()
        )
    if data.get("allow_tools") is not None:
        row.allow_tools = bool(data.get("allow_tools"))
    if data.get("allowed_tools") is not None:
        row.allowed_tools = json.dumps(
            _clean_list(data.get("allowed_tools")), ensure_ascii=False
        )
    if data.get("allow_structured_output") is not None:
        row.allow_structured_output = bool(data.get("allow_structured_output"))
    if data.get("allowed_profile_ids") is not None:
        row.allowed_profile_ids = json.dumps(
            _clean_list(data.get("allowed_profile_ids")), ensure_ascii=False
        )
    if data.get("rate_limit_per_minute") is not None:
        row.rate_limit_per_minute = _validate_rate_limit(
            data.get("rate_limit_per_minute")
        )
    await session.commit()
    await session.refresh(row)
    return _public_key(row)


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


async def async_check_api_key_rate_limit(params: dict) -> None:
    """按 Key 独立限流（rate_limit_per_minute=0 表示不限制）。

    参数：key_row
    """
    key_row: UserApiKey = params["key_row"]
    limit = int(getattr(key_row, "rate_limit_per_minute", 0) or 0)
    if limit <= 0:
        return
    result = await rate_limiter.check(f"rl:apikey:{key_row.id}", limit, 60)
    if not result["allowed"]:
        raise ApiError(
            "API Key 调用过于频繁，请稍后重试", code=429, status_code=429
        )


__all__ = [
    "async_list_api_keys",
    "async_create_api_key",
    "async_update_api_key",
    "async_revoke_api_key",
    "async_rotate_api_key",
    "async_resolve_api_key",
    "async_check_api_key_rate_limit",
]
