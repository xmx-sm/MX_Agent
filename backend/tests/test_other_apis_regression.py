"""其余主要业务接口回归测试：正例 + 反例。"""

from __future__ import annotations

import io
import uuid
import zipfile

import pytest
from fastapi.testclient import TestClient

from app.core.config import settings
from app.main import app


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as test_client:
        yield test_client


def _login(client: TestClient, account: str, password: str = "Test123456!") -> dict:
    r = client.post("/api/auth/login", json={"account": account, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['data']['access_token']}"}


@pytest.fixture(scope="module")
def admin(client: TestClient) -> dict:
    r = client.post(
        "/api/auth/login",
        json={
            "account": settings.seed_admin_username,
            "password": settings.seed_admin_password,
        },
    )
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['data']['access_token']}"}


def _create_user(client: TestClient, admin: dict, role: str = "user"):
    username = f"api_{uuid.uuid4().hex[:8]}"
    r = client.post(
        "/api/admin/users",
        headers=admin,
        json={
            "username": username,
            "password": "Test123456!",
            "nickname": username,
            "role": role,
        },
    )
    assert r.status_code == 200, r.text
    return r.json()["data"]["id"], username, _login(client, username)


# ── 公共/系统/菜单/权限接口 ────────────────────────────────────


def test_public_system_menus_and_permissions(client, admin):
    assert client.get("/api/health").status_code == 200
    site = client.get("/api/public/site")
    assert site.status_code == 200 and "site_name" in site.json()["data"]

    # 未登录 / 已登录
    assert client.get("/api/system/status").status_code == 401
    status = client.get("/api/system/status", headers=admin)
    assert status.status_code == 200 and "database" in status.json()["data"]
    assert client.get("/api/admin/security/policy", headers=admin).status_code == 200
    assert client.get("/api/admin/bot-workers", headers=admin).status_code == 200
    db_check = client.post(
        "/api/admin/security/db/check",
        headers=admin,
        json={"database": "db", "table": "t"},
    )
    assert db_check.status_code == 200 and "allowed" in db_check.json()["data"]

    # 菜单
    for path in ("/api/menus/mine", "/api/menus/catalog", "/api/menus/prefs"):
        r = client.get(path, headers=admin)
        assert r.status_code == 200, (path, r.text)
    assert client.put(
        "/api/menus/prefs", headers=admin, json={"order": {}, "hidden": []}
    ).status_code == 400
    r = client.put(
        "/api/menus/prefs", headers=admin, json={"order": {}, "hidden": ["menu.chat"]}
    )
    assert r.status_code == 200, r.text
    assert client.put(
        "/api/menus/prefs", headers=admin, json={"order": {}, "hidden": "bad"}
    ).status_code == 400
    assert client.delete("/api/menus/prefs", headers=admin).status_code == 200

    # 管理菜单 CRUD 正反例
    key = f"menu.test.{uuid.uuid4().hex[:6]}"
    created = client.post(
        "/api/admin/menus",
        headers=admin,
        json={"key": key, "title": "测试菜单", "path": "/test-menu"},
    )
    assert created.status_code == 200, created.text
    menu_id = created.json()["data"]["id"]
    assert client.put(
        f"/api/admin/menus/{menu_id}", headers=admin, json={"title": "改名"}
    ).status_code == 200
    assert client.post(
        "/api/admin/menus", headers=admin, json={"key": "", "title": ""}
    ).status_code == 400
    assert client.post(
        "/api/admin/menus/reorder", headers=admin, json={"ids": [menu_id]}
    ).status_code == 200
    assert client.delete(f"/api/admin/menus/{menu_id}", headers=admin).status_code == 200

    # 权限
    mine = client.get("/api/permissions/mine", headers=admin)
    assert mine.status_code == 200 and "effective" in mine.json()["data"]
    assert client.get("/api/permissions/team", headers=admin).status_code == 200
    assert client.get("/api/admin/permissions", headers=admin).status_code == 200
    assert client.put(
        "/api/admin/permissions/super_admin", headers=admin, json={"permissions": []}
    ).status_code == 400
    assert client.put(
        "/api/admin/permissions/bad-role", headers=admin, json={"permissions": []}
    ).status_code == 400
    # 超级管理员收缩自己被拒（权限固定）
    assert client.post(
        "/api/permissions/mine/shrink", headers=admin, json={"permissions": ["dashboard"]}
    ).status_code == 400


