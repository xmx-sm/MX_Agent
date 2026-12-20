"""AI 排障服务：汇总系统状态/指标/失败任务，调用当前用户生效模型输出诊断建议。"""

from __future__ import annotations

import asyncio
import json
import re
import time
from typing import Any

from sqlalchemy import desc, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.metrics import render_metrics
from app.core.config import settings
from app.models import AgentAsyncTask, User
from app.services.agent.config.user_config import async_effective
from app.services.system.status import async_status


def _extract_json(text: str) -> Any:
    text = str(text or "").strip()
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        pass
    match = re.search(r"```(?:json)?\s*(.*?)```", text, re.S)
    if match:
        try:
            return json.loads(match.group(1).strip())
        except (TypeError, ValueError):
            pass
    match = re.search(r"\{.*\}", text, re.S)
    if match:
        try:
            return json.loads(match.group(0))
        except (TypeError, ValueError):
            pass
    return None


def _heuristics(diagnostics: dict) -> list[dict]:
    findings: list[dict] = []
    status = diagnostics.get("status") or {}
    db = status.get("database") or {}
    if db.get("connected") is False:
        findings.append({"severity": "high", "code": "database_down",
                         "message": "数据库连接异常"})
    redis = status.get("redis") or {}
    if redis.get("connected") is False:
        findings.append({"severity": "medium", "code": "redis_down",
                         "message": "Redis 未连接（限流与共享状态降级为进程内）"})
    cpu = status.get("cpu") or {}
    if float(cpu.get("usage_percent") or 0) >= 90:
        findings.append({"severity": "high", "code": "cpu_high",
                         "message": f"CPU 使用率过高: {cpu.get('usage_percent')}%"})
    mem = status.get("memory") or {}
    if float(mem.get("percent") or 0) >= 90:
        findings.append({"severity": "high", "code": "memory_high",
                         "message": f"内存使用率过高: {mem.get('percent')}%"})
    for part in ((status.get("disk") or {}).get("partitions") or []):
        if float(part.get("percent") or 0) >= 90:
            findings.append({"severity": "high", "code": "disk_high",
                             "message": f"磁盘 {part.get('mountpoint')} 使用率过高: {part.get('percent')}%"})
    tasks = diagnostics.get("async_tasks") or {}
    failed = int(tasks.get("failed") or 0)
    if failed:
        findings.append({"severity": "medium", "code": "async_task_failed",
                         "message": f"存在 {failed} 个失败的异步调用任务"})
    return findings


async def _collect(session: AsyncSession) -> dict:
    status = await async_status({"session": session})
    metrics_text = render_metrics(version=settings.app_version, app_name=settings.app_name)
    counts_rows = (await session.execute(
        select(AgentAsyncTask.status, func.count()).group_by(AgentAsyncTask.status)
    )).all()
    counts: dict[str, int] = {}
    for status_value, count in counts_rows:
        counts[str(status_value)] = int(count)
    failed_rows = (await session.execute(
        select(AgentAsyncTask).where(AgentAsyncTask.status == "failed")
        .order_by(desc(AgentAsyncTask.updated_at)).limit(5)
    )).scalars().all()
    diagnostics = {
        "generated_at": time.time(),
        "app_version": settings.app_version,
        "status": status,
        "metrics_excerpt": metrics_text[:8000],
        "async_tasks": {
            "counts": counts,
            "failed": counts.get("failed", 0),
            "recent_failed": [
                {
                    "id": row.id,
                    "input": (row.input or "")[:200],
                    "error": (row.error or "")[:500],
                    "updated_at": row.updated_at.isoformat() if row.updated_at else None,
                }
                for row in failed_rows
            ],
        },
    }
    diagnostics["findings"] = _heuristics(diagnostics)
    return diagnostics


async def async_ai_troubleshoot(params: dict) -> dict:
    """AI 排障入口

    参数：session / user / question
    """
    session: AsyncSession = params["session"]
    user: User = params["user"]
    question = str(params.get("question") or "").strip()
    diagnostics = await _collect(session)
    findings = diagnostics.get("findings") or []
    fallback = {
        "severity": "high" if any(f["severity"] == "high" for f in findings)
        else ("medium" if findings else "info"),
        "summary": "；".join(f["message"] for f in findings) if findings else "未发现明显异常",
        "likely_causes": [f["message"] for f in findings],
        "evidence": findings,
        "recommended_actions": [
            "检查 docker compose ps 各服务健康状态",
            "查看 docker compose logs --tail=200 app nginx 定位错误",
            "结合 /api/metrics 与 Grafana 面板确认异常发生时间",
        ],
        "commands": [
            "docker compose ps",
            "docker compose logs --tail=200 app nginx",
            f"curl -fsS http://127.0.0.1:{settings.port}/api/health",
        ],
    }

    cfg = await async_effective({"session": session, "user": user})
    model_name = str(cfg.get("model") or "")
    model_cfg_error = ""
    if not model_name or not str(cfg.get("base_url") or "") or not str(cfg.get("api_key") or ""):
        model_cfg_error = "当前用户未配置可用模型（请在 Agent 配置中填写模型地址/Key/模型名）"
        return {
            "ok": True, "used_ai": False, "model_error": model_cfg_error,
            "model": model_name or None, "diagnosis": fallback,
            "findings": findings, "diagnostics": diagnostics,
        }

    messages = [
        {"role": "system", "content": (
            "你是 MX_Agent 平台的 SRE 故障诊断专家。根据诊断快照与用户问题，只输出严格 JSON 对象，"
            "字段：severity(info/low/medium/high/critical)、summary(一句话结论)、"
            "likely_causes(数组)、evidence(数组)、recommended_actions(数组)、"
            "commands(数组，仅给出只读排查或明确安全的命令，不要包含 rm/drop 等破坏性操作)。"
        )},
        {"role": "user", "content": (
            (f"问题：{question}\n\n" if question else "")
            + "诊断快照：\n" + json.dumps(diagnostics, ensure_ascii=False, default=str)[:14000]
        )},
    ]
    started = time.perf_counter()
    try:
        from app.services.agent.conversation.chat import _llm_from_config
        from app.services.agent.runtime.llm_test import _one_turn

        llm = _llm_from_config({**cfg, "stream": True})
        import json as _json
        raw = await _one_turn(
            llm,
            "你是 MX_Agent SRE 故障诊断专家，只输出严格 JSON。",
            messages[1]["content"],
            60,
        )
        elapsed_ms = int((time.perf_counter() - started) * 1000)
        parsed = _extract_json(raw)
        if not isinstance(parsed, dict):
            parsed = {**fallback, "summary": raw.strip()[:1000] or fallback["summary"]}
        try:
            from app.core.metrics import inc_counter
            inc_counter("mx_agent_ai_troubleshoot_total", 1, {"status": "success"})
        except Exception:
            pass
        return {
            "ok": True, "used_ai": True, "model": model_name,
            "elapsed_ms": elapsed_ms, "diagnosis": parsed,
            "findings": findings, "diagnostics": diagnostics,
        }
    except asyncio.TimeoutError:
        err = "AI 排障模型调用超时（>60s）"
    except Exception as exc:  # noqa: BLE001
        err = f"{type(exc).__name__}: {exc}"
    try:
        from app.core.metrics import inc_counter
        inc_counter("mx_agent_ai_troubleshoot_total", 1, {"status": "error"})
    except Exception:
        pass
    return {
        "ok": True, "used_ai": False, "model_error": err,
        "model": model_name, "diagnosis": fallback,
        "findings": findings, "diagnostics": diagnostics,
    }
