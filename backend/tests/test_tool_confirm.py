"""逐次确认（ask/pending）与权限决策审计接线测试（PostgreSQL 持久化）。"""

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


def test_permission_bundle_uses_pg_audit_and_sqlite_pending_signal(client):
    admin = _admin_headers(client)
    user_id, user_headers = _create_user(client, admin)
    conv = client.post(
        "/api/agent/conversations", headers=user_headers, json={"title": "confirm"}
    ).json()["data"]["id"]

    me = client.get("/api/auth/me", headers=user_headers).json()["data"]["user"]
    assert me["id"] == user_id

    import asyncio

    from app.services.agent.runtime.confirmations import (
        PGPermissionAuditStore,
        async_chat_permission_config,
        async_list_permission_audits,
    )
    from scope.permission.bundle import async_build_permission_bundle

    async def scenario():
        from app.core.database import AsyncSessionLocal
        from app.models import User

        async with AsyncSessionLocal() as session:
            user = await session.get(User, user_id)
            cfg = await async_chat_permission_config(
                {"session": session, "user": user, "conversation_id": conv}
            )
        assert cfg["confirm_enabled"] is True
        assert cfg["tool_approval"].get("default") == "allow"
        assert cfg["tool_approval"].get("async_db_write_tools") == "ask"
        assert cfg["tool_approval"].get("async_sys_tools") == "ask"
        assert cfg["permission"]["pending"]["enabled"] is True
        assert cfg["permission"]["audit"]["enabled"] is False
        bundle = await async_build_permission_bundle(cfg["permission"])
        assert bundle["enabled"] is True
        assert bundle["store"] is not None
        assert bundle["pending"] is True
        assert isinstance(cfg["audit_store"], PGPermissionAuditStore)

        # 权限决策审计落 PostgreSQL
        await cfg["audit_store"].record_audit(
            {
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
        async with AsyncSessionLocal() as session:
            audits = await async_list_permission_audits(
                {"session": session, "conversation_id": conv, "limit": 10}
            )
        assert any(item["tool_call_id"] == "tc-test" for item in audits)
        assert audits[0]["decision"] == "deny"

    asyncio.run(scenario())

    # 断线恢复：待确认状态落 PostgreSQL，可通过 GET 查询并在 POST 回填
    from app.services.agent.runtime.confirmations import (
        async_get_pending_confirmation,
        async_save_pending_confirmation,
    )

    async def prepare_pending():
        from app.core.database import AsyncSessionLocal

        async with AsyncSessionLocal() as session:
            await async_save_pending_confirmation(
                {
                    "session": session,
                    "user_id": user_id,
                    "conversation_id": conv,
                    "reply_id": "r-pending",
                    "tool_calls": [
                        {"id": "tc-1", "name": "async_db_write_tools",
                         "input": {"function": "update_rows"}}
                    ],
                    "ttl": 120,
                }
            )
        async with AsyncSessionLocal() as session:
            recovered = await async_get_pending_confirmation(
                {"session": session, "user_id": user_id, "conversation_id": conv}
            )
        assert recovered is not None
        assert recovered["reply_id"] == "r-pending"
        assert recovered["tool_calls"][0]["name"] == "async_db_write_tools"

    asyncio.run(prepare_pending())

    pending = client.get(
        "/api/agent/chat/confirm/pending",
        headers=user_headers,
        params={"conversation_id": conv},
    )
    assert pending.status_code == 200, pending.text
    pending_data = pending.json()["data"]
    assert pending_data["reply_id"] == "r-pending"
    assert pending_data["tool_calls"][0]["id"] == "tc-1"

    # 其他用户不能读取该会话待确认状态
    _, other_headers = _create_user(client, admin)
    other_pending = client.get(
        "/api/agent/chat/confirm/pending",
        headers=other_headers,
        params={"conversation_id": conv},
    )
    assert other_pending.status_code == 200
    assert other_pending.json()["data"] is None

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

    # 已处理后再查为空、重复提交返回 404
    after = client.get(
        "/api/agent/chat/confirm/pending",
        headers=user_headers,
        params={"conversation_id": conv},
    )
    assert after.json()["data"] is None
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

    # 不存在的确认返回 404；非本人会话返回 404
    missing = client.post(
        "/api/agent/chat/confirm",
        headers=user_headers,
        json={"conversation_id": conv, "reply_id": "not-exist", "approved": True},
    )
    assert missing.status_code == 404
    denied = client.post(
        "/api/agent/chat/confirm",
        headers=other_headers,
        json={"conversation_id": conv, "reply_id": "r-pending", "approved": True},
    )
    assert denied.status_code == 404
