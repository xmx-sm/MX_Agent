"""针对近期问题的接口回归测试：正例 + 反例（参数错误/未授权/边界/隔离）。"""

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


@pytest.fixture(scope="module")
def admin_headers(client: TestClient) -> dict:
    response = client.post(
        "/api/auth/login",
        json={
            "account": settings.seed_admin_username,
            "password": settings.seed_admin_password,
        },
    )
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['data']['access_token']}"}


def _create_user(client: TestClient, admin: dict, role: str = "user"):
    username = f"reg_{uuid.uuid4().hex[:10]}"
    response = client.post(
        "/api/admin/users",
        headers=admin,
        json={
            "username": username,
            "password": "Test123456!",
            "nickname": username,
            "role": role,
        },
    )
    assert response.status_code == 200, response.text
    user_id = response.json()["data"]["id"]
    return user_id, username, _login(client, username)


def _set_config(client: TestClient, admin: dict, key: str, value, base="/api/admin/configs", params=None):
    return client.put(
        f"{base}/{key}", headers=admin, json={"value": value}, params=params or {}
    )


def _create_mcp(client: TestClient, headers: dict, payload: dict):
    return client.post("/api/agent/mcps", headers=headers, json=payload)


# ── 三、admin 端点 ──────────────────────────────────────────────


def test_admin_provider_and_model_endpoints(client, admin_headers, monkeypatch):
    # 无登录 / 非超管
    assert client.get("/api/admin/agent/providers").status_code == 401
    _, _, user_h = _create_user(client, admin_headers)
    assert client.get("/api/admin/agent/providers", headers=user_h).status_code == 403

    # 正例：providers
    r = client.get("/api/admin/agent/providers", headers=admin_headers)
    assert r.status_code == 200 and r.json()["code"] == 200
    assert isinstance(r.json()["data"], list) and r.json()["data"]

    # 反例：非法 base_url 应返回明确 400
    r = client.post(
        "/api/admin/agent/models",
        headers=admin_headers,
        json={"provider": "custom", "base_url": "not-a-url"},
    )
    assert r.status_code == 400 and "http" in r.json()["msg"]

    # 正例：key_config 与 session 透传，密钥为空时可由系统配置兜底
    from app.services.llm import providers as providers_service

    captured = {}

    async def fake_fetch(params):
        captured.update(params)
        return {"base_url": params["base_url"], "models": ["m1", "m2"]}

    monkeypatch.setattr(providers_service, "async_fetch_models", fake_fetch)
    r = client.post(
        "/api/admin/agent/models",
        headers=admin_headers,
        json={
            "provider": "deepseek",
            "base_url": "https://api.deepseek.com/v1",
            "api_key": "",
            "key_config": "ai.api_key",
        },
    )
    assert r.status_code == 200, r.text
    assert r.json()["data"]["models"] == ["m1", "m2"]
    assert captured["key_config"] == "ai.api_key"
    assert captured["session"] is not None


# ── 四、安全开关 / 五、MCP headers + stdio ──────────────────────


