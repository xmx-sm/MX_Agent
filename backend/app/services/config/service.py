"""系统配置读写。

统一约定：服务层函数只接收一个字典参数，键名见各函数文档。
"""

import json
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import ApiError
from app.models import SystemConfig
from app.services.config.meta import CONFIG_BY_KEY, config_domain
from app.utils.mask import SENTINEL, mask_secret
from app.utils.runtime_config import invalidate_runtime_config


async def async_get_config(params: dict) -> Any:
    """读取配置。优先级：公司覆盖（业务默认键）> 全局 system_configs > 内置默认。

    参数：session / key / default
    """
    session: AsyncSession = params["session"]
    key: str = params["key"]
    default = params.get("default")

    from app.core.tenancy import current_tenant, tenant_overridable
    from app.models import TenantConfig

    tid = current_tenant()
    if tid and tenant_overridable(key):
        override = (
            await session.execute(
                select(TenantConfig).where(
                    TenantConfig.tenant_id == tid, TenantConfig.key == key
                )
            )
        ).scalar_one_or_none()
        if override is not None:
            try:
                return json.loads(override.value)
            except (ValueError, TypeError):
                return override.value

    row = await session.get(SystemConfig, key)
    if row is None:
        return default if default is not None else CONFIG_BY_KEY.get(key, {}).get("value", default)
    try:
        return json.loads(row.value)
    except (ValueError, TypeError):
        return row.value


async def async_list_configs(params: dict) -> list[dict[str, Any]]:
    """列出系统配置

    参数：session / domain（可选：system / agent）
    """
    session: AsyncSession = params["session"]
    domain = params.get("domain") or ""
    rows = (
        await session.execute(select(SystemConfig).order_by(SystemConfig.key))
    ).scalars().all()
    result = []
    for row in rows:
        if row.key.startswith("__meta."):
            continue
        if domain and config_domain({"key": row.key}) != domain:
            continue
        try:
            value = json.loads(row.value)
        except (ValueError, TypeError):
            value = row.value
        meta = CONFIG_BY_KEY.get(row.key, {})
        secret = bool(meta.get("secret"))
        display_value = mask_secret(value) if secret else value
        result.append(
            {
                "key": row.key,
                "value": display_value,
                "label": row.label,
                "description": row.description,
                "value_type": row.value_type,
                "group": meta.get("group", "其他"),
                "domain": config_domain({"key": row.key}),
                "default": meta.get("value"),
                "min": meta.get("min"),
                "max": meta.get("max"),
                "secret": secret,
                "updated_at": row.updated_at.isoformat() if row.updated_at else None,
            }
        )
    result.sort(key=lambda item: (item["group"], item["key"]))
    return result


async def async_update_config(params: dict) -> dict:
    """更新系统配置

    参数：session / key / value / operator_id
    """
    session: AsyncSession = params["session"]
    key: str = params["key"]
    value = params["value"]
    operator_id: str = params["operator_id"]

    row = await session.get(SystemConfig, key)
    if row is None:
        raise ApiError("配置项不存在", code=404)

    meta = CONFIG_BY_KEY.get(key, {})
    if meta.get("secret") and value == SENTINEL:
        value = json.loads(row.value)

    expected = row.value_type
    try:
        if expected == "bool":
            if not isinstance(value, bool):
                raise ValueError
        elif expected == "int":
            value = int(value)
        elif expected == "float":
            value = float(value)
        elif expected == "string":
            if not isinstance(value, str):
                raise ValueError
        elif expected == "json":
            json.dumps(value)
        else:
            raise ValueError
    except (ValueError, TypeError):
        raise ApiError(f"配置 {key} 的值类型应为 {expected}")

    if expected in ("int", "float"):
        if "min" in meta and value < meta["min"]:
            raise ApiError(f"配置 {key} 不能小于 {meta['min']}")
        if "max" in meta and value > meta["max"]:
            raise ApiError(f"配置 {key} 不能大于 {meta['max']}")
    if key == "security.outbound_url_mode":
        normalized_mode = str(value or "off").strip().lower()
        if normalized_mode not in ("off", "blacklist", "whitelist"):
            raise ApiError("出站 URL 访问策略只支持 off / blacklist / whitelist")
        value = normalized_mode

    row.value = json.dumps(value, ensure_ascii=False)
    row.updated_by = operator_id
    await session.commit()
    await session.refresh(row)
    invalidate_runtime_config()
    if key.startswith("security.outbound_url_"):
        from app.services.access.security.url_policy import async_refresh_url_policy

        await async_refresh_url_policy({"session": session, "force": True})
    display_value = mask_secret(value) if meta.get("secret") else value
    return {
        "key": row.key,
        "value": display_value,
        "label": row.label,
        "description": row.description,
        "value_type": row.value_type,
        "group": meta.get("group", "其他"),
        "domain": config_domain({"key": row.key}),
        "default": meta.get("value"),
        "min": meta.get("min"),
        "max": meta.get("max"),
        "secret": bool(meta.get("secret")),
    }


async def async_reset_config(params: dict) -> dict:
    """恢复系统配置默认值

    参数：session / key / operator_id
    """
    key: str = params["key"]
    meta = CONFIG_BY_KEY.get(key)
    if meta is None:
        raise ApiError("该配置项没有默认值可恢复", code=404)
    return await async_update_config(
        {
            "session": params["session"],
            "key": key,
            "value": meta["value"],
            "operator_id": params["operator_id"],
        }
    )
