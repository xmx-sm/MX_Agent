"""Agent 文件访问范围：真实路径沙箱、个人自控、共享收缩与管理员开关回归测试。"""

from __future__ import annotations

import asyncio
import uuid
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


def _categories(data: dict) -> dict:
    return {item["key"]: item for item in data["categories"]}


def _folder_keys(data: dict) -> set[str]:
    return {item["key"] for item in data["folders"]}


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
        folders=[
            {"key": "workspace", "label": "个人工作区", "path": str(workspace),
             "access_label": "读写", "readable": True, "writable": True},
            {"key": "company", "label": "公司文件夹", "path": str(company),
             "access_label": "只读", "readable": True, "writable": False},
        ],
    )

    async def scenario():
        assert await backend.read_file(str(workspace / "a.txt")) == b"workspace-ok"
        assert await backend.read_file(str(personal / "memory" / "m.md")) == b"personal-ok"
        assert await backend.read_file(str(dept / "d.txt")) == b"dept-ok"
        assert await backend.read_file(str(company / "c.txt")) == b"company-ok"

        for blocked in (other / "secret.txt", outside / "passwd"):
            with pytest.raises(PathAccessDenied) as error:
                await backend.read_file(str(blocked))
            message = str(error.value)
            assert "越权" in message
            assert str(workspace) in message
            assert str(company) in message
            assert "不要继续尝试其他目录" in message
            with pytest.raises(PathAccessDenied) as tool_error:
                await Read(backend=backend).call(file_path=str(blocked))
            text = str(tool_error.value)
            assert "越权" in text and str(workspace) in text
            assert "other-secret" not in text
            assert "outside-secret" not in text

        # 未授权的写根（个人目录）不可写；授权目录可写
        with pytest.raises(PathAccessDenied):
            await backend.write_file(str(personal / "hack.txt"), b"x")
        await backend.write_file(str(company / "new.txt"), b"new")
        assert (company / "new.txt").read_bytes() == b"new"

        # 个人文件夹允许写入时，授权写根内可写
        writable_personal = GuardedLocalBackend(
            workdir=str(workspace),
            read_roots=[str(personal)],
            write_roots=[str(workspace), str(personal)],
        )
        await writable_personal.write_file(str(personal / "mine.txt"), b"mine")
        assert (personal / "mine.txt").read_bytes() == b"mine"

        # 符号链接逃逸必须被真实路径校验拦截
        link = workspace / "escape.txt"
        link.symlink_to(outside / "passwd")
        with pytest.raises(PathAccessDenied):
            await backend.read_file(str(link))

        # 只允许 Glob/Grep 的内部子进程
        with pytest.raises(PathAccessDenied):
            await backend.exec_shell(["cat", str(outside / "passwd")])

        # 开启「系统文件夹（全系统）」后，系统根目录 / 不受项目目录限制
        system_backend = GuardedLocalBackend(
            workdir=str(workspace),
            read_roots=["/"],
            write_roots=[str(workspace)],
            folders=[
                {"key": "system", "label": "系统文件夹（全系统）", "path": "/",
                 "access_label": "只读", "readable": True, "writable": False},
            ],
        )
        assert await system_backend.read_file(str(outside / "passwd")) == b"outside-secret"
        with pytest.raises(PathAccessDenied):
            await system_backend.write_file(str(outside / "new.txt"), b"x")

    asyncio.run(scenario())


def test_category_paths_and_system_root():
    fake = SimpleNamespace(id="u1", department_id=None)
    assert file_access._category_path("department", "t1", fake) == ""
    fake.department_id = "d1"
    assert file_access._category_path("department", "t1", fake).endswith(
        "tenant_t1/dept_d1"
    )
    # 系统文件夹 = 全系统根目录，不是项目/租户内目录
    assert file_access._category_path("system", "t1", fake) == "/"


