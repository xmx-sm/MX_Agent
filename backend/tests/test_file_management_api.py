"""个人文件管理接口回归。"""

from __future__ import annotations

import uuid

from fastapi.testclient import TestClient

from app.core.config import settings
from app.main import app


def test_file_management_overview_and_upload():
    with TestClient(app) as client:
        login = client.post(
            "/api/auth/login",
            json={
                "account": settings.seed_admin_username,
                "password": settings.seed_admin_password,
            },
        )
        assert login.status_code == 200, login.text
        headers = {"Authorization": f"Bearer {login.json()['data']['access_token']}"}

        overview = client.get("/api/agent/files", headers=headers)
        assert overview.status_code == 200, overview.text
        data = overview.json()["data"]
        assert data["user_root"] and "categories" in data
        keys = {item["key"] for item in data["categories"]}
        assert {"workspace", "attachments", "memory", "skills"} <= keys

        filename = f"file_mgmt_{uuid.uuid4().hex[:8]}.txt"
        uploaded = client.post(
            "/api/agent/files/upload",
            headers=headers,
            data={"category": "attachments"},
            files={"file": (filename, b"hello file management", "text/plain")},
        )
        assert uploaded.status_code == 200, uploaded.text
        result = uploaded.json()["data"]
        assert result["status"] == "ok" and result["exists"] is True
        assert result["attachment"]["id"]

        # 再传同名文件不会覆盖，自动加后缀
        again = client.post(
            "/api/agent/files/upload",
            headers=headers,
            data={"category": "attachments"},
            files={"file": (filename, b"hello file management", "text/plain")},
        )
        assert again.status_code == 200, again.text
        assert again.json()["data"]["path"] != result["path"]

        refreshed = client.get("/api/agent/files", headers=headers).json()["data"]
        matched = [
            item for item in refreshed["attachments"]
            if item["filename"] == filename
        ]
        assert len(matched) >= 2
        assert all(item["status"] == "ok" and item["exists"] for item in matched)
        assert any(
            item["path"] == result["path"] for item in refreshed["files"]
        )
