"""部门管理（公司内组织单元）：增改查删 + 成员归部门。"""

from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import ApiError
from app.models import Department, Tenant, User


def _public(d: Department) -> dict:
    return {
        "id": d.id,
        "name": d.name,
        "parent_id": d.parent_id,
        "created_at": d.created_at.isoformat() if d.created_at else None,
    }


async def async_list_departments(params: dict) -> list[dict]:
    """列出公司部门。参数：session / tenant_id。"""
    session: AsyncSession = params["session"]
    if await session.get(Tenant, params["tenant_id"]) is None:
        raise ApiError("公司不存在", code=404)
    rows = (
        await session.execute(
            select(Department).where(Department.tenant_id == params["tenant_id"]).order_by(Department.name)
        )
    ).scalars().all()
    counts = dict(
        (await session.execute(
            select(User.department_id, func.count())
            .where(User.tenant_id == params["tenant_id"])
            .group_by(User.department_id)
        )).all()
    )
    return [{**_public(d), "member_count": counts.get(d.id, 0)} for d in rows]


async def async_create_department(params: dict) -> dict:
    session: AsyncSession = params["session"]
    tenant_id = params["tenant_id"]
    data: dict = params["data"]
    name = str(data.get("name") or "").strip()
    if not name:
        raise ApiError("部门名称不能为空")
    parent_id = data.get("parent_id") or None
    if parent_id:
        parent = await session.get(Department, parent_id)
        if parent is None or parent.tenant_id != tenant_id:
            raise ApiError("上级部门不存在或不属于本公司", code=404)
    dup = (
        await session.execute(
            select(Department.id).where(Department.tenant_id == tenant_id, Department.name == name)
        )
    ).first()
    if dup:
        raise ApiError("该公司下已有同名部门")
    dept = Department(tenant_id=tenant_id, name=name[:120], parent_id=parent_id)
    session.add(dept)
    await session.commit()
    await session.refresh(dept)
    return _public(dept)


async def async_update_department(params: dict) -> dict:
    session: AsyncSession = params["session"]
    dept = await session.get(Department, params["department_id"])
    if dept is None or dept.tenant_id != params["tenant_id"]:
        raise ApiError("部门不存在", code=404)
    data: dict = params["data"]
    if "name" in data and str(data["name"]).strip():
        dept.name = str(data["name"]).strip()[:120]
    if "parent_id" in data:
        parent_id = data["parent_id"] or None
        if parent_id == dept.id:
            raise ApiError("上级部门不能是自己")
        if parent_id:
            parent = await session.get(Department, parent_id)
            if parent is None or parent.tenant_id != params["tenant_id"]:
                raise ApiError("上级部门不存在或不属于本公司", code=404)
        dept.parent_id = parent_id
    await session.commit()
    return _public(dept)


async def async_delete_department(params: dict) -> None:
    session: AsyncSession = params["session"]
    dept = await session.get(Department, params["department_id"])
    if dept is None or dept.tenant_id != params["tenant_id"]:
        raise ApiError("部门不存在", code=404)
    await session.execute(
        update(User).where(User.department_id == dept.id).values(department_id=None)
    )
    await session.delete(dept)
    await session.commit()


async def async_assign_department(params: dict) -> dict:
    """把成员归入部门（或移出）。参数：session / tenant_id / user_id / department_id。"""
    session: AsyncSession = params["session"]
    user = await session.get(User, params["user_id"])
    if user is None or user.tenant_id != params["tenant_id"]:
        raise ApiError("成员不存在", code=404)
    dept_id = params.get("department_id") or None
    if dept_id:
        dept = await session.get(Department, dept_id)
        if dept is None or dept.tenant_id != params["tenant_id"]:
            raise ApiError("部门不存在或不属于本公司", code=404)
    user.department_id = dept_id
    await session.commit()
    return {"user_id": user.id, "department_id": dept_id}