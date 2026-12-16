"""逐次确认（ask/pending）与权限决策审计接线测试。"""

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
    username = f"cf_{uuid.uuid4().hex[:10]}"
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


def test_permission_bundle_has_store_audit_and_pending(client):
    admin = _admin_headers(client)
    _, user_headers = _create_user(client, admin)
    conv = client.post(
        "/api/agent/conversations", headers=user_headers, json={"title": "confirm"}
    ).json()["data"]["id"]

    me = client.get("/api/auth/me", headers=user_headers).json()["data"]["user"]

    # 通过服务层直接构建与 chat.py 相同的权限配置
    import asyncio

    from app.services.agent.runtime.confirmations import (
        async_chat_permission_config,
        async_list_permission_audits,
    )
    from scope.permission.bundle import async_build_permission_bundle

    async def scenario():
        from app.core.database import AsyncSessionLocal
        from app.models import User

        async with AsyncSessionLocal() as session:
            user = await session.get(User, me["id"])
            cfg = await async_chat_permission_config(
                {"session": session, "user": user, "conversation_id": conv}
            )
        assert cfg["confirm_enabled"] is True
        assert cfg["tool_approval"].get("default") == "allow"
        assert cfg["tool_approval"].get("async_db_write_tools") == "ask"
        assert cfg["tool_approval"].get("async_sys_tools") == "ask"
        assert cfg["permission"]["audit"]["enabled"] is True
        assert cfg["permission"]["pending"]["enabled"] is True
        bundle = await async_build_permission_bundle(cfg["permission"])
        assert bundle["enabled"] is True
        assert bundle["store"] is not None
        assert bundle["audit"] is True
        assert bundle["pending"] is True
        # 写一条审计，确认 permission_audit 表实际落库
        await bundle["store"].record_audit(
            {
                "tenant_id": cfg["permission"]["sqlite"]["tenant_id"],
                "agent_id": conv,
                "reply_id": "r-test",
                "tool_call_id": "tc-test",
                "tool_name": "async_db_write_tools",
                "tool_input": {"function": "update_rows"},
                "decision": "deny",
                "decision_source": "user",
                "rules": [],
            }
        )
        audits = await async_list_permission_audits(
            {"tenant_id": me.get("tenant_id"), "conversation_id": conv, "limit": 10}
        )
        assert any(item["tool_call_id"] == "tc-test" for item in audits)

    asyncio.run(scenario())

    # 确认接口：无 pending 返回 404；非本人会话返回 404
    missing = client.post(
        "/api/agent/chat/confirm",
        headers=user_headers,
        json={"conversation_id": conv, "reply_id": "not-exist", "approved": True},
    )
    assert missing.status_code == 404

    # 构造一条 pending 后通过接口回填，验证跨进程 pending 线路
    from app.services.agent.runtime.confirmations import permission_db_path
    from permission.store import PermissionStore, make_pending_key

    async def prepare_pending():
        store = PermissionStore(permission_db_path(me.get("tenant_id")), create_dir=True)
        await store.initialize()
        key = make_pending_key(
            "r-pending",
            tenant_id=me.get("tenant_id") or "platform",
            agent_id=conv,
        )
        await store.save_pending(
            key,
            {"reply_id": "r-pending", "tool_calls": []},
            tenant_id=me.get("tenant_id") or "platform",
            agent_id=conv,
            reply_id="r-pending",
            ttl_seconds=60,
        )

    asyncio.run(prepare_pending())
    resolved = client.post(
        "/api/agent/chat/confirm",
        headers=user_headers,
        json={
            "conversation_id": conv,
            "reply_id": "r-pending",
            "approved": True,
        },
    )
    assert resolved.status_code == 200, resolved.text
    assert resolved.json()["data"]["resolved"] is True

    # 重复回填应 404
    again = client.post(
        "/api/agent/chat/confirm",
        headers=user_headers,
        json={
            "conversation_id": conv,
            "reply_id": "r-pending",
            "approved": True,
        },
    )
    assert again.status_code == 404

    # 其他用户不能回填该会话确认
    _, other_headers = _create_user(client, admin)
    denied = client.post(
        "/api/agent/chat/confirm",
        headers=other_headers,
        json={"conversation_id": conv, "reply_id": "r-pending", "approved": True},
    )
    assert denied.status_code == 404
