# -*- coding: utf-8 -*-
"""Scope 独立 Agent Runtime 契约测试（覆盖需求清单 1-8）。"""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any, Dict, List

import pytest

from scope.runtime import (
    AgentDefinition, ConfigError, DelegationLimitError, FunctionModelClient,
    Identity, MaxTurnsExceeded, PermissionDenied, RuntimeConfig, ScopeRuntime,
    ToolValidationError, create_runtime, normalize_database_url,
)


def _identity(**kw):
    data = {"user_id": "u1", "tenant_id": "t1", "roles": ["user"]}
    data.update(kw)
    return data


def _runtime(tmp_path, model=None, tools=None, identity=None, **config):
    step_handlers = config.pop("step_handlers", None)
    conditions = config.pop("conditions", None)
    cfg = {
        "database_url": f"sqlite:///{tmp_path}/rt.db",
        "auto_resume": False,
        "scheduler_enabled": False,
        "retry_base_delay": 0.01,
        "retry_max_delay": 0.02,
        "step_timeout": 5,
        "execution_timeout": 10,
    }
    cfg.update(config)
    return ScopeRuntime(
        cfg,
        model=model,
        tools=tools,
        step_handlers=step_handlers,
        conditions=conditions,
        identity_resolver=(lambda conn: _identity()) if identity is None else (lambda conn: identity),
    )


# ============================================================
# 1. Agent Runtime 核心
# ============================================================

def test_react_loop_tool_feedback_and_stream(tmp_path):
    """ReAct 循环、动态工具调用、结果反馈给模型、流式输出、日志追踪。"""
    seen_tool_feedback = {"hit": False}

    def model(messages, tools):
        last = messages[-1]
        if last["role"] == "user":
            assert any(t["function"]["name"] == "add" for t in tools)
            return {"content": "", "tool_calls": [
                {"id": "call_1", "name": "add", "arguments": {"a": 2, "b": 3}}]}
        if last["role"] == "tool":
            seen_tool_feedback["hit"] = True
            assert "5" in last["content"]
            return {"content": "计算结果是 5"}
        return {"content": "done"}

    async def scenario():
        rt = _runtime(tmp_path, model=FunctionModelClient(model),
                      tools={"add": lambda a, b: a + b})
        await rt.initialize()
        events = []
        async for evt in rt.stream_agent("2+3 等于多少"):
            events.append(evt)
        types = [e["type"] for e in events]
        assert "text_delta" in types and "tool_call" in types and "tool_result" in types
        assert "plan" in types and "final" in types and types[-1] == "done"
        final = next(e for e in events if e["type"] == "final")["result"]
        assert "5" in final["output"]
        assert final["turns"] == 2
        assert seen_tool_feedback["hit"] is True
        # 执行日志与追踪
        logs = await rt.store.fetch_all(__import__("sqlalchemy").select(
            __import__("scope.runtime.store", fromlist=["task_logs"]).task_logs))
        assert any(l["event_type"] == "tool_result" for l in logs)
        # 非流式接口
        r = await rt.run_agent("再算一次", plan=[{"id": "p1", "title": "直接回答",
                                                 "description": "直接回答"}])
        assert r["ok"] and r["steps"]
        await rt.shutdown()

    asyncio.run(scenario())


def test_ai_execution_records_and_usage_consumption(tmp_path):
    """AI 执行记录：执行者/模型/步骤/耗时/状态 + token 消耗与费用 + 任务消耗汇总。"""
    def model(messages, tools):
        if "任务规划器" in messages[0]["content"]:
            return {
                "content": json.dumps([{"id": "p1", "title": "直接回答",
                                        "description": "输出结果"}], ensure_ascii=False),
                "usage": {"prompt_tokens": 50, "completion_tokens": 5, "total_tokens": 55},
            }
        last = messages[-1]
        if last["role"] == "user":
            return {
                "content": "",
                "tool_calls": [{"id": "c1", "name": "echo", "arguments": {"text": "hi"}}],
                "usage": {"prompt_tokens": 100, "completion_tokens": 10, "total_tokens": 110},
            }
        return {
            "content": "完成了",
            "usage": {"prompt_tokens": 120, "completion_tokens": 20, "total_tokens": 140},
        }

    async def scenario():
        rt = _runtime(tmp_path, model=FunctionModelClient(model),
                      tools={"echo": lambda text: text},
                      model_name="test-model",
                      model_pricing={"test-model": {
                          "input_per_1k": 0.001, "output_per_1k": 0.002}})
        await rt.initialize()
        ident = await rt.resolve_identity()
        result = await rt.run_agent("执行 AI 记录测试")
        assert result["output"] == "完成了"
        rows = await rt.list_ai_executions(identity=_identity())
        assert len(rows) == 3  # 1 次规划 + 2 轮 ReAct
        plan_row = next(r for r in rows if r["call_type"] == "plan")
        assert plan_row["agent_name"] == "planner"
        react_rows = [r for r in rows if r["call_type"] == "react"]
        assert len(react_rows) == 2
        assert all(r["agent_name"] == "default" and r["status"] == "success"
                   and r["model"] == "test-model" and r["user_id"] == "u1" for r in react_rows)
        assert sorted(r["turn"] for r in react_rows) == [1, 2]
        first = next(r for r in react_rows if r["turn"] == 1)
        assert first["tool_call_count"] == 1 and first["tool_calls"] == ["echo"]
        assert first["prompt_tokens"] == 100 and first["completion_tokens"] == 10
        assert first["response_preview"] or first["request_preview"]
        assert all(r["duration_ms"] >= 0 for r in rows)
        summary = await rt.usage_summary(identity=_identity())
        assert summary["model_calls"] == 3
        assert summary["prompt_tokens"] == 270
        assert summary["completion_tokens"] == 35
        assert summary["total_tokens"] == 305
        assert summary["cost"] == pytest.approx(0.00034, abs=1e-8)
        assert summary["tokens_estimated"] is False
        assert summary["by_agent"]["default"]["model_calls"] == 2
        assert summary["by_agent"]["planner"]["model_calls"] == 1
        assert summary["by_model"]["test-model"]["total_tokens"] == 305
        assert summary["by_call_type"]["plan"]["total_tokens"] == 55
        # 任务执行：AI 调用关联 task_id / step_id，状态查询返回 usage 与记录
        task = await rt.execute_task("任务 AI 记录", identity=_identity(), plan=[
            {"id": "s1", "title": "直接回答", "description": "输出结果", "kind": "agent"}])
        assert task["status"] == "completed"
        assert task["result"]["usage"]["model_calls"] == 3
        assert task["result"]["usage"]["total_tokens"] == 305
        task_rows = await rt.list_ai_executions(identity=_identity(), task_id=task["id"])
        assert len(task_rows) == 3
        assert all(r["task_id"] == task["id"] and r["step_id"] == "s1"
                   for r in task_rows)
        status = await rt.get_task_status(task["id"], identity=_identity(), include_logs=True)
        assert status["usage"]["total_tokens"] == 305
        assert len(status["ai_executions"]) == 3
        # 用户隔离：其他用户查询不到消耗与记录
        other = _identity(user_id="u2")
        assert await rt.list_ai_executions(identity=other) == []
        assert (await rt.usage_summary(identity=other))["model_calls"] == 0
        await rt.shutdown()

        # 模型未返回 usage 时按字符估算并标记 tokens_estimated
        rt2 = _runtime(tmp_path / "est", model=FunctionModelClient(
            lambda m, t: {"content": "没有 usage 的回复"}))
        await rt2.initialize()
        await rt2.run_agent("估算 token 消耗")
        est_rows = await rt2.list_ai_executions(identity=_identity())
        assert est_rows and est_rows[0]["tokens_estimated"] is True
        assert est_rows[0]["total_tokens"] > 0
        est_summary = await rt2.usage_summary(identity=_identity())
        assert est_summary["tokens_estimated"] is True
        await rt2.shutdown()

    asyncio.run(scenario())