# ── Agent 配置 / 会话 / 子智能体 / 定时任务 / 预设 / 超级智能体 ──


def test_agent_config_conversations_and_resources(client, admin):
    # 工具权限目录 / 策略 / 审计
    assert client.get("/api/tools/catalog", headers=admin).status_code == 200
    assert client.get("/api/admin/tool-policy", headers=admin).status_code == 200
    defaults = client.get("/api/admin/tool-policy/defaults", headers=admin)
    assert defaults.status_code == 200 and "groups" in defaults.json()["data"]
    assert client.get("/api/admin/tool-audits", headers=admin).status_code == 200
    assert client.get("/api/tools/team", headers=admin).status_code == 200
    assert client.get("/api/tools/approvals", headers=admin).status_code == 200
    assert client.put(
        "/api/admin/tool-policy", headers=admin, json={"new_user_mode": "bad", "items": []}
    ).status_code == 400

    # Agent 配置
    ws = client.get("/api/agent/workspace", headers=admin)
    assert ws.status_code == 200 and "workspace" in ws.json()["data"]
    assert client.get("/api/agent/providers", headers=admin).status_code == 200
    assert client.get("/api/agent/config", headers=admin).status_code == 200
    assert client.put(
        "/api/agent/config",
        headers=admin,
        json={"use_system_default": True, "temperature": "abc"},
    ).status_code == 400
    assert client.put(
        "/api/agent/config", headers=admin, json={"use_system_default": True}
    ).status_code == 200
    assert client.delete("/api/agent/config", headers=admin).status_code == 200
    assert client.get("/api/agent/stats", headers=admin).status_code == 200

    # 会话 CRUD + 参数错误
    created = client.post("/api/agent/conversations", headers=admin, json={"title": "API 测试"})
    assert created.status_code == 200, created.text
    conv_id = created.json()["data"]["id"]
    assert client.get("/api/agent/conversations", headers=admin).status_code == 200
    assert client.patch(
        f"/api/agent/conversations/{conv_id}", headers=admin, json={"title": "改名"}
    ).status_code == 200
    assert client.get(
        f"/api/agent/conversations/{conv_id}/messages", headers=admin
    ).status_code == 200
    assert client.patch(
        f"/api/agent/conversations/{conv_id}", headers=admin, json={"title": 123}
    ).status_code == 400
    assert client.delete(f"/api/agent/conversations/{conv_id}", headers=admin).status_code == 200
    assert client.delete(f"/api/agent/conversations/{conv_id}", headers=admin).status_code == 404

    # 子智能体
    assert client.post(
        "/api/agent/subagents", headers=admin, json={"name": "missing_prompt"}
    ).status_code == 400
    assert client.post(
        "/api/agent/subagents",
        headers=admin,
        json={"name": "bad_tools", "system_prompt": "x", "tools": "not-list"},
    ).status_code == 400
    sub = client.post(
        "/api/agent/subagents",
        headers=admin,
        json={"name": f"sub_{uuid.uuid4().hex[:6]}", "system_prompt": "你是测试助手"},
    )
    assert sub.status_code == 200, sub.text
    sub_id = sub.json()["data"]["id"]
    assert client.get("/api/agent/subagents", headers=admin).status_code == 200
    assert client.delete(f"/api/agent/subagents/{sub_id}", headers=admin).status_code == 200
    assert client.delete(f"/api/agent/subagents/{sub_id}", headers=admin).status_code == 404

    # 定时任务
    assert client.post(
        "/api/agent/scheduled-jobs",
        headers=admin,
        json={"name": "", "instruction": "x"},
    ).status_code in (400, 422)
    assert client.post(
        "/api/agent/scheduled-jobs",
        headers=admin,
        json={
            "name": "bad_mode",
            "instruction": "x",
            "schedule_mode": "bad",
        },
    ).status_code == 400
    job = client.post(
        "/api/agent/scheduled-jobs",
        headers=admin,
        json={
            "name": f"job_{uuid.uuid4().hex[:6]}",
            "instruction": "测试任务",
            "interval_seconds": 3600,
        },
    )
    assert job.status_code == 200, job.text
    job_id = job.json()["data"]["id"]
    assert client.get("/api/agent/scheduled-jobs", headers=admin).status_code == 200
    assert client.post(
        f"/api/agent/scheduled-jobs/{job_id}/toggle",
        headers=admin,
        json={"enabled": False},
    ).status_code == 200
    assert client.post(
        f"/api/agent/scheduled-jobs/{job_id}/toggle", headers=admin, json={}
    ).status_code == 400
    assert client.delete(f"/api/agent/scheduled-jobs/{job_id}", headers=admin).status_code == 200

    # 模型预设
    assert client.post("/api/agent/model-preset", headers=admin, json={}).status_code == 400
    preset = client.post(
        "/api/agent/model-preset",
        headers=admin,
        json={
            "name": f"preset_{uuid.uuid4().hex[:6]}",
            "base_url": "https://api.example.com/v1",
            "model": "test-model",
        },
    )
    assert preset.status_code == 200, preset.text
    preset_id = preset.json()["data"]["id"]
    assert client.get("/api/agent/model-presets", headers=admin).status_code == 200
    assert client.delete(f"/api/agent/model-preset?id={preset_id}", headers=admin).status_code in (200, 400, 404)

    # 超级智能体
    assert client.get("/api/agent/super-agent", headers=admin).status_code == 200
    assert client.get("/api/agent/super-agents", headers=admin).status_code == 200
    assert client.post(
        "/api/agent/super-agent",
        headers=admin,
        json={"name": f"super_{uuid.uuid4().hex[:6]}", "enabled": False},
    ).status_code == 400
    saved = client.post(
        "/api/agent/super-agent",
        headers=admin,
        json={
            "name": f"super_{uuid.uuid4().hex[:6]}",
            "enabled": False,
            "main": {"name": "主智能体", "system_prompt": "你是主智能体"},
        },
    )
    assert saved.status_code == 200, saved.text


