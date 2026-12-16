"""上级为下级配置 MCP/凭证、超管多系统默认配置与私有隔离测试。"""

from __future__ import annotations

import asyncio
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
    return _login(client, settings.seed_admin_username, settings.seed_admin_password)


def _create_user(
    client: TestClient, admin: dict, role: str = "user", leader_id: str | None = None
) -> tuple[str, dict]:
    username = f"tm_{uuid.uuid4().hex[:10]}"
    payload = {
        "username": username,
        "password": "Test123456!",
        "nickname": username,
        "role": role,
    }
    if leader_id:
        payload["leader_id"] = leader_id
    response = client.post("/api/admin/users", headers=admin, json=payload)
    assert response.status_code == 200, response.text
    return response.json()["data"]["id"], _login(client, username)


def test_leader_can_manage_assigned_mcp_and_credentials_but_not_personal(
    client, monkeypatch
):
    monkeypatch.setenv("AGENT_SCOPE_ALLOW_INTERNAL_URLS", "true")
    admin = _admin_headers(client)
    leader_id, leader_headers = _create_user(client, admin, role="admin")
    sub_id, sub_headers = _create_user(client, admin, role="user", leader_id=leader_id)
    other_id, other_headers = _create_user(client, admin, role="user")

    # 上级为下级创建 MCP
    assigned_mcp = client.post(
        f"/api/tools/team/{sub_id}/mcps",
        headers=leader_headers,
        json={
            "name": "上级分配的MCP",
            "mcp_type": "http",
            "url": "http://127.0.0.1:8000/mcp/leader",
            "headers": {"X-Token": "leader-token"},
            "is_active": True,
        },
    )
    assert assigned_mcp.status_code == 200, assigned_mcp.text
    assigned_mcp_data = assigned_mcp.json()["data"]
    assert assigned_mcp_data["scope"] == "assigned"

    # 下级自己的私有 MCP
    personal_mcp = client.post(
        "/api/agent/mcps",
        headers=sub_headers,
        json={
            "name": "下级私有MCP",
            "mcp_type": "http",
            "url": "http://127.0.0.1:8000/mcp/personal",
        },
    )
    assert personal_mcp.status_code == 200, personal_mcp.text
    personal_mcp_data = personal_mcp.json()["data"]
    assert personal_mcp_data["scope"] == "user"

    # 下级能看到自己的私有 + 上级分配的
    sub_mcps = client.get("/api/agent/mcps", headers=sub_headers).json()["data"]
    names_scopes = {item["name"]: item["scope"] for item in sub_mcps}
    assert names_scopes["上级分配的MCP"] == "assigned"
    assert names_scopes["下级私有MCP"] == "user"

    # 上级只看得到自己分配的 MCP，看不到下级私有 MCP
    team_mcps = client.get(f"/api/tools/team/{sub_id}/mcps", headers=leader_headers).json()["data"]
    assert [item["name"] for item in team_mcps] == ["上级分配的MCP"]
    assert all(item["scope"] == "assigned" for item in team_mcps)

    # 上级不能删除下级私有 MCP；不能管理非下属
    assert (
        client.delete(
            f"/api/tools/team/{sub_id}/mcps/{personal_mcp_data['id']}",
            headers=leader_headers,
        ).status_code
        == 404
    )
    assert client.get(f"/api/tools/team/{other_id}/mcps", headers=leader_headers).status_code == 403

    # 上级为下级创建凭证配置并设为默认
    assigned_cred = client.post(
        f"/api/tools/team/{sub_id}/credential-profiles",
        headers=leader_headers,
        json={
            "category": "email",
            "name": "上级邮箱1",
            "description": "上级分配给下级的客服邮箱",
            "config": {
                "smtp_host": "smtp-leader.example.com",
                "smtp_port": 465,
                "host_user": "leader-assigned@example.com",
                "password": "leader-secret",
                "use_tls": True,
            },
            "set_default": True,
        },
    )
    assert assigned_cred.status_code == 200, assigned_cred.text
    assigned_cred_data = assigned_cred.json()["data"]
    assert assigned_cred_data["scope"] == "assigned"

    personal_cred = client.post(
        "/api/agent/credential-profiles",
        headers=sub_headers,
        json={
            "category": "email",
            "name": "下级私有邮箱",
            "description": "仅自己可见",
            "config": {
                "smtp_host": "smtp-self.example.com",
                "smtp_port": 465,
                "host_user": "self@example.com",
                "password": "self-secret",
            },
        },
    )
    assert personal_cred.status_code == 200, personal_cred.text
    personal_cred_data = personal_cred.json()["data"]
    assert personal_cred_data["scope"] == "user"

    # 下级自己的凭据列表包含私有 + 上级分配；上级团队列表只包含分配的
    sub_creds = client.get(
        "/api/agent/credential-profiles", headers=sub_headers, params={"category": "email"}
    ).json()["data"]
    cred_names = {item["name"]: item["scope"] for item in sub_creds}
    assert cred_names["上级邮箱1"] == "assigned"
    assert cred_names["下级私有邮箱"] == "user"

    team_creds = client.get(
        f"/api/tools/team/{sub_id}/credential-profiles",
        headers=leader_headers,
        params={"category": "email"},
    ).json()["data"]
    assert [item["name"] for item in team_creds] == ["上级邮箱1"]
    assert all(item["scope"] == "assigned" for item in team_creds)

    # 上级不能删除下级私有的凭证配置
    assert (
        client.delete(
            f"/api/tools/team/{sub_id}/credential-profiles/{personal_cred_data['id']}",
            headers=leader_headers,
        ).status_code
        == 404
    )

    # 上级配置的凭证仅作为下级可选配置，不强制设为下级默认（选择权归下级）
    sub_view = client.get("/api/agent/tool-config/email", headers=sub_headers).json()["data"]
    assert sub_view["use_default"] is True
    assert sub_view["profile_id"] == ""
    assert sub_view["effective"]["smtp_host"] != "smtp-leader.example.com"

    # 下级自己去选择上级分配的凭证
    chosen = client.put(
        "/api/agent/tool-config/email",
        headers=sub_headers,
        json={"use_default": False, "profile_id": assigned_cred_data["id"]},
    )
    assert chosen.status_code == 200, chosen.text
    sub_view = chosen.json()["data"]
    assert sub_view["profile_id"] == assigned_cred_data["id"]
    assert sub_view["profile_name"] == "上级邮箱1"
    assert sub_view["effective"]["smtp_host"] == "smtp-leader.example.com"

    # 上级可删除自己分配的 MCP / 凭证配置
    assert (
        client.delete(
            f"/api/tools/team/{sub_id}/mcps/{assigned_mcp_data['id']}",
            headers=leader_headers,
        ).status_code
        == 200
    )
    assert (
        client.delete(
            f"/api/tools/team/{sub_id}/credential-profiles/{assigned_cred_data['id']}",
            headers=leader_headers,
        ).status_code
        == 200
    )
    after = client.get("/api/agent/tool-config/email", headers=sub_headers).json()["data"]
    assert after["use_default"] is True

    for uid in (leader_id, sub_id, other_id):
        client.delete(f"/api/admin/users/{uid}", headers=admin)


