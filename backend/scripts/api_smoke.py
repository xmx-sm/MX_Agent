"""接口冒烟测试：遍历 OpenAPI 全部接口并输出响应形状报告。

运行：
    cd backend
    ../.venv/bin/python scripts/api_smoke.py

脚本使用隔离的 SQLite 数据库，不连接真实 PostgreSQL / Redis，也不会调用真实外部服务
（少数外部接口使用可预期失败的参数，用于确认路由与参数校验正常）。
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
_TMP = tempfile.TemporaryDirectory(prefix="agent_scope_smoke_")
os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{Path(_TMP.name) / 'smoke.db'}"
os.environ["DB_APP_URL"] = ""
os.environ["RATE_LIMIT_ENABLED"] = "false"
os.environ["SEED_DEMO_USERS"] = "false"

from fastapi.testclient import TestClient  # noqa: E402

from app.core.config import settings  # noqa: E402
from app.main import app  # noqa: E402

SKIP_PATHS = {
    "/api/agent/chat/stream",
    "/api/agent/roundtable/stream",
    "/api/agent/tts",
    "/api/admin/email/test",
    "/api/admin/agent/models",
    "/api/agent/models",
    "/api/agent/models/test",
    "/api/agent/knowledge/search",
    "/api/agent/knowledge/libraries/{library_id}/test",
    "/api/agent/rag/upload",
    "/api/agent/rag/search",
    "/api/agent/a2a/invoke",
    "/api/agent/a2a/peers/{peer_id}/test",
    "/api/a2a/invoke",
    "/api/public/bots/{bot_id}/webhook",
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
    "target_user_id": "missing-user",
    "session_id": "missing-session",
    "collection": "demo",
    "key": "ai.model",
    "category": "email",
    "role": "user",
    "name": "test.md",
}

BODY_DEFAULTS = {
    "string": "x",
    "integer": 1,
    "number": 1,
    "boolean": False,
    "array": [],
    "object": {},
}

SPECIAL_STRING = {
    "password": "Test123456!",
    "new_password": "Test123456!",
    "old_password": "Test123456!",
    "email": "smoke@example.com",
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


def _example(schema: dict, root: dict, name: str = "") -> object:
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


def _json_shape(value) -> dict:
    if isinstance(value, dict):
        return {"type": "object", "keys": sorted(value.keys())}
    if isinstance(value, list):
        return {"type": "array", "length": len(value),
                "item_keys": sorted(value[0].keys()) if value and isinstance(value[0], dict) else []}
    if value is None:
        return {"type": "null"}
    return {"type": type(value).__name__}


def main() -> None:
    schema = app.openapi()
    root = schema
    report = []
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
        token = login.json()["data"]["access_token"]
        headers = {"Authorization": f"Bearer {token}"}

        def call(method: str, path: str, **kwargs):
            return client.request(method, path, headers=headers, **kwargs)

        fixtures: dict[str, str] = {}

        def remember(key: str, response, field: str = "id") -> None:
            if response.status_code == 200:
                try:
                    data = response.json().get("data")
                    if isinstance(data, dict) and data.get(field):
                        fixtures[key] = str(data[field])
                except ValueError:
                    pass

        remember(
            "user_id",
            call("POST", "/api/admin/users", json={
                "username": "smoke_user",
                "password": "Test123456!",
                "nickname": "smoke_user",
            }),
        )
        remember("conversation_id", call("POST", "/api/agent/conversations", json={"title": "smoke"}))
        remember("subagent_id", call("POST", "/api/agent/subagents", json={
            "name": "smoke_agent",
            "description": "smoke",
            "system_prompt": "你是冒烟测试助手",
            "tools": [],
            "mode": "auto",
            "tags": ["smoke"],
        }))
        remember("job_id", call("POST", "/api/agent/scheduled-jobs", json={
            "name": "smoke_job",
            "instruction": "冒烟测试",
            "interval_seconds": 3600,
        }))
        remember("mcp_id", call("POST", "/api/agent/mcps", json={
            "name": "smoke_mcp",
            "mcp_type": "http",
            "url": "https://example.com/mcp",
        }))
        remember("peer_id", call("POST", "/api/agent/a2a/peers", json={
            "name": "smoke_peer",
            "direction": "inbound",
        }))
        remember("library_id", call("POST", "/api/agent/knowledge/libraries", json={
            "name": "smoke_lib",
        }))
        remember("bot_id", call("POST", "/api/bots", json={"name": "smoke_bot"}))
        remember("preset_id", call("POST", "/api/agent/model-preset", json={
            "name": "smoke_preset",
            "model": "smoke-model",
        }))
        remember("roundtable_id", call("POST", "/api/agent/roundtable", json={
            "name": "smoke_roundtable",
        }))
        try:
            import io
            import zipfile

            buffer = io.BytesIO()
            with zipfile.ZipFile(buffer, "w") as archive:
                archive.writestr("SKILL.md", "# Smoke\n\ndescription: smoke skill\n")
            remember(
                "skill_id",
                client.post(
                    "/api/agent/skills/upload",
                    headers=headers,
                    files={"file": ("smoke.zip", buffer.getvalue(), "application/zip")},
                    data={"name": "smoke_skill"},
                ),
            )
        except Exception:  # noqa: BLE001
            pass

        path_defaults = dict(PATH_DEFAULTS)
        path_defaults.update(fixtures)

        for path, item in schema.get("paths", {}).items():
            for method, op in item.items():
                if method not in ("get", "post", "put", "patch", "delete"):
                    continue
                if path in SKIP_PATHS:
                    report.append({"method": method.upper(), "path": path,
                                   "status": "skipped", "reason": "external/side-effect"})
                    continue
                url = path
                for param in op.get("parameters", []):
                    if param.get("in") == "path":
                        url = url.replace(
                            "{" + param["name"] + "}",
                            str(path_defaults.get(param["name"], "x")),
                        )
                query = {}
                for param in op.get("parameters", []):
                    if param.get("in") == "query" and param.get("required"):
                        query[param["name"]] = _example(
                            param.get("schema", {}), root, param["name"]
                        )
                body = None
                content = (op.get("requestBody") or {}).get("content") or {}
                if "application/json" in content:
                    body_schema = content["application/json"].get("schema", {})
                    body = _example(body_schema, root)
                elif content:
                    report.append({"method": method.upper(), "path": path,
                                   "status": "skipped", "reason": "multipart/binary body"})
                    continue
                try:
                    response = client.request(
                        method.upper(), url, json=body, params=query, headers=headers
                    )
                    try:
                        payload = response.json()
                    except ValueError:
                        payload = None
                    report.append({
                        "method": method.upper(),
                        "path": path,
                        "url": url,
                        "status_code": response.status_code,
                        "code": payload.get("code") if isinstance(payload, dict) else None,
                        "msg": payload.get("msg") if isinstance(payload, dict) else None,
                        "data": _json_shape(payload.get("data")) if isinstance(payload, dict) else None,
                    })
                except Exception as exc:  # noqa: BLE001
                    report.append({"method": method.upper(), "path": path, "url": url,
                                   "status": "exception", "error": f"{type(exc).__name__}: {exc}"})

    out = Path(__file__).resolve().parents[1] / "doc" / "api_smoke_report.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    bad = [r for r in report if r.get("status_code", 0) >= 500 or r.get("status") == "exception"]
    print(f"接口数: {len(report)}  跳过: {sum(1 for r in report if r.get('status') == 'skipped')}")
    print(f"5xx/异常: {len(bad)}")
    for item in bad:
        print(item)
    print(f"报告: {out}")
    if bad:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
