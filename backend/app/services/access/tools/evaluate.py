"""AI 工具权限计算。"""

import json
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.tools import TOOL_GROUPS
from app.models import User, UserToolMode, UserToolPermission


def approval_sources_of(row: UserToolPermission | None) -> dict[str, bool]:
    """解析审批来源；兼容旧数据（仅 require_approval=true 视为超管要求）。"""
    if row is None:
        return {}
    try:
        raw = json.loads(row.approval_sources or "{}")
    except (TypeError, ValueError):
        raw = {}
    sources = {
        str(key): bool(value)
        for key, value in raw.items()
        if value
    } if isinstance(raw, dict) else {}
    if not sources and row.require_approval:
        sources = {"superadmin": True}
    return sources


async def async_get_mode(params: dict) -> str:
    """读取用户工具权限模式

    参数：session / user_id
    """
    session: AsyncSession = params["session"]
    row = await session.get(UserToolMode, params["user_id"])
    return (row.mode if row else "all") or "all"


async def async_tool_view(params: dict) -> dict[str, Any]:
    """构建用户工具权限视图

    参数：session / user，返回完整工具目录与该用户生效状态。
    """
    session: AsyncSession = params["session"]
    user: User = params["user"]
    mode = await async_get_mode({"session": session, "user_id": user.id})
    rows = (
        await session.execute(
            select(UserToolPermission).where(UserToolPermission.user_id == user.id)
        )
    ).scalars().all()

    grant_keys = {(r.tool_group, r.tool_name) for r in rows if r.enabled}
    disabled_group = {r.tool_group for r in rows if not r.enabled and not r.tool_name}
    disabled_tool = {(r.tool_group, r.tool_name) for r in rows if not r.enabled and r.tool_name}
    approval_rows = {
        (r.tool_group, r.tool_name): r
        for r in rows
        if r.require_approval
    }

    groups = []
    enabled_count = 0
    total_count = 0
    for group in TOOL_GROUPS:
        group_granted = mode == "all" or (group["name"], "") in grant_keys
        tools = []
        for tool in group["tools"]:
            total_count += 1
            granted = group_granted or (group["name"], tool["name"]) in grant_keys
            approval = (
                approval_rows.get((group["name"], tool["name"]))
                or approval_rows.get((group["name"], ""))
            )
            approval_status = approval.approval_status if approval else "approved"
            approval_sources = approval_sources_of(approval)
            require_approval = bool(approval) and (
                bool(approval.require_approval) or bool(approval_sources)
            )
            available = (
                granted
                and group["name"] not in disabled_group
                and (group["name"], tool["name"]) not in disabled_tool
            )
            # “可使用”与“需审批”独立：需审批工具仍进入 Toolkit，调用时逐次确认/审批
            enabled = available
            if enabled:
                enabled_count += 1
            tools.append(
                {
                    "name": tool["name"],
                    "label": tool["label"],
                    "description": tool["description"],
                    "granted": granted,
                    "available": available,
                    "enabled": enabled,
                    "require_approval": require_approval,
                    "approval_status": approval_status,
                    "approval_sources": approval_sources,
                    "approval_locked": bool(
                        approval_sources.get("superadmin")
                        or approval_sources.get("leader")
                    ),
                }
            )
        groups.append(
            {
                "name": group["name"],
                "label": group["label"],
                "description": group["description"],
                "granted": group_granted,
                "enabled": group["name"] not in disabled_group
                and any(t["enabled"] for t in tools),
                "tools": tools,
            }
        )
    return {
        "user_id": user.id,
        "mode": mode,
        "enabled_count": enabled_count,
        "total_count": total_count,
        "groups": groups,
    }