def test_system_default_multiple_credentials_and_mcps(client, monkeypatch):
    monkeypatch.setenv("AGENT_SCOPE_ALLOW_INTERNAL_URLS", "true")
    admin = _admin_headers(client)
    user_id, user_headers = _create_user(client, admin)

    # 普通用户不能管理系统默认配置
    assert client.get("/api/admin/credential-profiles", headers=user_headers).status_code == 403
    assert client.get("/api/admin/mcps", headers=user_headers).status_code == 403

    # 超管创建多份系统默认邮箱凭证
    sys1 = client.post(
        "/api/admin/credential-profiles",
        headers=admin,
        json={
            "category": "email",
            "name": "系统邮箱1",
            "description": "系统默认客服邮箱",
            "ai_readable": True,
            "is_default": True,
            "config": {
                "smtp_host": "smtp-sys1.example.com",
                "smtp_port": 465,
                "host_user": "sys1@example.com",
                "password": "sys1-secret",
                "use_tls": True,
            },
        },
    )
    assert sys1.status_code == 200, sys1.text
    sys1_data = sys1.json()["data"]
    assert sys1_data["scope"] == "system"
    assert sys1_data["is_default"] is True

    sys2 = client.post(
        "/api/admin/credential-profiles",
        headers=admin,
        json={
            "category": "email",
            "name": "系统邮箱2",
            "description": "系统默认财务邮箱",
            "ai_readable": True,
            "is_default": False,
            "config": {
                "smtp_host": "smtp-sys2.example.com",
                "smtp_port": 465,
                "host_user": "sys2@example.com",
                "password": "sys2-secret",
                "use_tls": True,
            },
        },
    )
    assert sys2.status_code == 200, sys2.text
    sys2_data = sys2.json()["data"]

    listed = client.get(
        "/api/admin/credential-profiles", headers=admin, params={"category": "email"}
    ).json()["data"]
    sys_names = [item["name"] for item in listed]
    assert sys_names.count("系统邮箱1") == 1 and sys_names.count("系统邮箱2") == 1
    assert len([item for item in listed if item["name"].startswith("系统邮箱")]) == 2

    # 普通用户跟随系统默认时生效第一份默认配置
    view = client.get("/api/agent/tool-config/email", headers=user_headers).json()["data"]
    assert view["effective"]["smtp_host"] == "smtp-sys1.example.com"
    assert any(item["name"] == "系统邮箱2" for item in view["system_profiles"])

    # 切换系统默认到第二份
    switched = client.post(
        "/api/admin/credential-profiles",
        headers=admin,
        json={
            "id": sys2_data["id"],
            "category": "email",
            "name": "系统邮箱2",
            "description": "系统默认财务邮箱",
            "ai_readable": True,
            "is_default": True,
            "config": {
                "smtp_host": "smtp-sys2.example.com",
                "smtp_port": 465,
                "host_user": "sys2@example.com",
                "password": "******",
                "use_tls": True,
            },
        },
    )
    assert switched.status_code == 200, switched.text
    view2 = client.get("/api/agent/tool-config/email", headers=user_headers).json()["data"]
    assert view2["effective"]["smtp_host"] == "smtp-sys2.example.com"

    # 下级可在凭证选择接口获取系统默认 + 个人/上级分配的可读配置
    selectable = client.get(
        "/api/agent/credential-profiles",
        headers=user_headers,
        params={"category": "email", "include_system": True},
    ).json()["data"]
    selectable_names = {item["name"]: item["scope"] for item in selectable}
    assert selectable_names.get("系统邮箱1") == "system"
    assert selectable_names.get("系统邮箱2") == "system"

    # 子智能体也可以绑定系统默认凭证配置
    sub_sys = client.post(
        "/api/agent/subagents",
        headers=user_headers,
        json={
            "name": "系统凭证子智能体",
            "system_prompt": "你是助手",
            "credential_profile_ids": {"email": sys1_data["id"]},
            "tools": ["async_email_tools"],
        },
    )
    assert sub_sys.status_code == 200, sub_sys.text
    assert sub_sys.json()["data"]["credential_profile_ids"]["email"] == sys1_data["id"]

    # 下级可以自行选择使用哪份系统默认可读凭证（不是系统默认那份也可以选）
    picked = client.put(
        "/api/agent/tool-config/email",
        headers=user_headers,
        json={"use_default": False, "profile_id": sys1_data["id"]},
    )
    assert picked.status_code == 200, picked.text
    picked_data = picked.json()["data"]
    assert picked_data["profile_id"] == sys1_data["id"]
    assert picked_data["effective"]["smtp_host"] == "smtp-sys1.example.com"
    # 下级改回跟随系统默认
    back_default = client.put(
        "/api/agent/tool-config/email",
        headers=user_headers,
        json={"use_default": True},
    )
    assert back_default.status_code == 200
    assert back_default.json()["data"]["effective"]["smtp_host"] == "smtp-sys2.example.com"

    # 超管创建多个系统默认 MCP
    sys_mcp1 = client.post(
        "/api/admin/mcps",
        headers=admin,
        json={
            "name": "系统MCP1",
            "mcp_type": "http",
            "url": "http://127.0.0.1:8000/mcp/sys1",
            "headers": {"X-Sys": "1"},
            "is_active": True,
        },
    )
    assert sys_mcp1.status_code == 200, sys_mcp1.text
    sys_mcp2 = client.post(
        "/api/admin/mcps",
        headers=admin,
        json={
            "name": "系统MCP2",
            "mcp_type": "http",
            "url": "http://127.0.0.1:8000/mcp/sys2",
            "is_active": True,
        },
    )
    assert sys_mcp2.status_code == 200, sys_mcp2.text
    admin_mcps = client.get("/api/admin/mcps", headers=admin).json()["data"]
    admin_names = [item["name"] for item in admin_mcps]
    assert "系统MCP1" in admin_names and "系统MCP2" in admin_names

    # 普通用户运行时能拿到系统默认 MCP，也能拿到自己的凭证配置可选列表
    async def scenario():
        from app.core.database import AsyncSessionLocal
        from app.models import User
        from app.services.access.tools import tool_config as tool_config_service
        from app.services.agent.resources import mcps as mcp_service

        async with AsyncSessionLocal() as session:
            user = await session.get(User, user_id)
            servers = await mcp_service.async_active_servers(
                {"session": session, "user": user}
            )
            assert "系统MCP1" in servers and "系统MCP2" in servers
            available = await tool_config_service.async_list_available_profiles(
                {"session": session, "user_id": user_id, "category": "email"}
            )
            names = [item["name"] for item in available if item.get("scope") == "system"]
            assert "系统邮箱1" in names and "系统邮箱2" in names
            # AI 直接指定系统默认可读配置也能解析
            cfg = await tool_config_service.async_effective(
                {
                    "session": session,
                    "user_id": user_id,
                    "category": "email",
                    "profile_id": sys1_data["id"],
                }
            )
            assert cfg["smtp_host"] == "smtp-sys1.example.com"

    asyncio.run(scenario())

    # 删除默认系统邮箱2 后，用户默认回到旧系统配置（不再有系统默认 profile）
    assert (
        client.delete(
            f"/api/admin/credential-profiles/{sys2_data['id']}", headers=admin
        ).status_code
        == 200
    )
    view3 = client.get("/api/agent/tool-config/email", headers=user_headers).json()["data"]
    assert view3["effective"]["smtp_host"] != "smtp-sys2.example.com"

    assert (
        client.delete(f"/api/admin/credential-profiles/{sys1_data['id']}", headers=admin).status_code
        == 200
    )
    for item in client.get("/api/admin/mcps", headers=admin).json()["data"]:
        if item["name"] in ("系统MCP1", "系统MCP2"):
            assert client.delete(f"/api/admin/mcps/{item['id']}", headers=admin).status_code == 200

    client.delete(f"/api/admin/users/{user_id}", headers=admin)