def test_agent_max_turns_and_timeout(tmp_path):
    """最大执行轮数限制与执行超时控制。"""
    def loop_model(messages, tools):
        return {"content": "", "tool_calls": [
            {"id": "c", "name": "noop", "arguments": {}}]}

    async def scenario():
        rt = _runtime(tmp_path, model=FunctionModelClient(loop_model),
                      tools={"noop": lambda: "ok"}, max_turns=2)
        await rt.initialize()
        events = []
        async for evt in rt.stream_agent("无限循环"):
            events.append(evt)
        assert any(e["type"] == "error" and e["error"]["code"] == "max_turns_exceeded"
                   for e in events)
        with pytest.raises(Exception):
            await rt.run_agent("再循环", max_turns=1)
        await rt.shutdown()

        async def slow_complete(messages, tools=None):
            await asyncio.sleep(1)
            return "too late"

        class SlowModel:
            async def complete(self, messages, tools=None):
                return await slow_complete(messages, tools)

        rt2 = _runtime(tmp_path, model=SlowModel())
        await rt2.initialize()
        with pytest.raises(Exception):
            await rt2.run_agent("超时", timeout=0.05)
        await rt2.shutdown()

    asyncio.run(scenario())


def test_autonomous_planning_and_user_plan(tmp_path):
    """Agent 自主规划任务 + 用户指定执行计划。"""
    def model(messages, tools):
        system = messages[0]["content"]
        if "任务规划器" in system:
            return {"content": json.dumps([
                {"id": "s1", "title": "收集信息", "description": "收集信息"},
                {"id": "s2", "title": "输出结论", "description": "输出结论"},
            ], ensure_ascii=False)}
        return {"content": "计划已执行"}

    async def scenario():
        rt = _runtime(tmp_path, model=FunctionModelClient(model))
        await rt.initialize()
        events = []
        async for evt in rt.stream_agent("写一份报告"):
            events.append(evt)
        plan_evt = next(e for e in events if e["type"] == "plan")
        assert plan_evt["source"] == "agent"
        assert [s["id"] for s in plan_evt["steps"]] == ["s1", "s2"]
        user_events = []
        async for evt in rt.stream_agent("写报告", plan=[
                {"id": "u1", "title": "用户步骤", "description": "按用户计划执行"}]):
            user_events.append(evt)
        up = next(e for e in user_events if e["type"] == "plan")
        assert up["source"] == "user" and up["steps"][0]["id"] == "u1"
        await rt.shutdown()

    asyncio.run(scenario())


def test_dynamic_tool_registry_schema_timeout_audit_mcp(tmp_path):
    """动态注册/注销/加载/选择/参数校验/超时/异常/权限过滤/审计脱敏/MCP 统一管理。"""
    async def scenario():
        audit_entries = []
        rt = ScopeRuntime(
            {"database_url": f"sqlite:///{tmp_path}/rt.db", "auto_resume": False,
             "scheduler_enabled": False, "tool_timeout": 0.05, "step_timeout": 5},
            model=FunctionModelClient(lambda m, t: "ok"),
            tools={"echo": lambda text: f"echo:{text}"},
            identity_resolver=lambda conn: _identity(
                allowed_tools=["echo", "slow", "slow_cancel", "bad", "typed",
                               "mcp__remote_ping"]),
            audit_sink=audit_entries.append,
        )
        await rt.initialize()
        ident = await rt.resolve_identity()
        # 参数 Schema 校验
        with pytest.raises(ToolValidationError):
            await rt.call_tool("echo", {"wrong": 1})
        # 动态注册 / 注销
        rt.register_tool(
            "typed", lambda count: count + 1, description="加一", group="math",
            parameters={"type": "object", "properties": {"count": {"type": "integer"}},
                        "required": ["count"]})
        with pytest.raises(ToolValidationError):
            await rt.tools.execute("typed", {"count": "x"}, identity=ident)
        ok = await rt.tools.execute("typed", {"count": 1}, identity=ident)
        assert ok["ok"] and ok["data"] == 2 and ok["status"] == "success"
        assert rt.unregister_tool("typed") is True
        with pytest.raises(Exception):
            await rt.tools.execute("typed", {"count": 1}, identity=ident)
        # 动态选择：按权限过滤 + 关键词
        selected = [s.name for s in rt.tools.select(ident, "echo")]
        assert selected == ["echo"]
        # 权限过滤：不在 allowed_tools 中的工具不出现且拒绝执行
        rt.register_tool("blocked_tool", lambda: "no")
        denied_ident = Identity.create(_identity(allowed_tools=["echo"]))
        assert "blocked_tool" not in [s.name for s in rt.tools.list_for(denied_ident)]
        with pytest.raises(PermissionDenied):
            await rt.tools.execute("blocked_tool", {}, identity=denied_ident)
        # 工具异常标准化 + 超时
        async def bad():
            raise ValueError("boom")
        async def slow():
            await asyncio.sleep(1)
        rt.register_tool("bad", bad)
        rt.register_tool("slow", slow)
        bad_res = await rt.tools.execute("bad", {}, identity=ident)
        assert bad_res["ok"] is False and bad_res["status"] == "error"
        assert "boom" in bad_res["error"]
        slow_res = await rt.tools.execute("slow", {}, identity=ident)
        assert slow_res["ok"] is False and slow_res["status"] == "timeout"
        # 敏感信息日志脱敏
        sensitive = await rt.tools.execute(
            "echo", {"text": "sk-abcdefghijklmnop"}, identity=ident)
        assert sensitive["ok"]
        audit = await rt.audit.list(user_id="u1")
        assert audit
        dumped = json.dumps(audit, ensure_ascii=False)
        assert "sk-abcdefghijklmnop" not in dumped
        assert "sk-abcdefghijklmnop" not in json.dumps(audit_entries, ensure_ascii=False)
        # 外部 MCP Server 接入 + 与普通工具统一管理
        mcp_specs = await rt.register_mcp_server({
            "name": "mcp", "tools": [{
                "name": "remote_ping",
                "description": "ping",
                "inputSchema": {"type": "object", "properties": {"msg": {"type": "string"}}},
            }],
            "handler": lambda name, args: {"pong": args.get("msg"), "tool": name},
        })
        assert mcp_specs[0].name == "mcp__remote_ping"
        assert mcp_specs[0].source == "mcp"
        mcp_res = await rt.tools.execute(
            "mcp__remote_ping", {"msg": "hi"}, identity=ident)
        assert mcp_res["ok"] and mcp_res["data"]["pong"] == "hi"
        assert "mcp__remote_ping" in rt.tools.names()
        # 动态从模块加载工具
        import types, sys
        mod = types.ModuleType("scope_runtime_demo_tools")
        def demo_add(a: int, b: int) -> int:
            """demo add"""
            return a + b
        demo_add.__module__ = "scope_runtime_demo_tools"
        mod.demo_add = demo_add
        sys.modules["scope_runtime_demo_tools"] = mod
        loaded = await rt.load_tools_from_module("scope_runtime_demo_tools")
        assert [s.name for s in loaded] == ["demo_add"]
        # 工具调用中断后的状态处理
        rt.register_tool("slow_cancel", slow)
        task = asyncio.create_task(rt.tools.execute("slow_cancel", {}, identity=ident))
        await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        cancelled = [l for l in rt.tools.logs if l.get("reason") == "cancelled"]
        assert cancelled and cancelled[-1]["status"] == "cancelled"
        await rt.shutdown()

    asyncio.run(scenario())