def test_file_access_owned_full_control_and_shared_shrink(client):
    admin = _admin_headers(client)
    _, username, user_headers = _create_user(client, admin)

    view = client.get("/api/agent/file-access", headers=user_headers)
    assert view.status_code == 200, view.text
    data = view.json()["data"]
    assert data["use_default"] is True
    cats = _categories(data)

    # 自有目录：默认读写，个人完全控制
    for key in ("workspace", "personal"):
        assert cats[key]["owned"] is True
        assert cats[key]["readable"] is True
        assert cats[key]["writable"] is True
        assert cats[key]["locked_read"] is False
        assert cats[key]["locked_write"] is False

    # 共享目录：部门未归属不可用；公司默认读写；系统默认管理员关闭
    assert cats["department"]["available"] is False
    assert cats["department"]["effective"] is False
    assert cats["company"]["readable"] is True and cats["company"]["writable"] is True
    assert cats["system"]["owned"] is False
    assert cats["system"]["locked_read"] is True
    assert cats["system"]["locked_write"] is True
    assert cats["system"]["effective"] is False
    assert {"workspace", "personal", "company"} <= _folder_keys(data)

    # 个人可关闭自有目录写入，也可重新开启；共享目录按读/写分别收缩
    updated = client.put(
        "/api/agent/file-access",
        headers=user_headers,
        json={
            "personal": {"read": True, "write": True},
            "company": {"read": True, "write": False},
        },
    )
    assert updated.status_code == 200, updated.text
    updated_data = updated.json()["data"]
    assert updated_data["use_default"] is False
    updated_cats = _categories(updated_data)
    assert updated_cats["personal"]["writable"] is True
    assert updated_cats["company"]["readable"] is True
    assert updated_cats["company"]["writable"] is False
    company_folder = next(
        item for item in updated_data["folders"] if item["key"] == "company"
    )
    assert company_folder["access"] == "read_only"

    # 重置恢复管理员默认
    reset = client.delete("/api/agent/file-access", headers=user_headers)
    assert reset.status_code == 200, reset.text
    assert reset.json()["data"]["use_default"] is True
    assert _categories(reset.json()["data"])["company"]["writable"] is True

    keys = (
        "security.file_access_personal",
        "security.file_access_personal_write",
        "security.file_access_company",
        "security.file_access_company_write",
        "security.file_access_system",
        "security.file_access_system_write",
    )
    try:
        # 1) 自有目录个人完全控制：管理员默认关闭后，个人仍可自行开启
        for key in ("security.file_access_personal", "security.file_access_personal_write"):
            assert client.put(
                f"/api/admin/configs/{key}", headers=admin, json={"value": False}
            ).status_code == 200
        locked_self = client.get(
            "/api/agent/file-access", headers=user_headers
        ).json()["data"]
        personal = _categories(locked_self)["personal"]
        assert personal["owned"] is True
        assert personal["user_read"] is False and personal["user_write"] is False
        assert personal["locked_read"] is False and personal["locked_write"] is False

        enabled = client.put(
            "/api/agent/file-access",
            headers=user_headers,
            json={"personal": {"read": True, "write": True}},
        )
        assert enabled.status_code == 200, enabled.text
        personal = _categories(enabled.json()["data"])["personal"]
        assert personal["readable"] is True and personal["writable"] is True
        assert "personal" in _folder_keys(enabled.json()["data"])

        # 2) 共享目录为收缩模式：管理员关闭读取后个人不能自行开启
        assert client.put(
            "/api/admin/configs/security.file_access_company",
            headers=admin,
            json={"value": False},
        ).status_code == 200
        locked = client.get("/api/agent/file-access", headers=user_headers).json()["data"]
        company = _categories(locked)["company"]
        assert company["locked_read"] is True
        assert company["readable"] is False
        # 仅关闭读取上限时保留写入（读写独立）；再关闭写入后目录完全移出可访问列表
        assert company["writable"] is True
        company_folder = next(
            item for item in locked["folders"] if item["key"] == "company"
        )
        assert company_folder["access"] == "write_only"

        forbidden = client.put(
            "/api/agent/file-access",
            headers=user_headers,
            json={"company": {"read": True}},
        )
        assert forbidden.status_code == 403
        assert "管理员已关闭" in forbidden.json()["msg"]

        assert client.put(
            "/api/admin/configs/security.file_access_company_write",
            headers=admin,
            json={"value": False},
        ).status_code == 200
        no_company = client.get("/api/agent/file-access", headers=user_headers).json()["data"]
        company = _categories(no_company)["company"]
        assert company["readable"] is False and company["writable"] is False
        assert "company" not in _folder_keys(no_company)

        # 3) 系统文件夹：管理员可开放读取上限，个人写入不可越过上限
        assert client.put(
            "/api/admin/configs/security.file_access_system",
            headers=admin,
            json={"value": True},
        ).status_code == 200
        system_view = client.get(
            "/api/agent/file-access", headers=user_headers
        ).json()["data"]
        system = _categories(system_view)["system"]
        assert system["admin_read"] is True
        assert system["admin_write"] is False
        assert system["readable"] is True and system["writable"] is False
        assert "system" in _folder_keys(system_view)
        forbidden_write = client.put(
            "/api/agent/file-access",
            headers=user_headers,
            json={"system": {"write": True}},
        )
        assert forbidden_write.status_code == 403
    finally:
        for key in keys:
            client.post(f"/api/admin/configs/{key}/reset", headers=admin)
        client.delete("/api/agent/file-access", headers=user_headers)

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
