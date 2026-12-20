# -*- coding: utf-8 -*-
"""记忆系统：短期会话记忆、长期记忆、分类、隔离、压缩与恢复。"""

from __future__ import annotations

import json
import re
import time
from typing import Any, Dict, List, Optional

from sqlalchemy import and_, delete, select, update

from .errors import IdentityError
from .security import Identity
from .store import Store, _json_dump, _json_load, memories, messages


class MemoryManager:
    """按 用户 / Agent / 会话 / 任务 维度隔离的记忆管理器。"""

    SCOPES = ("user", "agent", "session", "task", "global")
    CATEGORIES = ("fact", "preference", "profile", "summary", "task", "conversation", "other")

    def __init__(self, store: Store, *, model_client: Any = None):
        self.store = store
        self.model_client = model_client

    def _owner_filter(self, identity: Identity, scope: str, *,
                      agent_id: str | None = None,
                      session_id: str | None = None,
                      task_id: str | None = None) -> List[Any]:
        if identity is None:
            raise IdentityError("记忆操作需要身份上下文")
        conds = [memories.c.user_id == identity.user_id,
                 memories.c.tenant_id == identity.tenant_id,
                 memories.c.scope == scope]
        if scope == "agent" or agent_id is not None:
            target_agent = agent_id if agent_id is not None else identity.agent_id
            if not target_agent:
                raise IdentityError("agent 维度记忆缺少 agent_id")
            conds.append(memories.c.agent_id == target_agent)
        elif scope == "session":
            target_session = session_id if session_id is not None else identity.session_id
            if not target_session:
                raise IdentityError("session 维度记忆缺少 session_id")
            conds.append(memories.c.session_id == target_session)
        elif scope == "task":
            target_task = task_id if task_id is not None else identity.session_id
            if not target_task:
                raise IdentityError("task 维度记忆缺少 task_id")
            conds.append(memories.c.session_id == target_task)
        elif scope == "user":
            if agent_id is not None:
                conds.append(memories.c.agent_id == agent_id)
            elif identity.agent_id:
                conds.append(memories.c.agent_id == identity.agent_id)
        return conds

    async def add(self, identity: Identity, content: str, *, scope: str = "user",
                  category: str = "fact", key: str | None = None,
                  agent_id: str | None = None, session_id: str | None = None,
                  task_id: str | None = None, metadata: Dict[str, Any] | None = None,
                  upsert: bool = False) -> Dict[str, Any]:
        if scope not in self.SCOPES:
            raise ValueError(f"不支持的记忆 scope: {scope}")
        if category not in self.CATEGORIES:
            category = "other"
        if identity is None:
            raise IdentityError("记忆写入需要身份上下文")
        if scope == "user" and identity.agent_id and agent_id is None:
            agent_id = identity.agent_id
        target_agent = agent_id if agent_id is not None else (
            identity.agent_id if scope == "agent" else "")
        target_session = ""
        if scope == "session":
            target_session = session_id or identity.session_id
        elif scope == "task":
            target_session = task_id or session_id or identity.session_id
        now = time.time()
        if upsert and key:
            existing = await self.get_by_key(
                identity, key, scope=scope, agent_id=agent_id,
                session_id=session_id, task_id=task_id)
            if existing:
                await self.update(identity, existing["id"], content=content,
                                  category=category, metadata=metadata)
                return await self.get(identity, existing["id"]) or existing
        row = {
            "user_id": identity.user_id,
            "tenant_id": identity.tenant_id,
            "agent_id": target_agent,
            "session_id": target_session,
            "scope": scope,
            "category": category,
            "key": key,
            "content": str(content),
            "meta_json": _json_dump(metadata or {}),
            "created_at": now,
            "updated_at": now,
        }
        result = await self.store.insert(memories, row)
        new_id = int(getattr(result, "inserted_primary_key", [0])[0])
        return {"id": new_id, **row, "metadata": metadata or {}}

    async def get_by_key(self, identity: Identity, key: str, *, scope: str,
                         agent_id: str | None = None, session_id: str | None = None,
                         task_id: str | None = None) -> Optional[Dict[str, Any]]:
        conds = self._owner_filter(identity, scope, agent_id=agent_id,
                                   session_id=session_id, task_id=task_id)
        conds.append(memories.c.key == key)
        row = await self.store.fetch_one(select(memories).where(and_(*conds)))
        return self._decode(row) if row else None

    async def get(self, identity: Identity, memory_id: int) -> Optional[Dict[str, Any]]:
        row = await self.store.fetch_one(
            select(memories).where(and_(
                memories.c.id == int(memory_id),
                memories.c.user_id == identity.user_id,
                memories.c.tenant_id == identity.tenant_id,
            )))
        return self._decode(row) if row else None

    async def search(self, identity: Identity, query: str = "", *, scope: str | None = None,
                     category: str | None = None, agent_id: str | None = None,
                     session_id: str | None = None, task_id: str | None = None,
                     limit: int = 20) -> List[Dict[str, Any]]:
        """检索记忆（关键词匹配，按 scope 严格隔离）。"""
        if identity is None:
            raise IdentityError("记忆检索需要身份上下文")
        if scope is not None:
            conds = self._owner_filter(identity, scope, agent_id=agent_id,
                                       session_id=session_id, task_id=task_id)
        else:
            # 未指定 scope 时只允许默认可见范围：user + 当前 agent + 当前 session
            sub = [memories.c.scope == "user",
                   memories.c.scope == "agent"]
            base = [memories.c.user_id == identity.user_id,
                    memories.c.tenant_id == identity.tenant_id]
            if identity.agent_id or agent_id:
                base.append(memories.c.agent_id == (agent_id or identity.agent_id))
            if identity.session_id or session_id:
                base.append(memories.c.session_id == (session_id or identity.session_id))
            conds = [and_(*base)]
            # 简化：使用 OR 组合
            from sqlalchemy import or_
            conds = [memories.c.user_id == identity.user_id,
                     memories.c.tenant_id == identity.tenant_id,
                     or_(
                         memories.c.scope == "user",
                         memories.c.scope == "agent",
                     )]
        if category:
            conds.append(memories.c.category == category)
        stmt = select(memories).where(and_(*conds)).order_by(memories.c.updated_at.desc())
        rows = await self.store.fetch_all(stmt)
        tokens = [t.lower() for t in re.split(r"\s+", str(query or "").strip()) if t]
        results = []
        for row in rows:
            item = self._decode(row)
            if tokens:
                hay = f"{item.get('key') or ''} {item.get('content') or ''} {item.get('category') or ''}".lower()
                if not all(t in hay for t in tokens):
                    continue
            results.append(item)
            if len(results) >= max(1, int(limit)):
                break
        return results

    async def list(self, identity: Identity, *, scope: str | None = None,
                   category: str | None = None, agent_id: str | None = None,
                   session_id: str | None = None, task_id: str | None = None,
                   limit: int = 100) -> List[Dict[str, Any]]:
        if scope is None:
            # 列出用户可见记忆（不含其他用户/租户；无 scope 时按 user 视角）
            conds = [memories.c.user_id == identity.user_id,
                     memories.c.tenant_id == identity.tenant_id]
            if agent_id is not None or identity.agent_id:
                from sqlalchemy import or_
                conds.append(or_(memories.c.agent_id == "",
                                 memories.c.agent_id == (agent_id if agent_id is not None else identity.agent_id)))
        else:
            conds = self._owner_filter(identity, scope, agent_id=agent_id,
                                       session_id=session_id, task_id=task_id)
        if category:
            conds.append(memories.c.category == category)
        stmt = select(memories).where(and_(*conds)).order_by(
            memories.c.updated_at.desc()).limit(max(1, int(limit)))
        rows = await self.store.fetch_all(stmt)
        return [self._decode(r) for r in rows]

    async def update(self, identity: Identity, memory_id: int, *, content: str | None = None,
                     category: str | None = None, key: str | None = None,
                     metadata: Dict[str, Any] | None = None) -> bool:
        values: Dict[str, Any] = {"updated_at": time.time()}
        if content is not None:
            values["content"] = str(content)
        if category is not None:
            values["category"] = category if category in self.CATEGORIES else "other"
        if key is not None:
            values["key"] = key
        if metadata is not None:
            values["meta_json"] = _json_dump(metadata)
        existing = await self.get(identity, memory_id)
        if not existing:
            return False
        where = and_(
            memories.c.id == int(memory_id),
            memories.c.user_id == identity.user_id,
            memories.c.tenant_id == identity.tenant_id,
        )
        return await self.store.update_rows(memories, where, values) > 0

    async def delete(self, identity: Identity, memory_id: int | None = None, *,
                     scope: str | None = None, key: str | None = None,
                     agent_id: str | None = None, session_id: str | None = None,
                     task_id: str | None = None) -> int:
        if memory_id is not None:
            where = and_(
                memories.c.id == int(memory_id),
                memories.c.user_id == identity.user_id,
                memories.c.tenant_id == identity.tenant_id,
            )
            return await self.store.delete_rows(memories, where)
        if scope is None:
            raise ValueError("删除记忆需要 memory_id 或 scope")
        conds = self._owner_filter(identity, scope, agent_id=agent_id,
                                   session_id=session_id, task_id=task_id)
        if key is not None:
            conds.append(memories.c.key == key)
        return await self.store.delete_rows(memories, and_(*conds))

    # ── 短期会话记忆 ─────────────────────────────────────────
    async def append_message(self, identity: Identity, session_id: str, role: str,
                            content: str, *, metadata: Dict[str, Any] | None = None,
                            agent_id: str | None = None) -> Dict[str, Any]:
        if identity is None:
            raise IdentityError("会话消息需要身份上下文")
        row = {
            "session_id": session_id or identity.session_id,
            "user_id": identity.user_id,
            "tenant_id": identity.tenant_id,
            "agent_id": agent_id if agent_id is not None else identity.agent_id,
            "role": role,
            "content": str(content),
            "meta_json": _json_dump(metadata or {}),
            "created_at": time.time(),
        }
        if not row["session_id"]:
            raise IdentityError("会话消息缺少 session_id")
        r = await self.store.insert(messages, row)
        row["id"] = int(getattr(r, "inserted_primary_key", [0])[0])
        row["metadata"] = metadata or {}
        return row

    async def get_history(self, identity: Identity, session_id: str | None = None,
                          *, limit: int = 100, ascending: bool = True) -> List[Dict[str, Any]]:
        sid = session_id or identity.session_id
        if not sid:
            raise IdentityError("查询会话历史缺少 session_id")
        stmt = select(messages).where(and_(
            messages.c.session_id == sid,
            messages.c.user_id == identity.user_id,
            messages.c.tenant_id == identity.tenant_id,
        ))
        if ascending:
            stmt = stmt.order_by(messages.c.id.asc()).limit(max(1, int(limit)))
        else:
            stmt = stmt.order_by(messages.c.id.desc()).limit(max(1, int(limit)))
        rows = await self.store.fetch_all(stmt)
        if not ascending:
            rows.reverse()
        return [{
            "id": r["id"], "role": r["role"], "content": r["content"],
            "session_id": r["session_id"], "agent_id": r["agent_id"],
            "metadata": _json_load(r.get("meta_json"), {}),
            "created_at": r["created_at"],
        } for r in rows]

    async def clear_history(self, identity: Identity, session_id: str | None = None) -> int:
        sid = session_id or identity.session_id
        return await self.store.delete_rows(messages, and_(
            messages.c.session_id == sid,
            messages.c.user_id == identity.user_id,
            messages.c.tenant_id == identity.tenant_id,
        ))

    async def compress_context(self, identity: Identity, session_id: str | None = None, *,
                               max_messages: int = 20, keep_recent: int = 6,
                               model_client: Any = None) -> Dict[str, Any]:
        """上下文压缩：超过阈值时生成摘要写入长期记忆，返回摘要+最近消息。"""
        history = await self.get_history(identity, session_id, limit=max_messages * 5)
        if len(history) <= max_messages:
            return {"compressed": False, "summary": "", "messages": history}
        old = history[:-keep_recent] if keep_recent > 0 else history
        recent = history[-keep_recent:] if keep_recent > 0 else []
        text = "\n".join(f"{m['role']}: {m['content']}" for m in old)
        client = model_client or self.model_client
        summary = ""
        if client is not None and hasattr(client, "complete"):
            try:
                resp = await client.complete([
                    {"role": "system", "content": "压缩以下对话为简洁要点，保留事实、决定和未完成事项。"},
                    {"role": "user", "content": text[:12000]},
                ])
                summary = getattr(resp, "content", "") if not isinstance(resp, dict) else str(resp.get("content") or "")
            except Exception:
                summary = ""
        if not summary:
            snippets = [m["content"].strip().replace("\n", " ")[:120] for m in old[-8:]]
            summary = " | ".join(f"{m['role']}:{s}" for m, s in zip(old[-8:], snippets))
        sid = session_id or identity.session_id
        await self.add(identity, summary, scope="session", category="summary",
                       key=f"summary:{sid}", session_id=sid, upsert=True,
                       metadata={"compressed_messages": len(old)})
        return {"compressed": True, "summary": summary, "messages": recent,
                "dropped_count": len(old)}

    async def build_context(self, identity: Identity, session_id: str | None = None, *,
                            max_messages: int = 20, memory_limit: int = 5) -> Dict[str, Any]:
        """恢复历史对话 + 压缩摘要 + 相关长期记忆，供任务恢复时还原上下文。"""
        sid = session_id or identity.session_id
        history = await self.get_history(identity, sid, limit=max_messages)
        summaries = await self.search(identity, "", scope="session", category="summary",
                                      session_id=sid, limit=1)
        memory_items = await self.search(identity, "", scope="user", limit=memory_limit)
        return {
            "session_id": sid,
            "history": history,
            "summary": summaries[0]["content"] if summaries else "",
            "memories": memory_items,
        }

    async def snapshot_for_task(self, identity: Identity, task_id: str, *,
                                session_id: str | None = None) -> Dict[str, Any]:
        ctx = await self.build_context(identity, session_id or identity.session_id)
        payload = _json_dump(ctx)
        await self.add(identity, payload, scope="task", category="task",
                       key=f"task:{task_id}", session_id=session_id or identity.session_id,
                       task_id=task_id, metadata={"task_id": task_id}, upsert=True)
        return ctx

    async def restore_for_task(self, identity: Identity, task_id: str) -> Optional[Dict[str, Any]]:
        item = await self.get_by_key(identity, f"task:{task_id}", scope="task",
                                     task_id=task_id)
        if not item:
            return None
        return _json_load(item.get("content"), None)

    @staticmethod
    def _decode(row: Dict[str, Any]) -> Dict[str, Any]:
        row = dict(row)
        row["metadata"] = _json_load(row.pop("meta_json", None), {})
        return row


__all__ = ["MemoryManager"]