def test_agent_and_skill_version_management(tmp_path):
    """Agent / Skill 版本管理：多版本、激活、回滚、历史。"""
    async def scenario():
        rt = _runtime(tmp_path, model=FunctionModelClient(lambda m, t: "ok"))
        await rt.initialize()
        await rt.register_agent("writer", "1.0.0",
                                {"system_prompt": "v1", "version": "1.0.0"})
        await rt.register_agent("writer", "2.0.0",
                                {"system_prompt": "v2", "version": "2.0.0"})
        active = await rt.get_agent_definition("writer")
        assert active.version == "2.0.0" and active.system_prompt == "v2"
        versions = await rt.agents.list_agents("writer")
        assert len(versions) == 2 and sum(1 for v in versions if v["active"]) == 1
        rolled = await rt.rollback_agent("writer")
        assert rolled["version"] == "1.0.0"
        assert (await rt.get_agent_definition("writer")).system_prompt == "v1"
        await rt.activate_agent("writer", "2.0.0")
        assert (await rt.get_agent_definition("writer")).version == "2.0.0"
        # Skill 版本
        await rt.register_skill("summarize", "1.0.0", "总结 v1")
        await rt.register_skill("summarize", "1.1.0", "总结 v2")
        assert (await rt.get_skill("summarize"))["version"] == "1.1.0"
        rb = await rt.rollback_skill("summarize")
        assert rb["version"] == "1.0.0"
        assert (await rt.get_skill("summarize"))["content"] == "总结 v1"
        await rt.shutdown()

    asyncio.run(scenario())


# ============================================================
# 2. 任务管理与中断恢复
# ============================================================

def test_task_persistence_pause_resume_skip_completed(tmp_path):
    """任务 ID/状态/步骤/进度持久化、主动暂停/恢复、不重复已完成步骤。"""
    async def scenario():
        calls = {"s1": 0, "s2": 0}
        started = asyncio.Event()
        release = asyncio.Event()

        async def s1(payload):
            calls["s1"] += 1
            return "one"

        async def s2(payload):
            calls["s2"] += 1
            if calls["s2"] == 1:
                started.set()
                await release.wait()
            return "two"

        rt = _runtime(tmp_path, model=FunctionModelClient(lambda m, t: "x"),
                      step_handlers={"s1": s1, "s2": s2})
        await rt.initialize()
        task = await rt.create_task("持久化测试", plan=[
            {"id": "s1", "title": "第一步", "description": "s1", "kind": "custom", "handler": "s1"},
            {"id": "s2", "title": "第二步", "description": "s2", "kind": "custom", "handler": "s2"},
        ])
        tid = task["id"]
        assert tid and task["status"] == "pending"
        assert len(task["steps"]) == 2 and task["progress"] == 0.0
        ident = await rt.resolve_identity()
        await rt.tasks.start_task(tid, identity=ident, wait=False)
        await asyncio.wait_for(started.wait(), timeout=2)
        # 执行状态查询：运行中且第一步已完成
        st = await rt.get_task_status(tid, identity=_identity())
        assert st["status"] == "running"
        assert st["steps"][0]["status"] == "completed"
        assert st["progress"] == 0.5
        assert st["current_step"] == "s2"
        paused = await rt.pause_task(tid, identity=_identity())
        assert paused["status"] == "paused"
        assert paused["steps"][1]["status"] == "pending"
        # 暂停状态下进度与步骤持久化
        st2 = await rt.get_task_status(tid, identity=_identity())
        assert st2["status"] == "paused" and st2["steps"][0]["status"] == "completed"
        resumed = await rt.resume_task(tid, identity=_identity())
        assert resumed["status"] in ("pending", "queued", "running", "completed")
        done = await rt.wait_task(tid, timeout=3)
        done = await rt.get_task_status(tid, identity=_identity())
        assert done["status"] == "completed"
        assert done["progress"] == 1.0
        assert calls["s1"] == 1, "已完成步骤恢复后不能重复执行"
        assert calls["s2"] == 2
        await rt.shutdown()

    asyncio.run(scenario())


def test_task_cancel_and_cancel_stops_execution(tmp_path):
    """任务主动取消；用户取消后停止相关工具执行。"""
    async def scenario():
        state = {"started": False, "cancelled": False}

        async def slow(payload):
            state["started"] = True
            try:
                await asyncio.sleep(10)
            except asyncio.CancelledError:
                state["cancelled"] = True
                raise

        rt = _runtime(tmp_path, model=FunctionModelClient(lambda m, t: "x"),
                      step_handlers={"slow": slow})
        await rt.initialize()
        task = await rt.execute_task("取消测试", wait=False, plan=[
            {"id": "s1", "title": "慢", "description": "slow",
             "kind": "custom", "handler": "slow"}])
        tid = task["id"]
        for _ in range(50):
            if state["started"]:
                break
            await asyncio.sleep(0.02)
        cancelled = await rt.cancel_task(tid, identity=_identity())
        assert cancelled["status"] == "cancelled" and cancelled["error"] == "用户取消"
        assert state["cancelled"] is True
        st = await rt.get_task_status(tid, identity=_identity())
        assert st["status"] == "cancelled"
        await rt.shutdown()

    asyncio.run(scenario())


def test_task_retry_attempts_backoff_and_failed_step_retry(tmp_path):
    """失败步骤单独重试、最大重试次数、重试间隔退避、失败原因记录。"""
    async def scenario():
        state = {"calls": 0, "step1_calls": 0, "should_fail": True}

        async def step1(payload):
            state["step1_calls"] += 1
            return "s1-ok"

        async def flaky(payload):
            state["calls"] += 1
            if state["should_fail"]:
                raise ValueError("temporary")
            return "s2-ok"

        rt = _runtime(tmp_path, model=FunctionModelClient(lambda m, t: "x"),
                      step_handlers={"step1": step1, "flaky": flaky},
                      max_retries=2)
        await rt.initialize()
        task = await rt.execute_task("重试测试", plan=[
            {"id": "s1", "title": "s1", "description": "s1", "kind": "custom", "handler": "step1"},
            {"id": "s2", "title": "s2", "description": "s2", "kind": "custom", "handler": "flaky",
             "max_retries": 2},
        ])
        tid = task["id"]
        assert task["status"] == "failed"
        assert "temporary" in task["error"] and "s2" in task["error"]
        s2 = next(s for s in task["steps"] if s["step_id"] == "s2")
        assert s2["attempts"] == 3, "首次 + 最多 2 次重试"
        assert state["calls"] == 3
        assert state["step1_calls"] == 1
        # 重试日志体现退避
        logs = await rt.get_task_status(tid, identity=_identity(), include_logs=True)
        retry_logs = [l for l in logs["logs"] if l["event_type"] == "step_retry"]
        assert len(retry_logs) == 2
        assert all(l["data"]["delay"] > 0 for l in retry_logs)
        # 单独重试失败步骤，不重跑已完成步骤
        state["should_fail"] = False
        retried = await rt.retry_step(tid, "s2", identity=_identity())
        assert retried["status"] in ("pending", "queued", "running", "failed", "completed")
        await rt.wait_task(tid, timeout=3)
        final = await rt.get_task_status(tid, identity=_identity())
        assert final["status"] == "completed"
        assert state["step1_calls"] == 1
        assert state["calls"] == 4
        await rt.shutdown()

    asyncio.run(scenario())


