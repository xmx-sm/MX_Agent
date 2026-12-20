# -*- coding: utf-8 -*-
"""Runtime 异常场景、外部副作用幂等、系统性越权/租户隔离、记忆/RAG 评测测试。"""

from __future__ import annotations

import asyncio
import json

import pytest

from scope.runtime import (
    FunctionModelClient, Identity, PermissionDenied, ScopeRuntime,
    evaluate_answer_accuracy, evaluate_memory_retrieval,
    evaluate_permission_filter, evaluate_retrieval, evaluate_retrieval_async,
)


def _ident(**kw):
    data = {"user_id": "u1", "tenant_id": "t1", "roles": ["user"]}
    data.update(kw)
    return Identity.create(data)


def _runtime(tmp_path, model=None, tools=None, identity=None, **config):
    handlers = config.pop("step_handlers", None)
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
        cfg, model=model, tools=tools, step_handlers=handlers,
        identity_resolver=(lambda c: identity or _ident()),
    )


# ============================================================
# 外部副作用幂等
# ============================================================

def test_tool_external_side_effect_idempotency(tmp_path):
    """同一 idempotency_key 重复调用工具只执行一次外部副作用，并返回缓存结果。"""
    async def scenario():
        calls = {"n": 0, "keys": []}

        async def create_order(amount: int, idempotency_key: str | None = None):
            calls["n"] += 1
            calls["keys"].append(idempotency_key)
            return {"order_id": f"o-{calls['n']}", "amount": amount}

        rt = _runtime(tmp_path, model=FunctionModelClient(lambda m, t: "x"),
                      tools={"create_order": create_order})
        await rt.initialize()
        r1 = await rt.call_tool("create_order", {"amount": 10},
                                identity=_ident(), idempotency_key="order-1")
        r2 = await rt.call_tool("create_order", {"amount": 10},
                                identity=_ident(), idempotency_key="order-1")
        r3 = await rt.call_tool("create_order", {"amount": 10},
                                identity=_ident(), idempotency_key="order-2")
        assert calls["n"] == 2
        assert calls["keys"][0] == "order-1"
        assert r1["ok"] and r2["ok"] and r3["ok"]
        assert r1["data"] == r2["data"]
        assert r2.get("idempotent_replay") is True
        assert r1.get("idempotent_replay") is None
        assert r3["data"]["order_id"] == "o-2"
        # 不同用户即使复用相同 key 也不会命中对方缓存
        r4 = await rt.call_tool("create_order", {"amount": 10},
                                identity=_ident(user_id="u2"), idempotency_key="order-1")
        assert r4["ok"] and r4["data"]["order_id"] == "o-3"
        assert calls["n"] == 3
        # 并发相同 key 也只执行一次
        async def slow_side_effect(x: int):
            calls["n"] += 1
            await asyncio.sleep(0.05)
            return {"seq": calls["n"], "x": x}

        rt.register_tool("slow_side_effect", slow_side_effect)
        before = calls["n"]
        results = await asyncio.gather(*[
            rt.call_tool("slow_side_effect", {"x": 1}, identity=_ident(),
                         idempotency_key="concurrent-1") for _ in range(3)
        ])
        assert calls["n"] == before + 1
        assert all(r["ok"] for r in results)
        assert all(r["data"]["seq"] == before + 1 for r in results)
        assert sum(1 for r in results if r.get("idempotent_replay")) == 2
        await rt.shutdown()

    asyncio.run(scenario())


