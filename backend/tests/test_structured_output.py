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
