"""多租户上下文与 RLS 兜底。

- 请求级 contextvar 保存 tenant_id / bypass，供 before_insert 自动盖章。
- get_db 在专用连接上 SET app.tenant_id / app.bypass_rls（会话级，跨 commit 保持），
  请求结束 RESET，连接归还池不残留。
- RLS policy：bypass 放行，否则 tenant_id 必须匹配 GUC。
"""

from __future__ import annotations

import contextvars

from sqlalchemy import event, text

_tenant_id: contextvars.ContextVar[str | None] = contextvars.ContextVar("tenant_id", default=None)
_bypass: contextvars.ContextVar[bool] = contextvars.ContextVar("tenant_bypass", default=False)

# 需要 tenant_id + RLS 的租户内表（平台全局表 system_configs/menus/role_permissions/tool_policies 除外）
TENANT_TABLES: tuple[str, ...] = (
    "users",
    "user_api_keys",
    "user_permission_states",
    "user_menu_prefs",
    "user_tool_modes",
    "user_tool_permissions",
    "user_tool_configs",
    "tool_credential_profiles",
    "tool_permission_audits",
    "permission_decision_audits",
    "tool_approval_requests",
    "user_bots",
    "bot_session_maps",
    "bot_identity_maps",
    "user_skills",
    "user_mcps",
    "user_subagents",
    "user_agent_configs",
    "structured_output_profiles",
    "user_scheduled_jobs",
    "agent_conversations",
    "agent_async_tasks",
    "agent_messages",
    "agent_model_calls",
    "agent_tool_confirmations",
    "agent_attachments",
    "vector_libraries",
    "vector_documents",
    "vector_logs",
    "vector_chunks",
    "vector_library_shares",
    "super_agent_configs",
    "super_agent_members",
    "a2a_peers",
    "a2a_invocations",
    "a2a_session_maps",
    "roundtable_configs",
    "roundtable_members",
    "model_presets",
    "tenant_configs",
    "departments",
)

# 公司管理员可覆盖的业务默认前缀（排除平台安全/注册/限流/运行时/站点等）
_TENANT_OVERRIDABLE_PREFIXES = (
    "ai.", "agent.", "rag.", "mail.", "db.default.", "security.outbound_url_",
    "security.file_access_",
)


def tenant_overridable(key: str) -> bool:
    return key.startswith(_TENANT_OVERRIDABLE_PREFIXES)


def set_context(tenant_id: str | None, bypass: bool = False):
    return (_tenant_id.set(tenant_id), _bypass.set(bypass))


def reset_context(tokens) -> None:
    _tenant_id.reset(tokens[0])
    _bypass.reset(tokens[1])


def current_tenant() -> str | None:
    return _tenant_id.get()


def tenant_from_request(request) -> tuple[str | None, bool]:
    """从请求 Bearer JWT 解析 (tenant_id, 平台超管标记)，无 token 返回 (None, False)。"""
    from app.core.security import decode_token

    auth = request.headers.get("authorization") or ""
    if auth.lower().startswith("bearer "):
        payload = decode_token(auth[7:].strip())
        if payload:
            return (payload.get("tid") or None), bool(payload.get("plat"))
    return None, False


def is_bypass() -> bool:
    return _bypass.get()


async def apply_guc(conn, tenant_id: str | None, bypass: bool) -> None:
    # 仅 PostgreSQL 支持 RLS GUC；SQLite（测试）跳过，隔离由应用层 user_id 保证。
    if conn.dialect.name != "postgresql":
        return
    # SET 不接受绑定参数；用 set_config(..., false) 设会话级 GUC（跨 commit 保持）。
    await conn.execute(
        text("SELECT set_config('app.bypass_rls', :b, false)"),
        {"b": "on" if bypass else "off"},
    )
    await conn.execute(
        text("SELECT set_config('app.tenant_id', :t, false)"),
        {"t": tenant_id or ""},
    )


async def reset_guc(conn) -> None:
    if conn.dialect.name != "postgresql":
        return
    await conn.execute(text("RESET app.tenant_id"))
    await conn.execute(text("RESET app.bypass_rls"))


def _stamp_before_insert(mapper, connection, target) -> None:
    """插入时自动补 tenant_id（已显式设置或 bypass 时不覆盖）。"""
    if not hasattr(target, "tenant_id"):
        return
    if getattr(target, "tenant_id", None):
        return
    if is_bypass():
        return
    tid = current_tenant()
    if tid:
        target.tenant_id = tid


def register_tenant_stamp(base) -> None:
    event.listen(base, "before_insert", _stamp_before_insert, propagate=True)