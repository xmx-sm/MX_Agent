"""独立 API Key 异步调用任务：提交、查询、取消、执行与回调。"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import secrets
from datetime import datetime, timezone

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import AsyncSessionLocal
from app.core.deps import ApiError
from app.core.tenancy import reset_context, set_context
from app.models import AgentAsyncTask, AgentConversation
from app.services.agent.api_keys import async_resolve_api_key
from app.services.agent.conversation.chat import async_run_turn
from app.services.agent.invoke import _prepare_invoke, _result_payload, _turn_params

_CALLBACK_MAX_ATTEMPTS = 3
_CALLBACK_BACKOFF_SECONDS = (1.0, 2.0)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _load_obj(raw: str | None) -> dict:
    try:
        data = json.loads(raw or "{}")
        return data if isinstance(data, dict) else {}
    except (TypeError, ValueError):
        return {}


def _public_task(row: AgentAsyncTask, include_secret: bool = False) -> dict:
    result = _load_obj(row.result)
    data = {
        "task_id": row.id,
        "status": row.status,
        "conversation_id": row.conversation_id or "",
        "content": result.get("content") or "",
        "structured_output": result.get("structured_output"),
        "structured_error": result.get("structured_error") or "",
        "profile_id": row.profile_id or result.get("profile_id") or "",
        "error": row.error or "",
        "callback_url": row.callback_url or "",
        "callback_status": row.callback_status or "",
        "callback_error": row.callback_error or "",
        "callback_attempts": int(getattr(row, "callback_attempts", 0) or 0),
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "started_at": row.started_at.isoformat() if row.started_at else None,
        "finished_at": row.finished_at.isoformat() if row.finished_at else None,
    }
    if include_secret:
        data["callback_secret"] = row.callback_secret or ""
    return data


async def _validate_callback_url(
    session: AsyncSession, user, url: str
) -> str:
    text = str(url or "").strip()
    if not text:
        return ""
    if len(text) > 1000:
        raise ApiError("callback_url 过长（最多 1000 字符）")
    if not text.startswith(("http://", "https://")):
        raise ApiError("callback_url 必须以 http:// 或 https:// 开头")
    from app.services.access.security.url_policy import async_refresh_url_policy
    from app.services.agent.runtime.scope_bridge import ROOT  # noqa: F401
    from scope.common.net_guard import check_url

    await async_refresh_url_policy(
        {"session": session, "tenant_id": user.tenant_id}
    )
    allowed, reason = await check_url(text)
    if not allowed:
        raise ApiError(f"callback_url 未通过出站安全校验：{reason}")
    return text


async def async_submit_async_task(params: dict) -> dict:
    """提交异步 Agent 任务；返回 task 与后台执行 dispatch（幂等命中时 dispatch=None）。

    参数：session（bypass）/ api_key / data（AgentAsyncInvokeIn）
    """
    session: AsyncSession = params["session"]
    data: dict = params.get("data") or {}
    prepared = await _prepare_invoke(session, params.get("api_key") or "", data)
    user = prepared["user"]
    key_row = prepared["key_row"]
    idem = str(
        params.get("idempotency_key") or data.get("idempotency_key") or ""
    ).strip()[:120]
    if idem:
        existing = (
            await session.execute(
                select(AgentAsyncTask)
                .where(
                    AgentAsyncTask.user_id == user.id,
                    AgentAsyncTask.idempotency_key == idem,
                )
                .order_by(AgentAsyncTask.created_at.desc())
            )
        ).scalars().first()
        if existing is not None:
            return {"task": _public_task(existing), "dispatch": None}

    callback_url = await _validate_callback_url(
        session, user, str(data.get("callback_url") or "")
    )
    callback_secret = secrets.token_urlsafe(32) if callback_url else ""
    profile = prepared.get("profile")
    row = AgentAsyncTask(
        user_id=user.id,
        api_key_id=key_row.id,
        profile_id=(profile.get("id") if profile else "") or "",
        status="pending",
        input=prepared["text"],
        callback_url=callback_url,
        callback_secret=callback_secret,
        idempotency_key=idem,
    )
    session.add(row)
    await session.commit()
    await session.refresh(row)
    dispatch = {
        "task_id": row.id,
        "user_id": user.id,
        "tenant_id": user.tenant_id,
        "is_platform_admin": bool(user.is_platform_admin),
        "text": prepared["text"],
        "tools_enabled": bool(prepared.get("tools_enabled", False)),
        "toolkit_tool_filter": prepared.get("toolkit_tool_filter"),
        "model_override": prepared.get("model_override") or {},
        "enabled": bool(prepared.get("enabled")),
        "fields": prepared.get("fields") or [],
        "profile_id": (profile.get("id") if profile else "") or "",
        "conversation_id": prepared.get("conversation_id"),
        "callback_url": callback_url,
        "callback_secret": callback_secret,
    }
    return {"task": _public_task(row, include_secret=True), "dispatch": dispatch}


def _sign_callback_body(secret: str, body: bytes) -> str:
    digest = hmac.new(
        str(secret or "").encode("utf-8"), body, hashlib.sha256
    ).hexdigest()
    return f"sha256={digest}"


async def _send_callback(url: str, payload: dict, secret: str = "") -> None:
    """向外部回调地址发送任务结果（POST JSON + HMAC-SHA256 签名）。"""
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if secret:
        headers["X-MX-Signature"] = _sign_callback_body(secret, body)
    async with httpx.AsyncClient(timeout=10) as client:
        response = await client.post(url, content=body, headers=headers)
        response.raise_for_status()


async def _finish_task_callback(
    task_id: str, callback_url: str, payload: dict, secret: str = ""
) -> None:
    if not callback_url:
        return
    status = "failed"
    error = ""
    attempts = 0
    for attempt in range(1, _CALLBACK_MAX_ATTEMPTS + 1):
        attempts = attempt
        try:
            await _send_callback(callback_url, payload, secret)
            status = "sent"
            error = ""
            break
        except Exception as exc:  # noqa: BLE001
            error = str(exc)[:1000]
            if attempt < _CALLBACK_MAX_ATTEMPTS:
                backoff = _CALLBACK_BACKOFF_SECONDS[
                    min(attempt - 1, len(_CALLBACK_BACKOFF_SECONDS) - 1)
                ]
                await asyncio.sleep(backoff)
    async with AsyncSessionLocal() as session:
        row = await session.get(AgentAsyncTask, task_id)
        if row is None:
            return
        row.callback_status = status
        row.callback_error = error
        row.callback_attempts = attempts
        await session.commit()


async def run_async_task(params: dict) -> None:
    """后台执行异步调用任务（由 FastAPI BackgroundTasks / worker 调用）。"""
    task_id = str(params.get("task_id") or "")
    if not task_id:
        return
    tokens = set_context(params.get("tenant_id"), bool(params.get("is_platform_admin")))
    final_status = ""
    final_payload: dict = {}
    callback_url = str(params.get("callback_url") or "")
    callback_secret = str(params.get("callback_secret") or "")
    try:
        async with AsyncSessionLocal() as session:
            row = await session.get(AgentAsyncTask, task_id)
            if row is None or row.status == "cancelled":
                return
            row.status = "running"
            row.started_at = _now()
            await session.commit()
            user_id = str(params.get("user_id") or row.user_id)
            profile_id = str(params.get("profile_id") or "")
            conversation_id = params.get("conversation_id")
            if conversation_id:
                conv = await session.get(AgentConversation, conversation_id)
                if conv is None or conv.user_id != user_id:
                    raise ValueError("会话不存在")
                conv.profile_id = profile_id
                await session.commit()
            else:
                conv = AgentConversation(
                    user_id=user_id,
                    title=f"API 异步调用 · {str(params.get('text') or '')[:20]}",
                    origin="api",
                    profile_id=profile_id,
                    tenant_id=params.get("tenant_id"),
                )
                session.add(conv)
                await session.commit()
                await session.refresh(conv)
                conversation_id = conv.id
            row = await session.get(AgentAsyncTask, task_id)
            if row is None or row.status == "cancelled":
                return
            row.conversation_id = conversation_id
            await session.commit()
            prepared = {
                "user_id": user_id,
                "text": params.get("text") or "",
                "tools_enabled": bool(params.get("tools_enabled", False)),
                "model_override": params.get("model_override") or {},
                "enabled": bool(params.get("enabled", False)),
                "fields": params.get("fields") or [],
                "profile": {"id": profile_id} if profile_id else {},
            }
            turn_params = {
                "user_id": user_id,
                "conversation_id": conversation_id,
                "content": prepared["text"],
                "tools_enabled": prepared["tools_enabled"],
                "source": "api",
                "structured_output_enabled": prepared["enabled"],
                "structured_output_fields": prepared["fields"],
                "include_final_content": True,
            }
            if prepared["model_override"]:
                turn_params["llm_override"] = prepared["model_override"]
            if params.get("toolkit_tool_filter") is not None:
                turn_params["toolkit_tool_filter"] = params.get("toolkit_tool_filter")
            result = await async_run_turn(turn_params)
            payload = _result_payload(
                {
                    "profile": prepared["profile"],
                    "enabled": prepared["enabled"],
                },
                conversation_id,
                result,
            )
            row = await session.get(AgentAsyncTask, task_id)
            if row is None:
                return
            if row.status == "cancelled":
                return
            row.status = "succeeded"
            row.result = json.dumps(payload, ensure_ascii=False)
            row.error = ""
            row.finished_at = _now()
            await session.commit()
            final_status = "succeeded"
            final_payload = {
                "event": "agent.invoke.completed",
                "task_id": task_id,
                "status": "succeeded",
                "result": payload,
            }
    except Exception as exc:  # noqa: BLE001
        try:
            async with AsyncSessionLocal() as session:
                row = await session.get(AgentAsyncTask, task_id)
                if row is not None and row.status != "cancelled":
                    row.status = "failed"
                    row.error = str(exc)
                    row.finished_at = _now()
                    await session.commit()
                    final_status = "failed"
                    final_payload = {
                        "event": "agent.invoke.completed",
                        "task_id": task_id,
                        "status": "failed",
                        "error": str(exc),
                    }
        except Exception:  # noqa: BLE001
            pass
    finally:
        reset_context(tokens)
    if final_status and callback_url:
        await _finish_task_callback(task_id, callback_url, final_payload, callback_secret)


async def _resolve_task(
    session: AsyncSession, api_key: str, task_id: str
) -> tuple[AgentAsyncTask, object]:
    resolved = await async_resolve_api_key(
        {"session": session, "api_key": api_key}
    )
    if resolved is None:
        raise ApiError("API Key 无效或已撤销", code=401)
    _key_row, user = resolved
    row = await session.get(AgentAsyncTask, str(task_id or ""))
    if row is None or row.user_id != user.id:
        raise ApiError("任务不存在", code=404)
    return row, user


async def async_get_async_task(params: dict) -> dict:
    """按 API Key 查询任务状态与结果。参数：session / api_key / task_id"""
    session: AsyncSession = params["session"]
    row, _user = await _resolve_task(
        session, params.get("api_key") or "", params.get("task_id") or ""
    )
    return _public_task(row)


async def async_list_async_tasks(params: dict) -> list[dict]:
    """列出当前 Key 所属用户的最近异步任务。参数：session / api_key / limit"""
    session: AsyncSession = params["session"]
    resolved = await async_resolve_api_key(
        {"session": session, "api_key": params.get("api_key") or ""}
    )
    if resolved is None:
        raise ApiError("API Key 无效或已撤销", code=401)
    _key_row, user = resolved
    try:
        limit = max(1, min(int(params.get("limit") or 20), 100))
    except (TypeError, ValueError):
        limit = 20
    rows = (
        await session.execute(
            select(AgentAsyncTask)
            .where(AgentAsyncTask.user_id == user.id)
            .order_by(AgentAsyncTask.created_at.desc())
            .limit(limit)
        )
    ).scalars().all()
    return [_public_task(row) for row in rows]


async def async_cancel_async_task(params: dict) -> dict:
    """取消尚未结束的异步任务。参数：session / api_key / task_id"""
    session: AsyncSession = params["session"]
    row, _user = await _resolve_task(
        session, params.get("api_key") or "", params.get("task_id") or ""
    )
    if row.status in ("succeeded", "failed", "cancelled"):
        raise ApiError("任务已结束，不能取消", code=400)
    row.status = "cancelled"
    row.error = "已取消"
    row.finished_at = _now()
    await session.commit()
    await session.refresh(row)
    return _public_task(row)


async def async_list_my_async_tasks(params: dict) -> list[dict]:
    """当前登录用户查看自己的异步任务（前端页面用）。参数：session / user / limit"""
    session: AsyncSession = params["session"]
    user = params["user"]
    try:
        limit = max(1, min(int(params.get("limit") or 20), 100))
    except (TypeError, ValueError):
        limit = 20
    rows = (
        await session.execute(
            select(AgentAsyncTask)
            .where(AgentAsyncTask.user_id == user.id)
            .order_by(AgentAsyncTask.created_at.desc())
            .limit(limit)
        )
    ).scalars().all()
    return [_public_task(row) for row in rows]


async def async_get_my_async_task(params: dict) -> dict:
    """当前登录用户查看单个异步任务。参数：session / user / task_id"""
    session: AsyncSession = params["session"]
    user = params["user"]
    row = await session.get(AgentAsyncTask, str(params.get("task_id") or ""))
    if row is None or row.user_id != user.id:
        raise ApiError("任务不存在", code=404)
    return _public_task(row)


async def async_cancel_my_async_task(params: dict) -> dict:
    """当前登录用户取消自己的未结束任务。参数：session / user / task_id"""
    session: AsyncSession = params["session"]
    user = params["user"]
    row = await session.get(AgentAsyncTask, str(params.get("task_id") or ""))
    if row is None or row.user_id != user.id:
        raise ApiError("任务不存在", code=404)
    if row.status in ("succeeded", "failed", "cancelled"):
        raise ApiError("任务已结束，不能取消", code=400)
    row.status = "cancelled"
    row.error = "已取消"
    row.finished_at = _now()
    await session.commit()
    await session.refresh(row)
    return _public_task(row)


__all__ = [
    "async_submit_async_task",
    "run_async_task",
    "async_get_async_task",
    "async_list_async_tasks",
    "async_cancel_async_task",
    "async_list_my_async_tasks",
    "async_get_my_async_task",
    "async_cancel_my_async_task",
]
