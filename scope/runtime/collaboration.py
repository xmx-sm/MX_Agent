# -*- coding: utf-8 -*-
"""A2A / 多 Agent 协作：伙伴注册、消息通信、子 Agent 同步/异步/并行、Super Agent、圆桌。"""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from typing import Any, Callable, Dict, List, Optional

from .llm import normalize_response

from sqlalchemy import and_, select, update

from .agent_engine import AgentDefinition
from .errors import ConfigError, DelegationLimitError, TaskNotFound
from .security import Identity
from .store import Store, _json_dump, _json_load, peer_messages, peers


class PeerRegistry:
    """伙伴 Agent 注册与管理 + 消息通信。"""

    def __init__(self, store: Store, *, timeout: float = 30.0):
        self.store = store
        self.timeout = timeout
        self.handlers: Dict[str, Callable[..., Any]] = {}

    async def register(self, peer_id: str, *, name: str = "", kind: str = "local",
                       endpoint: str = "", config: Dict[str, Any] | None = None,
                       enabled: bool = True) -> Dict[str, Any]:
        pid = str(peer_id or "").strip()
        if not pid:
            raise ConfigError("伙伴 Agent 缺少 peer_id")
        now = time.time()
        row = {
            "peer_id": pid, "name": name or pid, "kind": str(kind or "local"),
            "endpoint": endpoint or "", "config_json": _json_dump(config or {}),
            "enabled": bool(enabled), "created_at": now, "updated_at": now,
        }
        existing = await self.store.fetch_one(select(peers).where(peers.c.peer_id == pid))
        if existing:
            await self.store.update_rows(peers, peers.c.peer_id == pid, {
                "name": row["name"], "kind": row["kind"], "endpoint": row["endpoint"],
                "config_json": row["config_json"], "enabled": row["enabled"],
                "updated_at": now,
            })
        else:
            await self.store.insert(peers, row)
        return await self.get(pid) or row

    async def unregister(self, peer_id: str) -> bool:
        return await self.store.delete_rows(peers, peers.c.peer_id == str(peer_id)) > 0

    async def get(self, peer_id: str) -> Optional[Dict[str, Any]]:
        row = await self.store.fetch_one(select(peers).where(peers.c.peer_id == str(peer_id)))
        return self._decode(row) if row else None

    async def list(self, *, enabled_only: bool = False) -> List[Dict[str, Any]]:
        stmt = select(peers)
        if enabled_only:
            stmt = stmt.where(peers.c.enabled == True)  # noqa: E712
        rows = await self.store.fetch_all(stmt.order_by(peers.c.peer_id))
        return [self._decode(r) for r in rows]

    async def send_message(self, identity: Identity, *, from_agent: str, to_agent: str,
                           content: Any, session_id: str = "", task_id: str | None = None,
                           message_id: str | None = None) -> Dict[str, Any]:
        """Agent 间消息通信；远程伙伴通过 HTTP POST 转发，本地伙伴落库/回调。"""
        peer = await self.get(to_agent)
        if peer is None:
            raise TaskNotFound(f"伙伴 Agent 不存在: {to_agent}")
        if not peer.get("enabled", True):
            raise ConfigError(f"伙伴 Agent 已禁用: {to_agent}")
        mid = message_id or uuid.uuid4().hex
        now = time.time()
        payload = {
            "message_id": mid, "from": from_agent, "to": to_agent,
            "session_id": session_id, "task_id": task_id, "content": content,
            "identity": {"user_id": identity.user_id, "tenant_id": identity.tenant_id},
            "timestamp": now,
        }
        status = "delivered"
        error = None
        try:
            kind = peer.get("kind") or "local"
            if kind in ("remote", "a2a", "http") and peer.get("endpoint"):
                import httpx
                async with httpx.AsyncClient(timeout=self.timeout) as client:
                    resp = await client.post(peer["endpoint"], json=payload,
                                             headers={"Content-Type": "application/json"})
                    resp.raise_for_status()
                status = "sent"
            elif peer["peer_id"] in self.handlers:
                out = self.handlers[peer["peer_id"]](payload)
                if asyncio.iscoroutine(out):
                    out = await out
                status = "replied"
                payload["reply"] = out
        except Exception as e:
            status = "failed"
            error = f"{type(e).__name__}: {e}"
        row = {
            "message_id": mid, "from_agent": from_agent, "to_agent": to_agent,
            "session_id": session_id or "", "task_id": task_id,
            "content_json": _json_dump(content), "status": status, "created_at": now,
        }
        await self.store.insert(peer_messages, row)
        return {**row, "content": content, "error": error,
                "payload": payload if status == "replied" else None}

    async def inbox(self, to_agent: str, *, limit: int = 50) -> List[Dict[str, Any]]:
        rows = await self.store.fetch_all(
            select(peer_messages).where(peer_messages.c.to_agent == to_agent)
            .order_by(peer_messages.c.id.desc()).limit(max(1, int(limit))))
        out = []
        for r in rows:
            r = dict(r)
            r["content"] = _json_load(r.pop("content_json", None), None)
            out.append(r)
        return out

    @staticmethod
    def _decode(row: Dict[str, Any]) -> Dict[str, Any]:
        row = dict(row)
        row["config"] = _json_load(row.pop("config_json", None), {})
        return row