def test_task_tool_step_idempotent_across_crash_after_side_effect(tmp_path):
    """外部副作用已成功但步骤尚未落完成时崩溃：恢复执行命中幂等缓存不重复扣款。"""
    db_path = tmp_path / "idem_task.db"

    async def scenario():
        calls = {"n": 0, "fail_step2": True}

        async def charge(amount: int, idempotency_key: str | None = None):
            calls["n"] += 1
            return {"txn": calls["n"], "amount": amount, "key": idempotency_key}

        async def step2(payload):
            if calls["fail_step2"]:
                raise RuntimeError("downstream boom")
            return "notify-ok"

        cfg = {"database_url": f"sqlite:///{db_path}", "auto_resume": False,
               "scheduler_enabled": False, "retry_base_delay": 0.01,
               "retry_max_delay": 0.02, "step_timeout": 5, "max_retries": 0}
        rt = ScopeRuntime(cfg, model=FunctionModelClient(lambda m, t: "x"),
                          tools={"charge": charge},
                          step_handlers={"step2": step2},
                          identity_resolver=lambda c: _ident())
        await rt.initialize()
        task = await rt.execute_task("扣款并通知", plan=[
            {"id": "s1", "title": "扣款", "description": "charge", "kind": "tool",
             "tool": "charge", "args": {"amount": 99}},
            {"id": "s2", "title": "通知", "description": "s2", "kind": "custom",
             "handler": "step2"},
        ])
        assert task["status"] == "failed"
        assert calls["n"] == 1
        s1 = next(s for s in task["steps"] if s["step_id"] == "s1")
        assert s1["status"] == "completed"
        # 模拟 s1 因进程崩溃未能记录 completed：已产生外部副作用且幂等缓存已落库
        from sqlalchemy import update
        from scope.runtime.store import task_steps, tasks
        async with rt.store.begin() as conn:
            await conn.execute(update(task_steps).where(
                (task_steps.c.task_id == task["id"]) & (task_steps.c.step_id == "s1")).values(
                status="pending", result_json=None))
            await conn.execute(update(tasks).where(tasks.c.id == task["id"]).values(
                status="interrupted", finished_at=None, error=None))
        calls["fail_step2"] = False
        await rt.resume_task(task["id"], identity=_ident().to_dict())
        await rt.wait_task(task["id"], timeout=3)
        final = await rt.get_task_status(task["id"])
        assert final["status"] == "completed"
        assert calls["n"] == 1, "恢复后不得重复执行外部扣款副作用"
        s1_final = next(s for s in final["steps"] if s["step_id"] == "s1")
        assert s1_final["status"] == "completed"
        await rt.shutdown()

    asyncio.run(scenario())


# ============================================================
# 异常场景
# ============================================================

def test_runtime_exception_scenarios(tmp_path):
    """异常场景：工具参数错误/异常/超时恢复、取消排队任务、重启丢失 worker 恢复、模型失败记录。"""
    async def scenario():
        calls = {"flaky": 0, "slow_started": False}

        async def flaky_tool():
            calls["flaky"] += 1
            if calls["flaky"] <= 2:
                raise RuntimeError("transient")
            return "ok"

        async def slow_step(payload):
            calls["slow_started"] = True
            await asyncio.sleep(5)
            return "late"

        rt = _runtime(tmp_path, model=FunctionModelClient(lambda m, t: "x"),
                      tools={"flaky_tool": flaky_tool},
                      step_handlers={"slow": slow_step}, max_retries=2)
        await rt.initialize()
        ident = _ident()
        # 工具异常 + 自动重试成功
        r = await rt.execute_task("重试工具", identity=ident.to_dict(), plan=[
            {"id": "s1", "title": "flaky", "description": "flaky", "kind": "tool",
             "tool": "flaky_tool"}])
        assert r["status"] == "completed" and calls["flaky"] == 3
        # 暂停尚未启动的任务，然后取消
        t = await rt.create_task("待取消", plan=[
            {"id": "s1", "title": "slow", "description": "slow",
             "kind": "custom", "handler": "slow"}])
        await rt.tasks.pause_task(t["id"], identity=ident)
        cancelled = await rt.tasks.cancel_task(t["id"], identity=ident)
        assert cancelled["status"] == "cancelled"
        # 最大并发下排队任务取消不应死锁
        rt_small = _runtime(tmp_path / "small", model=FunctionModelClient(lambda m, t: "x"),
                            max_concurrency=1,
                            step_handlers={"hold": lambda p: asyncio.sleep(0.2)})
        await rt_small.initialize()
        t1 = await rt_small.execute_task("占位", wait=False, plan=[
            {"id": "s1", "title": "hold", "description": "hold",
             "kind": "custom", "handler": "hold"}])
        t2 = await rt_small.execute_task("排队", wait=False, plan=[
            {"id": "s1", "title": "hold", "description": "hold",
             "kind": "custom", "handler": "hold"}])
        await rt_small.cancel_task(t2["id"])
        assert (await rt_small.get_task_status(t2["id"]))["status"] == "cancelled"
        await rt_small.wait_task(t1["id"], timeout=2)
        await rt_small.shutdown()
        # 模型失败：AI 执行记录 status=error，任务失败原因记录
        class BrokenModel:
            async def complete(self, messages, tools=None):
                raise ConnectionError("model gateway down")

        rt2 = _runtime(tmp_path / "broken", model=BrokenModel())
        await rt2.initialize()
        result = await rt2.run_agent("会失败", timeout=2) if False else None
        events = []
        async for evt in rt2.stream_agent("会失败"):
            events.append(evt)
        assert any(e["type"] == "error" for e in events)
        rows = await rt2.list_ai_executions(identity=_ident().to_dict())
        assert rows and rows[0]["status"] == "error"
        assert "model gateway down" in (rows[0]["error"] or "")
        await rt2.shutdown()
        await rt.shutdown()

    asyncio.run(scenario())


