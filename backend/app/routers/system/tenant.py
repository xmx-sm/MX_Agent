"""公司默认配置（公司管理员）与公司管理（平台超管）路由。"""

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.deps import ApiError, SuperAdmin, ok, require_permission
from app.models import User
from app.services.config import tenant_config as tc_service
from app.services.system import tenant as tenant_service
from app.services.system import department as dept_service
from app.services.account.user import command as user_command

router = APIRouter(tags=["公司"])


class TenantConfigIn(BaseModel):
    value: object


class TenantIn(BaseModel):
    name: str | None = None
    plan: str | None = None
    is_active: bool | None = None


class TenantDeleteIn(BaseModel):
    confirm_name: str


class TenantMemberIn(BaseModel):
    username: str
    password: str
    nickname: str | None = None
    email: str | None = None
    role: str = "user"
    leader_id: str | None = None


class ResetPwdIn(BaseModel):
    new_password: str


# ==================== 公司默认配置（公司管理员） ====================


def _tenant_id(user: User, tenant_id: str | None = None) -> str:
    """解析公司上下文。

    平台超管无归属公司，需通过 tenant_id 显式选择；公司管理员固定本公司并拒绝跨公司。
    """
    if user.is_platform_admin:
        if not tenant_id:
            raise ApiError("平台超管请先选择公司", code=400)
        return tenant_id
    if not user.tenant_id:
        raise ApiError("当前账号未归属公司", code=400)
    if tenant_id and tenant_id != user.tenant_id:
        raise ApiError("无权访问其他公司", code=403)
    return user.tenant_id


@router.get("/tenant/configs")
async def list_tenant_configs(
    tenant_id: str | None = None,
    user: User = Depends(require_permission("tenant.settings")),
    db: AsyncSession = Depends(get_db),
):
    return ok(
        await tc_service.async_list_tenant_configs(
            {"session": db, "tenant_id": _tenant_id(user, tenant_id)}
        )
    )


@router.put("/tenant/configs/{key}")
async def update_tenant_config(
    key: str,
    body: TenantConfigIn,
    tenant_id: str | None = None,
    user: User = Depends(require_permission("tenant.settings")),
    db: AsyncSession = Depends(get_db),
):
    return ok(
        await tc_service.async_update_tenant_config(
            {"session": db, "tenant_id": _tenant_id(user, tenant_id), "key": key,
             "value": body.value, "operator_id": user.id}
        ),
        "公司默认已保存",
    )


@router.post("/tenant/configs/{key}/reset")
async def reset_tenant_config(
    key: str,
    tenant_id: str | None = None,
    user: User = Depends(require_permission("tenant.settings")),
    db: AsyncSession = Depends(get_db),
):
    return ok(
        await tc_service.async_reset_tenant_config(
            {"session": db, "tenant_id": _tenant_id(user, tenant_id), "key": key}
        ),
        "已回退全局默认",
    )


# ==================== 公司管理（平台超管） ====================


@router.get("/admin/tenants")
async def list_tenants(_: SuperAdmin, db: AsyncSession = Depends(get_db)):
    return ok(await tenant_service.async_list_tenants({"session": db}))


@router.post("/admin/tenants")
async def create_tenant(body: TenantIn, _: SuperAdmin, db: AsyncSession = Depends(get_db)):
    return ok(await tenant_service.async_create_tenant({"session": db, "data": body.model_dump()}), "公司已创建")


@router.put("/admin/tenants/{tenant_id}")
async def update_tenant(
    tenant_id: str, body: TenantIn, _: SuperAdmin, db: AsyncSession = Depends(get_db)
):
    return ok(
        await tenant_service.async_update_tenant(
            {"session": db, "tenant_id": tenant_id, "data": body.model_dump(exclude_unset=True)}
        ),
        "公司已更新",
    )


@router.delete("/admin/tenants/{tenant_id}")
async def delete_tenant(
    tenant_id: str, body: TenantDeleteIn, _: SuperAdmin, db: AsyncSession = Depends(get_db)
):
    return ok(
        await tenant_service.async_delete_tenant(
            {"session": db, "tenant_id": tenant_id, "confirm_name": body.confirm_name}
        ),
        "公司已删除",
    )


@router.get("/admin/tenants/{tenant_id}/members")
async def tenant_members(tenant_id: str, _: SuperAdmin, db: AsyncSession = Depends(get_db)):
    return ok(await tenant_service.async_tenant_members({"session": db, "tenant_id": tenant_id}))


@router.post("/admin/tenants/{tenant_id}/members")
async def create_tenant_member(
    tenant_id: str, body: TenantMemberIn, _: SuperAdmin, db: AsyncSession = Depends(get_db)
):
    data = body.model_dump()
    data["tenant_id"] = tenant_id
    return ok(await user_command.async_create_user({"session": db, "data": data, "operator": None}), "成员已创建")


