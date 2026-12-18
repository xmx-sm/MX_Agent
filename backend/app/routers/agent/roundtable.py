"""圆桌论坛路由：配置 CRUD、模型预设与接力对话流式接口。"""

import json

from fastapi import APIRouter, Depends
from fastapi.responses import StreamingResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.database import get_db
from app.core.deps import ApiError, CurrentUser, ok, require_permission
from app.models import AgentConversation, RoundtableConfig, User
from app.schemas import (
    ModelPresetIn,
    RoundtableConversationIn,
    RoundtableSaveIn,
    RoundtableStreamIn,
)
from app.services.agent.conversation import conversations as conv_service
from app.services.agent.collaboration import roundtable as rt_service
from app.services.agent.collaboration import model_preset as preset_service
from app.services.agent.runtime.stream_manager import (
    has_stream,
    resume_events,
    start_stream,
    stream_state,
)

router = APIRouter()

SSE_HEADERS = {
    "Cache-Control": "no-cache",
    "X-Accel-Buffering": "no",
    "Connection": "keep-alive",
}


@router.get("/roundtables")
async def roundtable_list(user: CurrentUser, db: AsyncSession = Depends(get_db)):
    return ok(await rt_service.async_list({"session": db, "user_id": user.id}))


@router.get("/roundtable")
async def roundtable_get(
    user: CurrentUser, roundtable_id: str = "", db: AsyncSession = Depends(get_db)
):
    return ok(
        await rt_service.async_get(
            {"session": db, "user_id": user.id, "roundtable_id": roundtable_id or None}
        )
    )


@router.post("/roundtable")
async def roundtable_save(
    body: RoundtableSaveIn, user: CurrentUser, db: AsyncSession = Depends(get_db)
):
    return ok(
        await rt_service.async_save(
            {"session": db, "user_id": user.id, "data": body.model_dump()}
        ),
        "圆桌论坛已保存",
    )


@router.delete("/roundtable")
async def roundtable_delete(
    user: CurrentUser, roundtable_id: str = "", db: AsyncSession = Depends(get_db)
):
    await rt_service.async_delete(
        {"session": db, "user_id": user.id, "roundtable_id": roundtable_id or None}
    )
    return ok(None, "已删除")


@router.post("/roundtable/conversation")
async def roundtable_conversation(
    body: RoundtableConversationIn, user: CurrentUser, db: AsyncSession = Depends(get_db)
):
    cfg = await rt_service.async_enabled(
        {"session": db, "user_id": user.id, "roundtable_id": body.roundtable_id}
    )
    if cfg is None:
        raise ApiError("圆桌论坛未启用或没有可用成员")
    return ok(
        await conv_service.async_create_conversation(
            {
                "session": db,
                "user_id": user.id,
                "title": str(body.title or cfg["name"])[:200],
                "origin": "roundtable",
                "roundtable_id": cfg["id"],
            }
        ),
        "圆桌会话已创建",
    )


@router.post("/roundtable/stream")
async def roundtable_stream(
    body: RoundtableStreamIn, user: User = Depends(require_permission("ai.use"))
):
    if not body.content.strip() and not body.attachment_ids:
        raise ApiError("消息内容或附件不能为空")
    if await has_stream({"conversation_id": body.conversation_id}):
        raise ApiError("该圆桌正在生成中，请使用续传或稍后重试", code=409)
    state, started = await start_stream(
        {
            "user_id": user.id,
            "conversation_id": body.conversation_id,
            "content": body.content,
            "attachment_ids": body.attachment_ids,
            "kind": "roundtable",
            "mode": body.mode,
            "max_rounds": body.max_rounds,
        }
    )
    if not started:
        raise ApiError("该圆桌正在生成中，请使用断线续传", code=409)
    return StreamingResponse(
        stream_state({"state": state}), media_type="text/event-stream", headers=SSE_HEADERS
    )


@router.post("/roundtable/continue/{conversation_id}")
async def roundtable_continue(
    conversation_id: str,
    user: User = Depends(require_permission("ai.use")),
    db: AsyncSession = Depends(get_db),
):
    """分步模式下推进下一轮，或中断后继续接力。"""
    conv = (
        await db.execute(
            select(AgentConversation).where(
                AgentConversation.id == conversation_id,
                AgentConversation.user_id == user.id,
                AgentConversation.origin == "roundtable",
            )
        )
    ).scalar_one_or_none()
    if conv is None:
        raise ApiError("圆桌会话不存在", code=404)
    if await has_stream({"conversation_id": conversation_id}):
        raise ApiError("该圆桌正在生成中，请使用续传", code=409)
    state, started = await start_stream(
        {
            "user_id": user.id,
            "conversation_id": conversation_id,
            "content": "",
            "attachment_ids": [],
            "kind": "roundtable",
            "mode": "auto",
        }
    )
    if not started:
        raise ApiError("该圆桌正在生成中，请使用断线续传", code=409)
    return StreamingResponse(
        stream_state({"state": state}), media_type="text/event-stream", headers=SSE_HEADERS
    )


