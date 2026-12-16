"""Agent 逐次确认（ask）与权限决策审计接线。

- 为每次对话构建带 SQLite store / pending 的 PermissionBundle（SQLite 仅作跨 worker 信号）；
- 权限决策审计写入 PostgreSQL `permission_decision_audits`；
- 待确认状态写入 PostgreSQL `agent_tool_confirmations`，断线/重启后可查询恢复；
- 伙伴/后台来源的审批请求写入 PostgreSQL `tool_approval_requests`，在工具审批菜单处理。
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import AsyncSessionLocal
from app.core.deps import ApiError
from app.core.tools import TOOL_GROUPS
from app.models import (
    AgentConversation,
    AgentToolConfirmation,
    PermissionDecisionAudit,
    ToolApprovalRequest,
    User,
)
from app.services.access.tools.evaluate import async_tool_view
from app.services.agent.runtime.scope_bridge import ROOT  # noqa: F401 注入 scope 路径
from app.services.config.service import async_get_config

DEFAULT_CONFIRM_TOOLS = "async_db_write_tools,async_sys_tools"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _tenant_key(tenant_id: str | None) -> str:
    return str(tenant_id or "platform")


def permission_db_path(tenant_id: str | None) -> str:
    """权限规则/pending 共享 SQLite 路径（仅作为跨 worker 等待信号）。"""
    path = (
        ROOT
        / "backend"
        / "uploads"
        / "agents"
        / f"tenant_{_tenant_key(tenant_id)}"
        / "permission"
        / "permission.db"
    )
    return str(path)


def _split_tools(raw: Any) -> list[str]:
    if not raw:
        return []
    return [
        item.strip()
        for item in str(raw).replace("\n", ",").split(",")
        if item.strip()
    ]


def _loads(raw: Any, default: Any):
    if raw in (None, ""):
        return default
    if not isinstance(raw, str):
        return raw
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return default


class PGPermissionAuditStore:
    """AgentRuntime.audit_store 适配器：权限决策审计落 PostgreSQL。"""

    def __init__(self, user_id: str | None = None) -> None:
        self.user_id = user_id

    async def record_audit(self, entry: dict[str, Any]) -> None:
        user_id = entry.get("user_id") or self.user_id
        if not user_id:
            return
        async with AsyncSessionLocal() as session:
            session.add(
                PermissionDecisionAudit(
                    user_id=str(user_id),
                    conversation_id=entry.get("agent_id") or entry.get("conversation_id"),
                    reply_id=entry.get("reply_id"),
                    tool_call_id=entry.get("tool_call_id"),
                    tool_name=str(entry.get("tool_name") or ""),
                    tool_input=json.dumps(
                        entry.get("tool_input"), ensure_ascii=False, default=str
                    ),
                    decision=str(entry.get("decision") or "deny"),
                    decision_source=str(entry.get("decision_source") or ""),
                    rules=json.dumps(
                        entry.get("rules") or [], ensure_ascii=False, default=str
                    ),
                )
            )
            await session.commit()


async def async_chat_permission_config(params: dict) -> dict[str, Any]:
    """构建对话 Agent 的 PermissionBundle 配置与工具审批策略。

    参数：session / user / conversation_id
    """
    session: AsyncSession = params["session"]
    user: User = params["user"]
    conversation_id = str(params["conversation_id"])

    enabled = bool(
        await async_get_config(
            {
                "session": session,
                "key": "security.tool_confirm_enabled",
                "default": True,
            }
        )
    )
    raw_tools = await async_get_config(
        {
            "session": session,
            "key": "security.tool_confirm_tools",
            "default": DEFAULT_CONFIRM_TOOLS,
        }
    )
    try:
        ttl = int(
            await async_get_config(
                {
                    "session": session,
                    "key": "security.tool_confirm_ttl_seconds",
                    "default": 300,
                }
            )
            or 300
        )
    except (TypeError, ValueError):
        ttl = 300
    ttl = max(10, min(ttl, 3600))

    policy: dict[str, str] = {"default": "allow"}
    if enabled:
        for item in _split_tools(raw_tools):
            policy[item] = "ask"
    # 工具级“需审批”开关独立生效：即使全局逐次确认关闭，命中审批要求的工具仍 ask
    view = await async_tool_view({"session": session, "user": user})
    for group in view.get("groups", []):
        for tool in group.get("tools", []):
            if tool.get("require_approval") and tool.get("enabled", True):
                policy[str(tool["name"])] = "ask"
    # 把 ask 工具写入框架 PermissionContext.ask_rules：
    # 否则 Read/Glob/Grep 等 is_read_only=True 的内置工具会走只读快速放行，
    # 永远不产生 RequireUserConfirmEvent，导致“需审批”看起来是假的。
    group_tools = {
        group["name"]: [tool["name"] for tool in group["tools"]]
        for group in TOOL_GROUPS
    }
    ask_tool_names: set[str] = set()
    for key, decision in policy.items():
        if key == "default" or decision != "ask":
            continue
        if key in group_tools:
            ask_tool_names.update(group_tools[key])
        else:
            ask_tool_names.add(key)
    tenant_key = _tenant_key(user.tenant_id)
    permission_config = {
        "enabled": True,
        "mode": "default",
        "ask": {name: [None] for name in sorted(ask_tool_names)},
        "sqlite": {
            "enabled": True,
            "path": permission_db_path(user.tenant_id),
            "create_dir": True,
            "tenant_id": tenant_key,
            "agent_id": conversation_id,
        },
        # 决策审计由 PGPermissionAuditStore 写入 PostgreSQL；此处关闭 SQLite 审计
        "audit": {"enabled": False},
        "pending": {"enabled": True, "ttl_seconds": ttl},
    }
    return {
        "permission": permission_config,
        "audit_store": PGPermissionAuditStore(user.id),
        "tool_approval": policy,
        "default_approval": "allow",
        "pending_ttl": ttl,
        "confirm_enabled": enabled,
        "confirm_tools": [k for k, v in policy.items() if k != "default" and v == "ask"],
    }


async def async_save_pending_confirmation(params: dict) -> str | None:
    """把对话中的待确认工具调用写入 PostgreSQL，断线后可恢复。"""
    session: AsyncSession = params["session"]
    user_id = str(params.get("user_id") or "")
    conversation_id = str(params.get("conversation_id") or "")
    reply_id = str(params.get("reply_id") or "")
    if not user_id or not conversation_id or not reply_id:
        return None
    ttl = max(10, int(params.get("ttl") or 300))
    tool_calls = params.get("tool_calls") or []
    # 同一会话旧的 pending 记录标记为过期，避免前端恢复出过期确认
    await session.execute(
        update(AgentToolConfirmation)
        .where(
            AgentToolConfirmation.conversation_id == conversation_id,
            AgentToolConfirmation.status == "pending",
        )
        .values(status="expired", resolved_at=_now())
    )
    row = AgentToolConfirmation(
        user_id=user_id,
        conversation_id=conversation_id,
        reply_id=reply_id,
        tool_calls=json.dumps(tool_calls, ensure_ascii=False, default=str),
        status="pending",
        result="{}",
        expires_at=_now() + timedelta(seconds=ttl),
    )
    session.add(row)
    await session.commit()
    return row.id


async def async_get_pending_confirmation(params: dict) -> dict[str, Any] | None:
    """读取会话最新未过期的待确认记录（断线/刷新后恢复审批面板）。"""
    session: AsyncSession = params.get("session")
    if session is None:
        async with AsyncSessionLocal() as own_session:
            return await async_get_pending_confirmation({**params, "session": own_session})
    user_id = str(params.get("user_id") or "")
    conversation_id = str(params.get("conversation_id") or "")
    if not user_id or not conversation_id:
        return None
    row = (
        await session.execute(
            select(AgentToolConfirmation)
            .where(
                AgentToolConfirmation.user_id == user_id,
                AgentToolConfirmation.conversation_id == conversation_id,
                AgentToolConfirmation.status == "pending",
            )
            .order_by(AgentToolConfirmation.created_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if row is None:
        return None
    now = _now()
    expires = row.expires_at
    if expires is not None and expires.tzinfo is None:
        expires = expires.replace(tzinfo=timezone.utc)
    if expires is not None and expires <= now:
        row.status = "expired"
        row.resolved_at = now
        await session.commit()
        return None
    ttl = max(0, int((expires - now).total_seconds())) if expires else 300
    return {
        "id": row.id,
        "conversation_id": row.conversation_id,
        "reply_id": row.reply_id,
        "tool_calls": _loads(row.tool_calls, []),
        "ttl": ttl,
        "expires_at": expires.isoformat() if expires else None,
    }


async def async_resolve_chat_confirm(params: dict) -> dict[str, Any]:
    """回填一次挂起的工具确认（任意 worker 可处理；同时更新 PostgreSQL 与 SQLite 信号）。

    参数：session / user / conversation_id / reply_id / approved / decisions /
          accept_suggested_rules
    """
    session: AsyncSession = params["session"]
    user: User = params["user"]
    conversation_id = str(params.get("conversation_id") or "")
    reply_id = str(params.get("reply_id") or "")
    if not conversation_id or not reply_id:
        raise ApiError("缺少 conversation_id 或 reply_id")
    conv = await session.get(AgentConversation, conversation_id)
    if conv is None or conv.user_id != user.id:
        raise ApiError("会话不存在", code=404)

    approved = params.get("approved")
    payload = {
        "approved": None if approved is None else bool(approved),
        "decisions": dict(params.get("decisions") or {}),
        "accept_suggested_rules": bool(params.get("accept_suggested_rules", False)),
    }
    row = (
        await session.execute(
            select(AgentToolConfirmation)
            .where(
                AgentToolConfirmation.user_id == user.id,
                AgentToolConfirmation.conversation_id == conversation_id,
                AgentToolConfirmation.reply_id == reply_id,
                AgentToolConfirmation.status == "pending",
            )
            .order_by(AgentToolConfirmation.created_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    pg_resolved = False
    if row is not None:
        now = _now()
        expires = row.expires_at
        if expires is not None and expires.tzinfo is None:
            expires = expires.replace(tzinfo=timezone.utc)
        if expires is not None and expires <= now:
            row.status = "expired"
            row.resolved_at = now
            await session.commit()
            raise ApiError("确认请求已过期", code=404)
        row.status = "approved" if payload["approved"] else "denied"
        row.result = json.dumps(payload, ensure_ascii=False)
        row.resolved_at = now
        await session.commit()
        pg_resolved = True

    from permission.store import PermissionStore, make_pending_key

    store = PermissionStore(permission_db_path(user.tenant_id), create_dir=True)
    await store.initialize()
    key = make_pending_key(
        reply_id,
        tenant_id=_tenant_key(user.tenant_id),
        agent_id=conversation_id,
    )
    sqlite_resolved = await store.resolve_pending(key, payload)
    if not pg_resolved and not sqlite_resolved:
        raise ApiError("确认请求不存在或已处理", code=404)
    return {
        "resolved": True,
        "conversation_id": conversation_id,
        "reply_id": reply_id,
        "pg_resolved": pg_resolved,
    }


async def async_expire_lingering_confirmations(params: dict) -> None:
    """对话流结束时把仍为 pending 的确认标记为过期（超时自动拒绝场景）。"""
    session: AsyncSession = params.get("session")
    if session is None:
        async with AsyncSessionLocal() as own_session:
            await async_expire_lingering_confirmations(
                {**params, "session": own_session}
            )
            return
    conversation_id = str(params.get("conversation_id") or "")
    if not conversation_id:
        return
    await session.execute(
        update(AgentToolConfirmation)
        .where(
            AgentToolConfirmation.conversation_id == conversation_id,
            AgentToolConfirmation.status == "pending",
        )
        .values(status="expired", resolved_at=_now())
    )
    await session.commit()


def create_partner_approval_handler(user_id: str, source: str):
    """伙伴/非对话来源的审批处理器：写入工具审批菜单，而不是在对话内联确认。

    已有通过记录则允许；否则创建 pending 审批请求并拒绝本次调用。
    """

    async def handle(tool_call: Any, group: str | None, _decision: str = "ask"):
        tool_name = str(getattr(tool_call, "name", "") or "")
        group_name = str(group or "")
        async with AsyncSessionLocal() as session:
            rows = (
                await session.execute(
                    select(ToolApprovalRequest).where(
                        ToolApprovalRequest.user_id == user_id,
                        ToolApprovalRequest.status.in_(("approved", "pending")),
                        ToolApprovalRequest.tool_group == group_name,
                        ToolApprovalRequest.tool_name.in_(("", tool_name)),
                    )
                )
            ).scalars().all()
            if any(row.status == "approved" for row in rows):
                return {"confirmed": True}
            if not any(row.status == "pending" for row in rows):
                session.add(
                    ToolApprovalRequest(
                        user_id=user_id,
                        tool_group=group_name,
                        tool_name=tool_name,
                        reason=f"伙伴/后台调用（{source}）请求使用工具 {tool_name}，请审批",
                        status="pending",
                    )
                )
                await session.commit()
        return {"confirmed": False}

    return handle


async def async_list_permission_audits(params: dict) -> list[dict]:
    """查询权限决策审计（PostgreSQL）。

    参数：session（可选）/ conversation_id（可选）/ user_id（可选）/ limit / offset
    """
    session: AsyncSession = params.get("session")
    if session is None:
        async with AsyncSessionLocal() as own_session:
            return await async_list_permission_audits(
                {**params, "session": own_session}
            )
    stmt = select(PermissionDecisionAudit).order_by(
        PermissionDecisionAudit.created_at.desc()
    )
    if params.get("conversation_id"):
        stmt = stmt.where(
            PermissionDecisionAudit.conversation_id == params["conversation_id"]
        )
    if params.get("user_id"):
        stmt = stmt.where(PermissionDecisionAudit.user_id == params["user_id"])
    limit = max(1, int(params.get("limit") or 100))
    offset = max(0, int(params.get("offset") or 0))
    rows = (
        await session.execute(stmt.offset(offset).limit(limit))
    ).scalars().all()
    return [
        {
            "id": row.id,
            "user_id": row.user_id,
            "conversation_id": row.conversation_id,
            "reply_id": row.reply_id,
            "tool_call_id": row.tool_call_id,
            "tool_name": row.tool_name,
            "tool_input": _loads(row.tool_input, row.tool_input),
            "decision": row.decision,
            "decision_source": row.decision_source,
            "rules": _loads(row.rules, []),
            "created_at": row.created_at.isoformat() if row.created_at else None,
        }
        for row in rows
    ]


__all__ = [
    "PGPermissionAuditStore",
    "async_chat_permission_config",
    "async_expire_lingering_confirmations",
    "async_get_pending_confirmation",
    "async_list_permission_audits",
    "async_resolve_chat_confirm",
    "async_save_pending_confirmation",
    "create_partner_approval_handler",
    "permission_db_path",
]
