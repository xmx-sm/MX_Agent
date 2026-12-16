"""用户工具连接配置：邮箱 / 数据库 / Embedding（支持多份命名凭证配置）。"""

import json
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import ApiError
from app.models import (
    SystemCredentialProfile,
    ToolCredentialProfile,
    User,
    UserSubagent,
    UserToolConfig,
)
from app.services.config.service import async_get_config
from app.utils.mask import SENTINEL, mask_secret

CATEGORIES = ("email", "db", "embedding")
SECRET_FIELDS = {"email": ("password",), "db": ("password",), "embedding": ("api_key",)}
CATEGORY_LABELS = {"email": "邮箱", "db": "数据库", "embedding": "Embedding"}


def _mask(category: str, config: dict) -> dict:
    """内部辅助函数：_mask。
    参数：category / config。
    """
    out = dict(config)
    for key in SECRET_FIELDS.get(category, ()):
        out[key] = mask_secret(out.get(key))
    return out


def _load_json(raw: str | None) -> dict:
    """解析 JSON 对象；非法返回空字典。"""
    try:
        data = json.loads(raw or "{}")
        return data if isinstance(data, dict) else {}
    except (TypeError, ValueError):
        return {}


async def _system_base_config(session: AsyncSession, category: str) -> dict[str, Any]:
    """内部辅助函数：_system_config。
    参数：session / category。
    """
    async def get(key: str, default: Any = ""):
        """读取系统配置。"""
        return await async_get_config({"session": session, "key": key, "default": default})

    if category == "email":
        return {
            "smtp_host": await get("mail.smtp.host", ""),
            "smtp_port": await get("mail.smtp.port", 465),
            "host_user": await get("mail.smtp.user", ""),
            "password": await get("mail.smtp.password", ""),
            "imap_host": await get("mail.imap.host", ""),
            "imap_port": await get("mail.imap.port", 993),
            "from_address": await get("mail.from_address", ""),
            "from_name": await get("mail.from_name", "Agent Scope"),
            "use_tls": await get("mail.use_tls", True),
        }
    if category == "embedding":
        return {
            "provider": await get("ai.embedding.provider", ""),
            "base_url": await get("ai.embedding.base_url", ""),
            "api_key": await get("ai.embedding.api_key", ""),
            "model": await get("ai.embedding.model", ""),
            "dimensions": await get("ai.embedding.dimensions", 0),
        }
    return {
        "db_type": await get("db.default_type", ""),
        "host": await get("db.default_host", ""),
        "port": await get("db.default_port", 0),
        "user": await get("db.default_user", ""),
        "password": await get("db.default_password", ""),
        "database": await get("db.default_database", ""),
        "path": await get("db.default_path", ""),
        "dir": await get("db.default_dir", ""),
        "allow_write": await get("db.allow_write", False),
    }


async def _get_system_profile_row(session: AsyncSession, profile_id: str | None):
    if not profile_id:
        return None
    return await session.get(SystemCredentialProfile, str(profile_id))


async def _get_system_default_profile(session: AsyncSession, category: str):
    return (
        await session.execute(
            select(SystemCredentialProfile)
            .where(
                SystemCredentialProfile.category == category,
                SystemCredentialProfile.is_default.is_(True),
            )
            .order_by(SystemCredentialProfile.updated_at.desc())
        )
    ).scalars().first()


async def _system_config(session: AsyncSession, category: str) -> dict[str, Any]:
    """系统默认有效配置：旧版单配置 + 系统默认证凭配置（若存在）覆盖。"""
    base = await _system_base_config(session, category)
    default = await _get_system_default_profile(session, category)
    if default is not None:
        base.update(_load_json(default.config_data))
    return base


async def _get_row(session: AsyncSession, user_id: str, category: str):
    """内部辅助函数：_get_row。
    参数：session / user_id / category。
    """
    return (
        await session.execute(
            select(UserToolConfig).where(
                UserToolConfig.user_id == user_id,
                UserToolConfig.category == category,
            )
        )
    ).scalar_one_or_none()