def test_mcp_headers_and_stdio_positive_negative(client, admin_headers, monkeypatch):
    monkeypatch.setenv("AGENT_SCOPE_ALLOW_INTERNAL_URLS", "true")
    monkeypatch.setenv("AGENT_SCOPE_ALLOW_UNSAFE_TOOLS", "true")

    # 未登录
    assert client.get("/api/agent/mcps").status_code == 401

    # 反例：缺名称 / 类型错误 / HTTP 缺 URL / 非法协议 / stdio 缺 command
    bad_cases = [
        {"mcp_type": "http", "url": "http://127.0.0.1:8000/mcp"},
        {"name": "bad-type", "mcp_type": "websocket", "url": "http://127.0.0.1:8000"},
        {"name": "no-url", "mcp_type": "http"},
        {"name": "bad-scheme", "mcp_type": "http", "url": "ftp://127.0.0.1/a"},
        {"name": "no-cmd", "mcp_type": "stdio"},
    ]
    for body in bad_cases:
        r = _create_mcp(client, admin_headers, body)
        assert r.status_code == 400, (body, r.text)
        assert r.json()["code"] == 400

    # SSRF 开关关闭：回环/本机应被拒绝
    monkeypatch.setenv("AGENT_SCOPE_ALLOW_INTERNAL_URLS", "false")
    for url in ("http://127.0.0.1:8000/mcp", "http://localhost:8000/mcp"):
        r = _create_mcp(
            client, admin_headers, {"name": "ssrf", "mcp_type": "http", "url": url}
        )
        assert r.status_code == 400 and "未通过出站安全校验" in r.json()["msg"]
    monkeypatch.setenv("AGENT_SCOPE_ALLOW_INTERNAL_URLS", "true")

    # 开关关闭：stdio 保存被拒
    monkeypatch.setenv("AGENT_SCOPE_ALLOW_UNSAFE_TOOLS", "false")
    r = _create_mcp(
        client,
        admin_headers,
        {"name": "stdio-off", "mcp_type": "stdio", "command": "npx"},
    )
    assert r.status_code == 400 and "stdio" in r.json()["msg"]
    monkeypatch.setenv("AGENT_SCOPE_ALLOW_UNSAFE_TOOLS", "true")

    # 正例：HTTP + headers 保存/回读
    http_name = f"http_{uuid.uuid4().hex[:6]}"
    headers_payload = {"Authorization": "Bearer token-x", "X-API-Key": "k-1"}
    r = _create_mcp(
        client,
        admin_headers,
        {
            "name": http_name,
            "mcp_type": "http",
            "url": "http://127.0.0.1:8000/mcp",
            "headers": headers_payload,
        },
    )
    assert r.status_code == 200, r.text
    assert r.json()["data"]["headers"] == headers_payload
    http_id = r.json()["data"]["id"]
    rows = client.get("/api/agent/mcps", headers=admin_headers).json()["data"]
    row = next(item for item in rows if item["id"] == http_id)
    assert row["headers"] == headers_payload

    # 正例：stdio command/args/env 保存/回读
    stdio_name = f"stdio_{uuid.uuid4().hex[:6]}"
    r = _create_mcp(
        client,
        admin_headers,
        {
            "name": stdio_name,
            "mcp_type": "stdio",
            "command": "npx",
            "args": ["-y", "@modelcontextprotocol/server-everything"],
            "env": {"API_KEY": "env-secret"},
        },
    )
    assert r.status_code == 200, r.text
    stdio_id = r.json()["data"]["id"]
    rows = client.get("/api/agent/mcps", headers=admin_headers).json()["data"]
    row = next(item for item in rows if item["id"] == stdio_id)
    assert row["command"] == "npx"
    assert row["args"] == ["-y", "@modelcontextprotocol/server-everything"]
    assert row["env"] == {"API_KEY": "env-secret"}

    # 删除正例 / 反例
    assert client.delete(f"/api/agent/mcps/{http_id}", headers=admin_headers).status_code == 200
    assert client.delete(f"/api/agent/mcps/{stdio_id}", headers=admin_headers).status_code == 200
    assert client.delete("/api/agent/mcps/missing-id", headers=admin_headers).status_code == 404


# ── 出站 URL 白/黑名单：超管全局 + 公司管理员隔离 ───────────────


