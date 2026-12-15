"""全接口深度测试：遍历 OpenAPI 全部路由，覆盖正常/异常/少参数/错参数等场景。

运行：
    cd backend
    ../.venv/bin/python scripts/api_deep_test.py

使用隔离 SQLite 数据库，不访问真实业务库；外部副作用接口跳过“正常请求”，
但仍测试未登录、参数缺失、类型错误、非法 JSON 等负向场景。
输出：
    backend/doc/api_deep_test_report.json
    backend/doc/全接口深度测试报告.md
"""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import tempfile
import uuid
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))
_TMP = tempfile.TemporaryDirectory(prefix="agent_scope_deep_api_")
os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{Path(_TMP.name) / 'deep.db'}"
os.environ["DB_APP_URL"] = ""
os.environ["RATE_LIMIT_ENABLED"] = "false"
os.environ["SEED_DEMO_USERS"] = "false"
os.environ["AGENT_SCOPE_ALLOW_INTERNAL_URLS"] = "false"
os.environ["AGENT_SCOPE_ALLOW_UNSAFE_TOOLS"] = "false"

from fastapi.testclient import TestClient  # noqa: E402

from app.core.config import settings  # noqa: E402
from app.main import app  # noqa: E402

DOC = BACKEND / "doc"
REPORT_JSON = DOC / "api_deep_test_report.json"
REPORT_MD = DOC / "全接口深度测试报告.md"

# 正常请求会调用真实外部服务或长连接/异步流的接口：仅跳过 valid 调用，负向场景仍全测。
SKIP_VALID = {
    "/api/admin/email/test",
    "/api/admin/agent/models",
    "/api/agent/models",
    "/api/agent/models/test",
    "/api/agent/chat/stream",
    "/api/agent/roundtable/stream",
    "/api/agent/roundtable/resume/{conversation_id}",
    "/api/agent/chat/resume/{conversation_id}",
    "/api/agent/tts",
    "/api/agent/knowledge/search",
    "/api/agent/knowledge/libraries/{library_id}/test",
    "/api/agent/rag/upload",
    "/api/agent/rag/search",
    "/api/agent/a2a/invoke",
    "/api/agent/a2a/peers/{peer_id}/test",
    "/api/a2a/invoke",
    "/api/public/bots/{bot_id}/webhook",
}

PUBLIC_PATHS = {
    "/api/health",
    "/api/public/site",
    "/api/auth/login",
    "/api/auth/login/select",
    "/api/auth/register",
    "/api/auth/refresh",
    "/api/auth/logout",
}

# 设计上允许不存在资源返回 200 的接口：SSE 续传返回错误事件流、集合删除幂等。
EXPECTED_MISSING_PATH_2XX = {
    "/api/agent/chat/resume/{conversation_id}",
    "/api/agent/roundtable/resume/{conversation_id}",
    "/api/agent/rag/libraries/{collection}",
}

PATH_DEFAULTS = {
    "user_id": "missing-user",
    "menu_id": "missing-menu",
    "bot_id": "missing-bot",
    "conversation_id": "missing-conversation",
    "library_id": "missing-library",
    "document_id": "missing-document",
    "skill_id": "missing-skill",
    "subagent_id": "missing-subagent",
    "mcp_id": "missing-mcp",
    "peer_id": "missing-peer",
    "job_id": "missing-job",
    "request_id": "missing-request",
    "session_id": "missing-session",
    "department_id": "missing-department",
    "tenant_id": "missing-tenant",
    "identity_id": "missing-identity",
    "collection": "demo",
    "key": "ai.model",
    "category": "email",
    "role": "user",
    "name": "test.md",
}

SPECIAL_STRING = {
    "password": "Test123456!",
    "new_password": "Test123456!",
    "old_password": "Test123456!",
    "email": "deep@example.com",
    "phone": "13800000000",
    "base_url": "https://example.com/v1",
    "url": "https://example.com",
    "endpoint": "https://example.com",
}


def _resolve(schema: dict, root: dict, seen: set[str] | None = None) -> dict:
    if not isinstance(schema, dict):
        return {}
    if "$ref" in schema:
        name = schema["$ref"].rsplit("/", 1)[-1]
        seen = seen or set()
        if name in seen:
            return {}
        seen.add(name)
        return _resolve(root.get("components", {}).get("schemas", {}).get(name, {}), root, seen)
    for key in ("allOf", "oneOf", "anyOf"):
        if schema.get(key):
            return _resolve(schema[key][0], root, seen)
    return schema


