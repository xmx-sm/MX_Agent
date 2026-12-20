# -*- coding: utf-8 -*-
"""任务管理与中断恢复：持久化、暂停/取消、崩溃恢复、重试、超时、幂等、并发。"""

from __future__ import annotations

import asyncio
import json
import random
import time
import uuid
from typing import Any, Callable, Dict, List, Optional

from sqlalchemy import and_, select, update

from .agent_engine import AgentDefinition, _EngineFailure
from .errors import (
    ConfigError, PermissionDenied, StepTimeoutError, TaskNotFound, TaskStateError,
    TaskTimeoutError, ToolExecutionError, ToolNotFound,
)
from .security import Identity, mask_value
from .store import Store, _json_dump, _json_load, task_logs, task_steps, tasks

TERMINAL_STATUSES = {"completed", "failed", "cancelled"}
ACTIVE_STATUSES = {"pending", "queued", "running", "paused", "interrupted"}


class _StepFailed(Exception):
    def __init__(self, step_id: str, message: str, error_type: str = "step_failed"):
        super().__init__(message)
        self.step_id = step_id
        self.message = message
        self.error_type = error_type


class TaskManager:
    def __init__(self, runtime: Any):
        self.runtime = runtime
        self.store: Store = runtime.store
        self.config = runtime.config
        self._workers: Dict[str, asyncio.Task] = {}
        self._stop_flags: Dict[str, str] = {}
        self._semaphore = asyncio.Semaphore(max(1, int(self.config.max_concurrency)))
        self._task_semaphores: Dict[str, asyncio.Semaphore] = {}
        self._custom_handlers: Dict[str, Callable[..., Any]] = {}

    # ── 序列化辅助 ────────────────────────────────────────────
    @staticmethod
    def _decode_task(row: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        if row is None:
            return None
        row = dict(row)
        row["plan"] = _json_load(row.pop("plan_json", None), [])
        row["context"] = _json_load(row.pop("context_json", None), {})
        row["result"] = _json_load(row.pop("result_json", None), None)
        row["meta"] = _json_load(row.pop("meta_json", None), {})
        return row

    @staticmethod
    def _decode_step(row: Dict[str, Any]) -> Dict[str, Any]:
        row = dict(row)
        row["args"] = _json_load(row.pop("args_json", None), {})
        row["depends_on"] = _json_load(row.pop("depends_on_json", None), [])
        row["result"] = _json_load(row.pop("result_json", None), None)
        row["handler"] = row.pop("handler_name", None)
        row["agent"] = row.pop("agent_name", None)
        row["agent_version"] = row.pop("agent_version", None)
        row["max_turns"] = row.pop("max_turns", None)
        return row

    @staticmethod
    def _encode_step(step: Dict[str, Any], task_id: str, idx: int, now: float) -> Dict[str, Any]:
        return {
            "task_id": task_id,
            "step_id": str(step.get("id") or f"step_{idx}"),
            "idx": idx,
            "title": str(step.get("title") or step.get("description") or "")[:500],
            "description": str(step.get("description") or step.get("title") or ""),
            "kind": str(step.get("kind") or ("tool" if step.get("tool") else "agent")),
            "tool_name": step.get("tool"),
            "handler_name": step.get("handler") or step.get("callable"),
            "agent_name": step.get("agent"),
            "agent_version": step.get("agent_version"),
            "max_turns": step.get("max_turns"),
            "args_json": _json_dump(step.get("args") or {}),
            "depends_on_json": _json_dump(step.get("depends_on") or []),
            "status": str(step.get("status") or "pending"),
            "attempts": int(step.get("attempts") or 0),
            "max_retries": step.get("max_retries"),
            "timeout_seconds": step.get("timeout_seconds"),
            "idempotency_key": step.get("idempotency_key"),
            "result_json": _json_dump(step.get("result")) if step.get("result") is not None else None,
            "error": step.get("error"),
            "started_at": step.get("started_at"),
            "finished_at": step.get("finished_at"),
            "updated_at": now,
        }

    # ── 创建 / 查询 ──────────────────────────────────────────
    async def create_task(self, identity: Identity, objective: str, *,
                          plan: List[Dict[str, Any]] | None = None,
                          session_id: str | None = None,
                          agent_id: str | None = None,
                          agent_version: str | None = None,
                          idempotency_key: str | None = None,
                          timeout_seconds: float | None = None,
                          max_retries: int | None = None,
                          parent_task_id: str | None = None,
                          context: Dict[str, Any] | None = None,
                          meta: Dict[str, Any] | None = None,
                          task_id: str | None = None) -> Dict[str, Any]:
        if identity is None:
            raise PermissionDenied("创建任务需要外部身份")
        if not str(objective or "").strip():
            raise ConfigError("任务目标不能为空")
        if idempotency_key:
            existing = await self.store.fetch_one(select(tasks).where(and_(
                tasks.c.user_id == identity.user_id,
                tasks.c.tenant_id == identity.tenant_id,
                tasks.c.idempotency_key == idempotency_key,
            )))
            if existing:
                result = await self.get_task(existing["id"], identity=identity)
                result["idempotent_replay"] = True
                return result
        resolved_plan = list(plan or [])
        if not resolved_plan:
            resolved_plan = [{
                "id": "step_1", "title": (objective[:80] or "任务"),
                "description": objective, "kind": "agent",
            }]
        tid = task_id or uuid.uuid4().hex
        now = time.time()
        meta = dict(meta or {})
        meta["identity"] = identity.to_dict()
        meta.setdefault("agent", agent_id or identity.agent_id or "default")
        if agent_version:
            meta["agent_version"] = agent_version
        row = {
            "id": tid,
            "user_id": identity.user_id,
            "tenant_id": identity.tenant_id,
            "agent_id": agent_id or identity.agent_id or "",
            "session_id": session_id or identity.session_id or "",
            "parent_task_id": parent_task_id,
            "idempotency_key": idempotency_key,
            "status": "pending",
            "objective": str(objective),
            "plan_json": _json_dump(resolved_plan),
            "context_json": _json_dump(context or {}),
            "progress": 0.0,
            "current_step": None,
            "result_json": None,
            "error": None,
            "agent_version": agent_version,
            "meta_json": _json_dump(meta),
            "timeout_seconds": timeout_seconds,
            "max_retries": max_retries,
            "created_at": now,
            "started_at": None,
            "updated_at": now,
            "finished_at": None,
        }
        async with self.store.begin() as conn:
            await conn.execute(tasks.insert().values(**row))
            for idx, step in enumerate(resolved_plan, 1):
                await conn.execute(task_steps.insert().values(
                    **self._encode_step(step, tid, idx, now)))
        await self.store.add_log(tid, None, "info", "task_created", "任务已创建",
                                 {"objective": objective})
        return await self.get_task(tid, identity=identity)

    async def get_task(self, task_id: str, identity: Identity | None = None, *,
                       include_logs: bool = False) -> Dict[str, Any]:
        row = await self.store.fetch_one(select(tasks).where(tasks.c.id == str(task_id)))
        if row is None:
            raise TaskNotFound(f"任务不存在: {task_id}")
        if identity is not None:
            if row["user_id"] != identity.user_id or row["tenant_id"] != identity.tenant_id:
                raise TaskNotFound(f"任务不存在: {task_id}")
        task = self._decode_task(row)
        step_rows = await self.store.fetch_all(
            select(task_steps).where(task_steps.c.task_id == str(task_id))
            .order_by(task_steps.c.idx))
        task["steps"] = [self._decode_step(r) for r in step_rows]
        total = len(step_rows)
        done = sum(1 for r in step_rows if r["status"] == "completed")
        task["progress"] = round(done / total, 5) if total else 0.0
        if include_logs:
            logs = await self.store.fetch_all(
                select(task_logs).where(task_logs.c.task_id == str(task_id))
                .order_by(task_logs.c.id))
            task["logs"] = [{
                "id": l["id"], "step_id": l["step_id"], "level": l["level"],
                "event_type": l["event_type"], "message": l["message"],
                "data": _json_load(l.get("data_json"), None), "created_at": l["created_at"],
            } for l in logs]
        return task

    async def status(self, task_id: str, identity: Identity | None = None) -> Dict[str, Any]:
        task = await self.get_task(task_id, identity=identity)
        return {
            "task_id": task["id"], "status": task["status"],
            "progress": task["progress"], "current_step": task["current_step"],
            "error": task["error"], "result": task["result"],
            "steps": [{
                "id": s["step_id"], "title": s["title"], "status": s["status"],
                "attempts": s["attempts"], "error": s["error"],
            } for s in task["steps"]],
            "updated_at": task["updated_at"],
        }

    async def list_tasks(self, identity: Identity, *, status: str | None = None,
                         limit: int = 50) -> List[Dict[str, Any]]:
        conds = [tasks.c.user_id == identity.user_id,
                 tasks.c.tenant_id == identity.tenant_id]
        if status:
            conds.append(tasks.c.status == status)
        rows = await self.store.fetch_all(
            select(tasks).where(and_(*conds)).order_by(tasks.c.created_at.desc())
            .limit(max(1, int(limit))))
        return [self._decode_task(r) for r in rows]

    # ── 执行控制 ─────────────────────────────────────────────
    async def start_task(self, task_id: str, identity: Identity | None = None, *,
                         wait: bool = False, timeout: float | None = None) -> Dict[str, Any]:
        task = await self.get_task(task_id, identity=identity)
        if task["status"] == "completed":
            return await self.get_task(task_id, identity=identity)
        existing = self._workers.get(str(task_id))
        if existing is None or existing.done():
            worker = asyncio.create_task(self._run_task(str(task_id)))
            self._workers[str(task_id)] = worker
        if wait:
            await self.wait_task(str(task_id), timeout=timeout)
        return await self.get_task(task_id, identity=identity)

    async def execute_task(self, identity: Identity, objective: str, *,
                           plan: List[Dict[str, Any]] | None = None,
                           wait: bool = True, timeout: float | None = None,
                           **kwargs: Any) -> Dict[str, Any]:
        task = await self.create_task(identity, objective, plan=plan, **kwargs)
        if task.get("idempotent_replay"):
            return task
        if wait:
            await self.start_task(task["id"], identity=identity, wait=True, timeout=timeout)
            return await self.get_task(task["id"], identity=identity)
        await self.start_task(task["id"], identity=identity, wait=False)
        return await self.get_task(task["id"], identity=identity)

    async def wait_task(self, task_id: str, timeout: float | None = None) -> Dict[str, Any]:
        worker = self._workers.get(str(task_id))
        if worker is not None:
            try:
                await asyncio.wait_for(asyncio.shield(worker), timeout=timeout)
            except asyncio.TimeoutError:
                pass
            except asyncio.CancelledError:
                pass
        return await self.get_task(str(task_id))

    async def pause_task(self, task_id: str, identity: Identity | None = None) -> Dict[str, Any]:
        task = await self.get_task(task_id, identity=identity)
        if task["status"] in TERMINAL_STATUSES:
            raise TaskStateError(f"任务已结束，无法暂停: {task['status']}")
        tid = str(task_id)
        worker = self._workers.get(tid)
        if worker is not None and not worker.done():
            self._stop_flags[tid] = "pause"
            worker.cancel()
            try:
                await asyncio.gather(worker, return_exceptions=True)
            except asyncio.CancelledError:
                pass
        else:
            now = time.time()
            await self._set_task(tid, status="paused", updated_at=now)
            await self.store.add_log(tid, None, "info", "task_paused", "任务已暂停")
        return await self.get_task(tid, identity=identity)

    async def cancel_task(self, task_id: str, identity: Identity | None = None) -> Dict[str, Any]:
        task = await self.get_task(task_id, identity=identity)
        tid = str(task_id)
        if task["status"] in ("cancelled", "completed"):
            return task
        worker = self._workers.get(tid)
        if worker is not None and not worker.done():
            self._stop_flags[tid] = "cancel"
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)
        # 级联取消子任务，停止相关执行
        children = await self.store.fetch_all(select(tasks).where(
            tasks.c.parent_task_id == tid))
        for child in children:
            if child["status"] not in TERMINAL_STATUSES:
                try:
                    await self.cancel_task(child["id"], identity=None)
                except Exception:
                    pass
        now = time.time()
        await self._set_task(tid, status="cancelled", error="用户取消", finished_at=now, updated_at=now)
        await self.store.add_log(tid, None, "info", "task_cancelled", "任务已取消")
        return await self.get_task(tid, identity=identity)

    async def _set_task(self, task_id: str, **values: Any) -> None:
        await self.store.update_rows(tasks, tasks.c.id == str(task_id), values)

    async def _set_step(self, task_id: str, step_id: str, **values: Any) -> None:
        values["updated_at"] = time.time()
        await self.store.update_rows(task_steps, and_(
            task_steps.c.task_id == str(task_id),
            task_steps.c.step_id == str(step_id)), values)

    # ── 恢复 / 重试 ─────────────────────────────────────────
    async def recover_tasks(self, *, auto_resume: bool | None = None) -> List[str]:
        """服务启动时调用：恢复崩溃/重启遗留任务。

        将所有 running/queued 任务标记为 interrupted，运行中的步骤回退为 pending，
        按配置自动恢复（从上次成功步骤继续）。
        """
        auto = self.config.auto_resume if auto_resume is None else bool(auto_resume)
        rows = await self.store.fetch_all(select(tasks).where(
            tasks.c.status.in_(["running", "queued", "interrupted"])))
        recovered: List[str] = []
        now = time.time()
        for row in rows:
            tid = row["id"]
            step_rows = await self.store.fetch_all(select(task_steps).where(and_(
                task_steps.c.task_id == tid, task_steps.c.status == "running")))
            for step in step_rows:
                await self._set_step(tid, step["step_id"], status="pending")
            await self._set_task(tid, status="interrupted", current_step=None, updated_at=now)
            await self.store.add_log(tid, None, "warning", "task_recovered",
                                     "检测到中断任务，已回退未完成步骤")
            recovered.append(tid)
        if auto:
            for row in rows:
                identity = self._identity_from_row(row)
                if identity is None:
                    continue
                try:
                    await self.resume_task(row["id"], identity=identity)
                except Exception:
                    pass
        return recovered

    async def resume_task(self, task_id: str, identity: Identity | None = None) -> Dict[str, Any]:
        """恢复任务：从上次成功步骤继续；恢复时重新校验权限并还原上下文。"""
        task = await self.get_task(task_id)
        if identity is not None:
            if task["user_id"] != identity.user_id or task["tenant_id"] != identity.tenant_id:
                raise TaskNotFound(f"任务不存在: {task_id}")
        else:
            identity = Identity.create(task["meta"].get("identity") or {}) \
                if task["meta"].get("identity") else None
        if identity is None:
            raise PermissionDenied("恢复任务缺少身份上下文")
        if task["status"] == "completed":
            return task
        if task["status"] == "running" and task_id in self._workers and not self._workers[task_id].done():
            return task
        tid = str(task_id)
        # 回退任何运行中的步骤（崩溃恢复/暂停残留）
        for step in task["steps"]:
            if step["status"] == "running":
                await self._set_step(tid, step["step_id"], status="pending")
        # 权限重新校验：工具步骤必须仍然被允许
        for step in task["steps"]:
            if step["status"] == "completed":
                continue
            if step["kind"] == "tool":
                tool_name = step.get("tool_name")
                spec = self.runtime.tools.get(tool_name)
                if spec is None:
                    await self._set_step(tid, step["step_id"], status="failed",
                                         error=f"工具不存在: {tool_name}")
                    await self._set_task(tid, status="failed", error=f"恢复时工具不存在: {tool_name}",
                                         finished_at=time.time(), updated_at=time.time())
                    await self.store.add_log(tid, step["step_id"], "error", "permission_recheck",
                                             f"恢复时工具不存在: {tool_name}")
                    return await self.get_task(tid)
                if not self.runtime.tools.is_allowed(identity, spec):
                    await self._set_step(tid, step["step_id"], status="failed",
                                         error="恢复时权限校验未通过")
                    await self._set_task(tid, status="failed",
                                         error=f"恢复时权限校验未通过: 工具 {tool_name}",
                                         finished_at=time.time(), updated_at=time.time())
                    await self.store.add_log(tid, step["step_id"], "error", "permission_recheck",
                                             f"恢复时权限校验未通过: 工具 {tool_name}")
                    return await self.get_task(tid)
        # 还原上下文：任务上下文 + 记忆快照/历史
        ctx = dict(task["context"] or {})
        if self.runtime.memory is not None:
            try:
                restored = await self.runtime.memory.restore_for_task(
                    identity.with_context(session_id=task["session_id"] or identity.session_id),
                    tid)
                if restored:
                    ctx["memory_restore"] = restored
            except Exception:
                pass
        ctx["resumed"] = {"at": time.time(), "from_step": next(
            (s["step_id"] for s in task["steps"] if s["status"] != "completed"), None)}
        await self._set_task(tid, status="pending", context_json=_json_dump(ctx),
                             error=None, finished_at=None, updated_at=time.time())
        await self.store.add_log(tid, None, "info", "task_resumed", "任务已恢复，从上次成功步骤继续")
        await self.start_task(tid, identity=identity, wait=False)
        return await self.get_task(tid)

    async def retry_step(self, task_id: str, step_id: str,
                         identity: Identity | None = None) -> Dict[str, Any]:
        """单独重试失败步骤（不重复已完成步骤）。"""
        task = await self.get_task(task_id)
        if identity is not None and (task["user_id"] != identity.user_id or
                                     task["tenant_id"] != identity.tenant_id):
            raise TaskNotFound(f"任务不存在: {task_id}")
        if identity is None and task["meta"].get("identity"):
            identity = Identity.create(task["meta"]["identity"])
        step = next((s for s in task["steps"] if s["step_id"] == step_id), None)
        if step is None:
            raise TaskNotFound(f"步骤不存在: {step_id}")
        if step["status"] == "completed":
            raise TaskStateError("已完成步骤不能重复重试")
        tid = str(task_id)
        await self._set_step(tid, step_id, status="pending", attempts=0, error=None,
                             result_json=None, started_at=None, finished_at=None)
        await self._set_task(tid, status="pending", error=None, finished_at=None,
                             updated_at=time.time())
        await self.store.add_log(tid, step_id, "info", "step_retry_requested",
                                 f"手动重试步骤 {step_id}")
        await self.start_task(tid, identity=identity, wait=False)
        return await self.get_task(tid)

    # ── 内部执行 ─────────────────────────────────────────────
    def _identity_from_row(self, row: Dict[str, Any]) -> Identity | None:
        meta = _json_load(row.get("meta_json"), {})
        data = meta.get("identity") if isinstance(meta, dict) else None
        if not data:
            return None
        try:
            return Identity.create(data)
        except Exception:
            return None

    async def _run_task(self, task_id: str) -> None:
        worker = asyncio.current_task()
        acquired = False
        task_row = None
        try:
            row = await self.store.fetch_one(select(tasks).where(tasks.c.id == task_id))
            if row is None:
                return
            task_row = row
            meta = _json_load(row.get("meta_json"), {})
            identity = self._identity_from_row(row)
            if identity is None:
                await self._set_task(task_id, status="failed", error="缺少身份快照",
                                     finished_at=time.time(), updated_at=time.time())
                return
            identity = identity.with_context(
                session_id=row.get("session_id") or identity.session_id,
                agent_id=row.get("agent_id") or identity.agent_id)
            from .security import set_current_identity, reset_current_identity
            token = set_current_identity(identity)
            try:
                await self._set_task(task_id, status="queued", updated_at=time.time())
                await self._semaphore.acquire()
                acquired = True
                if self._stop_flags.get(task_id):
                    raise asyncio.CancelledError()
                now = time.time()
                started_at = row.get("started_at") or now
                timeout_seconds = row.get("timeout_seconds")
                if timeout_seconds is None:
                    timeout_seconds = self.config.execution_timeout
                deadline = (started_at + float(timeout_seconds)) if timeout_seconds else None
                await self._set_task(task_id, status="running", started_at=started_at,
                                     updated_at=now, error=None)
                await self.store.add_log(task_id, None, "info", "task_started", "任务开始执行")
                task = await self.get_task(task_id)
                plan = task["plan"]
                total = len(plan)
                context = task["context"]
                step_results: Dict[str, Any] = dict(context.get("step_results") or {})
                # 恢复上次已完成的步骤结果
                for s in task["steps"]:
                    if s["status"] == "completed" and s["step_id"] not in step_results:
                        step_results[s["step_id"]] = s["result"]
                for step in task["steps"]:
                    if step["status"] == "completed":
                        continue
                    if self._stop_flags.get(task_id):
                        raise asyncio.CancelledError()
                    if deadline and time.time() >= deadline:
                        raise TaskTimeoutError(f"任务整体超时 ({timeout_seconds}s)")
                    # 依赖检查
                    deps = step.get("depends_on") or []
                    unmet = [d for d in deps if (step_results.get(d) is None and not any(
                        x["step_id"] == d and x["status"] == "completed" for x in task["steps"]))]
                    if unmet:
                        raise _StepFailed(step["step_id"], f"依赖步骤未完成: {', '.join(map(str, unmet))}",
                                          "dependency_failed")
                    await self._run_step_with_retry(
                        task_id, step, identity, task, context, step_results, deadline)
                    # 刷新步骤结果
                    fresh = await self.store.fetch_one(select(task_steps).where(and_(
                        task_steps.c.task_id == task_id, task_steps.c.step_id == step["step_id"])))
                    if fresh:
                        step_results[step["step_id"]] = _json_load(fresh.get("result_json"), None)
                    context["step_results"] = step_results
                    done_rows = await self.store.fetch_all(select(task_steps).where(and_(
                        task_steps.c.task_id == task_id, task_steps.c.status == "completed")))
                    done_count = len(done_rows)
                    await self._set_task(
                        task_id, context_json=_json_dump(context),
                        progress=round(done_count / max(1, total), 5),
                        current_step=None, updated_at=time.time())
                # 汇总结果
                final_outputs = []
                for s in task["steps"]:
                    res = step_results.get(s["step_id"])
                    if isinstance(res, dict):
                        out = res.get("output") if "output" in res else res.get("data", res)
                    else:
                        out = res
                    final_outputs.append({"step_id": s["step_id"], "output": out})
                usage = await self.runtime.usage_summary(task_id=task_id)
                result = {
                    "output": _aggregate_outputs(final_outputs),
                    "steps": final_outputs,
                    "step_results": step_results,
                    "usage": usage,
                }
                now = time.time()
                finished = due = None
                await self._set_task(task_id, status="completed", progress=1.0,
                                     result_json=_json_dump(result), error=None,
                                     finished_at=now, updated_at=now, current_step=None)
                await self.store.add_log(task_id, None, "info", "task_completed", "任务执行完成",
                                         {"result": mask_value(result, enabled=self.config.mask_sensitive_logs)})
            finally:
                reset_current_identity(token)
        except asyncio.CancelledError:
            flag = self._stop_flags.get(task_id, "cancelled")
            now = time.time()
            # 当前运行中步骤回退 pending（取消时可保留为 cancelled）
            running_steps = await self.store.fetch_all(select(task_steps).where(and_(
                task_steps.c.task_id == task_id, task_steps.c.status == "running")))
            for s in running_steps:
                if flag in ("pause", "shutdown"):
                    await self._set_step(task_id, s["step_id"], status="pending")
                else:
                    await self._set_step(task_id, s["step_id"], status="cancelled",
                                         error="任务取消", finished_at=now)
            if flag == "pause":
                await self._set_task(task_id, status="paused", current_step=None,
                                     updated_at=now, error=None)
                await self.store.add_log(task_id, None, "info", "task_paused", "任务已暂停")
            elif flag == "shutdown":
                await self._set_task(task_id, status="interrupted", current_step=None,
                                     updated_at=now, error=None)
                await self.store.add_log(task_id, None, "warning", "task_shutdown",
                                         "服务关闭，任务已中断等待恢复")
            else:
                await self._set_task(task_id, status="cancelled", current_step=None,
                                     updated_at=now, error="用户取消", finished_at=now)
                await self.store.add_log(task_id, None, "info", "task_cancelled", "任务已取消")
            # 不要吞掉取消，但避免未处理异常噪音
        except TaskTimeoutError as e:
            now = time.time()
            await self._set_task(task_id, status="failed", error=e.message,
                                 finished_at=now, updated_at=now, current_step=None)
            await self.store.add_log(task_id, None, "error", "task_timeout", e.message)
        except _StepFailed as e:
            now = time.time()
            await self._set_task(task_id, status="failed", error=e.message,
                                 finished_at=now, updated_at=now, current_step=None)
            await self.store.add_log(task_id, e.step_id, "error", "task_failed",
                                     f"任务失败: {e.message}", {"error_type": e.error_type})
        except Exception as e:
            now = time.time()
            msg = e.message if hasattr(e, "message") else f"{type(e).__name__}: {e}"
            await self._set_task(task_id, status="failed", error=msg,
                                 finished_at=now, updated_at=now, current_step=None)
            await self.store.add_log(task_id, None, "error", "task_failed", f"任务失败: {msg}")
        finally:
            if acquired:
                self._semaphore.release()
            self._stop_flags.pop(task_id, None)
            if self._workers.get(task_id) is worker:
                self._workers.pop(task_id, None)

    async def _run_step_with_retry(self, task_id: str, step: Dict[str, Any],
                                   identity: Identity, task: Dict[str, Any],
                                   context: Dict[str, Any],
                                   step_results: Dict[str, Any],
                                   deadline: float | None) -> None:
        step_id = step["step_id"]
        max_retries = step.get("max_retries")
        if max_retries is None:
            max_retries = task.get("max_retries")
        if max_retries is None:
            max_retries = self.config.max_retries
        max_retries = max(0, int(max_retries))
        attempts = int(step.get("attempts") or 0)
        step_timeout = step.get("timeout_seconds") or self.config.step_timeout
        while True:
            if self._stop_flags.get(task_id):
                raise asyncio.CancelledError()
            if deadline and time.time() >= deadline:
                raise TaskTimeoutError("任务整体超时")
            attempts += 1
            now = time.time()
            await self._set_step(task_id, step_id, status="running", attempts=attempts,
                                 started_at=now, error=None, finished_at=None)
            await self._set_task(task_id, current_step=step_id, updated_at=now)
            await self.store.add_log(task_id, step_id, "info", "step_started",
                                     f"开始执行步骤 {step_id}（第 {attempts} 次）")
            try:
                wait_timeout = float(step_timeout) if step_timeout else None
                if deadline:
                    remaining = deadline - time.time()
                    if remaining <= 0:
                        raise TaskTimeoutError("任务整体超时")
                    wait_timeout = min(wait_timeout, remaining) if wait_timeout else remaining
                async def _exec():
                    return await self._execute_step(task_id, step, identity, task,
                                                    context, step_results)
                if wait_timeout and wait_timeout > 0:
                    result = await asyncio.wait_for(_exec(), timeout=wait_timeout)
                else:
                    result = await _exec()
                now = time.time()
                await self._set_step(task_id, step_id, status="completed", result_json=_json_dump(result),
                                     error=None, finished_at=now)
                await self.store.add_log(task_id, step_id, "info", "step_completed",
                                         f"步骤 {step_id} 完成")
                return
            except asyncio.CancelledError:
                raise
            except TaskTimeoutError as e:
                now = time.time()
                await self._set_step(task_id, step_id, status="failed", error=e.message,
                                     finished_at=now)
                raise
            except asyncio.TimeoutError:
                err_msg = f"步骤 {step_id} 超时 ({step_timeout}s)"
            except Exception as e:
                err_msg = e.message if hasattr(e, "message") else f"{type(e).__name__}: {e}"
            await self._set_step(task_id, step_id, status="failed", error=err_msg,
                                 finished_at=time.time())
            await self.store.add_log(task_id, step_id, "warning", "step_attempt_failed",
                                     f"步骤 {step_id} 第 {attempts} 次失败: {err_msg}")
            if attempts > max_retries:
                raise _StepFailed(step_id, f"步骤 {step_id} 失败（已重试 {max_retries} 次）: {err_msg}")
            # 重试退避
            delay = min(self.config.retry_max_delay,
                        self.config.retry_base_delay * (self.config.retry_factor ** (attempts - 1)))
            delay = delay * (1 + random.random() * 0.1)
            await self.store.add_log(task_id, step_id, "info", "step_retry",
                                     f"步骤 {step_id} 将在 {delay:.3f}s 后重试",
                                     {"attempt": attempts, "delay": delay})
            await asyncio.sleep(delay)

    async def _execute_step(self, task_id: str, step: Dict[str, Any], identity: Identity,
                            task: Dict[str, Any], context: Dict[str, Any],
                            step_results: Dict[str, Any]) -> Any:
        kind = str(step.get("kind") or "agent").lower()
        step_id = step["step_id"]
        if kind == "tool":
            tool_name = step.get("tool_name")
            if not tool_name:
                raise ConfigError(f"步骤 {step_id} 缺少 tool")
            args = _substitute(step.get("args") or {}, step_results)
            idem_key = step.get("idempotency_key") or f"task:{task_id}:step:{step_id}"
            try:
                res = await self.runtime.tools.execute(
                    tool_name, args, identity=identity, task_id=task_id,
                    session_id=task.get("session_id") or identity.session_id,
                    idempotency_key=str(idem_key))
            except (PermissionDenied, ToolNotFound, Exception) as e:
                if isinstance(e, asyncio.CancelledError):
                    raise
                msg = e.message if hasattr(e, "message") else f"{type(e).__name__}: {e}"
                raise ToolExecutionError(msg)
            if not res.get("ok"):
                raise ToolExecutionError(f"工具 {tool_name} 执行失败: {res.get('error')}")
            return res
        if kind in ("custom", "callable"):
            handler_name = str(step.get("handler") or step.get("callable") or "")
            fn = self._custom_handlers.get(handler_name) or \
                (step.get("metadata") or {}).get("handler")
            if not callable(fn):
                raise ConfigError(f"步骤 {step_id} 未注册自定义处理器: {handler_name}")
            payload = {
                "task_id": task_id, "step": step, "identity": identity,
                "context": context, "step_results": step_results,
                "objective": task.get("objective"),
            }
            out = fn(payload)
            if asyncio.iscoroutine(out) or hasattr(out, "__await__"):
                out = await out
            return {"ok": True, "output": out, "data": out}
        # 默认 agent 步骤
        agent_name = str(step.get("agent") or (task.get("meta") or {}).get("agent") or "default")
        agent_def = None
        version = step.get("agent_version") or task.get("agent_version") or \
            (task.get("meta") or {}).get("agent_version")
        if self.runtime.agents is not None:
            agent_def = await self.runtime.agents.get_agent(agent_name, version)
        if agent_def is None:
            agent_def = AgentDefinition(name=agent_name)
        # 还原上下文 + 前置步骤结果
        memory_ctx = {}
        if self.runtime.memory is not None:
            try:
                memory_ctx = await self.runtime.memory.restore_for_task(
                    identity.with_context(session_id=task.get("session_id") or identity.session_id),
                    task_id) or {}
            except Exception:
                memory_ctx = {}
        prior = {k: v for k, v in step_results.items() if k != step_id}
        step_objective = step.get("description") or step.get("title") or task.get("objective")
        if prior:
            step_objective = (
                f"{step_objective}\n\n已完成步骤结果：\n"
                + json.dumps(prior, ensure_ascii=False, default=str)[:6000]
            )
        result = await self.runtime.engine.run(
            step_objective, identity, agent_def=agent_def,
            context=memory_ctx or context.get("memory_restore") or context,
            session_id=task.get("session_id") or "",
            task_id=task_id, step_id=step_id,
            max_turns=step.get("max_turns"),
            timeout=float(step.get("timeout_seconds") or self.config.step_timeout),
        )
        return result

    def register_step_handler(self, name: str, fn: Callable[..., Any]) -> None:
        if not callable(fn):
            raise ConfigError("步骤处理器必须可调用")
        self._custom_handlers[name] = fn


