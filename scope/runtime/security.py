# -*- coding: utf-8 -*-
"""身份、权限、审计与脱敏。

身份完全由外部注入（``IdentityResolver``），模型/工具参数中的任何身份字段
都会被忽略。工具执行时做二次权限校验，任务恢复时重新校验。
"""

from __future__ import annotations

import contextvars
import copy
import hashlib
import json
import re
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterable, List, Optional, Set
from urllib.parse import urlsplit

from .errors import IdentityError, PermissionDenied
from .store import Store, _json_dump

_SENSITIVE_KEY_RE = re.compile(
    r"(api[_-]?key|secret|password|passwd|pwd|token|authorization|cookie|credential|private[_-]?key|session[_-]?id)",
    re.IGNORECASE,
)
_SENSITIVE_VALUE_RE = re.compile(r"(sk-[A-Za-z0-9_-]{8,}|Bearer\s+[A-Za-z0-9._-]+)")


@dataclass(frozen=True)
class Identity:
    """不可变身份上下文。由外部认证中间件/调用方注入，模型不可覆盖。"""

    user_id: str
    tenant_id: str = ""
    roles: tuple = ()
    permissions: frozenset = frozenset()
    allowed_tools: Optional[frozenset] = None   # None 表示不限制工具名
    denied_tools: frozenset = frozenset()
    allowed_groups: Optional[frozenset] = None
    session_id: str = ""
    agent_id: str = ""
    trace_id: str = ""
    metadata: tuple = ()  # 可哈希 KV 元组，附带只读信息

    @classmethod
    def create(cls, data: Dict[str, Any] | "Identity" | None = None, **overrides: Any) -> "Identity":
        if isinstance(data, Identity):
            if not overrides:
                return data
            data = data.to_dict()
        data = dict(data or {})
        data.update(overrides)
        user_id = str(data.get("user_id") or data.get("sub") or "").strip()
        if not user_id:
            raise IdentityError("外部身份缺少 user_id")
        tenant_id = str(data.get("tenant_id") or data.get("org_id") or "")
        roles = data.get("roles") or ()
        if isinstance(roles, str):
            roles = [roles]

        def as_frozen(value: Any, none_if_none: bool = True) -> Optional[frozenset]:
            if value is None and none_if_none:
                return None
            if isinstance(value, str):
                value = [value]
            return frozenset(str(v) for v in (value or []))

        meta_raw = data.get("metadata") or {}
        if isinstance(meta_raw, dict):
            meta = tuple(sorted((str(k), _hashable(v)) for k, v in meta_raw.items()))
        elif isinstance(meta_raw, (list, tuple)):
            meta = tuple(meta_raw)
        else:
            meta = ()
        return cls(
            user_id=user_id,
            tenant_id=tenant_id,
            roles=tuple(str(r) for r in roles),
            permissions=as_frozen(data.get("permissions"), False) or frozenset(),
            allowed_tools=as_frozen(data.get("allowed_tools", data.get("tools"))),
            denied_tools=as_frozen(data.get("denied_tools"), False) or frozenset(),
            allowed_groups=as_frozen(data.get("allowed_groups", data.get("groups"))),
            session_id=str(data.get("session_id") or ""),
            agent_id=str(data.get("agent_id") or ""),
            trace_id=str(data.get("trace_id") or ""),
            metadata=meta,
        )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "user_id": self.user_id,
            "tenant_id": self.tenant_id,
            "roles": list(self.roles),
            "permissions": sorted(self.permissions),
            "allowed_tools": None if self.allowed_tools is None else sorted(self.allowed_tools),
            "denied_tools": sorted(self.denied_tools),
            "allowed_groups": None if self.allowed_groups is None else sorted(self.allowed_groups),
            "session_id": self.session_id,
            "agent_id": self.agent_id,
            "trace_id": self.trace_id,
            "metadata": dict(self.metadata),
        }

    def with_context(self, *, session_id: str | None = None, agent_id: str | None = None) -> "Identity":
        data = self.to_dict()
        if session_id is not None:
            data["session_id"] = session_id
        if agent_id is not None:
            data["agent_id"] = agent_id
        return Identity.create(data)

    def is_admin(self) -> bool:
        return bool({"admin", "super_admin", "platform_admin"} & set(self.roles))

    def child(self, *, agent_id: str = "", session_id: str = "",
              allowed_tools: Iterable[str] | None = None,
              shrink_only: bool = True) -> "Identity":
        """派生子 Agent 身份：权限只能收缩不能扩大。"""
        parent_allowed = self.allowed_tools
        if allowed_tools is not None:
            subset = frozenset(str(t) for t in allowed_tools)
            if parent_allowed is not None:
                child_allowed = parent_allowed & subset
            else:
                child_allowed = subset if shrink_only else subset
        else:
            child_allowed = parent_allowed
        data = self.to_dict()
        data["allowed_tools"] = None if child_allowed is None else sorted(child_allowed)
        data["agent_id"] = agent_id or self.agent_id
        if session_id:
            data["session_id"] = session_id
        return Identity.create(data)


def _hashable(value: Any) -> Any:
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return json.dumps(value, sort_keys=True, ensure_ascii=False, default=str)


_current_identity: contextvars.ContextVar[Optional[Identity]] = contextvars.ContextVar(
    "scope_runtime_identity", default=None)


def get_current_identity() -> Optional[Identity]:
    return _current_identity.get()


def set_current_identity(identity: Optional[Identity]):
    return _current_identity.set(identity)


def reset_current_identity(token: Any) -> None:
    try:
        _current_identity.reset(token)
    except ValueError:
        pass


