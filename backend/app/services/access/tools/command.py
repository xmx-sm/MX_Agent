"""AI 工具授权、模式切换与逐级收窄。"""

import json

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import ApiError
from app.core.tools import GROUP_MAP, TOOL_GROUPS, is_valid
from app.models import User, UserToolMode, UserToolPermission
from app.services.access.tools.audit import add_audit, snapshot
from app.services.access.tools.evaluate import (
    approval_sources_of,
    async_tool_view,
)
from app.services.account.user.tree import async_is_descendant


async def _async_set_mode(session: AsyncSession, user_id: str, mode: str) -> None:
    """内部辅助函数：_async_set_mode。
    参数：session / user_id / mode。
    """
    if mode not in ("all", "custom"):
        raise ApiError("tool_mode 只允许 all/custom")
    row = await session.get(UserToolMode, user_id)
    if row is None:
        session.add(UserToolMode(user_id=user_id, mode=mode))
    else:
        row.mode = mode


async def _approval_map(
    session: AsyncSession, user_id: str
) -> dict[tuple[str, str], dict]:
    """读取用户已有审批设置（审批来源与状态独立于可使用授权）。"""
    rows = (
        await session.execute(
            select(UserToolPermission).where(UserToolPermission.user_id == user_id)
        )
    ).scalars().all()
    result: dict[tuple[str, str], dict] = {}
    for row in rows:
        sources = approval_sources_of(row)
        if sources or row.require_approval:
            result[(row.tool_group, row.tool_name)] = {
                "sources": sources or {"superadmin": True},
                "status": row.approval_status or "pending",
            }
    return result


def _expanded_approvals(
    approval_map: dict[tuple[str, str], dict],
) -> dict[tuple[str, str], dict]:
    """把工具组级审批设置展开到组内每个工具，便于重建授权行时保留。"""
    expanded: dict[tuple[str, str], dict] = {}
    for (group, tool), meta in approval_map.items():
        if tool:
            expanded[(group, tool)] = meta
            continue
        for spec in TOOL_GROUPS:
            if spec["name"] != group:
                continue
            for item in spec["tools"]:
                expanded[(group, item["name"])] = meta
    return expanded


def _set_approval_sources(
    row: UserToolPermission, source: str, required: bool
) -> None:
    """合并某一层级的审批要求并重算有效值/状态。"""
    sources = approval_sources_of(row)
    if required:
        sources[source] = True
    else:
        sources.pop(source, None)
    was_required = bool(row.require_approval or approval_sources_of(row))
    row.approval_sources = json.dumps(sources, ensure_ascii=False)
    row.require_approval = bool(sources)
    if row.require_approval and not was_required:
        row.approval_status = "pending"
    if not row.require_approval:
        row.approval_status = "approved"


