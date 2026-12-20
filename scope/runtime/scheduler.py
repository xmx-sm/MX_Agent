# -*- coding: utf-8 -*-
"""定时调度：周期/日历/条件触发，持久化、重启恢复、错过处理、重试与并发限制。"""

from __future__ import annotations

import asyncio
import calendar as _calendar
import time
import uuid
from typing import Any, Callable, Dict, List, Optional

from sqlalchemy import and_, select, update

from .errors import ConfigError, TaskNotFound
from .security import Identity
from .store import Store, _json_dump, _json_load, schedule_runs, scheduled_jobs


def _parse_field(expr: str, minimum: int, maximum: int) -> List[int]:
    expr = str(expr or "*").strip()
    values = set()
    for part in expr.split(","):
        part = part.strip()
        if not part:
            continue
        step = 1
        if "/" in part:
            part, step_s = part.split("/", 1)
            step = int(step_s)
        if part == "*":
            start, end = minimum, maximum
        elif "-" in part:
            a, b = part.split("-", 1)
            start, end = int(a), int(b)
        else:
            start = end = int(part)
            if step > 1:
                end = maximum
        if start < minimum or end > maximum or start > end:
            raise ConfigError(f"cron 字段越界: {expr}")
        values.update(range(start, end + 1, max(1, step)))
    if not values:
        raise ConfigError(f"cron 字段非法: {expr}")
    return sorted(values)


