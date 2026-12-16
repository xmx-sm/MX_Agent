"""工具“可使用”与“需审批”双开关独立性测试。"""

from __future__ import annotations

import uuid

import pytest
from fastapi.testclient import TestClient

from app.core.config import settings
from app.main import app


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as test_client:
        yield test_client


def _login(client: TestClient, account: str, password: str = "Test123456!") -> dict:
    response = client.post(
        "/api/auth/login", json={"account": account, "password": password}
    )
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['data']['access_token']}"}


def _admin_headers(client: TestClient) -> dict:
    return _login(
        client, settings.seed_admin_username, settings.seed_admin_password
    )


def _create_user(client: TestClient, admin: dict) -> tuple[str, dict]:
    username = f"ts_{uuid.uuid4().hex[:10]}"
    response = client.post(
        "/api/admin/users",
        headers=admin,
        json={
            "username": username,
            "password": "Test123456!",
            "nickname": username,
            "role": "user",
        },
    )
    assert response.status_code == 200, response.text
    return response.json()["data"]["id"], _login(client, username)


def _tool(data: dict, group_name: str, tool_name: str) -> dict:
    for group in data["groups"]:
        if group["name"] != group_name:
            continue
        for tool in group["tools"]:
            if tool["name"] == tool_name:
                return tool
    raise AssertionError((group_name, tool_name))