async def async_set_tools(params: dict) -> dict:
    """超管全量设置：模式 + custom 清单。参数：session / target / data"""
    session: AsyncSession = params["session"]
    target: User = params["target"]
    data: dict = params["data"]
    mode = data.get("mode") or "all"
    if mode not in ("all", "custom"):
        raise ApiError("tool_mode 只允许 all/custom")

    approvals = _expanded_approvals(await _approval_map(session, target.id))
    await session.execute(
        delete(UserToolPermission).where(UserToolPermission.user_id == target.id)
    )
    await _async_set_mode(session, target.id, mode)
    await add_audit(
        {
            "session": session,
            "user_id": target.id,
            "actor_id": params.get("operator_id") or target.id,
            "action": "set_mode",
            "after": mode,
        }
    )
    granted_keys: set[tuple[str, str]] = set()
    if mode == "custom":
        items = data.get("items") or []
        seen: set[tuple[str, str]] = set()
        for item in items:
            group = str(item.get("group") or "")
            tool = str(item.get("tool") or "")
            if not is_valid(group, tool):
                continue
            key = (group, tool)
            if key in seen:
                continue
            seen.add(key)
            granted_keys.add(key)
            approval = approvals.get((group, tool))
            if approval is None and tool:
                approval = approvals.get((group, ""))
            sources = approval["sources"] if approval else {}
            session.add(
                UserToolPermission(
                    user_id=target.id,
                    tool_group=group,
                    tool_name=tool,
                    enabled=True,
                    require_approval=bool(sources),
                    approval_status=(approval or {}).get("status") or "approved",
                    approval_sources=json.dumps(sources, ensure_ascii=False),
                    granted_by=None,
                )
            )
    # 保留未在本次授权清单中的审批要求：可用性与审批相互独立
    existing_pairs = {
        (r.tool_group, r.tool_name)
        for r in (
            await session.execute(
                select(UserToolPermission).where(UserToolPermission.user_id == target.id)
            )
        ).scalars().all()
    }
    for (group, tool), approval in approvals.items():
        if (group, tool) in existing_pairs:
            continue
        sources = approval["sources"]
        if mode == "custom" and tool:
            # 自定义清单下未授权的工具不因“需审批”而变成可用
            session.add(
                UserToolPermission(
                    user_id=target.id,
                    tool_group=group,
                    tool_name=tool,
                    enabled=False,
                    require_approval=True,
                    approval_status=approval["status"],
                    approval_sources=json.dumps(sources, ensure_ascii=False),
                    granted_by=None,
                )
            )
        elif mode == "all":
            session.add(
                UserToolPermission(
                    user_id=target.id,
                    tool_group=group,
                    tool_name=tool,
                    enabled=True,
                    require_approval=True,
                    approval_status=approval["status"],
                    approval_sources=json.dumps(sources, ensure_ascii=False),
                    granted_by=None,
                )
            )
    await session.commit()
    return await async_tool_view({"session": session, "user": target})


async def async_reset_tools(params: dict) -> dict:
    """超管恢复默认：全部工具、清空收窄，同时保留审批要求。参数：session / target"""
    session: AsyncSession = params["session"]
    target: User = params["target"]
    approvals = _expanded_approvals(await _approval_map(session, target.id))
    await session.execute(
        delete(UserToolPermission).where(UserToolPermission.user_id == target.id)
    )
    await _async_set_mode(session, target.id, "all")
    for (group, tool), approval in approvals.items():
        session.add(
            UserToolPermission(
                user_id=target.id,
                tool_group=group,
                tool_name=tool,
                enabled=True,
                require_approval=True,
                approval_status=approval["status"],
                approval_sources=json.dumps(
                    approval["sources"], ensure_ascii=False
                ),
                granted_by=None,
            )
        )
    await add_audit(
        {
            "session": session,
            "user_id": target.id,
            "actor_id": params.get("operator_id") or target.id,
            "action": "reset",
            "after": "all",
        }
    )
    await session.commit()
    return await async_tool_view({"session": session, "user": target})