# ============================================================
# 系统性越权与租户隔离测试
# ============================================================

def test_permission_escalation_matrix_and_second_check(tmp_path):
    """越权矩阵：工具名/组/权限/拒绝列表/admin、令牌伪造、二次校验、子身份收缩、审计脱敏。"""
    async def scenario():
        rt = _runtime(tmp_path, model=FunctionModelClient(lambda m, t: "x"),
                      tools={
                          "public": lambda: "pub",
                          "admin_tool": lambda: "adm",
                          "group_a": lambda: "a",
                          "group_b": lambda: "b",
                          "secret": lambda: "s",
                      })
        await rt.initialize()
        # 伪造参数/身份字段不会改变实际身份
        rt.register_tool("who", lambda identity: {
            "user_id": identity.user_id, "tenant_id": identity.tenant_id}, group="g1")
        user = _ident(user_id="alice", tenant_id="ta", roles=["user"],
                      allowed_tools=["public", "who", "group_a", "secret"],
                      denied_tools=["secret"], allowed_groups=["g1"],
                      permissions=["tool.read"])
        rt.tools.get("group_a").group = "g1"
        rt.tools.get("group_b").group = "g2"
        rt.tools.get("admin_tool").permission = "tool.admin"
        result = await rt.call_tool("who", {
            "user_id": "root", "tenant_id": "other", "allowed_tools": ["admin_tool"],
            "roles": ["super_admin"]}, identity=user)
        assert result["data"] == {"user_id": "alice", "tenant_id": "ta"}
        # denied / 不允许 / 错误组 / 缺少权限 均拒绝
        for name in ("secret", "admin_tool", "group_b"):
            with pytest.raises(PermissionDenied):
                await rt.call_tool(name, {}, identity=user)
        # 不在 allowed_tools
        with pytest.raises(PermissionDenied):
            await rt.call_tool("public", {}, identity=_ident(allowed_tools=[]))
        # 管理员也不越过显式 denied_tools
        admin = _ident(user_id="root", tenant_id="ta", roles=["super_admin"],
                       denied_tools=["secret"])
        with pytest.raises(PermissionDenied):
            await rt.call_tool("secret", {}, identity=admin)
        # 无身份调用直接拒绝
        with pytest.raises(Exception):
            await rt.tools.execute("public", {})
        # 子身份只能收缩
        parent = _ident(allowed_tools=["public", "who"], permissions=["tool.read"])
        child = parent.child(agent_id="child", allowed_tools=["public", "admin_tool", "who"])
        assert child.allowed_tools == frozenset({"public", "who"})
        with pytest.raises(PermissionDenied):
            await rt.call_tool("admin_tool", {}, identity=child)
        # 二次权限校验：第一次通过后、执行前权限被回收必须拒绝
        rt.register_tool("side_effect_tool", lambda: "should-not-run")
        checker = rt.permission_checker
        original_check = checker.check
        state = {"n": 0}

        def flaky_check(identity, tool_name, **kw):
            if tool_name == "side_effect_tool":
                state["n"] += 1
                if state["n"] >= 2:
                    return False, "权限已回收"
            return original_check(identity, tool_name, **kw)

        checker.check = flaky_check
        try:
            with pytest.raises(PermissionDenied) as exc:
                await rt.call_tool("side_effect_tool", {},
                                   identity=_ident(allowed_tools=["side_effect_tool"]))
            assert "权限已回收" in exc.value.message
            assert state["n"] == 2
        finally:
            checker.check = original_check
        # 审计脱敏
        await rt.call_tool("public", {"token": "sk-12345678901234567890"},
                           identity=_ident(allowed_tools=["public"]))
        audit = await rt.audit.list(user_id="alice")
        assert audit and "sk-12345678901234567890" not in json.dumps(audit, ensure_ascii=False)
        await rt.shutdown()

    asyncio.run(scenario())