async def _get_profile_row(
    session: AsyncSession, user_id: str, profile_id: str | None
):
    """读取用户拥有的凭证配置行。"""
    if not profile_id:
        return None
    row = await session.get(ToolCredentialProfile, str(profile_id))
    if row is None or row.user_id != user_id:
        return None
    return row


def _merged(system: dict, category: str, config_data: str | None) -> dict:
    merged = dict(system)
    merged.update(_load_json(config_data))
    return merged


def _validate_config(category: str, config: dict, fallback: dict) -> dict:
    """校验并规范化某类别凭证配置。"""
    cleaned = dict(config or {})
    for field in SECRET_FIELDS.get(category, ()):
        if cleaned.get(field) == SENTINEL:
            cleaned[field] = fallback.get(field) or ""
    if category == "email":
        if not str(cleaned.get("smtp_host") or "").strip():
            raise ApiError("自定义邮箱配置必须填写 SMTP 服务器")
        if not str(cleaned.get("host_user") or "").strip():
            raise ApiError("自定义邮箱配置必须填写邮箱账号")
    elif category == "embedding":
        if not str(cleaned.get("provider") or "").strip():
            raise ApiError("自定义 Embedding 配置必须填写服务商")
        if not str(cleaned.get("model") or "").strip():
            raise ApiError("自定义 Embedding 配置必须填写模型")
    else:
        db_type = str(cleaned.get("db_type") or "").strip()
        if db_type not in ("postgresql", "mysql", "mongodb", "sqlite"):
            raise ApiError("数据库类型只支持 postgresql/mysql/mongodb/sqlite")
        if db_type == "sqlite":
            if not (cleaned.get("path") or cleaned.get("dir")):
                raise ApiError("SQLite 需要配置 path 或 dir")
        elif not str(cleaned.get("host") or "").strip():
            raise ApiError("自定义数据库配置必须填写主机")
    return cleaned


def _profile_public(row: ToolCredentialProfile, selected_id: str = "") -> dict:
    cfg = _load_json(row.config_data)
    return {
        "id": row.id,
        "category": row.category,
        "name": row.name,
        "description": row.description or "",
        "ai_readable": bool(getattr(row, "ai_readable", True)),
        "scope": getattr(row, "scope", "user") or "user",
        "created_by": getattr(row, "created_by", "") or "",
        "config": _mask(row.category, cfg),
        "source": row.source or "user",
        "is_default": bool(selected_id and row.id == selected_id),
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }


def _system_profile_public(row: SystemCredentialProfile) -> dict:
    cfg = _load_json(row.config_data)
    return {
        "id": row.id,
        "category": row.category,
        "name": row.name,
        "description": row.description or "",
        "ai_readable": bool(getattr(row, "ai_readable", True)),
        "scope": "system",
        "config": _mask(row.category, cfg),
        "source": row.source or "user",
        "is_default": bool(getattr(row, "is_default", False)),
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }


def _selected_profile_id(record: UserToolConfig | None) -> str:
    if record is None or record.use_default:
        return ""
    return record.profile_id or ""


