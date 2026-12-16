"""Agent 文件访问范围：个人自控 + 共享目录收缩 + 可访问目录计算。

访问边界：
- 只属于自己的文件夹（工作区、个人文件夹）由本人完全控制读写开关，默认读写；
- 其他文件夹（部门、公司、系统）由管理员配置读写上限，个人只能在此范围内收缩；
- 其他用户目录、公司根目录之外的任意路径始终拒绝，不提供开关。

个人设置复用 ``user_tool_configs.category='file_access'``，``use_default=True`` 表示
跟随管理员默认；``config_data`` 保存各目录类别的 ``{"read": bool, "write": bool}``。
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
)
from app.services.config.meta import CONFIG_BY_KEY

USER_CONFIG_CATEGORY = "file_access"

CATEGORY_SPECS: tuple[dict[str, Any], ...] = (
    {
        "key": "workspace",
        "label": "个人工作区",
        "description": "仅属于当前用户的工作区，个人可完全控制读写开关",
        "owned": True,
        "config_read": None,
        "config_write": None,
        "default_read": True,
        "default_write": True,
    },
    {
        "key": "personal",
        "label": "个人文件夹",
        "description": "仅属于当前用户的个人数据目录（记忆、附件、技能等），个人可完全控制读写开关",
        "owned": True,
        "config_read": "security.file_access_personal",
        "config_write": "security.file_access_personal_write",
        "default_read": True,
        "default_write": True,
    },
    {
        "key": "department",
        "label": "部门文件夹",
        "description": "当前用户所属部门的共享文件夹，个人只能在管理员允许范围内收缩",
        "owned": False,
        "config_read": "security.file_access_department",
        "config_write": "security.file_access_department_write",
        "default_read": True,
        "default_write": True,
    },
    {
        "key": "company",
        "label": "公司文件夹",
        "description": "当前用户所属公司的共享文件夹，个人只能在管理员允许范围内收缩",
        "owned": False,
        "config_read": "security.file_access_company",
        "config_write": "security.file_access_company_write",
        "default_read": True,
        "default_write": True,
    },
    {
        "key": "system",
        "label": "系统文件夹（全系统）",
        "description": "服务器系统上的所有文件夹与文件（系统根目录 /，不受项目目录限制）；高敏感，由管理员设置读写上限，个人只能收缩",
        "owned": False,
        "config_read": "security.file_access_system",
        "config_write": "security.file_access_system_write",
        "default_read": False,
        "default_write": False,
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


def _parse_pair(raw: Any, default_read: bool = True, default_write: bool = True) -> dict[str, bool]:
    """解析目录读写设置；兼容旧版布尔值与新版 {read, write} 对象。"""
    if isinstance(raw, bool):
        return {"read": raw, "write": raw}
    if isinstance(raw, dict):
        return {
            "read": _parse_bool(raw.get("read"), default_read),
            "write": _parse_bool(raw.get("write"), default_write),
        }
    return {"read": default_read, "write": default_write}


def _inside(path: str, root: str) -> bool:
    """realpath 判断 path 是否位于 root 子树内（防符号链接逃逸）。"""
    try:
        target = os.path.realpath(os.path.abspath(path))
        base = os.path.realpath(os.path.abspath(root))
    except OSError:
        return False
    prefix = base if base.endswith(os.sep) else base + os.sep
    return target == base or target.startswith(prefix)


async def _admin_flag(
    session: AsyncSession, config_key: str, tenant_id: str | None, default_value: bool
) -> bool:
    """读取管理员配置：公司覆盖 > 全局配置 > 内置默认。"""
    default = bool(CONFIG_BY_KEY.get(config_key, {}).get("value", default_value))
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


async def _admin_pair(
    session: AsyncSession, spec: dict[str, Any], tenant_id: str | None
) -> dict[str, bool]:
    """返回某目录类别的管理员读取/写入上限（或自有目录默认值）。"""
    default_read = bool(spec.get("default_read", True))
    default_write = bool(spec.get("default_write", True))
    if not spec.get("config_read"):
        return {"read": default_read, "write": default_write}
    read = await _admin_flag(
        session, spec["config_read"], tenant_id, default_read
    )
    if spec.get("config_write"):
        write = await _admin_flag(
            session, spec["config_write"], tenant_id, default_write
        )
    else:
        write = read
    return {"read": read, "write": write}


async def _user_state(
    session: AsyncSession, user_id: str
) -> tuple[dict[str, dict[str, bool]], bool, UserToolConfig | None]:
    """读取个人文件访问设置：返回 (类别偏好字典, use_default, 记录)。"""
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
    prefs: dict[str, dict[str, bool]] = {}
    for key in CATEGORY_KEYS:
        if key not in raw:
            continue
        value = raw.get(key)
        if isinstance(value, bool):
            prefs[key] = {"read": value, "write": value}
        elif isinstance(value, dict):
            pair: dict[str, bool] = {}
            for field in ("read", "write"):
                if field in value:
                    pair[field] = _parse_bool(value[field], True)
            if pair:
                prefs[key] = pair
    return prefs, False, row


def _category_path(key: str, tenant_id: str | None, user: User) -> str:
    """返回目录类别对应的绝对路径；部门类别未归属部门时返回空串。"""
    if key == "workspace":
        return str(user_root(tenant_id, user.id) / "workspace")
    if key == "personal":
        return str(user_root(tenant_id, user.id))
    if key == "department":
        department_id = getattr(user, "department_id", None)
        return str(dept_dir(tenant_id, department_id)) if department_id else ""
    if key == "company":
        return str(company_dir(tenant_id))
    if key == "system":
        # 全系统任意路径（系统根目录），不受项目/租户目录边界限制
        return os.path.abspath(os.sep)
    return ""


async def async_file_access_view(params: dict) -> dict[str, Any]:
    """查看当前用户文件访问设置与可访问文件夹。

    参数：session / user
    """
    session: AsyncSession = params["session"]
    user: User = params["user"]
    tid = user.tenant_id
    root_boundary = str(tenant_root(tid))
    user_prefs, use_default, _row = await _user_state(session, user.id)
    workspace = _category_path("workspace", tid, user)

    categories: list[dict[str, Any]] = []
    folders: list[dict[str, Any]] = []
    for spec in CATEGORY_SPECS:
        key = spec["key"]
        owned = bool(spec.get("owned"))
        admin_pair = await _admin_pair(session, spec, tid)
        path = _category_path(key, tid, user)
        available = bool(path) and (key == "system" or _inside(path, root_boundary))
        pref = user_prefs.get(key) or {}
        if owned:
            # 只属于自己的文件夹：个人完全控制读写，管理员配置仅作默认值
            user_read = bool(pref.get("read", admin_pair["read"]))
            user_write = bool(pref.get("write", admin_pair["write"]))
            effective_read = bool(user_read and available)
            effective_write = bool(user_write and available)
            locked_read = False
            locked_write = False
        else:
            # 共享目录：管理员配置为上限，个人只能收缩
            user_read = bool(pref.get("read", True))
            user_write = bool(pref.get("write", True))
            effective_read = bool(admin_pair["read"] and user_read and available)
            effective_write = bool(admin_pair["write"] and user_write and available)
            locked_read = not admin_pair["read"]
            locked_write = not admin_pair["write"]

        reason = ""
        if not available:
            reason = "未加入部门" if key == "department" else "目录不可用"
        elif not effective_read and not effective_write:
            if not owned and not admin_pair["read"] and not admin_pair["write"]:
                reason = "管理员已关闭"
            elif owned or (admin_pair["read"] and admin_pair["write"]):
                reason = "个人已关闭"
            elif not admin_pair["read"]:
                reason = "管理员已关闭读取"
            else:
                reason = "管理员已关闭写入"
        elif not effective_read:
            reason = "已关闭读取"
        elif not effective_write:
            reason = "已关闭写入"

        if effective_read or effective_write:
            if effective_read and effective_write:
                access, access_label = "read_write", "读写"
            elif effective_read:
                access, access_label = "read_only", "只读"
            else:
                access, access_label = "write_only", "仅写"
            folders.append(
                {
                    "key": key,
                    "label": spec["label"],
                    "path": path,
                    "access": access,
                    "access_label": access_label,
                    "readable": effective_read,
                    "writable": effective_write,
                    "source": "owned" if owned else "admin",
                    "owned": owned,
                    "description": spec["description"],
                }
            )
        categories.append(
            {
                "key": key,
                "label": spec["label"],
                "description": spec["description"],
                "owned": owned,
                "config_key": spec.get("config_read") or "",
                "config_write_key": spec.get("config_write") or "",
                "admin_read": admin_pair["read"],
                "admin_write": admin_pair["write"],
                "admin_allowed": bool(admin_pair["read"]),
                "user_read": user_read,
                "user_write": user_write,
                "user_enabled": bool(user_read),
                "readable": effective_read,
                "writable": effective_write,
                "effective": bool(effective_read or effective_write),
                "available": available,
                "locked": bool(locked_read),
                "locked_read": bool(locked_read),
                "locked_write": bool(locked_write),
                "path": path,
                "reason": reason,
            }
        )
    return {
        "workspace": workspace,
        "user_root": str(user_root(tid, user.id)),
        "use_default": use_default,
        "admin_allowed": {
            item["key"]: item["admin_read"] for item in categories
        },
        "categories": categories,
        "folders": folders,
        "note": "只属于自己的文件夹（工作区、个人文件夹）可自行完全控制读写；部门/公司文件夹由管理员设置读写上限，个人只能继续关闭；系统文件夹代表服务器全部文件（/），默认关闭，开启后不受项目目录限制；未开启时其他用户目录与服务器路径一律拒绝。",
    }


def _requested_pair(raw: Any) -> tuple[bool | None, bool | None]:
    """解析请求中单个类别的开关：支持 bool 简写与 {read, write} 对象。"""
    if raw is None:
        return None, None
    if isinstance(raw, bool):
        return raw, raw
    if isinstance(raw, dict):
        read = raw.get("read")
        write = raw.get("write")
        if read is not None and not isinstance(read, bool):
            raise ApiError("read 必须是布尔值")
        if write is not None and not isinstance(write, bool):
            raise ApiError("write 必须是布尔值")
        return read, write
    raise ApiError("文件访问开关必须是布尔值或 {read, write} 对象")


async def async_save_user_file_access(params: dict) -> dict[str, Any]:
    """保存个人文件访问设置。

    - 自有目录（workspace/personal）：个人可完全控制读写；
    - 共享目录（department/company/system）：只能在管理员上限内收缩，越权开启返回 403。

    参数：session / user / data
    """
    session: AsyncSession = params["session"]
    user: User = params["user"]
    data: dict[str, Any] = params.get("data") or {}
    tid = user.tenant_id
    current_prefs, _use_default, _row = await _user_state(session, user.id)
    admin_pairs = {
        spec["key"]: await _admin_pair(session, spec, tid) for spec in CATEGORY_SPECS
    }
    # 只保存用户显式设置过的字段：未提交/未修改的字段继续跟随管理员默认或上限
    wanted: dict[str, dict[str, bool]] = {}
    for spec in CATEGORY_SPECS:
        key = spec["key"]
        owned = bool(spec.get("owned"))
        admin_pair = admin_pairs[key]
        pref = dict(current_prefs.get(key) or {})
        req_read, req_write = _requested_pair(data.get(key))
        if not owned:
            label = spec["label"]
            if req_read is True and not admin_pair["read"]:
                raise ApiError(f"管理员已关闭「{label}」读取权限，个人不能开启", code=403)
            if req_write is True and not admin_pair["write"]:
                raise ApiError(f"管理员已关闭「{label}」写入权限，个人不能开启", code=403)
        if req_read is not None:
            pref["read"] = req_read
        if req_write is not None:
            pref["write"] = req_write
        if pref:
            wanted[key] = {
                "read": bool(pref["read"]) if "read" in pref else None,
                "write": bool(pref["write"]) if "write" in pref else None,
            }
            wanted[key] = {k: v for k, v in wanted[key].items() if v is not None}

    is_default = not any(wanted.values())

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
    row.use_default = is_default
    row.config_data = "{}" if is_default else json.dumps(wanted, ensure_ascii=False)
    row.source = "ai" if str(params.get("source") or "") == "ai" else "user"
    await session.commit()
    return await async_file_access_view({"session": session, "user": user})


async def async_reset_user_file_access(params: dict) -> dict[str, Any]:
    """恢复个人文件访问设置为跟随管理员默认/上限。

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
    root_boundary = str(tenant_root(tid))
    workspace = str(params.get("workspace") or view["workspace"])
    # 自定义 workspace（如圆桌工作区）也必须落在公司边界内
    if not _inside(workspace, root_boundary):
        workspace = view["workspace"]
    os.makedirs(workspace, exist_ok=True)

    read_roots: list[str] = []
    write_roots: list[str] = []

    def add_root(bucket: list[str], path: str, allow_outside: bool = False) -> None:
        """去重加入目录根；除 system 全系统类别外必须在公司边界内。"""
        if not path:
            return
        if not allow_outside and not _inside(path, root_boundary):
            return
        real = os.path.realpath(os.path.abspath(path))
        if all(os.path.realpath(os.path.abspath(item)) != real for item in bucket):
            bucket.append(path)

    # 自定义圆桌工作区：仅当其对应目录（workspace 类别）开启读写时授权
    workspace_category = next(
        (item for item in view["categories"] if item["key"] == "workspace"), None
    )
    if workspace_category is not None:
        if workspace_category["readable"]:
            add_root(read_roots, workspace)
        if workspace_category["writable"]:
            add_root(write_roots, workspace)
    else:
        add_root(read_roots, workspace)
        add_root(write_roots, workspace)

    for item in view["folders"]:
        if item["key"] == "workspace":
            continue
        path = str(item.get("path") or "")
        if not path:
            continue
        if item["key"] == "system":
            # 系统文件夹即整个系统根目录；开启后不受公司/项目边界限制
            if item.get("readable"):
                add_root(read_roots, path, allow_outside=True)
            if item.get("writable"):
                add_root(write_roots, path, allow_outside=True)
            continue
        if item.get("readable") or item.get("writable"):
            try:
                os.makedirs(path, exist_ok=True)
            except OSError:
                continue
        if item.get("readable"):
            add_root(read_roots, path)
        if item.get("writable"):
            add_root(write_roots, path)

    return {
        "workspace": workspace,
        "read_roots": read_roots,
        "write_roots": write_roots,
        "folders": view["folders"],
        "categories": view["categories"],
        "note": view["note"],
    }
