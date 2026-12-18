"""首次启动种子数据：默认账号、默认配置、角色权限。

幂等：已存在的记录不覆盖（重启不会改回默认值）。
"""

import json
import logging
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models import Menu, RolePermission, SystemConfig, Tenant, User
from app.models.account.identity import Identity
from app.core.permissions import DEFAULT_ROLE_PERMISSIONS, PERMISSIONS, ROLE_LABELS
from app.services.config.meta import CONFIG_DEFINITIONS
from app.core.security import hash_password

logger = logging.getLogger("seed")

def _seed_users() -> list[dict[str, Any]]:
    """首次启动账号：超级管理员可配置，演示账号可关闭。"""
    admin_username = (settings.seed_admin_username or "MX").strip()
    users: list[dict[str, Any]] = [
        {
            "username": admin_username,
            "nickname": (settings.seed_admin_nickname or admin_username).strip(),
            "role": "super_admin",
            "leader": None,
            "email": (settings.seed_admin_email or "").strip() or None,
        }
    ]
    if settings.seed_demo_users:
        users += [
            {"username": "张三", "nickname": "张三", "role": "admin", "leader": None,
             "email": "zhangsan@example.com"},
            {"username": "李四", "nickname": "李四", "role": "user", "leader": "张三",
             "email": "lisi@example.com"},
        ]
    return users

