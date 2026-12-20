# -*- coding: utf-8 -*-
"""独立运行时配置：纯字典 / 环境变量注入，不依赖 FastAPI 与 backend 配置。"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any, Dict


def _as_bool(value: Any, default: bool) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    return str(value).strip().lower() in ("1", "true", "yes", "on", "y")


def _as_int(value: Any, default: int, minimum: int = 1) -> int:
    if value is None or value == "":
        return default
    try:
        return max(minimum, int(value))
    except (TypeError, ValueError):
        return default


def _as_float(value: Any, default: float, minimum: float = 0.0) -> float:
    if value is None or value == "":
        return default
    try:
        return max(minimum, float(value))
    except (TypeError, ValueError):
        return default


@dataclass
class RuntimeConfig:
    """运行时配置。

    所有字段都可以通过 ``ScopeRuntime(config={...})`` 注入；未提供时读取
    ``SCOPE_RUNTIME_*`` 环境变量；再回退到安全默认值。
    """

    database_url: str = "sqlite:///scope_runtime.db"
    data_dir: str = ""
    max_turns: int = 12
    execution_timeout: float = 300.0
    step_timeout: float = 120.0
    tool_timeout: float = 30.0
    max_retries: int = 2
    retry_base_delay: float = 0.2
    retry_factor: float = 2.0
    retry_max_delay: float = 10.0
    max_concurrency: int = 4
    max_delegation_depth: int = 3
    max_subagents: int = 4
    auto_resume: bool = True
    scheduler_enabled: bool = True
    scheduler_interval: float = 0.5
    scheduler_max_concurrency: int = 4
    mask_sensitive_logs: bool = True
    default_allow_tools: bool = True
    model_provider: str = "openai"
    model_gateway_url: str = ""
    model_api_key: str = ""
    model_name: str = "gpt-4o-mini"
    model_timeout: float = 60.0
    extra: Dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, raw: Dict[str, Any] | None = None, *,
                  use_env: bool = True) -> "RuntimeConfig":
        raw = dict(raw or {})
        env = os.environ if use_env else {}

        def pick(key: str, env_key: str, default: Any) -> Any:
            if key in raw:
                return raw[key]
            if env_key in env:
                return env[env_key]
            return default

        known = {
            "database_url": pick("database_url", "SCOPE_RUNTIME_DATABASE_URL",
                                 os.environ.get("DATABASE_URL", "sqlite:///scope_runtime.db")
                                 if use_env else "sqlite:///scope_runtime.db"),
            "data_dir": pick("data_dir", "SCOPE_RUNTIME_DATA_DIR", ""),
            "max_turns": _as_int(pick("max_turns", "SCOPE_RUNTIME_MAX_TURNS", 12), 12),
            "execution_timeout": _as_float(
                pick("execution_timeout", "SCOPE_RUNTIME_EXECUTION_TIMEOUT", 300.0), 300.0),
            "step_timeout": _as_float(
                pick("step_timeout", "SCOPE_RUNTIME_STEP_TIMEOUT", 120.0), 120.0),
            "tool_timeout": _as_float(
                pick("tool_timeout", "SCOPE_RUNTIME_TOOL_TIMEOUT", 30.0), 30.0),
            "max_retries": _as_int(pick("max_retries", "SCOPE_RUNTIME_MAX_RETRIES", 2), 2, 0),
            "retry_base_delay": _as_float(
                pick("retry_base_delay", "SCOPE_RUNTIME_RETRY_BASE_DELAY", 0.2), 0.2),
            "retry_factor": _as_float(pick("retry_factor", "SCOPE_RUNTIME_RETRY_FACTOR", 2.0), 2.0),
            "retry_max_delay": _as_float(
                pick("retry_max_delay", "SCOPE_RUNTIME_RETRY_MAX_DELAY", 10.0), 10.0),
            "max_concurrency": _as_int(
                pick("max_concurrency", "SCOPE_RUNTIME_MAX_CONCURRENCY", 4), 4),
            "max_delegation_depth": _as_int(
                pick("max_delegation_depth", "SCOPE_RUNTIME_MAX_DELEGATION_DEPTH", 3), 3),
            "max_subagents": _as_int(
                pick("max_subagents", "SCOPE_RUNTIME_MAX_SUBAGENTS", 4), 4),
            "auto_resume": _as_bool(
                pick("auto_resume", "SCOPE_RUNTIME_AUTO_RESUME", True), True),
            "scheduler_enabled": _as_bool(
                pick("scheduler_enabled", "SCOPE_RUNTIME_SCHEDULER_ENABLED", True), True),
            "scheduler_interval": _as_float(
                pick("scheduler_interval", "SCOPE_RUNTIME_SCHEDULER_INTERVAL", 0.5), 0.5, 0.01),
            "scheduler_max_concurrency": _as_int(
                pick("scheduler_max_concurrency", "SCOPE_RUNTIME_SCHEDULER_CONCURRENCY", 4), 4),
            "mask_sensitive_logs": _as_bool(
                pick("mask_sensitive_logs", "SCOPE_RUNTIME_MASK_LOGS", True), True),
            "default_allow_tools": _as_bool(
                pick("default_allow_tools", "SCOPE_RUNTIME_DEFAULT_ALLOW_TOOLS", True), True),
            "model_provider": str(
                pick("model_provider", "SCOPE_RUNTIME_MODEL_PROVIDER", "openai")),
            "model_gateway_url": str(
                pick("model_gateway_url", "SCOPE_RUNTIME_MODEL_GATEWAY_URL",
                     os.environ.get("HUARJIA_MODEL_GATEWAY_URL", "") if use_env else "")),
            "model_api_key": str(
                pick("model_api_key", "SCOPE_RUNTIME_MODEL_API_KEY",
                     os.environ.get("HUARJIA_MODEL_GATEWAY_KEY", "") if use_env else "")),
            "model_name": str(
                pick("model_name", "SCOPE_RUNTIME_MODEL_NAME", "gpt-4o-mini")),
            "model_timeout": _as_float(
                pick("model_timeout", "SCOPE_RUNTIME_MODEL_TIMEOUT", 60.0), 60.0),
        }
        extra = {k: v for k, v in raw.items() if k not in known}
        base_url = raw.get("model_base_url") or raw.get("base_url")
        if not base_url and use_env:
            base_url = os.environ.get("SCOPE_RUNTIME_MODEL_BASE_URL", "")
        extra.setdefault("model_base_url", base_url or "")
        return cls(**known, extra=extra)

    def to_dict(self) -> Dict[str, Any]:
        data = dict(self.__dict__)
        extra = dict(data.pop("extra") or {})
        data.update(extra)
        return data

    def get(self, key: str, default: Any = None) -> Any:
        if key in self.__dict__ and key != "extra":
            return self.__dict__[key]
        return (self.extra or {}).get(key, default)


__all__ = ["RuntimeConfig"]
