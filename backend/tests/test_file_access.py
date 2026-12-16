"""Agent 文件访问范围：真实路径沙箱、个人收窄与管理员开关回归测试。"""

from __future__ import annotations

import asyncio
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.core.config import settings
from app.main import app
from app.services.agent.runtime import file_access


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


def _create_user(client: TestClient, admin: dict) -> tuple[str, str, dict]:
    username = f"fa_{uuid.uuid4().hex[:10]}"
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
    user_id = response.json()["data"]["id"]
    return user_id, username, _login(client, username)


def test_guarded_backend_blocks_outside_and_other_user(tmp_path):
    from agentscope.tool import Read

    from app.services.agent.runtime.file_sandbox import (
        GuardedLocalBackend,
        PathAccessDenied,
    )

    workspace = tmp_path / "tenant" / "user_a" / "workspace"
    personal = tmp_path / "tenant" / "user_a"
    dept = tmp_path / "tenant" / "dept_1"
    company = tmp_path / "tenant" / "company"
    other = tmp_path / "tenant" / "user_b"
    outside = tmp_path / "outside"
    for folder in (workspace, personal, dept, company, other, outside):
        folder.mkdir(parents=True, exist_ok=True)
    (workspace / "a.txt").write_text("workspace-ok", encoding="utf-8")
    (personal / "memory").mkdir()
    (personal / "memory" / "m.md").write_text("personal-ok", encoding="utf-8")
    (dept / "d.txt").write_text("dept-ok", encoding="utf-8")
    (company / "c.txt").write_text("company-ok", encoding="utf-8")
    (other / "secret.txt").write_text("other-secret", encoding="utf-8")
    (outside / "passwd").write_text("outside-secret", encoding="utf-8")

    backend = GuardedLocalBackend(
        workdir=str(workspace),
        read_roots=[str(workspace), str(personal), str(dept), str(company)],
        write_roots=[str(workspace), str(dept), str(company)],
    )

    async def scenario():
        assert await backend.read_file(str(workspace / "a.txt")) == b"workspace-ok"
        assert await backend.read_file(str(personal / "memory" / "m.md")) == b"personal-ok"
        assert await backend.read_file(str(dept / "d.txt")) == b"dept-ok"
        assert await backend.read_file(str(company / "c.txt")) == b"company-ok"

        for blocked in (other / "secret.txt", outside / "passwd"):
            with pytest.raises(PathAccessDenied):
                await backend.read_file(str(blocked))
            chunk = await Read(backend=backend).call(file_path=str(blocked))
            text = "\n".join(
                getattr(block, "text", "") for block in chunk.content
            )
            assert "other-secret" not in text
            assert "outside-secret" not in text

        # 个人目录只读：写入仅允许 workspace / dept / company
        with pytest.raises(PathAccessDenied):
            await backend.write_file(str(personal / "hack.txt"), b"x")
        await backend.write_file(str(company / "new.txt"), b"new")
        assert (company / "new.txt").read_bytes() == b"new"

        # 符号链接逃逸必须被真实路径校验拦截
        link = workspace / "escape.txt"
        link.symlink_to(outside / "passwd")
        with pytest.raises(PathAccessDenied):
            await backend.read_file(str(link))

        # 只允许 Glob/Grep 的内部子进程
        with pytest.raises(PathAccessDenied):
            await backend.exec_shell(["cat", str(outside / "passwd")])

    asyncio.run(scenario())


def test_department_category_path_requires_department():
    fake = SimpleNamespace(id="u1", department_id=None)
    assert file_access._category_path("department", "t1", fake) == ""
    fake.department_id = "d1"
    path = file_access._category_path("department", "t1", fake)
    assert path.endswith("tenant_t1/dept_d1")


def test_file_access_api_personal_narrow_and_admin_lock(client):
    admin = _admin_headers(client)
    _, username, user_headers = _create_user(client, admin)

    view = client.get("/api/agent/file-access", headers=user_headers)
    assert view.status_code == 200, view.text
    data = view.json()["data"]
    assert data["use_default"] is True
    categories = {item["key"]: item for item in data["categories"]}
    assert categories["personal"]["effective"] is True
    assert categories["company"]["effective"] is True
    # 未归属部门：部门文件夹不可用
    assert categories["department"]["effective"] is False
    assert categories["department"]["available"] is False
    folder_keys = {item["key"] for item in data["folders"]}
    assert "workspace" in folder_keys and "company" in folder_keys
    assert "department" not in folder_keys

    # 个人关闭公司文件夹：只允许收窄
    updated = client.put(
        "/api/agent/file-access",
        headers=user_headers,
        json={"personal": True, "department": True, "company": False},
    )
    assert updated.status_code == 200, updated.text
    updated_data = updated.json()["data"]
    assert updated_data["use_default"] is False
    updated_categories = {item["key"]: item for item in updated_data["categories"]}
    assert updated_categories["company"]["effective"] is False
    assert updated_categories["company"]["reason"] == "个人已关闭"
    assert "company" not in {item["key"] for item in updated_data["folders"]}

    # 恢复默认后重新跟随管理员
    reset = client.delete("/api/agent/file-access", headers=user_headers)
    assert reset.status_code == 200, reset.text
    assert reset.json()["data"]["use_default"] is True
    assert reset.json()["data"]["admin_allowed"]["company"] is True

    # 超管关闭个人文件夹：个人生效为关闭且不能自行开启
    key = "security.file_access_personal"
    try:
        saved = client.put(
            f"/api/admin/configs/{key}", headers=admin, json={"value": False}
        )
        assert saved.status_code == 200, saved.text

        locked = client.get("/api/agent/file-access", headers=user_headers).json()["data"]
        personal = {item["key"]: item for item in locked["categories"]}["personal"]
        assert personal["admin_allowed"] is False
        assert personal["locked"] is True
        assert personal["effective"] is False
        assert "personal" not in {item["key"] for item in locked["folders"]}

        forbidden = client.put(
            "/api/agent/file-access",
            headers=user_headers,
            json={"personal": True, "department": True, "company": True},
        )
        assert forbidden.status_code == 403
        assert "管理员已关闭" in forbidden.json()["msg"]
    finally:
        client.post(f"/api/admin/configs/{key}/reset", headers=admin)

    # 未登录拒绝
    assert client.get("/api/agent/file-access").status_code == 401
    # 普通用户不能修改全局配置
    assert (
        client.put(
            "/api/admin/configs/security.file_access_company",
            headers=user_headers,
            json={"value": False},
        ).status_code
        == 403
    )