def _example(schema: dict, root: dict, name: str = "") -> Any:
    schema = _resolve(schema, root)
    if "enum" in schema and schema["enum"]:
        return schema["enum"][0]
    if "default" in schema:
        return schema["default"]
    if "example" in schema:
        return schema["example"]
    typ = schema.get("type")
    if typ == "object" or "properties" in schema:
        result = {}
        required = set(schema.get("required") or [])
        for prop, sub in (schema.get("properties") or {}).items():
            if prop in required:
                result[prop] = _example(sub, root, prop)
        return result
    if typ == "array":
        return []
    if typ == "integer":
        return 1
    if typ == "number":
        return 1
    if typ == "boolean":
        return False
    if typ == "string":
        return SPECIAL_STRING.get(name, "x")
    return None


def _wrong_value(schema: dict, root: dict) -> tuple[Any, bool]:
    schema = _resolve(schema, root)
    typ = schema.get("type")
    if typ == "string":
        return 12345, True
    if typ == "integer":
        return "not-an-int", True
    if typ == "number":
        return "not-a-number", True
    if typ == "boolean":
        return "not-a-bool", True
    if typ == "array":
        return "not-a-list", True
    if typ == "object" or "properties" in schema:
        return "not-an-object", True
    if "enum" in schema:
        return "__invalid_enum__", True
    return None, False


def _build_path(path: str, op: dict, defaults: dict[str, str]) -> tuple[str, list[str]]:
    url = path
    names = []
    for param in op.get("parameters", []):
        if param.get("in") == "path":
            name = param["name"]
            names.append(name)
            url = url.replace("{" + name + "}", str(defaults.get(name, "missing-id")))
    return url, names


def _query_for(op: dict, root: dict) -> dict:
    query = {}
    for param in op.get("parameters", []):
        if param.get("in") == "query" and param.get("required"):
            query[param["name"]] = _example(param.get("schema", {}), root, param["name"])
    return query


def _body_schema(op: dict) -> dict | None:
    content = (op.get("requestBody") or {}).get("content") or {}
    if "application/json" in content:
        return content["application/json"].get("schema", {})
    return None


def _shape(value: Any) -> dict:
    if isinstance(value, dict):
        return {"type": "object", "keys": sorted(value.keys())}
    if isinstance(value, list):
        return {"type": "array", "length": len(value)}
    if value is None:
        return {"type": "null"}
    return {"type": type(value).__name__}


def _request(client: TestClient, method: str, url: str, *, headers=None, json_body=None,
             content=None, params=None) -> tuple[int, Any, str]:
    kwargs: dict[str, Any] = {}
    if headers is not None:
        kwargs["headers"] = headers
    if params:
        kwargs["params"] = params
    if content is not None:
        kwargs["content"] = content
        kwargs.setdefault("headers", {})
        kwargs["headers"] = {**kwargs["headers"], "Content-Type": "application/json"}
    elif json_body is not None:
        kwargs["json"] = json_body
    try:
        response = client.request(method, url, **kwargs)
        try:
            payload = response.json()
        except ValueError:
            payload = None
        msg = payload.get("msg") if isinstance(payload, dict) else ""
        return response.status_code, payload, str(msg or "")[:300]
    except Exception as exc:  # noqa: BLE001
        return 0, None, f"{type(exc).__name__}: {exc}"


def _is_public(path: str) -> bool:
    return path in PUBLIC_PATHS or path.startswith("/api/public/")


