"""AI 工具权限路由。"""

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.deps import ApiError, CurrentUser, SuperAdmin, ok, require_permission
from app.core.tools import TOOL_GROUPS
from app.models import User
from app.schemas import (
    CredentialProfileIn,
    McpSaveIn,
    ToolApprovalDecisionIn,
    ToolApprovalRequestIn,
    ToolApprovalRequiredIn,
    ToolBulkIn,
    ToolNarrowIn,
    ToolPolicyIn,
    ToolSetIn,
)
from app.services.access.tools import audit as tool_audit
from app.services.access.tools import policy as tool_policy
from app.services.access.tools import command as tool_command
from app.services.access.tools import evaluate as tool_evaluate
from app.services.access.tools import tool_config as tool_config_service
from app.services.agent.resources import mcps as mcp_service
from app.services.account.user.query import async_get_user_or_404

router = APIRouter(tags=["AI 工具权限"])


async def _ensure_team_target(
    db: AsyncSession, user: User, user_id: str
) -> User:
    """校验当前管理者可管理目标下级。"""
    target = await async_get_user_or_404({"session": db, "user_id": user_id})
    if user.role != "super_admin" and user.id != target.id:
        from app.services.account.user.tree import async_is_descendant

        if not await async_is_descendant(
            {"session": db, "ancestor_id": user.id, "target_id": target.id}
        ):
            raise ApiError("只能管理自己的下属", code=403)
    return target


@router.get("/tools/catalog")
async def tool_catalog(_: CurrentUser):
    return ok(TOOL_GROUPS)


@router.get("/tools/mine")
async def my_tools(user: CurrentUser, db: AsyncSession = Depends(get_db)):
    return ok(await tool_evaluate.async_tool_view({"session": db, "user": user}))


@router.post("/tools/mine/narrow")
async def narrow_mine(
    body: ToolNarrowIn, user: CurrentUser, db: AsyncSession = Depends(get_db)
):
    data = await tool_command.async_narrow_tool(
        {
            "session": db,
            "actor": user,
            "target_id": user.id,
            "group": body.group,
            "tool": body.tool,
            "enabled": body.enabled,
        }
    )
    return ok(data, "工具权限已更新")


@router.post("/tools/mine/bulk")
async def bulk_mine_tools(
    body: ToolBulkIn, user: CurrentUser, db: AsyncSession = Depends(get_db)
):
    """本人一键开启/关闭所有工具可使用或所有工具需审批。"""
    scope = str(body.scope or "").strip()
    if scope == "available":
        data = await tool_command.async_bulk_narrow_tools(
            {
                "session": db,
                "actor": user,
                "target_id": user.id,
                "enabled": body.enabled,
            }
        )
        message = "已一键开启所有工具" if body.enabled else "已一键关闭所有工具"
    elif scope == "approval":
        data = await tool_command.async_bulk_set_approval(
            {
                "session": db,
                "target": user,
                "require_approval": body.enabled,
                "source": "self",
                "actor_id": user.id,
            }
        )
        message = "已一键开启所有审批" if body.enabled else "已一键关闭个人审批要求"
    else:
        raise ApiError("scope 只支持 available / approval")
    return ok(data, message)


@router.post("/tools/mine/approval-required")
async def set_self_tool_approval(
    body: ToolApprovalRequiredIn,
    user: CurrentUser,
    db: AsyncSession = Depends(get_db),
):
    """本人设置自己工具是否需要审批（逐级收紧：不能关闭上级要求）。"""
    data = await tool_command.async_set_self_tool_approval(
        {
            "session": db,
            "user": user,
            "group": body.group,
            "tool": body.tool,
            "require_approval": body.require_approval,
        }
    )
    return ok(data, "审批设置已保存")


@router.post("/tools/mine/request")
async def request_tool_approval(
    body: ToolApprovalRequestIn, user: CurrentUser, db: AsyncSession = Depends(get_db)
):
    data = await tool_command.async_request_approval(
        {
            "session": db,
            "user": user,
            "group": body.group,
            "tool": body.tool,
            "reason": body.reason,
        }
    )
    return ok(data, "申请已提交")


@router.get("/tools/approvals")
async def list_tool_approvals(
    user: User = Depends(require_permission("permissions.team")),
    db: AsyncSession = Depends(get_db),
):
    return ok(await tool_command.async_list_approvals({"session": db, "actor": user}))