class IdentityResolver:
    """外部身份注入入口。

    支持:
    - 直接传 ``Identity`` / dict / 返回它们的 callable
    - 从请求头/上下文字典解析（由独立接入方自行调用）
    - 缺省会话用户（仅测试/本地开发，生产应显式配置）
    """

    def __init__(self, source: Any = None, *, allow_default: bool = False):
        self.source = source
        self.allow_default = allow_default

    async def resolve(self, connection: Any = None, overrides: Dict[str, Any] | None = None) -> Identity:
        source = self.source
        raw: Any = source
        if callable(source):
            raw = source(connection)
            if hasattr(raw, "__await__"):
                raw = await raw
        if raw is None:
            if self.allow_default:
                raw = {"user_id": "local", "roles": ["admin"]}
            else:
                raise IdentityError("未注入外部用户身份")
        base = Identity.create(raw)
        if overrides:
            # 仅允许补充会话/Agent 上下文；调用方显式传入优先
            base = base.with_context(
                session_id=overrides.get("session_id") or base.session_id,
                agent_id=overrides.get("agent_id") or base.agent_id,
            )
        return base


class PermissionChecker:
    """工具权限判定（纯函数，可重复调用）。"""

    def __init__(self, default_allow: bool = True):
        self.default_allow = bool(default_allow)

    def check(self, identity: Identity, tool_name: str, *,
              group: str | None = None, permission: str | None = None) -> tuple[bool, str]:
        if identity is None:
            return False, "缺少身份上下文"
        name = str(tool_name or "")
        if name in identity.denied_tools:
            return False, f"工具 {name} 被拒绝"
        if identity.allowed_tools is not None and name not in identity.allowed_tools:
            return False, f"工具 {name} 不在允许列表中"
        if group and identity.allowed_groups is not None and group not in identity.allowed_groups:
            return False, f"工具组 {group} 不在允许列表中"
        if permission and permission not in identity.permissions and not identity.is_admin():
            return False, f"缺少权限 {permission}"
        if not self.default_allow and identity.allowed_tools is None and not identity.is_admin():
            return False, "默认拒绝：未显式授权工具"
        return True, "ok"

    def assert_allowed(self, identity: Identity, tool_name: str, *,
                       group: str | None = None, permission: str | None = None) -> None:
        ok, reason = self.check(identity, tool_name, group=group, permission=permission)
        if not ok:
            raise PermissionDenied(reason, details={"tool": tool_name})


def mask_value(value: Any, *, enabled: bool = True) -> Any:
    if not enabled:
        return value
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            if _SENSITIVE_KEY_RE.search(str(k)):
                out[k] = "***"
            else:
                out[k] = mask_value(v, enabled=enabled)
        return out
    if isinstance(value, (list, tuple)):
        return [mask_value(v, enabled=enabled) for v in value]
    if isinstance(value, str):
        masked = _SENSITIVE_VALUE_RE.sub("***", value)
        # 简单脱敏邮箱与手机号
        masked = re.sub(r"[\w.+-]+@[\w-]+\.[\w.-]+", "***@***", masked)
        masked = re.sub(r"(?<!\d)1[3-9]\d{9}(?!\d)", "***********", masked)
        return masked
    return value


class AuditLogger:
    """工具调用审计（落库 + 内存回调 + 日志脱敏）。"""

    def __init__(self, store: Store, *, mask: bool = True, sink: Callable[[dict], Any] | None = None):
        self.store = store
        self.mask = mask
        self.sink = sink

    async def record(self, identity: Identity, tool_name: str, decision: str, *,
                     reason: str = "", session_id: str | None = None,
                     task_id: str | None = None, args: Any = None,
                     result: Any = None) -> None:
        masked_args = mask_value(args, enabled=self.mask)
        masked_result = mask_value(result, enabled=self.mask)
        entry = {
            "user_id": identity.user_id if identity else "",
            "tenant_id": identity.tenant_id if identity else "",
            "agent_id": identity.agent_id if identity else "",
            "session_id": session_id or (identity.session_id if identity else ""),
            "task_id": task_id,
            "tool_name": tool_name,
            "decision": decision,
            "reason": reason,
            "args": masked_args,
            "result": masked_result,
        }
        await self.store.add_audit(
            user_id=entry["user_id"], tenant_id=entry["tenant_id"],
            agent_id=entry["agent_id"], session_id=entry["session_id"],
            task_id=task_id, tool_name=tool_name, decision=decision,
            reason=reason, args=masked_args, result=masked_result,
        )
        if self.sink is not None:
            try:
                r = self.sink(entry)
                if hasattr(r, "__await__"):
                    await r
            except Exception:
                pass

    async def list(self, *, user_id: str | None = None, tenant_id: str | None = None,
                   task_id: str | None = None, limit: int = 100) -> List[Dict[str, Any]]:
        from sqlalchemy import select, and_
        from .store import audit_logs, _json_load
        conds = []
        if user_id is not None:
            conds.append(audit_logs.c.user_id == user_id)
        if tenant_id is not None:
            conds.append(audit_logs.c.tenant_id == tenant_id)
        if task_id is not None:
            conds.append(audit_logs.c.task_id == task_id)
        stmt = select(audit_logs)
        if conds:
            stmt = stmt.where(and_(*conds))
        stmt = stmt.order_by(audit_logs.c.id.desc()).limit(max(1, int(limit)))
        rows = await self.store.fetch_all(stmt)
        for row in rows:
            row["args"] = _json_load(row.pop("args_json"), None)
            row["result"] = _json_load(row.pop("result_json"), None)
        return rows


__all__ = [
    "Identity", "IdentityResolver", "PermissionChecker", "AuditLogger",
    "get_current_identity", "set_current_identity", "reset_current_identity",
    "mask_value",
]
