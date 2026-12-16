"""按 AI 工具权限构建 AgentScope Toolkit。"""

from __future__ import annotations

import inspect
import os
import re
from typing import Any, Awaitable, Callable

from agentscope.tool import (
    FunctionTool,
    Glob,
    Grep,
    Read,
    TaskCreate,
    TaskGet,
    TaskList,
    TaskUpdate,
    ToolGroup,
    Toolkit,
)
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import User
from app.services.agent.knowledge import rag as rag_service
from app.services.agent.runtime.scope_bridge import ROOT  # noqa: F401 确保 scope 路径已注入
from app.services.agent.runtime.file_access import async_resolve_file_policy
from app.services.agent.runtime.file_sandbox import GuardedLocalBackend
from app.services.access.security.db_policy import (
    apply_db_policy,
    async_get_db_policy,
    sanitize_model_db_config,
)
from app.services.access.security.guard import _redact_obj
from app.services.access.security.identity import merge_identity
from app.services.access.tools.evaluate import async_tool_view
from app.services.access.tools.tool_config import (
    async_effective as async_tool_config,
    async_list_available_profiles as async_list_tool_profiles,
)


def _allow_unsafe_tools() -> bool:
    """是否放行执行类高危工具（AGENT_SCOPE_ALLOW_UNSAFE_TOOLS，默认关闭）。"""
    return str(os.getenv("AGENT_SCOPE_ALLOW_UNSAFE_TOOLS") or "").strip().lower() in (
        "1", "true", "yes", "on",
    )


def _within(root: str, path: str) -> bool:
    """判断 path 是否位于 root 目录内（按真实路径，防符号链接逃逸）。"""
    try:
        target = os.path.realpath(os.path.abspath(path))
        base = os.path.realpath(os.path.abspath(root))
    except OSError:
        return False
    prefix = base if base.endswith(os.sep) else base + os.sep
    return target == base or target.startswith(prefix)


def _accessible_folders_text(folders: list[dict] | None) -> str:
    """格式化可访问文件夹清单，用于越权提示。"""
    accessible = [
        item for item in (folders or [])
        if item.get("readable") or item.get("writable")
    ]
    if not accessible:
        return "无（当前没有可访问的文件夹，请停止尝试文件操作）"
    return "；".join(
        f"{item.get('label') or item.get('key')}"
        f"({item.get('access_label') or item.get('access')})：{item.get('path')}"
        for item in accessible
    )


def _profile_hint(profiles: list[dict], default_profile_id: str = "") -> str:
    """构建可供模型选择的凭证配置提示（仅包含允许 AI 读取的配置）。"""
    visible = [item for item in profiles if item.get("ai_readable", True)]
    if not visible:
        return "当前没有向 AI 开放的凭证配置，将使用系统默认或个人默认配置。"
    lines = ["候选凭证配置（调用时传 credential_profile=配置名称或ID，不传则使用默认配置）："]
    for item in visible:
        is_default = (
            item.get("id") == default_profile_id
            if default_profile_id
            else bool(item.get("is_default"))
        )
        desc = str(item.get("description") or "").strip()
        suffix = f"；备注：{desc}" if desc else ""
        mark = " [默认]" if is_default else ""
        lines.append(
            f"- {item.get('name')}（ID: {item.get('id')}）{suffix}{mark}"
        )
    return "\n".join(lines)