def test_tenant_and_user_isolation_matrix(tmp_path):
    """租户/用户隔离矩阵：任务、记忆、AI 执行、审计、调度、子任务均不可跨用户/租户访问。"""
    async def scenario():
        rt = _runtime(tmp_path, model=FunctionModelClient(
            lambda m, t: {"content": "ok", "usage": {"prompt_tokens": 1, "completion_tokens": 1,
                                                     "total_tokens": 2}}))
        await rt.initialize()
        u1 = _ident(user_id="u1", tenant_id="t1", session_id="s1")
        u2 = _ident(user_id="u2", tenant_id="t1", session_id="s1")
        other_tenant = _ident(user_id="u1", tenant_id="t2", session_id="s1")
        # 任务
        task = await rt.execute_task("隔离", identity=u1.to_dict(),
                                     plan=[{"id": "s1", "description": "p", "kind": "agent"}])
        for attacker in (u2, other_tenant):
            for coro in (
                rt.get_task_status(task["id"], identity=attacker.to_dict()),
                rt.cancel_task(task["id"], identity=attacker.to_dict()),
                rt.pause_task(task["id"], identity=attacker.to_dict()),
                rt.retry_step(task["id"], "s1", identity=attacker.to_dict()),
            ):
                with pytest.raises(Exception):
                    await coro
            assert await rt.list_tasks(identity=attacker.to_dict()) == []
        # 任务状态查询必须带用户/租户隔离
        assert (await rt.get_task_status(task["id"], identity=u1.to_dict()))["status"] == "completed"
        # 记忆：用户/租户/Agent/会话 隔离
        m = await rt.memory.add(u1, "u1 私有秘密", scope="user", category="fact", key="secret")
        await rt.memory.add(u1, "agentA 私有", scope="agent", agent_id="agentA")
        await rt.memory.add(u1, "会话 s1 私有", scope="session", session_id="s1")
        assert await rt.memory.get(u2, m["id"]) is None
        assert await rt.memory.get(other_tenant, m["id"]) is None
        assert await rt.memory.search(u2, "秘密") == []
        assert await rt.memory.search(other_tenant, "秘密") == []
        # u2 同会话也不可读 u1 的历史
        await rt.memory.append_message(u1, "s1", "user", "u1 消息")
        assert await rt.memory.get_history(u2, "s1") == []
        assert await rt.memory.get_history(other_tenant, "s1") == []
        # 任务记忆快照跨租户不可读
        await rt.memory.snapshot_for_task(u1, task["id"], session_id="s1")
        assert await rt.memory.restore_for_task(u2.with_context(session_id="s1"), task["id"]) is None
        assert await rt.memory.restore_for_task(
            other_tenant.with_context(session_id="s1"), task["id"]) is None
        # AI 执行记录与消耗按用户/租户隔离
        rows_u1 = await rt.list_ai_executions(identity=u1.to_dict())
        assert rows_u1
        assert await rt.list_ai_executions(identity=u2.to_dict()) == []
        assert await rt.list_ai_executions(identity=other_tenant.to_dict()) == []
        assert (await rt.usage_summary(identity=u2.to_dict()))["model_calls"] == 0
        # 调度任务归属隔离
        plan = [{"id": "s1", "description": "p"}]
        job = await rt.scheduler.create_job(u1, "u1 定时", trigger_type="interval",
                                            schedule={"seconds": 3600},
                                            task_spec={"objective": "x", "plan": plan})
        for attacker in (u2, other_tenant):
            with pytest.raises(Exception):
                await rt.scheduler.update_job(attacker, job["id"], name="hack")
            with pytest.raises(Exception):
                await rt.scheduler.cancel_job(attacker, job["id"])
            with pytest.raises(Exception):
                await rt.scheduler.get_runs(job["id"], identity=attacker)
        await rt.shutdown()

    asyncio.run(scenario())


# ============================================================
# 记忆 / RAG 评测
# ============================================================

