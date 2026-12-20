# -*- coding: utf-8 -*-
"""独立持久化存储：SQLAlchemy Async Core，SQLite / PostgreSQL 通用。

不依赖原项目表结构，仅创建 ``rt_`` 前缀的运行时自有表。
"""

from __future__ import annotations

import json
import os
import time
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator, Dict, Iterable, List, Optional

from sqlalchemy import (
    Boolean,
    Column,
    Float,
    Integer,
    MetaData,
    String,
    Table,
    Text,
    UniqueConstraint,
    delete,
    insert,
    select,
    update,
)
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

metadata = MetaData()

tasks = Table(
    "rt_tasks", metadata,
    Column("id", String(64), primary_key=True),
    Column("user_id", String(128), index=True),
    Column("tenant_id", String(128), index=True),
    Column("agent_id", String(128), index=True),
    Column("session_id", String(128), index=True),
    Column("parent_task_id", String(64), index=True, nullable=True),
    Column("idempotency_key", String(256), index=True, nullable=True),
    Column("status", String(32), index=True),
    Column("objective", Text),
    Column("plan_json", Text),
    Column("context_json", Text),
    Column("progress", Float, default=0.0),
    Column("current_step", String(128), nullable=True),
    Column("result_json", Text, nullable=True),
    Column("error", Text, nullable=True),
    Column("agent_version", String(64), nullable=True),
    Column("meta_json", Text),
    Column("timeout_seconds", Float, nullable=True),
    Column("max_retries", Integer, nullable=True),
    Column("created_at", Float),
    Column("started_at", Float, nullable=True),
    Column("updated_at", Float),
    Column("finished_at", Float, nullable=True),
)

task_steps = Table(
    "rt_task_steps", metadata,
    Column("task_id", String(64), primary_key=True),
    Column("step_id", String(128), primary_key=True),
    Column("idx", Integer),
    Column("title", Text),
    Column("description", Text),
    Column("kind", String(32), default="agent"),
    Column("tool_name", String(128), nullable=True),
    Column("handler_name", String(128), nullable=True),
    Column("agent_name", String(128), nullable=True),
    Column("agent_version", String(64), nullable=True),
    Column("max_turns", Integer, nullable=True),
    Column("args_json", Text),
    Column("depends_on_json", Text),
    Column("status", String(32), index=True),
    Column("attempts", Integer, default=0),
    Column("max_retries", Integer, nullable=True),
    Column("timeout_seconds", Float, nullable=True),
    Column("idempotency_key", String(256), nullable=True),
    Column("result_json", Text, nullable=True),
    Column("error", Text, nullable=True),
    Column("started_at", Float, nullable=True),
    Column("finished_at", Float, nullable=True),
    Column("updated_at", Float),
)

task_logs = Table(
    "rt_task_logs", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("task_id", String(64), index=True),
    Column("step_id", String(128), nullable=True),
    Column("level", String(16)),
    Column("event_type", String(64)),
    Column("message", Text),
    Column("data_json", Text),
    Column("created_at", Float),
)

memories = Table(
    "rt_memories", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("user_id", String(128), index=True),
    Column("tenant_id", String(128), index=True),
    Column("agent_id", String(128), index=True),
    Column("session_id", String(128), index=True),
    Column("scope", String(32), index=True),
    Column("category", String(64), index=True),
    Column("key", String(256), nullable=True),
    Column("content", Text),
    Column("meta_json", Text),
    Column("created_at", Float),
    Column("updated_at", Float),
)

messages = Table(
    "rt_messages", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("session_id", String(128), index=True),
    Column("user_id", String(128), index=True),
    Column("tenant_id", String(128), index=True),
    Column("agent_id", String(128), index=True),
    Column("role", String(32)),
    Column("content", Text),
    Column("meta_json", Text),
    Column("created_at", Float),
)