# ── 知识库 / 记忆 / 工具配置 ────────────────────────────────────


def test_knowledge_memory_and_tool_config(client, admin):
    # 知识库
    assert client.post(
        "/api/agent/knowledge/libraries", headers=admin, json={"name": ""}
    ).status_code == 400
    lib = client.post(
        "/api/agent/knowledge/libraries",
        headers=admin,
        json={"name": f"lib_{uuid.uuid4().hex[:6]}"},
    )
    assert lib.status_code == 200, lib.text
    lib_id = lib.json()["data"]["id"]
    try:
        assert client.get("/api/agent/knowledge/libraries", headers=admin).status_code == 200
        assert client.put(
            f"/api/agent/knowledge/libraries/{lib_id}",
            headers=admin,
            json={"description": "updated"},
        ).status_code == 200
        assert client.get(
            "/api/agent/knowledge/libraries", headers=admin
        ).status_code == 200
        assert client.get(
            "/api/agent/knowledge/libraries/missing/shares", headers=admin
        ).status_code == 404

        # 文档上传正反例
        upload = client.post(
            "/api/agent/knowledge/documents/upload",
            headers=admin,
            files={"file": ("note.txt", b"hello knowledge", "text/plain")},
            data={"library_id": lib_id},
        )
        assert upload.status_code == 200, upload.text
        doc_id = upload.json()["data"]["id"]
        assert client.get(
            "/api/agent/knowledge/documents", headers=admin, params={"library_id": lib_id}
        ).status_code == 200
        assert client.delete(
            f"/api/agent/knowledge/documents/{doc_id}", headers=admin
        ).status_code == 200
        assert client.post(
            "/api/agent/knowledge/documents/upload",
            headers=admin,
            data={"library_id": lib_id},
        ).status_code == 400

        assert client.post(
            "/api/agent/knowledge/search", headers=admin, json={"query": ""}
        ).status_code == 400
        assert client.post(
            "/api/agent/knowledge/search", headers=admin, json={"query": "hello"}
        ).status_code == 200
        assert client.get("/api/agent/knowledge/parse-config", headers=admin).status_code == 200
        assert client.put(
            "/api/agent/knowledge/parse-config",
            headers=admin,
            json={"parse_concurrency": 0},
        ).status_code == 200
    finally:
        client.delete(f"/api/agent/knowledge/libraries/{lib_id}", headers=admin)

    # 长期记忆
    assert client.get("/api/agent/memory", headers=admin).status_code == 200
    assert client.put("/api/agent/memory", headers=admin, json={"enabled": True}).status_code == 200
    name = f"api_mem_{uuid.uuid4().hex[:6]}.md"
    assert client.put(
        f"/api/agent/memory/files/{name}", headers=admin, json={"content": "hello"}
    ).status_code == 200
    assert client.get(f"/api/agent/memory/files/{name}", headers=admin).status_code == 200
    assert client.get("/api/agent/memory/files", headers=admin).status_code == 200
    assert client.delete(f"/api/agent/memory/files/{name}", headers=admin).status_code == 200
    assert client.get(f"/api/agent/memory/files/{name}", headers=admin).status_code == 404
    assert client.delete("/api/agent/memory", headers=admin).status_code == 200

    # 工具连接配置
    for category in ("email", "db", "embedding"):
        assert client.get(f"/api/agent/tool-config/{category}", headers=admin).status_code == 200
    assert client.get("/api/agent/tool-config/unknown", headers=admin).status_code == 400
    assert client.put(
        "/api/agent/tool-config/email",
        headers=admin,
        json={"use_default": False, "config": {}},
    ).status_code == 400
    assert client.put(
        "/api/agent/tool-config/db",
        headers=admin,
        json={"use_default": False, "config": {"db_type": "bad"}},
    ).status_code == 400
    assert client.put(
        "/api/agent/tool-config/db",
        headers=admin,
        json={"use_default": True},
    ).status_code == 200
    assert client.delete("/api/agent/tool-config/db", headers=admin).status_code == 200
    assert client.post("/api/agent/tool-config/unknown/test", headers=admin).status_code == 400

    # 附件
    att = client.post(
        "/api/agent/attachments",
        headers=admin,
        files={"file": ("a.txt", b"attachment", "text/plain")},
    )
    assert att.status_code == 200, att.text
    assert client.post("/api/agent/attachments", headers=admin).status_code == 400


