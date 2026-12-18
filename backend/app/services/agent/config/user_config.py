"""用户级 Agent 配置：系统默认 + 个人覆盖。"""

import json
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import ApiError
from app.models import User, UserAgentConfig
from app.services.agent.structured_output import normalize_fields
from app.services.agent.structured_profiles import async_resolve_structured_profile
from app.services.config.service import async_get_config
from app.utils.mask import SENTINEL, mask_secret

FIELDS = (
    "provider",
    "base_url",
    "api_key",
    "model",
    "temperature",
    "max_tokens",
    "context_window",
    "stream",
    "think",
    "thinking_budget",
    "reasoning_effort",
    "memory_enabled",
    "system_prompt",
)


async def async_system_defaults(params: dict) -> dict[str, Any]:
    """读取系统默认模型配置。参数：session。"""
    session: AsyncSession = params["session"]

    async def get(key: str, default: Any = ""):
        """读取系统配置。"""
        return await async_get_config({"session": session, "key": key, "default": default})

    system_prompt_enabled = bool(
        await get("ai.system_prompt_enabled", True)
    )
    global_prompt = await get("ai.system_prompt", "")
    return {
        "provider": await get("ai.provider", "openai-compatible"),
        "base_url": await get("ai.base_url", ""),
        "api_key": await get("ai.api_key", ""),
        "model": await get("ai.model", ""),
        "temperature": await get("ai.temperature", 0.7),
        "max_tokens": await get("ai.max_tokens", 4096),
        "context_window": await get("ai.context_window", 131072),
        "stream": await get("ai.stream", True),
        "think": await get("ai.think", False),
        "thinking_budget": await get("ai.thinking_budget", 0),
        "reasoning_effort": await get("ai.reasoning_effort", "medium"),
        "memory_enabled": await get("agent.memory.enabled", False),
        "structured_output_enabled": False,
        "structured_output_fields": [],
        "structured_output_profile_id": "",
        "generation_configured": False,
        "thinking_configured": False,
        "system_prompt_enabled": system_prompt_enabled,
        "system_prompt": global_prompt if system_prompt_enabled else "",
    }


def _load_fields(raw: Any) -> list[dict[str, Any]]:
    """安全解析已保存的结构化字段 JSON。"""
    if isinstance(raw, list):
        return raw
    try:
        value = json.loads(raw or "[]")
    except (TypeError, ValueError):
        return []
    return value if isinstance(value, list) else []


async def _apply_profile(session: AsyncSession, user: User, cfg: dict[str, Any]) -> dict[str, Any]:
    """应用当前选中的自定义配置快照（模型参数 + 可选结构化字段）。"""
    profile_id = str(cfg.get("structured_output_profile_id") or "").strip()
    if not profile_id:
        return cfg
    profile = await async_resolve_structured_profile(
        {"session": session, "user_id": user.id, "profile_id": profile_id}
    )
    if profile is None:
        return cfg
    if profile.get("model") and profile.get("base_url"):
        cfg["provider"] = profile.get("provider") or cfg.get("provider") or "openai-compatible"
        cfg["base_url"] = profile["base_url"]
        cfg["api_key"] = profile.get("api_key") or ""
        cfg["model"] = profile["model"]
        cfg["temperature"] = profile.get("temperature", cfg.get("temperature", 0.7))
        cfg["max_tokens"] = profile.get("max_tokens", cfg.get("max_tokens", 4096))
        cfg["context_window"] = profile.get("context_window", cfg.get("context_window", 131072))
        cfg["think"] = bool(profile.get("think", False))
        cfg["thinking_budget"] = int(profile.get("thinking_budget", 0) or 0)
        cfg["reasoning_effort"] = profile.get("reasoning_effort") or "medium"
        if profile.get("system_prompt"):
            cfg["system_prompt"] = profile["system_prompt"]
    if profile.get("fields"):
        cfg["structured_output_fields"] = profile["fields"]
    cfg["structured_output_profile_id"] = profile["id"]
    cfg["structured_output_profile_name"] = profile["name"]
    return cfg