async def async_narrow_tool(params: dict) -> dict:
    """上级/本人收窄工具。参数：session / actor / target_id / group / tool / enabled"""
    session: AsyncSession = params["session"]
    actor: User = params["actor"]
    target_id: str = params["target_id"]
    group: str = str(params.get("group") or "")
    tool: str = str(params.get("tool") or "")
    enabled: bool = bool(params.get("enabled"))

    if not is_valid(group, tool):
        raise ApiError("未知工具或工具组")
    if target_id != actor.id:
        if actor.role == "super_admin":
            pass
        elif not await async_is_descendant(
            {"session": session, "ancestor_id": actor.id, "target_id": target_id}
        ):
            raise ApiError("只能管理自己的下属", code=403)
    target = await session.get(User, target_id)
    if target is None:
        raise ApiError("用户不存在", code=404)

    existing = (
        await session.execute(
            select(UserToolPermission).where(
                UserToolPermission.user_id == target_id,
                UserToolPermission.tool_group == group,
                UserToolPermission.tool_name == tool,
            )
        )
    ).scalar_one_or_none()

    before = snapshot(
        {
            "enabled": existing.enabled if existing else None,
            "granted_by": existing.granted_by if existing else None,
        }
    )
    if enabled:
        # 恢复=删除本人收窄行；若该行带有审批要求则保留并恢复可用
        if existing is not None and existing.granted_by == actor.id:
            if existing.require_approval:
                existing.enabled = True
                existing.granted_by = None
            else:
                await session.delete(existing)
    else:
        if existing is None:
            session.add(
                UserToolPermission(
                    user_id=target_id,
                    tool_group=group,
                    tool_name=tool,
                    enabled=False,
                    granted_by=actor.id,
                )
            )
        else:
            existing.enabled = False
            existing.granted_by = actor.id
    await add_audit(
        {
            "session": session,
            "user_id": target_id,
            "actor_id": actor.id,
            "action": "grant_tool" if enabled else "narrow_tool",
            "tool_group": group,
            "tool_name": tool,
            "before": before,
            "after": snapshot({"enabled": enabled, "granted_by": actor.id}),
        }
    )
    await session.commit()
    return await async_tool_view({"session": session, "user": target})


async def async_team_tools(params: dict) -> list[dict]:
    """查看团队工具权限概览

    参数：session / viewer，返回下属及工具权限概览。
    """
    session: AsyncSession = params["session"]
    viewer: User = params["viewer"]
    from app.services.account.user.tree import async_descendants

    users = await async_descendants({"session": session, "user_id": viewer.id})
    result = []
    for user in users:
        view = await async_tool_view({"session": session, "user": user})
        result.append(
            {
                "id": user.id,
                "username": user.username,
                "nickname": user.nickname,
                "role": user.role,
                "mode": view["mode"],
                "enabled_count": view["enabled_count"],
                "total_count": view["total_count"],
                "groups": view["groups"],
            }
        )
    return result


async def async_tighten_mode(params: dict) -> dict:
    """上级把下属从「全部工具」收紧为「按清单授权」，先快照当前可用工具，功能不中断。
    参数：session / actor / target_id
    """
    session: AsyncSession = params["session"]
    actor: User = params["actor"]
    target_id: str = params["target_id"]
    if target_id != actor.id:
        if actor.role != "super_admin" and not await async_is_descendant(
            {"session": session, "ancestor_id": actor.id, "target_id": target_id}
        ):
            raise ApiError("只能管理自己的下属", code=403)
    target = await session.get(User, target_id)
    if target is None:
        raise ApiError("用户不存在", code=404)

    view = await async_tool_view({"session": session, "user": target})
    if view["mode"] == "custom":
        return view

    items = []
    for group in view["groups"]:
        enabled_tools = [tool for tool in group["tools"] if tool["enabled"]]
        if not enabled_tools:
            continue
        if len(enabled_tools) == len(group["tools"]):
            items.append({"group": group["name"], "tool": ""})
        else:
            items.extend(
                {"group": group["name"], "tool": tool["name"]} for tool in enabled_tools
            )

    approvals = _expanded_approvals(await _approval_map(session, target.id))
    await session.execute(
        delete(UserToolPermission).where(UserToolPermission.user_id == target.id)
    )
    await _async_set_mode(session, target.id, "custom")
    for item in items:
        approval = approvals.get((item["group"], item["tool"]))
        sources = (approval or {}).get("sources") or {}
        session.add(
            UserToolPermission(
                user_id=target.id,
                tool_group=item["group"],
                tool_name=item["tool"],
                enabled=True,
                require_approval=bool(sources),
                approval_status=(approval or {}).get("status") or "approved",
                approval_sources=json.dumps(sources, ensure_ascii=False),
                granted_by=None,
            )
        )
    await add_audit(
        {
            "session": session,
            "user_id": target.id,
            "actor_id": actor.id,
            "action": "tighten_mode",
            "before": "all",
            "after": f"custom:{len(items)}",
        }
    )
    await session.commit()
    return await async_tool_view({"session": session, "user": target})


