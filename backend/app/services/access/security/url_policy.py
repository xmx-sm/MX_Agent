"""出站 URL 白名单/黑名单策略：从系统/公司配置同步到 scope.net_guard。"""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any

from sqlalchemy import select

from app.models import SystemConfig, TenantConfig

URL_POLICY_KEYS = (
    "security.outbound_url_mode",
    "security.outbound_url_whitelist",
    "security.outbound_url_blacklist",
)

_DEFAULTS = {
    "security.outbound_url_mode": "off",
    "security.outbound_url_whitelist": "",
    "security.outbound_url_blacklist": "",
}

_loaded: dict[str, float] = {}
_lock = asyncio.Lock()


def _net_guard_modules() -> list[Any]:
    """返回进程内可能存在的 net_guard 模块实例。

    后端通过 ``scope.common.net_guard`` 导入，Scope 工具通过顶层
    ``common.net_guard`` 导入，两者可能是不同模块对象，策略必须同时同步。
    """
    from app.services.agent.runtime.scope_bridge import ROOT, SCOPE_DIR  # noqa: F401

    modules: list[Any] = []
    from scope.common import net_guard as scoped_guard

    modules.append(scoped_guard)
    try:
        from common import net_guard as flat_guard

        if flat_guard is not scoped_guard:
            modules.append(flat_guard)
    except Exception:  # noqa: BLE001 - 框架路径异常时至少同步已导入实例
        pass
    return modules


def _apply_url_policy(mode: str, whitelist: Any, blacklist: Any) -> None:
    """把全局白/黑名单策略写入所有 net_guard 模块实例。"""
    normalized = str(mode or "off").strip().lower()
    for guard in _net_guard_modules():
        try:
            guard.set_url_policy(normalized, whitelist, blacklist)
        except ValueError:
            guard.set_url_policy("off", None, None)


def _apply_request_url_policy(
    mode: str, whitelist: Any, blacklist: Any
) -> None:
    """把某公司生效策略写入当前请求上下文（按租户隔离，不污染全局）。"""
    normalized = str(mode or "off").strip().lower()
    for guard in _net_guard_modules():
        try:
            guard.set_request_url_policy(normalized, whitelist, blacklist)
        except ValueError:
            guard.set_request_url_policy("off", None, None)


def _invalidate_url_policy(tenant_id: str | None = None) -> None:
    """失效策略缓存：tenant_id 为空时清空全部（全局配置变更）。"""
    if tenant_id is None:
        _loaded.clear()
    else:
        _loaded.pop(tenant_id, None)


def _decode_value(raw: str | None, default: Any) -> Any:
    """解析数据库中的 JSON 配置值，失败时原样返回。"""
    if raw is None:
        return default
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return raw


async def _read_effective_config(
    session: Any, key: str, tenant_id: str | None
) -> Any:
    """读取某租户生效配置：公司覆盖 > 全局 > 内置默认。"""
    if tenant_id:
        row = (
            await session.execute(
                select(TenantConfig).where(
                    TenantConfig.tenant_id == tenant_id,
                    TenantConfig.key == key,
                )
            )
        ).scalar_one_or_none()
        if row is not None:
            return _decode_value(row.value, _DEFAULTS[key])
    row = await session.get(SystemConfig, key)
    if row is not None:
        return _decode_value(row.value, _DEFAULTS[key])
    return _DEFAULTS[key]


async def async_refresh_url_policy(params: dict) -> None:
    """按 TTL 同步出站 URL 策略；force=True 立即重读。

    参数：session / tenant_id（可选，空=全局策略）/ force。
    """
    session = params["session"]
    tenant_id = params.get("tenant_id") or None
    force = bool(params.get("force"))
    cache_key = tenant_id or "__global__"
    now = time.monotonic()
    if not force and now - _loaded.get(cache_key, 0.0) < 2.0:
        return
    async with _lock:
        now = time.monotonic()
        if not force and now - _loaded.get(cache_key, 0.0) < 2.0:
            return
        mode = await _read_effective_config(
            session, "security.outbound_url_mode", tenant_id
        )
        whitelist = await _read_effective_config(
            session, "security.outbound_url_whitelist", tenant_id
        )
        blacklist = await _read_effective_config(
            session, "security.outbound_url_blacklist", tenant_id
        )
        if tenant_id:
            _apply_request_url_policy(str(mode or "off"), whitelist, blacklist)
        else:
            _invalidate_url_policy(None)
            _apply_url_policy(str(mode or "off"), whitelist, blacklist)
        _loaded[cache_key] = time.monotonic()