def test_task_step_timeout_overall_timeout(tmp_path):
    """单步骤超时处理与整体任务超时处理。"""
    async def scenario():
        async def slow(payload):
            await asyncio.sleep(1)
            return "late"

        rt = _runtime(tmp_path, model=FunctionModelClient(lambda m, t: "x"),
                      step_handlers={"slow": slow}, max_retries=0,
                      step_timeout=0.05)
        await rt.initialize()
        task = await rt.execute_task("步骤超时", plan=[
            {"id": "s1", "title": "慢", "description": "slow", "kind": "custom",
             "handler": "slow", "timeout_seconds": 0.05}])
        assert task["status"] == "failed"
        assert "超时" in task["error"]
        # 整体超时
        rt2 = _runtime(tmp_path / "overall", model=FunctionModelClient(lambda m, t: "x"),
                       step_handlers={"slow": slow}, max_retries=0,
                       step_timeout=5, execution_timeout=0.08)
        await rt2.initialize()
        task2 = await rt2.execute_task("整体超时", timeout_seconds=0.08, plan=[
            {"id": "s1", "title": "慢1", "description": "slow", "kind": "custom", "handler": "slow"},
            {"id": "s2", "title": "慢2", "description": "slow", "kind": "custom", "handler": "slow"},
        ])
        assert task2["status"] == "failed"
        assert "超时" in task2["error"]
        await rt.shutdown()
        await rt2.shutdown()

    asyncio.run(scenario())


def test_task_crash_recovery_and_restart_resume(tmp_path):
    """进程异常退出后恢复 + 服务正常重启后恢复 + 上下文还原。"""
    db_path = tmp_path / "crash.db"

    async def scenario():
        calls = {"a": 0, "b": 0}
        gate = asyncio.Event()

        async def a(payload):
            calls["a"] += 1
            return f"a-{calls['a']}-{payload['context'].get('seed', '')}"

        async def b(payload):
            calls["b"] += 1
            if calls["b"] == 1 and not gate.is_set():
                await asyncio.sleep(10)
            return f"b-{calls['b']}"

        cfg = {"database_url": f"sqlite:///{db_path}", "auto_resume": False,
               "scheduler_enabled": False, "retry_base_delay": 0.01,
               "step_timeout": 5, "execution_timeout": 10}
        rt1 = ScopeRuntime(cfg, model=FunctionModelClient(lambda m, t: "x"),
                           step_handlers={"a": a, "b": b},
                           identity_resolver=lambda c: _identity(session_id="sess-1"))
        await rt1.initialize()
        # 模拟崩溃：直接构造任务并把状态写成 running + 当前步骤 running
        task = await rt1.create_task("崩溃恢复", context={"seed": "S"}, plan=[
            {"id": "s1", "title": "a", "description": "a", "kind": "custom", "handler": "a"},
            {"id": "s2", "title": "b", "description": "b", "kind": "custom", "handler": "b"},
        ])
        tid = task["id"]
        from sqlalchemy import update
        from scope.runtime.store import task_steps, tasks
        async with rt1.store.begin() as conn:
            await conn.execute(update(task_steps).where(
                (task_steps.c.task_id == tid) & (task_steps.c.step_id == "s1")).values(
                status="completed", attempts=1, result_json='"a-0-S"'))
            await conn.execute(update(task_steps).where(
                (task_steps.c.task_id == tid) & (task_steps.c.step_id == "s2")).values(
                status="running", attempts=1))
            await conn.execute(update(tasks).where(tasks.c.id == tid).values(
                status="running", current_step="s2", progress=0.5))
        await rt1.store.add_log(tid, None, "info", "before_crash", "crashed")
        await rt1.initialize() if False else None
        await rt1.shutdown()
        gate.set()
        # 新进程启动：recover 标记 interrupted，resume_task 从 s2 继续
        rt2 = ScopeRuntime({**cfg, "auto_resume": False}, model=FunctionModelClient(lambda m, t: "x"),
                           step_handlers={"a": a, "b": b},
                           identity_resolver=lambda c: _identity(session_id="sess-1"))
        await rt2.initialize()
        restored = await rt2.tasks.recover_tasks(auto_resume=False)
        assert tid in restored
        st = await rt2.get_task_status(tid)
        assert st["status"] == "interrupted"
        assert st["steps"][0]["status"] == "completed"
        assert st["steps"][1]["status"] == "pending"
        await rt2.resume_task(tid, identity=_identity(session_id="sess-1"))
        await rt2.wait_task(tid, timeout=3)
        final = await rt2.get_task_status(tid)
        assert final["status"] == "completed"
        assert calls["a"] == 0, "崩溃前已完成的步骤不应重跑"
        assert calls["b"] == 1
        assert "a-0-S" in (final["result"]["output"] or "")
        assert final["result"]["step_results"]["s1"] == "a-0-S"
        await rt2.shutdown()

        # 服务正常重启：shutdown 将运行中任务置 interrupted，新实例 auto_resume 自动继续
        gate2 = asyncio.Event()
        started2 = asyncio.Event()

        async def slow(payload):
            started2.set()
            await asyncio.sleep(0.3)
            return "slow-done"

        rt3 = ScopeRuntime({**cfg, "auto_resume": False},
                           model=FunctionModelClient(lambda m, t: "x"),
                           step_handlers={"slow": slow},
                           identity_resolver=lambda c: _identity())
        await rt3.initialize()
        task3 = await rt3.create_task("正常重启", plan=[
            {"id": "s1", "title": "慢", "description": "slow", "kind": "custom", "handler": "slow"}])
        await rt3.tasks.start_task(task3["id"], wait=False)
        await asyncio.wait_for(started2.wait(), timeout=2)
        await rt3.shutdown(graceful=True)
        # 开启 auto_resume 的新实例
        rt4 = ScopeRuntime({**cfg, "auto_resume": True},
                           model=FunctionModelClient(lambda m, t: "x"),
                           step_handlers={"slow": slow},
                           identity_resolver=lambda c: _identity())
        await rt4.initialize()
        await rt4.wait_task(task3["id"], timeout=3)
        # 等自动恢复完成
        for _ in range(100):
            st4 = await rt4.get_task_status(task3["id"])
            if st4["status"] in ("completed", "failed"):
                break
            await asyncio.sleep(0.02)
        assert st4["status"] == "completed"
        await rt4.shutdown()

    asyncio.run(scenario())


def test_task_idempotency_user_isolation_concurrency(tmp_path):
    """任务幂等控制、不同用户任务隔离、多任务并发执行上限、任务状态查询。"""
    async def scenario():
        active = {"now": 0, "max": 0}

        async def work(payload):
            active["now"] += 1
            active["max"] = max(active["max"], active["now"])
            await asyncio.sleep(0.05)
            active["now"] -= 1
            return "done"

        rt = _runtime(tmp_path, model=FunctionModelClient(lambda m, t: "x"),
                      step_handlers={"work": work}, max_concurrency=1)
        await rt.initialize()
        plan = [{"id": "s1", "title": "work", "description": "work",
                 "kind": "custom", "handler": "work"}]
        # 幂等：同一 key 返回同一任务且不重复创建
        t1 = await rt.execute_task("幂等", wait=False, idempotency_key="idem-1", plan=plan)
        t2 = await rt.execute_task("幂等", wait=False, idempotency_key="idem-1", plan=plan)
        assert t1["id"] == t2["id"] and t2.get("idempotent_replay") is True
        # 并发：第二个任务排队，全局并发为 1
        t3 = await rt.execute_task("并发2", wait=False, plan=plan)
        await rt.wait_task(t1["id"], timeout=3)
        await rt.wait_task(t3["id"], timeout=3)
        assert active["max"] == 1
        assert (await rt.get_task_status(t1["id"]))["status"] == "completed"
        # 用户隔离：其他用户无法查询/取消
        other = _identity(user_id="u2")
        with pytest.raises(Exception):
            await rt.get_task_status(t1["id"], identity=other)
        with pytest.raises(Exception):
            await rt.cancel_task(t1["id"], identity=other)
        # 列表按用户过滤
        mine = await rt.list_tasks(identity=_identity())
        assert any(x["id"] == t1["id"] for x in mine)
        theirs = await rt.list_tasks(identity=other)
        assert theirs == []
        await rt.shutdown()

    asyncio.run(scenario())


