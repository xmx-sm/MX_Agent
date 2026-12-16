"""外部系统经独立 API Key 调用 Agent（支持结构化输出覆盖；同步/异步共用准备逻辑）。"""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import ApiError
from app.core.tenancy import reset_context, set_context
from app.models import AgentConversation
from app.services.access.permissions.evaluate import async_effective_permissions
from app.services.agent.api_keys import (
    async_check_api_key_rate_limit,
    async_resolve_api_key,
)
from app.services.agent.config.user_config import async_effective
from app.services.agent.conversation.chat import async_run_turn
from app.services.agent.structured_output import normalize_fields
from app.services.agent.structured_profiles import (
    async_find_structured_profile,
    async_resolve_structured_profile,
)


async def _prepare_invoke(
    session: AsyncSession, api_key: str, data: dict
) -> dict:
    """鉴权并解析一次外部调用的参数（同步/异步接口共用）。"""
    resolved = await async_resolve_api_key(
        {"session": session, "api_key": api_key}
    )
    if resolved is None:
        raise ApiError("API Key 无效或已撤销", code=401)
    key_row, user = resolved
    await async_check_api_key_rate_limit({"key_row": key_row})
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
    profile = None
    requested_profile_id = str(data.get("profile_id") or "").strip()
    profile_name = str(data.get("profile_name") or "").strip()
    bound_profile_id = str(getattr(key_row, "profile_id", "") or "").strip()
    if requested_profile_id:
        profile = await async_resolve_structured_profile(
            {"session": session, "user_id": user.id, "profile_id": requested_profile_id}
        )
        if profile is None:
            raise ApiError("结构化配置快照不存在", code=404)
    elif profile_name:
        profile = await async_find_structured_profile(
            {"session": session, "user_id": user.id, "name": profile_name}
        )
        if profile is None:
            raise ApiError("结构化配置快照不存在", code=404)
    elif bound_profile_id:
        profile = await async_resolve_structured_profile(
            {"session": session, "user_id": user.id, "profile_id": bound_profile_id}
        )
        if profile is None:
            raise ApiError("该 API Key 绑定的结构化配置快照已不存在", code=404)

    model_override: dict = {}
    if profile is not None:
        if profile.get("model") and profile.get("base_url"):
            model_override = {
                "provider": profile.get("provider") or "openai-compatible",
                "base_url": profile["base_url"],
                "api_key": profile.get("api_key") or "",
                "model": profile["model"],
                "temperature": profile.get("temperature", 0.7),
                "max_tokens": profile.get("max_tokens", 4096),
                "context_window": profile.get("context_window", 131072),
                "think": bool(profile.get("think", False)),
                "thinking_budget": int(profile.get("thinking_budget", 0) or 0),
                "reasoning_effort": profile.get("reasoning_effort") or "medium",
            }
            if profile.get("system_prompt"):
                model_override["system_prompt"] = profile["system_prompt"]
        enabled_raw = data.get("structured_output")
        enabled = True if enabled_raw is None else bool(enabled_raw)
        fields_raw = (
            data.get("fields")
            if data.get("fields") is not None
            else profile.get("fields") or []
        )
    else:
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
    if enabled and not bool(getattr(key_row, "allow_structured_output", True)):
        raise ApiError("该 API Key 未开放结构化输出权限", code=403)
    fields = normalize_fields(fields_raw) if enabled else []
    if enabled and not fields:
        raise ApiError("启用结构化输出时至少需要配置一个字段")

    tools_enabled = bool(data.get("tools_enabled", False))
    if tools_enabled and not bool(getattr(key_row, "allow_tools", True)):
        raise ApiError("该 API Key 未开放工具调用权限", code=403)
    try:
        import json as _json

        allowed_tools = _json.loads(
            str(getattr(key_row, "allowed_tools", "[]") or "[]")
        )
        allowed_tools = [
            str(item).strip() for item in allowed_tools if str(item).strip()
        ]
    except (TypeError, ValueError):
        allowed_tools = []
    toolkit_tool_filter = allowed_tools if (tools_enabled and allowed_tools) else None

    try:
        import json as _json

        allowed_profile_ids = _json.loads(
            str(getattr(key_row, "allowed_profile_ids", "[]") or "[]")
        )
        allowed_profile_ids = [
            str(item).strip() for item in allowed_profile_ids if str(item).strip()
        ]
    except (TypeError, ValueError):
        allowed_profile_ids = []
    if allowed_profile_ids:
        selected_profile_id = (
            str(profile.get("id") or "")
            if profile
            else str(effective.get("structured_output_profile_id") or "")
        )
        if selected_profile_id and selected_profile_id not in allowed_profile_ids:
            raise ApiError("该 API Key 不允许使用该配置快照", code=403)

    return {
        "key_row": key_row,
        "user": user,
        "text": text,
        "profile": profile,
        "model_override": model_override,
        "enabled": enabled,
        "fields": fields,
        "tools_enabled": tools_enabled,
        "toolkit_tool_filter": toolkit_tool_filter,
        "conversation_id": data.get("conversation_id"),
    }


