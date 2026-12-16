"""独立 API Key 作用域（工具/结构化/快照）与独立限流测试。"""

from __future__ import annotations

import asyncio
import uuid

import pytest
from fastapi.testclient import TestClient

from app.core.config import settings
from app.main import app
from app.utils.rate_limiter import rate_limiter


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


def _create_user(client: TestClient, admin: dict) -> tuple[str, dict]:
    username = f"scope_{uuid.uuid4().hex[:10]}"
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


def _create_key(client: TestClient, headers: dict, **extra) -> dict:
    response = client.post(
        "/api/agent/api-keys", headers=headers, json={"name": "范围测试", **extra}
    )
    assert response.status_code == 200, response.text
    return response.json()["data"]


def test_api_key_tool_structured_profile_scope_and_rate_limit(client, monkeypatch):
    admin = _admin_headers(client)
    user_id, headers = _create_user(client, admin)
    await_calls = []

    async def fake_run_turn(params):
        await_calls.append(params)
        return {"content": "ok", "structured_output": {"summary": "s"}, "structured_error": ""}

    monkeypatch.setattr("app.services.agent.invoke.async_run_turn", fake_run_turn)

    # 创建两个结构化配置快照
    p1 = client.post(
        "/api/agent/structured-profiles",
        headers=headers,
        json={
            "name": "范围快照1",
            "provider": "openai-compatible",
            "base_url": "https://a.example.com/v1",
            "api_key": "k1",
            "model": "m1",
            "fields": [{"name": "summary", "type": "string", "required": True}],
        },
    ).json()["data"]
    p2 = client.post(
        "/api/agent/structured-profiles",
        headers=headers,
        json={
            "name": "范围快照2",
            "provider": "openai-compatible",
            "base_url": "https://b.example.com/v1",
            "api_key": "k2",
            "model": "m2",
            "fields": [{"name": "summary", "type": "string", "required": True}],
        },
    ).json()["data"]

    # 1. 禁用工具调用
    no_tools = _create_key(client, headers, allow_tools=False)
    assert no_tools["allow_tools"] is False
    res = client.post(
        "/api/agent/invoke",
        headers={"X-Api-Key": no_tools["key"]},
        json={"input": "hi", "tools_enabled": True},
    )
    assert res.status_code == 403, res.text
    assert "工具" in res.json()["msg"]

    # 2. 禁用结构化输出
    no_struct = _create_key(client, headers, allow_structured_output=False)
    assert no_struct["allow_structured_output"] is False
    res = client.post(
        "/api/agent/invoke",
        headers={"X-Api-Key": no_struct["key"]},
        json={
            "input": "hi",
            "structured_output": True,
            "fields": [{"name": "summary", "type": "string"}],
        },
    )
    assert res.status_code == 403, res.text
    assert "结构化" in res.json()["msg"]

    # 3. 限定可用快照：p2 不允许使用 p1
    p = p1["id"]
    limited_profile = _create_key(
        client, headers, allowed_profile_ids=[p2["id"]]
    )
    res = client.post(
        "/api/agent/invoke",
        headers={"X-Api-Key": limited_profile["key"]},
        json={
            "input": "hi",
            "profile_id": p1["id"],
            "structured_output": True,
            "fields": [{"name": "summary", "type": "string"}],
        },
    )
    assert res.status_code == 403, res.text
    assert "配置快照" in res.json()["msg"]
    res_ok = client.post(
        "/api/agent/invoke",
        headers={"X-Api-Key": limited_profile["key"]},
        json={
            "input": "hi",
            "profile_id": p2["id"],
            "structured_output": True,
            "fields": [{"name": "summary", "type": "string"}],
        },
    )
    assert res_ok.status_code == 200, res_ok.text

    # 4. 限定可用工具：传给 turn 的 toolkit_tool_filter 生效
    limited_tools = _create_key(
        client, headers, allow_tools=True, allowed_tools=["async_email_tools"]
    )
    res = client.post(
        "/api/agent/invoke",
        headers={"X-Api-Key": limited_tools["key"]},
        json={"input": "hi", "tools_enabled": True},
    )
    assert res.status_code == 200, res.text
    assert await_calls[-1].get("toolkit_tool_filter") == ["async_email_tools"]

    # 5. 独立限流：每分钟 1 次，第二次 429
    limited_rate = _create_key(client, headers, rate_limit_per_minute=1)
    asyncio.run(rate_limiter.clear(f"rl:apikey:{limited_rate['id']}"))
    r1 = client.post(
        "/api/agent/invoke",
        headers={"X-Api-Key": limited_rate["key"]},
        json={"input": "hi"},
    )
    assert r1.status_code == 200, r1.text
    r2 = client.post(
        "/api/agent/invoke",
        headers={"X-Api-Key": limited_rate["key"]},
        json={"input": "hi"},
    )
    assert r2.status_code == 429, r2.text
    assert "过于频繁" in r2.json()["msg"]

    # 6. PATCH 更新 Key 作用域
    updated = client.patch(
        f"/api/agent/api-keys/{limited_rate['id']}",
        headers=headers,
        json={"allow_tools": False, "rate_limit_per_minute": 0, "allowed_tools": ["mail"]},
    )
    assert updated.status_code == 200, updated.text
    data = updated.json()["data"]
    assert data["allow_tools"] is False
    assert data["rate_limit_per_minute"] == 0
    assert data["allowed_tools"] == ["mail"]
    asyncio.run(rate_limiter.clear(f"rl:apikey:{limited_rate['id']}"))

    client.delete(f"/api/admin/users/{user_id}", headers=admin)