def _fixtures(client: TestClient, admin: dict) -> dict[str, str]:
    fixtures: dict[str, str] = {}

    def remember(key: str, response, field: str = "id") -> None:
        if response.status_code == 200:
            try:
                data = response.json().get("data")
                if isinstance(data, dict) and data.get(field):
                    fixtures[key] = str(data[field])
            except ValueError:
                pass

    def call(method: str, path: str, **kwargs):
        return client.request(method, path, headers=admin, **kwargs)

    remember("user_id", call("POST", "/api/admin/users", json={
        "username": "deep_user",
        "password": "Test123456!",
        "nickname": "deep_user",
    }))
    remember("conversation_id", call("POST", "/api/agent/conversations", json={"title": "deep"}))
    remember("subagent_id", call("POST", "/api/agent/subagents", json={
        "name": "deep_agent",
        "description": "deep",
        "system_prompt": "你是深度测试助手",
        "tools": [],
        "mode": "auto",
        "tags": ["deep"],
    }))
    remember("job_id", call("POST", "/api/agent/scheduled-jobs", json={
        "name": "deep_job",
        "instruction": "深度测试",
        "interval_seconds": 3600,
    }))
    remember("mcp_id", call("POST", "/api/agent/mcps", json={
        "name": "deep_mcp",
        "mcp_type": "http",
        "url": "https://example.com/mcp",
    }))
    remember("peer_id", call("POST", "/api/agent/a2a/peers", json={
        "name": "deep_peer",
        "direction": "inbound",
    }))
    remember("library_id", call("POST", "/api/agent/knowledge/libraries", json={
        "name": "deep_lib",
    }))
    remember("bot_id", call("POST", "/api/bots", json={"name": "deep_bot"}))
    remember("preset_id", call("POST", "/api/agent/model-preset", json={
        "name": "deep_preset",
        "base_url": "https://api.example.com/v1",
        "model": "deep-model",
    }))
    remember("roundtable_id", call("POST", "/api/agent/roundtable", json={
        "name": "deep_roundtable",
        "members": [
            {"name": "A", "system_prompt": "你是 A"},
            {"name": "B", "system_prompt": "你是 B"},
        ],
    }))
    try:
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as archive:
            archive.writestr("SKILL.md", "# Deep\n\ndescription: deep skill\n")
        response = client.post(
            "/api/agent/skills/upload",
            headers=admin,
            files={"file": ("deep.zip", buf.getvalue(), "application/zip")},
            data={"name": "deep_skill"},
        )
        remember("skill_id", response)
    except Exception:  # noqa: BLE001
        pass
    return fixtures


def _new_user(client: TestClient, admin: dict, role: str = "user"):
    username = f"deep_{uuid.uuid4().hex[:8]}"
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
    if response.status_code != 200:
        raise RuntimeError(f"创建测试用户失败：{response.status_code} {response.text[:200]}")
    user_id = response.json()["data"]["id"]
    token = client.post(
        "/api/auth/login", json={"account": username, "password": "Test123456!"}
    ).json()["data"]["access_token"]
    return user_id, username, {"Authorization": f"Bearer {token}"}


def _scenario(results: list[dict], name: str, expected: str, fn) -> None:
    try:
        actual, ok = fn()
    except Exception as exc:  # noqa: BLE001
        actual, ok = f"{type(exc).__name__}: {exc}", False
    results.append(
        {"name": name, "expected": expected, "actual": actual, "passed": bool(ok)}
    )