def _sandbox_tool_files(fn: Callable[..., Awaitable[Any]], write_roots: list[str],
                        read_roots: list[str], default_mail_dir: bool = False,
                        default_mail_root: str | None = None,
                        folders: list[dict] | None = None
                        ) -> Callable[..., Awaitable[Any]]:
    """限制工具只能读写授权目录内的本地文件（工作区 + 已授权的个人/共享目录）。

    net / mail 组默认可用：
    - download / screenshot 的 save_path、邮件附件目录会写盘；
    - extract_pdf 的 pdf_path、邮件 attachments 会读本地文件。
    若不在服务端做路径约束，用户可以借这些参数覆盖 backend/.env 或读取源码。

    读写分别按 write_roots / read_roots 授权，二者由文件访问策略实时计算；
    所有根都在公司 tenant_{tid} 硬边界内，_within 按 realpath 防符号链接逃逸。
    """

    async def call(**kwargs):
        """执行工具前校验工作目录边界。"""
        if default_mail_dir and not kwargs.get("attachment_dir"):
            base = default_mail_root or (write_roots[0] if write_roots else "")
            if base:
                kwargs["attachment_dir"] = os.path.join(base, "email_attachments")
        for key in ("save_path", "attachment_dir"):
            value = kwargs.get(key)
            if value in (None, ""):
                continue
            if not any(_within(r, str(value)) for r in write_roots):
                return {
                    "code": 400,
                    "data": None,
                    "message": (
                        f"越权：禁止写入该文件夹或路径（{key}={value}）。"
                        f"当前可访问的文件夹：{_accessible_folders_text(folders)}。"
                        "请只在以上可访问文件夹内操作，不要继续尝试其他目录。"
                    ),
                }
        read_paths = [kwargs.get("pdf_path")]
        attachments = kwargs.get("attachments")
        if isinstance(attachments, (list, tuple)):
            read_paths.extend(attachments)
        for value in read_paths:
            if value in (None, ""):
                continue
            if not any(_within(r, str(value)) for r in read_roots):
                return {
                    "code": 400,
                    "data": None,
                    "message": (
                        f"越权：禁止读取该文件夹或路径（{value}）。"
                        f"当前可访问的文件夹：{_accessible_folders_text(folders)}。"
                        "请只在以上可访问文件夹内操作，不要继续尝试其他目录。"
                    ),
                }
        params = inspect.signature(fn).parameters
        if any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()):
            return await fn(**kwargs)
        return await fn(kwargs)

    return call


_TOOL_META: dict[tuple[str, str], dict[str, Any]] = {
    ("net", "async_req_tools"): {
        "functions": [
            "get_weather", "getcityid", "get_weather_wttr", "http_request", "download",
        ],
        "param_hint": "常用参数：url / method / headers / json / city / city_id / save_path",
    },
    ("net", "async_crawl_tools"): {
        "functions": ["crawl", "crawl_many", "deep_crawl", "screenshot", "extract_pdf"],
        "param_hint": "常用参数：url / urls / max_depth / save_path / pdf_path",
    },
    ("mail", "async_email_tools"): {
        "functions": ["send_email", "receive_email", "find_email", "to_mail"],
        "param_hint": "常用参数：to / subject / content / folder / keyword",
    },
    ("db", "async_db_tools"): {
        "functions": [
            "list_databases", "list_tables", "describe_table",
            "table_data", "count_table", "run_query",
        ],
        "param_hint": "常用参数：database / table / sql / filters / limit；只读",
    },
    ("db", "async_db_write_tools"): {
        "functions": ["insert_row", "update_rows", "delete_rows", "run_write"],
        "param_hint": "常用参数：function / database / table / filters / data / sql；需开启 AGENT_SCOPE_ALLOW_UNSAFE_TOOLS",
    },
    ("rag", "async_rag_tools"): {
        "functions": [
            "write", "read", "search", "delete", "delete_collection",
            "list", "documents", "list_documents", "storage", "ensure_storage",
        ],
        "param_hint": "常用参数：query / file_config / doc_id / rag_config",
    },
    ("sys", "async_sys_tools"): {
        "functions": ["cmd_run"],
        "param_hint": "常用参数：command / timeout / shell；需开启 AGENT_SCOPE_ALLOW_UNSAFE_TOOLS",
    },
    ("a2a", "async_a2a_tools"): {
        "functions": ["list", "contexts", "invoke"],
        "param_hint": "常用参数：peer / message / session_hint",
    },
    ("mcp", "async_mcp_tools"): {
        "require_function": False,
        "param_hint": "通常无需手动调用；MCP 工具会在对话装配时自动连接。",
    },
}