# 默认菜单：两级结构，parent_key 为空表示一级
SEED_MENUS: list[dict[str, Any]] = [
    {"key": "dashboard", "parent_key": None, "title": "工作台", "path": "/dashboard",
     "icon": "Grid", "permission": "dashboard", "super_only": False, "sort_order": 10},
    {"key": "group.agent", "parent_key": None, "title": "Agent", "path": "",
     "icon": "Cpu", "permission": None, "super_only": False, "sort_order": 15},
    {"key": "menu.chat", "parent_key": "group.agent", "title": "Agent 对话",
     "path": "/chat", "icon": "ChatDotRound", "permission": "ai.use",
     "super_only": False, "sort_order": 10},
    {"key": "menu.files", "parent_key": "group.agent", "title": "文件管理",
     "path": "/agent-files", "icon": "FolderOpened", "permission": "ai.use",
     "super_only": False, "sort_order": 15},
    {"key": "menu.my_tools", "parent_key": "group.agent", "title": "我的工具",
     "path": "/my-tools", "icon": "Tools", "permission": "ai.use",
     "super_only": False, "sort_order": 20},
    {"key": "menu.agent_settings", "parent_key": "group.agent", "title": "Agent 设置",
     "path": "/agent-settings", "icon": "Setting", "permission": "ai.use",
     "super_only": False, "sort_order": 30},
    {"key": "menu.tool_settings", "parent_key": "group.agent", "title": "工具配置",
     "path": "/tool-settings", "icon": "Tools", "permission": "ai.use",
     "super_only": False, "sort_order": 35},
    {"key": "menu.knowledge", "parent_key": "group.agent", "title": "知识库",
     "path": "/agent-knowledge", "icon": "Collection", "permission": "ai.use",
     "super_only": False, "sort_order": 34},
    {"key": "menu.a2a", "parent_key": "group.agent", "title": "A2A 协作",
     "path": "/agent-a2a", "icon": "Share", "permission": "ai.use",
     "super_only": False, "sort_order": 40},
    {"key": "menu.roundtable", "parent_key": "group.agent", "title": "圆桌论坛",
     "path": "/agent-roundtable", "icon": "Reading", "permission": "ai.use",
     "super_only": False, "sort_order": 46},
    {"key": "menu.approvals", "parent_key": "group.agent", "title": "工具审批",
     "path": "/tool-approvals", "icon": "Checked", "permission": "permissions.team",
     "super_only": False, "leader_only": True, "sort_order": 41},
    {"key": "menu.team", "parent_key": "group.agent", "title": "管理下级",
     "path": "/team/permissions", "icon": "UserFilled", "permission": "permissions.team",
     "super_only": False, "leader_only": True, "sort_order": 40},
    {"key": "menu.scheduled", "parent_key": "group.agent", "title": "定时任务",
     "path": "/agent-scheduled", "icon": "Timer", "permission": "ai.use",
     "super_only": False, "sort_order": 44},
    {"key": "menu.memory", "parent_key": "group.agent", "title": "长期记忆",
     "path": "/agent-memory", "icon": "Notebook", "permission": "ai.use",
     "super_only": False, "sort_order": 43},
    {"key": "menu.agent_stats", "parent_key": "group.agent", "title": "Agent 统计",
     "path": "/agent-stats", "icon": "DataAnalysis", "permission": "ai.use",
     "super_only": False, "sort_order": 45},
    {"key": "group.personal", "parent_key": None, "title": "我的", "path": "",
     "icon": "User", "permission": None, "super_only": False, "sort_order": 20},
    {"key": "menu.my_permissions", "parent_key": "group.personal", "title": "页面权限",
     "path": "/permissions", "icon": "Key", "permission": "permissions.self",
     "super_only": False, "sort_order": 10},
    {"key": "menu.personalize", "parent_key": "group.personal", "title": "菜单个性化",
     "path": "/menu-settings", "icon": "Setting", "permission": "dashboard",
     "super_only": False, "sort_order": 20},
    {"key": "profile", "parent_key": "group.personal", "title": "个人中心",
     "path": "/profile", "icon": "User", "permission": "profile",
     "super_only": False, "sort_order": 30},
    {"key": "group.system", "parent_key": None, "title": "系统", "path": "",
     "icon": "Monitor", "permission": None, "super_only": False, "sort_order": 40},
    {"key": "menu.users", "parent_key": "group.system", "title": "用户管理",
     "path": "/admin/users", "icon": "UserFilled", "permission": "admin.users",
     "super_only": True, "sort_order": 10},
    {"key": "menu.status", "parent_key": "group.system", "title": "运行信息",
     "path": "/system/status", "icon": "Monitor", "permission": "system.status",
     "super_only": False, "sort_order": 20},
    {"key": "group.config", "parent_key": None, "title": "默认配置", "path": "",
     "icon": "Setting", "permission": None, "super_only": False, "sort_order": 50},
    {"key": "menu.config.system", "parent_key": "group.config", "title": "系统设置",
     "path": "/admin/config/system", "icon": "Setting", "permission": "admin.settings",
     "super_only": True, "sort_order": 10},
    {"key": "menu.config.roles", "parent_key": "group.config", "title": "角色权限",
     "path": "/admin/config/roles", "icon": "Lock", "permission": "admin.permissions",
     "super_only": True, "sort_order": 20},
    {"key": "menu.audits", "parent_key": "group.system", "title": "工具权限审计",
     "path": "/admin/tool-audits", "icon": "DocumentChecked", "permission": "admin.audits",
     "super_only": True, "sort_order": 30},
    {"key": "menu.config.menus", "parent_key": "group.config", "title": "菜单配置",
     "path": "/admin/config/menus", "icon": "Menu", "permission": "admin.menus",
     "super_only": True, "sort_order": 30},
    {"key": "menu.agent", "parent_key": "group.config", "title": "Agent 配置",
     "path": "/admin/agent", "icon": "Cpu", "permission": "ai.config",
     "super_only": True, "sort_order": 40},
    {"key": "menu.tenant_config", "parent_key": None, "title": "公司默认配置",
     "path": "/tenant/config", "icon": "OfficeBuilding", "permission": "tenant.settings",
     "super_only": False, "sort_order": 47},
    {"key": "menu.tenant_org", "parent_key": None, "title": "公司组织架构",
     "path": "/tenant/org", "icon": "Connection", "permission": "tenant.org",
     "super_only": False, "sort_order": 48},
    {"key": "menu.tenant_bots", "parent_key": None, "title": "公司机器人",
     "path": "/tenant/bots", "icon": "ChatLineSquare", "permission": "tenant.org",
     "super_only": False, "sort_order": 49},
    {"key": "menu.bot_workers", "parent_key": "group.system", "title": "机器人进程管理",
     "path": "/admin/bot-workers", "icon": "Cpu", "permission": "admin.users",
     "super_only": True, "sort_order": 16},
    {"key": "menu.tenants", "parent_key": "group.system", "title": "公司管理",
     "path": "/admin/tenants", "icon": "OfficeBuilding", "permission": "admin.users",
     "super_only": True, "sort_order": 15},
]