def _run_scenarios(client: TestClient, admin: dict) -> list[dict]:
    """跨接口 / 权限联动测试：权限不足、工具未开、租户隔离、策略限制等。"""
    results: list[dict] = []

    def scenario_page_permissions():
        from app.core.permissions import DEFAULT_ROLE_PERMISSIONS

        # 前面的接口遍历可能以空清单更新了角色权限，这里恢复普通用户默认角色权限再测收窄。
        client.put(
            "/api/admin/permissions/user",
            headers=admin,
            json={"permissions": DEFAULT_ROLE_PERMISSIONS["user"]},
        )
        user_id, _, user_h = _new_user(client, admin)
        conv = client.post(
            "/api/agent/conversations", headers=user_h, json={"title": "perm-test"}
        ).json()["data"]["id"]
        shrink = client.post(
            "/api/permissions/mine/shrink",
            headers=user_h,
            json={"permissions": ["ai.use"]},
        )
        chat = client.post(
            "/api/agent/chat/stream",
            headers=user_h,
            json={"conversation_id": conv, "content": "hi"},
        )
        test_model = client.post("/api/agent/models/test", headers=user_h, json={})
        rt = client.post(
            "/api/agent/roundtable/stream",
            headers=user_h,
            json={"conversation_id": conv, "content": "hi"},
        )
        ok = (
            shrink.status_code == 200
            and chat.status_code == 403
            and test_model.status_code == 403
            and rt.status_code == 403
        )
        return (
            f"shrink={shrink.status_code}, chat={chat.status_code}, "
            f"models/test={test_model.status_code}, roundtable/stream={rt.status_code}",
            ok,
        )

    _scenario(
        results,
        "收窄 ai.use 后，对话/模型测试/圆桌流接口应 403",
        "shrink 200；其余 403",
        scenario_page_permissions,
    )

    def scenario_role_isolation():
        _, _, user_h = _new_user(client, admin)
        checks = {
            "/api/admin/users": client.get("/api/admin/users", headers=user_h).status_code,
            "/api/admin/configs": client.get("/api/admin/configs", headers=user_h).status_code,
            "/api/admin/agent/providers": client.get(
                "/api/admin/agent/providers", headers=user_h
            ).status_code,
            "/api/tenant/configs": client.get("/api/tenant/configs", headers=user_h).status_code,
        }
        ok = all(code == 403 for code in checks.values())
        return json.dumps(checks, ensure_ascii=False), ok

    _scenario(
        results,
        "普通用户访问超管/公司管理接口应 403",
        "全部 403",
        scenario_role_isolation,
    )

    def scenario_tool_permission_disabled():
        user_id, _, user_h = _new_user(client, admin)
        update = client.put(
            f"/api/admin/users/{user_id}/tools",
            headers=admin,
            json={"mode": "custom", "items": []},
        )
        view = client.get("/api/tools/mine", headers=user_h).json()["data"]
        ok = (
            update.status_code == 200
            and view["mode"] == "custom"
            and view["enabled_count"] == 0
        )
        return (
            f"update={update.status_code}, mode={view['mode']}, "
            f"enabled={view['enabled_count']}/{view['total_count']}",
            ok,
        )

    _scenario(
        results,
        "管理员将用户工具清单设为空后，该用户所有 AI 工具不可用",
        "mode=custom 且 enabled_count=0",
        scenario_tool_permission_disabled,
    )

    def scenario_a2a_allow_tools():
        from app.services.agent.conversation import chat as chat_module

        peer_name = f"deep_tools_{uuid.uuid4().hex[:6]}"
        created = client.post(
            "/api/agent/a2a/peers",
            headers=admin,
            json={
                "name": peer_name,
                "direction": "both",
                "endpoint": "https://example.com",
                "allow_tools": False,
                "max_calls_per_day": 0,
            },
        )
        if created.status_code != 200:
            return f"create peer={created.status_code}", False
        peer_id = created.json()["data"]["id"]
        key = client.get(
            f"/api/agent/a2a/peers/{peer_id}/key", headers=admin
        ).json()["data"]["api_key"]
        captured: dict[str, Any] = {}
        original = chat_module.async_run_turn

        async def fake_run_turn(params):
            captured.update(params)
            return {"code": 200, "content": "ok", "submitted": False}

        chat_module.async_run_turn = fake_run_turn
        try:
            def invoke():
                return client.post(
                    "/api/a2a/invoke",
                    headers={"X-Api-Key": key},
                    json={"agent_name": peer_name, "message": "hi", "session_hint": "s"},
                )

            first = invoke()
            off_ok = (
                first.status_code == 200
                and captured.get("tools_enabled") is False
                and captured.get("toolkit_tool_filter") is None
            )
            upd = client.post(
                "/api/agent/a2a/peers",
                headers=admin,
                json={
                    "id": peer_id,
                    "name": peer_name,
                    "direction": "both",
                    "endpoint": "https://example.com",
                    "allow_tools": True,
                    "allowed_tools": ["db:async_db_tools"],
                    "max_calls_per_day": 0,
                },
            )
            second = invoke()
            filtered_ok = (
                upd.status_code == 200
                and second.status_code == 200
                and captured.get("tools_enabled") is True
                and captured.get("toolkit_tool_filter") == ["db:async_db_tools"]
            )
            upd2 = client.post(
                "/api/agent/a2a/peers",
                headers=admin,
                json={
                    "id": peer_id,
                    "name": peer_name,
                    "direction": "both",
                    "endpoint": "https://example.com",
                    "allow_tools": True,
                    "allowed_tools": [],
                    "max_calls_per_day": 0,
                },
            )
            third = invoke()
            all_ok = (
                upd2.status_code == 200
                and third.status_code == 200
                and captured.get("tools_enabled") is True
                and captured.get("toolkit_tool_filter") is None
            )
            ok = off_ok and filtered_ok and all_ok
            return (
                f"allow_tools=false: tools_enabled=False/filter=None; "
                f"allow_tools=true+白名单: filter={['db:async_db_tools']}; "
                f"allow_tools=true+空清单: filter=None; ok={ok}",
                ok,
            )
        finally:
            chat_module.async_run_turn = original
            client.delete(f"/api/agent/a2a/peers/{peer_id}", headers=admin)

    _scenario(
        results,
        "A2A 未开启工具时对方不能调用工具；开启后按 allowed_tools 收窄",
        "关闭时 tools_enabled=False；开启后只传收窄清单/空清单",
        scenario_a2a_allow_tools,
    )

    def scenario_stdio_switch():
        name = f"deep_stdio_{uuid.uuid4().hex[:6]}"
        os.environ["AGENT_SCOPE_ALLOW_UNSAFE_TOOLS"] = "false"
        off = client.post(
            "/api/agent/mcps",
            headers=admin,
            json={"name": name, "mcp_type": "stdio", "command": "npx"},
        )
        os.environ["AGENT_SCOPE_ALLOW_UNSAFE_TOOLS"] = "true"
        on = client.post(
            "/api/agent/mcps",
            headers=admin,
            json={"name": name, "mcp_type": "stdio", "command": "npx"},
        )
        mid = on.json().get("data", {}).get("id") if on.status_code == 200 else None
        if mid:
            client.delete(f"/api/agent/mcps/{mid}", headers=admin)
        ok = off.status_code == 400 and on.status_code == 200
        return f"unsafe=false -> {off.status_code}; unsafe=true -> {on.status_code}", ok

    _scenario(
        results,
        "stdio MCP 受运行开关限制：关闭拒绝、开启允许",
        "关闭 400；开启 200",
        scenario_stdio_switch,
    )

    def scenario_outbound_policy_blocks_mcp():
        try:
            client.put(
                "/api/admin/configs/security.outbound_url_mode",
                headers=admin,
                json={"value": "blacklist"},
            )
            client.put(
                "/api/admin/configs/security.outbound_url_blacklist",
                headers=admin,
                json={"value": "127.0.0.1:8000/mcp"},
            )
            os.environ["AGENT_SCOPE_ALLOW_INTERNAL_URLS"] = "true"
            name = f"deep_blocked_{uuid.uuid4().hex[:6]}"
            blocked = client.post(
                "/api/agent/mcps",
                headers=admin,
                json={
                    "name": name,
                    "mcp_type": "http",
                    "url": "http://127.0.0.1:8000/mcp",
                },
            )
            allowed = client.post(
                "/api/agent/mcps",
                headers=admin,
                json={
                    "name": name,
                    "mcp_type": "http",
                    "url": "http://127.0.0.1:8000/other",
                },
            )
            mid = allowed.json().get("data", {}).get("id") if allowed.status_code == 200 else None
            if mid:
                client.delete(f"/api/agent/mcps/{mid}", headers=admin)
            ok = blocked.status_code == 400 and allowed.status_code == 200
            return (
                f"命中黑名单={blocked.status_code} {blocked.json().get('msg')}; "
                f"未命中={allowed.status_code}",
                ok,
            )
        finally:
            os.environ["AGENT_SCOPE_ALLOW_INTERNAL_URLS"] = "false"
            client.put(
                "/api/admin/configs/security.outbound_url_mode",
                headers=admin,
                json={"value": "off"},
            )
            client.put(
                "/api/admin/configs/security.outbound_url_whitelist",
                headers=admin,
                json={"value": ""},
            )
            client.put(
                "/api/admin/configs/security.outbound_url_blacklist",
                headers=admin,
                json={"value": ""},
            )

    _scenario(
        results,
        "出站 URL 黑名单生效后，命中 URL 的 MCP 保存被拦截",
        "命中 400；未命中 200",
        scenario_outbound_policy_blocks_mcp,
    )

    def scenario_company_isolation():
        name = f"deep-tenant-{uuid.uuid4().hex[:6]}"
        tenant = client.post(
            "/api/admin/tenants", headers=admin, json={"name": name}
        )
        if tenant.status_code != 200:
            return f"create tenant={tenant.status_code}", False
        tid = tenant.json()["data"]["id"]
        username = f"deep_admin_{uuid.uuid4().hex[:6]}"
        member = client.post(
            f"/api/admin/tenants/{tid}/members",
            headers=admin,
            json={
                "username": username,
                "password": "Test123456!",
                "nickname": username,
                "role": "admin",
            },
        )
        try:
            if member.status_code != 200:
                return f"create member={member.status_code}", False
            admin_h = {
                "Authorization": "Bearer "
                + client.post(
                    "/api/auth/login",
                    json={"account": username, "password": "Test123456!"},
                ).json()["data"]["access_token"]
            }
            cross = client.get(
                "/api/tenant/configs",
                headers=admin_h,
                params={"tenant_id": "00000000-0000-0000-0000-000000000001"},
            )
            own = client.get("/api/tenant/configs", headers=admin_h)
            bad = client.put(
                "/api/tenant/configs/security.outbound_url_mode",
                headers=admin_h,
                json={"value": "bad-mode"},
            )
            ok = (
                cross.status_code == 403
                and own.status_code == 200
                and bad.status_code == 400
            )
            return (
                f"跨公司={cross.status_code}, 本公司={own.status_code}, "
                f"非法模式={bad.status_code}",
                ok,
            )
        finally:
            client.request(
                "DELETE",
                f"/api/admin/tenants/{tid}",
                headers=admin,
                json={"confirm_name": name},
            )

    _scenario(
        results,
        "公司管理员只能配置本公司，不能访问其他公司；非法配置拒绝",
        "跨公司 403；本公司 200；非法模式 400",
        scenario_company_isolation,
    )

    return results