scheduled_jobs = Table(
    "rt_scheduled_jobs", metadata,
    Column("id", String(64), primary_key=True),
    Column("name", String(256)),
    Column("user_id", String(128), index=True),
    Column("tenant_id", String(128), index=True),
    Column("agent_id", String(128), nullable=True),
    Column("trigger_type", String(32)),
    Column("schedule_json", Text),
    Column("condition_name", String(128), nullable=True),
    Column("identity_json", Text, nullable=True),
    Column("task_spec_json", Text),
    Column("enabled", Boolean, default=True),
    Column("next_run_at", Float, nullable=True),
    Column("last_run_at", Float, nullable=True),
    Column("retry_max", Integer, default=0),
    Column("retry_backoff", Float, default=1.0),
    Column("missed_policy", String(32), default="skip"),
    Column("created_at", Float),
    Column("updated_at", Float),
)

schedule_runs = Table(
    "rt_schedule_runs", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("job_id", String(64), index=True),
    Column("status", String(32)),
    Column("scheduled_at", Float),
    Column("started_at", Float, nullable=True),
    Column("finished_at", Float, nullable=True),
    Column("attempt", Integer, default=1),
    Column("task_id", String(64), nullable=True),
    Column("error", Text, nullable=True),
)

agent_versions = Table(
    "rt_agent_versions", metadata,
    Column("name", String(128), primary_key=True),
    Column("version", String(64), primary_key=True),
    Column("definition_json", Text),
    Column("active", Boolean, default=False),
    Column("created_at", Float),
)

skill_versions = Table(
    "rt_skill_versions", metadata,
    Column("name", String(128), primary_key=True),
    Column("version", String(64), primary_key=True),
    Column("content_json", Text),
    Column("active", Boolean, default=False),
    Column("created_at", Float),
)

peers = Table(
    "rt_peers", metadata,
    Column("peer_id", String(128), primary_key=True),
    Column("name", String(256)),
    Column("kind", String(32), default="local"),
    Column("endpoint", String(512), nullable=True),
    Column("config_json", Text),
    Column("enabled", Boolean, default=True),
    Column("created_at", Float),
    Column("updated_at", Float),
)

peer_messages = Table(
    "rt_peer_messages", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("message_id", String(64), unique=True),
    Column("from_agent", String(128)),
    Column("to_agent", String(128), index=True),
    Column("session_id", String(128), nullable=True),
    Column("task_id", String(64), nullable=True),
    Column("content_json", Text),
    Column("status", String(32), default="delivered"),
    Column("created_at", Float),
)

audit_logs = Table(
    "rt_audit_logs", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("user_id", String(128), index=True),
    Column("tenant_id", String(128), index=True),
    Column("agent_id", String(128), nullable=True),
    Column("session_id", String(128), nullable=True),
    Column("task_id", String(64), nullable=True),
    Column("tool_name", String(128)),
    Column("decision", String(32)),
    Column("reason", Text, nullable=True),
    Column("args_json", Text, nullable=True),
    Column("result_json", Text, nullable=True),
    Column("created_at", Float),
)

tool_idempotency = Table(
    "rt_tool_idempotency", metadata,
    Column("key", String(128), primary_key=True),
    Column("tool_name", String(128), index=True),
    Column("user_id", String(128)),
    Column("tenant_id", String(128)),
    Column("result_json", Text),
    Column("created_at", Float),
)

