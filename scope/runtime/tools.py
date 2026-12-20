# -*- coding: utf-8 -*-
"""动态工具系统：注册/注销/加载/选择/校验/权限/超时/日志/标准化结果。

普通 Python 工具与外部 MCP 工具统一为 ``ToolSpec`` 管理。
"""

from __future__ import annotations

import asyncio
import hashlib
import importlib
import inspect
import re
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterable, List, Optional

from .errors import PermissionDenied, ToolExecutionError, ToolNotFound, ToolValidationError
from .security import AuditLogger, Identity, PermissionChecker, get_current_identity
from .store import _json_load, tool_idempotency


@dataclass
class ToolSpec:
    name: str
    description: str = ""
    parameters: Dict[str, Any] = field(default_factory=lambda: {"type": "object", "properties": {}})
    handler: Callable[..., Any] = None
    group: str = "default"
    permission: Optional[str] = None
    timeout: Optional[float] = None
    source: str = "python"  # python / mcp / builtin
    metadata: Dict[str, Any] = field(default_factory=dict)

    def schema(self) -> Dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description or self.name,
                "parameters": self.parameters or {"type": "object", "properties": {}},
            },
        }


def _schema_from_callable(fn: Callable[..., Any]) -> Dict[str, Any]:
    """从函数签名生成简单 JSON Schema（有显式 schema 时优先显式）。"""
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return {"type": "object", "properties": {}}
    props: Dict[str, Any] = {}
    required: List[str] = []
    for name, p in sig.parameters.items():
        if name in ("self", "cls", "identity", "task_id", "idempotency_key") or p.kind in (p.VAR_POSITIONAL, p.VAR_KEYWORD):
            continue
        ann = p.annotation
        type_name = None
        if ann is inspect.Parameter.empty:
            type_name = None
        elif ann is str:
            type_name = "string"
        elif ann is int:
            type_name = "integer"
        elif ann is float:
            type_name = "number"
        elif ann is bool:
            type_name = "boolean"
        elif ann in (dict, Dict):
            type_name = "object"
        elif ann in (list, List):
            type_name = "array"
        elif isinstance(ann, str):
            lower = ann.lower()
            if "int" in lower:
                type_name = "integer"
            elif "float" in lower:
                type_name = "number"
            elif "bool" in lower:
                type_name = "boolean"
            elif "dict" in lower:
                type_name = "object"
            elif "list" in lower:
                type_name = "array"
        item: Dict[str, Any] = {}
        if type_name:
            item["type"] = type_name
        if p.default is not inspect.Parameter.empty:
            item["default"] = p.default
        props[name] = item
        if p.default is inspect.Parameter.empty:
            required.append(name)
    schema: Dict[str, Any] = {"type": "object", "properties": props}
    if required:
        schema["required"] = required
    return schema


