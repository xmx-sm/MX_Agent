"""AI 自助配置：MCP、Skills、知识库。

所有工具都遵循同一套边界：

- 只操作当前用户自己的资源；
- 生成内容会标记 ``source=ai``；
- MCP 仅允许 HTTP，且 URL 通过出站安全校验；
- Skills 仅接受符合大小限制的 ZIP，复用已有安全解压逻辑；
- 知识库复用现有创建 / 上传 / 解析 / 共享服务，不绕过权限校验。
"""

from __future__ import annotations

import base64
import binascii
import json
from typing import Any

from agentscope.tool import FunctionTool, ToolGroup
from sqlalchemy import select

from app.core.database import AsyncSessionLocal
from app.core.deps import ApiError
from app.models import User, UserMcp, UserSkill
from app.services.agent.knowledge import service as knowledge_service
from app.services.agent.resources import mcps as mcp_service
from app.services.agent.resources import skills as skill_service

_MAX_SKILL_BYTES = 20 * 1024 * 1024
_MAX_DOC_BYTES = 20 * 1024 * 1024
_MAX_BASE64_CHARS = (_MAX_SKILL_BYTES // 3 + 1) * 4 + 16


def _err(message: str) -> dict:
    return {"code": 400, "data": None, "message": f"错误：{message}"}


def _ok(data: Any = None, message: str = "success") -> dict:
    return {"code": 200, "data": data, "message": message}


def _decode_base64(value: str, label: str, limit: int) -> bytes:
    text = "".join(str(value or "").split())
    if not text:
        raise ValueError(f"{label} 不能为空")
    if len(text) > limit:
        raise ValueError(f"{label} 超过大小限制")
    try:
        raw = base64.b64decode(text, validate=True)
    except (ValueError, binascii.Error) as exc:
        raise ValueError(f"{label} 不是合法 Base64：{exc}") from exc
    if len(raw) > limit:
        raise ValueError(f"{label} 超过大小限制")
    return raw


async def _check_public_url(url: str) -> None:
    if not str(url or "").startswith(("http://", "https://")):
        raise ValueError("URL 必须以 http:// 或 https:// 开头")
    from scope.common.net_guard import check_url

    allowed, reason = await check_url(url)
    if not allowed:
        raise ValueError(f"URL 未通过出站安全校验：{reason}")


# ── MCP ─────────────────────────────────────────────────────────


async def _find_mcp(session, user_id: str, mcp_id: str = None, name: str = None):
    if mcp_id:
        row = await session.get(UserMcp, str(mcp_id))
        return row if row is not None and row.user_id == user_id else None
    text = str(name or "").strip()
    if not text:
        return None
    return (
        await session.execute(
            select(UserMcp).where(
                UserMcp.user_id == user_id,
                UserMcp.name == text,
            )
        )
    ).scalars().first()


def build_mcp_config_group(params: dict) -> list[ToolGroup]:
    """构建 AI MCP 配置工具组。参数：user_id / tools。"""
    user_id = str(params["user_id"])
    enabled = set(params.get("tools") or ())

    async def _list() -> dict:
        """列出当前用户的 MCP 服务。"""
        async with AsyncSessionLocal() as session:
            user = await session.get(User, user_id)
            if user is None:
                return _err("用户不存在或已失效")
            rows = await mcp_service.async_list({"session": session, "user": user})
        return _ok(
            [
                {
                    "id": item.get("id"),
                    "name": item.get("name"),
                    "url": item.get("url"),
                    "is_active": item.get("is_active"),
                    "source": item.get("source") or "user",
                }
                for item in rows
            ],
            f"共 {len(rows)} 个 MCP 服务",
        )

    async def _save(
        mcp_id: str = None,
        name: str = None,
        url: str = None,
        headers: dict = None,
        is_active: bool = None,
    ) -> dict:
        """创建或更新 HTTP MCP 服务。

        :param mcp_id: 更新时可直接传 ID
        :param name: 服务名称
        :param url: HTTP MCP 地址
        :param headers: 请求头/鉴权头字典，如 {"Authorization": "Bearer ..."}
        :param is_active: 是否启用
        """
        async with AsyncSessionLocal() as session:
            user = await session.get(User, user_id)
            if user is None:
                return _err("用户不存在或已失效")
            existing = await _find_mcp(session, user_id, mcp_id=mcp_id, name=name)
            if mcp_id and existing is None:
                return _err("MCP 不存在")
            service_name = str(name or (existing.name if existing else "")).strip()
            if not service_name:
                return _err("name 不能为空")
            service_url = str(
                url if url is not None else (existing.url if existing else "")
            ).strip()
            if not service_url:
                return _err("HTTP MCP 必须填写 url")
            try:
                await _check_public_url(service_url)
            except ValueError as exc:
                return _err(str(exc))
            if headers is None:
                try:
                    service_headers = json.loads(
                        getattr(existing, "headers", None) or "{}"
                    ) if existing is not None else {}
                except (TypeError, ValueError):
                    service_headers = {}
            else:
                service_headers = dict(headers or {})
            data = {
                "id": existing.id if existing is not None else None,
                "name": service_name,
                "mcp_type": "http",
                "url": service_url,
                "headers": service_headers,
                "is_active": (
                    bool(is_active)
                    if is_active is not None
                    else (existing.is_active if existing else True)
                ),
                "source": "ai",
            }
            try:
                item = await mcp_service.async_save(
                    {"session": session, "user": user, "data": data}
                )
            except ApiError as exc:
                return _err(str(exc))
        return _ok(item, "MCP 服务已保存（由 AI 创建 / 修改）")

    async def _delete(mcp_id: str = None, name: str = None) -> dict:
        """删除 MCP 服务。"""
        async with AsyncSessionLocal() as session:
            user = await session.get(User, user_id)
            if user is None:
                return _err("用户不存在或已失效")
            row = await _find_mcp(session, user_id, mcp_id=mcp_id, name=name)
            if row is None:
                return _err("MCP 不存在")
            service_name = row.name
            await mcp_service.async_delete(
                {"session": session, "user": user, "mcp_id": row.id}
            )
        return _ok({"name": service_name, "deleted": True}, "MCP 服务已删除")

    tools: list[FunctionTool] = []
    if "mcp_list" in enabled:
        tools.append(FunctionTool(
            _list,
            name="mcp_list",
            description="列出当前用户的 MCP 服务。",
            input_schema={"type": "object", "properties": {}, "additionalProperties": False},
            is_read_only=True,
        ))
    if "mcp_save" in enabled:
        tools.append(FunctionTool(
            _save,
            name="mcp_save",
            description="创建或更新 HTTP MCP 服务；支持通过 headers 配置鉴权头（如 Authorization: Bearer）。",
            input_schema={
                "type": "object",
                "properties": {
                    "mcp_id": {"type": "string"},
                    "name": {"type": "string"},
                    "url": {"type": "string"},
                    "headers": {
                        "type": "object",
                        "description": "HTTP 请求头/鉴权头，例如 {\"Authorization\": \"Bearer <token>\"}",
                        "additionalProperties": {"type": "string"},
                    },
                    "is_active": {"type": "boolean"},
                },
                "additionalProperties": False,
            },
            is_concurrency_safe=False,
        ))
    if "mcp_delete" in enabled:
        tools.append(FunctionTool(
            _delete,
            name="mcp_delete",
            description="删除 MCP 服务。",
            input_schema={
                "type": "object",
                "properties": {
                    "mcp_id": {"type": "string"},
                    "name": {"type": "string"},
                },
                "additionalProperties": False,
            },
            is_concurrency_safe=False,
        ))
    if not tools:
        return []
    return [ToolGroup(name="mcp_config", description="AI MCP 配置", tools=tools)]


# ── Skills ──────────────────────────────────────────────────────


async def _find_skill(session, user_id: str, skill_id: str = None, name: str = None):
    if skill_id:
        row = await session.get(UserSkill, str(skill_id))
        return row if row is not None and row.user_id == user_id else None
    text = str(name or "").strip()
    if not text:
        return None
    return (
        await session.execute(
            select(UserSkill).where(
                UserSkill.user_id == user_id,
                UserSkill.name == text,
            )
        )
    ).scalars().first()


def build_skill_config_group(params: dict) -> list[ToolGroup]:
    """构建 AI Skills 管理工具组。参数：user_id / tools。"""
    user_id = str(params["user_id"])
    enabled = set(params.get("tools") or ())

    async def _list() -> dict:
        """列出当前用户的 Skills。"""
        async with AsyncSessionLocal() as session:
            user = await session.get(User, user_id)
            if user is None:
                return _err("用户不存在或已失效")
            rows = await skill_service.async_list({"session": session, "user": user})
        return _ok(rows, f"共 {len(rows)} 个 Skill")

    async def _create(
        name: str = None,
        zip_base64: str = None,
    ) -> dict:
        """用 Base64 ZIP 创建或更新 Skill。

        :param name: Skill 名称
        :param zip_base64: 完整 ZIP 包的 Base64 内容，必须包含 SKILL.md
        """
        skill_name = str(name or "").strip()
        if not skill_name:
            return _err("name 不能为空")
        try:
            content = _decode_base64(
                zip_base64, "zip_base64", _MAX_BASE64_CHARS
            )
        except ValueError as exc:
            return _err(str(exc))
        async with AsyncSessionLocal() as session:
            user = await session.get(User, user_id)
            if user is None:
                return _err("用户不存在或已失效")
            try:
                item = await skill_service.async_upload_zip(
                    {
                        "session": session,
                        "user": user,
                        "name": skill_name,
                        "filename": f"{skill_name}.zip",
                        "content": content,
                        "source": "ai",
                    }
                )
            except ApiError as exc:
                return _err(str(exc))
        return _ok(item, "Skill 已创建（由 AI 上传）")

    async def _toggle(
        skill_id: str = None,
        name: str = None,
        is_active: bool = True,
    ) -> dict:
        """启用或停用 Skill。"""
        async with AsyncSessionLocal() as session:
            user = await session.get(User, user_id)
            if user is None:
                return _err("用户不存在或已失效")
            row = await _find_skill(session, user_id, skill_id=skill_id, name=name)
            if row is None:
                return _err("Skill 不存在")
            item = await skill_service.async_toggle(
                {
                    "session": session,
                    "user": user,
                    "skill_id": row.id,
                    "is_active": bool(is_active),
                }
            )
        return _ok(item, "Skill 状态已更新")

    async def _delete(skill_id: str = None, name: str = None) -> dict:
        """删除 Skill。"""
        async with AsyncSessionLocal() as session:
            user = await session.get(User, user_id)
            if user is None:
                return _err("用户不存在或已失效")
            row = await _find_skill(session, user_id, skill_id=skill_id, name=name)
            if row is None:
                return _err("Skill 不存在")
            skill_name = row.name
            await skill_service.async_delete(
                {"session": session, "user": user, "skill_id": row.id}
            )
        return _ok({"name": skill_name, "deleted": True}, "Skill 已删除")

    tools: list[FunctionTool] = []
    if "skill_list" in enabled:
        tools.append(FunctionTool(
            _list,
            name="skill_list",
            description="列出当前用户的 Skills。",
            input_schema={"type": "object", "properties": {}, "additionalProperties": False},
            is_read_only=True,
        ))
    if "skill_create" in enabled:
        tools.append(FunctionTool(
            _create,
            name="skill_create",
            description=(
                "用 Base64 ZIP 创建或更新 Skill，ZIP 内必须包含 SKILL.md；"
                f"包体不能超过 {_MAX_SKILL_BYTES // (1024 * 1024)}MB。"
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "zip_base64": {"type": "string"},
                },
                "required": ["name", "zip_base64"],
                "additionalProperties": False,
            },
            is_concurrency_safe=False,
        ))
    if "skill_toggle" in enabled:
        tools.append(FunctionTool(
            _toggle,
            name="skill_toggle",
            description="启用或停用 Skill。",
            input_schema={
                "type": "object",
                "properties": {
                    "skill_id": {"type": "string"},
                    "name": {"type": "string"},
                    "is_active": {"type": "boolean"},
                },
                "required": ["is_active"],
                "additionalProperties": False,
            },
            is_concurrency_safe=False,
        ))
    if "skill_delete" in enabled:
        tools.append(FunctionTool(
            _delete,
            name="skill_delete",
            description="删除 Skill。",
            input_schema={
                "type": "object",
                "properties": {
                    "skill_id": {"type": "string"},
                    "name": {"type": "string"},
                },
                "additionalProperties": False,
            },
            is_concurrency_safe=False,
        ))
    if not tools:
        return []
    return [ToolGroup(name="skill_config", description="AI Skills 管理", tools=tools)]