@router.get("/roundtable/resume/{conversation_id}")
async def roundtable_resume(
    conversation_id: str, user: User = Depends(require_permission("ai.use"))
):
    return StreamingResponse(
        resume_events({"user_id": user.id, "conversation_id": conversation_id}),
        media_type="text/event-stream",
        headers=SSE_HEADERS,
    )


@router.post("/roundtable/finish/{conversation_id}")
async def roundtable_finish(
    conversation_id: str,
    user: User = Depends(require_permission("ai.use")),
    db: AsyncSession = Depends(get_db),
):
    """结束讨论并进入主持人汇总（用于无限轮数 / 顺序接力的手动收尾）。"""
    conv = (
        await db.execute(
            select(AgentConversation).where(
                AgentConversation.id == conversation_id,
                AgentConversation.user_id == user.id,
                AgentConversation.origin == "roundtable",
            )
        )
    ).scalar_one_or_none()
    if conv is None:
        raise ApiError("圆桌会话不存在", code=404)
    try:
        state = json.loads(conv.roundtable_state or "{}")
    except (ValueError, TypeError):
        state = {}
    if not state.get("phase"):
        raise ApiError("圆桌尚未开始")
    if state.get("phase") == "done":
        raise ApiError("本场圆桌已结束")
    state["phase"] = "summarizing"
    conv.roundtable_state = json.dumps(state, ensure_ascii=False)
    await db.commit()
    # 若已有进行中的生成任务，它会在下一轮读取到新 phase 后自动汇总；否则即时起一条汇总流。
    if await has_stream({"conversation_id": conversation_id}):
        return ok({"summarizing": True, "running": True}, "已请求收尾，进行中的生成将自动进入汇总")
    sstate, started = await start_stream(
        {
            "user_id": user.id,
            "conversation_id": conversation_id,
            "content": "",
            "attachment_ids": [],
            "kind": "roundtable",
            "mode": "auto",
        }
    )
    if not started:
        return ok({"summarizing": True, "running": True}, "已请求收尾")
    return StreamingResponse(
        stream_state({"state": sstate}), media_type="text/event-stream", headers=SSE_HEADERS
    )


# ==================== 可复用模型预设 ====================


@router.get("/model-presets")
async def model_presets_list(user: CurrentUser, db: AsyncSession = Depends(get_db)):
    return ok(await preset_service.async_list({"session": db, "user_id": user.id}))


@router.post("/model-preset")
async def model_preset_save(
    body: ModelPresetIn, user: CurrentUser, db: AsyncSession = Depends(get_db)
):
    return ok(
        await preset_service.async_save(
            {"session": db, "user_id": user.id, "data": body.model_dump()}
        ),
        "预设已保存",
    )


@router.delete("/model-preset")
async def model_preset_delete(
    user: CurrentUser, preset_id: str = "", db: AsyncSession = Depends(get_db)
):
    await preset_service.async_delete(
        {"session": db, "user_id": user.id, "preset_id": preset_id or None}
    )
    return ok(None, "已删除")


@router.get("/roundtable/sessions")
async def roundtable_sessions(
    user: CurrentUser, roundtable_id: str = "", db: AsyncSession = Depends(get_db)
):
    if not roundtable_id:
        return ok([])
    return ok(await rt_service.async_sessions(
        {"session": db, "user_id": user.id, "roundtable_id": roundtable_id}
    ))


@router.post("/roundtable/start/{conversation_id}")
async def roundtable_start(
    conversation_id: str,
    user: User = Depends(require_permission("ai.use")),
    db: AsyncSession = Depends(get_db),
):
    """自动开始：由主持人以圆桌议题开场并按接力方式自动推进（无需手输议题）。"""
    if await has_stream({"conversation_id": conversation_id}):
        raise ApiError("该圆桌正在生成中，请使用续传", code=409)
    conv = (
        await db.execute(
            select(AgentConversation).where(
                AgentConversation.id == conversation_id,
                AgentConversation.user_id == user.id,
                AgentConversation.origin == "roundtable",
            )
        )
    ).scalar_one_or_none()
    if conv is None:
        raise ApiError("圆桌会话不存在", code=404)
    cfg = await db.get(RoundtableConfig, conv.roundtable_id)
    if cfg is None or not cfg.enabled:
        raise ApiError("圆桌论坛未启用")
    topic = (cfg.description or cfg.name).strip() or "自由讨论"
    if (cfg.relay or "mention") == "order":
        opening = f"【圆桌·自动开始】议题：{topic}。请主持人开场介绍议题与目标，随后按既定顺序接力讨论。"
    else:
        opening = (
            f"【圆桌·自动开始】议题：{topic}。请主持人开场明确议题与目标，"
            "并点名第一位成员开始讨论。"
        )
    state, started = await start_stream(
        {
            "user_id": user.id,
            "conversation_id": conversation_id,
            "content": opening,
            "attachment_ids": [],
            "kind": "roundtable",
            "mode": "auto",
            "auto_start": True,
        }
    )
    if not started:
        raise ApiError("该圆桌正在生成中，请使用断线续传", code=409)
    return StreamingResponse(
        stream_state({"state": state}), media_type="text/event-stream", headers=SSE_HEADERS
    )