class ToolRegistry:
    def __init__(self, *, permission_checker: PermissionChecker | None = None,
                 audit: AuditLogger | None = None,
                 default_timeout: float = 30.0,
                 mask: bool = True,
                 store: Any = None):
        self._tools: Dict[str, ToolSpec] = {}
        self._versions: Dict[str, int] = {}
        self._idem_locks: Dict[str, asyncio.Lock] = {}
        self.permission_checker = permission_checker or PermissionChecker()
        self.audit = audit
        self.default_timeout = default_timeout
        self.mask = mask
        self.store = store
        self.logs: List[Dict[str, Any]] = []

    # ── 注册 / 注销 / 动态加载 ─────────────────────────────────
    def register(self, name: str | ToolSpec, handler: Callable[..., Any] | None = None, *,
                 description: str = "", parameters: Dict[str, Any] | None = None,
                 group: str = "default", permission: str | None = None,
                 timeout: float | None = None, source: str = "python",
                 metadata: Dict[str, Any] | None = None,
                 overwrite: bool = True) -> ToolSpec:
        if isinstance(name, ToolSpec):
            spec = name
            if spec.handler is None:
                raise ToolValidationError(f"工具 {spec.name} 缺少 handler")
        else:
            if handler is None:
                raise ToolValidationError(f"工具 {name} 缺少 handler")
            tool_name = str(name).strip()
            if not tool_name:
                raise ToolValidationError("工具名不能为空")
            spec = ToolSpec(
                name=tool_name,
                description=description or str(getattr(handler, "__doc__", "") or "").strip(),
                parameters=parameters if parameters is not None else _schema_from_callable(handler),
                handler=handler,
                group=group or "default",
                permission=permission,
                timeout=timeout,
                source=source,
                metadata=dict(metadata or {}),
            )
        if not re.match(r"^[A-Za-z0-9_.:-]+$", spec.name):
            raise ToolValidationError(f"工具名非法: {spec.name}")
        if spec.name in self._tools and not overwrite:
            raise ToolValidationError(f"工具已存在: {spec.name}")
        self._tools[spec.name] = spec
        self._versions[spec.name] = self._versions.get(spec.name, 0) + 1
        return spec

    def register_function(self, fn: Callable[..., Any], *, name: str | None = None,
                          group: str = "default", **kwargs: Any) -> ToolSpec:
        return self.register(name or getattr(fn, "__name__", "") or "tool", fn, group=group, **kwargs)

    def unregister(self, name: str) -> bool:
        return self._tools.pop(str(name), None) is not None

    def load_module(self, module_path: str, *, functions: Iterable[str] | None = None,
                    group: str = "python", prefix: str = "") -> List[ToolSpec]:
        """从 Python 模块动态加载公开函数为工具。"""
        mod = importlib.import_module(module_path)
        wanted = set(functions) if functions else None
        loaded: List[ToolSpec] = []
        for attr in dir(mod):
            if attr.startswith("_"):
                continue
            if wanted is not None and attr not in wanted:
                continue
            obj = getattr(mod, attr)
            if not inspect.isfunction(obj):
                continue
            if wanted is None and getattr(obj, "__module__", "") != module_path:
                continue
            spec = self.register(
                (prefix + attr) if prefix else attr, obj, group=group, source=f"module:{module_path}")
            loaded.append(spec)
        return loaded

    def get(self, name: str) -> Optional[ToolSpec]:
        return self._tools.get(str(name))

    def has(self, name: str) -> bool:
        return str(name) in self._tools

    def names(self) -> List[str]:
        return sorted(self._tools)

    def all(self) -> List[ToolSpec]:
        return [self._tools[n] for n in sorted(self._tools)]

    # ── 权限过滤 / 动态选择 ───────────────────────────────────
    def is_allowed(self, identity: Identity | None, spec: ToolSpec) -> bool:
        identity = identity or get_current_identity()
        if identity is None:
            return False
        ok, _ = self.permission_checker.check(
            identity, spec.name, group=spec.group, permission=spec.permission)
        return ok

    def list_for(self, identity: Identity | None = None) -> List[ToolSpec]:
        return [s for s in self.all() if self.is_allowed(identity, s)]

    def schemas_for(self, identity: Identity | None = None) -> List[Dict[str, Any]]:
        return [s.schema() for s in self.list_for(identity)]

    def select(self, identity: Identity | None, query: str = "",
               *, limit: int | None = None) -> List[ToolSpec]:
        """按权限过滤后，根据名称/描述/分组关键词动态选择工具。"""
        allowed = self.list_for(identity)
        tokens = [t for t in re.split(r"\s+", str(query or "").lower()) if t]
        if not tokens:
            return allowed[:limit] if limit else allowed
        scored = []
        for spec in allowed:
            hay = f"{spec.name} {spec.description} {spec.group}".lower()
            score = sum(1 for t in tokens if t in hay)
            if score:
                scored.append((score, spec.name, spec))
        scored.sort(key=lambda item: (-item[0], item[1]))
        result = [item[2] for item in scored]
        return result[:limit] if limit else result

    # ── 参数校验 ─────────────────────────────────────────────
    @staticmethod
    def validate_args(spec: ToolSpec, args: Any) -> Dict[str, Any]:
        if args is None:
            args = {}
        if isinstance(args, str):
            import json
            try:
                args = json.loads(args) if args.strip() else {}
            except ValueError as e:
                raise ToolValidationError(f"参数不是合法 JSON: {e}") from e
        if not isinstance(args, dict):
            raise ToolValidationError("工具参数必须是 JSON 对象")
        schema = spec.parameters or {"type": "object", "properties": {}}
        try:
            import jsonschema
            try:
                jsonschema.validate(instance=args, schema=schema)
            except jsonschema.ValidationError as e:
                raise ToolValidationError(
                    f"参数校验失败: {e.message}",
                    details={"path": list(e.absolute_path), "tool": spec.name},
                ) from e
        except ImportError:  # pragma: no cover - jsonschema 缺失时退化为基础校验
            required = schema.get("required") or []
            missing = [k for k in required if k not in args]
            if missing:
                raise ToolValidationError(f"缺少必填参数: {', '.join(missing)}")
        return args

    # ── 执行 ─────────────────────────────────────────────────
    async def execute(self, name: str, arguments: Any, *,
                      identity: Identity | None = None,
                      task_id: str | None = None,
                      session_id: str | None = None,
                      timeout: float | None = None,
                      tool_call_id: str | None = None,
                      idempotency_key: str | None = None) -> Dict[str, Any]:
        identity = identity or get_current_identity()
        spec = self.get(name)
        start = time.perf_counter()
        if spec is None:
            result = self._result(False, name, None, f"工具不存在: {name}", "ToolNotFound", start,
                                  status="not_found")
            await self._log(identity, name, result, task_id, session_id, "deny", "not_found")
            raise ToolNotFound(f"工具不存在: {name}", details={"tool": name})

        # 第一次权限过滤（模型不可篡改身份：必须用外部注入 identity）
        if identity is None:
            result = self._result(False, name, None, "缺少身份上下文", "PermissionDenied", start,
                                  status="denied")
            await self._log(identity, name, result, task_id, session_id, "deny", "no_identity")
            raise PermissionDenied("缺少身份上下文", details={"tool": name})
        ok, reason = self.permission_checker.check(
            identity, spec.name, group=spec.group, permission=spec.permission)
        if not ok:
            result = self._result(False, name, None, reason, "PermissionDenied", start, status="denied")
            await self._log(identity, name, result, task_id, session_id, "deny", reason)
            raise PermissionDenied(reason, details={"tool": name})

        # 参数 Schema 校验
        try:
            parsed = self.validate_args(spec, arguments)
        except ToolValidationError as e:
            result = self._result(False, name, None, e.message, "ToolValidationError", start,
                                  status="error")
            await self._log(identity, name, result, task_id, session_id, "allow", "validation_error")
            raise

        # 执行前二次权限校验（防执行期间权限变化 / 恢复后权限回收）
        ok2, reason2 = self.permission_checker.check(
            identity, spec.name, group=spec.group, permission=spec.permission)
        if not ok2:
            result = self._result(False, name, None, reason2, "PermissionDenied", start, status="denied")
            await self._log(identity, name, result, task_id, session_id, "deny", reason2)
            raise PermissionDenied(reason2, details={"tool": name})

        effective_timeout = timeout if timeout is not None else (spec.timeout or self.default_timeout)

        async def _run_once() -> Dict[str, Any]:
            try:
                async def _call():
                    value = _invoke_handler(spec.handler, parsed, identity, task_id,
                                            idempotency_key=idempotency_key)
                    if inspect.isawaitable(value):
                        value = await value
                    return value

                if effective_timeout and effective_timeout > 0:
                    data = await asyncio.wait_for(_call(), timeout=float(effective_timeout))
                else:
                    data = await _call()
                return self._result(True, name, data, None, None, start, status="success")
            except asyncio.CancelledError:
                result = self._result(False, name, None, "工具调用被取消", "Cancelled", start,
                                      status="cancelled")
                await self._log(identity, name, result, task_id, session_id, "allow", "cancelled")
                raise
            except asyncio.TimeoutError:
                return self._result(False, name, None, f"工具执行超时 ({effective_timeout}s)",
                                    "TimeoutError", start, status="timeout")
            except Exception as e:
                return self._result(False, name, None, f"{type(e).__name__}: {e}",
                                    type(e).__name__, start, status="error")

        if idempotency_key:
            cache_key = hashlib.sha256(
                f"{identity.tenant_id}:{identity.user_id}:{spec.name}:{idempotency_key}"
                .encode("utf-8")).hexdigest()
            lock = self._idem_locks.setdefault(cache_key, asyncio.Lock())
            async with lock:
                cached = None
                if self.store is not None:
                    from sqlalchemy import select
                    row = await self.store.fetch_one(
                        select(tool_idempotency).where(tool_idempotency.c.key == cache_key))
                    if row:
                        cached = _json_load(row.get("result_json"), None)
                if cached is not None:
                    result = dict(cached)
                    result["idempotent_replay"] = True
                    await self._log(identity, name, result, task_id, session_id,
                                    "allow", "idempotent_replay")
                    return result
                result = await _run_once()
                if result.get("ok") and self.store is not None:
                    try:
                        await self.store.insert(tool_idempotency, {
                            "key": cache_key, "tool_name": spec.name,
                            "user_id": identity.user_id,
                            "tenant_id": identity.tenant_id,
                            "result_json": __import__("json").dumps(
                                result, ensure_ascii=False, default=str),
                            "created_at": time.time(),
                        })
                    except Exception:
                        pass
                await self._log(identity, name, result, task_id, session_id, "allow",
                                result.get("status") or "ok")
                return result

        result = await _run_once()
        await self._log(identity, name, result, task_id, session_id, "allow",
                        result.get("status") or "ok")
        return result

    @staticmethod
    def _result(ok: bool, name: str, data: Any, error: str | None, error_type: str | None,
                start: float, *, status: str) -> Dict[str, Any]:
        return {
            "ok": ok,
            "tool": name,
            "status": status,
            "data": data,
            "error": error,
            "error_type": error_type,
            "duration_ms": round((time.perf_counter() - start) * 1000, 3),
        }

    async def _log(self, identity: Identity | None, name: str, result: Dict[str, Any],
                   task_id: str | None, session_id: str | None,
                   decision: str, reason: str) -> None:
        entry = {
            "tool": name,
            "decision": decision,
            "reason": reason,
            "status": result.get("status"),
            "duration_ms": result.get("duration_ms"),
            "task_id": task_id,
            "user_id": identity.user_id if identity else "",
            "created_at": time.time(),
        }
        self.logs.append(entry)
        if len(self.logs) > 1000:
            self.logs = self.logs[-1000:]
        if self.audit is not None:
            if identity is None:
                identity = Identity.create({"user_id": "anonymous"})
            await self.audit.record(
                identity, name, decision, reason=reason, session_id=session_id,
                task_id=task_id, args=None, result=result,
            )