async def async_request_approval(params: dict) -> dict:
    """用户为已授权但需审批的工具提交申请。参数：session / user / group / tool / reason"""
    session: AsyncSession = params["session"]
    user: User = params["user"]
    group: str = str(params.get("group") or "")
    tool: str = str(params.get("tool") or "")
    if not is_valid(group, tool):
        raise ApiError("未知工具或工具组")
    view = await async_tool_view({"session": session, "user": user})
    target = None
    for g in view["groups"]:
        if g["name"] != group:
            continue
        for item in g["tools"]:
            if item["name"] == tool:
                target = item
                break
    if target is None:
        raise ApiError("未知工具")
    if not target["granted"]:
        raise ApiError("该工具不在当前授权范围内，请联系管理员")

    from app.models import ToolApprovalRequest
    existing = (
        await session.execute(
            select(ToolApprovalRequest).where(
                ToolApprovalRequest.user_id == user.id,
                ToolApprovalRequest.tool_group == group,
                ToolApprovalRequest.tool_name == tool,
                ToolApprovalRequest.status == "pending",
            )
        )
    ).scalar_one_or_none()
    if existing is None:
        session.add(
            ToolApprovalRequest(
                user_id=user.id,
                tool_group=group,
                tool_name=tool,
                reason=str(params.get("reason") or ""),
                status="pending",
            )
        )

    row = (
        await session.execute(
            select(UserToolPermission).where(
                UserToolPermission.user_id == user.id,
                UserToolPermission.tool_group == group,
                UserToolPermission.tool_name == tool,
            )
        )
    ).scalar_one_or_none()
    if row is None:
        session.add(
            UserToolPermission(
                user_id=user.id,
                tool_group=group,
                tool_name=tool,
                enabled=True,
                require_approval=True,
                approval_status="pending",
                approval_sources=json.dumps({"superadmin": True}),
                granted_by=None,
            )
        )
    else:
        row.approval_status = "pending"
    await session.commit()
    return await async_tool_view({"session": session, "user": user})


async def async_list_approvals(params: dict) -> list[dict]:
    """列出待审批工具申请

    参数：session / actor
    """
    from app.models import ToolApprovalRequest
    from app.services.account.user.tree import async_descendants

    session: AsyncSession = params["session"]
    actor: User = params["actor"]
    stmt = select(ToolApprovalRequest).where(ToolApprovalRequest.status == "pending")
    if actor.role != "super_admin":
        users = await async_descendants({"session": session, "user_id": actor.id})
        ids = [u.id for u in users]
        if not ids:
            return []
        stmt = stmt.where(ToolApprovalRequest.user_id.in_(ids))
    rows = (await session.execute(stmt.order_by(ToolApprovalRequest.created_at.desc()))).scalars().all()
    names = {}
    if rows:
        users = (
            await session.execute(select(User).where(User.id.in_([r.user_id for r in rows])))
        ).scalars().all()
        names = {u.id: (u.nickname or u.username) for u in users}
    return [
        {
            "id": r.id,
            "user_id": r.user_id,
            "user_name": names.get(r.user_id, r.user_id),
            "tool_group": r.tool_group,
            "tool_name": r.tool_name,
            "reason": r.reason,
            "status": r.status,
            "created_at": r.created_at.isoformat() if r.created_at else None,
        }
        for r in rows
    ]