async def async_effective(params: dict) -> dict[str, Any]:
    """合并系统默认与用户工具连接配置；可显式指定 profile_id（供子智能体等使用）。

    参数：session / user_id / category / profile_id（可选）
    """
    session: AsyncSession = params["session"]
    user_id: str = params["user_id"]
    category: str = params["category"]
    explicit_profile = params.get("profile_id")
    if explicit_profile:
        profile = await _get_profile_row(session, user_id, explicit_profile)
        if profile is not None:
            if profile.category != category:
                raise ApiError("凭证配置类别不匹配", code=400)
            system = await _system_config(session, category)
            return _merged(system, category, profile.config_data)
        sys_profile = await _get_system_profile_row(session, explicit_profile)
        if sys_profile is not None:
            if sys_profile.category != category:
                raise ApiError("凭证配置类别不匹配", code=400)
            base = await _system_base_config(session, category)
            return _merged(base, category, sys_profile.config_data)
        raise ApiError(f"凭证配置不存在或无权访问：{explicit_profile}", code=404)
    system = await _system_config(session, category)
    record = await _get_row(session, user_id, category)
    if record is None or record.use_default:
        return system
    if record.profile_id:
        profile = await _get_profile_row(session, user_id, record.profile_id)
        if profile is not None and profile.category == category:
            return _merged(system, category, profile.config_data)
        sys_profile = await _get_system_profile_row(session, record.profile_id)
        if sys_profile is not None and sys_profile.category == category:
            base = await _system_base_config(session, category)
            return _merged(base, category, sys_profile.config_data)
        return system
    return _merged(system, category, record.config_data)


async def async_view(params: dict) -> dict[str, Any]:
    """查看用户工具连接配置（含多份凭证配置列表）。

    参数：session / user_id / category
    """
    session: AsyncSession = params["session"]
    user_id: str = params["user_id"]
    category: str = params["category"]
    if category not in CATEGORIES:
        raise ApiError("未知工具配置类别")
    system = await _system_config(session, category)
    record = await _get_row(session, user_id, category)
    use_default = bool(record.use_default) if record else True
    selected_id = _selected_profile_id(record)
    legacy_cfg = _load_json(record.config_data) if record else {}
    profiles = await async_list_profiles(
        {"session": session, "user_id": user_id, "category": category}
    )
    effective = dict(system)
    selected = next((item for item in profiles if item["id"] == selected_id), None)
    sys_selected = None
    if use_default:
        pass
    elif selected is not None:
        # 重新从数据库读取明文用于 effective 脱敏
        row = await _get_profile_row(session, user_id, selected_id)
        effective = _merged(system, category, row.config_data if row else "{}")
    elif selected_id:
        sys_row = await _get_system_profile_row(session, selected_id)
        if sys_row is not None and sys_row.category == category:
            sys_selected = _system_profile_public(sys_row)
            base = await _system_base_config(session, category)
            effective = _merged(base, category, sys_row.config_data)
        else:
            effective.update(legacy_cfg)
    else:
        effective.update(legacy_cfg)
    system_profiles = await async_list_system_credential_profiles(
        {"session": session, "category": category}
    )
    return {
        "category": category,
        "use_default": use_default,
        "profile_id": selected_id,
        "profile_name": (selected or sys_selected or {}).get("name", ""),
        "profiles": profiles,
        "system_profiles": system_profiles,
        "source": (record.source if record is not None else "user"),
        "system": _mask(category, system),
        "user": _mask(category, legacy_cfg),
        "effective": _mask(category, effective),
    }


async def async_list_profiles(params: dict) -> list[dict]:
    """列出用户凭证配置（可按 category 过滤），标记当前默认选中项。

    参数：session / user_id / category（可选）
    """
    session: AsyncSession = params["session"]
    user_id: str = params["user_id"]
    category = str(params.get("category") or "").strip()
    stmt = select(ToolCredentialProfile).where(ToolCredentialProfile.user_id == user_id)
    if category:
        if category not in CATEGORIES:
            raise ApiError("未知工具配置类别")
        stmt = stmt.where(ToolCredentialProfile.category == category)
    rows = (
        await session.execute(
            stmt.order_by(ToolCredentialProfile.category, ToolCredentialProfile.created_at)
        )
    ).scalars().all()
    records = (
        await session.execute(
            select(UserToolConfig).where(UserToolConfig.user_id == user_id)
        )
    ).scalars().all()
    selected_map = {
        rec.category: _selected_profile_id(rec) for rec in records
    }
    return [
        _profile_public(row, selected_map.get(row.category, ""))
        for row in rows
    ]