async def async_effective(params: dict) -> dict[str, Any]:
    """计算生效 Agent 配置

    参数：session / user
    """
    session: AsyncSession = params["session"]
    user: User = params["user"]
    system = await async_system_defaults({"session": session})
    row = await session.get(UserAgentConfig, user.id)
    apply_profile = bool(params.get("apply_profile", True))
    if row is None or row.use_system_default:
        cfg = {**system, "source": "system"}
        if row is not None:
            if row.memory_configured:
                cfg["memory_enabled"] = row.memory_enabled
            # 结构化输出是使用者个人开关，独立于是否跟随系统模型配置
            cfg["structured_output_enabled"] = bool(row.structured_output_enabled)
            cfg["structured_output_fields"] = _load_fields(row.structured_output_fields)
            cfg["structured_output_profile_id"] = row.structured_output_profile_id or ""
            cfg["generation_configured"] = bool(row.generation_configured)
            cfg["thinking_configured"] = bool(row.thinking_configured)
            if row.generation_configured:
                cfg["temperature"] = row.temperature
                cfg["max_tokens"] = row.max_tokens
                cfg["context_window"] = row.context_window
                cfg["stream"] = row.stream
            if row.thinking_configured:
                cfg["think"] = bool(row.think)
                cfg["thinking_budget"] = int(row.thinking_budget or 0)
                cfg["reasoning_effort"] = row.reasoning_effort or "medium"
            if row.system_prompt:
                cfg["system_prompt"] = row.system_prompt
        return await _apply_profile(session, user, cfg) if apply_profile else cfg
    cfg = {
        "provider": row.provider or system["provider"],
        "base_url": row.base_url,
        "api_key": row.api_key,
        "model": row.model,
        "temperature": row.temperature,
        "max_tokens": row.max_tokens,
        "context_window": row.context_window,
        "stream": row.stream,
        "think": row.think,
        "thinking_budget": row.thinking_budget,
        "reasoning_effort": row.reasoning_effort,
        "memory_enabled": row.memory_enabled,
        "structured_output_enabled": bool(row.structured_output_enabled),
        "structured_output_fields": _load_fields(row.structured_output_fields),
        "structured_output_profile_id": row.structured_output_profile_id or "",
        "generation_configured": bool(row.generation_configured),
        "thinking_configured": bool(row.thinking_configured),
        "system_prompt": row.system_prompt or system["system_prompt"],
        "source": "user",
    }
    return await _apply_profile(session, user, cfg) if apply_profile else cfg


async def async_view(params: dict) -> dict[str, Any]:
    """查看 Agent 配置

    参数：session / user
    """
    session: AsyncSession = params["session"]
    user: User = params["user"]
    system = await async_system_defaults({"session": session})
    effective = await async_effective({"session": session, "user": user})
    row = await session.get(UserAgentConfig, user.id)
    raw = {
        "provider": row.provider if row else "",
        "base_url": row.base_url if row else "",
        "api_key": row.api_key if row else "",
        "model": row.model if row else "",
        "temperature": row.temperature if row else system["temperature"],
        "max_tokens": row.max_tokens if row else system["max_tokens"],
        "context_window": row.context_window if row else system["context_window"],
        "stream": row.stream if row else system["stream"],
        "think": row.think if row else system["think"],
        "thinking_budget": row.thinking_budget if row else system["thinking_budget"],
        "reasoning_effort": row.reasoning_effort if row else system["reasoning_effort"],
        "memory_enabled": (
            row.memory_enabled
            if row is not None and row.memory_configured
            else system["memory_enabled"]
        ),
        "structured_output_enabled": (
            bool(row.structured_output_enabled) if row is not None else False
        ),
        "structured_output_fields": (
            _load_fields(row.structured_output_fields) if row is not None else []
        ),
        "structured_output_profile_id": (
            row.structured_output_profile_id if row is not None else ""
        ),
        "generation_configured": bool(row.generation_configured) if row is not None else False,
        "thinking_configured": bool(row.thinking_configured) if row is not None else False,
        "system_prompt": row.system_prompt if row else "",
    }
    return {
        "source": effective["source"],
        "writer": (row.source if row is not None else "user"),
        "use_system_default": row.use_system_default if row else True,
        "effective": {**effective, "api_key": mask_secret(effective["api_key"]),
                      "system_prompt": effective["system_prompt"]},
        "user": {**raw, "api_key": mask_secret(raw["api_key"])},
        "system": {**system, "api_key": mask_secret(system["api_key"]),
                   "system_prompt": system["system_prompt"]},
    }


