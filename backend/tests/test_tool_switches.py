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

    # 工具可使用，但单独开启“需审批”：授权仍在，审批通过前不实际生效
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
    assert tool["enabled"] is False

    # 用户申请 -> 管理员通过后，可使用 + 需审批 同时为真，且工具实际生效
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

    # 上级/管理端可独立关闭审批要求，不影响可使用
    team = client.post(
        f"/api/tools/team/{user_id}/approval-required",
        headers=admin,
        json={"group": "db", "tool": "async_db_tools", "require_approval": False},
    )
    assert team.status_code == 200, team.text
    tool = _tool(team.json()["data"], "db", "async_db_tools")
    assert tool["available"] is True
    assert tool["require_approval"] is False
    assert tool["enabled"] is True

    # 普通用户不能调用管理端审批开关
    forbidden = client.post(
        f"/api/admin/users/{user_id}/tools/approval-required",
        headers=user_headers,
        json={"group": "db", "tool": "async_db_tools", "require_approval": True},
    )
    assert forbidden.status_code == 403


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
        assert tool["enabled"] is False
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