async def async_save_profile(params: dict) -> dict:
    """新建/更新凭证配置；set_default=true 时同时设为当前默认。

    参数：session / user / data（id/category/name/config/source/set_default）
    """
    session: AsyncSession = params["session"]
    user: User = params["user"]
    data: dict = params.get("data") or {}
    category = str(data.get("category") or "").strip()
    if category not in CATEGORIES:
        raise ApiError("未知工具配置类别")
    name = str(data.get("name") or "").strip()
    if not name:
        raise ApiError("凭证配置名称不能为空")
    if len(name) > 100:
        raise ApiError("凭证配置名称不能超过 100 个字符")
    description = str(data.get("description") or "").strip()
    if len(description) > 500:
        raise ApiError("凭证配置备注不能超过 500 个字符")
    row = None
    if data.get("id"):
        row = await _get_profile_row(session, user.id, data.get("id"))
        if row is None:
            raise ApiError("凭证配置不存在", code=404)
        if row.category != category:
            raise ApiError("凭证配置类别不匹配", code=400)
    dup = (
        await session.execute(
            select(ToolCredentialProfile).where(
                ToolCredentialProfile.user_id == user.id,
                ToolCredentialProfile.category == category,
                ToolCredentialProfile.name == name,
            )
        )
    ).scalar_one_or_none()
    if dup is not None and (row is None or dup.id != row.id):
        raise ApiError(f"凭证配置「{name}」已存在")
    system = await _system_config(session, category)
    existing_cfg = _load_json(row.config_data) if row is not None else {}
    config = _validate_config(category, data.get("config") or {}, {**system, **existing_cfg})
    if row is None:
        row = ToolCredentialProfile(
            user_id=user.id,
            category=category,
            name=name,
            ai_readable=True,
            scope="user",
            created_by=user.id,
        )
        session.add(row)
    row.name = name
    row.description = description
    if data.get("ai_readable") is not None:
        row.ai_readable = bool(data.get("ai_readable"))
    row.config_data = json.dumps(config, ensure_ascii=False)
    row.source = "ai" if str(data.get("source") or "") == "ai" else "user"
    await session.flush()
    if data.get("set_default"):
        record = await _get_row(session, user.id, category)
        if record is None:
            record = UserToolConfig(
                user_id=user.id, category=category, use_default=False,
                profile_id=row.id, config_data="{}",
            )
            session.add(record)
        record.use_default = False
        record.profile_id = row.id
        record.source = row.source
    await session.commit()
    await session.refresh(row)
    record = await _get_row(session, user.id, category)
    return _profile_public(row, _selected_profile_id(record))


async def async_delete_profile(params: dict) -> dict:
    """删除凭证配置；若为当前默认则回退系统默认。

    参数：session / user / profile_id
    """
    session: AsyncSession = params["session"]
    user: User = params["user"]
    profile_id = str(params.get("profile_id") or "")
    row = await _get_profile_row(session, user.id, profile_id)
    if row is None:
        raise ApiError("凭证配置不存在", code=404)
    category = row.category
    record = await _get_row(session, user.id, category)
    if record is not None and record.profile_id == profile_id:
        record.use_default = True
        record.profile_id = ""
    # 清理子智能体对该凭证配置的引用
    sub_rows = (
        await session.execute(
            select(UserSubagent).where(UserSubagent.user_id == user.id)
        )
    ).scalars().all()
    for sub in sub_rows:
        raw = _load_json(sub.credential_profile_ids)
        if raw.get(category) == profile_id:
            raw.pop(category, None)
            sub.credential_profile_ids = json.dumps(raw, ensure_ascii=False)
    await session.delete(row)
    await session.commit()
    return {"id": profile_id, "deleted": True}