async def async_seed(params: dict) -> None:
    """参数：session"""
    session: AsyncSession = params["session"]
    if session.bind is not None and session.bind.dialect.name == "postgresql":
        await session.execute(text("SELECT pg_advisory_xact_lock(727272)"))
    created_users = 0
    from app.core.database import DEFAULT_TENANT_ID

    if await session.get(Tenant, DEFAULT_TENANT_ID) is None:
        session.add(Tenant(id=DEFAULT_TENANT_ID, name="默认租户", plan="free", is_active=True))
        await session.flush()
    seed_users = _seed_users()
    for spec in seed_users:
        exists = (
            await session.execute(select(User).where(User.username == spec["username"]))
        ).scalar_one_or_none()
        if exists:
            continue
        is_platform = spec["role"] == "super_admin"
        pwd_hash = hash_password(settings.seed_admin_password)
        identity = (
            await session.execute(select(Identity).where(Identity.login_name == spec["username"]))
        ).scalar_one_or_none()
        if identity is None:
            identity = Identity(
                login_name=spec["username"], email=spec["email"],
                password_hash=pwd_hash, is_active=True,
            )
            session.add(identity)
            await session.flush()
        user = User(
            identity_id=identity.id,
            username=spec["username"],
            nickname=spec["nickname"],
            email=spec["email"],
            role=spec["role"],
            is_platform_admin=is_platform,
            tenant_id=None if is_platform else DEFAULT_TENANT_ID,
            password_hash=pwd_hash,
            is_active=True,
        )
        session.add(user)
        await session.flush()
        created_users += 1

    # 汇报线：等张三落库后再设置李四的 leader_id
    for spec in seed_users:
        if not spec["leader"]:
            continue
        user = (
            await session.execute(select(User).where(User.username == spec["username"]))
        ).scalar_one_or_none()
        leader = (
            await session.execute(select(User).where(User.username == spec["leader"]))
        ).scalar_one_or_none()
        if user and leader and not user.leader_id:
            user.leader_id = leader.id

    created_configs = 0
    for item in CONFIG_DEFINITIONS:
        key = item["key"]
        exists = await session.get(SystemConfig, key)
        if exists:
            continue
        session.add(
            SystemConfig(
                key=key,
                value=json.dumps(item["value"], ensure_ascii=False),
                label=item["label"],
                description=item["description"],
                value_type=item["type"],
            )
        )
        created_configs += 1

    created_menus = 0
    from app.services.access.security.prompt import (
        _FIXED_GUARD_TEXT,
        _LEGACY_GUARD_TEXT,
    )

    guard_row = await session.get(SystemConfig, "security.prompt_guard_text")
    if guard_row is not None:
        try:
            guard_value = json.loads(guard_row.value)
        except (TypeError, ValueError):
            guard_value = guard_row.value
        if guard_value == _LEGACY_GUARD_TEXT:
            guard_row.value = json.dumps(_FIXED_GUARD_TEXT, ensure_ascii=False)
            created_configs += 1
    file_hint_row = await session.get(SystemConfig, "ai.prompt.file_access_hint")
    if file_hint_row is not None:
        try:
            file_hint_value = json.loads(file_hint_row.value)
        except (TypeError, ValueError):
            file_hint_value = file_hint_row.value
        if file_hint_value == '## 文件访问说明\\n- 当前个人工作区：{workspace}\\n- 可访问文件夹：{accessible}\\n- 你可以直接使用 Glob / Read / Grep 访问以上目录，不需要向用户索要路径；用户要求列出或查看文件时应直接调用文件工具，而不是只做文字说明。\\n- Glob 默认只在个人工作区搜索；查找上传附件或个人文件夹内容时，请传入 path 参数指定个人文件夹或其 attachments 子目录。\\n- 用户上传的附件保存在个人文件夹下的 attachments/ 目录，附件区块已给出绝对路径，可直接用 Read 读取。':
            from app.services.config.meta import CONFIG_BY_KEY as _CONFIG_BY_KEY

            file_hint_row.value = json.dumps(
                _CONFIG_BY_KEY["ai.prompt.file_access_hint"]["value"],
                ensure_ascii=False,
            )
            created_configs += 1
    layout_marker = await session.get(SystemConfig, "__meta.menu_layout_v9")
    if layout_marker is None:
        legacy_keys = [
            "group.permissions", "menu.settings", "menu.team_permissions", "menu.admin",
            "menu.config", "menu.subagents", "menu.super_agent", "menu.skills", "menu.mcp",
            # 个人机器人页已并入公司/部门机器人，移除旧菜单
            "menu.bots",
        ]
        for key in legacy_keys:
            row = (
                await session.execute(select(Menu).where(Menu.key == key))
            ).scalar_one_or_none()
            if row is not None:
                await session.delete(row)
        # 同 key 的默认菜单同步为新布局（parent/title/order 等）
        for spec in SEED_MENUS:
            row = (
                await session.execute(select(Menu).where(Menu.key == spec["key"]))
            ).scalar_one_or_none()
            if row is not None:
                for field, value in spec.items():
                    if field != "key":
                        setattr(row, field, value)
        session.add(
            SystemConfig(
                key="__meta.menu_layout_v9",
                value='"9"',
                label="内部：菜单布局版本",
                description="内部迁移标记，不在默认设置中展示",
                value_type="string",
            )
        )
        await session.flush()

    for spec in SEED_MENUS:
        exists = (
            await session.execute(select(Menu).where(Menu.key == spec["key"]))
        ).scalar_one_or_none()
        if exists:
            continue
        session.add(Menu(**spec))
        created_menus += 1

    created_roles = 0
    for role, permissions in DEFAULT_ROLE_PERMISSIONS.items():
        exists = await session.get(RolePermission, role)
        if exists:
            continue
        session.add(
            RolePermission(role=role, permissions=json.dumps(permissions, ensure_ascii=False))
        )
        created_roles += 1

    # 超管角色恒为全部权限（含新增项）
    super_row = await session.get(RolePermission, "super_admin")
    if super_row is not None:
        super_row.permissions = json.dumps(
            [item["key"] for item in PERMISSIONS], ensure_ascii=False
        )

    # 升级兼容：老版本角色权限补上新增的基础权限点，并剔除超管专属项
    assignable = {item["key"] for item in PERMISSIONS if not item.get("super_only")}
    for role in ("admin", "user"):
        row = await session.get(RolePermission, role)
        if row is None:
            continue
        current = json.loads(row.permissions or "[]")
        changed = False
        if "permissions.self" not in current:
            current.append("permissions.self")
            changed = True
        if role == "admin" and "permissions.team" not in current:
            current.append("permissions.team")
            changed = True
        if "ai.use" not in current:
            current.append("ai.use")
            changed = True
        if "bots.manage" not in current:
            current.append("bots.manage")
            changed = True
        if role == "admin" and "tenant.settings" not in current:
            current.append("tenant.settings")
            changed = True
        if role == "admin" and "tenant.org" not in current:
            current.append("tenant.org")
            changed = True
        filtered = sorted(item for item in current if item in assignable)
        if filtered != sorted(json.loads(row.permissions or "[]")):
            changed = True
        if changed:
            row.permissions = json.dumps(filtered, ensure_ascii=False)

    await session.commit()
    if created_users or created_configs or created_roles or created_menus:
        logger.info(
            "种子数据写入：用户 %s / 配置 %s / 角色 %s / 菜单 %s（角色：%s）",
            created_users, created_configs, created_roles, created_menus,
            "、".join(f"{k}={v}" for k, v in ROLE_LABELS.items()),
        )
