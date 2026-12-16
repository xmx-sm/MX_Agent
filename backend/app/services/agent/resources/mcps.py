"""MCP 配置管理：个人 / 上级为下级分配 / 超管系统默认。"""

import json
import os

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import ApiError
from app.models import SystemMcp, User, UserMcp


def _allow_unsafe_tools() -> bool:
    """是否放行执行类高危工具（AGENT_SCOPE_ALLOW_UNSAFE_TOOLS，默认关闭）。"""
    return str(os.getenv("AGENT_SCOPE_ALLOW_UNSAFE_TOOLS") or "").strip().lower() in (
        "1", "true", "yes", "on",
    )


def _public(row: UserMcp) -> dict:
    """内部辅助函数：_public。
    参数：row。
    """
    return {
        "id": row.id,
        "name": row.name,
        "mcp_type": row.mcp_type,
        "url": row.url,
        "command": row.command,
        "args": json.loads(row.args or "[]"),
        "env": json.loads(row.env or "{}"),
        "headers": json.loads(getattr(row, "headers", None) or "{}"),
        "is_active": row.is_active,
        "source": row.source or "user",
        "scope": getattr(row, "scope", "user") or "user",
    }


def _system_public(row: SystemMcp) -> dict:
    return {
        "id": row.id,
        "name": row.name,
        "mcp_type": row.mcp_type,
        "url": row.url,
        "command": row.command,
        "args": json.loads(row.args or "[]"),
        "env": json.loads(row.env or "{}"),
        "headers": json.loads(getattr(row, "headers", None) or "{}"),
        "is_active": row.is_active,
        "source": row.source or "user",
        "scope": "system",
    }


async def _validate_payload(
    session: AsyncSession, data: dict, tenant_id: str | None = None
) -> dict:
    """校验并规范化 MCP 配置字段。"""
    name = str(data.get("name") or "").strip()
    if not name:
        raise ApiError("MCP 名称不能为空")
    mcp_type = str(data.get("mcp_type") or "http")
    if mcp_type not in ("http", "stdio"):
        raise ApiError("MCP 类型只支持 http / stdio")
    # ---- 安全策略：stdio MCP 等价于任意命令执行，默认禁用，由统一开关放开 ----
    if mcp_type == "stdio" and not _allow_unsafe_tools():
        raise ApiError("公网部署已禁用 stdio MCP，请使用 HTTP MCP")
    if mcp_type == "http" and not str(data.get("url") or "").strip():
        raise ApiError("HTTP MCP 需要填写 URL")
    if mcp_type == "stdio" and not str(data.get("command") or "").strip():
        raise ApiError("stdio MCP 需要填写 command")
    if mcp_type == "http":
        from app.services.access.security.url_policy import async_refresh_url_policy
        from app.services.agent.runtime.scope_bridge import ROOT  # noqa: F401
        from scope.common.net_guard import check_url

        await async_refresh_url_policy(
            {"session": session, "tenant_id": tenant_id}
        )
        allowed, reason = await check_url(str(data.get("url") or "").strip())
        if not allowed:
            raise ApiError(f"HTTP MCP URL 未通过出站安全校验：{reason}")
    return {
        "name": name,
        "mcp_type": mcp_type,
        "url": str(data.get("url") or ""),
        "command": str(data.get("command") or ""),
        "args": json.dumps(data.get("args") or [], ensure_ascii=False),
        "env": json.dumps(data.get("env") or {}, ensure_ascii=False),
        "headers": json.dumps(data.get("headers") or {}, ensure_ascii=False),
        "is_active": bool(data.get("is_active", True)),
    }


async def async_list(params: dict) -> list[dict]:
    """列出当前用户自己的 MCP 服务（包含上级分配给自己的，包含个人私有）。

        参数：session / user。
        """
    session: AsyncSession = params["session"]
    user: User = params["user"]
    rows = (
        await session.execute(
            select(UserMcp).where(UserMcp.user_id == user.id).order_by(UserMcp.name)
        )
    ).scalars().all()
    return [_public(row) for row in rows]


