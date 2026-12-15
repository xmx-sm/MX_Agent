"""平台超管对公司（租户）的管理：增改查删 + 成员。"""

from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import ApiError, user_public
from app.core.tenancy import TENANT_TABLES
from app.models import Identity, Tenant, User


async def async_list_tenants(params: dict) -> list[dict[str, Any]]:
    session: AsyncSession = params["session"]
    rows = (await session.execute(select(Tenant).order_by(Tenant.created_at))).scalars().all()
    counts = dict(
        (await session.execute(
            select(User.tenant_id, func.count()).group_by(User.tenant_id)
        )).all()
    )
    return [
        {
            "id": t.id,
            "name": t.name,
            "plan": t.plan,
            "is_active": t.is_active,
            "member_count": counts.get(t.id, 0),
            "created_at": t.created_at.isoformat() if t.created_at else None,
        }
        for t in rows
    ]


async def async_create_tenant(params: dict) -> dict:
    session: AsyncSession = params["session"]
    data: dict = params["data"]
    name = str(data.get("name") or "").strip()
    if not name:
        raise ApiError("公司名称不能为空")
    tenant = Tenant(name=name[:120], plan=str(data.get("plan") or "free")[:40])
    session.add(tenant)
    await session.commit()
    await session.refresh(tenant)
    return {"id": tenant.id, "name": tenant.name, "plan": tenant.plan, "is_active": tenant.is_active}


async def async_update_tenant(params: dict) -> dict:
    session: AsyncSession = params["session"]
    tenant = await session.get(Tenant, params["tenant_id"])
    if tenant is None:
        raise ApiError("公司不存在", code=404)
    data: dict = params["data"]
    if "name" in data and str(data["name"]).strip():
        tenant.name = str(data["name"]).strip()[:120]
    if "plan" in data:
        tenant.plan = str(data["plan"])[:40]
    if "is_active" in data:
        tenant.is_active = bool(data["is_active"])
    await session.commit()
    return {"id": tenant.id, "name": tenant.name, "plan": tenant.plan, "is_active": tenant.is_active}


async def async_delete_tenant(params: dict) -> dict:
    """删除公司及其全部数据（需二次确认）。参数：session / tenant_id / confirm_name。"""
    session: AsyncSession = params["session"]
    tenant_id = params["tenant_id"]
    tenant = await session.get(Tenant, tenant_id)
    if tenant is None:
        raise ApiError("公司不存在", code=404)
    if str(params.get("confirm_name") or "") != tenant.name:
        raise ApiError("请输入公司名称以确认删除", code=400)
    # 收集成员身份，删除租户内全部数据
    identity_ids = (
        await session.execute(select(User.identity_id).where(User.tenant_id == tenant_id))
    ).scalars().all()
    from sqlalchemy import text
    for table in TENANT_TABLES:
        await session.execute(text(f"DELETE FROM {table} WHERE tenant_id = :tid"), {"tid": tenant_id})
    await session.execute(delete(User).where(User.tenant_id == tenant_id))
    # 清理无其它成员的身份
    for iid in set(i for i in identity_ids if i):
        remaining = (
            await session.execute(select(func.count()).select_from(User).where(User.identity_id == iid))
        ).scalar_one()
        if remaining == 0:
            await session.execute(delete(Identity).where(Identity.id == iid))
    await session.delete(tenant)
    await session.commit()
    return {"id": tenant_id, "deleted": True}


async def async_tenant_members(params: dict) -> list[dict]:
    """列出公司成员（平台超管）。参数：session / tenant_id。"""
    session: AsyncSession = params["session"]
    if await session.get(Tenant, params["tenant_id"]) is None:
        raise ApiError("公司不存在", code=404)
    rows = (
        await session.execute(
            select(User).where(User.tenant_id == params["tenant_id"]).order_by(User.created_at)
        )
    ).scalars().all()
    return [user_public(u) for u in rows]


async def async_delete_tenant_member(params: dict) -> dict:
    """删除公司某成员（平台超管）。参数：session / tenant_id / user_id。"""
    session: AsyncSession = params["session"]
    user = await session.get(User, params["user_id"])
    if user is None or user.tenant_id != params["tenant_id"]:
        raise ApiError("成员不存在", code=404)
    subs = (
        await session.execute(select(User).where(User.leader_id == user.id))
    ).scalars().all()
    for s in subs:
        s.leader_id = None
    iid = user.identity_id
    await session.delete(user)
    await session.flush()
    if iid:
        remaining = (
            await session.execute(select(func.count()).select_from(User).where(User.identity_id == iid))
        ).scalar_one()
        if remaining == 0:
            await session.execute(delete(Identity).where(Identity.id == iid))
    await session.commit()
    return {"id": params["user_id"], "deleted": True}