"""对话附件：上传、读取、模型输入转换。"""

import base64
import mimetypes
import uuid
from pathlib import Path

from fastapi import UploadFile
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import ApiError
from app.models import AgentAttachment, AgentMessage, User
from app.services.agent.runtime.scope_bridge import user_root

MAX_SIZE = 20 * 1024 * 1024
IMAGE_TYPES = {"image/png", "image/jpeg", "image/webp", "image/gif"}
VIDEO_TYPES = {
    "video/mp4", "video/webm", "video/quicktime", "video/x-msvideo", "video/mpeg",
}
TEXT_TYPES = {
    "text/plain", "text/markdown", "application/json", "text/csv", "text/html",
    "application/xml", "text/xml",
}


async def async_upload(params: dict) -> dict:
    """上传对话附件

    参数：session / user / file
    """
    session: AsyncSession = params["session"]
    user: User = params["user"]
    file: UploadFile = params["file"]
    content = await file.read()
    if len(content) > MAX_SIZE:
        raise ApiError("附件不能超过 20MB")
    filename = Path(file.filename or "file").name
    ext = Path(filename).suffix[:20]
    mime_type = file.content_type or mimetypes.guess_type(filename)[0] or "application/octet-stream"
    target_dir = user_root(user.tenant_id, user.id) / "attachments"
    target_dir.mkdir(parents=True, exist_ok=True)
    stored = target_dir / f"{uuid.uuid4().hex}{ext}"
    stored.write_bytes(content)
    row = AgentAttachment(
        user_id=user.id,
        filename=filename,
        path=str(stored),
        mime_type=mime_type,
        size=len(content),
    )
    session.add(row)
    await session.commit()
    await session.refresh(row)
    return {
        "id": row.id,
        "filename": row.filename,
        "mime_type": row.mime_type,
        "size": row.size,
        "is_image": row.mime_type in IMAGE_TYPES,
        "is_text": row.mime_type in TEXT_TYPES,
    }


async def async_get_owned(params: dict) -> AgentAttachment:
    """读取当前用户拥有的附件。

        参数：session / attachment_id / user_id。
        """
    session: AsyncSession = params["session"]
    row = await session.get(AgentAttachment, params["attachment_id"])
    if row is None or row.user_id != params["user_id"]:
        raise ApiError("附件不存在", code=404)
    return row


async def async_load_for_model(
    params: dict,
) -> tuple[list[dict], str, list[dict], list[dict]]:
    """加载附件为模型输入

    参数：session / user_id / ids / video_support / video_max_mb
    返回 (消息附件元数据, 追加文本, 图片 DataBlock 参数, 视频 DataBlock 参数)。
    """
    session: AsyncSession = params["session"]
    user_id: str = params["user_id"]
    ids: list[str] = params.get("ids") or []
    meta: list[dict] = []
    text_parts: list[str] = []
    images: list[dict] = []
    videos: list[dict] = []
    video_support = bool(params.get("video_support"))
    max_video = int(params.get("video_max_mb") or 20) * 1024 * 1024
    for attachment_id in ids:
        row = await session.get(AgentAttachment, attachment_id)
        if row is None or row.user_id != user_id:
            continue
        item = {
            "id": row.id,
            "filename": row.filename,
            "mime_type": row.mime_type,
            "size": row.size,
        }
        meta.append(item)
        if row.mime_type in IMAGE_TYPES:
            data = base64.b64encode(Path(row.path).read_bytes()).decode()
            images.append({"data": data, "media_type": row.mime_type, "name": row.filename})
        elif row.mime_type in VIDEO_TYPES:
            if not video_support:
                text_parts.append(
                    f"[附件 {row.filename} 是视频，但视频理解未开启，请到 Agent 配置开启]"
                )
            elif row.size > max_video:
                text_parts.append(
                    f"[附件 {row.filename} 超过视频上限 {max_video // 1024 // 1024}MB，未发送]"
                )
            else:
                data = base64.b64encode(Path(row.path).read_bytes()).decode()
                videos.append(
                    {"data": data, "media_type": row.mime_type, "name": row.filename}
                )
        elif row.mime_type in TEXT_TYPES:
            try:
                text = Path(row.path).read_text(encoding="utf-8", errors="replace")
            except OSError:
                text = ""
            text_parts.append(f"[附件 {row.filename}]\n{text[:20000]}")
        else:
            text_parts.append(f"[附件 {row.filename}，类型 {row.mime_type}，暂未解析内容]")
    return meta, "\n\n".join(text_parts), images, videos


async def async_list_message_attachments(params: dict) -> list[dict]:
    """读取消息附件元数据。参数：session / message（session 保留统一字典签名）。"""
    import json

    message: AgentMessage = params["message"]
    try:
        data = json.loads(message.attachments or "[]")
    except (ValueError, TypeError):
        data = []
    return data if isinstance(data, list) else []
