# -*- coding: utf-8 -*-
"""ReAct 执行循环、自主规划、用户指定计划、Agent/Skill 版本管理。"""

from __future__ import annotations

import asyncio
import copy
import json
import re
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Dict, List, Optional, Tuple

from sqlalchemy import and_, select, update

from .errors import ConfigError, MaxTurnsExceeded, TaskTimeoutError
from .llm import ModelResponse, normalize_response
from .security import Identity
from .store import Store, _json_dump, _json_load, agent_versions, skill_versions
from .tools import ToolRegistry


@dataclass
class AgentDefinition:
    name: str
    system_prompt: str = "你是一个严谨、可靠的智能助手。"
    version: str = "1.0.0"
    description: str = ""
    model: Dict[str, Any] | None = None
    allowed_tools: Any = None
    tool_groups: Any = None
    max_turns: int | None = None
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "name": self.name, "system_prompt": self.system_prompt,
            "version": self.version, "description": self.description,
            "model": self.model, "allowed_tools": self.allowed_tools,
            "tool_groups": self.tool_groups, "max_turns": self.max_turns,
            "metadata": dict(self.metadata),
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "AgentDefinition":
        data = dict(data or {})
        name = str(data.get("name") or "").strip()
        if not name:
            raise ConfigError("Agent 定义缺少 name")
        return cls(
            name=name,
            system_prompt=str(data.get("system_prompt") or "你是一个严谨、可靠的智能助手。"),
            version=str(data.get("version") or "1.0.0"),
            description=str(data.get("description") or ""),
            model=data.get("model"),
            allowed_tools=data.get("allowed_tools", data.get("tools")),
            tool_groups=data.get("tool_groups", data.get("groups")),
            max_turns=data.get("max_turns"),
            metadata=dict(data.get("metadata") or {}),
        )


