"""附件解析/历史回溯与定时任务去重回归。"""

from __future__ import annotations

import uuid
import zipfile

from fastapi.testclient import TestClient

from app.core.config import settings
from app.main import app
from app.services.agent.conversation.attachments import _extract_attachment_text


def test_extract_text_and_xlsx(tmp_path):
    md = tmp_path / "note.md"
    md.write_text("# 标题\n附件内容", encoding="utf-8")
    text, parsed = _extract_attachment_text(str(md), "text/markdown", "note.md")
    assert parsed and "附件内容" in text

    xlsx = tmp_path / "sheet.xlsx"
    with zipfile.ZipFile(xlsx, "w") as archive:
        archive.writestr("xl/sharedStrings.xml", "<sst><si><t>姓名</t></si></sst>")
        archive.writestr(
            "xl/worksheets/sheet1.xml",
            '<worksheet><sheetData><row><c t="s"><v>0</v></c><c><v>7</v></c></row></sheetData></worksheet>',
        )
    text, parsed = _extract_attachment_text(
        str(xlsx),
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "sheet.xlsx",
    )
    assert parsed and "姓名" in text and "7" in text


def test_scheduled_job_same_name_overwrites_instead_of_duplicating():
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
        name = f"dup_{uuid.uuid4().hex[:8]}"
        first = client.post(
            "/api/agent/scheduled-jobs",
            headers=headers,
            json={"name": name, "instruction": "每天提醒", "interval_seconds": 3600},
        )
        assert first.status_code == 200, first.text
        job_id = first.json()["data"]["id"]
        second = client.post(
            "/api/agent/scheduled-jobs",
            headers=headers,
            json={"name": f" {name} ", "instruction": "每天提醒", "interval_seconds": 3600},
        )
        assert second.status_code == 200, second.text
        assert second.json()["data"]["id"] == job_id
        rows = [
            item for item in client.get("/api/agent/scheduled-jobs", headers=headers).json()["data"]
            if item["name"] == name
        ]
        assert len(rows) == 1
        assert client.delete(f"/api/agent/scheduled-jobs/{job_id}", headers=headers).status_code == 200
