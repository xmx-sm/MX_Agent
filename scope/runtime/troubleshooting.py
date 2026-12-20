# -*- coding: utf-8 -*-
"""AI 排障：汇总运行时指标/失败记录/日志，由模型输出结构化诊断与修复建议。"""

from __future__ import annotations

import asyncio
import json
import platform
import re
import sys
import time
from typing import Any, Dict, List

from sqlalchemy import and_, desc, func, select

from .errors import RuntimeErrorBase
from .llm import normalize_response
from .security import Identity, mask_value
from .store import audit_logs, schedule_runs, task_logs, tasks, _json_load


def _extract_json(text: str) -> Any:
    text = str(text or "").strip()
    if not text:
        return None
    try:
        return json.loads(text)
    except ValueError:
        pass
    match = re.search(r"```(?:json)?\s*(.*?)```", text, re.S)
    if match:
        try:
            return json.loads(match.group(1).strip())
        except ValueError:
            pass
    match = re.search(r"\{.*\}", text, re.S)
    if match:
        try:
            return json.loads(match.group(0))
        except ValueError:
            pass
    return None


class Troubleshooter:
    """系统/AI 排障助手。

    - 自动采集：主机资源、运行时任务/步骤失败、AI 执行错误与消耗、审计拒绝、调度失败、错误日志
    - 模型可用时：输出 JSON 诊断（严重级别、原因、证据、建议动作、排查命令）
    - 模型不可用时：基于规则给出启发式发现，仍可用于人工排障
    """

    def __init__(self, runtime: Any):
        self.runtime = runtime

    async def collect_diagnostics(self, *, identity: Identity | None = None,
                                  task_id: str | None = None,
                                  include_logs: bool = True,
                                  limit: int = 10) -> Dict[str, Any]:
        runtime = self.runtime
        store = runtime.store
        await runtime._ensure()
        now = time.time()
        diagnostics: Dict[str, Any] = {
            "generated_at": now,
            "system": self._system_info(),
            "runtime": {
                "model": runtime._model_meta().get("model"),
                "provider": runtime._model_meta().get("provider"),
                "scheduler_enabled": bool(runtime.config.scheduler_enabled),
                "scheduler_running": bool(getattr(runtime.scheduler, "_running", False)),
                "active_task_workers": len([
                    w for w in runtime.tasks._workers.values() if not w.done()]),
                "registered_tools": len(runtime.tools.names()),
                "max_turns": runtime.config.max_turns,
                "execution_timeout": runtime.config.execution_timeout,
                "step_timeout": runtime.config.step_timeout,
                "max_concurrency": runtime.config.max_concurrency,
                "mask_sensitive_logs": runtime.config.mask_sensitive_logs,
            },
        }

        # 任务状态分布
        task_conds = []
        if identity is not None:
            task_conds.extend([tasks.c.user_id == identity.user_id,
                               tasks.c.tenant_id == identity.tenant_id])
        status_rows = await store.fetch_all(
            select(tasks.c.status, func.count()).where(and_(*task_conds))
            .group_by(tasks.c.status)) if task_conds else await store.fetch_all(
            select(tasks.c.status, func.count()).group_by(tasks.c.status))
        diagnostics["tasks"] = {
            "by_status": {str(r["status"]): int(r["count_1"] if "count_1" in r else list(r.values())[1])
                          for r in status_rows},
            "recent_failed": [],
            "target_task": None,
        }
        failed_stmt = select(tasks).where(tasks.c.status == "failed")
        if task_conds:
            failed_stmt = failed_stmt.where(and_(*task_conds))
        failed_rows = await store.fetch_all(
            failed_stmt.order_by(desc(tasks.c.updated_at)).limit(max(1, int(limit))))
        for row in failed_rows:
            diagnostics["tasks"]["recent_failed"].append({
                "id": row["id"], "objective": (row.get("objective") or "")[:200],
                "error": (row.get("error") or "")[:500],
                "current_step": row.get("current_step"),
                "updated_at": row.get("updated_at"),
            })
        if task_id:
            try:
                target = await runtime.tasks.get_task(task_id, identity=identity)
                diagnostics["tasks"]["target_task"] = {
                    "id": target["id"], "status": target["status"],
                    "progress": target["progress"], "error": target.get("error"),
                    "objective": (target.get("objective") or "")[:300],
                    "steps": [{
                        "id": s["step_id"], "status": s["status"],
                        "attempts": s["attempts"], "error": s.get("error"),
                    } for s in target.get("steps", [])],
                }
            except Exception as exc:
                diagnostics["tasks"]["target_task"] = {
                    "id": task_id, "error": f"读取失败: {getattr(exc, 'message', exc)}"}

        # AI 执行错误与消耗
        ai_summary = await runtime.usage_summary(identity=identity)
        diagnostics["ai_executions"] = {
            "usage": ai_summary,
            "recent_errors": [],
        }
        try:
            error_rows = await runtime.list_ai_executions(
                identity=identity, status="error", limit=max(1, int(limit)))
            diagnostics["ai_executions"]["recent_errors"] = [{
                "id": r.get("id"), "agent_name": r.get("agent_name"),
                "model": r.get("model"), "call_type": r.get("call_type"),
                "task_id": r.get("task_id"), "error": (r.get("error") or "")[:500],
                "created_at": r.get("created_at"),
            } for r in error_rows]
        except Exception:
            pass

        # 工具权限拒绝审计
        audit_conds = [audit_logs.c.decision == "deny"]
        if identity is not None:
            audit_conds.extend([audit_logs.c.user_id == identity.user_id,
                                audit_logs.c.tenant_id == identity.tenant_id])
        audit_rows = await store.fetch_all(
            select(audit_logs).where(and_(*audit_conds))
            .order_by(desc(audit_logs.c.id)).limit(max(1, int(limit))))
        diagnostics["security"] = {
            "recent_denied_tools": [{
                "tool_name": r.get("tool_name"), "reason": r.get("reason"),
                "task_id": r.get("task_id"), "created_at": r.get("created_at"),
            } for r in audit_rows],
        }

        # 调度失败记录
        sched_rows = await store.fetch_all(
            select(schedule_runs).where(schedule_runs.c.status == "failed")
            .order_by(desc(schedule_runs.c.id)).limit(max(1, int(limit))))
        diagnostics["scheduler"] = {
            "recent_failed_runs": [{
                "job_id": r.get("job_id"), "task_id": r.get("task_id"),
                "error": (r.get("error") or "")[:500], "attempt": r.get("attempt"),
                "scheduled_at": r.get("scheduled_at"),
            } for r in sched_rows],
        }

        # 错误日志
        diagnostics["logs"] = {"recent_errors": []}
        if include_logs:
            log_rows = await store.fetch_all(
                select(task_logs).where(task_logs.c.level.in_(["error", "warning"]))
                .order_by(desc(task_logs.c.id)).limit(max(1, int(limit * 2))))
            mask = bool(runtime.config.mask_sensitive_logs)
            diagnostics["logs"]["recent_errors"] = [{
                "task_id": r.get("task_id"), "step_id": r.get("step_id"),
                "level": r.get("level"), "event_type": r.get("event_type"),
                "message": mask_value((r.get("message") or "")[:500], enabled=mask),
                "created_at": r.get("created_at"),
            } for r in log_rows]

        diagnostics["findings"] = self._heuristics(diagnostics)
        return diagnostics

    @staticmethod
    def _system_info() -> Dict[str, Any]:
        info: Dict[str, Any] = {
            "platform": platform.platform(),
            "python": sys.version.split()[0],
            "pid": __import__("os").getpid(),
        }
        try:
            import psutil
            vm = psutil.virtual_memory()
            disk = psutil.disk_usage("/")
            info.update({
                "cpu_percent": psutil.cpu_percent(interval=0.05),
                "cpu_count": psutil.cpu_count(logical=True),
                "memory_percent": vm.percent,
                "memory_available_mb": round(vm.available / 1024 / 1024, 1),
                "disk_percent": disk.percent,
                "disk_free_gb": round(disk.free / 1024 / 1024 / 1024, 2),
            })
        except Exception:
            pass
        return info

    @staticmethod
    def _heuristics(diag: Dict[str, Any]) -> List[Dict[str, Any]]:
        findings: List[Dict[str, Any]] = []
        failed_tasks = diag.get("tasks", {}).get("recent_failed") or []
        if failed_tasks:
            findings.append({
                "severity": "high" if len(failed_tasks) >= 3 else "medium",
                "code": "task_failed",
                "message": f"存在 {len(failed_tasks)} 个近期失败任务",
                "evidence": failed_tasks[:3],
            })
        ai_errors = diag.get("ai_executions", {}).get("recent_errors") or []
        if ai_errors:
            findings.append({
                "severity": "high" if len(ai_errors) >= 3 else "medium",
                "code": "ai_execution_error",
                "message": f"最近有 {len(ai_errors)} 次 AI 模型调用失败",
                "evidence": ai_errors[:3],
            })
        denied = diag.get("security", {}).get("recent_denied_tools") or []
        if denied:
            findings.append({
                "severity": "medium",
                "code": "tool_permission_denied",
                "message": f"最近有 {len(denied)} 次工具权限拒绝",
                "evidence": denied[:3],
            })
        sched = diag.get("scheduler", {}).get("recent_failed_runs") or []
        if sched:
            findings.append({
                "severity": "medium",
                "code": "scheduler_failed",
                "message": f"最近有 {len(sched)} 次调度执行失败",
                "evidence": sched[:3],
            })
        sysinfo = diag.get("system") or {}
        for key, label, threshold in (
            ("cpu_percent", "CPU 使用率", 90),
            ("memory_percent", "内存使用率", 90),
            ("disk_percent", "磁盘使用率", 90),
        ):
            value = sysinfo.get(key)
            if isinstance(value, (int, float)) and value >= threshold:
                findings.append({
                    "severity": "high", "code": f"resource_{key}",
                    "message": f"{label}过高: {value}%",
                    "evidence": {"metric": key, "value": value, "threshold": threshold},
                })
        return findings

    async def diagnose(self, question: str = "", *, identity: Identity | None = None,
                       task_id: str | None = None, include_logs: bool = True,
                       timeout: float = 60.0) -> Dict[str, Any]:
        diagnostics = await self.collect_diagnostics(
            identity=identity, task_id=task_id, include_logs=include_logs)
        findings = diagnostics.get("findings") or []
        heuristics = {
            "severity": "high" if any(f["severity"] == "high" for f in findings)
            else ("medium" if findings else "info"),
            "summary": "；".join(f["message"] for f in findings) if findings else "未发现明显异常",
            "likely_causes": [f["message"] for f in findings],
            "evidence": findings,
            "recommended_actions": self._actions_for(findings),
            "commands": self._commands_for(findings),
        }
        client = self.runtime.model
        if client is None:
            return {
                "ok": True, "used_ai": False, "model_error": "未注入模型客户端，返回规则诊断",
                "diagnosis": heuristics, "findings": findings, "diagnostics": diagnostics,
            }
        mask = bool(self.runtime.config.mask_sensitive_logs)
        snapshot = json.dumps(mask_value(diagnostics, enabled=mask), ensure_ascii=False, default=str)
        messages = [
            {"role": "system", "content": (
                "你是 MX_Agent 平台的 SRE 故障诊断专家。根据给定的系统诊断快照和用户问题，"
                "只输出严格 JSON 对象，字段：severity(info/low/medium/high/critical)、"
                "summary(一句话结论)、likely_causes(数组)、evidence(数组，引用快照中的证据)、"
                "recommended_actions(数组，可执行的修复建议)、commands(数组，排查/修复命令，注意不要包含危险破坏性命令)。"
            )},
            {"role": "user", "content": (
                (f"问题：{question}\n\n" if question else "")
                + "诊断快照：\n" + snapshot[:12000]
            )},
        ]
        started = time.perf_counter()
        try:
            raw = client.complete(messages)
            if asyncio.iscoroutine(raw):
                raw = await asyncio.wait_for(raw, timeout=timeout)
            resp = normalize_response(raw)
            await self.runtime.record_ai_execution(
                identity, agent_name="troubleshooter", call_type="troubleshoot",
                task_id=task_id, messages=messages, response=resp,
                duration_ms=(time.perf_counter() - started) * 1000)
            parsed = _extract_json(resp.content)
            if not isinstance(parsed, dict):
                parsed = {
                    "severity": heuristics["severity"],
                    "summary": resp.content[:1000] or heuristics["summary"],
                    "likely_causes": heuristics["likely_causes"],
                    "evidence": findings,
                    "recommended_actions": heuristics["recommended_actions"],
                    "commands": heuristics["commands"],
                }
            return {
                "ok": True, "used_ai": True, "diagnosis": parsed,
                "findings": findings, "diagnostics": diagnostics,
                "model": self.runtime._model_meta().get("model"),
            }
        except Exception as exc:
            err = f"{type(exc).__name__}: {exc}"
            await self.runtime.record_ai_execution(
                identity, agent_name="troubleshooter", call_type="troubleshoot",
                task_id=task_id, messages=messages, status="error", error=err,
                duration_ms=(time.perf_counter() - started) * 1000)
            return {
                "ok": True, "used_ai": False, "model_error": err,
                "diagnosis": heuristics, "findings": findings, "diagnostics": diagnostics,
            }

    @staticmethod
    def _actions_for(findings: List[Dict[str, Any]]) -> List[str]:
        actions: List[str] = []
        codes = {f.get("code") for f in findings}
        if "task_failed" in codes:
            actions.append("查看失败任务步骤错误日志，修复后调用 resume_task 或 retry_step 重试")
        if "ai_execution_error" in codes:
            actions.append("检查模型服务连通性、API Key 与配额，查看 rt_ai_executions 失败记录")
        if "tool_permission_denied" in codes:
            actions.append("检查用户/Agent 工具权限配置与审计记录，确认是否符合最小权限")
        if "scheduler_failed" in codes:
            actions.append("检查调度任务错误与重试配置，必要时手动重跑失败作业")
        if any(str(c or "").startswith("resource_") for c in codes):
            actions.append("检查主机 CPU/内存/磁盘使用情况，清理日志或扩容")
        if not actions:
            actions.append("当前未发现明显异常，可继续观察 Prometheus/Grafana 指标与日志")
        return actions

    @staticmethod
    def _commands_for(findings: List[Dict[str, Any]]) -> List[str]:
        commands = [
            "docker compose ps",
            "docker compose logs --tail=200 app nginx",
            "curl -fsS http://127.0.0.1:8000/api/health",
            "curl -fsS http://127.0.0.1:8000/api/metrics | head -50",
        ]
        codes = {f.get("code") for f in findings}
        if "task_failed" in codes:
            commands.append("tail -n 100 .deploy/deploy.log")
        if "ai_execution_error" in codes:
            commands.append("docker compose logs --tail=200 app | grep -i -E 'error|模型'")
        if any(str(c or "").startswith("resource_") for c in codes):
            commands.append("docker stats --no-stream")
        return commands


__all__ = ["Troubleshooter"]
