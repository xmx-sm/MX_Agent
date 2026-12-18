"""个人文件管理：查看目录位置、文件用途与上传状态。"""

from __future__ import annotations

import mimetypes
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import UploadFile
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import ApiError
from app.models import AgentAttachment, User
from app.services.agent.runtime.file_access import async_file_access_view
from app.services.agent.runtime.scope_bridge import user_root

MAX_UPLOAD_SIZE = 20 * 1024 * 1024
MAX_FILES = 1000

CATEGORY_SPECS: tuple[dict[str, str], ...] = (
    {
        "key": "workspace",
        "label": "个人工作区",
        "dir": "workspace",
        "purpose": "AI 文件工具（Read/Glob/Grep）的默认读写目录，用于存放生成、整理或由 AI 处理的文件；在对话中让 AI 查看/分析文件时优先放这里。",
    },
    {
        "key": "attachments",
        "label": "对话附件",
        "dir": "attachments",
        "purpose": "在「AI 对话」页面点击附件按钮上传的文件；发送消息时作为附件提供给模型读取，历史对话也会回溯保留。",
    },
    {
        "key": "memory",
        "label": "长期记忆",
        "dir": "memory",
        "purpose": "AI 长期记忆 Markdown 文件，跨会话生效；可在「长期记忆」页面管理。",
    },
    {
        "key": "skills",
        "label": "Skills 技能",
        "dir": "skills",
        "purpose": "用户上传或 AI 创建的技能目录（含 SKILL.md），启用后装配到 Agent。",
    },
    {
        "key": "email_attachments",
        "label": "邮件附件",
        "dir": "email_attachments",
        "purpose": "邮件工具接收或下载时保存的附件。",
    },
    {
        "key": "rag",
        "label": "知识库文件",
        "dir": "rag",
        "purpose": "知识库/RAG 相关本地索引与文件存储。",
    },
)
CATEGORY_MAP = {item["key"]: item for item in CATEGORY_SPECS}
_UPLOAD_CATEGORIES = ("attachments", "workspace")


def _safe_mime(filename: str, content_type: str | None) -> str:
    if content_type and content_type != "application/octet-stream":
        return content_type
    return mimetypes.guess_type(filename)[0] or content_type or "application/octet-stream"


def _iso(ts: float | None) -> str | None:
    if ts is None:
        return None
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()


