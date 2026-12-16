"""Agent 文件访问范围：管理员默认 + 个人收窄 + 可访问目录计算。

访问边界：
- 个人工作区始终可读写；
- 个人文件夹（当前用户工作区之外的个人数据目录）只读，可由管理员/个人开关；
- 部门文件夹（当前用户所属部门）与公司文件夹（当前用户所属公司）可读写，
  可由管理员/个人开关；
- 其他用户目录、公司根目录之外的任意路径始终拒绝，不提供开关。

权限优先级：个人设置只能在超管/公司默认允许的范围内继续收窄，不能自行放开。
"""

from __future__ import annotations

import json
import os
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import ApiError
from app.models import SystemConfig, TenantConfig, User, UserToolConfig
from app.services.agent.runtime.scope_bridge import (
    company_dir,
    dept_dir,
    tenant_root,
    user_root,
    user_workspace,
)
from app.services.config.meta import CONFIG_BY_KEY

USER_CONFIG_CATEGORY = "file_access"

CATEGORY_SPECS: tuple[dict[str, Any], ...] = (
    {
        "key": "personal",
        "label": "个人文件夹",
        "description": "当前用户工作区之外的个人数据目录（记忆、附件、技能等），只读",
        "config_key": "security.file_access_personal",
        "writable": False,
    },
    {
        "key": "department",
        "label": "部门文件夹",
        "description": "当前用户所属部门的共享文件夹，可读写；未加入部门时不生效",
        "config_key": "security.file_access_department",
        "writable": True,
    },
    {
        "key": "company",
        "label": "公司文件夹",
        "description": "当前用户所属公司的共享文件夹，可读写",
        "config_key": "security.file_access_company",
        "writable": True,
    },
)
CATEGORY_BY_KEY = {item["key"]: item for item in CATEGORY_SPECS}
CATEGORY_KEYS = tuple(item["key"] for item in CATEGORY_SPECS)


def _parse_bool(raw: Any, default: bool) -> bool:
    """把配置值/JSON 字符串解析为布尔值。"""
    if isinstance(raw, bool):
        return raw
    if raw in (None, ""):
        return default
    if isinstance(raw, str):
        text = raw.strip().lower()
        if text in ("true", "1", "yes", "on"):
            return True
        if text in ("false", "0", "no", "off"):
            return False
        try:
            return bool(json.loads(raw))
        except (TypeError, ValueError):
            return default
    return bool(raw)


def _inside(path: str, root: str) -> bool:
    """realpath 判断 path 是否位于 root 子树内（防符号链接逃逸）。"""
    try:
        target = os.path.realpath(os.path.abspath(path))
        base = os.path.realpath(os.path.abspath(root))
    except OSError:
        return False
    return target == base or target.startswith(base + os.sep)


async def _admin_flag(
    session: AsyncSession, config_key: str, tenant_id: str | None
) -> bool:
    """读取管理员允许值：公司覆盖 > 全局配置 > 内置默认。"""
    default = bool(CONFIG_BY_KEY.get(config_key, {}).get("value", True))
    if tenant_id:
        override = (
            await session.execute(
                select(TenantConfig).where(
                    TenantConfig.tenant_id == tenant_id,
                    TenantConfig.key == config_key,
                )
            )
        ).scalar_one_or_none()
        if override is not None:
            try:
                raw = json.loads(override.value)
            except (TypeError, ValueError):
                raw = override.value
            return _parse_bool(raw, default)
    row = await session.get(SystemConfig, config_key)
    if row is not None:
        try:
            raw = json.loads(row.value)
        except (TypeError, ValueError):
            raw = row.value
        return _parse_bool(raw, default)
    return default