def _substitute(value: Any, step_results: Dict[str, Any]) -> Any:
    if isinstance(value, str):
        for sid, res in step_results.items():
            token = "{{steps." + str(sid) + "}}"
            if token in value:
                text = json.dumps(res, ensure_ascii=False, default=str) if not isinstance(res, str) else res
                value = value.replace(token, text)
        return value
    if isinstance(value, dict):
        return {k: _substitute(v, step_results) for k, v in value.items()}
    if isinstance(value, list):
        return [_substitute(v, step_results) for v in value]
    return value


def _aggregate_outputs(outputs: List[Dict[str, Any]]) -> str:
    if not outputs:
        return ""
    if len(outputs) == 1:
        out = outputs[0]["output"]
        if isinstance(out, dict) and "output" in out:
            out = out["output"]
        return out if isinstance(out, str) else json.dumps(out, ensure_ascii=False, default=str)
    parts = []
    for item in outputs:
        out = item["output"]
        if isinstance(out, dict) and "output" in out:
            out = out["output"]
        parts.append(f"[{item['step_id']}] " + (
            out if isinstance(out, str) else json.dumps(out, ensure_ascii=False, default=str)))
    return "\n".join(parts)


__all__ = ["TaskManager", "TERMINAL_STATUSES", "ACTIVE_STATUSES"]