async def async_select_profile(params: dict) -> dict:
    """选择当前默认凭证配置；profile_id 为空表示跟随系统默认。

    参数：session / user / category / profile_id
    """
    session: AsyncSession = params["session"]
    user: User = params["user"]
    category = str(params.get("category") or "").strip()
    if category not in CATEGORIES:
        raise ApiError("未知工具配置类别")
    profile_id = str(params.get("profile_id") or "").strip()
    record = await _get_row(session, user.id, category)
    if record is None:
        record = UserToolConfig(
            user_id=user.id, category=category, use_default=True,
            profile_id="", config_data="{}",
        )
        session.add(record)
    if not profile_id:
        record.use_default = True
        record.profile_id = ""
    else:
        profile = await _get_profile_row(session, user.id, profile_id)
        if profile is not None:
            if profile.category != category:
                raise ApiError("凭证配置不存在", code=404)
            selected_id = profile.id
        else:
            sys_profile = await _get_system_profile_row(session, profile_id)
            if sys_profile is None or sys_profile.category != category:
                raise ApiError("凭证配置不存在", code=404)
            selected_id = sys_profile.id
        record.use_default = False
        record.profile_id = selected_id
    record.source = "user"
    await session.commit()
    return await async_view(
        {"session": session, "user_id": user.id, "category": category}
    )


async def async_save(params: dict) -> dict[str, Any]:
    """保存用户工具连接配置（兼容旧接口；支持通过 profile_id 选择已有凭证配置）

    参数：session / user / category / data
    """
    session: AsyncSession = params["session"]
    user: User = params["user"]
    category: str = params["category"]
    data: dict = params["data"]
    if category not in CATEGORIES:
        raise ApiError("未知工具配置类别")

    record = await _get_row(session, user.id, category)
    if record is None:
        record = UserToolConfig(user_id=user.id, category=category, use_default=True,
                                config_data="{}")
        session.add(record)

    use_default = bool(data.get("use_default", True))
    if "profile_id" in data and data.get("profile_id") is not None:
        profile_id = str(data.get("profile_id") or "").strip()
        if use_default or not profile_id:
            record.use_default = True
            record.profile_id = ""
        else:
            profile = await _get_profile_row(session, user.id, profile_id)
            if profile is not None:
                if profile.category != category:
                    raise ApiError("凭证配置不存在", code=404)
                selected_id = profile.id
            else:
                sys_profile = await _get_system_profile_row(session, profile_id)
                if sys_profile is None or sys_profile.category != category:
                    raise ApiError("凭证配置不存在", code=404)
                selected_id = sys_profile.id
            record.use_default = False
            record.profile_id = selected_id
        record.source = "ai" if str(data.get("source") or "") == "ai" else "user"
        await session.commit()
        return await async_view(
            {"session": session, "user_id": user.id, "category": category}
        )

    record.use_default = use_default
    record.profile_id = ""
    if not use_default:
        system = await _system_config(session, category)
        current = _load_json(record.config_data)
        config = _validate_config(category, data.get("config") or {}, {**system, **current})
        record.config_data = json.dumps(config, ensure_ascii=False)
    record.source = "ai" if str(data.get("source") or "") == "ai" else "user"
    await session.commit()
    return await async_view(
        {"session": session, "user_id": user.id, "category": category}
    )


async def async_reset(params: dict) -> dict[str, Any]:
    """恢复工具连接系统默认

    参数：session / user / category
    """
    session: AsyncSession = params["session"]
    user: User = params["user"]
    category: str = params["category"]
    record = await _get_row(session, user.id, category)
    if record is not None:
        record.use_default = True
        record.profile_id = ""
        record.source = "ai" if str(params.get("source") or "") == "ai" else "user"
        await session.commit()
    return await async_view(
        {"session": session, "user_id": user.id, "category": category}
    )


