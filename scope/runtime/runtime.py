# -*- coding: utf-8 -*-
"""Scope 独立运行时门面。

无需启动原项目 FastAPI / 不依赖原项目数据库结构，可直接作为 Python 模块导入：

    from scope.runtime import ScopeRuntime

    runtime = ScopeRuntime(
        config={"database_url": "sqlite:///runtime.db"},
        model=my_model_client,          # 或 model_config={"gateway_url": ..., "api_key": ...}
        tools=[my_tool],
        identity_resolver=lambda conn: {"user_id": "u1", "roles": ["user"]},
    )
    await runtime.initialize()
    result = await runtime.execute_task(objective="...", plan=[...])
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any, AsyncIterator, Callable, Dict, List, Optional

from .agent_engine import AgentDefinition, ReActEngine, VersionRegistry
from .collaboration import MultiAgentCoordinator
from .config import RuntimeConfig
from .errors import ConfigError, IdentityError
from .llm import create_model_client
from .memory import MemoryManager
from .scheduler import Scheduler
from .security import (
    AuditLogger, Identity, IdentityResolver, PermissionChecker, mask_value,
)
from sqlalchemy import and_, select

from .store import Store, _json_load, _json_dump, ai_executions
from .tasks import TaskManager
from .tools import MCPToolAdapter, ToolRegistry, ToolSpec


class ScopeRuntime:
    """独立 Agent Runtime：统一任务执行、恢复、状态查询、取消与外部注入。"""

    def __init__(self, config: Dict[str, Any] | RuntimeConfig | None = None, *,
                 database_url: str | None = None,
                 db_url: str | None = None,
                 store: Store | None = None,
                 model: Any = None,
                 model_client: Any = None,
                 model_config: Dict[str, Any] | None = None,
                 tools: Any = None,
                 mcp_servers: List[Dict[str, Any]] | None = None,
                 identity_resolver: Any = None,
                 identity: Identity | Dict[str, Any] | None = None,
                 agents: List[Dict[str, Any]] | None = None,
                 skills: List[Dict[str, Any]] | None = None,
                 audit_sink: Callable[[dict], Any] | None = None,
                 step_handlers: Dict[str, Callable[..., Any]] | None = None,
                 conditions: Dict[str, Callable[..., Any]] | None = None,
                 logger: logging.Logger | None = None,
                 **config_extra: Any):
        if isinstance(config, RuntimeConfig):
            self.config = config
        else:
            raw = dict(config or {})
            raw.update(config_extra)
            if database_url:
                raw["database_url"] = database_url
            if db_url:
                raw["database_url"] = db_url
            self.config = RuntimeConfig.from_dict(raw)
        self.logger = logger or logging.getLogger("scope.runtime")
        self.logger.addHandler(logging.NullHandler())
        self.store = store or Store(self.config.database_url)
        self.permission_checker = PermissionChecker(
            default_allow=bool(self.config.default_allow_tools))
        self.audit = AuditLogger(
            self.store, mask=bool(self.config.mask_sensitive_logs), sink=audit_sink)
        self.tools = ToolRegistry(
            permission_checker=self.permission_checker, audit=self.audit,
            default_timeout=float(self.config.tool_timeout),
            mask=bool(self.config.mask_sensitive_logs), store=self.store)
        # 模型客户端：外部注入优先 > model_config > 运行时配置（花嫁网关/OpenAI 兼容）
        self._injected_model = model if model is not None else model_client
        self._model_config = dict(model_config) if model_config else None
        self.model = None
        self.memory: Optional[MemoryManager] = None
        self.agents = VersionRegistry(self.store)
        self.engine = ReActEngine(self)
        self.tasks = TaskManager(self)
        self.scheduler = Scheduler(self)
        self.coordinator = MultiAgentCoordinator(self)
        self.peers = self.coordinator.peers
        self.identity_resolver = IdentityResolver(
            identity_resolver if identity_resolver is not None else identity,
            allow_default=bool(self.config.extra.get("allow_default_identity", False)))
        self._pending_tools = tools
        self._pending_mcp = list(mcp_servers or [])
        self._pending_agents = list(agents or [])
        self._pending_skills = list(skills or [])
        self._pending_handlers = dict(step_handlers or {})
        self._pending_conditions = dict(conditions or {})
        self._initialized = False
        self._initializing = False
        self._closed = False
        self._init_lock = asyncio.Lock()

    # ── 生命周期 ─────────────────────────────────────────────
    async def initialize(self) -> "ScopeRuntime":
        if self._initialized:
            return self
        async with self._init_lock:
            if self._initialized:
                return self
            await self.store.initialize()
            if self._injected_model is not None:
                self.model = create_model_client(self._injected_model) \
                    if isinstance(self._injected_model, dict) else self._injected_model
            elif self._model_config:
                self.model = create_model_client(self._model_config)
            elif self.config.model_gateway_url or self.config.extra.get("model_base_url"):
                self.model = create_model_client({
                    "base_url": self.config.model_gateway_url or self.config.extra.get("model_base_url"),
                    "api_key": self.config.model_api_key,
                    "model": self.config.model_name,
                    "provider": self.config.model_provider,
                    "timeout": self.config.model_timeout,
                    "headers": self.config.extra.get("model_headers") or {},
                })
            elif self.config.model_api_key and self.config.extra.get("allow_default_model_base_url"):
                self.model = create_model_client({
                    "base_url": "https://api.openai.com/v1",
                    "api_key": self.config.model_api_key,
                    "model": self.config.model_name,
                })
            self.memory = MemoryManager(self.store, model_client=self.model)
            # 注入工具
            self._register_injected_tools(self._pending_tools)
            self._initializing = True
            try:
                for server in self._pending_mcp:
                    adapter = MCPToolAdapter(self.tools, server)
                    await adapter.register_tools()
            finally:
                self._initializing = False
            for agent in self._pending_agents:
                name = agent.get("name")
                version = agent.get("version") or "1.0.0"
                if name:
                    await self.agents.save_agent(name, version, agent, activate=True)
            for skill in self._pending_skills:
                name = skill.get("name")
                version = skill.get("version") or "1.0.0"
                if name:
                    await self.agents.save_skill(name, version, skill.get("content") or skill,
                                                 activate=True)
            for name, fn in self._pending_handlers.items():
                self.tasks.register_step_handler(name, fn)
            for name, fn in self._pending_conditions.items():
                self.scheduler.register_condition(name, fn)
            self._initialized = True
            # 任务恢复（服务重启/崩溃后）
            try:
                await self.tasks.recover_tasks()
            except Exception as e:
                self.logger.warning("任务恢复失败: %s", e)
            # 调度恢复
            if self.config.scheduler_enabled:
                try:
                    await self.scheduler.start()
                except Exception as e:
                    self.logger.warning("调度启动失败: %s", e)
        return self

    async def _ensure(self) -> None:
        if not self._initialized:
            await self.initialize()

    async def shutdown(self, *, graceful: bool = True) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            await self.scheduler.stop()
        except Exception:
            pass
        if graceful:
            active = [(tid, w) for tid, w in list(self.tasks._workers.items())
                      if not w.done()]
            for tid, worker in active:
                self.tasks._stop_flags[tid] = "shutdown"
                worker.cancel()
            for _, worker in active:
                try:
                    await asyncio.gather(worker, return_exceptions=True)
                except Exception:
                    pass
        await self.store.close()
        self._initialized = False

    async def __aenter__(self) -> "ScopeRuntime":
        await self.initialize()
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        await self.shutdown()

    # ── 身份 ─────────────────────────────────────────────────
    async def resolve_identity(self, connection: Any = None, *,
                               identity: Identity | Dict[str, Any] | None = None,
                               **overrides: Any) -> Identity:
        if isinstance(identity, Identity):
            return identity.with_context(
                session_id=overrides.get("session_id") or identity.session_id,
                agent_id=overrides.get("agent_id") or identity.agent_id,
            ) if overrides else identity
        if isinstance(identity, dict):
            base = Identity.create(identity)
            return base.with_context(
                session_id=overrides.get("session_id") or base.session_id,
                agent_id=overrides.get("agent_id") or base.agent_id)
        resolved = await self.identity_resolver.resolve(connection, overrides)
        return resolved

    # ── 工具注入 ─────────────────────────────────────────────
    def _register_injected_tools(self, tools: Any) -> None:
        if tools is None:
            return
        if isinstance(tools, dict):
            for name, item in tools.items():
                if isinstance(item, ToolSpec):
                    if item.name != name:
                        item = ToolSpec(**{**item.__dict__, "name": name})
                    self.tools.register(item)
                elif callable(item):
                    self.tools.register(name, item)
                elif isinstance(item, dict):
                    schema = item.get("parameters") or item.get("input_schema") or \
                        item.get("inputSchema")
                    self.tools.register(
                        name, item.get("handler") or item.get("fn"),
                        description=item.get("description", ""),
                        parameters=schema, group=item.get("group", "default"),
                        permission=item.get("permission"),
                        timeout=item.get("timeout"),
                        source=item.get("source", "python"),
                        metadata=item.get("metadata"))
            return
        if isinstance(tools, (list, tuple, set)):
            for item in tools:
                if isinstance(item, ToolSpec):
                    self.tools.register(item)
                elif callable(item):
                    self.tools.register_function(item)
                elif isinstance(item, dict):
                    self._register_injected_tools({item.get("name"): item})
            return
        if callable(tools):
            self.tools.register_function(tools)

    def register_tool(self, name: str | ToolSpec, handler: Callable[..., Any] | None = None,
                      **kwargs: Any) -> ToolSpec:
        return self.tools.register(name, handler, **kwargs)

    def unregister_tool(self, name: str) -> bool:
        return self.tools.unregister(name)

    async def load_tools_from_module(self, module_path: str, **kwargs: Any) -> List[ToolSpec]:
        await self._ensure()
        return self.tools.load_module(module_path, **kwargs)

    async def register_mcp_server(self, config: Dict[str, Any]) -> List[ToolSpec]:
        adapter = MCPToolAdapter(self.tools, config)
        return await adapter.register_tools()

    async def call_tool(self, name: str, arguments: Any, *,
                        identity: Identity | Dict[str, Any] | str | None = None,
                        connection: Any = None, task_id: str | None = None,
                        session_id: str | None = None,
                        timeout: float | None = None,
                        idempotency_key: str | None = None) -> Dict[str, Any]:
        await self._ensure()
        ident = await self.resolve_identity(connection, identity=identity)
        try:
            return await self.tools.execute(
                name, arguments, identity=ident, task_id=task_id,
                session_id=session_id, timeout=timeout,
                idempotency_key=idempotency_key)
        except Exception as e:
            from .errors import RuntimeErrorBase
            if isinstance(e, RuntimeErrorBase):
                raise
            return {"ok": False, "tool": name, "status": "error", "data": None,
                    "error": f"{type(e).__name__}: {e}", "error_type": type(e).__name__,
                    "duration_ms": 0}

    # ── Agent / Skill 版本管理 ───────────────────────────────
    async def register_agent(self, name: str, version: str, definition: Dict[str, Any] | AgentDefinition,
                             *, activate: bool = True) -> Dict[str, Any]:
        await self._ensure()
        return await self.agents.save_agent(name, version, definition, activate=activate)

    async def get_agent_definition(self, name: str, version: str | None = None) -> AgentDefinition:
        await self._ensure()
        definition = await self.agents.get_agent(name, version)
        if definition is not None:
            return definition
        return AgentDefinition(name=name)

    async def activate_agent(self, name: str, version: str) -> Optional[Dict[str, Any]]:
        await self._ensure()
        return await self.agents.activate_agent(name, version)

    async def rollback_agent(self, name: str) -> Optional[Dict[str, Any]]:
        await self._ensure()
        return await self.agents.rollback_agent(name)

    async def register_skill(self, name: str, version: str, content: Any,
                             *, activate: bool = True) -> Dict[str, Any]:
        await self._ensure()
        return await self.agents.save_skill(name, version, content, activate=activate)

    async def get_skill(self, name: str, version: str | None = None) -> Optional[Dict[str, Any]]:
        await self._ensure()
        return await self.agents.get_skill(name, version)

    async def activate_skill(self, name: str, version: str) -> Optional[Dict[str, Any]]:
        await self._ensure()
        return await self.agents.activate_skill(name, version)

    async def rollback_skill(self, name: str) -> Optional[Dict[str, Any]]:
        await self._ensure()
        return await self.agents.rollback_skill(name)

    # ── Agent 执行（ReAct / 流式）────────────────────────────
    async def run_agent(self, objective: str, *, identity: Any = None,
                        connection: Any = None, agent: str | AgentDefinition | None = None,
                        plan: List[Dict[str, Any]] | None = None,
                        context: Dict[str, Any] | str | None = None,
                        session_id: str | None = None, task_id: str | None = None,
                        max_turns: int | None = None, timeout: float | None = None,
                        stream: bool = False) -> Any:
        await self._ensure()
        ident = await self.resolve_identity(connection, identity=identity, session_id=session_id)
        agent_def = await self._resolve_agent_def(agent or ident.agent_id or "default")
        kwargs = dict(agent_def=agent_def, plan=plan, context=context,
                      session_id=ident.session_id, task_id=task_id,
                      max_turns=max_turns, timeout=timeout, stream=stream)
        if stream:
            return self.engine.run_stream(objective, ident, **kwargs)
        return await self.engine.run(objective, ident, **kwargs)

    async def stream_agent(self, objective: str, **kwargs: Any) -> AsyncIterator[Dict[str, Any]]:
        await self._ensure()
        ident = await self.resolve_identity(kwargs.pop("connection", None),
                                            identity=kwargs.pop("identity", None),
                                            session_id=kwargs.get("session_id"))
        agent = kwargs.pop("agent", None) or ident.agent_id or "default"
        agent_def = await self._resolve_agent_def(agent)
        async for evt in self.engine.run_stream(objective, ident, agent_def=agent_def, **kwargs):
            yield evt

    async def _resolve_agent_def(self, agent: str | AgentDefinition | None) -> AgentDefinition:
        if isinstance(agent, AgentDefinition):
            return agent
        if isinstance(agent, dict):
            return AgentDefinition.from_dict(agent)
        return await self.get_agent_definition(str(agent or "default"))

    # ── 统一任务接口 ─────────────────────────────────────────
    async def create_task(self, objective: str, *, identity: Any = None,
                          connection: Any = None, plan: List[Dict[str, Any]] | None = None,
                          **kwargs: Any) -> Dict[str, Any]:
        await self._ensure()
        ident = await self.resolve_identity(connection, identity=identity,
                                            session_id=kwargs.get("session_id"))
        return await self.tasks.create_task(ident, objective, plan=plan, **kwargs)

    async def execute_task(self, objective: str, *, identity: Any = None,
                           connection: Any = None, plan: List[Dict[str, Any]] | None = None,
                           wait: bool = True, timeout: float | None = None,
                           **kwargs: Any) -> Dict[str, Any]:
        await self._ensure()
        ident = await self.resolve_identity(connection, identity=identity,
                                            session_id=kwargs.get("session_id"))
        return await self.tasks.execute_task(
            ident, objective, plan=plan, wait=wait, timeout=timeout, **kwargs)

    async def resume_task(self, task_id: str, *, identity: Any = None,
                          connection: Any = None) -> Dict[str, Any]:
        await self._ensure()
        ident = None
        if identity is not None or connection is not None or self.identity_resolver.source is not None:
            try:
                ident = await self.resolve_identity(connection, identity=identity)
            except IdentityError:
                ident = None
        return await self.tasks.resume_task(task_id, identity=ident)

    async def get_task_status(self, task_id: str, *, identity: Any = None,
                              connection: Any = None, include_logs: bool = False) -> Dict[str, Any]:
        await self._ensure()
        ident = None
        if identity is not None or connection is not None:
            ident = await self.resolve_identity(connection, identity=identity)
        elif self.identity_resolver.source is not None:
            try:
                ident = await self.resolve_identity()
            except Exception:
                ident = None
        task = await self.tasks.get_task(task_id, identity=ident, include_logs=include_logs)
        task.setdefault("task_id", task.get("id"))
        task["usage"] = await self.usage_summary(identity=ident, task_id=task_id)
        if include_logs:
            task["ai_executions"] = await self.list_ai_executions(
                identity=ident, task_id=task_id, limit=1000)
        return task

    async def pause_task(self, task_id: str, *, identity: Any = None,
                         connection: Any = None) -> Dict[str, Any]:
        await self._ensure()
        ident = await self.resolve_identity(connection, identity=identity) if (
            identity is not None or connection is not None) else None
        return await self.tasks.pause_task(task_id, identity=ident)

    async def cancel_task(self, task_id: str, *, identity: Any = None,
                          connection: Any = None) -> Dict[str, Any]:
        await self._ensure()
        ident = await self.resolve_identity(connection, identity=identity) if (
            identity is not None or connection is not None) else None
        return await self.tasks.cancel_task(task_id, identity=ident)

    async def retry_step(self, task_id: str, step_id: str, *, identity: Any = None,
                         connection: Any = None) -> Dict[str, Any]:
        await self._ensure()
        ident = await self.resolve_identity(connection, identity=identity) if (
            identity is not None or connection is not None) else None
        return await self.tasks.retry_step(task_id, step_id, identity=ident)

    async def list_tasks(self, *, identity: Any = None, connection: Any = None,
                         status: str | None = None, limit: int = 50) -> List[Dict[str, Any]]:
        await self._ensure()
        ident = await self.resolve_identity(connection, identity=identity)
        return await self.tasks.list_tasks(ident, status=status, limit=limit)

    async def wait_task(self, task_id: str, timeout: float | None = None) -> Dict[str, Any]:
        await self._ensure()
        return await self.tasks.wait_task(task_id, timeout=timeout)

    # ── 协同 / 调度快捷入口 ──────────────────────────────────
    async def run_subagent(self, name: str, objective: str, *, identity: Any = None,
                           connection: Any = None, **kwargs: Any) -> Dict[str, Any]:
        await self._ensure()
        ident = await self.resolve_identity(connection, identity=identity)
        return await self.coordinator.run_subagent(ident, name, objective, **kwargs)

    async def run_parallel(self, jobs: List[Dict[str, Any]], *, identity: Any = None,
                           connection: Any = None, **kwargs: Any) -> Dict[str, Any]:
        await self._ensure()
        ident = await self.resolve_identity(connection, identity=identity)
        return await self.coordinator.run_parallel(ident, jobs, **kwargs)

    async def run_super_agent(self, objective: str, *, identity: Any = None,
                              connection: Any = None, **kwargs: Any) -> Dict[str, Any]:
        await self._ensure()
        ident = await self.resolve_identity(connection, identity=identity)
        return await self.coordinator.run_super_agent(ident, objective, **kwargs)

    async def run_roundtable(self, topic: str, participants: List[Dict[str, Any]], *,
                             identity: Any = None, connection: Any = None,
                             **kwargs: Any) -> Dict[str, Any]:
        await self._ensure()
        ident = await self.resolve_identity(connection, identity=identity)
        return await self.coordinator.run_roundtable(ident, topic, participants, **kwargs)

    async def create_scheduled_job(self, name: str, *, identity: Any = None,
                                   connection: Any = None, **kwargs: Any) -> Dict[str, Any]:
        await self._ensure()
        ident = await self.resolve_identity(connection, identity=identity)
        return await self.scheduler.create_job(ident, name, **kwargs)

    async def update_scheduled_job(self, job_id: str, *, identity: Any = None,
                                   connection: Any = None, **changes: Any) -> Dict[str, Any]:
        await self._ensure()
        ident = await self.resolve_identity(connection, identity=identity)
        return await self.scheduler.update_job(ident, job_id, **changes)

    async def cancel_scheduled_job(self, job_id: str, *, identity: Any = None,
                                   connection: Any = None) -> Dict[str, Any]:
        await self._ensure()
        ident = await self.resolve_identity(connection, identity=identity)
        return await self.scheduler.cancel_job(ident, job_id)

    async def get_scheduled_job(self, job_id: str) -> Optional[Dict[str, Any]]:
        await self._ensure()
        return await self.scheduler.get_job(job_id)

    async def list_scheduled_jobs(self, *, identity: Any = None, connection: Any = None,
                                  enabled_only: bool = False) -> List[Dict[str, Any]]:
        await self._ensure()
        ident = await self.resolve_identity(connection, identity=identity) if (
            identity is not None or connection is not None) else None
        return await self.scheduler.list_jobs(ident, enabled_only=enabled_only)

    async def get_scheduled_runs(self, job_id: str, *, identity: Any = None,
                                 connection: Any = None, limit: int = 50) -> List[Dict[str, Any]]:
        await self._ensure()
        ident = await self.resolve_identity(connection, identity=identity) if (
            identity is not None or connection is not None) else None
        return await self.scheduler.get_runs(job_id, identity=ident, limit=limit)

    # ── AI 执行记录与消耗（token / 费用 / 耗时）────────────────
    @staticmethod
    def _preview_text(value: Any, limit: int = 2000) -> str:
        if value is None:
            return ""
        text = value if isinstance(value, str) else _json_dump(value)
        return text[:limit]

    @staticmethod
    def _extract_usage(usage: Any, messages: List[Dict[str, Any]], response: Any) -> Dict[str, Any]:
        usage = dict(usage or {})
        prompt = next((usage.get(k) for k in (
            "prompt_tokens", "input_tokens", "prompt", "input") if usage.get(k) is not None), None)
        completion = next((usage.get(k) for k in (
            "completion_tokens", "output_tokens", "completion", "output") if usage.get(k) is not None), None)
        total = next((usage.get(k) for k in ("total_tokens", "total", "tokens")
                      if usage.get(k) is not None), None)
        estimated = False
        if prompt is None or completion is None:
            estimated = True
            request_text = json.dumps(messages, ensure_ascii=False, default=str)
            reply_parts = []
            if response is not None:
                reply_parts.append(getattr(response, "content", "") or "")
                reply_parts.append(getattr(response, "tool_calls", None) or "")
            reply_text = json.dumps(reply_parts, ensure_ascii=False, default=str)
            if prompt is None:
                prompt = max(1, len(request_text) // 4)
            if completion is None:
                completion = max(1, len(reply_text) // 4)
        prompt = int(prompt or 0)
        completion = int(completion or 0)
        if total is None:
            total = prompt + completion
        return {
            "prompt_tokens": prompt,
            "completion_tokens": completion,
            "total_tokens": int(total or 0),
            "tokens_estimated": estimated,
        }

    def _calculate_cost(self, model: str, prompt_tokens: int, completion_tokens: int) -> float:
        pricing = self.config.extra.get("model_pricing") or {}
        if not isinstance(pricing, dict):
            return 0.0
        entry = pricing.get(model) or pricing.get("*") or {}
        if not isinstance(entry, dict):
            return 0.0
        def price(keys):
            for key in keys:
                if entry.get(key) is not None:
                    return float(entry[key])
            return 0.0
        input_per_1k = price(("input_per_1k", "prompt_per_1k"))
        if not input_per_1k and entry.get("input_per_million") is not None:
            input_per_1k = float(entry["input_per_million"]) / 1000.0
        if not input_per_1k and entry.get("prompt_per_million") is not None:
            input_per_1k = float(entry["prompt_per_million"]) / 1000.0
        output_per_1k = price(("output_per_1k", "completion_per_1k"))
        if not output_per_1k and entry.get("output_per_million") is not None:
            output_per_1k = float(entry["output_per_million"]) / 1000.0
        if not output_per_1k and entry.get("completion_per_million") is not None:
            output_per_1k = float(entry["completion_per_million"]) / 1000.0
        return round(prompt_tokens / 1000.0 * input_per_1k +
                     completion_tokens / 1000.0 * output_per_1k, 8)

    def _model_meta(self, model_client: Any = None) -> Dict[str, str]:
        client = model_client or self.model
        model = getattr(client, "model", None) or self.config.model_name or "unknown"
        provider = getattr(client, "provider", None) or self.config.model_provider or "unknown"
        return {"model": str(model), "provider": str(provider)}

    async def record_ai_execution(self, identity: Identity | None, *, agent_name: str = "",
                                  agent_version: str | None = None, call_type: str = "react",
                                  turn: int = 0, run_id: str = "", task_id: str | None = None,
                                  step_id: str | None = None, parent_task_id: str | None = None,
                                  messages: List[Dict[str, Any]] | None = None,
                                  response: Any = None, status: str = "success",
                                  error: str | None = None, duration_ms: float = 0.0,
                                  model_client: Any = None) -> Dict[str, Any]:
        """持久化一次 AI 模型调用记录（执行者/模型/耗时/token/费用/状态）。"""
        try:
            await self._ensure()
            meta = self._model_meta(model_client)
            messages = messages or []
            usage = self._extract_usage(
                getattr(response, "usage", None) if response is not None else None,
                messages, response)
            cost = self._calculate_cost(meta["model"], usage["prompt_tokens"],
                                        usage["completion_tokens"])
            currency = str(self.config.extra.get("pricing_currency") or "USD")
            tool_calls = list(getattr(response, "tool_calls", None) or []) if response is not None else []
            tool_names = [c.get("name") for c in tool_calls if isinstance(c, dict)]
            mask = bool(self.config.mask_sensitive_logs)
            request_preview = mask_value(
                self._preview_text(messages[-1].get("content") if messages else ""), enabled=mask)
            response_preview = mask_value(
                self._preview_text(getattr(response, "content", "") if response is not None else ""),
                enabled=mask)
            entry = {
                "run_id": run_id, "task_id": task_id, "step_id": step_id,
                "parent_task_id": parent_task_id,
                "user_id": identity.user_id if identity else "",
                "tenant_id": identity.tenant_id if identity else "",
                "agent_name": agent_name, "agent_version": agent_version,
                "model": meta["model"], "provider": meta["provider"],
                "call_type": call_type, "turn": turn, "status": status,
                "prompt_tokens": usage["prompt_tokens"],
                "completion_tokens": usage["completion_tokens"],
                "total_tokens": usage["total_tokens"],
                "tokens_estimated": usage["tokens_estimated"],
                "cost": cost, "currency": currency,
                "tool_call_count": len(tool_calls),
                "tool_calls_json": _json_dump(tool_names) if tool_names else None,
                "request_preview": request_preview,
                "response_preview": response_preview,
                "error": error,
                "duration_ms": round(float(duration_ms), 3),
                "created_at": time.time(),
            }
            entry["id"] = await self.store.add_ai_execution(**entry)
            return entry
        except Exception as e:  # 记录失败不应阻断主流程
            self.logger.warning("记录 AI 执行记录失败: %s", e)
            return {}

    async def list_ai_executions(self, *, identity: Any = None, connection: Any = None,
                                 task_id: str | None = None, agent_id: str | None = None,
                                 run_id: str | None = None, call_type: str | None = None,
                                 status: str | None = None, limit: int = 100,
                                 offset: int = 0) -> List[Dict[str, Any]]:
        """查询 AI 执行记录（含 token 消耗、估算费用、耗时、状态）。"""
        await self._ensure()
        ident = None
        if identity is not None or connection is not None:
            ident = await self.resolve_identity(connection, identity=identity)
        conds = []
        if ident is not None:
            conds.extend([ai_executions.c.user_id == ident.user_id,
                          ai_executions.c.tenant_id == ident.tenant_id])
        if task_id is not None:
            conds.append(ai_executions.c.task_id == str(task_id))
        if agent_id is not None:
            conds.append(ai_executions.c.agent_name == str(agent_id))
        if run_id is not None:
            conds.append(ai_executions.c.run_id == str(run_id))
        if call_type is not None:
            conds.append(ai_executions.c.call_type == str(call_type))
        if status is not None:
            conds.append(ai_executions.c.status == str(status))
        stmt = select(ai_executions)
        if conds:
            stmt = stmt.where(and_(*conds))
        stmt = stmt.order_by(ai_executions.c.id.desc()).offset(max(0, int(offset))).limit(
            max(1, int(limit)))
        rows = await self.store.fetch_all(stmt)
        result = []
        for row in rows:
            row = dict(row)
            row["tool_calls"] = _json_load(row.pop("tool_calls_json", None), [])
            result.append(row)
        return result

    async def usage_summary(self, *, identity: Any = None, connection: Any = None,
                            task_id: str | None = None, agent_id: str | None = None,
                            run_id: str | None = None) -> Dict[str, Any]:
        """AI 消耗汇总：调用次数、token、估算费用、耗时、按 Agent/模型分组。"""
        rows = await self.list_ai_executions(
            identity=identity, connection=connection, task_id=task_id,
            agent_id=agent_id, run_id=run_id, limit=100000)
        summary: Dict[str, Any] = {
            "model_calls": len(rows),
            "success_calls": sum(1 for r in rows if r.get("status") == "success"),
            "failed_calls": sum(1 for r in rows if r.get("status") == "error"),
            "cancelled_calls": sum(1 for r in rows if r.get("status") == "cancelled"),
            "prompt_tokens": sum(int(r.get("prompt_tokens") or 0) for r in rows),
            "completion_tokens": sum(int(r.get("completion_tokens") or 0) for r in rows),
            "total_tokens": sum(int(r.get("total_tokens") or 0) for r in rows),
            "tokens_estimated": any(bool(r.get("tokens_estimated")) for r in rows),
            "cost": round(sum(float(r.get("cost") or 0.0) for r in rows), 8),
            "currency": str(self.config.extra.get("pricing_currency") or "USD"),
            "duration_ms": round(sum(float(r.get("duration_ms") or 0.0) for r in rows), 3),
            "tool_calls": sum(int(r.get("tool_call_count") or 0) for r in rows),
            "by_agent": {},
            "by_model": {},
            "by_call_type": {},
        }
        for r in rows:
            for bucket, key in (("by_agent", r.get("agent_name") or "unknown"),
                                ("by_model", r.get("model") or "unknown"),
                                ("by_call_type", r.get("call_type") or "react")):
                item = summary[bucket].setdefault(key, {
                    "model_calls": 0, "prompt_tokens": 0, "completion_tokens": 0,
                    "total_tokens": 0, "cost": 0.0, "duration_ms": 0.0,
                })
                item["model_calls"] += 1
                item["prompt_tokens"] += int(r.get("prompt_tokens") or 0)
                item["completion_tokens"] += int(r.get("completion_tokens") or 0)
                item["total_tokens"] += int(r.get("total_tokens") or 0)
                item["cost"] = round(item["cost"] + float(r.get("cost") or 0.0), 8)
                item["duration_ms"] = round(item["duration_ms"] + float(r.get("duration_ms") or 0.0), 3)
        return summary

    async def troubleshoot(self, question: str = "", *, identity: Any = None,
                           connection: Any = None, task_id: str | None = None,
                           include_logs: bool = True, timeout: float = 60.0) -> Dict[str, Any]:
        """AI 排障：采集运行时诊断快照并由模型给出根因分析与修复建议。"""
        await self._ensure()
        ident = None
        if identity is not None or connection is not None:
            ident = await self.resolve_identity(connection, identity=identity)
        from .troubleshooting import Troubleshooter

        return await Troubleshooter(self).diagnose(
            question, identity=ident, task_id=task_id,
            include_logs=include_logs, timeout=timeout)

    # ── 日志 ─────────────────────────────────────────────────
    async def log(self, level: str, message: str, data: Any = None) -> None:
        try:
            self.logger.log(
                {"debug": logging.DEBUG, "info": logging.INFO, "warning": logging.WARNING,
                 "error": logging.ERROR}.get(str(level).lower(), logging.INFO),
                message)
        except Exception:
            pass


def create_runtime(config: Dict[str, Any] | RuntimeConfig | None = None,
                   **kwargs: Any) -> ScopeRuntime:
    """工厂函数：创建独立 ScopeRuntime（调用方随后 await initialize 或使用 async with）。"""
    return ScopeRuntime(config=config, **kwargs)


__all__ = ["ScopeRuntime", "create_runtime"]