async def async_decide_approval(params: dict) -> dict:
    """通过或拒绝工具审批

    参数：session / actor / request_id / approve
    """
    from app.models import ToolApprovalRequest

    session: AsyncSession = params["session"]
    actor: User = params["actor"]
    request = await session.get(ToolApprovalRequest, params["request_id"])
    if request is None:
        raise ApiError("审批请求不存在", code=404)
    if request.status != "pending":
        raise ApiError("该申请已处理")
    if actor.role != "super_admin" and not await async_is_descendant(
        {"session": session, "ancestor_id": actor.id, "target_id": request.user_id}
    ):
        raise ApiError("该申请不在您的管辖范围内", code=403)
    approve = bool(params.get("approve"))
    request.status = "approved" if approve else "denied"
    request.approved_by = actor.id
    request.decided_at = __import__("datetime").datetime.now(__import__("datetime").timezone.utc)

    row = (
        await session.execute(
            select(UserToolPermission).where(
                UserToolPermission.user_id == request.user_id,
                UserToolPermission.tool_group == request.tool_group,
                UserToolPermission.tool_name == request.tool_name,
            )
        )
    ).scalar_one_or_none()
    if row is not None:
        row.approval_status = "approved" if approve else "denied"
    await session.commit()
    return {"request_id": request.id, "status": request.status}


async def async_set_tool_approval(params: dict) -> dict:
    """设置某工具是否需要审批（按层级来源独立记录）。

    - 审批要求与“是否可使用”相互独立：不会因为开启审批而授予工具，
      也不会因为关闭审批而改变已有授权/收窄状态；
    - source 区分 superadmin / leader / self；各层级可独立收紧，
      任一来源为 true 即需要审批，低层级不能覆盖关闭高层级的要求。

    参数：session / target / group / tool / require_approval /
          source（默认 superadmin）/ actor_id（可选）
    """
    session: AsyncSession = params["session"]
    target: User = params["target"]
    group: str = str(params.get("group") or "")
    tool: str = str(params.get("tool") or "")
    required = bool(params.get("require_approval"))
    source = str(params.get("source") or "superadmin")
    if source not in ("superadmin", "leader", "self"):
        raise ApiError("不支持的审批层级")
    if not is_valid(group, tool):
        raise ApiError("未知工具或工具组")
    row = (
        await session.execute(
            select(UserToolPermission).where(
                UserToolPermission.user_id == target.id,
                UserToolPermission.tool_group == group,
                UserToolPermission.tool_name == tool,
            )
        )
    ).scalar_one_or_none()
    if row is None:
        view = await async_tool_view({"session": session, "user": target})
        granted = False
        for item_group in view["groups"]:
            if item_group["name"] != group:
                continue
            if not tool:
                granted = bool(item_group["granted"])
                break
            for item in item_group["tools"]:
                if item["name"] == tool:
                    granted = bool(item["granted"])
                    break
        row = UserToolPermission(
            user_id=target.id,
            tool_group=group,
            tool_name=tool,
            enabled=granted,
            require_approval=False,
            approval_status="approved",
            approval_sources="{}",
            granted_by=None,
        )
        session.add(row)
    _set_approval_sources(row, source, required)
    await add_audit(
        {
            "session": session,
            "user_id": target.id,
            "actor_id": params.get("actor_id") or target.id,
            "action": "set_approval",
            "tool_group": group,
            "tool_name": tool,
            "after": json.dumps(
                {"require_approval": required, "source": source},
                ensure_ascii=False,
            ),
        }
    )
    await session.commit()
    return await async_tool_view({"session": session, "user": target})


async def async_set_self_tool_approval(params: dict) -> dict:
    """本人设置自己工具是否需要审批（仅控制 self 层级，不能关闭上级要求）。"""
    return await async_set_tool_approval(
        {
            "session": params["session"],
            "target": params["user"],
            "group": params.get("group"),
            "tool": params.get("tool"),
            "require_approval": params.get("require_approval"),
            "source": "self",
            "actor_id": params["user"].id,
        }
    )