ai_executions = Table(
    "rt_ai_executions", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("run_id", String(64), index=True),
    Column("task_id", String(64), index=True, nullable=True),
    Column("step_id", String(128), index=True, nullable=True),
    Column("parent_task_id", String(64), nullable=True),
    Column("user_id", String(128), index=True),
    Column("tenant_id", String(128), index=True),
    Column("agent_name", String(128), index=True),
    Column("agent_version", String(64), nullable=True),
    Column("model", String(128), nullable=True),
    Column("provider", String(64), nullable=True),
    Column("call_type", String(32), default="react"),  # plan / react / summary
    Column("turn", Integer, default=0),
    Column("status", String(32), default="success"),
    Column("prompt_tokens", Integer, default=0),
    Column("completion_tokens", Integer, default=0),
    Column("total_tokens", Integer, default=0),
    Column("tokens_estimated", Boolean, default=False),
    Column("cost", Float, default=0.0),
    Column("currency", String(16), default="USD"),
    Column("tool_call_count", Integer, default=0),
    Column("tool_calls_json", Text, nullable=True),
    Column("request_preview", Text, nullable=True),
    Column("response_preview", Text, nullable=True),
    Column("error", Text, nullable=True),
    Column("duration_ms", Float, default=0.0),
    Column("created_at", Float),
)


def normalize_database_url(url: str) -> str:
    """支持外部数据库配置：统一转成 SQLAlchemy async URL。

    - ``sqlite:///path`` -> ``sqlite+aiosqlite:///path``
    - ``postgresql://`` / ``postgres://`` -> ``postgresql+asyncpg://``
    - 已是 async 驱动则原样返回
    """
    value = str(url or "").strip() or "sqlite:///scope_runtime.db"
    if value in (":memory:", "sqlite://"):
        return "sqlite+aiosqlite:///:memory:"
    if value.startswith("sqlite:///") and "+aiosqlite" not in value:
        return "sqlite+aiosqlite:///" + value[len("sqlite:///"):]
    if value.startswith("sqlite://") and "+aiosqlite" not in value:
        return "sqlite+aiosqlite:///" + value[len("sqlite://"):]
    if value.startswith("postgresql://") and "+asyncpg" not in value:
        return "postgresql+asyncpg://" + value[len("postgresql://"):]
    if value.startswith("postgres://"):
        return "postgresql+asyncpg://" + value[len("postgres://"):]
    return value


def _json_load(value: Any, default: Any = None) -> Any:
    if value is None:
        return default
    if isinstance(value, (dict, list)):
        return value
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return default


