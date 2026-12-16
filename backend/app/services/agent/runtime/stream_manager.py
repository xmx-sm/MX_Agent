"""SSE 生成任务托管：Redis Stream 跨 worker 共享 + 断线重放。

多 worker / 多实例下，生成态与事件缓冲落在 Redis，任意 worker 都能续传；
Redis 不可用时回退进程内（仅供单 worker 开发）。四函数签名保持不变：
has_stream / start_stream / stream_state / resume_events。
"""

from __future__ import annotations

import asyncio
import json
import uuid
from dataclasses import dataclass, field
from typing import AsyncGenerator

from app.services.agent.conversation.chat import async_stream_chat
from app.utils.redis_util import async_get_redis_client
from app.utils.runtime_config import async_get_runtime_config
from app.utils.runtime_limits import acquire_runtime_slot, release_runtime_slot

_DONE_EVENTS = ("event: done", "event: error", "event: roundtable_done")


def _error(message: str) -> str:
    return f"event: error\ndata: {json.dumps({'error': message}, ensure_ascii=False)}\n\n"


def _is_terminal(event: str) -> bool:
    return any(marker in event for marker in _DONE_EVENTS)


def _generator(state: "_State"):
    if state.kind == "roundtable":
        from app.services.agent.collaboration.roundtable_flow import async_stream_roundtable

        return async_stream_roundtable(
            {
                "user_id": state.user_id,
                "conversation_id": state.conversation_id,
                "content": state.content,
                "attachment_ids": state.attachment_ids,
                "mode": state.mode,
                "max_rounds": state.max_rounds,
                "auto_start": state.auto_start,
            }
        )
    return async_stream_chat(
        {
            "user_id": state.user_id,
            "conversation_id": state.conversation_id,
            "content": state.content,
            "attachment_ids": state.attachment_ids,
            "profile_id": state.profile_id,
        }
    )


@dataclass
class _State:
    conversation_id: str
    user_id: str
    content: str = ""
    attachment_ids: list[str] = field(default_factory=list)
    profile_id: str | None = None
    kind: str = "chat"
    mode: str = "auto"
    max_rounds: int | None = None
    auto_start: bool = False
    retention_seconds: int = 600
    max_duration_seconds: int = 900
    max_event_count: int = 20000
    # 进程内回退用
    events: list[str] = field(default_factory=list)
    done: bool = False
    task: asyncio.Task | None = None
    buffered_bytes: int = 0
    max_buffer_bytes: int = 2 * 1024 * 1024
    # 跨 worker 续传游标（Redis Stream id）
    cursor: str = "0-0"


def _meta_key(cid: str) -> str:
    return f"rt:meta:{cid}"


def _run_key(cid: str) -> str:
    return f"rt:run:{cid}"


def _ev_key(cid: str) -> str:
    return f"rt:ev:{cid}"


def _done_key(cid: str) -> str:
    return f"rt:done:{cid}"


async def _build_state(params: dict) -> _State:
    config = await async_get_runtime_config()
    return _State(
        conversation_id=params["conversation_id"],
        user_id=params["user_id"],
        content=params.get("content") or "",
        attachment_ids=params.get("attachment_ids") or [],
        profile_id=params.get("profile_id"),
        kind=str(params.get("kind") or "chat"),
        mode=str(params.get("mode") or "auto"),
        max_rounds=params.get("max_rounds"),
        auto_start=bool(params.get("auto_start")),
        retention_seconds=max(30, int(config.get("runtime.stream_retention_seconds", 600))),
        max_duration_seconds=max(60, int(config.get("runtime.stream_max_duration_seconds", 900))),
        max_event_count=max(1000, int(config.get("runtime.stream_event_maxlen", 20000))),
    )


# ==================== Redis 后端 ====================


async def _redis_consume(state: _State, redis, token: str) -> None:
    ev_key = _ev_key(state.conversation_id)
    async for event in _generator(state):
        await redis.xadd(ev_key, {"e": event}, maxlen=state.max_event_count, approximate=True)
        await redis.expire(ev_key, state.retention_seconds)
        if _is_terminal(event):
            break


async def _redis_run(state: _State, redis, token: str) -> None:
    cid = state.conversation_id
    try:
        await asyncio.wait_for(_redis_consume(state, redis, token), timeout=state.max_duration_seconds)
    except asyncio.TimeoutError:
        await redis.xadd(_ev_key(cid), {"e": _error("AI 生成超时，任务已结束")})
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001
        await redis.xadd(_ev_key(cid), {"e": _error(f"生成中断：{exc}")})
    finally:
        # 先写终止标记再删运行锁：保留事件供续传，但释放锁让本会话可发起下一条消息。
        await redis.set(_done_key(cid), "1", ex=state.retention_seconds)
        await redis.delete(_run_key(cid))
        release_runtime_slot("ai_stream")


async def _redis_read(state: _State, redis) -> AsyncGenerator[str, None]:
    ev_key = _ev_key(state.conversation_id)
    cursor = state.cursor
    while True:
        resp = await redis.xread({ev_key: cursor}, count=200, block=1000)
        if resp:
            for _key, entries in resp:
                for entry_id, fields in entries:
                    cursor = entry_id
                    event = fields.get("e")
                    if event:
                        yield event
        state.cursor = cursor
        if await redis.get(_done_key(state.conversation_id)):
            drained = await redis.xrange(ev_key, min=f"({cursor}", max="+")
            if not drained:
                break
            for entry_id, fields in drained:
                cursor = entry_id
                event = fields.get("e")
                if event:
                    yield event
            state.cursor = cursor
            break