@router.delete("/admin/tenants/{tenant_id}/members/{user_id}")
async def delete_tenant_member(
    tenant_id: str, user_id: str, _: SuperAdmin, db: AsyncSession = Depends(get_db)
):
    return ok(
        await tenant_service.async_delete_tenant_member(
            {"session": db, "tenant_id": tenant_id, "user_id": user_id}
        ),
        "成员已删除",
    )


@router.post("/admin/tenants/{tenant_id}/members/{user_id}/reset-password")
async def reset_tenant_member_password(
    tenant_id: str, user_id: str, body: ResetPwdIn, operator: SuperAdmin, db: AsyncSession = Depends(get_db)
):
    await user_command.async_reset_password(
        {"session": db, "user_id": user_id, "new_password": body.new_password, "operator": operator}
    )
    return ok(None, "密码已重置")


# ==================== 部门（公司管理员 / 平台超管） ====================


class DepartmentIn(BaseModel):
    name: str | None = None
    parent_id: str | None = None


class AssignDeptIn(BaseModel):
    department_id: str | None = None


@router.get("/tenant/departments")
async def list_departments(
    tenant_id: str | None = None,
    user: User = Depends(require_permission("tenant.org")),
    db: AsyncSession = Depends(get_db),
):
    return ok(
        await dept_service.async_list_departments(
            {"session": db, "tenant_id": _tenant_id(user, tenant_id)}
        )
    )


@router.get("/tenant/members")
async def list_tenant_members(
    tenant_id: str | None = None,
    user: User = Depends(require_permission("tenant.org")),
    db: AsyncSession = Depends(get_db),
):
    return ok(
        await tenant_service.async_tenant_members(
            {"session": db, "tenant_id": _tenant_id(user, tenant_id)}
        )
    )


@router.post("/tenant/departments")
async def create_department(
    body: DepartmentIn,
    tenant_id: str | None = None,
    user: User = Depends(require_permission("tenant.org")),
    db: AsyncSession = Depends(get_db),
):
    return ok(
        await dept_service.async_create_department(
            {"session": db, "tenant_id": _tenant_id(user, tenant_id), "data": body.model_dump()}
        ),
        "部门已创建",
    )


@router.put("/tenant/departments/{department_id}")
async def update_department(
    department_id: str,
    body: DepartmentIn,
    tenant_id: str | None = None,
    user: User = Depends(require_permission("tenant.org")),
    db: AsyncSession = Depends(get_db),
):
    return ok(
        await dept_service.async_update_department(
            {"session": db, "tenant_id": _tenant_id(user, tenant_id), "department_id": department_id,
             "data": body.model_dump(exclude_unset=True)}
        ),
        "部门已更新",
    )


@router.delete("/tenant/departments/{department_id}")
async def delete_department(
    department_id: str,
    tenant_id: str | None = None,
    user: User = Depends(require_permission("tenant.org")),
    db: AsyncSession = Depends(get_db),
):
    await dept_service.async_delete_department(
        {"session": db, "tenant_id": _tenant_id(user, tenant_id), "department_id": department_id}
    )
    return ok(None, "部门已删除")


@router.put("/tenant/members/{user_id}/department")
async def assign_member_department(
    user_id: str,
    body: AssignDeptIn,
    tenant_id: str | None = None,
    user: User = Depends(require_permission("tenant.org")),
    db: AsyncSession = Depends(get_db),
):
    return ok(
        await dept_service.async_assign_department(
            {"session": db, "tenant_id": _tenant_id(user, tenant_id), "user_id": user_id,
             "department_id": body.department_id}
        ),
        "已调整成员部门",
    )


@router.get("/admin/tenants/{tenant_id}/departments")
async def admin_list_departments(tenant_id: str, _: SuperAdmin, db: AsyncSession = Depends(get_db)):
    return ok(await dept_service.async_list_departments({"session": db, "tenant_id": tenant_id}))


@router.post("/admin/tenants/{tenant_id}/departments")
async def admin_create_department(
    tenant_id: str, body: DepartmentIn, _: SuperAdmin, db: AsyncSession = Depends(get_db)
):
    return ok(
        await dept_service.async_create_department(
            {"session": db, "tenant_id": tenant_id, "data": body.model_dump()}
        ),
        "部门已创建",
    )


@router.put("/admin/tenants/{tenant_id}/members/{user_id}/department")
async def admin_assign_department(
    tenant_id: str, user_id: str, body: AssignDeptIn, _: SuperAdmin, db: AsyncSession = Depends(get_db)
):
    return ok(
        await dept_service.async_assign_department(
            {"session": db, "tenant_id": tenant_id, "user_id": user_id, "department_id": body.department_id}
        ),
        "已调整成员部门",
    )