@router.post("/tools/approvals/{request_id}/decide")
async def decide_tool_approval(
    request_id: str,
    body: ToolApprovalDecisionIn,
    user: User = Depends(require_permission("permissions.team")),
    db: AsyncSession = Depends(get_db),
):
    data = await tool_command.async_decide_approval(
        {
            "session": db,
            "actor": user,
            "request_id": request_id,
            "approve": body.approve,
        }
    )
    return ok(data, "已通过" if body.approve else "已拒绝")


@router.post("/admin/users/{user_id}/tools/approval-required")
async def set_tool_approval_required(
    user_id: str,
    body: ToolApprovalRequiredIn,
    operator: SuperAdmin,
    db: AsyncSession = Depends(get_db),
):
    target = await async_get_user_or_404({"session": db, "user_id": user_id})
    data = await tool_command.async_set_tool_approval(
        {
            "session": db,
            "target": target,
            "group": body.group,
            "tool": body.tool,
            "require_approval": body.require_approval,
            "source": "superadmin",
            "actor_id": operator.id,
        }
    )
    return ok(data, "审批设置已保存")


@router.post("/tools/team/{user_id}/approval-required")
async def set_team_tool_approval(
    user_id: str,
    body: ToolApprovalRequiredIn,
    user: User = Depends(require_permission("permissions.team")),
    db: AsyncSession = Depends(get_db),
):
    """上级/管理者设置下级某工具是否需要审批（不改变工具可用性）。"""
    from app.services.account.user.tree import async_is_descendant

    target = await async_get_user_or_404({"session": db, "user_id": user_id})
    if user.role != "super_admin" and user.id != target.id:
        if not await async_is_descendant(
            {"session": db, "ancestor_id": user.id, "target_id": target.id}
        ):
            raise ApiError("只能管理自己的下属", code=403)
    data = await tool_command.async_set_tool_approval(
        {
            "session": db,
            "target": target,
            "group": body.group,
            "tool": body.tool,
            "require_approval": body.require_approval,
            "source": "leader",
            "actor_id": user.id,
        }
    )
    return ok(data, "审批设置已保存")


@router.get("/tools/team")
async def team_tools(
    user: User = Depends(require_permission("permissions.team")),
    db: AsyncSession = Depends(get_db),
):
    return ok(await tool_command.async_team_tools({"session": db, "viewer": user}))


@router.post("/tools/team/{user_id}/narrow")
async def narrow_team(
    user_id: str,
    body: ToolNarrowIn,
    user: User = Depends(require_permission("permissions.team")),
    db: AsyncSession = Depends(get_db),
):
    data = await tool_command.async_narrow_tool(
        {
            "session": db,
            "actor": user,
            "target_id": user_id,
            "group": body.group,
            "tool": body.tool,
            "enabled": body.enabled,
        }
    )
    return ok(data, "下级工具权限已更新")


@router.post("/tools/team/{user_id}/bulk")
async def bulk_team_tools(
    user_id: str,
    body: ToolBulkIn,
    user: User = Depends(require_permission("permissions.team")),
    db: AsyncSession = Depends(get_db),
):
    """上级一键开启/关闭下级所有工具可使用或所有工具需审批。"""
    from app.services.account.user.tree import async_is_descendant

    target = await async_get_user_or_404({"session": db, "user_id": user_id})
    if user.role != "super_admin" and user.id != target.id:
        if not await async_is_descendant(
            {"session": db, "ancestor_id": user.id, "target_id": target.id}
        ):
            raise ApiError("只能管理自己的下属", code=403)
    scope = str(body.scope or "").strip()
    if scope == "available":
        data = await tool_command.async_bulk_narrow_tools(
            {
                "session": db,
                "actor": user,
                "target_id": target.id,
                "enabled": body.enabled,
            }
        )
        message = "已一键开启所有工具" if body.enabled else "已一键关闭所有工具"
    elif scope == "approval":
        data = await tool_command.async_bulk_set_approval(
            {
                "session": db,
                "target": target,
                "require_approval": body.enabled,
                "source": "leader",
                "actor_id": user.id,
            }
        )
        message = "已一键开启所有审批" if body.enabled else "已一键关闭审批要求"
    else:
        raise ApiError("scope 只支持 available / approval")
    return ok(data, message)


@router.get("/admin/users/{user_id}/tools")
async def user_tools(user_id: str, _: SuperAdmin, db: AsyncSession = Depends(get_db)):
    target = await async_get_user_or_404({"session": db, "user_id": user_id})
    return ok(await tool_evaluate.async_tool_view({"session": db, "user": target}))