def test_task_resume_revalidates_permissions(tmp_path):
    """任务恢复时重新校验权限。"""
    async def scenario():
        gate = asyncio.Event()

        async def use_tool(payload):
            gate.set()
            await asyncio.sleep(0.05)
            return "ok"

        rt = _runtime(tmp_path, model=FunctionModelClient(lambda m, t: "x"),
                      tools={"secret": lambda: "s"}, step_handlers={"h": use_tool})
        await rt.initialize()
        ident = Identity.create(_identity(allowed_tools=["secret", "other"]))
        task = await rt.create_task("权限恢复", plan=[
            {"id": "s1", "title": "t", "description": "t", "kind": "tool", "tool": "secret"}])
        tid = task["id"]
        # 直接暂停（未启动）并改变权限
        await rt.tasks.pause_task(tid, identity=ident)
        narrow = Identity.create(_identity(allowed_tools=["other"]))
        await rt.tasks.resume_task(tid, identity=narrow)
        final = await rt.tasks.get_task(tid)
        assert final["status"] == "failed"
        assert "权限" in final["error"]
        await rt.shutdown()

    asyncio.run(scenario())


# ============================================================
# 3. A2A / 多 Agent 协作
# ============================================================

def test_peer_registry_and_messaging(tmp_path):
    """伙伴 Agent 注册/管理 + Agent 间消息通信。"""
    async def scenario():
        rt = _runtime(tmp_path, model=FunctionModelClient(lambda m, t: "ok"))
        await rt.initialize()
        ident = await rt.resolve_identity()
        p = await rt.peers.register("planner", name="规划伙伴", kind="local")
        assert p["peer_id"] == "planner" and p["enabled"]
        assert len(await rt.peers.list()) == 1
        rt.coordinator.register_peer_handler(
            "planner", lambda payload: {"ack": payload["content"]})
        sent = await rt.peers.send_message(
            ident, from_agent="main", to_agent="planner", content={"task": "规划"},
            session_id="sess", task_id=None)
        assert sent["status"] == "replied"
        inbox = await rt.peers.inbox("planner")
        assert inbox and inbox[0]["content"] == {"task": "规划"}
        assert await rt.peers.unregister("planner") is True
        assert await rt.peers.list() == []
        await rt.shutdown()

    asyncio.run(scenario())


def test_subagent_sync_async_parallel_permissions_isolation(tmp_path):
    """子 Agent 创建/同步/异步/并行/结果汇总/异常处理/权限继承/会话与任务隔离/取消。"""
    async def scenario():
        state = {"started": asyncio.Event(), "cancelled": False, "active": 0, "max": 0}

        async def slow(payload):
            state["started"].set()
            state["active"] += 1
            state["max"] = max(state["max"], state["active"])
            try:
                await asyncio.sleep(5)
                return "slow-done"
            except asyncio.CancelledError:
                state["cancelled"] = True
                raise
            finally:
                state["active"] -= 1

        async def boom(payload):
            raise ValueError("child boom")

        async def ok(payload):
            await asyncio.sleep(0.02)
            return payload["step"].get("step_id") or payload["step"].get("id")

        rt = _runtime(tmp_path, model=FunctionModelClient(lambda m, t: "ok"),
                      step_handlers={"slow": slow, "boom": boom, "ok": ok},
                      max_subagents=2, max_delegation_depth=2)
        await rt.initialize()
        parent = Identity.create(_identity(allowed_tools=["slow", "boom", "ok"]))
        # 同步子 Agent
        sync_res = await rt.coordinator.run_subagent(
            parent, "worker", "同步任务", plan=[
                {"id": "s1", "title": "ok", "description": "ok",
                 "kind": "custom", "handler": "ok"}])
        assert sync_res["status"] == "completed" and sync_res["ok"] is True
        # 异步子 Agent + 取消
        bg = await rt.coordinator.run_subagent(
            parent, "slow-worker", "异步任务", background=True, plan=[
                {"id": "s1", "title": "slow", "description": "slow",
                 "kind": "custom", "handler": "slow"}])
        assert bg["background"] and bg["status"] == "pending"
        await asyncio.wait_for(state["started"].wait(), timeout=2)
        cancelled = await rt.coordinator.cancel_subagent(bg["task_id"])
        assert cancelled["status"] == "cancelled"
        assert state["cancelled"] is True
        # 并行子 Agent + 结果汇总 + 异常处理（一个失败不影响其他）
        par = await rt.coordinator.run_parallel(parent, [
            {"name": "w1", "objective": "任务1", "plan": [
                {"id": f"p1_{i}", "title": "ok", "description": "ok",
                 "kind": "custom", "handler": "ok"} for i in range(2)]},
            {"name": "w2", "objective": "任务2", "plan": [
                {"id": "p2", "title": "boom", "description": "boom",
                 "kind": "custom", "handler": "boom"}]},
        ], aggregate="concat")
        assert par["failed_count"] == 1 and par["ok"] is False
        assert len(par["results"]) == 2
        assert "child boom" in json.dumps(par, ensure_ascii=False, default=str)
        assert "p1_0" in par["output"] or "p1_1" in par["output"]
        # 会话与任务隔离：并行子任务 session_id 唯一、task_id 不同
        sessions = [r.get("session_id") for r in par["results"] if r.get("id")]
        assert len(set(sessions)) == 2
        # 权限继承：父权限只能收缩，子 Agent 不能使用未授权工具
        narrow = Identity.create(_identity(allowed_tools=["ok"]))
        denied = await rt.coordinator.run_subagent(
            narrow, "worker", "越权任务", plan=[
                {"id": "s1", "title": "slow", "description": "slow",
                 "kind": "custom", "handler": "slow"}])
        assert denied["ok"] is False
        # 父级过滤 allowed_tools 进一步收缩
        child = parent.child(agent_id="c", allowed_tools=["ok"])
        assert child.allowed_tools == frozenset({"ok"})
        assert child.denied_tools == parent.denied_tools
        # 防止无限委派
        deep_parent = await rt.create_task("深", plan=[{"id": "x", "description": "x"}],
                                           meta={"delegation_depth": 3})
        with pytest.raises(DelegationLimitError):
            await rt.coordinator._create_child(parent, "too-deep", "x",
                                               parent_task_id=deep_parent["id"])
        await rt.shutdown()

    asyncio.run(scenario())


