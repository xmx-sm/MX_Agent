"""Agent 逐次确认（ask）与权限决策审计接线。

- 为每次对话构建带 SQLite store / audit / pending 的 PermissionBundle；
- 读取系统配置生成 `tool_approval` 策略（命中清单的工具为 ask，其余 allow）；
- 提供跨 worker 回填确认的服务（通过共享 SQLite pending 表，不依赖进程内 runtime）。
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import ApiError
from app.models import AgentConversation, User
from app.services.agent.runtime.scope_bridge import ROOT  # noqa: F401 注入 scope 路径
from app.services.config.service import async_get_config

DEFAULT_CONFIRM_TOOLS = "async_db_write_tools,async_sys_tools"


def _tenant_key(tenant_id: str | None) -> str:
    return str(tenant_id or "platform")


def permission_db_path(tenant_id: str | None) -> str:
    """权限规则/审计/pending 共享 SQLite 路径（按租户隔离）。"""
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
    tenant_key = _tenant_key(user.tenant_id)
    permission_config = {
        "enabled": True,
        "mode": "default",
        "sqlite": {
            "enabled": True,
            "path": permission_db_path(user.tenant_id),
            "create_dir": True,
            "tenant_id": tenant_key,
            "agent_id": conversation_id,
        },
        "audit": {"enabled": True},
        "pending": {"enabled": True, "ttl_seconds": ttl},
    }
    return {
        "permission": permission_config,
        "tool_approval": policy,
        "default_approval": "allow",
        "pending_ttl": ttl,
        "confirm_enabled": enabled,
        "confirm_tools": [k for k, v in policy.items() if k != "default" and v == "ask"],
    }


async def async_resolve_chat_confirm(params: dict) -> dict[str, Any]:
    """回填一次挂起的工具确认（任意 worker 可处理）。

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

    from permission.store import PermissionStore, make_pending_key

    store = PermissionStore(
        permission_db_path(user.tenant_id), create_dir=True
    )
    await store.initialize()
    key = make_pending_key(
        reply_id,
        tenant_id=_tenant_key(user.tenant_id),
        agent_id=conversation_id,
    )
    approved = params.get("approved")
    payload = {
        "approved": None if approved is None else bool(approved),
        "decisions": dict(params.get("decisions") or {}),
        "accept_suggested_rules": bool(params.get("accept_suggested_rules", False)),
    }
    resolved = await store.resolve_pending(key, payload)
    if not resolved:
        raise ApiError("确认请求不存在或已处理", code=404)
    return {
        "resolved": True,
        "conversation_id": conversation_id,
        "reply_id": reply_id,
    }


async def async_list_permission_audits(params: dict) -> list[dict]:
    """查询权限决策审计（供管理端/测试使用）。

    参数：tenant_id / conversation_id（可选）/ limit
    """
    from permission.store import PermissionStore

    store = PermissionStore(
        permission_db_path(params.get("tenant_id")), create_dir=True
    )
    await store.initialize()
    return await store.list_audit(
        tenant_id=_tenant_key(params.get("tenant_id")),
        agent_id=params.get("conversation_id") or None,
        limit=int(params.get("limit") or 100),
        offset=int(params.get("offset") or 0),
    )


__all__ = [
    "async_chat_permission_config",
    "async_resolve_chat_confirm",
    "async_list_permission_audits",
    "permission_db_path",
]