def test_outbound_url_policy_global_and_tenant(client, admin_headers, monkeypatch):
    monkeypatch.setenv("AGENT_SCOPE_ALLOW_INTERNAL_URLS", "true")
    monkeypatch.setenv("AGENT_SCOPE_ALLOW_UNSAFE_TOOLS", "true")

    def mcp_call(headers, path="/ok"):
        name = f"pol_{uuid.uuid4().hex[:6]}"
        r = _create_mcp(
            client,
            headers,
            {"name": name, "mcp_type": "http", "url": f"http://127.0.0.1:8000{path}"},
        )
        if r.status_code == 200:
            client.delete(f"/api/agent/mcps/{r.json()['data']['id']}", headers=headers)
        return r

    # 反例：非法 mode
    r = _set_config(client, admin_headers, "security.outbound_url_mode", "bad-mode")
    assert r.status_code == 400

    try:
        # 黑名单正/反例
        assert _set_config(client, admin_headers, "security.outbound_url_mode", "blacklist").status_code == 200
        assert _set_config(
            client, admin_headers, "security.outbound_url_blacklist", "127.0.0.1:8000/blocked"
        ).status_code == 200
        r = mcp_call(admin_headers, "/blocked")
        assert r.status_code == 400 and "黑名单" in r.json()["msg"]
        assert mcp_call(admin_headers, "/allowed").status_code == 200

        # 白名单正/反例 + 黑名单一票否决
        assert _set_config(client, admin_headers, "security.outbound_url_mode", "whitelist").status_code == 200
        assert _set_config(
            client, admin_headers, "security.outbound_url_whitelist", "127.0.0.1:8000/allowed"
        ).status_code == 200
        assert _set_config(client, admin_headers, "security.outbound_url_blacklist", "").status_code == 200
        assert mcp_call(admin_headers, "/allowed").status_code == 200
        r = mcp_call(admin_headers, "/other")
        assert r.status_code == 400 and "白名单" in r.json()["msg"]

        assert _set_config(
            client, admin_headers, "security.outbound_url_blacklist", "127.0.0.1:8000/allowed"
        ).status_code == 200
        r = mcp_call(admin_headers, "/allowed")
        assert r.status_code == 400 and "黑名单" in r.json()["msg"]

        # 租户级：创建默认租户管理员，验证公司配置只影响本公司
        tenants = client.get("/api/admin/tenants", headers=admin_headers).json()["data"]
        tenant_id = tenants[0]["id"]
        username = f"tadmin_{uuid.uuid4().hex[:6]}"
        r = client.post(
            f"/api/admin/tenants/{tenant_id}/members",
            headers=admin_headers,
            json={
                "username": username,
                "password": "Test123456!",
                "nickname": username,
                "role": "admin",
            },
        )
        assert r.status_code == 200, r.text
        users = client.get(
            "/api/admin/users",
            headers=admin_headers,
            params={"page": 1, "page_size": 100, "keyword": username},
        ).json()["data"]["items"]
        tenant_user_id = users[0]["id"]
        tenant_admin = _login(client, username)
        try:
            tcfgs = client.get("/api/tenant/configs", headers=tenant_admin).json()["data"]
            keys = {item["key"] for item in tcfgs}
            assert "security.outbound_url_mode" in keys
            assert "security.outbound_url_whitelist" in keys
            assert "security.outbound_url_blacklist" in keys

            # 公司侧反例：非法 mode
            r = _set_config(
                client,
                tenant_admin,
                "security.outbound_url_mode",
                "invalid",
                base="/api/tenant/configs",
            )
            assert r.status_code == 400

            # 全局白名单仅允许 allowed；公司覆盖 off 后本公司放行、超管仍被拦
            assert _set_config(
                client, admin_headers, "security.outbound_url_mode", "whitelist"
            ).status_code == 200
            assert _set_config(
                client, admin_headers, "security.outbound_url_blacklist", ""
            ).status_code == 200
            assert _set_config(
                client, admin_headers, "security.outbound_url_whitelist", "only-global.test"
            ).status_code == 200
            assert mcp_call(admin_headers, "/other").status_code == 400

            r = _set_config(
                client,
                tenant_admin,
                "security.outbound_url_mode",
                "off",
                base="/api/tenant/configs",
            )
            assert r.status_code == 200, r.text
            assert mcp_call(tenant_admin, "/other").status_code == 200
            assert mcp_call(admin_headers, "/other").status_code == 400

            # 公司回退后重新跟随全局
            r = client.post(
                "/api/tenant/configs/security.outbound_url_mode/reset",
                headers=tenant_admin,
            )
            assert r.status_code == 200
            assert mcp_call(tenant_admin, "/other").status_code == 400
        finally:
            client.delete(
                f"/api/admin/tenants/{tenant_id}/members/{tenant_user_id}",
                headers=admin_headers,
            )
    finally:
        _set_config(client, admin_headers, "security.outbound_url_mode", "off")
        _set_config(client, admin_headers, "security.outbound_url_whitelist", "")
        _set_config(client, admin_headers, "security.outbound_url_blacklist", "")


# ── A2A 页面/密钥/限额/工具收窄/入站 ───────────────────────────


