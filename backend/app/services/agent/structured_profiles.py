"""结构化输出配置快照（多配置：字段 + 模型参数组合）。"""

from __future__ import annotations

import json
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import ApiError
from app.models import StructuredOutputProfile, User, UserSubagent
from app.services.agent.structured_output import normalize_fields
from app.utils.mask import SENTINEL, mask_secret

_MODEL_FIELDS = (
    "provider", "base_url", "api_key", "model", "temperature", "max_tokens",
    "context_window", "think", "thinking_budget", "reasoning_effort", "system_prompt",
)


def _load_fields(raw: Any) -> list[dict]:
    try:
        value = json.loads(raw or "[]")
    except (TypeError, ValueError):
        return []
    return value if isinstance(value, list) else []


def _public(row: StructuredOutputProfile) -> dict:
    return {
        "id": row.id,
        "name": row.name,
        "description": row.description,
        "fields": _load_fields(row.fields),
        "provider": row.provider,
        "base_url": row.base_url,
        "api_key": mask_secret(row.api_key) if row.api_key else "",
        "model": row.model,
        "temperature": row.temperature,
        "max_tokens": row.max_tokens,
        "context_window": row.context_window,
        "think": row.think,
        "thinking_budget": row.thinking_budget,
        "reasoning_effort": row.reasoning_effort,
        "system_prompt": row.system_prompt,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }


async def _get_row(
    session: AsyncSession, user_id: str, profile_id: str | None
) -> StructuredOutputProfile | None:
    if not profile_id:
        return None
    row = await session.get(StructuredOutputProfile, profile_id)
    if row is None or row.user_id != user_id:
        return None
    return row


async def async_list_structured_profiles(params: dict) -> list[dict]:
    """列出当前用户的结构化输出配置快照（API Key 脱敏）。"""
    session: AsyncSession = params["session"]
    user: User = params["user"]
    rows = (
        await session.execute(
            select(StructuredOutputProfile)
            .where(StructuredOutputProfile.user_id == user.id)
            .order_by(StructuredOutputProfile.created_at)
        )
    ).scalars().all()
    return [_public(row) for row in rows]


async def async_save_structured_profile(params: dict) -> dict:
    """新增/更新结构化输出配置快照。

    参数：session / user / data（id 可选；name / description / fields / 模型字段）。
    """
    session: AsyncSession = params["session"]
    user: User = params["user"]
    data: dict = params.get("data") or {}
    name = str(data.get("name") or "").strip()
    if not name:
        raise ApiError("快照名称不能为空")
    if len(name) > 100:
        raise ApiError("快照名称不能超过 100 个字符")
    row = await _get_row(session, user.id, data.get("id"))
    if data.get("id") and row is None:
        raise ApiError("结构化配置快照不存在", code=404)
    dup = (
        await session.execute(
            select(StructuredOutputProfile).where(
                StructuredOutputProfile.user_id == user.id,
                StructuredOutputProfile.name == name,
            )
        )
    ).scalar_one_or_none()
    if dup is not None and (row is None or dup.id != row.id):
        raise ApiError(f"快照「{name}」已存在")
    if row is None:
        row = StructuredOutputProfile(user_id=user.id, name=name)
        session.add(row)
        await session.flush()

    fields = normalize_fields(data.get("fields"))
    model = str(data.get("model") or "").strip()
    base_url = str(data.get("base_url") or "").strip()
    if bool(model) != bool(base_url):
        raise ApiError("配置快照的模型与 API 地址需同时填写（或同时留空以继承当前模型）")
    row.name = name
    row.description = str(data.get("description") or "")[:500]
    row.fields = json.dumps(fields, ensure_ascii=False)
    row.provider = str(data.get("provider") or "openai-compatible")[:60]
    row.base_url = base_url[:500]
    row.model = model[:120]
    for key, default in (
        ("temperature", 0.7),
        ("max_tokens", 4096),
        ("context_window", 131072),
        ("thinking_budget", 0),
    ):
        if key in data and data.get(key) is not None:
            try:
                setattr(row, key, int(data.get(key)) if key != "temperature" else float(data.get(key)))
            except (TypeError, ValueError):
                raise ApiError(f"{key} 必须是数字")
        elif getattr(row, key) is None:
            setattr(row, key, default)
    if "think" in data:
        row.think = bool(data.get("think"))
    if "reasoning_effort" in data:
        row.reasoning_effort = str(data.get("reasoning_effort") or "medium")[:20]
    if "system_prompt" in data:
        row.system_prompt = str(data.get("system_prompt") or "")
    if "api_key" in data:
        api_key = str(data.get("api_key") or "")
        if api_key != SENTINEL:
            row.api_key = api_key
    await session.commit()
    await session.refresh(row)
    return _public(row)


async def async_delete_structured_profile(params: dict) -> dict:
    """删除结构化输出配置快照。"""
    session: AsyncSession = params["session"]
    user: User = params["user"]
    profile_id = str(params.get("profile_id") or "")
    row = await _get_row(session, user.id, profile_id)
    if row is None:
        raise ApiError("结构化配置快照不存在", code=404)
    # 清理子智能体/API Key 对该快照的引用
    sub_rows = (
        await session.execute(
            select(UserSubagent).where(
                UserSubagent.user_id == user.id,
                UserSubagent.model_profile_id == profile_id,
            )
        )
    ).scalars().all()
    for sub in sub_rows:
        sub.model_profile_id = ""
    await session.delete(row)
    await session.commit()
    return {"id": profile_id, "deleted": True}


async def _resolve_payload(row: StructuredOutputProfile) -> dict:
    return {
        "id": row.id,
        "name": row.name,
        "fields": _load_fields(row.fields),
        "provider": row.provider,
        "base_url": row.base_url,
        "api_key": row.api_key,
        "model": row.model,
        "temperature": row.temperature,
        "max_tokens": row.max_tokens,
        "context_window": row.context_window,
        "think": row.think,
        "thinking_budget": row.thinking_budget,
        "reasoning_effort": row.reasoning_effort,
        "system_prompt": row.system_prompt,
    }


async def async_resolve_structured_profile(params: dict) -> dict | None:
    """读取快照完整配置（含明文 api_key，仅供服务端运行期使用）。

    参数：session / user_id / profile_id
    """
    session: AsyncSession = params["session"]
    row = await _get_row(
        session, str(params.get("user_id") or ""), params.get("profile_id")
    )
    return await _resolve_payload(row) if row is not None else None


async def async_find_structured_profile(params: dict) -> dict | None:
    """按名称读取快照完整配置（外部调用用）。

    参数：session / user_id / name
    """
    session: AsyncSession = params["session"]
    user_id = str(params.get("user_id") or "")
    name = str(params.get("name") or "").strip()
    if not user_id or not name:
        return None
    row = (
        await session.execute(
            select(StructuredOutputProfile).where(
                StructuredOutputProfile.user_id == user_id,
                StructuredOutputProfile.name == name,
            )
        )
    ).scalar_one_or_none()
    return await _resolve_payload(row) if row is not None else None


__all__ = [
    "async_list_structured_profiles",
    "async_save_structured_profile",
    "async_delete_structured_profile",
    "async_resolve_structured_profile",
    "async_find_structured_profile",
]
