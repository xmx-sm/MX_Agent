"""多凭证配置与子智能体选择模型/凭证配置测试。"""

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
    return _login(client, settings.seed_admin_username, settings.seed_admin_password)


def _create_user(client: TestClient, admin: dict) -> tuple[str, dict]:
    username = f"cred_{uuid.uuid4().hex[:10]}"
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


def test_multiple_credential_profiles_and_selection(client):
    admin = _admin_headers(client)
    user_id, headers = _create_user(client, admin)
    other_id, other_headers = _create_user(client, admin)

    p1 = client.post(
        "/api/agent/credential-profiles",
        headers=headers,
        json={
            "category": "email",
            "name": "邮箱1",
            "description": "工作邮箱，用于给客户发合同",
            "config": {
                "smtp_host": "smtp1.example.com",
                "smtp_port": 465,
                "host_user": "one@example.com",
                "password": "secret-one",
                "imap_host": "imap1.example.com",
                "imap_port": 993,
                "from_name": "One",
                "use_tls": True,
            },
            "set_default": True,
        },
    )
    assert p1.status_code == 200, p1.text
    email1 = p1.json()["data"]
    assert email1["name"] == "邮箱1"
    assert email1["description"] == "工作邮箱，用于给客户发合同"
    assert email1["is_default"] is True
    assert email1["config"]["smtp_host"] == "smtp1.example.com"
    assert email1["config"]["password"] != "secret-one"

    p2 = client.post(
        "/api/agent/credential-profiles",
        headers=headers,
        json={
            "category": "email",
            "name": "邮箱2",
            "description": "财务邮箱，用于接收发票",
            "ai_readable": False,
            "config": {
                "smtp_host": "smtp2.example.com",
                "smtp_port": 587,
                "host_user": "two@example.com",
                "password": "secret-two",
                "use_tls": True,
            },
        },
    )
    assert p2.status_code == 200, p2.text
    email2 = p2.json()["data"]
    assert email2["is_default"] is False
    assert email2["ai_readable"] is False

    listed = client.get(
        "/api/agent/credential-profiles",
        headers=headers,
        params={"category": "email"},
    ).json()["data"]
    assert [item["name"] for item in listed] == ["邮箱1", "邮箱2"]
    assert listed[0]["is_default"] is True
    assert listed[0]["ai_readable"] is True
    assert listed[1]["is_default"] is False
    assert listed[1]["ai_readable"] is False

    view = client.get("/api/agent/tool-config/email", headers=headers).json()["data"]
    assert view["use_default"] is False
    assert view["profile_id"] == email1["id"]
    assert view["profile_name"] == "邮箱1"
    assert view["effective"]["smtp_host"] == "smtp1.example.com"

    # 切换到第二份配置
    switched = client.put(
        "/api/agent/tool-config/email",
        headers=headers,
        json={"use_default": False, "profile_id": email2["id"]},
    )
    assert switched.status_code == 200, switched.text
    sdata = switched.json()["data"]
    assert sdata["profile_id"] == email2["id"]
    assert sdata["effective"]["smtp_host"] == "smtp2.example.com"
    assert sdata["effective"]["host_user"] == "two@example.com"

    # 更新第一份配置，掩码密码保持原值不报错
    updated = client.post(
        "/api/agent/credential-profiles",
        headers=headers,
        json={
            "id": email1["id"],
            "category": "email",
            "name": "邮箱1",
            "description": "工作邮箱（已更新备注）",
            "config": {
                "smtp_host": "smtp1-new.example.com",
                "smtp_port": 465,
                "host_user": "one@example.com",
                "password": "******",
                "use_tls": True,
            },
            "set_default": True,
        },
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["data"]["config"]["smtp_host"] == "smtp1-new.example.com"
    view_updated = client.get("/api/agent/tool-config/email", headers=headers).json()["data"]
    assert view_updated["profile_id"] == email1["id"]
    assert view_updated["effective"]["smtp_host"] == "smtp1-new.example.com"

    # 数据库与 Embedding 同样支持多份配置及校验
    db1 = client.post(
        "/api/agent/credential-profiles",
        headers=headers,
        json={
            "category": "db",
            "name": "数据库1",
            "description": "生产只读库，查询订单报表",
            "config": {
                "db_type": "postgresql",
                "host": "db1.example.com",
                "port": 5432,
                "user": "reader",
                "password": "db-secret",
                "database": "analytics",
            },
            "set_default": True,
        },
    )
    assert db1.status_code == 200, db1.text
    db_view = client.get("/api/agent/tool-config/db", headers=headers).json()["data"]
    assert db_view["effective"]["host"] == "db1.example.com"
    assert db_view["profile_name"] == "数据库1"
    assert (
        client.post(
            "/api/agent/credential-profiles",
            headers=headers,
            json={"category": "db", "name": "坏库", "config": {"db_type": "bad"}},
        ).status_code
        == 400
    )
    emb1 = client.post(
        "/api/agent/credential-profiles",
        headers=headers,
        json={
            "category": "embedding",
            "name": "向量1",
            "description": "知识库检索向量模型",
            "config": {
                "provider": "openai-compatible",
                "base_url": "https://emb.example.com/v1",
                "api_key": "emb-key",
                "model": "text-embedding-3-small",
            },
            "set_default": True,
        },
    )
    assert emb1.status_code == 200, emb1.text
    assert (
        client.get("/api/agent/tool-config/embedding", headers=headers)
        .json()["data"]["effective"]["model"]
        == "text-embedding-3-small"
    )

    # 备注不是必填；AI 读取开关默认开启
    no_remark = client.post(
        "/api/agent/credential-profiles",
        headers=headers,
        json={
            "category": "email",
            "name": "无备注",
            "config": {"smtp_host": "smtp.example.com", "host_user": "x@example.com"},
        },
    )
    assert no_remark.status_code == 200, no_remark.text
    assert no_remark.json()["data"]["description"] == ""
    assert no_remark.json()["data"]["ai_readable"] is True

    # 其他用户不可删除/选择/引用
    assert (
        client.delete(
            f"/api/agent/credential-profiles/{email1['id']}", headers=other_headers
        ).status_code
        == 404
    )
    assert (
        client.put(
            "/api/agent/tool-config/email",
            headers=other_headers,
            json={"use_default": False, "profile_id": email1["id"]},
        ).status_code
        == 404
    )
    assert (
        client.post(
            "/api/agent/credential-profiles",
            headers=other_headers,
            json={
                "category": "email",
                "name": "偷用",
                "description": "测试他人隔离",
                "config": {
                    "smtp_host": "smtp.evil",
                    "host_user": "evil@example.com",
                },
            },
             ).status_code
        == 200
    )

    # 删除当前默认配置后回退系统默认
    deleted = client.delete(
        f"/api/agent/credential-profiles/{email1['id']}", headers=headers
    )
    assert deleted.status_code == 200, deleted.text
    fallback = client.get("/api/agent/tool-config/email", headers=headers).json()["data"]
    assert fallback["use_default"] is True
    assert fallback["profile_id"] == ""

    client.delete(f"/api/admin/users/{user_id}", headers=admin)
    client.delete(f"/api/admin/users/{other_id}", headers=admin)


def test_subagent_model_snapshot_and_credential_selection(client):
    from app.models.agent.resources import UserSubagent
    from app.services.agent.resources.subagents import _spec_from_row

    admin = _admin_headers(client)
    user_id, headers = _create_user(client, admin)
    other_id, other_headers = _create_user(client, admin)

    snapshot = client.post(
        "/api/agent/structured-profiles",
        headers=headers,
        json={
            "name": "配置1",
            "provider": "openai-compatible",
            "base_url": "https://model.example.com/v1",
            "api_key": "sk-subagent",
            "model": "gpt-subagent",
            "temperature": 0.2,
            "fields": [{"name": "summary", "type": "string"}],
        },
    )
    assert snapshot.status_code == 200, snapshot.text
    snap = snapshot.json()["data"]

    email_profile = client.post(
        "/api/agent/credential-profiles",
        headers=headers,
        json={
            "category": "email",
            "name": "邮箱1",
            "description": "研究员发邮件使用",
            "config": {
                "smtp_host": "smtp.example.com",
                "host_user": "agent@example.com",
                "password": "pw",
            },
        },
    ).json()["data"]
    db_profile = client.post(
        "/api/agent/credential-profiles",
        headers=headers,
        json={
            "category": "db",
            "name": "数据库1",
            "description": "研究员查询订单库",
            "config": {
                "db_type": "postgresql",
                "host": "db.example.com",
                "database": "prod",
            },
        },
    ).json()["data"]

    created = client.post(
        "/api/agent/subagents",
        headers=headers,
        json={
            "name": "研究员",
            "description": "查资料",
            "system_prompt": "你是研究员",
            "model_profile_id": snap["id"],
            "credential_profile_ids": {
                "email": email_profile["id"],
                "db": db_profile["id"],
            },
            "tools": ["async_email_tools", "async_db_tools"],
        },
    )
    assert created.status_code == 200, created.text
    sub = created.json()["data"]
    assert sub["model_profile_id"] == snap["id"]
    assert sub["credential_profile_ids"] == {
        "email": email_profile["id"],
        "db": db_profile["id"],
    }
    assert sub["llm_config"] == {}

    # 无效/跨用户快照与凭证配置拒绝绑定
    assert (
        client.post(
            "/api/agent/subagents",
            headers=headers,
            json={"name": "坏模型", "system_prompt": "x", "model_profile_id": "missing"},
        ).status_code
        == 400
    )
    assert (
        client.post(
            "/api/agent/subagents",
            headers=headers,
            json={
                "name": "坏凭证",
                "system_prompt": "x",
                "credential_profile_ids": {"email": db_profile["id"]},
            },
        ).status_code
        == 400
    )
    other_email = client.post(
        "/api/agent/credential-profiles",
        headers=other_headers,
        json={
            "category": "email",
            "name": "他人邮箱",
            "description": "其他用户邮箱",
            "config": {"smtp_host": "smtp.other", "host_user": "o@example.com"},
        },
    ).json()["data"]
    assert (
        client.post(
            "/api/agent/subagents",
            headers=headers,
            json={
                "name": "越权凭证",
                "system_prompt": "x",
                "credential_profile_ids": {"email": other_email["id"]},
            },
        ).status_code
        == 400
    )

    # 自定义模型配置优先级高于快照；spec 中携带快照模型与凭证选择
    row = UserSubagent(
        id="sid",
        user_id=user_id,
        name="research",
        description="",
        system_prompt="你是研究员",
        llm_config="{}",
        model_profile_id=snap["id"],
        credential_profile_ids=f'{{"email":"{email_profile["id"]}"}}',
        tools='["async_email_tools"]',
        mode="auto",
        source="user",
        memory_enabled=True,
        tags="[]",
    )
    base_llm = {
        "provider": "openai-compatible",
        "base_url": "https://base.example.com/v1",
        "api_key": "sk-base",
        "model": "base-model",
    }
    spec = _spec_from_row(
        row,
        {"async_email_tools"},
        base_llm,
        model_profile={
            "provider": "openai-compatible",
            "base_url": "https://model.example.com/v1",
            "api_key": "sk-subagent",
            "model": "gpt-subagent",
            "temperature": 0.2,
            "system_prompt": "不能覆盖子智能体提示词",
        },
    )
    assert spec["llm"]["model"] == "gpt-subagent"
    assert spec["llm"]["base_url"] == "https://model.example.com/v1"
    assert spec["llm"]["api_key"] == "sk-subagent"
    assert spec["llm"]["temperature"] == 0.2
    assert "system_prompt" not in spec["llm"]
    assert spec["credential_profile_ids"]["email"] == email_profile["id"]
    assert spec["model_profile_id"] == snap["id"]

    row.llm_config = '{"model":"custom-model","base_url":"https://custom.example.com/v1"}'
    spec2 = _spec_from_row(
        row,
        {"async_email_tools"},
        base_llm,
        model_profile={
            "provider": "openai-compatible",
            "base_url": "https://model.example.com/v1",
            "api_key": "sk-subagent",
            "model": "gpt-subagent",
        },
    )
    assert spec2["llm"]["model"] == "custom-model"

    client.delete(f"/api/admin/users/{user_id}", headers=admin)
    client.delete(f"/api/admin/users/{other_id}", headers=admin)


def test_profile_hint_exposes_remarks_for_ai_selection():
    from app.services.agent.runtime.toolkit import _profile_hint

    hint = _profile_hint(
        [
            {
                "id": "p1",
                "name": "邮箱1",
                "description": "工作邮箱，用于给客户发合同",
                "ai_readable": True,
                "is_default": True,
            },
            {
                "id": "p2",
                "name": "邮箱2",
                "description": "财务邮箱，用于接收发票",
                "ai_readable": True,
                "is_default": False,
            },
            {
                "id": "p3",
                "name": "私有邮箱",
                "description": "不开放给AI读取的邮箱",
                "ai_readable": False,
                "is_default": False,
            },
        ]
    )
    assert "邮箱1" in hint
    assert "工作邮箱，用于给客户发合同" in hint
    assert "财务邮箱，用于接收发票" in hint
    assert "credential_profile" in hint
    assert "[默认]" in hint
    assert "私有邮箱" not in hint
    assert "不开放给AI读取的邮箱" not in hint