async def async_test_email(params: dict) -> dict:
    """测试邮箱连接

    参数：session / user_id / profile_id（可选）
    """
    import aiosmtplib

    session: AsyncSession = params["session"]
    cfg = await async_effective(
        {
            "session": session,
            "user_id": params["user_id"],
            "category": "email",
            "profile_id": params.get("profile_id"),
        }
    )
    host = str(cfg.get("smtp_host") or "").strip()
    if not host:
        raise ApiError("请先配置 SMTP 服务器")
    port = int(cfg.get("smtp_port") or 465)
    user = str(cfg.get("host_user") or "").strip()
    password = str(cfg.get("password") or "")
    use_tls = bool(cfg.get("use_tls", True))
    try:
        smtp = aiosmtplib.SMTP(
            hostname=host,
            port=port,
            timeout=10,
            use_tls=(use_tls and port == 465),
            start_tls=(use_tls and port != 465),
        )
        await smtp.connect()
        if user:
            await smtp.login(user, password)
        await smtp.quit()
    except Exception as exc:  # noqa: BLE001
        raise ApiError(f"邮箱连接失败：{exc}")
    return {"connected": True, "host": host, "port": port}


async def async_test_db(params: dict) -> dict:
    """测试数据库连接

    参数：session / user_id / profile_id（可选）
    """
    from app.services.agent.runtime.scope_bridge import SCOPE_DIR  # noqa: F401
    from scope.tools.db.main_db import async_db_tools

    session: AsyncSession = params["session"]
    cfg = await async_effective(
        {
            "session": session,
            "user_id": params["user_id"],
            "category": "db",
            "profile_id": params.get("profile_id"),
        }
    )
    db_config = {
        key: cfg.get(key)
        for key in ("db_type", "host", "port", "user", "password", "database", "path", "dir")
        if cfg.get(key) not in (None, "")
    }
    if not db_config.get("db_type"):
        raise ApiError("请先配置数据库类型")
    result = await async_db_tools(
        {"function": "list_databases", "db_config": db_config}
    )
    if result.get("code") != 200:
        raise ApiError(result.get("message") or "数据库连接失败")
    return {"connected": True, "databases": result.get("data")}


async def async_list_system_credential_profiles(params: dict) -> list[dict]:
    """列出系统级默认凭证配置（超管管理）；可按 category 过滤。

    参数：session / category（可选）
    """
    session: AsyncSession = params["session"]
    category = str(params.get("category") or "").strip()
    stmt = select(SystemCredentialProfile)
    if category:
        if category not in CATEGORIES:
            raise ApiError("未知工具配置类别")
        stmt = stmt.where(SystemCredentialProfile.category == category)
    rows = (
        await session.execute(
            stmt.order_by(SystemCredentialProfile.category, SystemCredentialProfile.created_at)
        )
    ).scalars().all()
    return [_system_profile_public(row) for row in rows]


async def async_save_system_credential_profile(params: dict) -> dict:
    """新建/更新系统级默认凭证配置；is_default=true 时设为该类别系统默认。

    参数：session / data（id/category/name/description/ai_readable/config/is_default）
    """
    session: AsyncSession = params["session"]
    data: dict = params.get("data") or {}
    category = str(data.get("category") or "").strip()
    if category not in CATEGORIES:
        raise ApiError("未知工具配置类别")
    name = str(data.get("name") or "").strip()
    if not name:
        raise ApiError("凭证配置名称不能为空")
    if len(name) > 100:
        raise ApiError("凭证配置名称不能超过 100 个字符")
    description = str(data.get("description") or "").strip()
    if len(description) > 500:
        raise ApiError("凭证配置备注不能超过 500 个字符")
    row = None
    if data.get("id"):
        row = await session.get(SystemCredentialProfile, str(data.get("id")))
        if row is None:
            raise ApiError("系统凭证配置不存在", code=404)
        if row.category != category:
            raise ApiError("凭证配置类别不匹配", code=400)
    dup = (
        await session.execute(
            select(SystemCredentialProfile).where(
                SystemCredentialProfile.category == category,
                SystemCredentialProfile.name == name,
            )
        )
    ).scalar_one_or_none()
    if dup is not None and (row is None or dup.id != row.id):
        raise ApiError(f"系统凭证配置「{name}」已存在")
    base = await _system_base_config(session, category)
    existing_cfg = _load_json(row.config_data) if row is not None else {}
    config = _validate_config(category, data.get("config") or {}, {**base, **existing_cfg})
    if row is None:
        row = SystemCredentialProfile(
            category=category, name=name, ai_readable=True, is_default=False
        )
        session.add(row)
    row.name = name
    row.description = description
    if data.get("ai_readable") is not None:
        row.ai_readable = bool(data.get("ai_readable"))
    row.config_data = json.dumps(config, ensure_ascii=False)
    row.source = "ai" if str(data.get("source") or "") == "ai" else "user"
    if data.get("is_default") is True:
        others = (
            await session.execute(
                select(SystemCredentialProfile).where(
                    SystemCredentialProfile.category == category,
                    SystemCredentialProfile.is_default.is_(True),
                )
            )
        ).scalars().all()
        for item in others:
            if item is not row:
                item.is_default = False
        row.is_default = True
    elif data.get("is_default") is False and row is not None:
        row.is_default = False
    await session.commit()
    await session.refresh(row)
    return _system_profile_public(row)