async def _redis_start(params: dict, redis) -> tuple[_State, bool]:
    state = await _build_state(params)
    cid = state.conversation_id
    await acquire_runtime_slot("ai_stream", "runtime.ai_max_concurrent_streams", 8, "AI 对话繁忙，请稍后重试")
    token = uuid.uuid4().hex
    claimed = await redis.set(
        _run_key(cid), token, nx=True, px=(state.max_duration_seconds + 60) * 1000
    )
    if not claimed:
        release_runtime_slot("ai_stream")
        return state, False
    await redis.set(
        _meta_key(cid),
        json.dumps({"user_id": state.user_id, "kind": state.kind}, ensure_ascii=False),
        ex=state.retention_seconds,
    )
    await redis.delete(_done_key(cid))
    await redis.delete(_ev_key(cid))
    state.task = asyncio.create_task(_redis_run(state, redis, token))
    return state, True


async def _redis_has(cid: str, redis) -> bool:
    if await redis.get(_done_key(cid)):
        return False
    return bool(await redis.exists(_run_key(cid)))


async def _redis_resume(user_id: str, cid: str, redis) -> AsyncGenerator[str, None]:
    raw = await redis.get(_meta_key(cid))
    if not raw:
        yield _error("没有可续传的生成任务")
        return
    try:
        meta = json.loads(raw)
    except (ValueError, TypeError):
        meta = {}
    if meta.get("user_id") != user_id:
        yield _error("没有可续传的生成任务")
        return
    state = _State(conversation_id=cid, user_id=user_id)
    async for event in _redis_read(state, redis):
        yield event


# ==================== 进程内回退（单 worker 开发） ====================

_states: dict[str, _State] = {}
_lock = asyncio.Lock()


def _append_event(state: _State, event: str, terminal: bool = False) -> bool:
    """追加事件；非终止事件超缓冲上限时结束本次生成（进程内回退）。"""
    size = len(event.encode("utf-8"))
    if not terminal and state.buffered_bytes + size > state.max_buffer_bytes:
        stopped = _error("生成内容超过续传缓冲上限，请从消息列表查看已保存内容")
        state.events.append(stopped)
        state.buffered_bytes += len(stopped.encode("utf-8"))
        state.done = True
        return False
    state.events.append(event)
    state.buffered_bytes += size
    if terminal:
        state.done = True
    return True


async def _local_consume(state: _State) -> None:
    async for event in _generator(state):
        if not _append_event(state, event, terminal=_is_terminal(event)):
            return
        if state.done:
            return


async def _local_run(state: _State) -> None:
    try:
        await asyncio.wait_for(_local_consume(state), timeout=state.max_duration_seconds)
    except asyncio.TimeoutError:
        _append_event(state, _error("AI 生成超时，任务已结束"), terminal=True)
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001
        _append_event(state, _error(f"生成中断：{exc}"), terminal=True)
    finally:
        state.done = True
        release_runtime_slot("ai_stream")
        asyncio.create_task(_local_cleanup(state.conversation_id, state))


async def _local_cleanup(cid: str, state: _State) -> None:
    await asyncio.sleep(state.retention_seconds)
    if _states.get(cid) is state and state.done:
        _states.pop(cid, None)


async def _local_start(params: dict) -> tuple[_State, bool]:
    state = await _build_state(params)
    await acquire_runtime_slot("ai_stream", "runtime.ai_max_concurrent_streams", 8, "AI 对话繁忙，请稍后重试")
    async with _lock:
        current = _states.get(state.conversation_id)
        if current is not None and not current.done:
            release_runtime_slot("ai_stream")
            return current, False
        _states[state.conversation_id] = state
        try:
            state.task = asyncio.create_task(_local_run(state))
        except Exception:
            _states.pop(state.conversation_id, None)
            release_runtime_slot("ai_stream")
            raise
        return state, True


async def _local_iter(state: _State) -> AsyncGenerator[str, None]:
    index = 0
    while True:
        while index < len(state.events):
            yield state.events[index]
            index += 1
        if state.done and index >= len(state.events):
            break
        await asyncio.sleep(0.05)


# ==================== 公共接口（签名不变） ====================


async def start_stream(params: dict) -> tuple[_State, bool]:
    redis = await async_get_redis_client()
    if redis is not None:
        return await _redis_start(params, redis)
    return await _local_start(params)


async def stream_state(params: dict) -> AsyncGenerator[str, None]:
    state: _State = params["state"]
    redis = await async_get_redis_client()
    if redis is not None:
        async for event in _redis_read(state, redis):
            yield event
        return
    async for event in _local_iter(state):
        yield event


async def resume_events(params: dict) -> AsyncGenerator[str, None]:
    redis = await async_get_redis_client()
    if redis is not None:
        async for event in _redis_resume(params["user_id"], params["conversation_id"], redis):
            yield event
        return
    state = _states.get(params["conversation_id"])
    if state is None or state.user_id != params["user_id"]:
        yield _error("没有可续传的生成任务")
        return
    async for event in _local_iter(state):
        yield event


async def has_stream(params: dict) -> bool:
    cid = params["conversation_id"]
    redis = await async_get_redis_client()
    if redis is not None:
        return await _redis_has(cid, redis)
    state = _states.get(cid)
    return state is not None and not state.done


__all__ = ["has_stream", "resume_events", "start_stream", "stream_state"]