def main() -> int:
    schema = app.openapi()
    root = schema
    report: list[dict[str, Any]] = []
    with TestClient(app) as client:
        login = client.post(
            "/api/auth/login",
            json={
                "account": settings.seed_admin_username,
                "password": settings.seed_admin_password,
            },
        )
        if login.status_code != 200:
            raise SystemExit(f"登录失败: {login.status_code} {login.text[:200]}")
        admin_token = login.json()["data"]["access_token"]
        admin = {"Authorization": f"Bearer {admin_token}"}
        invalid_auth = {"Authorization": "Bearer invalid-token"}
        fixtures = _fixtures(client, admin)
        path_defaults = {**PATH_DEFAULTS, **fixtures}

        for path, item in schema.get("paths", {}).items():
            for method, op in item.items():
                if method not in ("get", "post", "put", "patch", "delete"):
                    continue
                url, path_names = _build_path(path, op, path_defaults)
                missing_url, _ = _build_path(
                    path, op, {name: "00000000-0000-0000-0000-000000000000" for name in path_names}
                )
                query = _query_for(op, root)
                body_schema = _body_schema(op)
                resolved_body = _resolve(body_schema or {}, root)
                body = _example(body_schema, root) if body_schema is not None else None
                method_upper = method.upper()
                record: dict[str, Any] = {
                    "method": method_upper,
                    "path": path,
                    "url": url,
                    "checks": {},
                    "anomalies": [],
                    "skipped_valid": path in SKIP_VALID,
                }

                def check(name: str, status: int, payload: Any, msg: str, *, kind: str = "ok"):
                    record["checks"][name] = {
                        "status_code": status,
                        "code": payload.get("code") if isinstance(payload, dict) else None,
                        "msg": msg,
                    }
                    if status == 0 or status >= 500:
                        record["anomalies"].append(f"{name}: HTTP {status} {msg}")
                    return status, payload

                # 1) 正常请求（授权 + 示例数据）
                if record["skipped_valid"]:
                    record["checks"]["valid"] = {"skipped": True, "reason": "external/side-effect"}
                else:
                    status, payload, msg = _request(
                        client, method_upper, url, headers=admin, json_body=body, params=query
                    )
                    check("valid", status, payload, msg, kind="valid")

                # 2) 未登录 / 无效 Token
                status, payload, msg = _request(
                    client, method_upper, url, json_body=body, params=query
                )
                check("no_auth", status, payload, msg)
                if not _is_public(path) and 200 <= status < 300:
                    record["anomalies"].append(f"no_auth: 未登录却返回 {status}")

                status, payload, msg = _request(
                    client, method_upper, url, headers=invalid_auth, json_body=body, params=query
                )
                check("invalid_token", status, payload, msg)
                if not _is_public(path) and 200 <= status < 300:
                    record["anomalies"].append(f"invalid_token: 无效 Token 却返回 {status}")

                # 3) 请求体负向：缺必填字段 / 字段类型错误 / 非法 JSON
                if body_schema is not None:
                    required = list(resolved_body.get("required") or [])
                    if required:
                        status, payload, msg = _request(
                            client, method_upper, url, headers=admin, json_body={}, params=query
                        )
                        check("missing_required", status, payload, msg)
                        if 200 <= status < 300:
                            record["anomalies"].append(
                                f"missing_required: 缺必填 {required} 却返回 {status}"
                            )

                        props = resolved_body.get("properties") or {}
                        tested = 0
                        for field in required:
                            wrong, strict = _wrong_value(props.get(field) or {}, root)
                            if not strict:
                                continue
                            mutated = dict(body) if isinstance(body, dict) else {}
                            mutated[field] = wrong
                            st, pl, ms = _request(
                                client, method_upper, url, headers=admin,
                                json_body=mutated, params=query,
                            )
                            check(f"wrong_type:{field}", st, pl, ms)
                            if 200 <= st < 300:
                                record["anomalies"].append(
                                    f"wrong_type:{field}: 类型错误({wrong!r})却返回 {st}"
                                )
                            tested += 1
                            if tested >= 12:
                                break

                    status, payload, msg = _request(
                        client, method_upper, url, headers=admin, content=b"{", params=query
                    )
                    check("invalid_json", status, payload, msg)
                    if 200 <= status < 300:
                        record["anomalies"].append("invalid_json: 非法 JSON 却返回 200")

                # 4) 路径参数不存在
                if path_names:
                    status, payload, msg = _request(
                        client, method_upper, missing_url, headers=admin,
                        json_body=body, params=query,
                    )
                    check("missing_path", status, payload, msg)
                    if 200 <= status < 300 and path not in EXPECTED_MISSING_PATH_2XX:
                        record["anomalies"].append(
                            f"missing_path: 路径资源不存在却返回 {status}"
                        )

                report.append(record)

        scenarios = _run_scenarios(client, admin)

    # 运行完整 pytest 回归（包含针对本次功能的重点用例）
    try:
        proc = subprocess.run(
            [sys.executable, "-m", "pytest", "-q", "tests"],
            cwd=str(BACKEND),
            capture_output=True,
            text=True,
            timeout=300,
        )
        pytest_output = (proc.stdout + proc.stderr).strip().splitlines()
        pytest_summary = pytest_output[-1] if pytest_output else f"exit={proc.returncode}"
        pytest_ok = proc.returncode == 0
    except Exception as exc:  # noqa: BLE001
        pytest_ok = False
        pytest_summary = f"pytest 执行失败：{exc}"

    all_anomalies = [
        {"method": r["method"], "path": r["path"], "anomaly": a}
        for r in report
        for a in r["anomalies"]
    ]
    failed_scenarios = [s for s in scenarios if not s["passed"]]
    status_counts: dict[str, int] = {}
    for r in report:
        for name, detail in r["checks"].items():
            key = name.split(":", 1)[0]
            entry = status_counts.setdefault(key, {"total": 0, "5xx": 0, "ok": 0})
            if detail.get("skipped"):
                continue
            entry["total"] += 1
            status = int(detail.get("status_code") or 0)
            if status == 0 or status >= 500:
                entry["5xx"] += 1
            else:
                entry["ok"] += 1

    summary = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "total_routes": len(report),
        "skipped_valid": sum(1 for r in report if r["skipped_valid"]),
        "anomaly_count": len(all_anomalies),
        "scenario_count": len(scenarios),
        "scenario_failed": len(failed_scenarios),
        "pytest_ok": pytest_ok,
        "pytest_summary": pytest_summary,
        "check_stats": status_counts,
    }
    REPORT_JSON.write_text(
        json.dumps(
            {"summary": summary, "routes": report, "scenarios": scenarios},
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )

    lines = [
        "# 全接口深度测试报告",
        "",
        f"- 生成时间：{summary['generated_at']}",
        "- 测试方式：OpenAPI 全路由遍历 + 隔离 SQLite TestClient + 完整 pytest 回归",
        f"- 路由总数：**{summary['total_routes']}**",
        f"- 跳过正常调用的外部/副作用接口：**{summary['skipped_valid']}**（负向场景仍测试）",
        f"- 异常项总数：**{summary['anomaly_count']}**",
        f"- 跨接口联动场景：**{summary['scenario_count']} 项，失败 {summary['scenario_failed']} 项**",
        f"- pytest 回归：**{summary['pytest_summary']}**",
        "",
        "## 一、测试维度",
        "",
        "| 维度 | 说明 |",
        "|---|---|",
        "| valid | 管理员鉴权 + 示例参数/夹具资源的正常请求 |",
        "| no_auth | 不携带 Authorization 调用 |",
        "| invalid_token | 携带无效 Bearer Token 调用 |",
        "| missing_required | 请求体缺失必填字段（空对象） |",
        "| wrong_type:<field> | 必填字段逐个替换为错误类型 |",
        "| invalid_json | Content-Type=application/json 但正文为非法 JSON `{` |",
        "| missing_path | 路径参数替换为不存在的资源 ID |",
        "",
        "重点关注：任何 5xx/异常、缺必填或错误类型仍返回 2xx、未登录/无效 Token 仍返回 2xx、不存在资源仍返回 2xx。",
        "",
        "## 二、检查统计",
        "",
        "| 检查项 | 总次数 | 正常响应(非5xx) | 5xx/异常 |",
        "|---|---:|---:|---:|",
    ]
    for name, stat in sorted(status_counts.items()):
        lines.append(f"| {name} | {stat['total']} | {stat['ok']} | {stat['5xx']} |")

    lines += ["", "## 三、异常项", ""]
    if all_anomalies:
        lines += ["| 方法 | 路径 | 异常 |", "|---|---|---|"]
        for item in all_anomalies:
            lines.append(f"| {item['method']} | `{item['path']}` | {item['anomaly']} |")
    else:
        lines.append("无硬异常（无 5xx/未捕获异常；参数错误与未授权均被正确拒绝）。")

    lines += [
        "",
        "## 四、逐接口结果",
        "",
        "| 方法 | 路径 | valid | no_auth | invalid_token | missing_required | wrong_type | invalid_json | missing_path |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    def cell(checks: dict, prefix: str) -> str:
        items = [(k, v) for k, v in checks.items() if k == prefix or k.startswith(prefix + ":")]
        if not items:
            return "—"
        if items[0][1].get("skipped"):
            return "skip"
        statuses = []
        for _, v in items:
            statuses.append(str(v.get("status_code")))
        return ",".join(statuses)

    for r in report:
        c = r["checks"]
        lines.append(
            "| {method} | `{path}` | {valid} | {no_auth} | {invalid_token} | {missing_required} | {wrong_type} | {invalid_json} | {missing_path} |".format(
                method=r["method"],
                path=r["path"],
                valid=cell(c, "valid"),
                no_auth=cell(c, "no_auth"),
                invalid_token=cell(c, "invalid_token"),
                missing_required=cell(c, "missing_required"),
                wrong_type=cell(c, "wrong_type"),
                invalid_json=cell(c, "invalid_json"),
                missing_path=cell(c, "missing_path"),
            )
        )

    lines += [
        "",
        "## 五、跨接口 / 权限联动测试",
        "",
        "| 场景 | 预期 | 实际 | 结果 |",
        "|---|---|---|---|",
    ]
    for item in scenarios:
        lines.append(
            f"| {item['name']} | {item['expected']} | {item['actual']} | "
            f"{'通过' if item['passed'] else '失败'} |"
        )

    lines += [
        "",
        "## 六、重点功能回归（pytest）",
        "",
        f"- 结果：**{summary['pytest_summary']}**",
        "- 覆盖：认证/刷新令牌、权限收缩、工具权限、出站 URL 白黑名单（全局+公司隔离）、MCP headers/stdio、A2A 密钥/限额/工具收窄、会话/知识库/Skills/记忆/机器人/租户等正反用例。",
        "",
        "## 七、说明",
        "",
        "- 报告 JSON 明细：`backend/doc/api_deep_test_report.json`",
        "- 已跳过“正常请求”的外部/副作用接口仍覆盖未登录、无效 Token、参数缺失、类型错误、非法 JSON、路径不存在等负向测试。",
        "- 测试使用隔离 SQLite 临时库与临时目录，不修改业务数据库。",
        "",
    ]
    REPORT_MD.write_text("\n".join(lines), encoding="utf-8")

    print(f"路由总数: {len(report)}  跳过正常调用: {summary['skipped_valid']}")
    print(f"异常项: {len(all_anomalies)}")
    for item in all_anomalies[:50]:
        print(" -", item["method"], item["path"], item["anomaly"])
    print(f"联动场景: {len(scenarios)}  失败: {len(failed_scenarios)}")
    for item in failed_scenarios:
        print(" -", item["name"], item["actual"])
    print(f"pytest: {pytest_summary} ok={pytest_ok}")
    print(f"报告: {REPORT_MD}")
    return 1 if all_anomalies or failed_scenarios or not pytest_ok else 0


if __name__ == "__main__":
    raise SystemExit(main())