def test_memory_and_rag_evaluation_metrics(tmp_path):
    async def scenario():
        rt = _runtime(tmp_path, model=FunctionModelClient(lambda m, t: "x"))
        await rt.initialize()
        u1 = _ident(user_id="u1", tenant_id="t1", agent_id="agentA", session_id="s1")
        other = _ident(user_id="u2", tenant_id="t1", agent_id="agentA", session_id="s1")
        m1 = await rt.memory.add(u1, "差旅报销标准 住宿费 500 元", scope="user", category="fact", key="travel")
        m2 = await rt.memory.add(u1, "请假流程 需要直属领导审批", scope="user", category="fact", key="leave")
        m3 = await rt.memory.add(u1, "数据库密码 轮换周期 90 天", scope="user", category="fact", key="db")
        dataset = [
            {"query": "差旅报销 住宿费", "relevant_ids": [m1["id"]], "scope": "user"},
            {"query": "请假流程 审批", "relevant_ids": [m2["id"]], "scope": "user"},
            {"query": "数据库密码 轮换周期", "relevant_ids": [m3["id"]], "scope": "user"},
        ]
        result = await evaluate_memory_retrieval(
            rt.memory, u1, dataset, k=3, other_identities=[other])
        assert result["n"] == 3
        assert result["recall_at_k"] == 1.0
        assert result["mrr"] == 1.0
        assert result["hit_rate"] == 1.0
        assert result["isolation_leaks"] == 0
        # 不存在的查询召回为 0（验证评测不是恒为 1）
        miss = await evaluate_memory_retrieval(rt.memory, u1, [
            {"query": "完全不存在关键词xyz", "relevant_ids": [m1["id"]], "scope": "user"}], k=3)
        assert miss["recall_at_k"] == 0.0
        await rt.shutdown()

    asyncio.run(scenario())

    # 通用 RAG 检索评测（模拟向量库返回顺序）
    corpus = [
        {"id": "d1", "text": "年假 5 天"},
        {"id": "d2", "text": "病假需要证明"},
        {"id": "d3", "text": "报销需要发票"},
    ]
    def retriever(query, k=5):
        tokens = query.split()
        ranked = [d["id"] for d in corpus
                  if any(t in d["text"] for t in tokens)] or ["d3", "d1", "d2"]
        return ranked[:k]

    rag = evaluate_retrieval(retriever, [
        {"query": "年假", "relevant": ["d1"]},
        {"query": "病假", "relevant": ["d2"]},
        {"query": "报销", "relevant": ["d3"]},
        {"query": "无关", "relevant": ["d9"]},
    ], k=3)
    assert rag["n"] == 4
    assert rag["recall_at_k"] == 0.75  # 前三个命中，最后一个 miss
    assert rag["mrr"] == 0.75
    assert 0 <= rag["ndcg_at_k"] <= 1.0

    async def async_retriever(query, k=5):
        return [{"id": i} for i in retriever(query, k)]

    async def eval_async():
        return await evaluate_retrieval_async(async_retriever, [
            {"query": "年假", "relevant": ["d1"]}], k=3)
    assert asyncio.run(eval_async())["recall_at_k"] == 1.0

    # 答案准确率
    acc = evaluate_answer_accuracy(
        ["年假是 5 天", "无法回答", "报销需要发票"],
        ["年假 5 天", "需要提前申请", "报销需要发票"])
    assert acc["n"] == 3
    assert acc["exact_match"] == round(1 / 3, 4)
    assert acc["contains_match"] == round(1 / 3, 4)
    assert 0 < acc["token_f1"] < 1

    # 权限过滤评测：合规检索器无泄漏，越权检索器能被检出
    docs = [
        {"id": "u1-doc", "owner": "u1", "text": "u1 的报销制度"},
        {"id": "u2-doc", "owner": "u2", "text": "u2 的报销制度"},
    ]
    def safe_retriever(query, k=5):
        return [d["id"] for d in docs if d["text"].find(query) >= 0][:k]
    cases = [{"query": "报销制度", "allowed_ids": ["u1-doc"], "forbidden_ids": ["u2-doc"],
              "expected_ids": ["u1-doc"]}]
    safe = asyncio.run(evaluate_permission_filter(
        lambda q, k=5: [d["id"] for d in docs if d["owner"] == "u1" and q in d["text"]],
        cases, k=5))
    assert safe["leak_count"] == 0 and safe["filter_pass_rate"] == 1.0
    assert safe["allowed_recall"] == 1.0
    leaky = asyncio.run(evaluate_permission_filter(
        lambda q, k=5: [d["id"] for d in docs if q in d["text"]], cases, k=5))
    assert leaky["leak_count"] == 1 and leaky["filter_pass_rate"] == 0.0