# ── 知识库 ──────────────────────────────────────────────────────


async def _resolve_library(session, user_id: str, library_id: str = None, name: str = None):
    libraries = await knowledge_service.async_libraries(
        {"session": session, "user_id": user_id}
    )
    if library_id:
        return next(
            (item for item in libraries if item.get("id") == library_id), None
        )
    text = str(name or "").strip()
    if not text:
        return None
    return next((item for item in libraries if item.get("name") == text), None)


def build_knowledge_group(params: dict) -> list[ToolGroup]:
    """构建 AI 知识库管理工具组。参数：user_id / tools。"""
    user_id = str(params["user_id"])
    enabled = set(params.get("tools") or ())

    async def _library(function: str = "list", **kwargs) -> dict:
        """知识库管理：list / create / update / delete。

        :param function: list / create / update / delete
        :param library_id: 知识库 ID
        :param name: 知识库名称
        :param description: 描述
        """
        action = str(function or "list").strip().lower()
        async with AsyncSessionLocal() as session:
            user = await session.get(User, user_id)
            if user is None:
                return _err("用户不存在或已失效")
            if action == "list":
                rows = await knowledge_service.async_libraries(
                    {"session": session, "user_id": user_id}
                )
                return _ok(rows, f"共 {len(rows)} 个知识库")
            if action == "create":
                try:
                    item = await knowledge_service.async_library_create(
                        {
                            "session": session,
                            "user_id": user_id,
                            "data": {
                                "name": kwargs.get("name"),
                                "description": kwargs.get("description") or "",
                                "source": "ai",
                            },
                        }
                    )
                except ApiError as exc:
                    return _err(str(exc))
                return _ok(item, "知识库已创建（由 AI 创建）")
            library = await _resolve_library(
                session,
                user_id,
                library_id=kwargs.get("library_id"),
                name=kwargs.get("name"),
            )
            if library is None:
                return _err("知识库不存在")
            library_id = library["id"]
            if action == "update":
                data = {}
                if kwargs.get("description") is not None:
                    data["description"] = kwargs["description"]
                if kwargs.get("status") is not None:
                    data["status"] = kwargs["status"]
                try:
                    item = await knowledge_service.async_library_update(
                        {
                            "session": session,
                            "user_id": user_id,
                            "library_id": library_id,
                            "data": data,
                        }
                    )
                except ApiError as exc:
                    return _err(str(exc))
                return _ok(item, "知识库已更新")
            if action == "delete":
                try:
                    await knowledge_service.async_library_delete(
                        {
                            "session": session,
                            "user_id": user_id,
                            "library_id": library_id,
                        }
                    )
                except ApiError as exc:
                    return _err(str(exc))
                return _ok({"library_id": library_id, "deleted": True}, "知识库已删除")
        return _err("function 只支持 list / create / update / delete")

    async def _document(function: str = "list", **kwargs) -> dict:
        """文档管理：list / upload / parse / delete / chunks。

        :param function: list / upload / parse / delete / chunks
        :param library_id: 知识库 ID
        :param library_name: 知识库名称
        :param document_id: 文档 ID
        :param filename: 上传文件名
        :param content: 文本内容（与 content_base64 二选一）
        :param content_base64: 二进制内容的 Base64
        """
        action = str(function or "list").strip().lower()
        async with AsyncSessionLocal() as session:
            user = await session.get(User, user_id)
            if user is None:
                return _err("用户不存在或已失效")
            library = await _resolve_library(
                session,
                user_id,
                library_id=kwargs.get("library_id"),
                name=kwargs.get("library_name"),
            )
            if action == "list":
                data = await knowledge_service.async_documents(
                    {
                        "session": session,
                        "user_id": user_id,
                        "library_id": library["id"] if library else None,
                    }
                )
                return _ok(data)
            if action == "upload":
                if library is None:
                    return _err("请提供有效的 library_id 或 library_name")
                filename = str(kwargs.get("filename") or "").strip()
                if not filename:
                    return _err("filename 不能为空")
                if kwargs.get("content_base64"):
                    try:
                        content = _decode_base64(
                            kwargs["content_base64"],
                            "content_base64",
                            _MAX_BASE64_CHARS,
                        )
                    except ValueError as exc:
                        return _err(str(exc))
                else:
                    text = kwargs.get("content")
                    if text is None:
                        return _err("content 与 content_base64 至少提供一个")
                    content = str(text).encode("utf-8")
                if len(content) > _MAX_DOC_BYTES:
                    return _err("文档超过大小限制")
                try:
                    item = await knowledge_service.async_upload_document(
                        {
                            "session": session,
                            "user_id": user_id,
                            "library_id": library["id"],
                            "filename": filename,
                            "content": content,
                        }
                    )
                except ApiError as exc:
                    return _err(str(exc))
                return _ok(item, "文档已上传，可继续调用 parse 解析")
            document_id = str(kwargs.get("document_id") or "").strip()
            if not document_id:
                return _err("document_id 不能为空")
            try:
                if action == "parse":
                    item = await knowledge_service.async_parse_document(
                        {
                            "session": session,
                            "user_id": user_id,
                            "document_id": document_id,
                        }
                    )
                    return _ok(item, "已加入解析队列")
                if action == "delete":
                    await knowledge_service.async_delete_document(
                        {
                            "session": session,
                            "user_id": user_id,
                            "document_id": document_id,
                        }
                    )
                    return _ok({"document_id": document_id, "deleted": True}, "文档已删除")
                if action == "chunks":
                    item = await knowledge_service.async_chunks(
                        {
                            "session": session,
                            "user_id": user_id,
                            "document_id": document_id,
                        }
                    )
                    return _ok(item)
            except ApiError as exc:
                return _err(str(exc))
        return _err("function 只支持 list / upload / parse / delete / chunks")

    async def _share(function: str = "list", **kwargs) -> dict:
        """共享管理：list / candidates / add / remove。

        :param function: list / candidates / add / remove
        :param library_id: 知识库 ID
        :param library_name: 知识库名称
        :param target_user_id: 目标用户 ID
        :param permission: read / read_write
        :param q: candidates 时按账号 / 昵称 / 邮箱搜索
        """
        action = str(function or "list").strip().lower()
        async with AsyncSessionLocal() as session:
            user = await session.get(User, user_id)
            if user is None:
                return _err("用户不存在或已失效")
            if action == "candidates":
                rows = await knowledge_service.async_share_candidates(
                    {
                        "session": session,
                        "user_id": user_id,
                        "q": kwargs.get("q") or "",
                    }
                )
                return _ok(rows, f"共 {len(rows)} 个候选用户")
            library = await _resolve_library(
                session,
                user_id,
                library_id=kwargs.get("library_id"),
                name=kwargs.get("library_name"),
            )
            if library is None:
                return _err("知识库不存在")
            try:
                if action == "list":
                    rows = await knowledge_service.async_shares(
                        {
                            "session": session,
                            "user_id": user_id,
                            "library_id": library["id"],
                        }
                    )
                    return _ok(rows, f"共 {len(rows)} 个共享成员")
                target = str(kwargs.get("target_user_id") or "").strip()
                if not target:
                    return _err("target_user_id 不能为空")
                if action == "add":
                    item = await knowledge_service.async_share_add(
                        {
                            "session": session,
                            "user_id": user_id,
                            "library_id": library["id"],
                            "target_user_id": target,
                            "permission": kwargs.get("permission") or "read",
                        }
                    )
                    return _ok(item, "共享已添加")
                if action == "remove":
                    await knowledge_service.async_share_remove(
                        {
                            "session": session,
                            "user_id": user_id,
                            "library_id": library["id"],
                            "target_user_id": target,
                        }
                    )
                    return _ok({"target_user_id": target, "removed": True}, "共享已移除")
            except ApiError as exc:
                return _err(str(exc))
        return _err("function 只支持 list / candidates / add / remove")

    tools: list[FunctionTool] = []
    if "knowledge_library" in enabled:
        tools.append(FunctionTool(
            _library,
            name="knowledge_library",
            description="知识库管理：list / create / update / delete。",
            input_schema={
                "type": "object",
                "properties": {
                    "function": {
                        "type": "string",
                        "enum": ["list", "create", "update", "delete"],
                    },
                    "library_id": {"type": "string"},
                    "name": {"type": "string"},
                    "description": {"type": "string"},
                    "status": {"type": "string", "enum": ["active", "inactive"]},
                },
                "required": ["function"],
                "additionalProperties": False,
            },
            is_concurrency_safe=False,
        ))
    if "knowledge_document" in enabled:
        tools.append(FunctionTool(
            _document,
            name="knowledge_document",
            description=(
                "知识库文档管理：list / upload / parse / delete / chunks；"
                "支持文本 content 或二进制 content_base64。"
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "function": {
                        "type": "string",
                        "enum": ["list", "upload", "parse", "delete", "chunks"],
                    },
                    "library_id": {"type": "string"},
                    "library_name": {"type": "string"},
                    "document_id": {"type": "string"},
                    "filename": {"type": "string"},
                    "content": {"type": "string"},
                    "content_base64": {"type": "string"},
                },
                "required": ["function"],
                "additionalProperties": False,
            },
            is_concurrency_safe=False,
        ))
    if "knowledge_share" in enabled:
        tools.append(FunctionTool(
            _share,
            name="knowledge_share",
            description="知识库共享管理：list / candidates / add / remove。",
            input_schema={
                "type": "object",
                "properties": {
                    "function": {
                        "type": "string",
                        "enum": ["list", "candidates", "add", "remove"],
                    },
                    "library_id": {"type": "string"},
                    "library_name": {"type": "string"},
                    "target_user_id": {"type": "string"},
                    "permission": {"type": "string", "enum": ["read", "read_write"]},
                    "q": {"type": "string"},
                },
                "required": ["function"],
                "additionalProperties": False,
            },
            is_concurrency_safe=False,
        ))
    if not tools:
        return []
    return [ToolGroup(name="knowledge", description="AI 知识库管理", tools=tools)]


__all__ = [
    "build_mcp_config_group",
    "build_skill_config_group",
    "build_knowledge_group",
]