# ── Skills / 圆桌 / A2A 会话列表 ────────────────────────────────


def test_skills_roundtable_and_a2a_aux(client, admin):
    def make_zip(content: bytes = b"# Skill\n\ndescription: test skill\n") -> bytes:
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as archive:
            archive.writestr("SKILL.md", content)
        return buf.getvalue()

    # 非法 ZIP
    bad = client.post(
        "/api/agent/skills/upload",
        headers=admin,
        files={"file": ("bad.zip", b"not-a-zip", "application/zip")},
        data={"name": "bad"},
    )
    assert bad.status_code == 400
    good = client.post(
        "/api/agent/skills/upload",
        headers=admin,
        files={"file": ("skill.zip", make_zip(), "application/zip")},
        data={"name": f"skill_{uuid.uuid4().hex[:6]}"},
    )
    assert good.status_code == 200, good.text
    skill_id = good.json()["data"]["id"]
    assert client.get("/api/agent/skills", headers=admin).status_code == 200
    assert client.patch(
        f"/api/agent/skills/{skill_id}", headers=admin, json={"is_active": False}
    ).status_code == 200
    assert client.delete(f"/api/agent/skills/{skill_id}", headers=admin).status_code == 200
    assert client.delete(f"/api/agent/skills/{skill_id}", headers=admin).status_code == 404

    # 圆桌：无成员该 400；合法配置成功
    assert client.post("/api/agent/roundtable", headers=admin, json={"name": "empty"}).status_code == 400
    rt = client.post(
        "/api/agent/roundtable",
        headers=admin,
        json={
            "name": f"rt_{uuid.uuid4().hex[:6]}",
            "enabled": False,
            "members": [
                {"name": "A", "system_prompt": "你是 A"},
                {"name": "B", "system_prompt": "你是 B"},
            ],
        },
    )
    assert rt.status_code == 200, rt.text
    assert client.get("/api/agent/roundtables", headers=admin).status_code == 200
    assert client.get("/api/agent/roundtable", headers=admin).status_code == 200
    assert client.post(
        "/api/agent/roundtable/continue/missing-conversation", headers=admin
    ).status_code == 404
    assert client.delete("/api/agent/roundtable", headers=admin).status_code == 200

    # A2A 辅助列表
    assert client.get("/api/agent/a2a/sessions", headers=admin).status_code == 200
    assert client.get("/api/agent/a2a/invocations", headers=admin).status_code == 200
    assert client.delete("/api/agent/a2a/sessions/missing", headers=admin).status_code == 404