async def _user_state(
    session: AsyncSession, user_id: str
) -> tuple[dict[str, bool], bool, UserToolConfig | None]:
    """读取个人文件访问设置：返回 (偏好字典, use_default, 记录)。"""
    row = (
        await session.execute(
            select(UserToolConfig).where(
                UserToolConfig.user_id == user_id,
                UserToolConfig.category == USER_CONFIG_CATEGORY,
            )
        )
    ).scalar_one_or_none()
    if row is None or row.use_default:
        return {}, True, row
    try:
        raw = json.loads(row.config_data or "{}")
    except (TypeError, ValueError):
        raw = {}
    if not isinstance(raw, dict):
        raw = {}
    prefs = {
        key: _parse_bool(raw.get(key), True)
        for key in CATEGORY_KEYS
        if key in raw
    }
    return prefs, False, row


def _category_path(key: str, tenant_id: str | None, user: User) -> str:
    """返回目录类别对应的绝对路径；部门类别未归属部门时返回空串。"""
    if key == "personal":
        return str(user_root(tenant_id, user.id))
    if key == "department":
        department_id = getattr(user, "department_id", None)
        return str(dept_dir(tenant_id, department_id)) if department_id else ""
    if key == "company":
        return str(company_dir(tenant_id))
    return ""


async def async_file_access_view(params: dict) -> dict[str, Any]:
    """查看当前用户文件访问设置与可访问文件夹。

    参数：session / user
    """
    session: AsyncSession = params["session"]
    user: User = params["user"]
    tid = user.tenant_id
    workspace = user_workspace({"user_id": user.id, "tenant_id": tid})
    root_boundary = str(tenant_root(tid))
    user_prefs, use_default, _row = await _user_state(session, user.id)

    categories: list[dict[str, Any]] = []
    folders: list[dict[str, Any]] = [
        {
            "key": "workspace",
            "label": "个人工作区",
            "path": workspace,
            "access": "read_write",
            "access_label": "读写",
            "readable": True,
            "writable": True,
            "source": "always",
            "description": "当前用户的个人工作区，始终可读写",
        }
    ]
    admin_flags: dict[str, bool] = {}
    for spec in CATEGORY_SPECS:
        key = spec["key"]
        admin_allowed = await _admin_flag(session, spec["config_key"], tid)
        admin_flags[key] = admin_allowed
        path = _category_path(key, tid, user)
        available = bool(path) and _inside(path, root_boundary)
        user_enabled = bool(user_prefs.get(key, True))
        effective = bool(admin_allowed and user_enabled and available)
        if effective and path:
            writable = bool(spec["writable"])
            folders.append(
                {
                    "key": key,
                    "label": spec["label"],
                    "path": path,
                    "access": "read_write" if writable else "read_only",
                    "access_label": "读写" if writable else "只读",
                    "readable": True,
                    "writable": writable,
                    "source": "user" if not use_default and key in user_prefs else "admin",
                    "description": spec["description"],
                }
            )
        reason = ""
        if not admin_allowed:
            reason = "管理员已关闭"
        elif not available:
            reason = "未加入部门" if key == "department" else "目录不可用"
        elif not user_enabled:
            reason = "个人已关闭"
        categories.append(
            {
                "key": key,
                "label": spec["label"],
                "description": spec["description"],
                "config_key": spec["config_key"],
                "admin_allowed": admin_allowed,
                "user_enabled": user_enabled,
                "effective": effective,
                "available": available,
                "locked": not admin_allowed,
                "path": path,
                "writable": bool(effective and spec["writable"]),
                "reason": reason,
            }
        )
    return {
        "workspace": workspace,
        "user_root": str(user_root(tid, user.id)),
        "use_default": use_default,
        "admin_allowed": admin_flags,
        "categories": categories,
        "folders": folders,
        "note": "Agent 只能访问个人工作区及管理员允许且个人未关闭的文件夹；其他用户目录与服务器路径一律拒绝。",
    }