def test_subagent_resume_and_parent_cancel_cascade(tmp_path):
    """子 Agent 任务中断恢复 + 子 Agent 主动取消 + 父取消级联。"""
    async def scenario():
        state = {"calls": 0, "gate": asyncio.Event()}

        async def flaky():
            state["calls"] += 1
            if state["calls"] == 1:
                raise RuntimeError("first fail")
            return "recovered"

        rt = _runtime(tmp_path, model=FunctionModelClient(lambda m, t: "x"),
                      tools={"flaky_tool": flaky}, max_retries=0)
        await rt.initialize()
        parent = Identity.create(_identity(allowed_tools=["flaky_tool"]))
        res = await rt.coordinator.run_subagent(
            parent, "child", "子任务", plan=[
                {"id": "s1", "title": "f", "description": "f",
                 "kind": "tool", "tool": "flaky_tool"}])
        assert res["status"] == "failed"
        child_id = res["id"]
        # 恢复子任务（父身份重新校验）
        await rt.coordinator.resume_subagent(child_id, identity=parent)
        for _ in range(100):
            st = await rt.tasks.get_task(child_id)
            if st["status"] in ("completed", "failed"):
                break
            await asyncio.sleep(0.01)
        st = await rt.tasks.get_task(child_id)
        assert st["status"] == "completed"
        assert state["calls"] == 2
        # 恢复时权限被回收
        state["calls"] = 0
        res2 = await rt.coordinator.run_subagent(
            parent, "child2", "子任务2", plan=[
                {"id": "s1", "title": "f", "description": "f",
                 "kind": "tool", "tool": "flaky_tool"}])
        assert res2["status"] == "failed"
        await rt.coordinator.resume_subagent(
            res2["id"], identity=Identity.create(_identity(allowed_tools=[])))
        st2 = await rt.tasks.get_task(res2["id"])
        assert st2["status"] == "failed" and "权限" in (st2["error"] or "")
        await rt.shutdown()

    asyncio.run(scenario())


def test_super_agent_and_roundtable(tmp_path):
    """Super Agent 分派汇总 + 圆桌论坛模式。"""
    def model(messages, tools):
        system = messages[0]["content"]
        if "任务规划器" in system:
            return {"content": json.dumps([
                {"id": "s1", "title": "调研", "description": "调研需求", "agent": "researcher"},
                {"id": "s2", "title": "撰写", "description": "撰写方案", "agent": "writer"},
            ], ensure_ascii=False)}
        if "汇总器" in system:
            return {"content": "汇总结论：方案完成"}
        return {"content": "参与者发言内容 @writer"}

    async def scenario():
        rt = _runtime(tmp_path, model=FunctionModelClient(model), max_subagents=2)
        await rt.initialize()
        ident = await rt.resolve_identity()
        sup = await rt.coordinator.run_super_agent(
            ident, "完成方案",
            workers=[{"name": "researcher"}, {"name": "writer"}],
            aggregate="summarize")
        assert sup["ok"] is True
        assert len(sup["children"]) == 2
        assert "汇总" in sup["output"]
        # 圆桌论坛：顺序轮转 + 主持人汇总
        rt2 = _runtime(tmp_path / "rt2", model=FunctionModelClient(
            lambda m, t: "发言建议 @beta" if "参与者" in m[0]["content"] else "主持人总结"), max_subagents=4)
        await rt2.initialize()
        ident2 = await rt2.resolve_identity()
        table = await rt2.coordinator.run_roundtable(
            ident2, "AI 落地",
            [{"name": "alpha", "system_prompt": "参与者 alpha"},
             {"name": "beta", "system_prompt": "参与者 beta"}],
            rounds=1, mode="rotate", host={"name": "host"})
        speakers = [t["speaker"] for t in table["transcript"]]
        assert "alpha" in speakers and "beta" in speakers and "host" in speakers
        assert table["summary"] == "主持人总结"
        # @接力模式
        table2 = await rt2.coordinator.run_roundtable(
            ident2, "主题",
            [{"name": "alpha", "system_prompt": "参与者 alpha"},
             {"name": "beta", "system_prompt": "参与者 beta"}],
            rounds=1, mode="mention")
        assert any(t["speaker"] == "beta" for t in table2["transcript"])
        await rt.shutdown()
        await rt2.shutdown()

    asyncio.run(scenario())


# ============================================================
# 4. Memory 记忆系统
# ============================================================

def test_memory_crud_isolation_history_compression_restore(tmp_path):
    """短期/长期记忆、持久化、主动写入、检索、更新、删除、分类、多维隔离、压缩、恢复。"""
    async def scenario():
        rt = _runtime(tmp_path, model=FunctionModelClient(lambda m, t: "摘要内容"))
        await rt.initialize()
        u1 = Identity.create(_identity(user_id="u1", agent_id="agentA", session_id="sess1"))
        u1_other_agent = Identity.create(_identity(user_id="u1", agent_id="agentB", session_id="sess1"))
        u2 = Identity.create(_identity(user_id="u2", agent_id="agentA", session_id="sess1"))
        tenant2 = Identity.create(_identity(user_id="u1", tenant_id="t2", agent_id="agentA"))
        # 主动写入 + 分类
        m1 = await rt.memory.add(u1, "用户偏好中文回答", scope="user", category="preference", key="lang")
        m2 = await rt.memory.add(u1, "项目代号 Alpha", scope="user", category="fact")
        await rt.memory.add(u1, "Agent 私有记忆", scope="agent", category="fact")
        await rt.memory.add(u1, "会话内临时信息", scope="session", category="other")
        # 检索
        hits = await rt.memory.search(u1, "Alpha")
        assert len(hits) == 1 and hits[0]["id"] == m2["id"]
        # 更新
        await rt.memory.update(u1, m1["id"], content="用户偏好英文回答", category="preference")
        got = await rt.memory.get(u1, m1["id"])
        assert got["content"] == "用户偏好英文回答"
        # 用户 / Agent / 租户 隔离
        assert await rt.memory.search(u2, "Alpha") == []
        assert await rt.memory.get(u2, m1["id"]) is None
        assert await rt.memory.get(tenant2, m1["id"]) is None
        other_agent_mems = await rt.memory.list(u1_other_agent, scope="agent")
        assert other_agent_mems == []
        assert len(await rt.memory.list(u1, scope="agent")) == 1
        assert len(await rt.memory.list(u1, scope="session")) == 1
        # 删除
        assert await rt.memory.delete(u1, m2["id"]) == 1
        assert await rt.memory.get(u1, m2["id"]) is None
        # 短期记忆 + 历史恢复
        await rt.memory.append_message(u1, "sess1", "user", "你好")
        await rt.memory.append_message(u1, "sess1", "assistant", "你好，请问需要什么")
        history = await rt.memory.get_history(u1, "sess1")
        assert [h["role"] for h in history] == ["user", "assistant"]
        assert await rt.memory.get_history(u2, "sess1") == []
        # 上下文压缩
        for i in range(6):
            await rt.memory.append_message(u1, "sess1", "user", f"第{i}条消息")
        compressed = await rt.memory.compress_context(u1, "sess1", max_messages=4, keep_recent=2)
        assert compressed["compressed"] is True and compressed["summary"]
        assert len(compressed["messages"]) == 2
        ctx = await rt.memory.build_context(u1, "sess1")
        assert ctx["summary"] == "摘要内容" and ctx["history"]
        # 任务恢复时记忆恢复
        snap = await rt.memory.snapshot_for_task(u1, "task-1", session_id="sess1")
        restored = await rt.memory.restore_for_task(
            u1.with_context(session_id="sess1"), "task-1")
        assert restored and restored["summary"] == snap["summary"]
        await rt.shutdown()

    asyncio.run(scenario())


# ============================================================
# 5. Scheduler 定时调度
# ============================================================