# ── 公司 / 部门 / 成员 / 机器人 ─────────────────────────────────


def test_tenant_departments_members_and_bots(client, admin):
    # 用户管理 CRUD + 反例
    assert client.post("/api/admin/users", headers=admin, json={}).status_code == 400
    uid, username, user_h = _create_user(client, admin)
    assert client.post(
        "/api/admin/users",
        headers=admin,
        json={"username": username, "password": "Test123456!", "nickname": "dup"},
    ).status_code in (400, 409)
    assert client.get(
        "/api/admin/users", headers=admin, params={"keyword": username}
    ).status_code == 200
    assert client.put(
        f"/api/admin/users/{uid}", headers=admin, json={"nickname": "新昵称"}
    ).status_code == 200
    assert client.get(f"/api/admin/users/{uid}/permissions", headers=admin).status_code == 200
    assert client.delete(f"/api/admin/users/{uid}", headers=admin).status_code == 200

    # 公司 CRUD / 成员 / 部门
    assert client.get(
        "/api/admin/tenants/missing-tenant/members", headers=admin
    ).status_code == 404
    assert client.get(
        "/api/admin/tenants/missing-tenant/departments", headers=admin
    ).status_code == 404
    name = f"tenant_{uuid.uuid4().hex[:6]}"
    created = client.post("/api/admin/tenants", headers=admin, json={"name": name})
    assert created.status_code == 200, created.text
    tid = created.json()["data"]["id"]
    try:
        assert client.get("/api/admin/tenants", headers=admin).status_code == 200
        assert client.put(
            f"/api/admin/tenants/{tid}", headers=admin, json={"plan": "pro"}
        ).status_code == 200

        member_username = f"tm_{uuid.uuid4().hex[:6]}"
        member = client.post(
            f"/api/admin/tenants/{tid}/members",
            headers=admin,
            json={
                "username": member_username,
                "password": "Test123456!",
                "nickname": member_username,
                "role": "admin",
            },
        )
        assert member.status_code == 200, member.text
        members = client.get(
            f"/api/admin/tenants/{tid}/members", headers=admin
        ).json()["data"]
        member_row = next(item for item in members if item["username"] == member_username)
        member_id = member_row["id"]
        assert client.post(
            f"/api/admin/tenants/{tid}/members/{member_id}/reset-password",
            headers=admin,
            json={"new_password": "NewPass123456!"},
        ).status_code == 200

        dept = client.post(
            f"/api/admin/tenants/{tid}/departments",
            headers=admin,
            json={"name": "研发部"},
        )
        assert dept.status_code == 200, dept.text
        dept_id = dept.json()["data"]["id"]
        assert client.get(
            f"/api/admin/tenants/{tid}/departments", headers=admin
        ).status_code == 200
        assert client.put(
            f"/api/tenant/departments/{dept_id}",
            headers=admin,
            params={"tenant_id": tid},
            json={"name": "技术部"},
        ).status_code == 200
        assert client.delete(
            f"/api/tenant/departments/{dept_id}",
            headers=admin,
            params={"tenant_id": tid},
        ).status_code == 200
        assert client.delete(
            f"/api/admin/tenants/{tid}/members/{member_id}", headers=admin
        ).status_code == 200

        # 删除公司确认名错误 -> 400
        assert client.request(
            "DELETE",
            f"/api/admin/tenants/{tid}",
            headers=admin,
            json={"confirm_name": "wrong"},
        ).status_code == 400
    finally:
        client.request(
            "DELETE",
            f"/api/admin/tenants/{tid}",
            headers=admin,
            json={"confirm_name": name},
        )

    # 机器人基础 CRUD 正反例
    assert client.post("/api/bots", headers=admin, json={"name": ""}).status_code in (400, 422)
    bot = client.post(
        "/api/bots",
        headers=admin,
        json={"name": f"bot_{uuid.uuid4().hex[:6]}", "platform": "webhook"},
    )
    assert bot.status_code == 200, bot.text
    bot_id = bot.json()["data"]["id"]
    assert client.get("/api/bots", headers=admin).status_code == 200
    assert client.get(f"/api/bots/{bot_id}", headers=admin).status_code == 200
    assert client.patch(
        f"/api/bots/{bot_id}", headers=admin, json={"enabled": False}
    ).status_code == 200
    assert client.post(
        f"/api/bots/{bot_id}/rotate-secret", headers=admin
    ).status_code == 200
    assert client.delete(f"/api/bots/{bot_id}", headers=admin).status_code == 200
    assert client.get(f"/api/bots/{bot_id}", headers=admin).status_code == 404
    assert client.get("/api/bots/scoped", headers=admin).status_code == 200