def _cron_next(expr: str, after: float) -> float:
    fields = str(expr or "").split()
    if len(fields) != 5:
        raise ConfigError("cron 表达式需要 5 段: 分 时 日 月 周")
    minutes = _parse_field(fields[0], 0, 59)
    hours = _parse_field(fields[1], 0, 23)
    days = _parse_field(fields[2], 1, 31)
    months = _parse_field(fields[3], 1, 12)
    weekdays = set(_parse_field(fields[4], 0, 6))  # 0=Monday
    base = int(after // 60) * 60 + 60
    max_iter = 60 * 24 * 370
    t = base
    for _ in range(max_iter):
        tm = time.localtime(t)
        if (tm.tm_mon in months and tm.tm_mday in days and
                tm.tm_wday in weekdays and tm.tm_hour in hours and tm.tm_min in minutes):
            return float(t)
        t += 60
    raise ConfigError(f"cron 表达式无未来触发时间: {expr}")


def _next_fire(trigger_type: str, schedule: Dict[str, Any], after: float) -> Optional[float]:
    if trigger_type == "interval":
        seconds = schedule.get("seconds")
        if seconds is None:
            seconds = float(schedule.get("minutes", 0)) * 60 or float(schedule.get("hours", 0)) * 3600
        seconds = float(seconds or 0)
        if seconds <= 0:
            raise ConfigError("interval 调度需要正数 seconds/minutes/hours")
        return after + seconds
    if trigger_type in ("cron", "calendar"):
        expr = schedule.get("cron") or schedule.get("expression")
        if expr:
            return _cron_next(str(expr), after)
        at = schedule.get("at") or schedule.get("time") or "00:00"
        hour, minute = [int(x) for x in str(at).split(":", 1)]
        weekdays = schedule.get("weekdays")
        if weekdays is None:
            cron_dow = "*"
        else:
            mapping = {"mon": 0, "tue": 1, "wed": 2, "thu": 3, "fri": 4, "sat": 5, "sun": 6}
            nums = []
            for d in weekdays:
                if isinstance(d, str):
                    key = d[:3].lower()
                    if key in mapping:
                        nums.append(mapping[key])
                    else:
                        nums.append(int(d))
                else:
                    nums.append(int(d))
            cron_dow = ",".join(str(x % 7) for x in nums)
        day = schedule.get("day") or schedule.get("dom") or "*"
        month = schedule.get("month") or "*"
        return _cron_next(f"{minute} {hour} {day} {month} {cron_dow}", after)
    if trigger_type == "once":
        when = schedule.get("at_timestamp") or schedule.get("timestamp")
        if when is None:
            raise ConfigError("once 调度需要 at_timestamp")
        return float(when)
    if trigger_type == "condition":
        interval = float(schedule.get("interval") or schedule.get("poll_seconds") or 60)
        return after + interval
    raise ConfigError(f"不支持的触发类型: {trigger_type}")


class Scheduler:
    def __init__(self, runtime: Any):
        self.runtime = runtime
        self.store: Store = runtime.store
        self.config = runtime.config
        self._runner: Optional[asyncio.Task] = None
        self._running = False
        self._active: Dict[str, asyncio.Task] = {}
        self._in_flight: set[str] = set()
        self._semaphore = asyncio.Semaphore(max(1, int(self.config.scheduler_max_concurrency)))
        self._conditions: Dict[str, Callable[..., Any]] = {}
        self._wake = asyncio.Event()

    def register_condition(self, name: str, fn: Callable[..., Any]) -> None:
        if not callable(fn):
            raise ConfigError("条件触发器必须可调用")
        self._conditions[str(name)] = fn

    # ── 作业管理 ─────────────────────────────────────────────
    async def create_job(self, identity: Identity, name: str, *, trigger_type: str = "interval",
                         schedule: Dict[str, Any] | None = None,
                         task_spec: Dict[str, Any] | None = None,
                         condition_name: str | None = None,
                         enabled: bool = True, retry_max: int = 0,
                         retry_backoff: float = 1.0, missed_policy: str = "skip",
                         job_id: str | None = None,
                         start_at: float | None = None) -> Dict[str, Any]:
        if identity is None:
            raise ConfigError("创建定时任务需要外部身份")
        trigger_type = str(trigger_type or "interval").lower()
        if trigger_type not in ("interval", "cron", "calendar", "condition", "once"):
            raise ConfigError(f"不支持的触发类型: {trigger_type}")
        schedule = dict(schedule or {})
        task_spec = dict(task_spec or {})
        if not task_spec.get("objective"):
            task_spec["objective"] = str(task_spec.get("prompt") or name)
        if trigger_type == "condition" and not condition_name:
            condition_name = schedule.get("condition_name") or schedule.get("condition")
            if not condition_name:
                raise ConfigError("condition 触发需要 condition_name")
        if not condition_name and trigger_type == "condition":
            raise ConfigError("condition 触发需要 condition_name")
        now = time.time()
        jid = job_id or uuid.uuid4().hex
        base_time = float(start_at) if start_at is not None else now
        next_run = _next_fire(trigger_type, schedule, base_time - 1e-6) if trigger_type != "condition" \
            else float(schedule.get("first_check_at") or start_at or (now))
        if trigger_type == "condition":
            next_run = float(start_at or now)
        row = {
            "id": jid, "name": name or jid,
            "user_id": identity.user_id, "tenant_id": identity.tenant_id,
            "agent_id": identity.agent_id or None,
            "trigger_type": trigger_type, "schedule_json": _json_dump(schedule),
            "condition_name": condition_name,
            "identity_json": _json_dump(identity.to_dict()),
            "task_spec_json": _json_dump(task_spec),
            "enabled": bool(enabled), "next_run_at": next_run, "last_run_at": None,
            "retry_max": int(retry_max or 0), "retry_backoff": float(retry_backoff or 1.0),
            "missed_policy": str(missed_policy or "skip"),
            "created_at": now, "updated_at": now,
        }
        existing = await self.store.fetch_one(select(scheduled_jobs).where(scheduled_jobs.c.id == jid))
        if existing:
            await self.update_job(identity, jid, **{k: v for k, v in row.items()
                                                    if k not in ("id", "created_at")})
        else:
            await self.store.insert(scheduled_jobs, row)
        self._wake.set()
        return await self.get_job(jid)

    async def update_job(self, identity: Identity, job_id: str, **changes: Any) -> Dict[str, Any]:
        job = await self.get_job(job_id)
        if job is None:
            raise TaskNotFound(f"定时任务不存在: {job_id}")
        if job["user_id"] != identity.user_id or job["tenant_id"] != identity.tenant_id:
            raise TaskNotFound(f"定时任务不存在: {job_id}")
        values: Dict[str, Any] = {"updated_at": time.time()}
        schedule_changed = False
        if "name" in changes:
            values["name"] = str(changes["name"])
        if "enabled" in changes:
            values["enabled"] = bool(changes["enabled"])
        if "retry_max" in changes:
            values["retry_max"] = int(changes["retry_max"])
        if "retry_backoff" in changes:
            values["retry_backoff"] = float(changes["retry_backoff"])
        if "missed_policy" in changes:
            values["missed_policy"] = str(changes["missed_policy"])
        new_trigger = changes.get("trigger_type")
        if new_trigger:
            values["trigger_type"] = str(new_trigger).lower()
            schedule_changed = True
        if "schedule" in changes:
            values["schedule_json"] = _json_dump(changes["schedule"] or {})
            schedule_changed = True
        if "task_spec" in changes:
            values["task_spec_json"] = _json_dump(changes["task_spec"] or {})
        if "condition_name" in changes:
            values["condition_name"] = changes["condition_name"]
            schedule_changed = True
        if schedule_changed or "next_run_at" in changes:
            trig = values.get("trigger_type") or job["trigger_type"]
            sched = _json_load(values.get("schedule_json"), job["schedule"]) \
                if "schedule_json" in values else job["schedule"]
            if "next_run_at" in changes:
                values["next_run_at"] = changes["next_run_at"]
            elif changes.get("trigger_type") in ("cron", "calendar", "interval", "once") or \
                    "schedule" in changes:
                values["next_run_at"] = _next_fire(trig, sched, time.time() - 1e-6)
        await self.store.update_rows(scheduled_jobs, scheduled_jobs.c.id == job_id, values)
        self._wake.set()
        return await self.get_job(job_id)

    async def cancel_job(self, identity: Identity, job_id: str) -> Dict[str, Any]:
        job = await self.get_job(job_id)
        if job is None or job["user_id"] != identity.user_id or job["tenant_id"] != identity.tenant_id:
            raise TaskNotFound(f"定时任务不存在: {job_id}")
        worker = self._active.get(job_id)
        if worker is not None and not worker.done():
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)
        now = time.time()
        await self.store.update_rows(scheduled_jobs, scheduled_jobs.c.id == job_id, {
            "enabled": False, "next_run_at": None, "updated_at": now})
        await self.store.delete_rows(scheduled_jobs, scheduled_jobs.c.id == job_id)
        return {"job_id": job_id, "cancelled": True}

    async def get_job(self, job_id: str) -> Optional[Dict[str, Any]]:
        row = await self.store.fetch_one(
            select(scheduled_jobs).where(scheduled_jobs.c.id == str(job_id)))
        return self._decode_job(row) if row else None

    async def list_jobs(self, identity: Identity | None = None, *,
                        enabled_only: bool = False) -> List[Dict[str, Any]]:
        stmt = select(scheduled_jobs)
        if identity is not None:
            stmt = stmt.where(and_(scheduled_jobs.c.user_id == identity.user_id,
                                   scheduled_jobs.c.tenant_id == identity.tenant_id))
        if enabled_only:
            stmt = stmt.where(scheduled_jobs.c.enabled == True)  # noqa: E712
        rows = await self.store.fetch_all(stmt.order_by(scheduled_jobs.c.created_at))
        return [self._decode_job(r) for r in rows]

    async def get_runs(self, job_id: str, identity: Identity | None = None,
                       limit: int = 50) -> List[Dict[str, Any]]:
        if identity is not None:
            job = await self.get_job(job_id)
            if job is None or job["user_id"] != identity.user_id or job["tenant_id"] != identity.tenant_id:
                raise TaskNotFound(f"定时任务不存在: {job_id}")
        rows = await self.store.fetch_all(
            select(schedule_runs).where(schedule_runs.c.job_id == str(job_id))
            .order_by(schedule_runs.c.id.desc()).limit(max(1, int(limit))))
        return rows

    @staticmethod
    def _decode_job(row: Dict[str, Any]) -> Dict[str, Any]:
        row = dict(row)
        row["schedule"] = _json_load(row.pop("schedule_json", None), {})
        row["task_spec"] = _json_load(row.pop("task_spec_json", None), {})
        row["identity"] = _json_load(row.pop("identity_json", None), {})
        return row

    # ── 生命周期 ─────────────────────────────────────────────
    async def start(self) -> None:
        if self._running:
            return
        await self.recover()
        self._running = True
        self._runner = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        self._running = False
        self._wake.set()
        if self._runner is not None:
            self._runner.cancel()
            await asyncio.gather(self._runner, return_exceptions=True)
            self._runner = None
        for worker in list(self._active.values()):
            if not worker.done():
                worker.cancel()
        if self._active:
            await asyncio.gather(*list(self._active.values()), return_exceptions=True)
        self._active.clear()

    async def recover(self) -> None:
        """重启后恢复调度：重新载入持久化作业，处理错过执行时间的任务。"""
        now = time.time()
        rows = await self.store.fetch_all(select(scheduled_jobs).where(
            scheduled_jobs.c.enabled == True))  # noqa: E712
        for row in rows:
            job = self._decode_job(row)
            next_run = job.get("next_run_at")
            if next_run is None:
                try:
                    next_run = _next_fire(job["trigger_type"], job["schedule"], now)
                    await self.store.update_rows(scheduled_jobs, scheduled_jobs.c.id == job["id"],
                                                 {"next_run_at": next_run, "updated_at": now})
                except Exception:
                    continue
            elif next_run <= now and job["trigger_type"] != "condition":
                policy = job.get("missed_policy") or "skip"
                if policy in ("run_once", "catch_up"):
                    await self._record_run(job["id"], "missed_trigger", next_run)
                    # 立即触发一次，同时推进到未来
                    fut = _next_fire(job["trigger_type"], job["schedule"], now - 1e-6)
                    await self.store.update_rows(scheduled_jobs, scheduled_jobs.c.id == job["id"],
                                                 {"next_run_at": fut, "updated_at": now})
                    self._start_job(job, scheduled_at=next_run)
                else:
                    fut = _next_fire(job["trigger_type"], job["schedule"], now - 1e-6)
                    await self._record_run(job["id"], "missed_skipped", next_run)
                    await self.store.update_rows(scheduled_jobs, scheduled_jobs.c.id == job["id"],
                                                 {"next_run_at": fut, "updated_at": now})

    async def _loop(self) -> None:
        while self._running:
            try:
                await self._tick()
            except asyncio.CancelledError:
                raise
            except Exception:
                pass
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=self.config.scheduler_interval)
            except asyncio.TimeoutError:
                pass
            self._wake.clear()

    async def tick(self) -> None:
        """手动触发一次扫描（测试/外部驱动）。"""
        await self._tick()

    async def _tick(self) -> None:
        now = time.time()
        rows = await self.store.fetch_all(select(scheduled_jobs).where(
            and_(scheduled_jobs.c.enabled == True,  # noqa: E712
                 scheduled_jobs.c.next_run_at != None)))  # noqa: E711
        for row in rows:
            job = self._decode_job(row)
            if job["id"] in self._in_flight:
                continue  # 防止重复触发 / 同作业重叠
            next_run = job.get("next_run_at")
            if next_run is None or next_run > now:
                continue
            trigger = job["trigger_type"]
            if trigger == "condition":
                ok = await self._check_condition(job)
                if not ok:
                    fut = _next_fire("condition", job["schedule"], now)
                    await self.store.update_rows(scheduled_jobs, scheduled_jobs.c.id == job["id"],
                                                 {"next_run_at": fut, "updated_at": now})
                    continue
            # 原子抢占 next_run_at，防止多实例/重复触发
            if trigger == "once":
                new_next = None
                new_enabled = False
            else:
                new_next = _next_fire(trigger, job["schedule"], now)
                new_enabled = job["enabled"]
            claimed = await self.store.update_rows(
                scheduled_jobs,
                and_(scheduled_jobs.c.id == job["id"],
                     scheduled_jobs.c.next_run_at == next_run),
                {"next_run_at": new_next, "enabled": new_enabled,
                 "last_run_at": now, "updated_at": now})
            if claimed != 1:
                continue
            job["enabled"] = new_enabled
            self._start_job(job, scheduled_at=next_run)

    async def _check_condition(self, job: Dict[str, Any]) -> bool:
        name = job.get("condition_name")
        fn = self._conditions.get(str(name))
        if fn is None:
            return False
        try:
            out = fn(job)
            if asyncio.iscoroutine(out):
                out = await out
            if isinstance(out, dict):
                return bool(out.get("trigger", out.get("result", False)))
            return bool(out)
        except Exception:
            return False

    def _start_job(self, job: Dict[str, Any], *, scheduled_at: float) -> None:
        jid = job["id"]
        self._in_flight.add(jid)

        async def _wrapper():
            try:
                await self._run_job(job, scheduled_at)
            finally:
                self._in_flight.discard(jid)
                self._active.pop(jid, None)

        worker = asyncio.create_task(_wrapper())
        self._active[jid] = worker

    async def _record_run(self, job_id: str, status: str, scheduled_at: float, *,
                          started_at: float | None = None, finished_at: float | None = None,
                          task_id: str | None = None, error: str | None = None,
                          attempt: int = 1) -> None:
        await self.store.insert(schedule_runs, {
            "job_id": job_id, "status": status, "scheduled_at": scheduled_at,
            "started_at": started_at, "finished_at": finished_at,
            "attempt": attempt, "task_id": task_id, "error": error,
        })

    async def _run_job(self, job: Dict[str, Any], scheduled_at: float) -> None:
        await self._semaphore.acquire()
        try:
            identity = Identity.create(job.get("identity") or {"user_id": job["user_id"]})
            spec = job.get("task_spec") or {}
            retries = max(0, int(job.get("retry_max") or 0))
            backoff = float(job.get("retry_backoff") or 1.0)
            task_id = None
            last_error = None
            for attempt in range(1, retries + 2):
                started = time.time()
                try:
                    task = await self.runtime.tasks.execute_task(
                        identity, str(spec.get("objective") or job["name"]),
                        plan=spec.get("plan"),
                        session_id=spec.get("session_id") or f"sched:{job['id']}",
                        agent_id=spec.get("agent_id") or identity.agent_id or None,
                        agent_version=spec.get("agent_version"),
                        timeout_seconds=spec.get("timeout_seconds"),
                        max_retries=spec.get("max_retries"),
                        idempotency_key=None,
                        meta={"schedule_job_id": job["id"], "scheduled_at": scheduled_at,
                              **(spec.get("meta") or {})},
                        wait=True)
                    task_id = task["id"]
                    if task["status"] == "completed":
                        await self._record_run(job["id"], "success", scheduled_at,
                                               started_at=started, finished_at=time.time(),
                                               task_id=task_id, attempt=attempt)
                        return
                    last_error = task.get("error") or f"task status={task['status']}"
                except Exception as e:
                    last_error = getattr(e, "message", f"{type(e).__name__}: {e}")
                await self._record_run(job["id"], "failed", scheduled_at,
                                       started_at=started, finished_at=time.time(),
                                       task_id=task_id, error=last_error, attempt=attempt)
                if attempt <= retries:
                    await asyncio.sleep(min(60.0, backoff * (2 ** (attempt - 1))))
        finally:
            self._semaphore.release()


__all__ = ["Scheduler", "_cron_next", "_next_fire"]