class VersionRegistry:
    """Agent / Skill 版本持久化：新增版本、激活、回滚、查询历史。"""

    def __init__(self, store: Store):
        self.store = store

    async def _save(self, table, name: str, version: str, definition: Dict[str, Any],
                    activate: bool) -> Dict[str, Any]:
        name = str(name or "").strip()
        version = str(version or "").strip()
        if not name or not version:
            raise ConfigError("版本注册需要 name 和 version")
        now = time.time()
        async with self.store.begin() as conn:
            if activate:
                await conn.execute(update(table).where(table.c.name == name).values(active=False))
            await conn.execute(
                table.delete().where(and_(table.c.name == name, table.c.version == version))
            )
            values = {
                "name": name, "version": version,
                "active": bool(activate), "created_at": now,
            }
            if table is agent_versions:
                values["definition_json"] = _json_dump(definition)
            else:
                values["content_json"] = _json_dump(definition)
            await conn.execute(table.insert().values(**values))
        return {"name": name, "version": version, "active": bool(activate), "definition": definition}

    async def save_agent(self, name: str, version: str, definition: Dict[str, Any] | AgentDefinition,
                         *, activate: bool = True) -> Dict[str, Any]:
        data = definition.to_dict() if isinstance(definition, AgentDefinition) else dict(definition or {})
        data["name"] = name
        data["version"] = version
        return await self._save(agent_versions, name, version, data, activate)

    async def get_agent(self, name: str, version: str | None = None) -> Optional[AgentDefinition]:
        if version is None:
            row = await self.store.fetch_one(select(agent_versions).where(and_(
                agent_versions.c.name == name, agent_versions.c.active == True)))  # noqa: E712
            if row is None:
                row = await self.store.fetch_one(
                    select(agent_versions).where(agent_versions.c.name == name)
                    .order_by(agent_versions.c.created_at.desc()))
        else:
            row = await self.store.fetch_one(select(agent_versions).where(and_(
                agent_versions.c.name == name, agent_versions.c.version == version)))
        if row is None:
            return None
        return AgentDefinition.from_dict(_json_load(row.get("definition_json"), {}))

    async def list_agents(self, name: str | None = None) -> List[Dict[str, Any]]:
        stmt = select(agent_versions)
        if name:
            stmt = stmt.where(agent_versions.c.name == name)
        rows = await self.store.fetch_all(stmt.order_by(agent_versions.c.name, agent_versions.c.created_at))
        return [{
            "name": r["name"], "version": r["version"], "active": bool(r["active"]),
            "definition": _json_load(r.get("definition_json"), {}),
            "created_at": r["created_at"],
        } for r in rows]

    async def activate_agent(self, name: str, version: str) -> Optional[Dict[str, Any]]:
        row = await self.store.fetch_one(select(agent_versions).where(and_(
            agent_versions.c.name == name, agent_versions.c.version == version)))
        if row is None:
            return None
        async with self.store.begin() as conn:
            await conn.execute(update(agent_versions).where(agent_versions.c.name == name).values(active=False))
            await conn.execute(update(agent_versions).where(and_(
                agent_versions.c.name == name, agent_versions.c.version == version)).values(active=True))
        return {"name": name, "version": version, "active": True}

    async def rollback_agent(self, name: str) -> Optional[Dict[str, Any]]:
        rows = await self.store.fetch_all(
            select(agent_versions).where(agent_versions.c.name == name)
            .order_by(agent_versions.c.created_at.desc()))
        if len(rows) < 2:
            return None
        current = next((r for r in rows if r["active"]), rows[0])
        target = next((r for r in rows if r["version"] != current["version"]), None)
        if target is None:
            return None
        return await self.activate_agent(name, target["version"])

    async def save_skill(self, name: str, version: str, content: Dict[str, Any] | str,
                         *, activate: bool = True) -> Dict[str, Any]:
        payload = {"name": name, "version": version, "content": content}
        return await self._save(skill_versions, name, version, payload, activate)

    async def get_skill(self, name: str, version: str | None = None) -> Optional[Dict[str, Any]]:
        if version is None:
            row = await self.store.fetch_one(select(skill_versions).where(and_(
                skill_versions.c.name == name, skill_versions.c.active == True)))  # noqa: E712
            if row is None:
                row = await self.store.fetch_one(
                    select(skill_versions).where(skill_versions.c.name == name)
                    .order_by(skill_versions.c.created_at.desc()))
        else:
            row = await self.store.fetch_one(select(skill_versions).where(and_(
                skill_versions.c.name == name, skill_versions.c.version == version)))
        if row is None:
            return None
        data = _json_load(row.get("content_json"), {})
        return {"name": row["name"], "version": row["version"], "active": bool(row["active"]),
                "content": (data or {}).get("content") if isinstance(data, dict) else data,
                "created_at": row["created_at"]}

    async def list_skills(self, name: str | None = None) -> List[Dict[str, Any]]:
        stmt = select(skill_versions)
        if name:
            stmt = stmt.where(skill_versions.c.name == name)
        rows = await self.store.fetch_all(stmt.order_by(skill_versions.c.name, skill_versions.c.created_at))
        return [{
            "name": r["name"], "version": r["version"], "active": bool(r["active"]),
            "content": _json_load(r.get("content_json"), {}),
            "created_at": r["created_at"],
        } for r in rows]

    async def activate_skill(self, name: str, version: str) -> Optional[Dict[str, Any]]:
        row = await self.store.fetch_one(select(skill_versions).where(and_(
            skill_versions.c.name == name, skill_versions.c.version == version)))
        if row is None:
            return None
        async with self.store.begin() as conn:
            await conn.execute(update(skill_versions).where(skill_versions.c.name == name).values(active=False))
            await conn.execute(update(skill_versions).where(and_(
                skill_versions.c.name == name, skill_versions.c.version == version)).values(active=True))
        return {"name": name, "version": version, "active": True}

    async def rollback_skill(self, name: str) -> Optional[Dict[str, Any]]:
        rows = await self.store.fetch_all(
            select(skill_versions).where(skill_versions.c.name == name)
            .order_by(skill_versions.c.created_at.desc()))
        if len(rows) < 2:
            return None
        current = next((r for r in rows if r["active"]), rows[0])
        target = next((r for r in rows if r["version"] != current["version"]), None)
        if target is None:
            return None
        return await self.activate_skill(name, target["version"])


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
    for pattern in (r"\{.*\}", r"\[.*\]"):
        m = re.search(pattern, text, re.S)
        if m:
            try:
                return json.loads(m.group(0))
            except ValueError:
                continue
    return None


