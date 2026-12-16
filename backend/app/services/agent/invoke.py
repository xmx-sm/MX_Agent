"""外部系统经独立 API Key 调用 Agent（支持结构化输出覆盖）。"""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import ApiError
from app.core.tenancy import reset_context, set_context
from app.models import AgentConversation
from app.services.access.permissions.evaluate import async_effective_permissions
from app.services.agent.api_keys import async_resolve_api_key
from app.services.agent.config.user_config import async_effective
from app.services.agent.conversation.chat import async_run_turn
from app.services.agent.structured_output import normalize_fields


async def async_invoke_agent(params: dict) -> dict:
    """使用 X-Api-Key 调用 Agent。

    参数：session（bypass 会话）/ api_key / data（AgentInvokeIn）。
    """
    session: AsyncSession = params["session"]
    data: dict = params.get("data") or {}
    resolved = await async_resolve_api_key(
        {"session": session, "api_key": params.get("api_key") or ""}
    )
    if resolved is None:
        raise ApiError("API Key 无效或已撤销", code=401)
    _key_row, user = resolved
    if user.role != "super_admin":
        perms = await async_effective_permissions({"session": session, "user": user})
        if "ai.use" not in perms:
            raise ApiError("该账号没有使用 AI 的权限", code=403)

    text = str(data.get("input") or "").strip()
    if not text:
        raise ApiError("input 不能为空")
    if len(text) > 100000:
        raise ApiError("input 过长（最多 100000 字符）")

    effective = await async_effective({"session": session, "user": user})
    enabled_raw = data.get("structured_output")
    enabled = (
        bool(enabled_raw)
        if enabled_raw is not None
        else bool(effective.get("structured_output_enabled", False))
    )
    fields_raw = (
        data.get("fields")
        if data.get("fields") is not None
        else effective.get("structured_output_fields") or []
    )
    fields = normalize_fields(fields_raw) if enabled else []
    if enabled and not fields:
        raise ApiError("启用结构化输出时至少需要配置一个字段")

    tokens = set_context(user.tenant_id, bool(user.is_platform_admin))
    try:
        conversation_id = data.get("conversation_id")
        if conversation_id:
            conv = await session.get(AgentConversation, conversation_id)
            if conv is None or conv.user_id != user.id:
                raise ApiError("会话不存在", code=404)
        else:
            conv = AgentConversation(
                user_id=user.id,
                title=f"API 调用 · {text[:24]}",
                origin="api",
                tenant_id=user.tenant_id,
            )
            session.add(conv)
            await session.commit()
            await session.refresh(conv)
            conversation_id = conv.id
        try:
            result = await async_run_turn(
                {
                    "user_id": user.id,
                    "conversation_id": conversation_id,
                    "content": text,
                    "tools_enabled": bool(data.get("tools_enabled", False)),
                    "source": "api",
                    "structured_output_enabled": enabled,
                    "structured_output_fields": fields,
                    "include_final_content": True,
                }
            )
        except Exception as exc:  # noqa: BLE001
            raise ApiError(f"Agent 执行失败：{exc}") from exc
        if enabled and result.get("structured_output") is None:
            raise ApiError(
                f"模型未返回合法结构化输出：{result.get('structured_error') or '解析失败'}",
                code=422,
            )
        return {
            "conversation_id": conversation_id,
            "content": result.get("content") or "",
            "structured_output": result.get("structured_output"),
            "structured_error": result.get("structured_error") or "",
        }
    finally:
        reset_context(tokens)


__all__ = ["async_invoke_agent"]