def test_available_and_require_approval_are_independent(client):
    admin = _admin_headers(client)
    user_id, user_headers = _create_user(client, admin)

    base = client.get(f"/api/admin/users/{user_id}/tools", headers=admin).json()["data"]
    tool = _tool(base, "db", "async_db_tools")
    assert tool["granted"] is True and tool["available"] is True
    assert tool["enabled"] is True
    assert tool["require_approval"] is False

    # 工具可使用，但单独开启“需审批”：授权仍在，调用时需确认/审批而非从 Toolkit 移除
    marked = client.post(
        f"/api/admin/users/{user_id}/tools/approval-required",
        headers=admin,
        json={"group": "db", "tool": "async_db_tools", "require_approval": True},
    )
    assert marked.status_code == 200, marked.text
    tool = _tool(marked.json()["data"], "db", "async_db_tools")
    assert tool["granted"] is True and tool["available"] is True
    assert tool["require_approval"] is True
    assert tool["approval_status"] == "pending"
    assert tool["approval_sources"].get("superadmin") is True
    assert tool["enabled"] is True

    # 用户申请 -> 管理员通过后，可使用 + 需审批 同时为真
    requested = client.post(
        "/api/tools/mine/request",
        headers=user_headers,
        json={"group": "db", "tool": "async_db_tools", "reason": "测试"},
    )
    assert requested.status_code == 200, requested.text
    approvals = client.get("/api/tools/approvals", headers=admin).json()["data"]
    approval = next(item for item in approvals if item["user_id"] == user_id)
    decided = client.post(
        f"/api/tools/approvals/{approval['id']}/decide",
        headers=admin,
        json={"approve": True},
    )
    assert decided.status_code == 200, decided.text
    view = client.get(f"/api/admin/users/{user_id}/tools", headers=admin).json()["data"]
    tool = _tool(view, "db", "async_db_tools")
    assert tool["available"] is True
    assert tool["require_approval"] is True
    assert tool["approval_status"] == "approved"
    assert tool["enabled"] is True

    # 关闭“可使用”（custom 模式未授权），但保留审批要求：不可用且未授权
    saved = client.put(
        f"/api/admin/users/{user_id}/tools",
        headers=admin,
        json={"mode": "custom", "items": [{"group": "mail", "tool": ""}]},
    )
    assert saved.status_code == 200, saved.text
    view = saved.json()["data"]
    assert _tool(view, "db", "async_db_tools")["available"] is False
    assert _tool(view, "db", "async_db_tools")["require_approval"] is True
    assert _tool(view, "mail", "async_email_tools")["available"] is True
    assert _tool(view, "mail", "async_email_tools")["require_approval"] is False

    # 再授权 db.async_db_tools 时，之前保存的审批要求不会丢失
    re_granted = client.put(
        f"/api/admin/users/{user_id}/tools",
        headers=admin,
        json={
            "mode": "custom",
            "items": [
                {"group": "mail", "tool": ""},
                {"group": "db", "tool": "async_db_tools"},
            ],
        },
    )
    assert re_granted.status_code == 200, re_granted.text
    tool = _tool(re_granted.json()["data"], "db", "async_db_tools")
    assert tool["available"] is True
    assert tool["require_approval"] is True
    assert tool["approval_status"] == "approved"

    # 超管关闭自己的审批要求后，上级仍可独立开启；超管关闭不能覆盖上级要求
    cleared = client.post(
        f"/api/admin/users/{user_id}/tools/approval-required",
        headers=admin,
        json={"group": "db", "tool": "async_db_tools", "require_approval": False},
    )
    assert cleared.status_code == 200, cleared.text
    tool = _tool(cleared.json()["data"], "db", "async_db_tools")
    assert tool["require_approval"] is False and tool["enabled"] is True

    leader_on = client.post(
        f"/api/tools/team/{user_id}/approval-required",
        headers=admin,
        json={"group": "db", "tool": "async_db_tools", "require_approval": True},
    )
    assert leader_on.status_code == 200, leader_on.text
    tool = _tool(leader_on.json()["data"], "db", "async_db_tools")
    assert tool["require_approval"] is True
    assert tool["approval_sources"].get("leader") is True
    assert tool["approval_locked"] is True

    # 超管关闭自己的 source 不会覆盖 leader 的审批要求
    super_off = client.post(
        f"/api/admin/users/{user_id}/tools/approval-required",
        headers=admin,
        json={"group": "db", "tool": "async_db_tools", "require_approval": False},
    )
    assert super_off.status_code == 200, super_off.text
    assert _tool(super_off.json()["data"], "db", "async_db_tools")["require_approval"] is True

    leader_off = client.post(
        f"/api/tools/team/{user_id}/approval-required",
        headers=admin,
        json={"group": "db", "tool": "async_db_tools", "require_approval": False},
    )
    assert leader_off.status_code == 200, leader_off.text
    assert _tool(leader_off.json()["data"], "db", "async_db_tools")["require_approval"] is False

    # 本人也可逐级收紧自己的审批要求；但上级已要求时本人不能关闭
    self_on = client.post(
        "/api/tools/mine/approval-required",
        headers=user_headers,
        json={"group": "db", "tool": "async_db_tools", "require_approval": True},
    )
    assert self_on.status_code == 200, self_on.text
    tool = _tool(self_on.json()["data"], "db", "async_db_tools")
    assert tool["require_approval"] is True
    assert tool["approval_sources"].get("self") is True
    assert tool["approval_locked"] is False
    self_off = client.post(
        "/api/tools/mine/approval-required",
        headers=user_headers,
        json={"group": "db", "tool": "async_db_tools", "require_approval": False},
    )
    assert self_off.status_code == 200, self_off.text
    assert _tool(self_off.json()["data"], "db", "async_db_tools")["require_approval"] is False

    admin_on = client.post(
        f"/api/admin/users/{user_id}/tools/approval-required",
        headers=admin,
        json={"group": "db", "tool": "async_db_tools", "require_approval": True},
    )
    assert admin_on.status_code == 200, admin_on.text
    user_off = client.post(
        "/api/tools/mine/approval-required",
        headers=user_headers,
        json={"group": "db", "tool": "async_db_tools", "require_approval": False},
    )
    assert user_off.status_code == 200, user_off.text
    tool = _tool(user_off.json()["data"], "db", "async_db_tools")
    assert tool["require_approval"] is True
    assert tool["approval_locked"] is True

    # 普通用户不能调用管理端审批开关
    forbidden = client.post(
        f"/api/admin/users/{user_id}/tools/approval-required",
        headers=user_headers,
        json={"group": "db", "tool": "async_db_tools", "require_approval": True},
    )
    assert forbidden.status_code == 403


