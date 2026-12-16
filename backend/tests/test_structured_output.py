"""结构化输出与独立 API Key 回归测试。"""

from __future__ import annotations

import uuid

import pytest
from fastapi.testclient import TestClient

from app.core.config import settings
from app.main import app
from app.services.agent.structured_output import (
    fields_to_json_schema,
    normalize_fields,
    parse_structured_output,
)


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
    username = f"so_{uuid.uuid4().hex[:10]}"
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


def test_structured_fields_schema_and_validation():
    fields = normalize_fields(
        [
            {"name": "summary", "type": "string", "description": "摘要", "required": True},
            {"name": "score", "type": "number", "required": False},
            {"name": "tags", "type": "array"},
        ]
    )
    schema = fields_to_json_schema(fields)
    assert schema["properties"]["summary"]["type"] == "string"
    assert schema["required"] == ["summary"]
    assert schema["properties"]["tags"]["items"] == {"type": "string"}

    parsed = parse_structured_output(
        '```json\n{"summary":"ok","score":0.9,"tags":["a"]}\n```', fields
    )
    assert parsed["summary"] == "ok"
    with pytest.raises(ValueError, match="缺少必填字段"):
        parse_structured_output('{"score": 1}', fields)
    with pytest.raises(ValueError, match="类型应为"):
        parse_structured_output('{"summary": 123}', fields)
    with pytest.raises(ValueError, match="未定义字段"):
        parse_structured_output('{"summary":"ok","extra":1}', fields)
    from app.core.deps import ApiError

    with pytest.raises(ApiError):
        normalize_fields([{"name": "1bad", "type": "string"}])
    with pytest.raises(ApiError):
        normalize_fields([{"name": "a", "type": "badtype"}])


def test_structured_output_config_toggle_and_fields(client):
    admin = _admin_headers(client)
    user_id, headers = _create_user(client, admin)

    view = client.get("/api/agent/config", headers=headers)
    assert view.status_code == 200, view.text
    assert view.json()["data"]["user"]["structured_output_enabled"] is False
    assert view.json()["data"]["user"]["structured_output_fields"] == []

    # 开启但未配置字段应拒绝
    bad = client.put(
        "/api/agent/config",
        headers=headers,
        json={
            "use_system_default": True,
            "structured_output_enabled": True,
            "structured_output_fields": [],
        },
    )
    assert bad.status_code == 400
    assert "字段" in bad.json()["msg"]

    fields = [
        {"name": "title", "type": "string", "description": "标题", "required": True},
        {"name": "priority", "type": "integer", "required": False},
    ]
    saved = client.put(
        "/api/agent/config",
        headers=headers,
        json={
            "use_system_default": True,
            "structured_output_enabled": True,
            "structured_output_fields": fields,
        },
    )
    assert saved.status_code == 200, saved.text
    data = saved.json()["data"]
    assert data["user"]["structured_output_enabled"] is True
    assert data["effective"]["structured_output_enabled"] is True
    saved_fields = data["effective"]["structured_output_fields"]
    assert [item["name"] for item in saved_fields] == ["title", "priority"]
    assert saved_fields[0]["required"] is True
    assert saved_fields[1]["description"] == ""

    # 关闭结构化输出后不再生效，字段配置仍可保留
    off = client.put(
        "/api/agent/config",
        headers=headers,
        json={
            "use_system_default": True,
            "structured_output_enabled": False,
            "structured_output_fields": fields,
        },
    )
    assert off.status_code == 200, off.text
    assert off.json()["data"]["effective"]["structured_output_enabled"] is False

    # 恢复默认会关闭并清空结构化输出配置
    reset = client.delete("/api/agent/config", headers=headers)
    assert reset.status_code == 200
    assert reset.json()["data"]["user"]["structured_output_enabled"] is False
    assert reset.json()["data"]["user"]["structured_output_fields"] == []
    client.delete(f"/api/admin/users/{user_id}", headers=admin)