def _turn_params(prepared: dict, conversation_id: str) -> dict:
    params = {
        "user_id": prepared["user"].id,
        "conversation_id": conversation_id,
        "content": prepared["text"],
        "tools_enabled": bool(prepared.get("tools_enabled", False)),
        "source": "api",
        "structured_output_enabled": prepared["enabled"],
        "structured_output_fields": prepared["fields"],
        "include_final_content": True,
    }
    if prepared.get("model_override"):
        params["llm_override"] = prepared["model_override"]
    if prepared.get("toolkit_tool_filter") is not None:
        params["toolkit_tool_filter"] = prepared["toolkit_tool_filter"]
    return params


def _result_payload(prepared: dict, conversation_id: str, result: dict) -> dict:
    profile = prepared.get("profile") or {}
    enabled = bool(prepared.get("enabled"))
    structured_output = result.get("structured_output")
    structured_error = result.get("structured_error") or ""
    if enabled and structured_output is None:
        raise ApiError(
            f"模型未返回合法结构化输出：{structured_error or '解析失败'}",
            code=422,
        )
    return {
        "conversation_id": conversation_id,
        "content": result.get("content") or "",
        "structured_output": structured_output,
        "structured_error": structured_error,
        "profile_id": profile.get("id") if profile else "",
    }


async def async_invoke_agent(params: dict) -> dict:
    """使用 X-Api-Key 同步调用 Agent。

    参数：session（bypass 会话）/ api_key / data（AgentInvokeIn）。
    """
    session: AsyncSession = params["session"]
    data: dict = params.get("data") or {}
    prepared = await _prepare_invoke(session, params.get("api_key") or "", data)
    user = prepared["user"]
    profile = prepared["profile"]
    text = prepared["text"]
    selected_profile_id = profile.get("id") if profile else ""
    tokens = set_context(user.tenant_id, bool(user.is_platform_admin))
    try:
        conversation_id = prepared.get("conversation_id")
        if conversation_id:
            conv = await session.get(AgentConversation, conversation_id)
            if conv is None or conv.user_id != user.id:
                raise ApiError("会话不存在", code=404)
            conv.profile_id = selected_profile_id
            await session.commit()
        else:
            conv = AgentConversation(
                user_id=user.id,
                title=f"API 调用 · {text[:24]}",
                origin="api",
                tenant_id=user.tenant_id,
                profile_id=selected_profile_id,
            )
            session.add(conv)
            await session.commit()
            await session.refresh(conv)
            conversation_id = conv.id
        try:
            result = await async_run_turn(_turn_params(prepared, conversation_id))
        except Exception as exc:  # noqa: BLE001
            raise ApiError(f"Agent 执行失败：{exc}") from exc
        return _result_payload(prepared, conversation_id, result)
    finally:
        reset_context(tokens)


__all__ = ["async_invoke_agent", "_prepare_invoke", "_turn_params", "_result_payload"]