class ReActEngine:
    """通用 ReAct 引擎：模型 ↔ 工具循环，流式事件，轮数/超时限制。"""

    def __init__(self, runtime: Any):
        self.runtime = runtime

    @property
    def tools(self) -> ToolRegistry:
        return self.runtime.tools

    @property
    def model(self) -> Any:
        return self.runtime.model

    async def _call_model(self, messages: List[Dict[str, Any]], tools_schema: List[Dict[str, Any]],
                          *, stream: bool = False, timeout: float | None = None,
                          model_client: Any = None):
        client = model_client or self.model
        if client is None:
            raise ConfigError("未注入模型客户端")
        if stream and hasattr(client, "stream"):
            events = []
            final = None
            async for chunk in client.stream(messages, tools_schema or None):
                if chunk.get("type") == "text_delta":
                    events.append(("delta", chunk.get("text", "")))
                elif chunk.get("type") == "response":
                    final = normalize_response(chunk["response"])
            if final is None:
                final = ModelResponse(content="".join(t for k, t in events if k == "delta"))
            return events, final
        result = client.complete(messages, tools_schema or None)
        if asyncio.iscoroutine(result):
            if timeout:
                result = await asyncio.wait_for(result, timeout=timeout)
            else:
                result = await result
        return [], normalize_response(result)

    async def plan_task(self, objective: str, identity: Identity, *,
                        context: str = "", model_client: Any = None,
                        max_steps: int = 8, task_id: str | None = None,
                        step_id: str | None = None) -> List[Dict[str, Any]]:
        """Agent 自主规划任务，输出结构化步骤。模型不可用时退化为单步计划。"""
        client = model_client or self.model
        if client is None:
            return [{"id": "step_1", "title": objective[:80] or "完成任务",
                     "description": objective, "kind": "agent"}]
        prompt = (
            "请把下面的任务拆解为可执行的步骤计划，只输出 JSON 数组。\n"
            "每个元素包含: id(字符串), title(简短标题), description(具体做什么与验收标准), "
            "tool(可选：直接调用某工具时的工具名), args(可选：工具参数对象)。\n"
            f"最多 {max_steps} 步；不需要工具时 tool 省略。\n\n"
            f"任务：{objective}\n"
            + (f"\n上下文：\n{context}\n" if context else "")
        )
        plan_messages = [
            {"role": "system", "content": "你是任务规划器，只输出严格 JSON。"},
            {"role": "user", "content": prompt},
        ]
        plan_started = time.perf_counter()
        try:
            result = client.complete(plan_messages, None)
            if asyncio.iscoroutine(result):
                result = await result
            resp = normalize_response(result)
            await self.runtime.record_ai_execution(
                identity, agent_name="planner", call_type="plan", turn=0,
                task_id=task_id, step_id=step_id, messages=plan_messages, response=resp,
                duration_ms=(time.perf_counter() - plan_started) * 1000,
                model_client=client)
            parsed = _extract_json(resp.content)
        except asyncio.CancelledError:
            await self.runtime.record_ai_execution(
                identity, agent_name="planner", call_type="plan", turn=0,
                task_id=task_id, step_id=step_id, messages=plan_messages, status="cancelled",
                error="cancelled", duration_ms=(time.perf_counter() - plan_started) * 1000,
                model_client=client)
            raise
        except Exception as exc:
            await self.runtime.record_ai_execution(
                identity, agent_name="planner", call_type="plan", turn=0,
                task_id=task_id, step_id=step_id, messages=plan_messages, status="error",
                error=f"{type(exc).__name__}: {exc}",
                duration_ms=(time.perf_counter() - plan_started) * 1000,
                model_client=client)
            parsed = None
        steps: List[Dict[str, Any]] = []
        if isinstance(parsed, dict) and isinstance(parsed.get("steps"), list):
            parsed = parsed["steps"]
        if isinstance(parsed, list):
            for i, item in enumerate(parsed[:max_steps], 1):
                if isinstance(item, str):
                    item = {"title": item, "description": item}
                if not isinstance(item, dict):
                    continue
                desc = str(item.get("description") or item.get("title") or "").strip()
                if not desc:
                    continue
                step = {
                    "id": str(item.get("id") or f"step_{i}"),
                    "title": str(item.get("title") or desc[:60]),
                    "description": desc,
                    "kind": "tool" if item.get("tool") else "agent",
                }
                if item.get("tool"):
                    step["tool"] = str(item["tool"])
                    step["args"] = item.get("args") or {}
                steps.append(step)
        if not steps:
            steps = [{"id": "step_1", "title": (objective[:80] or "任务"),
                      "description": objective, "kind": "agent"}]
        # 保证 id 唯一
        seen = set()
        for i, s in enumerate(steps, 1):
            if s["id"] in seen:
                s["id"] = f"{s['id']}_{i}"
            seen.add(s["id"])
        return steps

    async def run_stream(self, objective: str, identity: Identity, *,
                         agent_def: AgentDefinition | None = None,
                         plan: List[Dict[str, Any]] | None = None,
                         context: Dict[str, Any] | None = None,
                         session_id: str = "", task_id: str | None = None,
                         step_id: str | None = None,
                         max_turns: int | None = None,
                         timeout: float | None = None,
                         stream: bool = True,
                         model_client: Any = None) -> AsyncIterator[Dict[str, Any]]:
        """执行 ReAct 循环并产出流式事件。"""
        cfg = self.runtime.config
        agent_def = agent_def or AgentDefinition(name="default")
        max_turns = int(max_turns or agent_def.max_turns or cfg.max_turns)
        timeout = float(timeout if timeout is not None else cfg.execution_timeout)
        started = time.time()
        deadline = started + timeout if timeout > 0 else None
        run_id = uuid.uuid4().hex
        trace: List[Dict[str, Any]] = []
        log = self.runtime.log

        def event(etype: str, **payload: Any) -> Dict[str, Any]:
            evt = {"type": etype, "run_id": run_id, "task_id": task_id,
                   "timestamp": time.time(), **payload}
            trace.append({k: v for k, v in evt.items() if k != "type"} | {"type": etype})
            return evt

        async def _log(etype: str, message: str, data: Any = None, level: str = "info", step_id=None):
            await self.runtime.store.add_log(task_id, step_id, level, etype, message, data)
            await log(level, f"[{task_id or run_id}] {message}")

        try:
            yield event("task_start", objective=objective, agent=agent_def.name,
                        version=agent_def.version)
            # 记忆上下文
            memory_ctx = context
            if memory_ctx is None and self.runtime.memory is not None and session_id:
                try:
                    memory_ctx = await self.runtime.memory.build_context(
                        identity, session_id, max_messages=20)
                except Exception:
                    memory_ctx = None
            context_text = self._context_text(memory_ctx)
            # 用户指定计划 or 自主规划
            if plan:
                steps = [self._normalize_step(s, i) for i, s in enumerate(plan, 1)]
                plan_source = "user"
            else:
                steps = await self.plan_task(objective, identity, context=context_text,
                                             model_client=model_client, task_id=task_id,
                                             step_id=step_id)
                plan_source = "agent"
            yield event("plan", steps=steps, source=plan_source)
            await _log("plan", f"计划生成({plan_source})，共 {len(steps)} 步", {"steps": steps})

            system_prompt = agent_def.system_prompt
            tool_instruction = (
                "你可以使用提供的工具。需要调用工具时直接发起工具调用；"
                "工具参数必须符合 JSON Schema。不要编造工具结果。"
                "完成后用简洁中文给出最终答案。"
            )
            messages: List[Dict[str, Any]] = [
                {"role": "system", "content": system_prompt + "\n\n" + tool_instruction},
            ]
            if context_text:
                messages.append({"role": "system", "content": "历史上下文/记忆：\n" + context_text})
            messages.append({
                "role": "user",
                "content": (
                    f"任务目标：{objective}\n\n执行计划：\n" +
                    json.dumps(steps, ensure_ascii=False, indent=2)
                ),
            })
            final_text = ""
            turns = 0
            for turn in range(1, max_turns + 1):
                turns = turn
                if deadline and time.time() > deadline:
                    raise TaskTimeoutError(f"执行超时 ({timeout}s)")
                yield event("turn_start", turn=turn)
                allowed_schemas = self.tools.schemas_for(identity)
                remaining = (deadline - time.time()) if deadline else None
                if remaining is not None and remaining <= 0:
                    raise TaskTimeoutError(f"执行超时 ({timeout}s)")
                call_started = time.perf_counter()
                try:
                    deltas, response = await self._call_model(
                        messages, allowed_schemas, stream=stream and turn == 1,
                        timeout=remaining, model_client=model_client)
                except asyncio.CancelledError:
                    await self.runtime.record_ai_execution(
                        identity, agent_name=agent_def.name, agent_version=agent_def.version,
                        call_type="react", turn=turn, run_id=run_id, task_id=task_id,
                        step_id=step_id, messages=messages, status="cancelled", error="cancelled",
                        duration_ms=(time.perf_counter() - call_started) * 1000,
                        model_client=model_client)
                    raise
                except Exception as exc:
                    await self.runtime.record_ai_execution(
                        identity, agent_name=agent_def.name, agent_version=agent_def.version,
                        call_type="react", turn=turn, run_id=run_id, task_id=task_id,
                        step_id=step_id, messages=messages, status="error",
                        error=f"{type(exc).__name__}: {exc}",
                        duration_ms=(time.perf_counter() - call_started) * 1000,
                        model_client=model_client)
                    raise
                await self.runtime.record_ai_execution(
                    identity, agent_name=agent_def.name, agent_version=agent_def.version,
                    call_type="react", turn=turn, run_id=run_id, task_id=task_id,
                    step_id=step_id, messages=messages, response=response,
                    duration_ms=(time.perf_counter() - call_started) * 1000,
                    model_client=model_client)
                for _, text in deltas:
                    yield event("text_delta", turn=turn, text=text)
                if not deltas and response.content and stream:
                    # 非流式客户端：按片段产出增量，保持流式接口一致
                    chunks = _chunk_text(response.content)
                    for piece in chunks:
                        yield event("text_delta", turn=turn, text=piece)
                        await asyncio.sleep(0)
                if response.content:
                    messages.append(response.as_message())
                    yield event("assistant_message", turn=turn, content=response.content)
                    await _log("assistant", response.content[:500], {"turn": turn})
                if not response.tool_calls:
                    final_text = response.content or final_text
                    yield event("turn_end", turn=turn)
                    break
                # 工具调用
                messages.append(response.as_message())
                if response.content:
                    # 有文本又有工具调用时 as_message 已带 tool_calls
                    pass
                for call in response.tool_calls:
                    name = call["name"]
                    args = call.get("arguments") or {}
                    yield event("tool_call", turn=turn, tool_call_id=call.get("id"),
                                name=name, arguments=args)
                    await _log("tool_call", f"调用工具 {name}",
                               {"arguments": self._mask(args), "ids": call.get("id")})
                    try:
                        result = await self.tools.execute(
                            name, args, identity=identity, task_id=task_id,
                            session_id=session_id or identity.session_id)
                    except Exception as e:
                        from .errors import RuntimeErrorBase
                        if isinstance(e, RuntimeErrorBase):
                            result = {"ok": False, "tool": name, "status": "error",
                                      "data": None, "error": e.message, "error_type": e.code,
                                      "duration_ms": 0}
                        else:
                            result = {"ok": False, "tool": name, "status": "error",
                                      "data": None, "error": f"{type(e).__name__}: {e}",
                                      "error_type": type(e).__name__, "duration_ms": 0}
                    yield event("tool_result", turn=turn, tool_call_id=call.get("id"),
                                name=name, result=result)
                    await _log("tool_result", f"工具 {name} 返回 {result.get('status')}",
                               {"ok": result.get("ok")}, level="info" if result.get("ok") else "warning")
                    if self.runtime.memory is not None and session_id:
                        try:
                            await self.runtime.memory.append_message(
                                identity, session_id or identity.session_id, "tool",
                                _json_dump(result), metadata={"tool": name, "tool_call_id": call.get("id")},
                                agent_id=identity.agent_id or agent_def.name)
                        except Exception:
                            pass
                    messages.append({
                        "role": "tool",
                        "tool_call_id": call.get("id"),
                        "name": name,
                        "content": _json_dump(result),
                    })
                yield event("turn_end", turn=turn)
            else:
                raise MaxTurnsExceeded(f"超过最大执行轮数 {max_turns}")

            if self.runtime.memory is not None and session_id:
                try:
                    await self.runtime.memory.append_message(
                        identity, session_id or identity.session_id, "assistant",
                        final_text, metadata={"agent": agent_def.name, "task_id": task_id},
                        agent_id=identity.agent_id or agent_def.name)
                except Exception:
                    pass
            result = {
                "ok": True, "objective": objective, "output": final_text,
                "steps": steps, "turns": turns, "trace": list(trace),
                "agent": agent_def.name, "agent_version": agent_def.version,
                "duration_ms": round((time.time() - started) * 1000, 3),
            }
            yield event("final", result=result)
            yield event("done", ok=True, result=result)
            await _log("done", "执行完成", {"turns": turns})
        except asyncio.CancelledError:
            yield event("cancelled", message="执行被取消")
            yield event("done", ok=False, error="cancelled")
            raise
        except Exception as e:
            err = e.to_dict() if hasattr(e, "to_dict") else {
                "code": type(e).__name__, "message": str(e)}
            await _log("error", f"执行失败: {err['message']}", err, level="error")
            yield event("error", error=err)
            yield event("done", ok=False, error=err)
            return

    async def run(self, objective: str, identity: Identity, **kwargs: Any) -> Dict[str, Any]:
        """非流式/收集式执行，返回最终结果或抛错（出错时附带事件轨迹）。"""
        final_result = None
        error = None
        events: List[Dict[str, Any]] = []
        async for evt in self.run_stream(objective, identity, **kwargs):
            events.append(evt)
            if evt["type"] == "final":
                final_result = evt["result"]
            elif evt["type"] == "error":
                error = evt["error"]
        if final_result is not None:
            return final_result
        raise _EngineFailure(error or {"message": "执行失败"}, events)

    @staticmethod
    def _normalize_step(item: Any, index: int) -> Dict[str, Any]:
        if isinstance(item, str):
            item = {"title": item, "description": item}
        if not isinstance(item, dict):
            raise ConfigError(f"计划步骤 {index} 非法")
        desc = str(item.get("description") or item.get("title") or "").strip()
        if not desc:
            raise ConfigError(f"计划步骤 {index} 缺少 description")
        step = {
            "id": str(item.get("id") or f"step_{index}"),
            "title": str(item.get("title") or desc[:60]),
            "description": desc,
            "kind": str(item.get("kind") or ("tool" if item.get("tool") else "agent")),
        }
        for key in ("tool", "args", "max_retries", "timeout_seconds", "depends_on",
                    "idempotency_key", "agent", "metadata"):
            if key in item:
                step[key] = item[key]
        return step

    @staticmethod
    def _context_text(ctx: Any) -> str:
        if not ctx:
            return ""
        if isinstance(ctx, str):
            return ctx[:8000]
        parts = []
        if isinstance(ctx, dict):
            if ctx.get("summary"):
                parts.append("摘要：" + str(ctx["summary"]))
            for mem in ctx.get("memories") or []:
                parts.append(f"[{mem.get('category', 'memory')}] {mem.get('content', '')}")
            for msg in ctx.get("history") or []:
                parts.append(f"{msg.get('role')}: {msg.get('content')}")
        return "\n".join(parts)[:8000]

    def _mask(self, value: Any) -> Any:
        from .security import mask_value
        return mask_value(value, enabled=self.runtime.config.mask_sensitive_logs)


class _EngineFailure(Exception):
    def __init__(self, error: Dict[str, Any], events: List[Dict[str, Any]]):
        super().__init__(error.get("message") or "执行失败")
        self.error = error
        self.events = events


def _chunk_text(text: str, size: int = 24) -> List[str]:
    if not text:
        return []
    return [text[i:i + size] for i in range(0, len(text), size)]


__all__ = ["AgentDefinition", "VersionRegistry", "ReActEngine", "_EngineFailure"]
