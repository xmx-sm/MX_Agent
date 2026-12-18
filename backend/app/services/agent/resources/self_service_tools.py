"""AI 自助配置工具：凭证配置与定时任务。

设计约束（只能收缩，不能放开）：

- 凭证只写不回显：查看接口返回的密钥始终是脱敏值，AI 无法读取明文；
- AI 配置模型凭证时，自定义 ``base_url`` 必须通过出站安全校验，内置本地
  厂商预设地址除外；不支持把模型地址指向任意内网服务；
- 定时任务执行时按用户**当下**的模型、工具与审批状态重新计算，不会固化
  创建时的高权限快照；
- 这些工具本身是独立权限组（``credential`` / ``automation``），可被收紧，
  且不能再授予子智能体。
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import socket
from typing import Any
from urllib.parse import urlsplit

from agentscope.tool import FunctionTool, ToolGroup
from sqlalchemy import select

from app.core.database import AsyncSessionLocal
from app.core.deps import ApiError
from app.models import A2APeer, User, UserAgentConfig, UserScheduledJob
from app.services.access.tools import tool_config as tool_config_service
from app.services.agent.automation import scheduled as scheduled_service
from app.services.agent.collaboration import a2a as a2a_service
from app.services.agent.config import user_config as user_config_service
from app.services.llm import providers as provider_service
from app.utils.mask import SENTINEL

_MAX_NAME = 100
_MAX_INSTRUCTION = 20000
_TOOL_CONFIG_KINDS = ("email", "embedding")
_PRESET_BASE_URLS = {
    str(item.get("base_url") or "").rstrip("/")
    for item in provider_service.PROVIDERS
    if item.get("base_url")
}


def _err(message: str) -> dict:
    return {"code": 400, "data": None, "message": f"错误：{message}"}


def _ok(data: Any = None, message: str = "success") -> dict:
    return {"code": 200, "data": data, "message": message}


def _as_sentinel(value: Any) -> Any:
    """空值表示“保持原密钥不变”。"""
    if value in (None, "", SENTINEL):
        return SENTINEL
    return str(value)


async def _resolve_base_url(provider: str, base_url: Any) -> str:
    """解析并校验模型 API 地址。

    内置厂商预设地址直接放行（含本地 Ollama / vLLM / LM Studio）；
    其余地址必须是公网 http/https，防止 AI 把模型客户端指向内网服务。
    """
    preset = next(
        (item for item in provider_service.PROVIDERS if item["value"] == provider),
        None,
    )
    text = str(base_url or "").strip() or str((preset or {}).get("base_url") or "")
    if not text:
        raise ValueError("请填写模型 API 地址")
    if not text.startswith(("http://", "https://")):
        raise ValueError("模型 API 地址必须以 http:// 或 https:// 开头")
    if text.rstrip("/") in _PRESET_BASE_URLS:
        return text
    from scope.common.net_guard import check_url

    allowed, reason = await check_url(text)
    if not allowed:
        raise ValueError(f"模型 API 地址未通过出站安全校验：{reason}")
    return text


def _enabled(tools: set[str]) -> set[str]:
    return set(tools or ())


def build_credential_group(params: dict) -> list[ToolGroup]:
    """构建 AI 凭证配置工具组。

    参数：user_id / tools（当前启用工具名集合）。
    """
    user_id = str(params["user_id"])
    enabled = _enabled(set(params.get("tools") or ()))

    async def _view(kind: str = "model") -> dict:
        """查看当前凭证配置（密钥已脱敏）。

        :param kind: model / email / embedding
        """
        clean = str(kind or "model").strip().lower()
        async with AsyncSessionLocal() as session:
            user = await session.get(User, user_id)
            if user is None:
                return _err("用户不存在或已失效")
            if clean == "model":
                data = await user_config_service.async_view(
                    {"session": session, "user": user}
                )
            elif clean in _TOOL_CONFIG_KINDS:
                data = await tool_config_service.async_view(
                    {"session": session, "user_id": user_id, "category": clean}
                )
            else:
                return _err("kind 只支持 model / email / embedding")
        return _ok(data)

    async def _model(
        provider: str = None,
        base_url: str = None,
        api_key: str = None,
        model: str = None,
        temperature: float = None,
        max_tokens: int = None,
        reasoning_effort: str = None,
    ) -> dict:
        """配置个人对话模型凭证。

        :param provider: 厂商，例如 openai / deepseek / ollama / openai-compatible
        :param base_url: API 地址，留空则使用厂商预设
        :param api_key: API Key，留空表示保持原值不变，不会回显
        :param model: 模型名
        :param temperature: 温度
        :param max_tokens: 最大输出 tokens
        :param reasoning_effort: 思考强度 low / medium / high
        """
        provider_text = str(provider or "openai-compatible").strip()
        if provider_text and provider_text not in {
            item["value"] for item in provider_service.PROVIDERS
        }:
            return _err(f"不支持的厂商: {provider_text}")
        model_text = str(model or "").strip()
        if not model_text:
            return _err("model 不能为空")
        try:
            base_url_text = await _resolve_base_url(provider_text, base_url)
        except ValueError as exc:
            return _err(str(exc))
        if reasoning_effort is not None and str(reasoning_effort).lower() not in (
            "low", "medium", "high"
        ):
            return _err("reasoning_effort 只支持 low / medium / high")

        async with AsyncSessionLocal() as session:
            user = await session.get(User, user_id)
            if user is None:
                return _err("用户不存在或已失效")
            row = await session.get(UserAgentConfig, user_id)
            current = await user_config_service.async_effective(
                {"session": session, "user": user}
            )
            if row is None or not row.api_key:
                key = str(api_key or "")
            else:
                key = _as_sentinel(api_key)
            data = {
                "use_system_default": False,
                "provider": provider_text,
                "base_url": base_url_text,
                "api_key": key,
                "model": model_text,
                "temperature": (
                    float(temperature)
                    if temperature is not None
                    else float(current.get("temperature") or 0.7)
                ),
                "max_tokens": (
                    int(max_tokens)
                    if max_tokens is not None
                    else int(current.get("max_tokens") or 4096)
                ),
                "context_window": int(current.get("context_window") or 131072),
                "stream": bool(current.get("stream", True)),
                "think": bool(current.get("think", False)),
                "thinking_budget": int(current.get("thinking_budget") or 0),
                "reasoning_effort": (
                    str(reasoning_effort).lower()
                    if reasoning_effort is not None
                    else str(current.get("reasoning_effort") or "medium")
                ),
                "system_prompt": str(current.get("system_prompt") or ""),
                "source": "ai",
            }
            try:
                view = await user_config_service.async_save(
                    {"session": session, "user": user, "data": data}
                )
            except ApiError as exc:
                return _err(str(exc))
            except (TypeError, ValueError) as exc:
                return _err(f"参数不合法：{exc}")
        return _ok(
            {
                "source": view.get("source"),
                "provider": provider_text,
                "base_url": base_url_text,
                "model": model_text,
                "api_key": view.get("effective", {}).get("api_key"),
                "source": "ai",
            },
            "模型凭证已保存（由 AI 修改，密钥不回显）",
        )

    async def _email(
        smtp_host: str = None,
        smtp_port: int = None,
        host_user: str = None,
        password: str = None,
        imap_host: str = None,
        imap_port: int = None,
        from_address: str = None,
        from_name: str = None,
        use_tls: bool = None,
    ) -> dict:
        """配置个人邮箱凭证。

        :param smtp_host: SMTP 服务器
        :param smtp_port: SMTP 端口
        :param host_user: 邮箱账号
        :param password: 邮箱密码 / 授权码，留空表示保持原值不变
        :param imap_host: IMAP 服务器
        :param imap_port: IMAP 端口
        :param from_address: 发件地址
        :param from_name: 发件人名称
        :param use_tls: 是否使用 TLS
        """
        config = {
            "smtp_host": str(smtp_host or "").strip(),
            "host_user": str(host_user or "").strip(),
            "password": _as_sentinel(password),
        }
        if not config["smtp_host"]:
            return _err("smtp_host 不能为空")
        if not config["host_user"]:
            return _err("host_user 不能为空")
        if smtp_port is not None:
            config["smtp_port"] = int(smtp_port)
        if imap_host is not None:
            config["imap_host"] = str(imap_host).strip()
        if imap_port is not None:
            config["imap_port"] = int(imap_port)
        if from_address is not None:
            config["from_address"] = str(from_address).strip()
        if from_name is not None:
            config["from_name"] = str(from_name).strip()
        if use_tls is not None:
            config["use_tls"] = bool(use_tls)

        async with AsyncSessionLocal() as session:
            user = await session.get(User, user_id)
            if user is None:
                return _err("用户不存在或已失效")
            current = await tool_config_service.async_view(
                {"session": session, "user_id": user_id, "category": "email"}
            )
            merged = dict(current.get("effective") or {})
            merged.update(config)
            try:
                view = await tool_config_service.async_save(
                    {
                        "session": session,
                        "user": user,
                        "category": "email",
                        "data": {
                            "use_default": False,
                            "config": merged,
                            "source": "ai",
                        },
                    }
                )
            except ApiError as exc:
                return _err(str(exc))
            except (TypeError, ValueError) as exc:
                return _err(f"参数不合法：{exc}")
        return _ok(
            {
                "category": "email",
                "smtp_host": view.get("effective", {}).get("smtp_host"),
                "host_user": view.get("effective", {}).get("host_user"),
                "password": view.get("effective", {}).get("password"),
                "source": "ai",
            },
            "邮箱凭证已保存（由 AI 修改，密钥不回显）",
        )

    async def _embedding(
        provider: str = None,
        base_url: str = None,
        api_key: str = None,
        model: str = None,
        dimensions: int = None,
    ) -> dict:
        """配置个人 Embedding 凭证。

        :param provider: 服务商
        :param base_url: API 地址，留空沿用现有配置
        :param api_key: API Key，留空表示保持原值
        :param model: Embedding 模型
        :param dimensions: 向量维度
        """
        provider_text = str(provider or "").strip()
        model_text = str(model or "").strip()
        if not provider_text or not model_text:
            return _err("provider 与 model 不能为空")
        base_text = str(base_url or "").strip()
        if base_text:
            if not base_text.startswith(("http://", "https://")):
                return _err("base_url 必须以 http:// 或 https:// 开头")
            from scope.common.net_guard import check_url

            allowed, reason = await check_url(base_text)
            if not allowed:
                return _err(f"base_url 未通过出站安全校验：{reason}")
        async with AsyncSessionLocal() as session:
            user = await session.get(User, user_id)
            if user is None:
                return _err("用户不存在或已失效")
            current = await tool_config_service.async_view(
                {"session": session, "user_id": user_id, "category": "embedding"}
            )
            config = dict(current.get("effective") or {})
            config.update({"provider": provider_text, "model": model_text})
            if base_text:
                config["base_url"] = base_text
            config["api_key"] = _as_sentinel(api_key)
            if dimensions is not None:
                config["dimensions"] = int(dimensions)
            try:
                view = await tool_config_service.async_save(
                    {
                        "session": session,
                        "user": user,
                        "category": "embedding",
                        "data": {
                            "use_default": False,
                            "config": config,
                            "source": "ai",
                        },
                    }
                )
            except ApiError as exc:
                return _err(str(exc))
        return _ok(
            {
                "category": "embedding",
                "provider": view.get("effective", {}).get("provider"),
                "model": view.get("effective", {}).get("model"),
                "api_key": view.get("effective", {}).get("api_key"),
                "source": "ai",
            },
            "Embedding 凭证已保存（由 AI 修改，密钥不回显）",
        )

    async def _reset(kind: str = "model") -> dict:
        """恢复凭证配置为系统默认。

        :param kind: model / email / embedding
        """
        clean = str(kind or "model").strip().lower()
        async with AsyncSessionLocal() as session:
            user = await session.get(User, user_id)
            if user is None:
                return _err("用户不存在或已失效")
            if clean == "model":
                await user_config_service.async_reset(
                    {"session": session, "user": user, "source": "ai"}
                )
            elif clean in _TOOL_CONFIG_KINDS:
                await tool_config_service.async_reset(
                    {"session": session, "user": user, "category": clean, "source": "ai"}
                )
            else:
                return _err("kind 只支持 model / email / embedding")
        return _ok({"kind": clean, "reset": True, "source": "ai"}, "已恢复系统默认（由 AI 操作）")

    tools: list[FunctionTool] = []
    if "credential_view" in enabled:
        tools.append(FunctionTool(
            _view,
            name="credential_view",
            description="查看个人凭证配置，密钥始终脱敏。kind=model/email/embedding。",
            input_schema={
                "type": "object",
                "properties": {
                    "kind": {"type": "string", "enum": ["model", "email", "embedding"]},
                },
                "additionalProperties": False,
            },
            is_read_only=True,
        ))
    if "credential_model" in enabled:
        tools.append(FunctionTool(
            _model,
            name="credential_model",
            description=(
                "配置个人对话模型凭证。留空 api_key 表示保持原密钥不变；"
                "自定义 base_url 必须通过出站安全校验。"
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "provider": {"type": "string"},
                    "base_url": {"type": "string"},
                    "api_key": {"type": "string"},
                    "model": {"type": "string"},
                    "temperature": {"type": "number"},
                    "max_tokens": {"type": "integer"},
                    "reasoning_effort": {
                        "type": "string", "enum": ["low", "medium", "high"]
                    },
                },
                "required": ["model"],
                "additionalProperties": False,
            },
            is_concurrency_safe=False,
        ))
    if "credential_email" in enabled:
        tools.append(FunctionTool(
            _email,
            name="credential_email",
            description="配置个人邮箱凭证。留空 password 表示保持原密码不变。",
            input_schema={
                "type": "object",
                "properties": {
                    "smtp_host": {"type": "string"},
                    "smtp_port": {"type": "integer"},
                    "host_user": {"type": "string"},
                    "password": {"type": "string"},
                    "imap_host": {"type": "string"},
                    "imap_port": {"type": "integer"},
                    "from_address": {"type": "string"},
                    "from_name": {"type": "string"},
                    "use_tls": {"type": "boolean"},
                },
                "required": ["smtp_host", "host_user"],
                "additionalProperties": False,
            },
            is_concurrency_safe=False,
        ))
    if "credential_embedding" in enabled:
        tools.append(FunctionTool(
            _embedding,
            name="credential_embedding",
            description=(
                "配置个人 Embedding 凭证。留空 api_key 表示保持原密钥；"
                "自定义 base_url 必须通过出站安全校验。"
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "provider": {"type": "string"},
                    "base_url": {"type": "string"},
                    "api_key": {"type": "string"},
                    "model": {"type": "string"},
                    "dimensions": {"type": "integer"},
                },
                "required": ["provider", "model"],
                "additionalProperties": False,
            },
            is_concurrency_safe=False,
        ))
    if "credential_reset" in enabled:
        tools.append(FunctionTool(
            _reset,
            name="credential_reset",
            description="恢复个人凭证配置为系统默认。kind=model/email/embedding。",
            input_schema={
                "type": "object",
                "properties": {
                    "kind": {"type": "string", "enum": ["model", "email", "embedding"]},
                },
                "required": ["kind"],
                "additionalProperties": False,
            },
            is_concurrency_safe=False,
        ))
    if not tools:
        return []
    return [ToolGroup(name="credential", description="AI 凭证配置", tools=tools)]


async def _find_job(session, user_id: str, job_id: str = None, name: str = None):
    if job_id:
        row = await session.get(UserScheduledJob, str(job_id))
        if row is not None and row.user_id == user_id:
            return row
        return None
    text = str(name or "").strip()
    if not text:
        return None
    return (
        await session.execute(
            select(UserScheduledJob).where(
                UserScheduledJob.user_id == user_id,
                UserScheduledJob.name == text,
            )
        )
    ).scalars().first()


async def _find_similar_job(
    session,
    user_id: str,
    instruction: str,
    schedule_mode: str,
    interval_seconds: int | None,
    calendar_rule: Any,
):
    """查找同指令、同调度的已有任务，避免 AI 换名重复创建。"""
    rows = (
        await session.execute(
            select(UserScheduledJob).where(UserScheduledJob.user_id == user_id)
        )
    ).scalars().all()
    text = str(instruction or "").strip()
    rule = calendar_rule
    if isinstance(rule, str):
        try:
            rule = json.loads(rule)
        except ValueError:
            rule = {}
    for row in rows:
        if str(row.instruction or "").strip() != text:
            continue
        if str(row.schedule_mode or "interval") != schedule_mode:
            continue
        if schedule_mode == "calendar":
            try:
                current = json.loads(row.calendar_rule or "{}")
            except (ValueError, TypeError):
                current = {}
            if isinstance(rule, dict) and isinstance(current, dict):
                if current == rule:
                    return row
        else:
            expected = int(interval_seconds) if interval_seconds is not None else 3600
            if int(row.interval_seconds or 3600) == expected:
                return row
    return None


def build_automation_group(params: dict) -> list[ToolGroup]:
    """构建 AI 定时任务工具组。

    参数：user_id / tools（当前启用工具名集合）。
    """
    user_id = str(params["user_id"])
    enabled = _enabled(set(params.get("tools") or ()))

    async def _list() -> dict:
        """列出当前用户的定时任务。"""
        async with AsyncSessionLocal() as session:
            data = await scheduled_service.async_list(
                {"session": session, "user_id": user_id}
            )
        return _ok(
            [
                {
                    "id": item.get("id"),
                    "name": item.get("name"),
                    "enabled": item.get("enabled"),
                    "schedule_mode": item.get("schedule_mode"),
                    "interval_seconds": item.get("interval_seconds"),
                    "next_run_at": item.get("next_run_at"),
                    "last_status": item.get("last_status"),
                    "source": item.get("source") or "user",
                }
                for item in data
            ],
            f"共 {len(data)} 个定时任务",
        )

    async def _create(
        name: str = None,
        instruction: str = None,
        schedule_mode: str = "interval",
        interval_seconds: int = None,
        calendar_rule: Any = None,
        conv_mode: str = "new",
        conversation_id: str = None,
        timeout_seconds: int = None,
        enabled: bool = True,
        job_id: str = None,
    ) -> dict:
        """创建或更新定时任务（同名覆盖）。

        :param name: 任务名称
        :param instruction: 每次执行给 Agent 的指令
        :param schedule_mode: interval / calendar
        :param interval_seconds: 固定间隔秒数，最少 60
        :param calendar_rule: 日历规则对象，例如 {"date_mode":"weekday","weekdays":[1,2,3,4,5],"times":["09:00"]}
        :param conv_mode: new / fixed
        :param conversation_id: conv_mode=fixed 时的目标会话 ID
        :param timeout_seconds: 单次执行超时秒数（10~1800）
        :param enabled: 是否启用
        :param job_id: 更新已有任务时可直接传 ID
        """
        task_name = str(name or "").strip()
        text = str(instruction or "").strip()
        if not task_name:
            return _err("name 不能为空")
        if len(task_name) > _MAX_NAME:
            return _err(f"name 不能超过 {_MAX_NAME} 个字符")
        if not text:
            return _err("instruction 不能为空")
        if len(text) > _MAX_INSTRUCTION:
            return _err(f"instruction 不能超过 {_MAX_INSTRUCTION} 个字符")
        mode = str(schedule_mode or "interval").strip().lower()
        if mode not in ("interval", "calendar"):
            return _err("schedule_mode 只支持 interval / calendar")
        if calendar_rule is not None and isinstance(calendar_rule, str):
            try:
                calendar_rule = json.loads(calendar_rule)
            except ValueError:
                return _err("calendar_rule 不是合法 JSON")
        interval_value = int(interval_seconds) if interval_seconds is not None else 3600

        async with AsyncSessionLocal() as session:
            existing = await _find_job(session, user_id, job_id=job_id, name=task_name)
            if existing is None and not job_id:
                existing = await _find_similar_job(
                    session, user_id, text, mode, interval_value, calendar_rule
                )
            data = {
                "id": existing.id if existing is not None else None,
                "name": task_name,
                "instruction": text,
                "schedule_mode": mode,
                "conv_mode": conv_mode,
                "conversation_id": conversation_id,
                "enabled": bool(enabled),
                "source": "ai",
            }
            if mode == "calendar":
                data["calendar_rule"] = calendar_rule or {}
            else:
                data["interval_seconds"] = interval_value
            if timeout_seconds is not None:
                data["timeout_seconds"] = int(timeout_seconds)
            try:
                job = await scheduled_service.async_save(
                    {"session": session, "user_id": user_id, "data": data}
                )
            except ApiError as exc:
                return _err(str(exc))
            except (TypeError, ValueError) as exc:
                return _err(f"参数不合法：{exc}")
        return _ok(job, "定时任务已保存（由 AI 创建 / 修改）；执行时按当时权限运行")

    async def _toggle(
        name: str = None, job_id: str = None, enabled: bool = True
    ) -> dict:
        """启用或停用定时任务。

        :param name: 任务名称
        :param job_id: 任务 ID（与 name 二选一）
        :param enabled: true=启用，false=停用
        """
        async with AsyncSessionLocal() as session:
            row = await _find_job(session, user_id, job_id=job_id, name=name)
            if row is None:
                return _err("定时任务不存在")
            try:
                job = await scheduled_service.async_toggle(
                    {
                        "session": session,
                        "user_id": user_id,
                        "job_id": row.id,
                        "enabled": bool(enabled),
                    }
                )
            except ApiError as exc:
                return _err(str(exc))
        return _ok(job, "定时任务状态已更新")

    async def _run(name: str = None, job_id: str = None) -> dict:
        """立即执行一次定时任务。

        :param name: 任务名称
        :param job_id: 任务 ID（与 name 二选一）
        """
        async with AsyncSessionLocal() as session:
            row = await _find_job(session, user_id, job_id=job_id, name=name)
            if row is None:
                return _err("定时任务不存在")
            try:
                result = await scheduled_service.async_run_now(
                    {"session": session, "user_id": user_id, "job_id": row.id}
                )
            except ApiError as exc:
                return _err(str(exc))
        return _ok(result, "已提交执行")

    async def _delete(name: str = None, job_id: str = None) -> dict:
        """删除定时任务。

        :param name: 任务名称
        :param job_id: 任务 ID（与 name 二选一）
        """
        async with AsyncSessionLocal() as session:
            row = await _find_job(session, user_id, job_id=job_id, name=name)
            if row is None:
                return _err("定时任务不存在")
            job_name = row.name
            await scheduled_service.async_delete(
                {"session": session, "user_id": user_id, "job_id": row.id}
            )
        return _ok({"name": job_name, "deleted": True}, "定时任务已删除")

    tools: list[FunctionTool] = []
    if "automation_list" in enabled:
        tools.append(FunctionTool(
            _list,
            name="automation_list",
            description="列出当前用户的定时任务。",
            input_schema={"type": "object", "properties": {}, "additionalProperties": False},
            is_read_only=True,
        ))
    if "automation_create" in enabled:
        tools.append(FunctionTool(
            _create,
            name="automation_create",
            description=(
                "创建或更新定时任务（同名或同指令同调度的任务会覆盖更新，不会重复新建）。"
                "仅在用户明确要求定时执行时才可调用；禁止主动创建。"
                "调用前先用 automation_list 查看已有任务。"
                "任务会在后台按计划执行，执行时使用用户当时的模型与工具权限。"
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "instruction": {"type": "string"},
                    "schedule_mode": {"type": "string", "enum": ["interval", "calendar"]},
                    "interval_seconds": {"type": "integer"},
                    "calendar_rule": {"type": "object"},
                    "conv_mode": {"type": "string", "enum": ["new", "fixed"]},
                    "conversation_id": {"type": "string"},
                    "timeout_seconds": {"type": "integer"},
                    "enabled": {"type": "boolean"},
                    "job_id": {"type": "string"},
                },
                "required": ["name", "instruction"],
                "additionalProperties": False,
            },
            is_concurrency_safe=False,
        ))
    if "automation_toggle" in enabled:
        tools.append(FunctionTool(
            _toggle,
            name="automation_toggle",
            description="启用或停用定时任务。",
            input_schema={
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "job_id": {"type": "string"},
                    "enabled": {"type": "boolean"},
                },
                "required": ["enabled"],
                "additionalProperties": False,
            },
            is_concurrency_safe=False,
        ))
    if "automation_run" in enabled:
        tools.append(FunctionTool(
            _run,
            name="automation_run",
            description="立即执行一次定时任务。",
            input_schema={
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "job_id": {"type": "string"},
                },
                "additionalProperties": False,
            },
            is_concurrency_safe=False,
        ))
    if "automation_delete" in enabled:
        tools.append(FunctionTool(
            _delete,
            name="automation_delete",
            description="删除定时任务。",
            input_schema={
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "job_id": {"type": "string"},
                },
                "additionalProperties": False,
            },
            is_concurrency_safe=False,
        ))
    if not tools:
        return []
    return [ToolGroup(name="automation", description="AI 定时任务", tools=tools)]


def _resolve_host_ips(host: str, port: int) -> list[str]:
    try:
        ipaddress.ip_address(host.split("%", 1)[0])
        return [host]
    except ValueError:
        pass
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return [str(item[4][0]) for item in infos]


async def _validate_endpoint(endpoint: str) -> None:
    """校验 A2A 出站地址。

    A2A 的典型场景是局域网互调，因此允许 RFC1918 / ULA 私网地址；
    但拒绝回环、链路本地（含云元数据 169.254.169.254）、未指定、组播与保留地址。
    """
    parts = urlsplit(str(endpoint or "").strip())
    if parts.scheme not in ("http", "https"):
        raise ValueError("endpoint 必须以 http:// 或 https:// 开头")
    if parts.username is not None or parts.password is not None:
        raise ValueError("endpoint 不允许包含用户名或密码")
    host = parts.hostname or ""
    if not host:
        raise ValueError("endpoint 缺少主机名")
    try:
        port = parts.port or (443 if parts.scheme == "https" else 80)
    except ValueError as exc:
        raise ValueError(f"endpoint 端口非法：{exc}") from exc
    try:
        addresses = await asyncio.to_thread(_resolve_host_ips, host, port)
    except OSError as exc:
        raise ValueError(f"endpoint 主机解析失败：{exc}") from exc
    for raw in addresses:
        ip = ipaddress.ip_address(str(raw).split("%", 1)[0])
        if ip.version == 6 and ip.ipv4_mapped is not None:
            ip = ip.ipv4_mapped
        if (
            ip.is_loopback
            or ip.is_link_local
            or ip.is_unspecified
            or ip.is_multicast
            or ip.is_reserved
        ):
            raise ValueError(f"endpoint 指向受限地址 {ip}，已拒绝")


async def _load_peer(session, user_id: str, peer_id: str = None, name: str = None):
    if peer_id:
        row = await session.get(A2APeer, str(peer_id))
        if row is not None and row.owner_user_id == user_id:
            return row
        return None
    text = str(name or "").strip()
    if not text:
        return None
    return (
        await session.execute(
            select(A2APeer).where(
                A2APeer.owner_user_id == user_id,
                A2APeer.name == text,
            )
        )
    ).scalars().first()


def build_a2a_config_group(params: dict) -> list[ToolGroup]:
    """构建 AI A2A 伙伴配置工具组。

    参数：user_id / tools（当前启用工具名集合）。
    """
    user_id = str(params["user_id"])
    enabled = _enabled(set(params.get("tools") or ()))

    async def _list() -> dict:
        """列出当前用户的 A2A 伙伴（密钥脱敏）。"""
        async with AsyncSessionLocal() as session:
            user = await session.get(User, user_id)
            if user is None:
                return _err("用户不存在或已失效")
            peers = await a2a_service.async_list_peers(
                {"session": session, "user": user}
            )
        return _ok(
            [
                {
                    "id": item.get("id"),
                    "name": item.get("name"),
                    "description": item.get("description"),
                    "endpoint": item.get("endpoint"),
                    "direction": item.get("direction"),
                    "protocol": item.get("protocol"),
                    "allow_tools": item.get("allow_tools"),
                    "is_active": item.get("is_active"),
                    "has_key": item.get("has_key"),
                    "source": item.get("source") or "user",
                }
                for item in peers
            ],
            f"共 {len(peers)} 个 A2A 伙伴",
        )

    async def _save(
        peer_id: str = None,
        name: str = None,
        description: str = None,
        direction: str = None,
        endpoint: str = None,
        remote_name: str = None,
        protocol: str = None,
        protocol_config: Any = None,
        api_key: str = None,
        max_calls_per_day: int = None,
        timeout_seconds: int = None,
        is_active: bool = None,
    ) -> dict:
        """创建或更新 A2A 伙伴（同名覆盖）。

        :param peer_id: 更新已有伙伴时可直接传 ID
        :param name: 伙伴名称
        :param description: 描述
        :param direction: outbound / inbound / both
        :param endpoint: 对方站点根地址
        :param remote_name: 对方智能体名
        :param protocol: lite / standard
        :param protocol_config: 非标准协议配置对象
        :param api_key: 出站调用密钥；留空表示新增时自动生成、更新时保持不变
        :param max_calls_per_day: 每日调用上限
        :param timeout_seconds: 超时秒数
        :param is_active: 是否启用
        :return: 统一信封
        """
        if protocol_config is not None and isinstance(protocol_config, str):
            try:
                protocol_config = json.loads(protocol_config)
            except ValueError:
                return _err("protocol_config 不是合法 JSON")
        async with AsyncSessionLocal() as session:
            user = await session.get(User, user_id)
            if user is None:
                return _err("用户不存在或已失效")
            existing = await _load_peer(session, user_id, peer_id=peer_id, name=name)
            if peer_id and existing is None:
                return _err("A2A 伙伴不存在")
            peer_name = str(name or (existing.name if existing else "")).strip()
            if not peer_name:
                return _err("name 不能为空")
            if len(peer_name) > 100:
                return _err("name 不能超过 100 个字符")
            dir_value = str(
                direction or (existing.direction if existing else "outbound")
            ).strip().lower()
            if dir_value not in ("outbound", "inbound", "both"):
                return _err("direction 只支持 outbound / inbound / both")
            endpoint_value = str(
                endpoint if endpoint is not None else (existing.endpoint if existing else "")
            ).strip().rstrip("/")
            if dir_value in ("outbound", "both"):
                if not endpoint_value:
                    return _err("出站 / 双向伙伴必须填写 endpoint")
                try:
                    await _validate_endpoint(endpoint_value)
                except ValueError as exc:
                    return _err(str(exc))
            proto = str(
                protocol or (existing.protocol if existing else "lite")
            ).strip().lower()
            if proto == "a2a":
                proto = "standard"
            if proto not in ("lite", "standard"):
                return _err("protocol 只支持 lite / standard")
            if existing is not None:
                current_cfg = a2a_service._load_protocol_config(
                    existing.protocol_config
                )
            else:
                current_cfg = {}
            cfg = protocol_config if protocol_config is not None else current_cfg
            if not isinstance(cfg, dict):
                return _err("protocol_config 必须是 JSON 对象")
            data = {
                "id": existing.id if existing is not None else None,
                "name": peer_name,
                "description": (
                    description
                    if description is not None
                    else (existing.description if existing else "")
                ),
                "direction": dir_value,
                "endpoint": endpoint_value,
                "remote_name": (
                    remote_name
                    if remote_name is not None
                    else (existing.remote_name if existing else "")
                ),
                "protocol": proto,
                "protocol_config": cfg,
                # AI 不能为 A2A 伙伴开启工具执行；更新时保持原有设置。
                "allow_tools": bool(existing.allow_tools) if existing else False,
                "max_calls_per_day": (
                    int(max_calls_per_day)
                    if max_calls_per_day is not None
                    else (existing.max_calls_per_day if existing else 50)
                ),
                "timeout_seconds": (
                    int(timeout_seconds)
                    if timeout_seconds is not None
                    else (existing.timeout_seconds if existing else 120)
                ),
                "is_active": (
                    bool(is_active)
                    if is_active is not None
                    else (existing.is_active if existing else True)
                ),
                "api_key": _as_sentinel(api_key),
                "source": "ai",
            }
            try:
                item = await a2a_service.async_save_peer(
                    {"session": session, "user": user, "data": data}
                )
            except ApiError as exc:
                return _err(str(exc))
            except (TypeError, ValueError) as exc:
                return _err(f"参数不合法：{exc}")
        item.pop("api_key_plaintext", None)
        return _ok(
            {
                "id": item.get("id"),
                "name": item.get("name"),
                "endpoint": item.get("endpoint"),
                "direction": item.get("direction"),
                "protocol": item.get("protocol"),
                "allow_tools": item.get("allow_tools"),
                "is_active": item.get("is_active"),
                "has_key": item.get("has_key"),
                "source": item.get("source") or "user",
            },
            f"A2A 伙伴已保存（来源：{'AI' if item.get('source') == 'ai' else '用户'}）",
        )

    async def _delete(peer_id: str = None, name: str = None) -> dict:
        """删除 A2A 伙伴。

        :param peer_id: 伙伴 ID
        :param name: 伙伴名称（与 peer_id 二选一）
        """
        async with AsyncSessionLocal() as session:
            user = await session.get(User, user_id)
            if user is None:
                return _err("用户不存在或已失效")
            row = await _load_peer(session, user_id, peer_id=peer_id, name=name)
            if row is None:
                return _err("A2A 伙伴不存在")
            peer_name = row.name
            await a2a_service.async_delete_peer(
                {"session": session, "user": user, "peer_id": row.id}
            )
        return _ok({"name": peer_name, "deleted": True}, "A2A 伙伴已删除")

    tools: list[FunctionTool] = []
    if "a2a_peer_list" in enabled:
        tools.append(FunctionTool(
            _list,
            name="a2a_peer_list",
            description="列出当前用户的 A2A 伙伴，密钥脱敏。",
            input_schema={"type": "object", "properties": {}, "additionalProperties": False},
            is_read_only=True,
        ))
    if "a2a_peer_save" in enabled:
        tools.append(FunctionTool(
            _save,
            name="a2a_peer_save",
            description=(
                "创建或更新 A2A 伙伴。AI 不能为伙伴开启工具执行（allow_tools 永远为否）；"
                "出站 endpoint 会拒绝回环、链路本地与云元数据地址。"
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "peer_id": {"type": "string"},
                    "name": {"type": "string"},
                    "description": {"type": "string"},
                    "direction": {
                        "type": "string", "enum": ["outbound", "inbound", "both"]
                    },
                    "endpoint": {"type": "string"},
                    "remote_name": {"type": "string"},
                    "protocol": {"type": "string", "enum": ["lite", "standard"]},
                    "protocol_config": {"type": "object"},
                    "api_key": {"type": "string"},
                    "max_calls_per_day": {"type": "integer"},
                    "timeout_seconds": {"type": "integer"},
                    "is_active": {"type": "boolean"},
                },
                "additionalProperties": False,
            },
            is_concurrency_safe=False,
        ))
    if "a2a_peer_delete" in enabled:
        tools.append(FunctionTool(
            _delete,
            name="a2a_peer_delete",
            description="删除 A2A 伙伴。",
            input_schema={
                "type": "object",
                "properties": {
                    "peer_id": {"type": "string"},
                    "name": {"type": "string"},
                },
                "additionalProperties": False,
            },
            is_concurrency_safe=False,
        ))
    if not tools:
        return []
    return [ToolGroup(name="a2a_config", description="AI A2A 伙伴配置", tools=tools)]


__all__ = ["build_credential_group", "build_automation_group", "build_a2a_config_group"]