def test_independent_api_keys(client):
    admin = _admin_headers(client)
    user_id, headers = _create_user(client, admin)
    other_id, other_headers = _create_user(client, admin)

    created = client.post(
        "/api/agent/api-keys", headers=headers, json={"name": "CRM 调用"}
    )
    assert created.status_code == 200, created.text
    key1 = created.json()["data"]
    assert key1["key"].startswith("mxk_")
    assert key1["key_prefix"] == key1["key"][:12]
    assert key1["name"] == "CRM 调用"

    # 列表不返回明文
    listed = client.get("/api/agent/api-keys", headers=headers).json()["data"]
    assert len(listed) == 1
    assert "key" not in listed[0]
    assert listed[0]["key_prefix"] == key1["key_prefix"]

    # 可创建多个独立 Key
    key2_resp = client.post(
        "/api/agent/api-keys", headers=headers, json={"name": "报表调用"}
    )
    assert key2_resp.status_code == 200
    key2 = key2_resp.json()["data"]
    assert key2["key"] != key1["key"]

    # 无 Key / 错误 Key 返回 401
    assert client.post("/api/agent/invoke", json={"input": "hi"}).status_code == 401
    assert (
        client.post(
            "/api/agent/invoke",
            headers={"X-Api-Key": "mxk_invalid"},
            json={"input": "hi"},
        ).status_code
        == 401
    )

    # 有效 Key 通过鉴权；隔离测试库无模型配置，业务错误不是 401
    invoke = client.post(
        "/api/agent/invoke",
        headers={"X-Api-Key": key1["key"]},
        json={"input": "你好"},
    )
    assert invoke.status_code != 401, invoke.text

    # 其他用户不能撤销
    assert (
        client.delete(f"/api/agent/api-keys/{key1['id']}", headers=other_headers).status_code
        == 404
    )

    # 轮换后旧 Key 立即失效，新 Key 可用
    rotated = client.post(
        f"/api/agent/api-keys/{key1['id']}/rotate", headers=headers
    )
    assert rotated.status_code == 200, rotated.text
    new_key = rotated.json()["data"]["key"]
    assert new_key != key1["key"]
    assert (
        client.post(
            "/api/agent/invoke",
            headers={"X-Api-Key": key1["key"]},
            json={"input": "hi"},
        ).status_code
        == 401
    )
    assert (
        client.post(
            "/api/agent/invoke",
            headers={"X-Api-Key": new_key},
            json={"input": "hi"},
        ).status_code
        != 401
    )

    # 撤销后该 Key 立即失效，另一个 Key 不受影响
    assert (
        client.delete(f"/api/agent/api-keys/{key1['id']}", headers=headers).status_code
        == 200
    )
    assert (
        client.post(
            "/api/agent/invoke",
            headers={"X-Api-Key": new_key},
            json={"input": "hi"},
        ).status_code
        == 401
    )
    assert (
        client.post(
            "/api/agent/invoke",
            headers={"X-Api-Key": key2["key"]},
            json={"input": "hi"},
        ).status_code
        != 401
    )

    client.delete(f"/api/admin/users/{user_id}", headers=admin)
    client.delete(f"/api/admin/users/{other_id}", headers=admin)