def test_require_approval_produces_confirmation_even_for_readonly_tools(client):
    """需审批工具必须触发框架 RequireUserConfirmEvent（含 Read 等只读工具）。"""
    admin = _admin_headers(client)
    user_id, user_headers = _create_user(client, admin)
    conv = client.post(
        "/api/agent/conversations", headers=user_headers, json={"title": "confirm"}
    ).json()["data"]["id"]

    # 对基础只读工具 Read 开启需审批
    marked = client.post(
        f"/api/admin/users/{user_id}/tools/approval-required",
        headers=admin,
        json={"group": "basic", "tool": "Read", "require_approval": True},
    )
    assert marked.status_code == 200, marked.text
    view = client.get(f"/api/admin/users/{user_id}/tools", headers=admin).json()["data"]
    tool = _tool(view, "basic", "Read")
    assert tool["require_approval"] is True and tool["enabled"] is True

    import asyncio

    from app.services.agent.runtime.confirmations import async_chat_permission_config
    from scope.permission.bundle import async_build_permission_bundle

    async def scenario():
        from agentscope.permission import PermissionBehavior, PermissionEngine
        from agentscope.tool import FunctionTool

        from app.core.database import AsyncSessionLocal
        from app.models import User

        async with AsyncSessionLocal() as session:
            user = await session.get(User, user_id)
            cfg = await async_chat_permission_config(
                {"session": session, "user": user, "conversation_id": conv}
            )
        assert cfg["tool_approval"].get("Read") == "ask"
        assert "Read" in cfg["permission"]["ask"]
        bundle = await async_build_permission_bundle(cfg["permission"])

        async def read_call(**kwargs):
            """readonly dummy"""
            return {"code": 200}

        tool = FunctionTool(
            read_call,
            name="Read",
            description="readonly",
            input_schema={"type": "object", "properties": {}},
            is_read_only=True,
        )
        decision = await PermissionEngine(
            bundle["permission_context"]
        ).check_permission(tool, {})
        assert decision.behavior == PermissionBehavior.ASK

    asyncio.run(scenario())


def test_default_policy_supports_approval_switch(client):
    admin = _admin_headers(client)
    original = client.get("/api/admin/tool-policy", headers=admin).json()["data"]
    try:
        saved = client.put(
            "/api/admin/tool-policy",
            headers=admin,
            json={
                "new_user_mode": "all",
                "items": [],
                "approvals": [{"group": "mail", "tool": "async_email_tools"}],
            },
        )
        assert saved.status_code == 200, saved.text
        defaults = client.get("/api/admin/tool-policy/defaults", headers=admin).json()["data"]
        assert _tool(defaults, "mail", "async_email_tools")["require_approval"] is True
        assert _tool(defaults, "db", "async_db_tools")["require_approval"] is False

        user_id, _ = _create_user(client, admin)
        view = client.get(f"/api/admin/users/{user_id}/tools", headers=admin).json()["data"]
        tool = _tool(view, "mail", "async_email_tools")
        assert tool["granted"] is True
        assert tool["available"] is True
        assert tool["require_approval"] is True
        assert tool["approval_status"] == "pending"
        assert tool["approval_sources"].get("superadmin") is True
        assert tool["enabled"] is True
    finally:
        client.put(
            "/api/admin/tool-policy",
            headers=admin,
            json={
                "new_user_mode": original.get("new_user_mode", "all"),
                "items": original.get("default_grants") or [],
                "approvals": original.get("default_approvals") or [],
            },
        )