@router.put("/admin/users/{user_id}/tools")
async def set_user_tools(
    user_id: str, body: ToolSetIn, _: SuperAdmin, db: AsyncSession = Depends(get_db)
):
    target = await async_get_user_or_404({"session": db, "user_id": user_id})
    data = await tool_command.async_set_tools(
        {
            "session": db,
            "target": target,
            "data": body.model_dump(),
            "operator_id": _.id,
        }
    )
    return ok(data, "工具权限已保存")


@router.post("/admin/users/{user_id}/tools/bulk")
async def bulk_user_tools(
    user_id: str,
    body: ToolBulkIn,
    operator: SuperAdmin,
    db: AsyncSession = Depends(get_db),
):
    """超管一键开启/关闭某用户所有工具可使用或所有工具需审批。"""
    target = await async_get_user_or_404({"session": db, "user_id": user_id})
    scope = str(body.scope or "").strip()
    if scope == "available":
        data = await tool_command.async_set_tools(
            {
                "session": db,
                "target": target,
                "data": {
                    "mode": "all" if body.enabled else "custom",
                    "items": [],
                },
                "operator_id": operator.id,
            }
        )
        message = "已一键开启所有工具" if body.enabled else "已一键关闭所有工具"
    elif scope == "approval":
        data = await tool_command.async_bulk_set_approval(
            {
                "session": db,
                "target": target,
                "require_approval": body.enabled,
                "source": "superadmin",
                "actor_id": operator.id,
            }
        )
        message = "已一键开启所有审批" if body.enabled else "已一键关闭审批要求"
    else:
        raise ApiError("scope 只支持 available / approval")
    return ok(data, message)


# ── 上级为下级配置凭证 / MCP（仅管理自己分配的，不看下级私有配置） ──


@router.get("/tools/team/{user_id}/credential-profiles")
async def team_list_credential_profiles(
    user_id: str,
    user: User = Depends(require_permission("permissions.team")),
    db: AsyncSession = Depends(get_db),
    category: str = Query(default=""),
):
    target = await _ensure_team_target(db, user, user_id)
    return ok(
        await tool_config_service.async_list_assigned_profiles(
            {
                "session": db,
                "viewer": user,
                "target": target,
                "category": category,
            }
        )
    )


@router.post("/tools/team/{user_id}/credential-profiles")
async def team_save_credential_profile(
    user_id: str,
    body: CredentialProfileIn,
    user: User = Depends(require_permission("permissions.team")),
    db: AsyncSession = Depends(get_db),
):
    target = await _ensure_team_target(db, user, user_id)
    return ok(
        await tool_config_service.async_save_assigned_profile(
            {
                "session": db,
                "viewer": user,
                "target": target,
                "data": body.model_dump(),
            }
        ),
        "下级凭证配置已保存",
    )


@router.delete("/tools/team/{user_id}/credential-profiles/{profile_id}")
async def team_delete_credential_profile(
    user_id: str,
    profile_id: str,
    user: User = Depends(require_permission("permissions.team")),
    db: AsyncSession = Depends(get_db),
):
    target = await _ensure_team_target(db, user, user_id)
    return ok(
        await tool_config_service.async_delete_assigned_profile(
            {
                "session": db,
                "viewer": user,
                "target": target,
                "profile_id": profile_id,
            }
        ),
        "下级凭证配置已删除",
    )


@router.get("/tools/team/{user_id}/mcps")
async def team_list_mcps(
    user_id: str,
    user: User = Depends(require_permission("permissions.team")),
    db: AsyncSession = Depends(get_db),
):
    target = await _ensure_team_target(db, user, user_id)
    return ok(
        await mcp_service.async_list_assigned(
            {"session": db, "viewer": user, "target": target}
        )
    )


@router.post("/tools/team/{user_id}/mcps")
async def team_save_mcp(
    user_id: str,
    body: McpSaveIn,
    user: User = Depends(require_permission("permissions.team")),
    db: AsyncSession = Depends(get_db),
):
    target = await _ensure_team_target(db, user, user_id)
    return ok(
        await mcp_service.async_save_assigned(
            {
                "session": db,
                "viewer": user,
                "target": target,
                "data": body.model_dump(),
            }
        ),
        "下级 MCP 已保存",
    )