async def async_save(params: dict) -> dict:
    """新建或更新个人 MCP 服务。

        参数：session / user / data。
        """
    session: AsyncSession = params["session"]
    user: User = params["user"]
    data: dict = params["data"]
    fields = await _validate_payload(session, data, user.tenant_id)
    name = fields["name"]

    row = None
    if data.get("id"):
        row = await session.get(UserMcp, data["id"])
        if row is None or row.user_id != user.id:
            raise ApiError("MCP 不存在", code=404)
    else:
        row = (
            await session.execute(
                select(UserMcp).where(UserMcp.user_id == user.id, UserMcp.name == name)
            )
        ).scalar_one_or_none()
    if row is None:
        row = UserMcp(
            user_id=user.id,
            name=name,
            scope="user",
            created_by=user.id,
        )
        row.source = "ai" if str(data.get("source") or "") == "ai" else "user"
        session.add(row)
    row.name = name
    row.mcp_type = fields["mcp_type"]
    row.url = fields["url"]
    row.command = fields["command"]
    row.args = fields["args"]
    row.env = fields["env"]
    row.headers = fields["headers"]
    row.is_active = fields["is_active"]
    await session.commit()
    await session.refresh(row)
    return _public(row)


async def async_delete(params: dict) -> None:
    """删除个人 MCP 服务。

        参数：session / user / mcp_id。
        """
    session: AsyncSession = params["session"]
    user: User = params["user"]
    row = await session.get(UserMcp, params["mcp_id"])
    if row is None or row.user_id != user.id:
        raise ApiError("MCP 不存在", code=404)
    await session.delete(row)
    await session.commit()


async def async_active_servers(params: dict) -> dict:
    """返回启用中的 MCP 服务配置（系统默认 + 用户自己的）。

        参数：session / user。
        """
    session: AsyncSession = params["session"]
    user: User = params["user"]
    system_rows = (
        await session.execute(
            select(SystemMcp)
            .where(SystemMcp.is_active.is_(True))
            .order_by(SystemMcp.name)
        )
    ).scalars().all()
    rows = (
        await session.execute(
            select(UserMcp).where(UserMcp.user_id == user.id, UserMcp.is_active.is_(True))
        )
    ).scalars().all()
    servers: dict[str, dict] = {}
    allow_stdio = _allow_unsafe_tools()

    def _add(row) -> None:
        # 安全策略：stdio MCP 等价于本地任意命令执行，未开启统一开关时历史配置也一律跳过。
        if row.mcp_type == "http":
            cfg = {"type": "http", "url": row.url}
            headers = json.loads(getattr(row, "headers", None) or "{}")
            if headers:
                cfg["headers"] = headers
            servers[row.name] = cfg
        elif row.mcp_type == "stdio" and allow_stdio:
            servers[row.name] = {
                "type": "stdio",
                "command": row.command,
                "args": json.loads(row.args or "[]"),
                "env": json.loads(row.env or "{}"),
            }

    for row in system_rows:
        _add(row)
    for row in rows:
        _add(row)
    return servers


async def async_list_system(params: dict) -> list[dict]:
    """列出系统默认 MCP 服务（超管管理）。参数：session。"""
    session: AsyncSession = params["session"]
    rows = (
        await session.execute(select(SystemMcp).order_by(SystemMcp.name))
    ).scalars().all()
    return [_system_public(row) for row in rows]


async def async_save_system(params: dict) -> dict:
    """新建/更新系统默认 MCP。参数：session / data / tenant_id（可选）"""
    session: AsyncSession = params["session"]
    data: dict = params.get("data") or {}
    fields = await _validate_payload(session, data, params.get("tenant_id"))
    name = fields["name"]
    row = None
    if data.get("id"):
        row = await session.get(SystemMcp, data["id"])
        if row is None:
            raise ApiError("系统 MCP 不存在", code=404)
    else:
        row = (
            await session.execute(select(SystemMcp).where(SystemMcp.name == name))
        ).scalar_one_or_none()
    if row is None:
        row = SystemMcp(
            name=name,
            source="ai" if str(data.get("source") or "") == "ai" else "user",
        )
        session.add(row)
    row.name = name
    row.mcp_type = fields["mcp_type"]
    row.url = fields["url"]
    row.command = fields["command"]
    row.args = fields["args"]
    row.env = fields["env"]
    row.headers = fields["headers"]
    row.is_active = fields["is_active"]
    await session.commit()
    await session.refresh(row)
    return _system_public(row)


