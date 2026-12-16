"""独立 API Key 异步调用（任务/幂等/回调/取消/隔离）测试。"""

from __future__ import annotations

import time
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
    username = f"async_{uuid.uuid4().hex[:10]}"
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


def _create_key(client: TestClient, headers: dict) -> str:
    response = client.post("/api/agent/api-keys", headers=headers, json={"name": "异步调用"})
    assert response.status_code == 200, response.text
    return response.json()["data"]["key"]


def _wait_task(client: TestClient, api_key: str, task_id: str) -> dict:
    for _ in range(60):
        response = client.get(
            f"/api/agent/invoke/tasks/{task_id}", headers={"X-Api-Key": api_key}
        )
        assert response.status_code == 200, response.text
        data = response.json()["data"]
        if data["status"] in ("succeeded", "failed", "cancelled"):
            return data
        time.sleep(0.05)
    raise AssertionError(f"异步任务未完成: {task_id}")


def test_async_invoke_task_lifecycle_callback_idempotency_and_isolation(
    client, monkeypatch
):
    admin = _admin_headers(client)
    user_id, headers = _create_user(client, admin)
    other_id, other_headers = _create_user(client, admin)
    key = _create_key(client, headers)
    other_key = _create_key(client, other_headers)

    # 未带 Key
    assert client.post("/api/agent/invoke/async", json={"input": "hi"}).status_code == 401
    assert client.get("/api/agent/invoke/tasks").status_code == 401

    # 回调地址非法 scheme 被拒绝
    bad_cb = client.post(
        "/api/agent/invoke/async",
        headers={"X-Api-Key": key},
        json={"input": "hi", "callback_url": "ftp://example.com/hook"},
    )
    assert bad_cb.status_code == 400

    calls = []
    callback_calls = []

    async def fake_run_turn(params):
        calls.append(params)
        return {
            "content": "异步完成",
            "structured_output": {"summary": "ok"},
            "structured_error": "",
        }

    async def fake_validate_callback(session, user, url):
        return str(url or "")

    async def fake_send_callback(url, payload, secret=""):
        callback_calls.append((url, payload, secret))

    monkeypatch.setattr("app.services.agent.invoke_tasks.async_run_turn", fake_run_turn)
    monkeypatch.setattr(
        "app.services.agent.invoke_tasks._validate_callback_url", fake_validate_callback
    )
    monkeypatch.setattr(
        "app.services.agent.invoke_tasks._send_callback", fake_send_callback
    )

    body = {
        "input": "处理事件",
        "structured_output": True,
        "fields": [{"name": "summary", "type": "string", "required": True}],
        "callback_url": "https://callback.example.com/hook",
        "idempotency_key": "evt-001",
    }
    submitted = client.post(
        "/api/agent/invoke/async", headers={"X-Api-Key": key}, json=body
    )
    assert submitted.status_code == 200, submitted.text
    task = submitted.json()["data"]
    task_id = task["task_id"]
    assert task["status"] in ("pending", "running", "succeeded")
    assert task.get("callback_secret")

    done = _wait_task(client, key, task_id)
    assert done["status"] == "succeeded", done
    assert done["content"] == "异步完成"
    assert done["structured_output"] == {"summary": "ok"}
    assert done["conversation_id"]
    assert calls and calls[0]["structured_output_enabled"] is True
    assert calls[0]["source"] == "api"

    # 等待回调完成
    for _ in range(40):
        if callback_calls:
            break
        time.sleep(0.05)
    assert callback_calls, "回调未触发"
    callback_url, callback_payload, callback_secret = callback_calls[0]
    assert callback_url == "https://callback.example.com/hook"
    assert callback_secret == task["callback_secret"]
    assert callback_payload["status"] == "succeeded"
    assert callback_payload["task_id"] == task_id
    assert callback_payload["result"]["content"] == "异步完成"

    # 幂等键重复提交返回同一任务，不重复执行
    again = client.post(
        "/api/agent/invoke/async", headers={"X-Api-Key": key}, json=body
    )
    assert again.status_code == 200, again.text
    assert again.json()["data"]["task_id"] == task_id
    assert len(calls) == 1

    # 任务列表包含该任务；其他用户的 Key 看不到
    listed = client.get(
        "/api/agent/invoke/tasks", headers={"X-Api-Key": key}
    ).json()["data"]
    assert any(item["task_id"] == task_id for item in listed)
    assert (
        client.get(
            f"/api/agent/invoke/tasks/{task_id}", headers={"X-Api-Key": other_key}
        ).status_code
        == 404
    )

    # 已结束任务不能取消
    assert (
        client.post(
            f"/api/agent/invoke/tasks/{task_id}/cancel", headers={"X-Api-Key": key}
        ).status_code
        == 400
    )

    # 登录用户在前端接口也能查看自己的异步任务，其他用户不可见
    my_tasks = client.get("/api/agent/async-tasks", headers=headers).json()["data"]
    assert any(item["task_id"] == task_id for item in my_tasks)
    my_task = client.get(f"/api/agent/async-tasks/{task_id}", headers=headers).json()["data"]
    assert my_task["status"] == "succeeded"
    assert (
        client.get(f"/api/agent/async-tasks/{task_id}", headers=other_headers).status_code
        == 404
    )
    assert (
        client.post(f"/api/agent/async-tasks/{task_id}/cancel", headers=headers).status_code
        == 400
    )

    # 失败任务记录失败原因
    async def failing_run_turn(params):
        raise RuntimeError("模拟失败")

    monkeypatch.setattr("app.services.agent.invoke_tasks.async_run_turn", failing_run_turn)
    failed_submit = client.post(
        "/api/agent/invoke/async",
        headers={"X-Api-Key": key},
        json={"input": "失败事件", "idempotency_key": "evt-fail"},
    )
    assert failed_submit.status_code == 200, failed_submit.text
    failed = _wait_task(client, key, failed_submit.json()["data"]["task_id"])
    assert failed["status"] == "failed"
    assert "模拟失败" in failed["error"]

    # 回调失败重试：第一次失败、第二次成功，记录尝试次数与 sent 状态
    from app.services.agent import invoke_tasks as task_service

    monkeypatch.setattr(task_service, "_CALLBACK_BACKOFF_SECONDS", (0, 0))
    monkeypatch.setattr("app.services.agent.invoke_tasks.async_run_turn", fake_run_turn)
    retry_calls = []

    async def flaky_callback(url, payload, secret=""):
        retry_calls.append((url, payload, secret))
        if len(retry_calls) == 1:
            raise RuntimeError("first callback failed")

    monkeypatch.setattr("app.services.agent.invoke_tasks._send_callback", flaky_callback)
    retry_submit = client.post(
        "/api/agent/invoke/async",
        headers={"X-Api-Key": key},
        json={
            "input": "重试回调事件",
            "callback_url": "https://callback.example.com/retry",
            "idempotency_key": "evt-retry",
        },
    )
    assert retry_submit.status_code == 200, retry_submit.text
    retry_id = retry_submit.json()["data"]["task_id"]
    _wait_task(client, key, retry_id)
    for _ in range(60):
        detail = client.get(
            f"/api/agent/invoke/tasks/{retry_id}", headers={"X-Api-Key": key}
        ).json()["data"]
        if detail.get("callback_status") == "sent":
            break
        time.sleep(0.05)
    assert detail["callback_status"] == "sent"
    assert detail["callback_attempts"] == 2
    assert len(retry_calls) == 2

    # 回调签名：同一 secret/body 生成稳定 sha256= 签名
    body = b'{"task_id":"x","status":"succeeded"}'
    sig1 = task_service._sign_callback_body("secret-a", body)
    sig2 = task_service._sign_callback_body("secret-a", body)
    sig3 = task_service._sign_callback_body("secret-b", body)
    assert sig1.startswith("sha256=") and sig1 == sig2 and sig1 != sig3

    client.delete(f"/api/admin/users/{user_id}", headers=admin)
    client.delete(f"/api/admin/users/{other_id}", headers=admin)