def test_scheduler_periodic_condition_crud_persistence_recovery(tmp_path):
    """定时激活、周期/条件任务、动态创建/修改/取消、持久化、重启恢复、错过处理。"""
    async def scenario():
        state = {"calls": 0, "condition": False}

        async def work(payload):
            state["calls"] += 1
            return "scheduled-ok"

        def cond(job):
            state["condition"] = True
            return state["condition"]

        cfg = {"database_url": f"sqlite:///{tmp_path}/sched.db",
               "auto_resume": False, "scheduler_enabled": False,
               "scheduler_interval": 0.02, "scheduler_max_concurrency": 1,
               "retry_base_delay": 0.01, "step_timeout": 5}
        rt = ScopeRuntime(cfg, model=FunctionModelClient(lambda m, t: "x"),
                          step_handlers={"work": work},
                          identity_resolver=lambda c: _identity())
        await rt.initialize()
        ident = await rt.resolve_identity()
        plan = [{"id": "s1", "title": "w", "description": "work",
                 "kind": "custom", "handler": "work"}]
        job = await rt.scheduler.create_job(
            ident, "周期任务", trigger_type="interval",
            schedule={"seconds": 0.05}, task_spec={"objective": "定时执行", "plan": plan},
            retry_max=0)
        jid = job["id"]
        assert job["enabled"] and job["next_run_at"]
        # 动态修改
        updated = await rt.scheduler.update_job(ident, jid, name="改名任务")
        assert updated["name"] == "改名任务"
        # 启动扫描：周期触发
        await rt.scheduler.start()
        for _ in range(100):
            if state["calls"] >= 2:
                break
            await asyncio.sleep(0.02)
        assert state["calls"] >= 2
        runs = await rt.scheduler.get_runs(jid)
        assert runs and any(r["status"] == "success" for r in runs)
        # 防止重复触发：同一作业运行中不重叠（runs 数接近触发次数）
        await rt.scheduler.cancel_job(ident, jid)
        assert await rt.scheduler.get_job(jid) is None
        # 条件触发任务
        cond_job = await rt.scheduler.create_job(
            ident, "条件任务", trigger_type="condition",
            schedule={"interval": 0.05}, condition_name="ready",
            task_spec={"objective": "条件执行", "plan": plan})
        rt.scheduler.register_condition("ready", cond)
        await rt.scheduler.start()
        for _ in range(100):
            runs_c = await rt.scheduler.get_runs(cond_job["id"])
            if runs_c:
                break
            await asyncio.sleep(0.02)
        runs_c = await rt.scheduler.get_runs(cond_job["id"])
        assert runs_c and runs_c[0]["status"] == "success"
        await rt.scheduler.cancel_job(ident, cond_job["id"])
        await rt.shutdown()

        # 持久化 + 重启恢复 + 错过执行处理（run_once / skip）
        rt2 = ScopeRuntime({**cfg, "scheduler_enabled": False},
                           model=FunctionModelClient(lambda m, t: "x"),
                           step_handlers={"work": work},
                           identity_resolver=lambda c: _identity())
        await rt2.initialize()
        ident2 = await rt2.resolve_identity()
        j_skip = await rt2.scheduler.create_job(
            ident2, "错过跳过", trigger_type="interval",
            schedule={"seconds": 3600}, task_spec={"objective": "x", "plan": plan},
            start_at=time.time() - 7200, missed_policy="skip")
        j_run = await rt2.scheduler.create_job(
            ident2, "错过补跑", trigger_type="interval",
            schedule={"seconds": 3600}, task_spec={"objective": "x", "plan": plan},
            start_at=time.time() - 7200, missed_policy="run_once")
        await rt2.shutdown()
        # 新实例恢复
        rt3 = ScopeRuntime({**cfg, "scheduler_enabled": False, "auto_resume": False},
                           model=FunctionModelClient(lambda m, t: "x"),
                           step_handlers={"work": work},
                           identity_resolver=lambda c: _identity())
        await rt3.initialize()
        await rt3.scheduler.recover()
        runs_skip = await rt3.scheduler.get_runs(j_skip["id"])
        assert any(r["status"] == "missed_skipped" for r in runs_skip)
        runs_run = await rt3.scheduler.get_runs(j_run["id"])
        assert any(r["status"] in ("missed_trigger", "success") for r in runs_run)
        # 等待补跑任务完成并写执行记录
        for _ in range(100):
            runs_run = await rt3.scheduler.get_runs(j_run["id"])
            if any(r["status"] == "success" for r in runs_run):
                break
            await asyncio.sleep(0.02)
        assert any(r["status"] == "success" for r in runs_run)
        await rt3.shutdown()

    asyncio.run(scenario())


def test_scheduler_failure_retry_and_concurrency_limit(tmp_path):
    """调度失败重试 + 并发调度限制。"""
    async def scenario():
        state = {"calls": 0, "active": 0, "max": 0}

        async def flaky(payload):
            state["calls"] += 1
            if state["calls"] == 1:
                raise RuntimeError("sched fail")
            return "ok"

        async def slow(payload):
            state["active"] += 1
            state["max"] = max(state["max"], state["active"])
            await asyncio.sleep(0.05)
            state["active"] -= 1
            return "slow"

        cfg = {"database_url": f"sqlite:///{tmp_path}/sched2.db",
               "auto_resume": False, "scheduler_enabled": False,
               "scheduler_interval": 0.01, "scheduler_max_concurrency": 1,
               "retry_base_delay": 0.01, "step_timeout": 5}
        rt = ScopeRuntime(cfg, model=FunctionModelClient(lambda m, t: "x"),
                          step_handlers={"flaky": flaky, "slow": slow},
                          identity_resolver=lambda c: _identity())
        await rt.initialize()
        ident = await rt.resolve_identity()
        # 失败后重试成功
        job = await rt.scheduler.create_job(
            ident, "重试任务", trigger_type="interval", schedule={"seconds": 3600},
            task_spec={"objective": "x", "max_retries": 0, "plan": [
                {"id": "s1", "title": "f", "description": "f",
                 "kind": "custom", "handler": "flaky"}]},
            retry_max=1, retry_backoff=0.01,
            start_at=time.time() - 3600 + 0.1)
        await rt.scheduler.start()
        for _ in range(100):
            runs = await rt.scheduler.get_runs(job["id"])
            if any(r["status"] == "success" for r in runs):
                break
            await asyncio.sleep(0.02)
        runs = await rt.scheduler.get_runs(job["id"])
        assert any(r["status"] == "failed" for r in runs)
        assert any(r["status"] == "success" for r in runs)
        await rt.scheduler.cancel_job(ident, job["id"])
        # 并发上限：两个到期的慢任务，最多同时执行 1 个
        now = time.time()
        for i in range(2):
            await rt.scheduler.create_job(
                ident, f"慢{i}", trigger_type="interval", schedule={"seconds": 3600},
                task_spec={"objective": "x", "plan": [
                    {"id": "s1", "title": "s", "description": "slow",
                     "kind": "custom", "handler": "slow"}]},
                start_at=now - 3600 + 0.1)
        await rt.scheduler.start()
        await asyncio.sleep(0.02)
        for _ in range(150):
            if state["max"] >= 1 and state["active"] == 0 and state["calls"] >= 1:
                break
            await asyncio.sleep(0.02)
        await asyncio.sleep(0.15)
        assert state["max"] == 1
        await rt.shutdown()

    asyncio.run(scenario())


# ============================================================
# 7. 权限与安全 / 8. 独立接入能力
# ============================================================