def test_bulk_enable_disable_all_tools_and_approvals(client):
    admin = _admin_headers(client)
    user_id, user_headers = _create_user(client, admin)

    def all_tools(view: dict) -> list[dict]:
        return [
            tool
            for group in view["groups"]
            for tool in group["tools"]
        ]

    # 超管一键开启所有审批
    marked = client.post(
        f"/api/admin/users/{user_id}/tools/bulk",
        headers=admin,
        json={"scope": "approval", "enabled": True},
    )
    assert marked.status_code == 200, marked.text
    view = marked.json()["data"]
    tools = all_tools(view)
    assert tools and all(tool["require_approval"] for tool in tools)
    assert all(tool["approval_sources"].get("superadmin") for tool in tools)
    assert all(tool["available"] for tool in tools)

    # 一键关闭所有工具可使用：全部不可用，但审批要求保留
    closed = client.post(
        f"/api/admin/users/{user_id}/tools/bulk",
        headers=admin,
        json={"scope": "available", "enabled": False},
    )
    assert closed.status_code == 200, closed.text
    view = closed.json()["data"]
    assert view["mode"] == "custom"
    assert view["enabled_count"] == 0
    assert all(not tool["available"] for tool in all_tools(view))
    assert all(tool["require_approval"] for tool in all_tools(view))

    # 一键开启所有工具可使用：全部可用，审批要求仍保留
    opened = client.post(
        f"/api/admin/users/{user_id}/tools/bulk",
        headers=admin,
        json={"scope": "available", "enabled": True},
    )
    assert opened.status_code == 200, opened.text
    view = opened.json()["data"]
    assert view["mode"] == "all"
    assert view["enabled_count"] == view["total_count"]
    assert all(tool["available"] for tool in all_tools(view))
    assert all(tool["require_approval"] for tool in all_tools(view))

    # 超管一键关闭所有审批
    cleared = client.post(
        f"/api/admin/users/{user_id}/tools/bulk",
        headers=admin,
        json={"scope": "approval", "enabled": False},
    )
    assert cleared.status_code == 200, cleared.text
    assert all(not tool["require_approval"] for tool in all_tools(cleared.json()["data"]))

    # 本人一键关闭/开启所有工具、审批
    self_closed = client.post(
        "/api/tools/mine/bulk",
        headers=user_headers,
        json={"scope": "available", "enabled": False},
    )
    assert self_closed.status_code == 200, self_closed.text
    assert all(not tool["available"] for tool in all_tools(self_closed.json()["data"]))
    self_opened = client.post(
        "/api/tools/mine/bulk",
        headers=user_headers,
        json={"scope": "available", "enabled": True},
    )
    assert self_opened.status_code == 200, self_opened.text
    assert all(tool["available"] for tool in all_tools(self_opened.json()["data"]))
    self_appr_on = client.post(
        "/api/tools/mine/bulk",
        headers=user_headers,
        json={"scope": "approval", "enabled": True},
    )
    assert self_appr_on.status_code == 200, self_appr_on.text
    assert all(
        tool["require_approval"] and tool["approval_sources"].get("self")
        for tool in all_tools(self_appr_on.json()["data"])
    )
    self_appr_off = client.post(
        "/api/tools/mine/bulk",
        headers=user_headers,
        json={"scope": "approval", "enabled": False},
    )
    assert self_appr_off.status_code == 200, self_appr_off.text
    assert all(not tool["require_approval"] for tool in all_tools(self_appr_off.json()["data"]))

    # 上级批量审批接口
    leader_on = client.post(
        f"/api/tools/team/{user_id}/bulk",
        headers=admin,
        json={"scope": "approval", "enabled": True},
    )
    assert leader_on.status_code == 200, leader_on.text
    assert all(
        tool["require_approval"] and tool["approval_sources"].get("leader")
        for tool in all_tools(leader_on.json()["data"])
    )
    leader_off = client.post(
        f"/api/tools/team/{user_id}/bulk",
        headers=admin,
        json={"scope": "approval", "enabled": False},
    )
    assert leader_off.status_code == 200, leader_off.text
    assert all(not tool["require_approval"] for tool in all_tools(leader_off.json()["data"]))

    # 非法 scope
    assert (
        client.post(
            "/api/tools/mine/bulk",
            headers=user_headers,
            json={"scope": "bad", "enabled": True},
        ).status_code
        == 400
    )

    client.delete(f"/api/admin/users/{user_id}", headers=admin)