def test_a2a_peer_key_limit_tools_and_inbound(client, admin_headers, monkeypatch):
    monkeypatch.setenv("AGENT_SCOPE_ALLOW_INTERNAL_URLS", "true")
    monkeypatch.setenv("AGENT_SCOPE_ALLOW_UNSAFE_TOOLS", "true")

    assert client.get("/api/agent/a2a/peers").status_code == 401

    # 反例：缺名 / 方向错 / 出站缺 endpoint / 非法 endpoint / 协议错 / 类型错
    bad_bodies = [
        {"direction": "inbound"},
        {"name": "bad-dir", "direction": "sideways"},
        {"name": "no-endpoint", "direction": "outbound"},
        {"name": "bad-endpoint", "direction": "outbound", "endpoint": "ftp://x"},
        {"name": "bad-proto", "direction": "inbound", "protocol": "grpc"},
        {"name": "bad-limit", "direction": "inbound", "max_calls_per_day": "abc"},
    ]
    for body in bad_bodies:
        r = client.post("/api/agent/a2a/peers", headers=admin_headers, json=body)
        assert r.status_code == 400, (body, r.text)

    # 正例：自动生成 key（忽略手填）、限额 0、工具收窄
    name = f"a2a_{uuid.uuid4().hex[:6]}"
    r = client.post(
        "/api/agent/a2a/peers",
        headers=admin_headers,
        json={
            "name": name,
            "direction": "both",
            "endpoint": "http://127.0.0.1:8000",
            "protocol": "lite",
            "api_key": "manual-should-ignore",
            "allow_tools": True,
            "allowed_tools": ["db:async_db_tools", "net:async_req_tools"],
            "max_calls_per_day": -5,
        },
    )
    assert r.status_code == 200, r.text
    peer = r.json()["data"]
    peer_id = peer["id"]
    assert peer["max_calls_per_day"] == 0
    assert peer["allowed_tools"] == ["db:async_db_tools", "net:async_req_tools"]

    try:
        # 密钥可多次读取且不等于手填值
        k1 = client.get(f"/api/agent/a2a/peers/{peer_id}/key", headers=admin_headers).json()["data"]["api_key"]
        k2 = client.get(f"/api/agent/a2a/peers/{peer_id}/key", headers=admin_headers).json()["data"]["api_key"]
        assert k1 == k2 and k1.startswith("a2a_") and k1 != "manual-should-ignore"

        # 列表回显
        rows = client.get("/api/agent/a2a/peers", headers=admin_headers).json()["data"]
        row = next(item for item in rows if item["id"] == peer_id)
        assert row["allowed_tools"] == ["db:async_db_tools", "net:async_req_tools"]
        assert row["max_calls_per_day"] == 0

        # 入站 agents：无效 key 401；有效 key 200
        assert client.get("/api/a2a/agents", headers={"X-Api-Key": "bad-key"}).status_code == 401
        r = client.get("/api/a2a/agents", headers={"X-Api-Key": k1})
        assert r.status_code == 200
        assert r.json()["data"]["max_calls_per_day"] == 0
        assert r.json()["data"]["allowed_tools"] == ["db:async_db_tools", "net:async_req_tools"]

        # 入站 invoke：参数错误 400 / 未知智能体 404 / 无效 key 401
        assert client.post("/api/a2a/invoke", headers={"X-Api-Key": k1}, json={}).status_code == 400
        r = client.post(
            "/api/a2a/invoke",
            headers={"X-Api-Key": k1},
            json={"agent_name": "wrong-agent", "message": "hi"},
        )
        assert r.status_code == 404
        assert client.post(
            "/api/a2a/invoke",
            headers={"X-Api-Key": "bad-key"},
            json={"agent_name": name, "message": "hi"},
        ).status_code == 401

        # 限额：max=1 第一次成功第二次 429；改为 0 后可多次调用
        import app.services.agent.conversation.chat as chat_module

        async def fake_run_turn(params):
            return {"code": 200, "content": f"reply:{params['content']}", "submitted": False}

        monkeypatch.setattr(chat_module, "async_run_turn", fake_run_turn)
        r = client.post(
            "/api/agent/a2a/peers",
            headers=admin_headers,
            json={
                "id": peer_id,
                "name": name,
                "direction": "both",
                "endpoint": "http://127.0.0.1:8000",
                "protocol": "lite",
                "allow_tools": True,
                "allowed_tools": ["db:async_db_tools"],
                "max_calls_per_day": 1,
            },
        )
        assert r.status_code == 200
        first = client.post(
            "/api/a2a/invoke",
            headers={"X-Api-Key": k1},
            json={"agent_name": name, "message": "hi", "session_hint": "s1"},
        )
        assert first.status_code == 200, first.text
        assert first.json()["data"]["content"] == "reply:hi"
        second = client.post(
            "/api/a2a/invoke",
            headers={"X-Api-Key": k1},
            json={"agent_name": name, "message": "hi2", "session_hint": "s1"},
        )
        assert second.status_code == 429

        r = client.post(
            "/api/agent/a2a/peers",
            headers=admin_headers,
            json={
                "id": peer_id,
                "name": name,
                "direction": "both",
                "endpoint": "http://127.0.0.1:8000",
                "protocol": "lite",
                "allow_tools": True,
                "allowed_tools": ["db:async_db_tools"],
                "max_calls_per_day": 0,
            },
        )
        assert r.status_code == 200
        for i in range(2):
            rr = client.post(
                "/api/a2a/invoke",
                headers={"X-Api-Key": k1},
                json={"agent_name": name, "message": f"u{i}", "session_hint": "s1"},
            )
            assert rr.status_code == 200, rr.text

        # 重置密钥：旧 key 失效，新 key 可用
        r = client.post(f"/api/agent/a2a/peers/{peer_id}/rotate", headers=admin_headers)
        assert r.status_code == 200
        new_key = r.json()["data"]["api_key"]
        assert new_key.startswith("a2a_") and new_key != k1
        assert client.get("/api/a2a/agents", headers={"X-Api-Key": k1}).status_code == 401
        assert client.get("/api/a2a/agents", headers={"X-Api-Key": new_key}).status_code == 200
    finally:
        client.delete(f"/api/agent/a2a/peers/{peer_id}", headers=admin_headers)

    # 删除不存在
    assert client.delete("/api/agent/a2a/peers/missing", headers=admin_headers).status_code == 404