async def async_delete_system(params: dict) -> dict:
    """删除系统默认 MCP。参数：session / mcp_id"""
    session: AsyncSession = params["session"]
    row = await session.get(SystemMcp, str(params.get("mcp_id") or ""))
    if row is None:
        raise ApiError("系统 MCP 不存在", code=404)
    await session.delete(row)
    await session.commit()
    return {"id": params.get("mcp_id"), "deleted": True}


# ── 上级为下级配置 MCP（仅管理该上级创建的 assigned 配置） ──────


async def async_list_assigned(params: dict) -> list[dict]:
    """列出某上级为指定下级创建的 MCP（不包含下级自己的私有 MCP）。

    参数：session / viewer / target
    """
    session: AsyncSession = params["session"]
    viewer: User = params["viewer"]
    target: User = params["target"]
    rows = (
        await session.execute(
            select(UserMcp)
            .where(
                UserMcp.user_id == target.id,
                UserMcp.scope == "assigned",
                UserMcp.created_by == viewer.id,
            )
            .order_by(UserMcp.name)
        )
    ).scalars().all()
    return [_public(row) for row in rows]


async def async_save_assigned(params: dict) -> dict:
    """上级为下级新建/更新 MCP（scope=assigned，created_by=viewer）。

    参数：session / viewer / target / data
    """
    session: AsyncSession = params["session"]
    viewer: User = params["viewer"]
    target: User = params["target"]
    data: dict = params["data"]
    fields = await _validate_payload(session, data, target.tenant_id)
    name = fields["name"]
    row = None
    if data.get("id"):
        row = await session.get(UserMcp, data["id"])
        if (
            row is None
            or row.user_id != target.id
            or row.scope != "assigned"
            or row.created_by != viewer.id
        ):
            raise ApiError("MCP 不存在或无权管理", code=404)
    else:
        existing = (
            await session.execute(
                select(UserMcp).where(UserMcp.user_id == target.id, UserMcp.name == name)
            )
        ).scalar_one_or_none()
        if existing is not None:
            if existing.scope != "assigned" or existing.created_by != viewer.id:
                raise ApiError("该用户已存在同名 MCP，请换一个名称")
            row = existing
    if row is None:
        row = UserMcp(
            user_id=target.id,
            name=name,
            scope="assigned",
            created_by=viewer.id,
            source="user",
        )
        session.add(row)
    row.name = name
    row.mcp_type = fields["mcp_type"]
    row.url = fields["url"]
    row.command = fields["command"]
    row.args = fields["args"]
    row.env = fields["env"]
    row.headers = fields["headers"]
    row.is_active = fields["is_active"]
    await session.commit()
    await session.refresh(row)
    return _public(row)


async def async_delete_assigned(params: dict) -> dict:
    """上级删除自己为下级创建的 MCP。参数：session / viewer / target / mcp_id"""
    session: AsyncSession = params["session"]
    viewer: User = params["viewer"]
    target: User = params["target"]
    mcp_id = str(params.get("mcp_id") or "")
    row = await session.get(UserMcp, mcp_id)
    if (
        row is None
        or row.user_id != target.id
        or row.scope != "assigned"
        or row.created_by != viewer.id
    ):
        raise ApiError("MCP 不存在或无权管理", code=404)
    await session.delete(row)
    await session.commit()
    return {"id": mcp_id, "deleted": True}


__all__ = [
    "async_list",
    "async_save",
    "async_delete",
    "async_active_servers",
    "async_list_system",
    "async_save_system",
    "async_delete_system",
    "async_list_assigned",
    "async_save_assigned",
    "async_delete_assigned",
]
