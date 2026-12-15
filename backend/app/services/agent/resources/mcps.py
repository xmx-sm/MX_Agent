"""用户 MCP 配置管理。"""

import json
import os

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import ApiError
from app.models import User, UserMcp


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
    }


async def async_list(params: dict) -> list[dict]:
    """列出用户 MCP 服务。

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
    """新建或更新 MCP 服务。

        参数：session / user / data。
        """
    session: AsyncSession = params["session"]
    user: User = params["user"]
    data: dict = params["data"]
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
            {"session": session, "tenant_id": user.tenant_id}
        )
        allowed, reason = await check_url(str(data.get("url") or "").strip())
        if not allowed:
            raise ApiError(f"HTTP MCP URL 未通过出站安全校验：{reason}")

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
        row = UserMcp(user_id=user.id, name=name)
        row.source = "ai" if str(data.get("source") or "") == "ai" else "user"
        session.add(row)
    row.name = name
    row.mcp_type = mcp_type
    row.url = str(data.get("url") or "")
    row.command = str(data.get("command") or "")
    row.args = json.dumps(data.get("args") or [], ensure_ascii=False)
    row.env = json.dumps(data.get("env") or {}, ensure_ascii=False)
    row.headers = json.dumps(data.get("headers") or {}, ensure_ascii=False)
    row.is_active = bool(data.get("is_active", True))
    await session.commit()
    await session.refresh(row)
    return _public(row)


async def async_delete(params: dict) -> None:
    """删除 MCP 服务。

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
    """返回启用中的 MCP 服务配置。

        参数：session / user。
        """
    session: AsyncSession = params["session"]
    user: User = params["user"]
    rows = (
        await session.execute(
            select(UserMcp).where(UserMcp.user_id == user.id, UserMcp.is_active.is_(True))
        )
    ).scalars().all()
    servers = {}
    allow_stdio = _allow_unsafe_tools()
    for row in rows:
        # 安全策略：stdio MCP 等价于本地任意命令执行，未开启统一开关时历史配置也一律跳过。
        if row.mcp_type == "http":
            cfg = {"type": "http", "url": row.url}
            headers = json.loads(getattr(row, "headers", None) or "{}")
            if headers:
                cfg["headers"] = headers
            servers[row.name] = cfg
        elif row.mcp_type == "stdio":
            if not allow_stdio:
                continue
            servers[row.name] = {
                "type": "stdio",
                "command": row.command,
                "args": json.loads(row.args or "[]"),
                "env": json.loads(row.env or "{}"),
            }
    return servers