def _scope_tool(
    fn: Callable[..., Awaitable[Any]],
    name: str,
    description: str,
    user_id: str,
    functions: list[str] | None = None,
    param_hint: str = "",
    require_function: bool = True,
    credential_hint: str = "",
) -> FunctionTool:
    """包装 scope 工具并注入服务端身份。

    同时兼容两种入口：``fn(data)`` 与 ``fn(**kwargs)``。
    模型可见描述会带上可用 function、常用参数、凭证配置与失败提示，减少盲猜。
    """
    hints = [description]
    if functions:
        hints.append("可用 function：" + " / ".join(functions))
    if param_hint:
        hints.append(param_hint)
    if credential_hint:
        hints.append(credential_hint)
    if require_function:
        hints.append("必须传 function 字段；业务参数平铺在顶层，不要嵌套到 args 里。")
    hints_text = "\n".join(hints)

    properties: dict[str, Any] = {}
    if credential_hint:
        properties["credential_profile"] = {
            "type": "string",
            "description": (
                "可选：选择本次工具调用使用的凭证配置名称或ID"
                "（从工具描述中的候选凭证配置里选择；不传使用默认配置）"
            ),
        }
    if require_function:
        function_schema: dict[str, Any] = {
            "type": "string",
            "description": "功能名，必须是描述中列出的 function",
        }
        if functions:
            function_schema["enum"] = functions
        properties["function"] = function_schema
    schema: dict[str, Any] = {
        "type": "object",
        "properties": properties,
        "additionalProperties": True,
    }
    if require_function:
        schema["required"] = ["function"]

    async def call(**kwargs):
        """包装 scope 工具并注入服务端身份。"""
        merged = merge_identity(
            {"identity": {"user_id": user_id, "_actor_kind": "ai"}, "params": kwargs}
        )
        function = str(merged.get("function") or "").strip()
        if require_function and not function:
            return {
                "code": 400,
                "data": None,
                "message": (
                    "参数错误：缺少 function 字段。可用 function："
                    + (" / ".join(functions or []) or "见工具说明")
                ),
            }
        if functions and function and function not in functions:
            return {
                "code": 400,
                "data": None,
                "message": (
                    f"参数错误：不支持的 function「{function}」。可用 function："
                    + " / ".join(functions)
                ),
            }
        params = inspect.signature(fn).parameters
        try:
            if any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()):
                result = await fn(**merged)
            else:
                result = await fn(merged)
        except Exception as exc:  # noqa: BLE001 - 工具异常也返回清晰错误
            return {
                "code": 500,
                "data": None,
                "message": f"工具 {name} 执行失败：{type(exc).__name__}: {exc}",
            }
        if isinstance(result, dict) and result.get("code") not in (None, 200):
            return {
                "code": result.get("code"),
                "data": None,
                "message": f"工具 {name} 调用失败：{result.get('message') or '执行失败'}",
            }
        return _redact_obj(result)

    return FunctionTool(
        call,
        name=name,
        description=hints_text,
        input_schema=schema,
        is_concurrency_safe=False,
    )


def _disabled_write_tool(name: str) -> FunctionTool:
    """注册写入/编辑工具占位，当前统一返回暂不支持。"""

    if name == "Write":
        schema = {
            "type": "object",
            "properties": {
                "file_path": {"type": "string", "description": "文件绝对路径"},
                "content": {"type": "string", "description": "写入内容"},
            },
            "required": ["file_path", "content"],
        }
        description = "写入文件（当前暂不支持）"
    else:
        schema = {
            "type": "object",
            "properties": {
                "file_path": {"type": "string", "description": "文件绝对路径"},
                "old_string": {"type": "string", "description": "待替换的原文"},
                "new_string": {"type": "string", "description": "替换后的内容"},
                "replace_all": {"type": "boolean", "description": "是否替换全部"},
            },
            "required": ["file_path", "old_string", "new_string"],
        }
        description = "编辑文件（当前暂不支持）"

    async def call(**kwargs):
        """暂不执行写入。"""
        return {
            "code": 400,
            "data": None,
            "message": f"暂不支持：{name} 写入功能尚未开放",
        }

    return FunctionTool(
        call,
        name=name,
        description=description,
        input_schema=schema,
        is_concurrency_safe=False,
    )


