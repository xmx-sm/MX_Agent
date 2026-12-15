"""公司（租户）级默认配置：列表 / 覆盖 / 重置。"""

import json
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import ApiError
from app.core.tenancy import tenant_overridable
from app.models import SystemConfig, TenantConfig
from app.services.config.meta import CONFIG_BY_KEY, CONFIG_DEFINITIONS, config_domain
from app.utils.mask import SENTINEL, mask_secret


def _validate(key: str, value: Any) -> Any:
    meta = CONFIG_BY_KEY.get(key, {})
    expected = meta.get("type", "string")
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
    return value


async def async_list_tenant_configs(params: dict) -> list[dict[str, Any]]:
    """列出可覆盖的业务默认项及其当前生效值。参数：session / tenant_id。"""
    session: AsyncSession = params["session"]
    tenant_id: str = params["tenant_id"]
    overrides = {
        row.key: row
        for row in (
            await session.execute(
                select(TenantConfig).where(TenantConfig.tenant_id == tenant_id)
            )
        ).scalars().all()
    }
    result = []
    for item in CONFIG_DEFINITIONS:
        key = item["key"]
        if not tenant_overridable(key):
            continue
        global_row = await session.get(SystemConfig, key)
        global_value = item["value"]
        if global_row is not None:
            try:
                global_value = json.loads(global_row.value)
            except (ValueError, TypeError):
                global_value = global_row.value
        ov = overrides.get(key)
        if ov is not None:
            try:
                effective = json.loads(ov.value)
            except (ValueError, TypeError):
                effective = ov.value
        else:
            effective = global_value
        secret = bool(item.get("secret"))
        result.append(
            {
                "key": key,
                "value": mask_secret(effective) if secret else effective,
                "global_value": mask_secret(global_value) if secret else global_value,
                "overridden": ov is not None,
                "label": item["label"],
                "description": item.get("description", ""),
                "value_type": item["type"],
                "group": item.get("group", "其他"),
                "domain": config_domain({"key": key}),
                "default": item["value"],
                "min": item.get("min"),
                "max": item.get("max"),
                "secret": secret,
                "updated_at": ov.updated_at.isoformat() if ov is not None and ov.updated_at else None,
            }
        )
    result.sort(key=lambda x: (x["group"], x["key"]))
    return result


async def async_update_tenant_config(params: dict) -> dict:
    """设置公司覆盖。参数：session / tenant_id / key / value / operator_id。"""
    session: AsyncSession = params["session"]
    tenant_id: str = params["tenant_id"]
    key: str = params["key"]
    value = params["value"]
    if not tenant_overridable(key):
        raise ApiError("该配置项不允许公司级覆盖", code=403)
    meta = CONFIG_BY_KEY.get(key)
    if meta is None:
        raise ApiError("配置项不存在", code=404)
    row = (
        await session.execute(
            select(TenantConfig).where(
                TenantConfig.tenant_id == tenant_id, TenantConfig.key == key
            )
        )
    ).scalar_one_or_none()
    if meta.get("secret") and value == SENTINEL:
        if row is None:
            raise ApiError("首次设置密钥不能为占位符")
        value = json.loads(row.value)
    value = _validate(key, value)
    if row is None:
        row = TenantConfig(tenant_id=tenant_id, key=key, value_type=meta["type"])
        session.add(row)
    row.value = json.dumps(value, ensure_ascii=False)
    row.value_type = meta["type"]
    row.updated_by = params.get("operator_id")
    await session.commit()
    if key.startswith("security.outbound_url_"):
        from app.services.access.security.url_policy import _invalidate_url_policy

        _invalidate_url_policy(tenant_id)
    return {"key": key, "overridden": True}


async def async_reset_tenant_config(params: dict) -> dict:
    """删除公司覆盖，回退全局默认。参数：session / tenant_id / key。"""
    session: AsyncSession = params["session"]
    row = (
        await session.execute(
            select(TenantConfig).where(
                TenantConfig.tenant_id == params["tenant_id"],
                TenantConfig.key == params["key"],
            )
        )
    ).scalar_one_or_none()
    if row is not None:
        await session.delete(row)
        await session.commit()
    if str(params["key"]).startswith("security.outbound_url_"):
        from app.services.access.security.url_policy import _invalidate_url_policy

        _invalidate_url_policy(params["tenant_id"])
    return {"key": params["key"], "overridden": False}