def _accepts_identity(fn: Callable[..., Any]) -> bool:
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return False
    return "identity" in sig.parameters or any(
        p.kind == p.VAR_KEYWORD for p in sig.parameters.values())


def _invoke(fn: Callable[..., Any], args: Dict[str, Any]) -> Any:
    return fn(**args)


def _invoke_handler(fn: Callable[..., Any], args: Dict[str, Any],
                    identity: Any, task_id: Any,
                    idempotency_key: Any = None) -> Any:
    """按函数签名注入 identity / task_id / idempotency_key，并只传递函数接受的业务参数。"""
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return fn(**args)
    params = sig.parameters
    has_kwargs = any(p.kind == p.VAR_KEYWORD for p in params.values())
    call_kwargs: Dict[str, Any] = {}
    for key, value in (args or {}).items():
        if key in params or has_kwargs:
            call_kwargs[key] = value
    if "identity" in params or has_kwargs:
        call_kwargs["identity"] = identity
    if "task_id" in params or has_kwargs:
        call_kwargs["task_id"] = task_id
    if "idempotency_key" in params:
        call_kwargs["idempotency_key"] = idempotency_key
    return fn(**call_kwargs)


class MCPToolAdapter:
    """外部 MCP Server 适配器（HTTP JSON-RPC / 已注入工具列表）。

    支持配置::

        {
            "name": "hr-mcp",
            "url": "https://mcp.example.com/rpc",
            "headers": {"Authorization": "Bearer ..."},
            "tools": [ {"name": "...", "description": "...", "inputSchema": {...}} ]  # 可选静态/已发现
        }
    """

    def __init__(self, registry: ToolRegistry, config: Dict[str, Any]):
        self.registry = registry
        self.config = dict(config or {})
        self.name = str(self.config.get("name") or self.config.get("server_name") or "mcp")
        self.url = str(self.config.get("url") or self.config.get("endpoint") or "")
        self.headers = dict(self.config.get("headers") or {})
        if self.config.get("api_key"):
            self.headers.setdefault("Authorization", f"Bearer {self.config['api_key']}")
        self.timeout = float(self.config.get("timeout") or 30.0)
        self._http = self.config.get("http_client")

    async def register_tools(self, tools: List[Dict[str, Any]] | None = None) -> List[ToolSpec]:
        discovered = tools if tools is not None else self.config.get("tools") or []
        if not discovered and self.url:
            discovered = await self._rpc_list()
        specs: List[ToolSpec] = []
        for item in discovered:
            if not isinstance(item, dict):
                continue
            remote_name = str(item.get("name") or "").strip()
            if not remote_name:
                continue
            tool_name = str(item.get("exposed_name") or f"{self.name}__{remote_name}")
            schema = item.get("inputSchema") or item.get("input_schema") or \
                item.get("parameters") or {"type": "object", "properties": {}}
            handler = self._make_handler(remote_name)
            spec = self.registry.register(ToolSpec(
                name=tool_name,
                description=str(item.get("description") or remote_name),
                parameters=schema,
                handler=handler,
                group=str(self.config.get("group") or f"mcp:{self.name}"),
                permission=self.config.get("permission"),
                timeout=self.config.get("timeout"),
                source="mcp",
                metadata={"mcp_server": self.name, "remote_name": remote_name},
            ))
            specs.append(spec)
        return specs

    def _make_handler(self, remote_name: str):
        async def _handler(identity: Any = None, task_id: Any = None, **args: Any):
            if self.config.get("handler"):
                fn = self.config["handler"]
                out = fn(remote_name, args)
                if inspect.isawaitable(out):
                    out = await out
                return out
            return await self._rpc_call(remote_name, args)
        return _handler

    async def _post(self, payload: Dict[str, Any]) -> Any:
        if not self.url:
            raise ToolExecutionError(f"MCP Server {self.name} 未配置 url 或 handler")
        import httpx
        client = self._http or httpx.AsyncClient(timeout=self.timeout)
        owned = self._http is None
        try:
            resp = await client.post(self.url, json=payload, headers=self.headers)
            resp.raise_for_status()
            data = resp.json()
            if isinstance(data, dict) and data.get("error"):
                raise ToolExecutionError(f"MCP 错误: {data['error']}")
            return data.get("result", data) if isinstance(data, dict) else data
        finally:
            if owned:
                await client.aclose()

    async def _rpc_list(self) -> List[Dict[str, Any]]:
        result = await self._post({
            "jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {},
        })
        return list((result or {}).get("tools") or []) if isinstance(result, dict) else []

    async def _rpc_call(self, name: str, args: Dict[str, Any]) -> Any:
        result = await self._post({
            "jsonrpc": "2.0", "id": 2, "method": "tools/call",
            "params": {"name": name, "arguments": args},
        })
        if isinstance(result, dict) and "content" in result and "structuredContent" in result:
            return result.get("structuredContent") or result.get("content")
        return result


__all__ = ["ToolSpec", "ToolRegistry", "MCPToolAdapter"]