async def async_build_toolkit(params: dict) -> Toolkit:
    """按用户权限构建 AgentScope Toolkit

    参数：session / user
    """
    session: AsyncSession = params["session"]
    user: User = params["user"]
    tid = user.tenant_id
    # 文件访问范围由管理员默认 + 个人收窄实时计算；仅授权目录可被工具读写。
    file_policy = await async_resolve_file_policy(
        {
            "session": session,
            "user": user,
            "workspace": params.get("workspace"),
        }
    )
    workspace = file_policy["workspace"]
    write_roots = file_policy["write_roots"]
    read_roots = file_policy["read_roots"]
    tool_filter = params.get("tool_filter")  # None=沿用用户全部已授权工具；list=成员级收窄
    view = await async_tool_view({"session": session, "user": user})
    credential_profiles = params.get("credential_profile_ids")
    if not isinstance(credential_profiles, dict):
        credential_profiles = {}
    email_profile_id = str(credential_profiles.get("email") or "").strip() or None
    db_profile_id = str(credential_profiles.get("db") or "").strip() or None
    embedding_profile_id = (
        str(credential_profiles.get("embedding") or "").strip() or None
    )
    email_profiles = await async_list_tool_profiles(
        {"session": session, "user_id": user.id, "category": "email"}
    )
    db_profiles = await async_list_tool_profiles(
        {"session": session, "user_id": user.id, "category": "db"}
    )
    embedding_profiles = await async_list_tool_profiles(
        {"session": session, "user_id": user.id, "category": "embedding"}
    )
    email_hint = _profile_hint(email_profiles, email_profile_id or "")
    db_hint = _profile_hint(db_profiles, db_profile_id or "")
    embedding_hint = _profile_hint(embedding_profiles, embedding_profile_id or "")

    def email_runtime_from(cfg: dict) -> dict:
        return {
            "smtp_host": cfg.get("smtp_host") or "",
            "smtp_port": cfg.get("smtp_port") or 465,
            "imap_host": cfg.get("imap_host") or "",
            "imap_port": cfg.get("imap_port") or 993,
            "host_user": cfg.get("host_user") or "",
            "password": cfg.get("password") or "",
            "profile_name": cfg.get("from_name") or "Agent Scope",
        }

    async def resolve_credential(category: str, selector: Any, bound_id: str | None):
        """按模型选择的凭证配置名称/ID 解析连接配置；不允许跨用户。"""
        from app.core.database import AsyncSessionLocal

        raw = str(selector or "").strip()
        async with AsyncSessionLocal() as tool_session:
            profile_id = bound_id
            if raw:
                all_profiles = await async_list_tool_profiles(
                    {
                        "session": tool_session,
                        "user_id": user.id,
                        "category": category,
                    }
                )
                profiles = [
                    item for item in all_profiles if item.get("ai_readable", True)
                ]
                match = next((item for item in profiles if item["id"] == raw), None)
                if match is None:
                    match = next(
                        (item for item in profiles if item["name"] == raw), None
                    )
                if match is None:
                    lowered = raw.lower()
                    match = next(
                        (
                            item for item in profiles
                            if str(item.get("name") or "").lower() == lowered
                            or str(item.get("description") or "").lower() == lowered
                        ),
                        None,
                    )
                if match is None:
                    names = "、".join(
                        f"{item['name']}（{item.get('description') or ''}）"
                        for item in profiles
                    ) or "无"
                    raise ValueError(
                        f"凭证配置不存在：{raw}；可用配置：{names}"
                    )
                profile_id = match["id"]
            return await async_tool_config(
                {
                    "session": tool_session,
                    "user_id": user.id,
                    "category": category,
                    "profile_id": profile_id,
                }
            )

    enabled = {
        (group["name"], tool["name"])
        for group in view["groups"]
        for tool in group["tools"]
        if tool["enabled"]
    }
    group_enabled = {group["name"]: group["enabled"] for group in view["groups"]}

    if tool_filter is not None:
        allow_groups: set[str] = set()
        allow_pairs: set[tuple[str, str]] = set()
        all_tool_names = {tool_name for _group, tool_name in enabled}
        allow_tool_names: set[str] = set()
        for item in tool_filter:
            text = str(item or "")
            if not text:
                continue
            if ":" in text:
                group, tool_name = text.split(":", 1)
                allow_pairs.add((group, tool_name))
            elif text in all_tool_names:
                allow_tool_names.add(text)
            else:
                allow_groups.add(text)
        enabled = {
            key
            for key in enabled
            if key[0] in allow_groups
            or key in allow_pairs
            or key[1] in allow_tool_names
        }
        group_enabled = {
            name: (bool(on) and (name in allow_groups or any(k[0] == name for k in enabled)))
            for name, on in group_enabled.items()
        }

    basic_tools = []
    if group_enabled.get("basic"):
        backend = GuardedLocalBackend(
            workdir=workspace,
            read_roots=read_roots,
            write_roots=write_roots,
            folders=file_policy["folders"],
        )
        readers = {
            "Read": lambda: Read(backend=backend),
            "Glob": lambda: Glob(backend=backend),
            "Grep": lambda: Grep(backend=backend),
        }
        for name, factory in readers.items():
            if ("basic", name) in enabled:
                basic_tools.append(factory())
        # 写入/编辑工具保留入口，但统一返回“暂不支持”，避免模型误以为可以落盘。
        for name in ("Write", "Edit"):
            if ("basic", name) in enabled:
                basic_tools.append(_disabled_write_tool(name))

    plan_tools = []
    if group_enabled.get("plan"):
        factories = {
            "TaskCreate": TaskCreate,
            "TaskGet": TaskGet,
            "TaskList": TaskList,
            "TaskUpdate": TaskUpdate,
        }
        for name, factory in factories.items():
            if ("plan", name) in enabled:
                plan_tools.append(factory())

    groups = []
    if plan_tools:
        groups.append(ToolGroup(name="plan", description="结构化任务清单", tools=plan_tools))

    # 业务工具包装
    from scope.tools.db.main_db import async_db_tools, async_db_write_tools
    from scope.tools.mail.main_mail import async_email_tools
    from scope.tools.mcp.main_mcp import async_mcp_tools
    from scope.tools.net.main_crawl import async_crawl_tools
    from scope.tools.net.main_net import async_req_tools
    from scope.tools.rag.main_rag import async_rag_tools
    from scope.tools.system.main_sys import async_sys_tools
    from app.services.agent.collaboration.a2a import (
        async_a2a_tools,
        async_invoke_peer_by_name,
        async_peer_specs,
    )

    db_policy = await async_get_db_policy({"session": session})

    def build_db_data(kwargs: dict, db_cfg: dict) -> dict:
        """合并数据库策略与用户连接配置。"""
        server_db = {
            key: db_cfg.get(key)
            for key in ("db_type", "host", "port", "user", "password", "database", "path", "dir")
            if db_cfg.get(key) not in (None, "", 0)
        }
        model_cfg = sanitize_model_db_config(
            {"policy": db_policy, "db_config": kwargs.get("db_config") or {}}
        )
        merged = {**model_cfg, **server_db}
        merged = apply_db_policy({"policy": db_policy, "db_config": merged})
        data = {
            key: value
            for key, value in kwargs.items()
            if key not in ("db_config", "host", "port", "user", "password", "database", "path", "dir")
        }
        data["db_config"] = merged
        return data

    async def db_read(**kwargs):
        """数据库只读工具。"""
        data = dict(kwargs)
        selector = data.pop("credential_profile", None) or data.pop(
            "credential_profile_id", None
        )
        try:
            cfg = await resolve_credential("db", selector, db_profile_id)
        except Exception as exc:  # noqa: BLE001
            return {"code": 400, "data": None, "message": f"错误：{exc}"}
        return await async_db_tools(build_db_data(data, cfg))

    async def db_write(**kwargs):
        """数据库写入工具：受统一开关控制，开启后转发至真实写工具。"""
        if not _allow_unsafe_tools():
            return {"code": 400, "data": None, "message": "暂不支持：数据库写入功能尚未开放"}
        data = dict(kwargs)
        selector = data.pop("credential_profile", None) or data.pop(
            "credential_profile_id", None
        )
        try:
            cfg = await resolve_credential("db", selector, db_profile_id)
        except Exception as exc:  # noqa: BLE001
            return {"code": 400, "data": None, "message": f"错误：{exc}"}
        return await async_db_write_tools(build_db_data(data, cfg))

    async def rag_run(**kwargs):
        """知识库工具入口：写入、检索、删除、集合管理。"""
        data = dict(kwargs)
        selector = data.pop("credential_profile", None) or data.pop(
            "credential_profile_id", None
        )
        try:
            emb_cfg = await resolve_credential("embedding", selector, embedding_profile_id)
        except Exception as exc:  # noqa: BLE001
            return {"code": 400, "data": None, "message": f"错误：{exc}"}
        # 安全边界：RAG 存储目录与 Embedding 配置必须由服务端注入，
        # 不能接受模型传入的 rag_config / embedding，避免读写其它用户目录或 SSRF。
        data["rag_config"] = rag_service._rag_config(
            user.id, "default", user.tenant_id
        )
        data.pop("embedding_model", None)
        provider = str(emb_cfg.get("provider") or "").strip()
        model = str(emb_cfg.get("model") or "").strip()
        if provider and model:
            rag_embedding = {
                "provider": provider,
                "model": model,
                "base_url": str(emb_cfg.get("base_url") or ""),
                "api_key": str(emb_cfg.get("api_key") or ""),
            }
            dimensions = int(emb_cfg.get("dimensions") or 0)
            if dimensions:
                rag_embedding["dimensions"] = dimensions
            data["embedding"] = rag_embedding
        else:
            data.pop("embedding", None)
        return await async_rag_tools(data)

    async def sys_run(**kwargs):
        """Shell 工具：受统一开关控制，开启后转发至真实系统工具。"""
        if not _allow_unsafe_tools():
            return {"code": 400, "data": None, "message": "暂不支持：Shell 执行功能尚未开放"}
        return await async_sys_tools(kwargs)

    async def email_run(**kwargs):
        """邮件工具入口：支持按 credential_profile 选择用户凭证配置。"""
        data = dict(kwargs)
        selector = data.pop("credential_profile", None) or data.pop(
            "credential_profile_id", None
        )
        try:
            cfg = await resolve_credential("email", selector, email_profile_id)
        except Exception as exc:  # noqa: BLE001
            return {"code": 400, "data": None, "message": f"错误：{exc}"}
        data["email_config"] = email_runtime_from(cfg)
        return await async_email_tools(data)

    async def mcp_run(**kwargs):
        """MCP 工具入口：注入当前用户启用的服务端配置后再列/调用工具。"""
        from app.services.agent.resources.mcps import async_active_servers

        servers = await async_active_servers({"session": session, "user": user})
        if not servers:
            return {"code": 400, "data": None, "message": "未配置启用的 MCP 服务"}
        data = dict(kwargs)
        data["mcpServers"] = servers
        return await async_mcp_tools(data)

    registry = {
        "db": {
            "async_db_tools": (db_read, "数据库查询"),
            "async_db_write_tools": (db_write, "数据库写入"),
        },
        "net": {
            "async_req_tools": (
                _sandbox_tool_files(
                    async_req_tools, write_roots, read_roots,
                    folders=file_policy["folders"],
                ),
                "HTTP 请求/下载",
            ),
            "async_crawl_tools": (
                _sandbox_tool_files(
                    async_crawl_tools, write_roots, read_roots,
                    folders=file_policy["folders"],
                ),
                "网页抓取/截图",
            ),
        },
        "mail": {
            "async_email_tools": (
                _sandbox_tool_files(
                    email_run, write_roots, read_roots,
                    default_mail_dir=True, default_mail_root=workspace,
                    folders=file_policy["folders"],
                ),
                "邮件收发",
            )
        },
        "mcp": {"async_mcp_tools": (mcp_run, "MCP 客户端")},
        "sys": {"async_sys_tools": (sys_run, "Shell 命令")},
        "rag": {"async_rag_tools": (rag_run, "知识库写入/检索/删除")},
        "a2a": {"async_a2a_tools": (async_a2a_tools, "A2A 伙伴调用")},
    }

    credential_hints = {
        "mail": email_hint,
        "db": db_hint,
        "rag": embedding_hint,
    }
    for group_name, tools in registry.items():
        if not group_enabled.get(group_name):
            continue
        built = []
        for name, (fn, description) in tools.items():
            if (group_name, name) in enabled:
                meta = _TOOL_META.get((group_name, name), {})
                built.append(
                    _scope_tool(
                        fn, name, description, user.id,
                        functions=meta.get("functions"),
                        param_hint=meta.get("param_hint", ""),
                        require_function=meta.get("require_function", True),
                        credential_hint=credential_hints.get(group_name, ""),
                    )
                )
        if built:
            groups.append(ToolGroup(name=group_name, description=f"{group_name} 工具组", tools=built))

    a2a_group = next((group for group in groups if group.name == "a2a"), None)
    if a2a_group is not None:
        peers = await async_peer_specs({"session": session, "user": user})
        used_names: set[str] = set()
        for index, peer in enumerate(peers, 1):
            slug = re.sub(r"[^A-Za-z0-9]+", "_", peer["name"]).strip("_")[:24]
            tool_name = f"a2a_{slug}" if slug else f"a2a_peer_{index}"
            while tool_name in used_names:
                tool_name = f"{tool_name}_{index}"
            used_names.add(tool_name)

            async def call_peer(message: str = "", _peer_name: str = peer["name"]):
                """调用指定 A2A 伙伴。"""
                return await async_invoke_peer_by_name(
                    {
                        "user_id": user.id,
                        "peer": _peer_name,
                        "message": message,
                        "session_hint": "default",
                    }
                )

            basic_tools.append(
                FunctionTool(
                    call_peer,
                    name=tool_name,
                    description=(
                        f"调用 A2A 伙伴「{peer['name']}」。"
                        f"{peer.get('description') or ''} "
                        "该工具自动复用该伙伴的固定远端上下文，不需要传会话 ID。"
                    ),
                    input_schema={
                        "type": "object",
                        "properties": {
                            "message": {"type": "string", "description": "要发送给伙伴的内容"},
                        },
                        "required": ["message"],
                        "additionalProperties": False,
                    },
                    is_concurrency_safe=False,
                )
            )

    return Toolkit(tools=basic_tools, tool_groups=groups)