async def async_delete_system_credential_profile(params: dict) -> dict:
    """删除系统级默认凭证配置。参数：session / profile_id"""
    session: AsyncSession = params["session"]
    profile_id = str(params.get("profile_id") or "")
    row = await session.get(SystemCredentialProfile, profile_id)
    if row is None:
        raise ApiError("系统凭证配置不存在", code=404)
    await session.delete(row)
    await session.commit()
    return {"id": profile_id, "deleted": True}


async def async_list_available_profiles(params: dict) -> list[dict]:
    """列出 AI 可读取/选择的凭证配置：系统默认配置 + 用户自己的配置。

    参数：session / user_id / category
    """
    session: AsyncSession = params["session"]
    user_id = str(params.get("user_id") or "")
    category = str(params.get("category") or "")
    if category not in CATEGORIES:
        raise ApiError("未知工具配置类别")
    record = await _get_row(session, user_id, category)
    use_default = record is None or bool(record.use_default)
    selected_id = _selected_profile_id(record)
    system_profiles = await async_list_system_credential_profiles(
        {"session": session, "category": category}
    )
    for item in system_profiles:
        item["is_default"] = bool(
            (use_default and item.get("is_default"))
            or (not use_default and item.get("id") == selected_id)
        )
    user_profiles = await async_list_profiles(
        {"session": session, "user_id": user_id, "category": category}
    )
    return system_profiles + user_profiles


async def async_list_assigned_profiles(params: dict) -> list[dict]:
    """上级查看自己为下级配置的凭证（不包含下级自己的私有凭证）。

    参数：session / viewer / target / category（可选）
    """
    session: AsyncSession = params["session"]
    viewer: User = params["viewer"]
    target: User = params["target"]
    category = str(params.get("category") or "").strip()
    stmt = select(ToolCredentialProfile).where(
        ToolCredentialProfile.user_id == target.id,
        ToolCredentialProfile.scope == "assigned",
        ToolCredentialProfile.created_by == viewer.id,
    )
    if category:
        if category not in CATEGORIES:
            raise ApiError("未知工具配置类别")
        stmt = stmt.where(ToolCredentialProfile.category == category)
    rows = (
        await session.execute(
            stmt.order_by(ToolCredentialProfile.category, ToolCredentialProfile.created_at)
        )
    ).scalars().all()
    records = (
        await session.execute(
            select(UserToolConfig).where(UserToolConfig.user_id == target.id)
        )
    ).scalars().all()
    selected_map = {rec.category: _selected_profile_id(rec) for rec in records}
    return [_profile_public(row, selected_map.get(row.category, "")) for row in rows]