async def async_save_user_file_access(params: dict) -> dict[str, Any]:
    """保存个人文件访问设置；只能收窄，不能突破管理员开关。

    参数：session / user / data
    """
    session: AsyncSession = params["session"]
    user: User = params["user"]
    data: dict[str, Any] = params.get("data") or {}
    tid = user.tenant_id
    current_prefs, _use_default, _row = await _user_state(session, user.id)
    admin_flags = {
        spec["key"]: await _admin_flag(session, spec["config_key"], tid)
        for spec in CATEGORY_SPECS
    }
    wanted: dict[str, bool] = {}
    for key in CATEGORY_KEYS:
        raw = data.get(key)
        if raw is None:
            # 未提交的类别保持现状；管理员已关闭的类别按关闭处理，避免误判为尝试放开
            wanted[key] = bool(current_prefs.get(key, True)) and admin_flags[key]
        else:
            if not isinstance(raw, bool):
                raise ApiError(f"{key} 必须是布尔值")
            wanted[key] = raw
    for key, enabled in wanted.items():
        if enabled and not admin_flags[key]:
            label = CATEGORY_BY_KEY[key]["label"]
            raise ApiError(
                f"管理员已关闭「{label}」访问权限，个人不能开启", code=403
            )

    row = (
        await session.execute(
            select(UserToolConfig).where(
                UserToolConfig.user_id == user.id,
                UserToolConfig.category == USER_CONFIG_CATEGORY,
            )
        )
    ).scalar_one_or_none()
    if row is None:
        row = UserToolConfig(
            user_id=user.id,
            category=USER_CONFIG_CATEGORY,
            use_default=True,
            config_data="{}",
        )
        session.add(row)
    all_enabled = all(wanted.values())
    row.use_default = all_enabled
    row.config_data = "{}" if all_enabled else json.dumps(
        wanted, ensure_ascii=False
    )
    row.source = "ai" if str(params.get("source") or "") == "ai" else "user"
    await session.commit()
    return await async_file_access_view({"session": session, "user": user})


async def async_reset_user_file_access(params: dict) -> dict[str, Any]:
    """恢复个人文件访问设置为跟随管理员默认。

    参数：session / user
    """
    session: AsyncSession = params["session"]
    user: User = params["user"]
    row = (
        await session.execute(
            select(UserToolConfig).where(
                UserToolConfig.user_id == user.id,
                UserToolConfig.category == USER_CONFIG_CATEGORY,
            )
        )
    ).scalar_one_or_none()
    if row is not None:
        row.use_default = True
        row.config_data = "{}"
        row.source = "user"
        await session.commit()
    return await async_file_access_view({"session": session, "user": user})


async def async_resolve_file_policy(params: dict) -> dict[str, Any]:
    """计算 Toolkit 使用的可读写目录与文件夹说明。

    参数：session / user / workspace（可选）
    """
    session: AsyncSession = params["session"]
    user: User = params["user"]
    tid = user.tenant_id
    view = await async_file_access_view({"session": session, "user": user})
    workspace = str(
        params.get("workspace")
        or view["workspace"]
        or user_workspace({"user_id": user.id, "tenant_id": tid})
    )
    root_boundary = str(tenant_root(tid))
    # 自定义 workspace（如圆桌工作区）也必须落在公司边界内
    if not _inside(workspace, root_boundary):
        workspace = user_workspace({"user_id": user.id, "tenant_id": tid})
    os.makedirs(workspace, exist_ok=True)

    read_roots: list[str] = []
    write_roots: list[str] = []

    def add_root(bucket: list[str], path: str) -> None:
        """去重加入目录根（确保在公司边界内）。"""
        if not path or not _inside(path, root_boundary):
            return
        real = os.path.realpath(os.path.abspath(path))
        if all(os.path.realpath(os.path.abspath(item)) != real for item in bucket):
            bucket.append(path)

    add_root(read_roots, workspace)
    add_root(write_roots, workspace)
    for item in view["folders"]:
        if item["key"] == "workspace":
            continue
        path = str(item.get("path") or "")
        if not path:
            continue
        try:
            os.makedirs(path, exist_ok=True)
        except OSError:
            continue
        add_root(read_roots, path)
        if item.get("writable"):
            add_root(write_roots, path)

    return {
        "workspace": workspace,
        "read_roots": read_roots,
        "write_roots": write_roots,
        "folders": view["folders"],
        "categories": view["categories"],
    }