def test_reasoning_effort_maps_to_provider_supported_values():
    from typing import get_args

    from agentscope.model import DeepSeekChatModel

    from scope.llm._factory import _build_parameters

    def _literal_values(annotation):
        values = []
        for arg in get_args(annotation):
            if isinstance(arg, str):
                values.append(arg)
            else:
                values.extend(_literal_values(arg))
        return values

    field = DeepSeekChatModel.Parameters.model_fields["reasoning_effort"]
    allowed = _literal_values(getattr(field, "annotation", None))
    assert allowed, "DeepSeekChatModel 应声明 reasoning_effort 可选值"

    medium = _build_parameters(
        DeepSeekChatModel, "deepseek", {"think": False, "reasoning_effort": "medium"}
    )
    assert medium.reasoning_effort in allowed
    # 旧版仅支持 high/max；新版若支持 medium 则保留 middle 档
    assert medium.reasoning_effort == ("medium" if "medium" in allowed else "high")
    xhigh = _build_parameters(
        DeepSeekChatModel, "deepseek", {"think": False, "reasoning_effort": "xhigh"}
    )
    assert xhigh.reasoning_effort in allowed
    assert xhigh.reasoning_effort == ("xhigh" if "xhigh" in allowed else "max")


def test_personal_storage_paths_unified_under_tenant(client, admin):
    me = client.get("/api/auth/me", headers=admin).json()["data"]["user"]
    uid = me["id"]
    tid = me.get("tenant_id") or "platform"
    prefix = f"/tenant_{tid}/user_{uid}/"

    workspace = client.get("/api/agent/workspace", headers=admin).json()["data"]
    assert prefix + "workspace" in workspace["workspace"]
    memory = client.get("/api/agent/memory", headers=admin).json()["data"]
    assert prefix + "memory" in memory["path"]

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        archive.writestr("SKILL.md", "# Skill\n\ndescription: path test\n")
    name = f"path_skill_{uuid.uuid4().hex[:6]}"
    uploaded = client.post(
        "/api/agent/skills/upload",
        headers=admin,
        files={"file": ("skill.zip", buf.getvalue(), "application/zip")},
        data={"name": name},
    )
    assert uploaded.status_code == 200, uploaded.text
    skill_id = uploaded.json()["data"]["id"]
    try:
        rows = client.get("/api/agent/skills", headers=admin).json()["data"]
        row = next(item for item in rows if item["id"] == skill_id)
        assert prefix + "skills" in row["directory"]
    finally:
        client.delete(f"/api/agent/skills/{skill_id}", headers=admin)


def test_legacy_user_dirs_merge_into_tenant(tmp_path, monkeypatch):
    from app.services.agent.runtime import scope_bridge as bridge

    monkeypatch.setattr(bridge, "WORKSPACE_ROOT", tmp_path)
    old1 = tmp_path / "user_u1" / "memory"
    old1.mkdir(parents=True)
    (old1 / "a.md").write_text("legacy", encoding="utf-8")
    target_ws = tmp_path / "tenant_t1" / "user_u1" / "workspace"
    target_ws.mkdir(parents=True)
    (target_ws / "keep.txt").write_text("new", encoding="utf-8")
    old2 = tmp_path / "user_u2" / "attachments"
    old2.mkdir(parents=True)
    (old2 / "b.txt").write_text("platform", encoding="utf-8")

    moved = bridge.migrate_user_dirs({"u1": "t1", "u2": None})
    assert moved == 2
    assert not (tmp_path / "user_u1").exists()
    assert not (tmp_path / "user_u2").exists()
    assert (tmp_path / "tenant_t1" / "user_u1" / "memory" / "a.md").read_text() == "legacy"
    assert (target_ws / "keep.txt").read_text() == "new"
    assert (
        tmp_path / "tenant_platform" / "user_u2" / "attachments" / "b.txt"
    ).read_text() == "platform"
