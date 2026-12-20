# -*- coding: utf-8 -*-
"""模型客户端协议与适配器。

独立运行时只依赖协议：``complete(messages, tools) -> ModelResponse``。
支持注入任意模型客户端（含花嫁 Model Gateway / OpenAI 兼容网关）。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Awaitable, Callable, Dict, List, Optional

from .errors import ConfigError


@dataclass
class ModelResponse:
    content: str = ""
    tool_calls: List[Dict[str, Any]] = field(default_factory=list)
    usage: Dict[str, Any] = field(default_factory=dict)
    raw: Any = None

    def as_message(self) -> Dict[str, Any]:
        msg: Dict[str, Any] = {"role": "assistant", "content": self.content or ""}
        if self.tool_calls:
            msg["tool_calls"] = self.tool_calls
        return msg


def normalize_response(result: Any) -> ModelResponse:
    if isinstance(result, ModelResponse):
        return result
    if isinstance(result, str):
        return ModelResponse(content=result)
    if not isinstance(result, dict):
        raise ConfigError(f"模型客户端返回类型不支持: {type(result).__name__}")
    content = result.get("content", "")
    if content is None:
        content = ""
    if not isinstance(content, str):
        if isinstance(content, list):
            parts = []
            for block in content:
                if isinstance(block, dict) and block.get("type") in ("text", "output_text"):
                    parts.append(str(block.get("text") or block.get("content") or ""))
                elif isinstance(block, str):
                    parts.append(block)
            content = "".join(parts)
        else:
            content = str(content)
    calls = result.get("tool_calls") or []
    normalized = []
    for i, call in enumerate(calls):
        if not isinstance(call, dict):
            continue
        if "function" in call and isinstance(call["function"], dict):
            name = call["function"].get("name", "")
            args = call["function"].get("arguments", {})
            call_id = call.get("id") or f"call_{i}"
        else:
            name = call.get("name", "")
            args = call.get("arguments", call.get("input", call.get("args", {})))
            call_id = call.get("id") or f"call_{i}"
        if isinstance(args, str):
            try:
                args = json.loads(args) if args.strip() else {}
            except ValueError:
                args = {"__raw__": args}
        normalized.append({
            "id": str(call_id),
            "name": str(name),
            "arguments": args if isinstance(args, dict) else {"value": args},
        })
    return ModelResponse(
        content=content,
        tool_calls=normalized,
        usage=dict(result.get("usage") or {}),
        raw=result,
    )


class FunctionModelClient:
    """把同步/异步函数包装成模型客户端，便于外部注入/测试。"""

    def __init__(self, fn: Callable[..., Any]):
        if not callable(fn):
            raise ConfigError("model_fn 必须可调用")
        self.fn = fn
        self.calls: List[Dict[str, Any]] = []

    async def complete(self, messages: List[Dict[str, Any]], tools: List[Dict[str, Any]] | None = None,
                       **kwargs: Any) -> ModelResponse:
        import inspect
        self.calls.append({"messages": messages, "tools": tools, **kwargs})
        try:
            sig = inspect.signature(self.fn)
            params = list(sig.parameters.values())
            accepts_kwargs = any(p.kind == p.VAR_KEYWORD for p in params)
            if accepts_kwargs or len(params) >= 2:
                result = self.fn(messages, tools or [], **kwargs)
            else:
                result = self.fn(messages)
        except (TypeError, ValueError):
            result = self.fn(messages)
        if inspect.isawaitable(result):
            result = await result
        return normalize_response(result)


class OpenAICompatClient:
    """OpenAI 兼容 /chat/completions 客户端（含花嫁 Model Gateway）。"""

    def __init__(self, *, base_url: str, api_key: str = "", model: str = "gpt-4o-mini",
                 timeout: float = 60.0, provider: str = "openai",
                 headers: Dict[str, str] | None = None,
                 http_client: Any = None):
        self.base_url = str(base_url or "").rstrip("/")
        self.api_key = api_key
        self.model = model
        self.timeout = timeout
        self.provider = provider
        self.headers = dict(headers or {})
        self._http = http_client

    def _endpoint(self) -> str:
        base = self.base_url
        if not base:
            base = "https://api.openai.com/v1"
        if base.endswith("/chat/completions"):
            return base
        return base + "/chat/completions"

    def _headers(self) -> Dict[str, str]:
        headers = {"Content-Type": "application/json", **self.headers}
        if self.api_key and "Authorization" not in headers:
            headers["Authorization"] = f"Bearer {self.api_key}"
        if self.provider.lower() in ("huajia", "huarjia", "huajia_gateway"):
            headers.setdefault("X-Model-Gateway", "huajia")
        return headers

    def _payload(self, messages: List[Dict[str, Any]], tools: List[Dict[str, Any]] | None,
                 stream: bool, **kwargs: Any) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "model": kwargs.get("model") or self.model,
            "messages": messages,
            "stream": stream,
        }
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = kwargs.get("tool_choice", "auto")
        for key in ("temperature", "max_tokens", "top_p", "stop", "extra_body"):
            if key in kwargs and kwargs[key] is not None:
                if key == "extra_body" and isinstance(kwargs[key], dict):
                    payload.update(kwargs[key])
                else:
                    payload[key] = kwargs[key]
        return payload

    async def _client(self):
        if self._http is not None:
            return self._http
        import httpx
        return httpx.AsyncClient(timeout=self.timeout)

    async def complete(self, messages: List[Dict[str, Any]], tools: List[Dict[str, Any]] | None = None,
                       **kwargs: Any) -> ModelResponse:
        client = await self._client()
        owned = self._http is None
        try:
            resp = await client.post(
                self._endpoint(),
                headers=self._headers(),
                json=self._payload(messages, tools, False, **kwargs),
            )
            resp.raise_for_status()
            data = resp.json()
        finally:
            if owned:
                await client.aclose()
        choices = data.get("choices") or []
        if not choices:
            return ModelResponse(content="", usage=data.get("usage") or {}, raw=data)
        message = choices[0].get("message") or {}
        result = {"content": message.get("content") or "",
                  "tool_calls": message.get("tool_calls") or [],
                  "usage": data.get("usage") or {},
                  "raw": data}
        return normalize_response(result)

    async def stream(self, messages: List[Dict[str, Any]], tools: List[Dict[str, Any]] | None = None,
                     **kwargs: Any) -> AsyncIterator[Dict[str, Any]]:
        """SSE 流式：产出 ``{"type":"text_delta","text":...}`` 或最终 ``{"type":"response",...}``。"""
        client = await self._client()
        owned = self._http is None
        content_parts: List[str] = []
        calls: Dict[int, Dict[str, Any]] = {}
        usage: Dict[str, Any] = {}
        try:
            async with client.stream(
                "POST", self._endpoint(), headers=self._headers(),
                json=self._payload(messages, tools, True, **kwargs),
            ) as resp:
                resp.raise_for_status()
                async for line in resp.aiter_lines():
                    line = (line or "").strip()
                    if not line.startswith("data:"):
                        continue
                    data_str = line[5:].strip()
                    if data_str == "[DONE]":
                        break
                    try:
                        chunk = json.loads(data_str)
                    except ValueError:
                        continue
                    if chunk.get("usage"):
                        usage = chunk["usage"]
                    for choice in chunk.get("choices") or []:
                        delta = choice.get("delta") or {}
                        text = delta.get("content")
                        if text:
                            content_parts.append(text)
                            yield {"type": "text_delta", "text": text}
                        for tc in delta.get("tool_calls") or []:
                            idx = int(tc.get("index", 0))
                            entry = calls.setdefault(idx, {
                                "id": tc.get("id") or f"call_{idx}",
                                "name": "", "arguments": "",
                            })
                            if tc.get("id"):
                                entry["id"] = tc["id"]
                            fn = tc.get("function") or {}
                            if fn.get("name"):
                                entry["name"] += fn["name"]
                            if fn.get("arguments"):
                                entry["arguments"] += fn["arguments"]
        finally:
            if owned:
                await client.aclose()
        final_calls = []
        for idx in sorted(calls):
            entry = calls[idx]
            raw_args = entry.get("arguments") or "{}"
            try:
                args = json.loads(raw_args)
            except ValueError:
                args = {"__raw__": raw_args}
            final_calls.append({"id": entry["id"], "name": entry["name"], "arguments": args})
        yield {"type": "response", "response": ModelResponse(
            content="".join(content_parts), tool_calls=final_calls, usage=usage)}


def create_model_client(config: Any) -> Any:
    """按配置构建默认 OpenAI 兼容/花嫁网关客户端；外部已注入对象时原样返回。"""
    if config is None:
        return None
    if not isinstance(config, dict):
        return config
    if hasattr(config, "complete"):
        return config
    if callable(config) and not isinstance(config, dict):
        return FunctionModelClient(config)
    base_url = config.get("base_url") or config.get("gateway_url") or config.get("model_gateway_url") or ""
    api_key = config.get("api_key") or config.get("model_api_key") or ""
    model = config.get("model") or config.get("model_name") or "gpt-4o-mini"
    provider = str(config.get("provider") or "openai")
    if not base_url:
        raise ConfigError("缺少模型 base_url / model_gateway_url")
    return OpenAICompatClient(
        base_url=base_url, api_key=api_key, model=model,
        timeout=float(config.get("timeout") or 60.0),
        provider=provider,
        headers=config.get("headers") or {},
    )


__all__ = [
    "ModelResponse", "normalize_response", "FunctionModelClient",
    "OpenAICompatClient", "create_model_client",
]
