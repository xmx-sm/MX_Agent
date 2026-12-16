"""新用户 AI 工具默认策略。"""

import json
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import ApiError
from app.core.tools import TOOL_GROUPS, is_valid
from app.models import ToolPolicy, User, UserToolMode, UserToolPermission


async def _async_get_row(session: AsyncSession) -> ToolPolicy | None:
    """内部辅助函数：_async_get_row。
    参数：session。
    """
    return await session.get(ToolPolicy, 1)


async def async_get_policy(params: dict) -> dict[str, Any]:
    """读取新用户默认工具策略

    参数：session
    """
    session: AsyncSession = params["session"]
    row = await _async_get_row(session)
    if row is None:
        return {"new_user_mode": "all", "default_grants": [], "default_approvals": []}
    try:
        grants = json.loads(row.default_grants or "[]")
    except (ValueError, TypeError):
        grants = []
    try:
        approvals = json.loads(row.default_approvals or "[]")
    except (ValueError, TypeError):
        approvals = []
    return {
        "new_user_mode": row.new_user_mode,
        "default_grants": grants,
        "default_approvals": approvals,
    }


async def async_defaults_view(params: dict) -> dict[str, Any]:
    """查看默认工具策略与工具目录

    参数：session，返回策略 + 带 granted / require_approval 标记的工具目录。
    """
    session: AsyncSession = params["session"]
    policy = await async_get_policy({"session": session})
    granted = {(item.get("group"), item.get("tool") or "") for item in policy["default_grants"]}
    approvals = {
        (item.get("group"), item.get("tool") or "")
        for item in policy["default_approvals"]
    }
    groups = []
    for group in TOOL_GROUPS:
        group_granted = (group["name"], "") in granted
        group_approval = (group["name"], "") in approvals
        tools = [
            {
                **tool,
                "granted": group_granted or (group["name"], tool["name"]) in granted,
                "require_approval": group_approval or (group["name"], tool["name"]) in approvals,
            }
            for tool in group["tools"]
        ]
        groups.append({**group, "granted": group_granted, "tools": tools})
    return {"new_user_mode": policy["new_user_mode"], "groups": groups}


async def async_set_policy(params: dict) -> dict[str, Any]:
    """保存新用户默认工具策略

    参数：session / data
    """
    session: AsyncSession = params["session"]
    data: dict = params["data"]
    mode = data.get("new_user_mode") or "all"
    if mode not in ("all", "custom"):
        raise ApiError("new_user_mode 只允许 all/custom")

    def _items(raw: Any) -> list[dict[str, str]]:
        cleaned: list[dict[str, str]] = []
        seen: set[tuple[str, str]] = set()
        for item in raw or []:
            group = str((item or {}).get("group") or "")
            tool = str((item or {}).get("tool") or "")
            if not is_valid(group, tool) or (group, tool) in seen:
                continue
            seen.add((group, tool))
            cleaned.append({"group": group, "tool": tool})
        return cleaned

    items = _items(data.get("items")) if mode == "custom" else []
    approvals = _items(data.get("approvals"))
    row = await _async_get_row(session)
    if row is None:
        row = ToolPolicy(
            id=1, new_user_mode=mode, default_grants="[]", default_approvals="[]"
        )
        session.add(row)
    row.new_user_mode = mode
    row.default_grants = json.dumps(items, ensure_ascii=False)
    row.default_approvals = json.dumps(approvals, ensure_ascii=False)
    await session.commit()
    return await async_get_policy({"session": session})


async def async_apply_new_user(params: dict) -> None:
    """按默认策略初始化新用户工具权限

    参数：session / user，按默认策略初始化新用户工具权限。
    """
    session: AsyncSession = params["session"]
    user: User = params["user"]
    policy = await async_get_policy({"session": session})

    row = await session.get(UserToolMode, user.id)
    if row is None:
        session.add(UserToolMode(user_id=user.id, mode=policy["new_user_mode"]))
    else:
        row.mode = policy["new_user_mode"]

    grants: dict[tuple[str, str], UserToolPermission] = {}
    if policy["new_user_mode"] == "custom":
        for item in policy["default_grants"]:
            perm = UserToolPermission(
                user_id=user.id,
                tool_group=item["group"],
                tool_name=item.get("tool") or "",
                enabled=True,
                granted_by=None,
            )
            session.add(perm)
            grants[(item["group"], item.get("tool") or "")] = perm
    approvals = {
        (item.get("group"), item.get("tool") or "")
        for item in policy["default_approvals"]
    }
    # 审批要求独立于“可使用”：可用的工具仍可要求审批；未授权工具也记录审批要求
    for pair in approvals:
        group, tool = pair
        key = (group, tool)
        if key in grants:
            grants[key].require_approval = True
            grants[key].approval_status = "pending"
            grants[key].approval_sources = json.dumps({"superadmin": True})
            continue
        session.add(
            UserToolPermission(
                user_id=user.id,
                tool_group=group,
                tool_name=tool,
                enabled=policy["new_user_mode"] == "all",
                require_approval=True,
                approval_status="pending",
                approval_sources=json.dumps({"superadmin": True}),
                granted_by=None,
            )
        )
    await session.commit()