def _is_inside(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except (ValueError, OSError):
        return False


def _scan_category(
    root: Path, spec: dict[str, str], base_path: Path | None = None
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    target = base_path or (root / spec["dir"])
    try:
        target.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    exists = target.is_dir()
    files: list[dict[str, Any]] = []
    total_size = 0
    if exists:
        try:
            entries = sorted(
                (item for item in target.rglob("*") if item.is_file()),
                key=lambda item: item.stat().st_mtime,
                reverse=True,
            )
        except OSError:
            entries = []
        for item in entries:
            if len(files) >= MAX_FILES:
                break
            if not _is_inside(item, target):
                continue
            try:
                stat = item.stat()
            except OSError:
                continue
            total_size += stat.st_size
            files.append(
                {
                    "name": item.name,
                    "category": spec["key"],
                    "category_label": spec["label"],
                    "purpose": spec["purpose"],
                    "relative_path": str(item.relative_to(target)),
                    "path": str(item),
                    "size": stat.st_size,
                    "mime_type": mimetypes.guess_type(item.name)[0] or "application/octet-stream",
                    "modified_at": _iso(stat.st_mtime),
                    "exists": True,
                }
            )
    info = {
        "key": spec["key"],
        "label": spec["label"],
        "dir": spec["dir"],
        "purpose": spec["purpose"],
        "path": str(target),
        "exists": exists,
        "file_count": len(files),
        "bytes": total_size,
    }
    return info, files


async def async_overview(params: dict) -> dict[str, Any]:
    """查看个人目录、文件位置、用途与上传状态。

    参数：session / user
    """
    session: AsyncSession = params["session"]
    user: User = params["user"]
    root = user_root(user.tenant_id, user.id)
    root.mkdir(parents=True, exist_ok=True)
    access = await async_file_access_view({"session": session, "user": user})
    access_map = {item["key"]: item for item in access.get("categories", [])}
    workspace = str(access.get("workspace") or (root / "workspace"))

    categories: list[dict[str, Any]] = []
    all_files: list[dict[str, Any]] = []
    for spec in CATEGORY_SPECS:
        base = Path(workspace) if spec["key"] == "workspace" else None
        info, files = _scan_category(root, spec, base)
        category_access = access_map.get(spec["key"]) or {}
        info["access"] = category_access.get("access_label") or ""
        info["readable"] = bool(category_access.get("readable", False))
        info["writable"] = bool(category_access.get("writable", False))
        categories.append(info)
        all_files.extend(files)

    all_files.sort(key=lambda item: item.get("modified_at") or "", reverse=True)

    rows = (
        await session.execute(
            select(AgentAttachment)
            .where(AgentAttachment.user_id == user.id)
            .order_by(AgentAttachment.created_at.desc())
        )
    ).scalars().all()
    attachments: list[dict[str, Any]] = []
    status_counts = {"ok": 0, "missing": 0, "size_mismatch": 0}
    for row in rows:
        path = Path(row.path)
        exists = path.is_file()
        try:
            actual_size = path.stat().st_size if exists else 0
        except OSError:
            exists = False
            actual_size = 0
        if not exists:
            status, status_label = "missing", "文件缺失"
        elif actual_size != int(row.size or 0):
            status, status_label = "size_mismatch", "大小不一致"
        else:
            status, status_label = "ok", "上传成功"
        status_counts[status] += 1
        attachments.append(
            {
                "id": row.id,
                "filename": row.filename,
                "mime_type": row.mime_type,
                "size": row.size,
                "actual_size": actual_size,
                "path": row.path,
                "exists": exists,
                "status": status,
                "status_label": status_label,
                "purpose": CATEGORY_MAP["attachments"]["purpose"],
                "created_at": row.created_at.isoformat() if row.created_at else None,
            }
        )

    return {
        "user_root": str(root),
        "workspace": workspace,
        "note": (
            "工作区用于 AI 读写生成文件；对话附件用于 AI 对话上传并由模型读取；"
            "上传成功后可在此查看真实路径、大小与状态。"
        ),
        "categories": categories,
        "files": all_files,
        "attachments": attachments,
        "attachment_status": status_counts,
        "summary": {
            "file_count": len(all_files),
            "bytes": sum(item["size"] for item in all_files),
            "attachment_count": len(attachments),
        },
    }


async def async_upload(params: dict) -> dict[str, Any]:
    """文件管理页上传文件到工作区或对话附件目录。

    参数：session / user / file / category
    """
    session: AsyncSession = params["session"]
    user: User = params["user"]
    file: UploadFile = params["file"]
    category = str(params.get("category") or "workspace").strip().lower()
    if category not in _UPLOAD_CATEGORIES:
        raise ApiError("上传目标只支持 workspace / attachments")
    content = await file.read()
    if len(content) > MAX_UPLOAD_SIZE:
        raise ApiError("文件不能超过 20MB")
    filename = Path(file.filename or "file").name
    root = user_root(user.tenant_id, user.id)
    target_dir = root / category
    target_dir.mkdir(parents=True, exist_ok=True)
    suffix = Path(filename).suffix[:20]
    stem = Path(filename).stem[:80] or "file"
    candidate = target_dir / filename
    if candidate.exists():
        candidate = target_dir / f"{stem}_{uuid.uuid4().hex[:8]}{suffix}"
    try:
        candidate.write_bytes(content)
    except OSError as exc:
        raise ApiError(f"文件保存失败：{exc}") from exc
    mime_type = _safe_mime(filename, file.content_type)
    attachment = None
    if category == "attachments":
        row = AgentAttachment(
            user_id=user.id,
            filename=filename,
            path=str(candidate),
            mime_type=mime_type,
            size=len(content),
        )
        session.add(row)
        await session.commit()
        await session.refresh(row)
        attachment = {
            "id": row.id,
            "filename": row.filename,
            "mime_type": row.mime_type,
            "size": row.size,
            "path": row.path,
            "status": "ok",
            "status_label": "上传成功",
        }
    return {
        "filename": filename,
        "stored_name": candidate.name,
        "category": category,
        "category_label": CATEGORY_MAP[category]["label"],
        "purpose": CATEGORY_MAP[category]["purpose"],
        "path": str(candidate),
        "size": len(content),
        "mime_type": mime_type,
        "exists": candidate.is_file(),
        "status": "ok" if candidate.is_file() else "failed",
        "status_label": "上传成功" if candidate.is_file() else "上传失败",
        "attachment": attachment,
    }