def _json_dump(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


class Store:
    """数据库访问层。"""

    def __init__(self, database_url: str = "sqlite:///scope_runtime.db", *, engine: AsyncEngine | None = None):
        self.url = normalize_database_url(database_url)
        self._engine = engine
        self._initialized = False

    @property
    def engine(self) -> AsyncEngine:
        if self._engine is None:
            kwargs: Dict[str, Any] = {"future": True}
            if self.url.startswith("sqlite"):
                kwargs["connect_args"] = {"check_same_thread": False}
                if ":memory:" not in self.url:
                    # 确保 SQLite 文件所在目录存在
                    path = self.url.split(":///", 1)[-1]
                    parent = os.path.dirname(os.path.abspath(path))
                    if parent:
                        os.makedirs(parent, exist_ok=True)
            self._engine = create_async_engine(self.url, **kwargs)
        return self._engine

    async def initialize(self) -> None:
        if self._initialized:
            return
        async with self.engine.begin() as conn:
            await conn.run_sync(metadata.create_all)
        self._initialized = True

    async def close(self) -> None:
        if self._engine is not None:
            await self._engine.dispose()
            self._engine = None
        self._initialized = False

    @asynccontextmanager
    async def begin(self) -> AsyncIterator[Any]:
        async with self.engine.begin() as conn:
            yield conn

    async def execute(self, stmt: Any, params: Dict[str, Any] | None = None) -> Any:
        async with self.engine.begin() as conn:
            result = await conn.execute(stmt, params or {})
            return result

    async def fetch_one(self, stmt: Any, params: Dict[str, Any] | None = None) -> Optional[Dict[str, Any]]:
        async with self.engine.connect() as conn:
            row = (await conn.execute(stmt, params or {})).mappings().first()
            return dict(row) if row else None

    async def fetch_all(self, stmt: Any, params: Dict[str, Any] | None = None) -> List[Dict[str, Any]]:
        async with self.engine.connect() as conn:
            rows = (await conn.execute(stmt, params or {})).mappings().all()
            return [dict(r) for r in rows]

    async def insert(self, table: Table, values: Dict[str, Any]) -> Any:
        async with self.engine.begin() as conn:
            return await conn.execute(insert(table).values(**values))

    async def update_rows(self, table: Table, where: Any, values: Dict[str, Any]) -> int:
        async with self.engine.begin() as conn:
            r = await conn.execute(update(table).where(where).values(**values))
            return int(r.rowcount or 0)

    async def delete_rows(self, table: Table, where: Any) -> int:
        async with self.engine.begin() as conn:
            r = await conn.execute(delete(table).where(where))
            return int(r.rowcount or 0)

    # ── 任务基础读写（供其他模块复用）────────────────────────────
    async def add_log(self, task_id: Optional[str], step_id: Optional[str], level: str,
                      event_type: str, message: str, data: Any = None) -> None:
        await self.insert(task_logs, {
            "task_id": task_id or "",
            "step_id": step_id,
            "level": level,
            "event_type": event_type,
            "message": message,
            "data_json": _json_dump(data) if data is not None else None,
            "created_at": time.time(),
        })

    async def add_audit(self, *, user_id: str, tenant_id: str, agent_id: str | None,
                        session_id: str | None, task_id: str | None, tool_name: str,
                        decision: str, reason: str | None = None,
                        args: Any = None, result: Any = None) -> int:
        r = await self.insert(audit_logs, {
            "user_id": user_id or "",
            "tenant_id": tenant_id or "",
            "agent_id": agent_id,
            "session_id": session_id,
            "task_id": task_id,
            "tool_name": tool_name,
            "decision": decision,
            "reason": reason,
            "args_json": _json_dump(args) if args is not None else None,
            "result_json": _json_dump(result) if result is not None else None,
            "created_at": time.time(),
        })
        return int(getattr(r, "inserted_primary_key", [0])[0] or 0)

    async def add_ai_execution(self, **values: Any) -> int:
        """记录一次模型（AI）调用：执行者、模型、token 消耗、费用、耗时与状态。"""
        row = {
            "run_id": values.get("run_id") or "",
            "task_id": values.get("task_id"),
            "step_id": values.get("step_id"),
            "parent_task_id": values.get("parent_task_id"),
            "user_id": values.get("user_id") or "",
            "tenant_id": values.get("tenant_id") or "",
            "agent_name": values.get("agent_name") or "",
            "agent_version": values.get("agent_version"),
            "model": values.get("model"),
            "provider": values.get("provider"),
            "call_type": values.get("call_type") or "react",
            "turn": int(values.get("turn") or 0),
            "status": values.get("status") or "success",
            "prompt_tokens": int(values.get("prompt_tokens") or 0),
            "completion_tokens": int(values.get("completion_tokens") or 0),
            "total_tokens": int(values.get("total_tokens") or 0),
            "tokens_estimated": bool(values.get("tokens_estimated", False)),
            "cost": float(values.get("cost") or 0.0),
            "currency": values.get("currency") or "USD",
            "tool_call_count": int(values.get("tool_call_count") or 0),
            "tool_calls_json": values.get("tool_calls_json"),
            "request_preview": values.get("request_preview"),
            "response_preview": values.get("response_preview"),
            "error": values.get("error"),
            "duration_ms": float(values.get("duration_ms") or 0.0),
            "created_at": values.get("created_at") or time.time(),
        }
        r = await self.insert(ai_executions, row)
        return int(getattr(r, "inserted_primary_key", [0])[0] or 0)


__all__ = [
    "Store", "metadata", "tasks", "task_steps", "task_logs", "memories",
    "messages", "scheduled_jobs", "schedule_runs", "agent_versions",
    "skill_versions", "peers", "peer_messages", "audit_logs", "ai_executions",
    "tool_idempotency",
    "normalize_database_url", "_json_load", "_json_dump",
]