@router.delete("/tools/team/{user_id}/mcps/{mcp_id}")
async def team_delete_mcp(
    user_id: str,
    mcp_id: str,
    user: User = Depends(require_permission("permissions.team")),
    db: AsyncSession = Depends(get_db),
):
    target = await _ensure_team_target(db, user, user_id)
    return ok(
        await mcp_service.async_delete_assigned(
            {
                "session": db,
                "viewer": user,
                "target": target,
                "mcp_id": mcp_id,
            }
        ),
        "下级 MCP 已删除",
    )


# ── 超管配置系统默认：多份凭证配置与多个 MCP ───────────────────


@router.get("/admin/credential-profiles")
async def admin_list_credential_profiles(
    _: SuperAdmin,
    db: AsyncSession = Depends(get_db),
    category: str = Query(default=""),
):
    return ok(
        await tool_config_service.async_list_system_credential_profiles(
            {"session": db, "category": category}
        )
    )


@router.post("/admin/credential-profiles")
async def admin_save_credential_profile(
    body: CredentialProfileIn,
    _: SuperAdmin,
    db: AsyncSession = Depends(get_db),
):
    return ok(
        await tool_config_service.async_save_system_credential_profile(
            {"session": db, "data": body.model_dump()}
        ),
        "系统凭证配置已保存",
    )


@router.delete("/admin/credential-profiles/{profile_id}")
async def admin_delete_credential_profile(
    profile_id: str,
    _: SuperAdmin,
    db: AsyncSession = Depends(get_db),
):
    return ok(
        await tool_config_service.async_delete_system_credential_profile(
            {"session": db, "profile_id": profile_id}
        ),
        "系统凭证配置已删除",
    )


@router.get("/admin/mcps")
async def admin_list_mcps(_: SuperAdmin, db: AsyncSession = Depends(get_db)):
    return ok(await mcp_service.async_list_system({"session": db}))


@router.post("/admin/mcps")
async def admin_save_mcp(
    body: McpSaveIn,
    operator: SuperAdmin,
    db: AsyncSession = Depends(get_db),
):
    return ok(
        await mcp_service.async_save_system(
            {
                "session": db,
                "data": body.model_dump(),
                "tenant_id": operator.tenant_id,
            }
        ),
        "系统 MCP 已保存",
    )


@router.delete("/admin/mcps/{mcp_id}")
async def admin_delete_mcp(
    mcp_id: str,
    _: SuperAdmin,
    db: AsyncSession = Depends(get_db),
):
    return ok(
        await mcp_service.async_delete_system(
            {"session": db, "mcp_id": mcp_id}
        ),
        "系统 MCP 已删除",
    )


@router.post("/tools/team/{user_id}/tighten")
async def tighten_team_mode(
    user_id: str,
    user: User = Depends(require_permission("permissions.team")),
    db: AsyncSession = Depends(get_db),
):
    data = await tool_command.async_tighten_mode(
        {"session": db, "actor": user, "target_id": user_id}
    )
    return ok(data, "已切换为按清单授权")


@router.get("/admin/tool-policy")
async def get_tool_policy(_: SuperAdmin, db: AsyncSession = Depends(get_db)):
    return ok(await tool_policy.async_get_policy({"session": db}))


@router.get("/admin/tool-policy/defaults")
async def get_tool_policy_defaults(_: SuperAdmin, db: AsyncSession = Depends(get_db)):
    return ok(await tool_policy.async_defaults_view({"session": db}))


@router.put("/admin/tool-policy")
async def set_tool_policy(
    body: ToolPolicyIn, _: SuperAdmin, db: AsyncSession = Depends(get_db)
):
    return ok(
        await tool_policy.async_set_policy({"session": db, "data": body.model_dump()}),
        "默认工具策略已保存",
    )


@router.get("/admin/tool-audits")
async def list_tool_audits(
    _: SuperAdmin,
    page: int = 1,
    page_size: int = 20,
    user_id: str = "",
    actor_id: str = "",
    db: AsyncSession = Depends(get_db),
):
    return ok(
        await tool_audit.async_list_audits(
            {
                "session": db,
                "page": page,
                "page_size": page_size,
                "user_id": user_id,
                "actor_id": actor_id,
            }
        )
    )


@router.post("/admin/users/{user_id}/tools/reset")
async def reset_user_tools(user_id: str, _: SuperAdmin, db: AsyncSession = Depends(get_db)):
    target = await async_get_user_or_404({"session": db, "user_id": user_id})
    data = await tool_command.async_reset_tools(
        {"session": db, "target": target, "operator_id": _.id}
    )
    return ok(data, "已恢复全部工具")