class MultiAgentCoordinator:
    """多 Agent 协调：子 Agent 创建/调用、并行、汇总、权限继承、深度与并发限制。"""

    def __init__(self, runtime: Any):
        self.runtime = runtime
        self.store: Store = runtime.store
        self.peers = PeerRegistry(runtime.store)
        self._sub_semaphore = asyncio.Semaphore(max(1, int(runtime.config.max_subagents)))
        self._background: Dict[str, asyncio.Task] = {}

    def register_peer_handler(self, peer_id: str, handler: Callable[..., Any]) -> None:
        self.peers.handlers[str(peer_id)] = handler

    # ── 子 Agent ─────────────────────────────────────────────
    async def _parent_depth(self, parent_task_id: str | None) -> int:
        if not parent_task_id:
            return 0
        try:
            parent = await self.runtime.tasks.get_task(parent_task_id)
        except Exception:
            return 0
        meta = parent.get("meta") or {}
        return int(meta.get("delegation_depth") or 0)

    async def _create_child(self, identity: Identity, name: str, objective: str, *,
                            plan: List[Dict[str, Any]] | None = None,
                            parent_task_id: str | None = None,
                            allowed_tools: Any = None,
                            agent_version: str | None = None,
                            timeout_seconds: float | None = None,
                            meta: Dict[str, Any] | None = None) -> Dict[str, Any]:
        if not str(name or "").strip():
            raise ConfigError("子 Agent 缺少 name")
        if not str(objective or "").strip():
            raise ConfigError("子 Agent 缺少任务目标")
        parent_depth = await self._parent_depth(parent_task_id)
        depth = parent_depth + 1
        max_depth = int(self.runtime.config.max_delegation_depth)
        if depth > max_depth:
            raise DelegationLimitError(f"委派层级超过上限 {max_depth}", details={"depth": depth})
        # 权限继承：只能收缩
        child_identity = identity.child(
            agent_id=name,
            session_id=f"sub:{parent_task_id or 'root'}:{name}:{uuid.uuid4().hex[:10]}",
            allowed_tools=allowed_tools,
        )
        child_meta = dict(meta or {})
        child_meta.update({
            "is_subagent": True, "subagent_name": name,
            "delegation_depth": depth, "parent_depth": parent_depth,
            "parent_session_id": identity.session_id,
        })
        return await self.runtime.tasks.create_task(
            child_identity, objective, plan=plan,
            session_id=child_identity.session_id, agent_id=name,
            agent_version=agent_version, parent_task_id=parent_task_id,
            timeout_seconds=timeout_seconds, meta=child_meta,
        )

    async def _execute_child(self, task_id: str, identity: Identity) -> Dict[str, Any]:
        await self._sub_semaphore.acquire()
        try:
            await self.runtime.tasks.start_task(task_id, identity=None, wait=True)
            return await self.runtime.tasks.get_task(task_id)
        except Exception as e:
            # 子 Agent 异常处理：返回结构化失败结果，不拖垮主流程
            try:
                task = await self.runtime.tasks.get_task(task_id)
            except Exception:
                task = {"id": task_id}
            task["ok"] = False
            task["error"] = getattr(e, "message", f"{type(e).__name__}: {e}")
            return task
        finally:
            self._sub_semaphore.release()

    async def run_subagent(self, identity: Identity, name: str, objective: str, *,
                           plan: List[Dict[str, Any]] | None = None,
                           parent_task_id: str | None = None,
                           allowed_tools: Any = None,
                           agent_version: str | None = None,
                           timeout_seconds: float | None = None,
                           background: bool = False,
                           meta: Dict[str, Any] | None = None) -> Dict[str, Any]:
        child = await self._create_child(
            identity, name, objective, plan=plan, parent_task_id=parent_task_id,
            allowed_tools=allowed_tools, agent_version=agent_version,
            timeout_seconds=timeout_seconds, meta=meta)
        tid = child["id"]
        if background:
            worker = asyncio.create_task(self._execute_child(tid, identity))
            self._background[tid] = worker
            worker.add_done_callback(lambda _w, _tid=tid: self._background.pop(_tid, None))
            return {"ok": True, "task_id": tid, "status": "pending", "background": True,
                    "child_identity": {"agent_id": name, "session_id": child["session_id"]}}
        result = await self._execute_child(tid, identity)
        result["ok"] = result.get("status") == "completed"
        return result

    async def wait_subagent(self, task_id: str, timeout: float | None = None) -> Dict[str, Any]:
        worker = self._background.get(str(task_id))
        if worker is not None:
            try:
                await asyncio.wait_for(asyncio.shield(worker), timeout=timeout)
            except asyncio.TimeoutError:
                pass
            except asyncio.CancelledError:
                pass
        task = await self.runtime.tasks.get_task(str(task_id))
        task["ok"] = task.get("status") == "completed"
        return task

    async def cancel_subagent(self, task_id: str, identity: Identity | None = None) -> Dict[str, Any]:
        return await self.runtime.tasks.cancel_task(task_id, identity=identity)

    async def resume_subagent(self, task_id: str, identity: Identity | None = None) -> Dict[str, Any]:
        return await self.runtime.tasks.resume_task(task_id, identity=identity)

    async def run_parallel(self, identity: Identity, jobs: List[Dict[str, Any]], *,
                           parent_task_id: str | None = None,
                           aggregate: str = "concat") -> Dict[str, Any]:
        """并行执行多个子 Agent，结果统一汇总；单个失败不影响其他。"""
        if not jobs:
            return {"ok": True, "results": [], "output": ""}
        limit = self._sub_semaphore

        async def _one(job: Dict[str, Any]) -> Dict[str, Any]:
            try:
                child = await self._create_child(
                    identity,
                    str(job.get("name") or job.get("agent") or "worker"),
                    str(job.get("objective") or job.get("task") or ""),
                    plan=job.get("plan"), parent_task_id=parent_task_id or job.get("parent_task_id"),
                    allowed_tools=job.get("allowed_tools"),
                    agent_version=job.get("agent_version"),
                    timeout_seconds=job.get("timeout_seconds"),
                    meta={"parallel_job": True, **(job.get("meta") or {})},
                )
                result = await self._execute_child(child["id"], identity)
                result["ok"] = result.get("status") == "completed"
                return result
            except Exception as e:
                return {"ok": False, "error": getattr(e, "message", f"{type(e).__name__}: {e}"),
                        "name": job.get("name") or job.get("agent")}
        results = await asyncio.gather(*[_one(j) for j in jobs], return_exceptions=False)
        # 汇总
        outputs = []
        for r in results:
            if r.get("ok") and isinstance(r.get("result"), dict):
                outputs.append(r["result"].get("output") or r["result"].get("result") or "")
            elif r.get("ok"):
                outputs.append(str(r.get("result") or ""))
            else:
                outputs.append(f"[失败:{r.get('name') or r.get('id')}] {r.get('error')}")
        if aggregate == "summarize":
            summary = await self.summarize(identity, [str(o) for o in outputs])
        else:
            summary = "\n\n".join(str(o) for o in outputs)
        ok = all(r.get("ok") for r in results)
        return {
            "ok": ok, "results": results, "output": summary,
            "failed_count": sum(1 for r in results if not r.get("ok")),
        }

    async def summarize(self, identity: Identity, outputs: List[str], *,
                        objective: str = "") -> str:
        model = self.runtime.model
        if model is None:
            return "\n\n".join(outputs)
        summary_messages = [
            {"role": "system", "content": "你是多 Agent 结果汇总器，合并结果、去重并提炼结论。"},
            {"role": "user", "content": (f"目标任务：{objective}\n\n" if objective else "")
             + "各子 Agent 结果：\n" + "\n---\n".join(o[:4000] for o in outputs)},
        ]
        started = time.perf_counter()
        try:
            raw = model.complete(summary_messages)
            if asyncio.iscoroutine(raw):
                raw = await raw
            resp = normalize_response(raw)
            content = getattr(resp, "content", None)
            await self.runtime.record_ai_execution(
                identity, agent_name="summarizer", call_type="summary", turn=0,
                messages=summary_messages, response=resp,
                duration_ms=(time.perf_counter() - started) * 1000)
            if content:
                return str(content)
        except Exception as exc:
            await self.runtime.record_ai_execution(
                identity, agent_name="summarizer", call_type="summary", turn=0,
                messages=summary_messages, status="error",
                error=f"{type(exc).__name__}: {exc}",
                duration_ms=(time.perf_counter() - started) * 1000)
        return "\n\n".join(outputs)

    # ── Super Agent ──────────────────────────────────────────
    async def run_super_agent(self, identity: Identity, objective: str, *,
                              workers: List[Dict[str, Any]] | None = None,
                              plan: List[Dict[str, Any]] | None = None,
                              parent_task_id: str | None = None,
                              aggregate: str = "summarize") -> Dict[str, Any]:
        """超级 Agent：规划 → 分派给子 Agent/伙伴 → 汇总。"""
        if plan is None:
            steps = await self.runtime.engine.plan_task(objective, identity)
        else:
            steps = list(plan)
        workers = workers or [{"name": "worker", "description": "通用执行者"}]
        jobs: List[Dict[str, Any]] = []
        for i, step in enumerate(steps, 1):
            if isinstance(step, str):
                step = {"title": step, "description": step}
            step = dict(step)
            assigned = step.get("agent") or step.get("worker")
            if not assigned:
                assigned = workers[(i - 1) % len(workers)].get("name") or "worker"
            desc = str(step.get("description") or step.get("title") or step)
            jobs.append({
                "name": assigned,
                "objective": desc,
                "plan": None,
                "agent_version": step.get("agent_version"),
                "allowed_tools": step.get("allowed_tools"),
                "meta": {"super_agent": True, "step": step},
            })
        # 如果步骤指定了直接工具，用 tool 类型计划交给子 Agent 执行
        for job, step in zip(jobs, steps):
            if isinstance(step, dict) and step.get("tool"):
                job["plan"] = [{
                    "id": "step_1", "title": job["objective"][:60],
                    "description": job["objective"], "kind": "tool",
                    "tool": step["tool"], "args": step.get("args") or {},
                }]
        parallel = await self.run_parallel(
            identity, jobs, parent_task_id=parent_task_id, aggregate=aggregate)
        return {
            "ok": parallel.get("ok", False),
            "objective": objective,
            "plan": steps,
            "children": parallel.get("results"),
            "output": parallel.get("output"),
            "failed_count": parallel.get("failed_count", 0),
        }

    # ── 圆桌论坛 ─────────────────────────────────────────────
    async def run_roundtable(self, identity: Identity, topic: str,
                             participants: List[Dict[str, Any]], *,
                             rounds: int = 2, mode: str = "rotate",
                             host: Dict[str, Any] | None = None,
                             session_id: str | None = None) -> Dict[str, Any]:
        """圆桌论坛：@接力 / 顺序轮转发言 + 主持人汇总。"""
        if not participants:
            raise ConfigError("圆桌至少需要一名参与者")
        if mode not in ("rotate", "mention"):
            raise ConfigError("圆桌模式只支持 rotate / mention")
        names = [str(p.get("name") or f"agent{i}") for i, p in enumerate(participants, 1)]
        base_session = session_id or f"roundtable:{uuid.uuid4().hex[:10]}"
        transcript: List[Dict[str, Any]] = []
        order = list(range(len(participants)))
        current = 0
        for round_idx in range(1, max(1, int(rounds)) + 1):
            spoken = 0
            while spoken < len(participants):
                p = participants[order[current]]
                pname = names[order[current]]
                p_identity = identity.child(agent_id=pname,
                                            session_id=f"{base_session}:{pname}",
                                            allowed_tools=p.get("allowed_tools"))
                history = "\n".join(
                    f"{m['speaker']}: {m['content']}" for m in transcript[-12:])
                prompt = (
                    f"圆桌论坛主题：{topic}\n第 {round_idx} 轮，你是 {pname}。\n"
                    f"已有发言：\n{history or '（暂无）'}\n\n"
                    "请发表你的观点（简洁、有信息量）。"
                )
                agent_def = None
                if self.runtime.agents is not None:
                    agent_def = await self.runtime.agents.get_agent(pname)
                if agent_def is None:
                    agent_def = AgentDefinition(name=pname,
                                                system_prompt=str(p.get("system_prompt") or
                                                                  "你是圆桌论坛的参与者。"))
                try:
                    result = await self.runtime.engine.run(
                        prompt, p_identity, agent_def=agent_def,
                        session_id=p_identity.session_id,
                        timeout=float(p.get("timeout_seconds") or 120))
                    content = result.get("output") or ""
                except Exception as e:
                    content = f"[{pname} 发言失败] {getattr(e, 'message', str(e))}"
                transcript.append({"round": round_idx, "speaker": pname, "content": content})
                spoken += 1
                if spoken >= len(participants):
                    break
                next_idx = None
                if mode == "mention":
                    import re
                    mentions = re.findall(r"@([^\s@，,。:：]+)", content or "")
                    for m in mentions:
                        if m in names and m != pname:
                            next_idx = names.index(m)
                            break
                if next_idx is None:
                    next_idx = (order.index(order[current]) + 1) % len(participants)
                current = next_idx
        if host:
            host_name = str(host.get("name") or "host")
            host_identity = identity.child(agent_id=host_name,
                                           session_id=f"{base_session}:{host_name}",
                                           allowed_tools=host.get("allowed_tools"))
            agent_def = AgentDefinition(
                name=host_name,
                system_prompt=str(host.get("system_prompt") or "你是圆桌主持人，负责总结共识、分歧与结论。"))
            try:
                hres = await self.runtime.engine.run(
                    f"请总结圆桌论坛（主题：{topic}）的发言：\n" +
                    json.dumps(transcript, ensure_ascii=False)[:16000],
                    host_identity, agent_def=agent_def,
                    session_id=host_identity.session_id)
                summary = hres.get("output") or ""
            except Exception as e:
                summary = f"[主持人总结失败] {getattr(e, 'message', str(e))}"
            transcript.append({"round": "summary", "speaker": host_name, "content": summary})
        else:
            summary = await self.summarize(
                identity, [f"{m['speaker']}: {m['content']}" for m in transcript],
                objective=topic)
        return {"ok": True, "topic": topic, "transcript": transcript,
                "summary": summary, "rounds": rounds, "mode": mode,
                "session_id": base_session}


__all__ = ["PeerRegistry", "MultiAgentCoordinator"]