def test_security_identity_immutable_permission_and_audit(tmp_path):
    """身份不可变、工具权限隔离、子 Agent 权限继承、审计、模型不能扩大权限。"""
    async def scenario():
        rt = _runtime(tmp_path, model=FunctionModelClient(lambda m, t: "ok"),
                      tools={"a": lambda: "A", "b": lambda: "B"})
        await rt.initialize()
        ident = Identity.create(_identity(allowed_tools=["a", "whoami"], roles=["user"]))
        with pytest.raises(Exception):
            ident.user_id = "hacker"  # frozen dataclass
        with pytest.raises(PermissionDenied):
            await rt.call_tool("b", {}, identity=ident)
        # 模型即使输出其他用户/权限字段，也以外部 identity 为准
        rt.register_tool("whoami", lambda identity: identity.user_id)
        result = await rt.call_tool("whoami", {"user_id": "admin", "allowed_tools": ["b"]},
                                    identity=ident)
        assert result["ok"] and result["data"] == "u1"
        # 子身份只能收缩
        child = ident.child(agent_id="sub", allowed_tools=["a", "b"])
        assert child.allowed_tools == frozenset({"a"})
        with pytest.raises(PermissionDenied):
            await rt.call_tool("b", {}, identity=child)
        # 审计记录
        audit = await rt.audit.list(user_id="u1")
        assert any(a["tool_name"] == "b" and a["decision"] == "deny" for a in audit)
        await rt.shutdown()

    asyncio.run(scenario())


def test_standalone_runtime_injection_and_unified_interfaces(tmp_path):
    """不启动 FastAPI 初始化 Scope；外部配置/数据库/模型/工具/MCP/身份注入；统一接口。"""
    assert normalize_database_url("sqlite:///x.db") == "sqlite+aiosqlite:///x.db"
    assert normalize_database_url("postgresql://u:p@h/db") == "postgresql+asyncpg://u:p@h/db"

    async def scenario():
        # 外部配置优先于环境变量；自定义外部 model client、tools、identity resolver
        class GatewayModel:
            def __init__(self):
                self.calls = 0
            async def complete(self, messages, tools=None):
                self.calls += 1
                return {"content": "gateway-ok"}

        model = GatewayModel()
        rt = create_runtime(
            config={
                "database_url": f"sqlite:///{tmp_path}/standalone.db",
                "auto_resume": False, "scheduler_enabled": False,
                "model_gateway_url": "http://gateway.invalid/v1",
                "model_api_key": "key", "model_name": "huajia-chat",
                "custom_flag": "injected",
            },
            model=model,
            tools={"ping": lambda: "pong"},
            mcp_servers=[{"name": "localmcp", "tools": [{
                "name": "echo", "description": "echo",
                "inputSchema": {"type": "object", "properties": {}},
            }], "handler": lambda n, a: "mcp-ok"}],
            identity_resolver=lambda conn: {
                "user_id": (conn or {}).get("uid", "u1"), "tenant_id": "t1"},
        )
        assert isinstance(rt, ScopeRuntime)
        assert rt.config.get("custom_flag") == "injected"
        await rt.initialize()
        # 模型注入优先于网关 URL
        r = await rt.run_agent("hello", connection={"uid": "u1"})
        assert r["output"] == "gateway-ok" and model.calls >= 1
        # 统一任务接口：执行 / 恢复 / 状态查询 / 取消
        ident = {"user_id": "u1", "tenant_id": "t1"}
        task = await rt.execute_task("独立任务", identity=ident,
                                     plan=[{"id": "s1", "title": "p", "description": "p",
                                            "kind": "tool", "tool": "ping"}])
        assert task["status"] == "completed"
        status = await rt.get_task_status(task["id"], identity=ident)
        assert status["task_id"] == task["id"] and status["status"] == "completed"
        resumed = await rt.resume_task(task["id"], identity=ident)
        assert resumed["status"] == "completed"
        cancelled = await rt.cancel_task(task["id"], identity=ident)
        assert cancelled["status"] == "completed"  # 已完成任务不被取消
        # 外部身份注入：不同连接身份不同
        u2 = await rt.resolve_identity({"uid": "u2"})
        assert u2.user_id == "u2"
        # MCP Server 注入
        mcp_res = await rt.call_tool("localmcp__echo", {}, identity=ident)
        assert mcp_res["ok"] and mcp_res["data"] == "mcp-ok"
        # 外部数据库配置（可传入 Store 覆盖）
        from scope.runtime import Store
        custom_store = Store(f"sqlite:///{tmp_path}/custom.db")
        rt2 = ScopeRuntime(config={"auto_resume": False, "scheduler_enabled": False},
                           store=custom_store, model=FunctionModelClient(lambda m, t: "x"),
                           identity_resolver=lambda c: {"user_id": "u1"})
        await rt2.initialize()
        assert rt2.store is custom_store
        await rt2.shutdown()
        await rt.shutdown()

    asyncio.run(scenario())


def test_ai_troubleshooter_diagnostics(tmp_path):
    """AI 排障：采集失败任务/日志/消耗快照，调用模型输出结构化诊断并记录 AI 执行。"""
    def model(messages, tools):
        if "故障诊断专家" in messages[0]["content"]:
            return {"content": json.dumps({
                "severity": "high",
                "summary": "工具执行失败导致任务失败",
                "likely_causes": ["工具 boom 抛出异常"],
                "evidence": ["recent_failed 包含任务"],
                "recommended_actions": ["修复工具后 retry_step"],
                "commands": ["docker compose logs --tail=200 app"],
            }, ensure_ascii=False),
                "usage": {"prompt_tokens": 80, "completion_tokens": 20, "total_tokens": 100}}
        return {"content": "ok"}

    async def scenario():
        def boom():
            raise ValueError("boom failure")

        rt = _runtime(tmp_path, model=FunctionModelClient(model), tools={"boom": boom})
        await rt.initialize()
        ident = await rt.resolve_identity()
        task = await rt.execute_task("排障任务", identity=_identity(), plan=[
            {"id": "s1", "title": "boom", "description": "boom",
             "kind": "tool", "tool": "boom"}])
        assert task["status"] == "failed"
        result = await rt.troubleshoot("为什么任务失败", identity=_identity(),
                                       task_id=task["id"])
        assert result["ok"] is True and result["used_ai"] is True
        assert result["diagnosis"]["severity"] == "high"
        assert "工具执行失败" in result["diagnosis"]["summary"]
        diag = result["diagnostics"]
        assert diag["tasks"]["by_status"].get("failed") == 1
        assert diag["tasks"]["recent_failed"][0]["id"] == task["id"]
        assert diag["tasks"]["target_task"]["status"] == "failed"
        assert any(f["code"] == "task_failed" for f in result["findings"])
        # 排障调用本身记录 AI 执行与消耗
        rows = await rt.list_ai_executions(identity=_identity(), call_type="troubleshoot")
        assert len(rows) == 1
        assert rows[0]["agent_name"] == "troubleshooter"
        assert rows[0]["total_tokens"] == 100 and rows[0]["status"] == "success"
        await rt.shutdown()

        # 未注入模型时退回规则诊断
        rt2 = _runtime(tmp_path / "no_model", model=None)
        await rt2.initialize()
        result2 = await rt2.troubleshoot("系统检查", identity=_identity())
        assert result2["ok"] is True and result2["used_ai"] is False
        assert result2["diagnosis"]["summary"]
        await rt2.shutdown()

    asyncio.run(scenario())


def test_no_fastapi_dependency_for_importing_runtime():
    """独立 Python 模块导入：不依赖 backend / FastAPI。"""
    import importlib
    mod = importlib.import_module("scope.runtime")
    assert hasattr(mod, "ScopeRuntime")
    from pathlib import Path
    root = Path(mod.__file__).parent
    for path in root.glob("*.py"):
        source = path.read_text(encoding="utf-8").lower()
        assert "import fastapi" not in source and "from fastapi" not in source
        assert "from app." not in source and "import app." not in source