def test_structured_output_profiles_and_key_binding(client):
    admin = _admin_headers(client)
    user_id, headers = _create_user(client, admin)
    other_id, other_headers = _create_user(client, admin)

    p1 = client.post(
        "/api/agent/structured-profiles",
        headers=headers,
        json={
            "name": "合同抽取",
            "description": "使用独立模型抽取合同字段",
            "provider": "openai-compatible",
            "base_url": "https://api.example.com/v1",
            "api_key": "sk-snapshot-secret",
            "model": "gpt-4o-mini",
            "temperature": 0.2,
            "fields": [
                {"name": "party", "type": "string", "description": "签约方", "required": True},
                {"name": "amount", "type": "number"},
            ],
        },
    )
    assert p1.status_code == 200, p1.text
    p1_data = p1.json()["data"]
    assert p1_data["name"] == "合同抽取"
    assert p1_data["model"] == "gpt-4o-mini"
    assert p1_data["api_key"] != "sk-snapshot-secret"

    p2 = client.post(
        "/api/agent/structured-profiles",
        headers=headers,
        json={
            "name": "摘要抽取（继承当前模型）",
            "fields": [{"name": "summary", "type": "string", "required": True}],
        },
    )
    assert p2.status_code == 200, p2.text
    p2_data = p2.json()["data"]
    assert p2_data["model"] == ""

    # 同名快照拒绝
    dup = client.post(
        "/api/agent/structured-profiles",
        headers=headers,
        json={"name": "合同抽取", "fields": [{"name": "x", "type": "string"}]},
    )
    assert dup.status_code == 400

    listed = client.get("/api/agent/structured-profiles", headers=headers).json()["data"]
    assert [item["name"] for item in listed] == ["合同抽取", "摘要抽取（继承当前模型）"]

    # 启用结构化输出并选择快照：生效配置使用快照模型与字段
    saved = client.put(
        "/api/agent/config",
        headers=headers,
        json={
            "use_system_default": True,
            "structured_output_enabled": True,
            "structured_output_fields": [],
            "structured_output_profile_id": p1_data["id"],
        },
    )
    assert saved.status_code == 200, saved.text
    data = saved.json()["data"]
    assert data["user"]["structured_output_profile_id"] == p1_data["id"]
    effective = data["effective"]
    assert effective["model"] == "gpt-4o-mini"
    assert effective["base_url"] == "https://api.example.com/v1"
    assert effective["temperature"] == 0.2
    assert effective["structured_output_enabled"] is True
    assert [f["name"] for f in effective["structured_output_fields"]] == ["party", "amount"]
    assert effective["structured_output_profile_id"] == p1_data["id"]

    # 其他用户不能使用/编辑/删除该快照
    assert (
        client.put(
            "/api/agent/config",
            headers=other_headers,
            json={
                "use_system_default": True,
                "structured_output_enabled": True,
                "structured_output_profile_id": p1_data["id"],
            },
        ).status_code
        == 400
    )
    assert (
        client.post(
            "/api/agent/structured-profiles",
            headers=other_headers,
            json={
                "id": p1_data["id"],
                "name": "篡改",
                "fields": [{"name": "x", "type": "string"}],
            },
        ).status_code
        == 404
    )
    assert (
        client.delete(
            f"/api/agent/structured-profiles/{p1_data['id']}", headers=other_headers
        ).status_code
        == 404
    )

    # 编辑快照后生效配置同步更新（api_key 掩码保持不变）
    p1_masked = p1_data["api_key"]
    updated = client.post(
        "/api/agent/structured-profiles",
        headers=headers,
        json={
            "id": p1_data["id"],
            "name": "合同抽取",
            "provider": "openai-compatible",
            "base_url": "https://api.example.com/v1",
            "api_key": p1_masked,
            "model": "gpt-4o-mini",
            "temperature": 0.3,
            "fields": [{"name": "party", "type": "string", "required": True}],
        },
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["data"]["fields"][0]["name"] == "party"
    after = client.get("/api/agent/config", headers=headers).json()["data"]
    assert after["effective"]["temperature"] == 0.3
    assert [f["name"] for f in after["effective"]["structured_output_fields"]] == ["party"]

    # 切到继承模型快照
    switched = client.put(
        "/api/agent/config",
        headers=headers,
        json={
            "use_system_default": True,
            "structured_output_enabled": True,
            "structured_output_profile_id": p2_data["id"],
        },
    )
    assert switched.status_code == 200, switched.text
    eff2 = switched.json()["data"]["effective"]
    assert eff2["model"] == ""
    assert [f["name"] for f in eff2["structured_output_fields"]] == ["summary"]

    # 快照字段为空时不能启用
    empty_profile = client.post(
        "/api/agent/structured-profiles",
        headers=headers,
        json={"name": "空字段快照", "fields": []},
    ).json()["data"]
    assert (
        client.put(
            "/api/agent/config",
            headers=headers,
            json={
                "use_system_default": True,
                "structured_output_enabled": True,
                "structured_output_profile_id": empty_profile["id"],
            },
        ).status_code
        == 400
    )

    # API Key 可绑定快照并返回 profile_id
    key_resp = client.post(
        "/api/agent/api-keys",
        headers=headers,
        json={"name": "合同系统", "profile_id": p2_data["id"]},
    )
    assert key_resp.status_code == 200, key_resp.text
    key = key_resp.json()["data"]
    assert key["profile_id"] == p2_data["id"]
    keys = client.get("/api/agent/api-keys", headers=headers).json()["data"]
    assert keys[0]["profile_id"] == p2_data["id"]
    # 使用绑定快照的 Key 调用：通过鉴权并进入快照链路（隔离库无可用模型，返回业务错误而非 401/500）
    bound_call = client.post(
        "/api/agent/invoke",
        headers={"X-Api-Key": key["key"]},
        json={"input": "你好"},
    )
    assert bound_call.status_code == 400, bound_call.text
    assert "执行失败" in bound_call.json()["msg"]
    # 无效快照不能绑定
    assert (
        client.post(
            "/api/agent/api-keys",
            headers=headers,
            json={"name": "坏快照", "profile_id": "not-exists"},
        ).status_code
        == 400
    )

    # 对话中可为会话选择/切换配置快照并持久化 profile_id
    conv_resp = client.post(
        "/api/agent/conversations", headers=headers, json={"title": "切换快照"}
    )
    assert conv_resp.status_code == 200, conv_resp.text
    conv_id = conv_resp.json()["data"]["id"]
    stream1 = client.post(
        "/api/agent/chat/stream",
        headers=headers,
        json={"conversation_id": conv_id, "content": "你好", "profile_id": p2_data["id"]},
    )
    assert stream1.status_code == 200, stream1.text
    convs = client.get("/api/agent/conversations", headers=headers).json()["data"]
    target = next(item for item in convs if item["id"] == conv_id)
    assert target["profile_id"] == p2_data["id"]
    # 切回默认配置（profile_id=""）
    stream2 = client.post(
        "/api/agent/chat/stream",
        headers=headers,
        json={"conversation_id": conv_id, "content": "再试一次", "profile_id": ""},
    )
    assert stream2.status_code == 200, stream2.text
    convs = client.get("/api/agent/conversations", headers=headers).json()["data"]
    target = next(item for item in convs if item["id"] == conv_id)
    assert target["profile_id"] == ""

    # 删除当前快照后，配置保存/使用会提示快照不存在
    assert (
        client.delete(
            f"/api/agent/structured-profiles/{p1_data['id']}", headers=headers
        ).status_code
        == 200
    )
    assert (
        client.put(
            "/api/agent/config",
            headers=headers,
            json={
                "use_system_default": True,
                "structured_output_enabled": True,
                "structured_output_profile_id": p1_data["id"],
            },
        ).status_code
        == 400
    )

    client.delete(f"/api/admin/users/{user_id}", headers=admin)
    client.delete(f"/api/admin/users/{other_id}", headers=admin)


def test_system_default_can_override_personal_behavior(client):
    admin = _admin_headers(client)
    user_id, headers = _create_user(client, admin)

    saved = client.put(
        "/api/agent/config",
        headers=headers,
        json={
            "use_system_default": True,
            "system_prompt": "我的个人提示词",
            "memory_enabled": True,
            "generation_configured": True,
            "temperature": 0.2,
            "max_tokens": 512,
            "context_window": 2048,
            "stream": False,
            "thinking_configured": True,
            "think": False,
            "thinking_budget": 0,
            "reasoning_effort": "low",
            "structured_output_enabled": False,
        },
    )
    assert saved.status_code == 200, saved.text
    data = saved.json()["data"]
    eff = data["effective"]
    assert data["user"]["generation_configured"] is True
    assert data["user"]["thinking_configured"] is True
    assert eff["system_prompt"] == "我的个人提示词"
    assert eff["memory_enabled"] is True
    assert eff["temperature"] == 0.2
    assert eff["max_tokens"] == 512
    assert eff["context_window"] == 2048
    assert eff["stream"] is False
    assert eff["think"] is False
    assert eff["thinking_budget"] == 0
    assert eff["reasoning_effort"] == "low"
    # 模型仍来自系统默认
    assert data["source"] == "system"
    assert eff["model"] == data["system"]["model"]

    # 关闭个人生成/思考覆盖并清空个人提示词，回退系统默认
    saved2 = client.put(
        "/api/agent/config",
        headers=headers,
        json={
            "use_system_default": True,
            "system_prompt": "",
            "memory_enabled": False,
            "generation_configured": False,
            "thinking_configured": False,
        },
    )
    assert saved2.status_code == 200, saved2.text
    data2 = saved2.json()["data"]
    eff2 = data2["effective"]
    sys2 = data2["system"]
    assert eff2["system_prompt"] == sys2["system_prompt"]
    assert eff2["memory_enabled"] is False
    assert eff2["temperature"] == sys2["temperature"]
    assert eff2["max_tokens"] == sys2["max_tokens"]
    assert eff2["context_window"] == sys2["context_window"]
    assert eff2["think"] == sys2["think"]
    assert eff2["thinking_budget"] == sys2["thinking_budget"]
    assert eff2["reasoning_effort"] == sys2["reasoning_effort"]

    # 恢复默认也会清空个人提示词与覆盖开关
    reset = client.delete("/api/agent/config", headers=headers)
    assert reset.status_code == 200
    rdata = reset.json()["data"]["user"]
    assert rdata["system_prompt"] == ""
    assert rdata["generation_configured"] is False
    assert rdata["thinking_configured"] is False

    client.delete(f"/api/admin/users/{user_id}", headers=admin)