async def async_save(params: dict) -> dict[str, Any]:
    """保存 Agent 配置

    参数：session / user / data
    """
    session: AsyncSession = params["session"]
    user: User = params["user"]
    data: dict = params["data"]
    row = await session.get(UserAgentConfig, user.id)
    if row is None:
        row = UserAgentConfig(user_id=user.id)
        session.add(row)

    use_default = bool(data.get("use_system_default", False))
    row.use_system_default = use_default
    if "memory_enabled" in data:
        row.memory_enabled = bool(data.get("memory_enabled"))
        row.memory_configured = True
    if data.get("structured_output_enabled") is not None:
        row.structured_output_enabled = bool(data.get("structured_output_enabled"))
    if data.get("structured_output_fields") is not None:
        fields = normalize_fields(data.get("structured_output_fields"))
        row.structured_output_fields = json.dumps(fields, ensure_ascii=False)
    if data.get("structured_output_profile_id") is not None:
        profile_id = str(data.get("structured_output_profile_id") or "").strip()
        if profile_id:
            profile = await async_resolve_structured_profile(
                {"session": session, "user_id": user.id, "profile_id": profile_id}
            )
            if profile is None:
                raise ApiError("结构化配置快照不存在")
        row.structured_output_profile_id = profile_id
    if row.structured_output_enabled:
        stored_fields = _load_fields(row.structured_output_fields)
        if row.structured_output_profile_id:
            selected = await async_resolve_structured_profile(
                {"session": session, "user_id": user.id, "profile_id": row.structured_output_profile_id}
            )
            if selected is None:
                raise ApiError("结构化配置快照不存在")
            if not selected.get("fields") and not stored_fields:
                raise ApiError("启用结构化输出时至少需要配置输出字段（临时字段或快照字段）")
        elif not stored_fields:
            raise ApiError("启用结构化输出时至少需要配置一个字段")

    # 个人行为配置：生成参数 / 思考设置 / 系统提示词，独立于是否跟随系统默认模型
    if "system_prompt" in data:
        row.system_prompt = str(data.get("system_prompt") or "")
    if data.get("generation_configured") is not None:
        row.generation_configured = bool(data.get("generation_configured"))
    elif not use_default:
        row.generation_configured = True
    if data.get("thinking_configured") is not None:
        row.thinking_configured = bool(data.get("thinking_configured"))
    elif not use_default:
        row.thinking_configured = True
    if not use_default or row.generation_configured:
        if "temperature" in data:
            row.temperature = float(data.get("temperature", 0.7) or 0.7)
        if "max_tokens" in data:
            row.max_tokens = int(data.get("max_tokens", 4096) or 4096)
        if "context_window" in data:
            row.context_window = int(data.get("context_window", 131072) or 131072)
        if "stream" in data:
            row.stream = bool(data.get("stream", True))
    if not use_default or row.thinking_configured:
        if "think" in data:
            row.think = bool(data.get("think", False))
        if "thinking_budget" in data:
            row.thinking_budget = int(data.get("thinking_budget", 0) or 0)
        if "reasoning_effort" in data:
            row.reasoning_effort = str(data.get("reasoning_effort") or "medium")
    if not use_default:
        api_key = str(data.get("api_key") or "")
        if api_key == SENTINEL:
            api_key = row.api_key
        if not str(data.get("model") or "").strip():
            raise ApiError("自定义模式必须填写模型")
        if not str(data.get("base_url") or "").strip():
            raise ApiError("自定义模式必须填写 API 地址")
        row.provider = str(data.get("provider") or "openai-compatible")
        row.base_url = str(data.get("base_url") or "").strip()
        row.api_key = api_key
        row.model = str(data.get("model") or "").strip()
    row.source = "ai" if str(data.get("source") or "") == "ai" else "user"
    await session.commit()
    return await async_view({"session": session, "user": user})


async def async_reset(params: dict) -> dict[str, Any]:
    """恢复 Agent 配置跟随系统默认

    参数：session / user
    """
    session: AsyncSession = params["session"]
    user: User = params["user"]
    row = await session.get(UserAgentConfig, user.id)
    if row is not None:
        row.use_system_default = True
        row.memory_configured = False
        row.generation_configured = False
        row.thinking_configured = False
        row.system_prompt = ""
        row.structured_output_enabled = False
        row.structured_output_fields = "[]"
        row.structured_output_profile_id = ""
        row.source = "ai" if str(params.get("source") or "") == "ai" else "user"
        await session.commit()
    return await async_view({"session": session, "user": user})


async def async_set_memory(params: dict) -> dict[str, Any]:
    """单独设置用户长期记忆开关，不依赖模型是否跟随系统默认。

    参数：session / user / enabled
    """
    session: AsyncSession = params["session"]
    user: User = params["user"]
    row = await session.get(UserAgentConfig, user.id)
    if row is None:
        row = UserAgentConfig(user_id=user.id)
        session.add(row)
    row.memory_enabled = bool(params.get("enabled"))
    row.memory_configured = True
    await session.commit()
    return await async_view({"session": session, "user": user})