# ── 工具权限：超管关闭自己 + 管理员关闭全部 + 收窄接口正反例 ───


def test_tool_permissions_superadmin_and_admin(client, admin_headers):
    # 反例：未知工具
    r = client.post(
        "/api/tools/mine/narrow",
        headers=admin_headers,
        json={"group": "no-group", "tool": "no-tool", "enabled": False},
    )
    assert r.status_code == 400

    # 超管可关闭并恢复自己的工具（此前被硬拦截）
    view = client.get("/api/tools/mine", headers=admin_headers).json()["data"]
    group = view["groups"][0]
    tool = group["tools"][0]
    r = client.post(
        "/api/tools/mine/narrow",
        headers=admin_headers,
        json={"group": group["name"], "tool": tool["name"], "enabled": False},
    )
    assert r.status_code == 200, r.text
    view2 = r.json()["data"]
    g2 = next(g for g in view2["groups"] if g["name"] == group["name"])
    t2 = next(t for t in g2["tools"] if t["name"] == tool["name"])
    assert t2["enabled"] is False
    r = client.post(
        "/api/tools/mine/narrow",
        headers=admin_headers,
        json={"group": group["name"], "tool": tool["name"], "enabled": True},
    )
    assert r.status_code == 200

    # 创建普通用户：本人收窄正/反例 + 越权访问管理接口 403
    user_id, _, user_h = _create_user(client, admin_headers, role="user")
    assert client.get(f"/api/admin/users/{user_id}/tools", headers=user_h).status_code == 403
    r = client.post(
        "/api/tools/mine/narrow",
        headers=user_h,
        json={"group": group["name"], "tool": tool["name"], "enabled": False},
    )
    assert r.status_code == 200
    r = client.post(
        "/api/tools/mine/narrow",
        headers=user_h,
        json={"group": group["name"], "tool": tool["name"], "enabled": True},
    )
    assert r.status_code == 200

    # 超管给用户按清单授权为空（关闭全部工具）→ 应成功且工具数为 0
    r = client.put(
        f"/api/admin/users/{user_id}/tools",
        headers=admin_headers,
        json={"mode": "custom", "items": []},
    )
    assert r.status_code == 200, r.text
    assert r.json()["data"]["mode"] == "custom"
    assert r.json()["data"]["enabled_count"] == 0
    view = client.get("/api/tools/mine", headers=user_h).json()["data"]
    assert view["enabled_count"] == 0

    # 反例：非法模式
    r = client.put(
        f"/api/admin/users/{user_id}/tools",
        headers=admin_headers,
        json={"mode": "bad", "items": []},
    )
    assert r.status_code == 400

    # 恢复全部
    r = client.post(f"/api/admin/users/{user_id}/tools/reset", headers=admin_headers)
    assert r.status_code == 200
    assert r.json()["data"]["mode"] == "all"
    assert r.json()["data"]["enabled_count"] == r.json()["data"]["total_count"]