async def async_bulk_narrow_tools(params: dict) -> dict:
    """批量开启/关闭工具可使用（本人/上级收窄，只能恢复自己收窄的工具）。

    参数：session / actor / target_id / enabled
    """
    session: AsyncSession = params["session"]
    actor: User = params["actor"]
    target_id: str = str(params.get("target_id") or "")
    enabled = bool(params.get("enabled"))
    if target_id != actor.id:
        if actor.role != "super_admin" and not await async_is_descendant(
            {"session": session, "ancestor_id": actor.id, "target_id": target_id}
        ):
            raise ApiError("只能管理自己的下属", code=403)
    target = await session.get(User, target_id)
    if target is None:
        raise ApiError("用户不存在", code=404)
    view = await async_tool_view({"session": session, "user": target})
    rows = (
        await session.execute(
            select(UserToolPermission).where(UserToolPermission.user_id == target.id)
        )
    ).scalars().all()
    row_map = {(row.tool_group, row.tool_name): row for row in rows}

    async def _restore_owned(row: UserToolPermission) -> None:
        if row.granted_by != actor.id:
            return
        if row.require_approval:
            row.enabled = True
            row.granted_by = None
        else:
            await session.delete(row)

    for group in view["groups"]:
        group_name = group["name"]
        if enabled:
            group_row = row_map.get((group_name, ""))
            if group_row is not None and not group_row.enabled:
                await _restore_owned(group_row)
        for tool in group["tools"]:
            key = (group_name, tool["name"])
            row = row_map.get(key)
            if enabled:
                if row is not None and not row.enabled:
                    await _restore_owned(row)
            else:
                if not tool["granted"]:
                    continue
                if row is None:
                    session.add(
                        UserToolPermission(
                            user_id=target.id,
                            tool_group=group_name,
                            tool_name=tool["name"],
                            enabled=False,
                            granted_by=actor.id,
                        )
                    )
                else:
                    row.enabled = False
                    row.granted_by = actor.id
    await add_audit(
        {
            "session": session,
            "user_id": target.id,
            "actor_id": actor.id,
            "action": "bulk_grant_tool" if enabled else "bulk_narrow_tool",
            "after": snapshot({"enabled": enabled}),
        }
    )
    await session.commit()
    return await async_tool_view({"session": session, "user": target})


async def async_bulk_set_approval(params: dict) -> dict:
    """批量设置所有工具是否需要审批（按层级来源独立记录，不改变可使用授权）。

    参数：session / target / require_approval / source（superadmin/leader/self）/ actor_id
    """
    session: AsyncSession = params["session"]
    target: User = params["target"]
    required = bool(params.get("require_approval"))
    source = str(params.get("source") or "superadmin")
    if source not in ("superadmin", "leader", "self"):
        raise ApiError("不支持的审批层级")
    view = await async_tool_view({"session": session, "user": target})
    granted_map = {
        (group["name"], tool["name"]): bool(tool["granted"])
        for group in view["groups"]
        for tool in group["tools"]
    }
    rows = (
        await session.execute(
            select(UserToolPermission).where(UserToolPermission.user_id == target.id)
        )
    ).scalars().all()
    row_map = {(row.tool_group, row.tool_name): row for row in rows}
    if not required:
        # 清理组级审批行上的当前层级来源，避免遗留组级要求
        for (group_name, tool_name), row in list(row_map.items()):
            if not tool_name:
                _set_approval_sources(row, source, False)
    for group in TOOL_GROUPS:
        group_name = group["name"]
        for tool in group["tools"]:
            tool_name = tool["name"]
            key = (group_name, tool_name)
            row = row_map.get(key)
            if required:
                if row is None:
                    row = UserToolPermission(
                        user_id=target.id,
                        tool_group=group_name,
                        tool_name=tool_name,
                        enabled=granted_map.get(key, False),
                        require_approval=False,
                        approval_status="approved",
                        approval_sources="{}",
                        granted_by=None,
                    )
                    session.add(row)
                _set_approval_sources(row, source, True)
            elif row is not None:
                _set_approval_sources(row, source, False)
    await add_audit(
        {
            "session": session,
            "user_id": target.id,
            "actor_id": params.get("actor_id") or target.id,
            "action": "bulk_set_approval",
            "after": json.dumps(
                {"require_approval": required, "source": source},
                ensure_ascii=False,
            ),
        }
    )
    await session.commit()
    return await async_tool_view({"session": session, "user": target})