async def async_save_assigned_profile(params: dict) -> dict:
    """上级为下级新建/更新凭证配置（scope=assigned，created_by=viewer）。

    参数：session / viewer / target / data
    """
    session: AsyncSession = params["session"]
    viewer: User = params["viewer"]
    target: User = params["target"]
    data: dict = params.get("data") or {}
    category = str(data.get("category") or "").strip()
    if category not in CATEGORIES:
        raise ApiError("未知工具配置类别")
    name = str(data.get("name") or "").strip()
    if not name:
        raise ApiError("凭证配置名称不能为空")
    if len(name) > 100:
        raise ApiError("凭证配置名称不能超过 100 个字符")
    description = str(data.get("description") or "").strip()
    if len(description) > 500:
        raise ApiError("凭证配置备注不能超过 500 个字符")
    row = None
    if data.get("id"):
        row = await session.get(ToolCredentialProfile, str(data.get("id")))
        if (
            row is None
            or row.user_id != target.id
            or row.scope != "assigned"
            or row.created_by != viewer.id
        ):
            raise ApiError("凭证配置不存在或无权管理", code=404)
        if row.category != category:
            raise ApiError("凭证配置类别不匹配", code=400)
    dup = (
        await session.execute(
            select(ToolCredentialProfile).where(
                ToolCredentialProfile.user_id == target.id,
                ToolCredentialProfile.category == category,
                ToolCredentialProfile.name == name,
            )
        )
    ).scalar_one_or_none()
    if dup is not None and (row is None or dup.id != row.id):
        raise ApiError(f"该用户已存在同名凭证配置「{name}」")
    base = await _system_config(session, category)
    existing_cfg = _load_json(row.config_data) if row is not None else {}
    config = _validate_config(category, data.get("config") or {}, {**base, **existing_cfg})
    if row is None:
        row = ToolCredentialProfile(
            user_id=target.id,
            category=category,
            name=name,
            scope="assigned",
            created_by=viewer.id,
            ai_readable=True,
        )
        session.add(row)
    row.name = name
    row.description = description
    if data.get("ai_readable") is not None:
        row.ai_readable = bool(data.get("ai_readable"))
    row.config_data = json.dumps(config, ensure_ascii=False)
    row.source = "leader"
    await session.commit()
    await session.refresh(row)
    record = await _get_row(session, target.id, category)
    return _profile_public(row, _selected_profile_id(record))


async def async_delete_assigned_profile(params: dict) -> dict:
    """上级删除自己为下级创建的凭证配置。参数：session / viewer / target / profile_id"""
    session: AsyncSession = params["session"]
    viewer: User = params["viewer"]
    target: User = params["target"]
    profile_id = str(params.get("profile_id") or "")
    row = await session.get(ToolCredentialProfile, profile_id)
    if (
        row is None
        or row.user_id != target.id
        or row.scope != "assigned"
        or row.created_by != viewer.id
    ):
        raise ApiError("凭证配置不存在或无权管理", code=404)
    category = row.category
    record = await _get_row(session, target.id, category)
    if record is not None and record.profile_id == profile_id:
        record.use_default = True
        record.profile_id = ""
    sub_rows = (
        await session.execute(
            select(UserSubagent).where(UserSubagent.user_id == target.id)
        )
    ).scalars().all()
    for sub in sub_rows:
        raw = _load_json(sub.credential_profile_ids)
        if raw.get(category) == profile_id:
            raw.pop(category, None)
            sub.credential_profile_ids = json.dumps(raw, ensure_ascii=False)
    await session.delete(row)
    await session.commit()
    return {"id": profile_id, "deleted": True}


__all__ = [
    "CATEGORIES",
    "SECRET_FIELDS",
    "async_effective",
    "async_view",
    "async_list_profiles",
    "async_list_available_profiles",
    "async_save_profile",
    "async_delete_profile",
    "async_select_profile",
    "async_list_system_credential_profiles",
    "async_save_system_credential_profile",
    "async_delete_system_credential_profile",
    "async_list_assigned_profiles",
    "async_save_assigned_profile",
    "async_delete_assigned_profile",
    "async_save",
    "async_reset",
    "async_test_email",
    "async_test_db",
]
