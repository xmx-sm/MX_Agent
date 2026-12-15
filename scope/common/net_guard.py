# -*- coding: utf-8 -*-
"""出站 URL 安全校验（SSRF 防护）。

平台里的网络工具（HTTP 请求、下载、浏览器抓取、在线 PDF）都接受用户可控的
URL。如果不做限制，登录用户可以让 Agent 访问 ``127.0.0.1``、内网网段或云厂商
元数据地址（``169.254.169.254``），从而探测 Redis / PostgreSQL / 管理接口。

本模块提供统一闸门：

- 只允许 ``http`` / ``https``；
- 禁止 URL 中携带用户名/密码；
- 主机名解析出的 **任意** 地址不是公网地址就拒绝（fail-closed）；
- 覆盖 IPv4 / IPv6 / IPv4-mapped / 6to4 / Teredo，以及回环、私网、链路本地、
  保留、组播、未指定、CGNAT 等特殊地址。

本模块不依赖任何工具域或模型层，可被 net / mcp 等出站组件复用。
"""

from __future__ import annotations

import asyncio
import ipaddress
import os
import re
import socket
from contextvars import ContextVar
from typing import Any, Iterable
from urllib.parse import urlsplit


class UnsafeUrl(ValueError):
    """URL 未通过出站安全校验。"""


_URL_POLICY: dict[str, Any] = {"mode": "off", "whitelist": [], "blacklist": []}
_REQUEST_URL_POLICY: ContextVar[dict[str, Any] | None] = ContextVar(
    "agent_scope_url_policy", default=None
)


def _split_rule_lines(value: Any) -> list[str]:
    """把字符串/列表规则拆成去重后的单条规则。"""
    if value is None:
        return []
    raw_items = value if isinstance(value, (list, tuple, set)) else [value]
    rules: list[str] = []
    for item in raw_items:
        if item is None:
            continue
        for part in re.split(r"[\n,]+", str(item)):
            text = part.strip()
            if not text or text.startswith("#"):
                continue
            if text not in rules:
                rules.append(text)
    return rules


def _compile_rule(raw: str) -> tuple[str, str, bool, int | None, str] | None:
    """把一条白/黑名单规则解析为 (scheme, host, 仅子域, port, path前缀)。"""
    text = str(raw or "").strip()
    if not text:
        return None
    has_scheme = "://" in text
    candidate = text if has_scheme else "http://" + text
    try:
        parts = urlsplit(candidate)
    except ValueError:
        return None
    scheme = parts.scheme.lower() if has_scheme else ""
    if has_scheme and scheme not in ("http", "https"):
        return None
    host = str(parts.hostname or "").strip().lower().rstrip(".")
    if not host:
        return None
    wildcard_only = host.startswith("*.")
    if wildcard_only:
        host = host[2:]
    if not host:
        return None
    try:
        host = host.encode("idna").decode("ascii") if not host.isascii() else host
    except UnicodeError:
        return None
    try:
        port = parts.port
    except ValueError:
        return None
    path = parts.path or ""
    if path == "/":
        path = ""
    return scheme, host, wildcard_only, port, path


def _compile_rules(value: Any) -> list[tuple[str, str, bool, int | None, str]]:
    """编译一组规则，非法规则忽略（不阻断其它规则）。"""
    compiled = []
    for raw in _split_rule_lines(value):
        rule = _compile_rule(raw)
        if rule is not None:
            compiled.append(rule)
    return compiled


def _build_url_policy(mode: Any, whitelist: Any, blacklist: Any) -> dict[str, Any]:
    normalized = str(mode or "off").strip().lower()
    aliases = {
        "none": "off", "false": "off", "0": "off",
        "block": "blacklist", "blocklist": "blacklist", "deny": "blacklist", "black": "blacklist",
        "allow": "whitelist", "allowlist": "whitelist", "white": "whitelist",
    }
    normalized = aliases.get(normalized, normalized)
    if normalized not in ("off", "blacklist", "whitelist"):
        raise ValueError(f"未知出站 URL 策略模式：{mode!r}")
    return {
        "mode": normalized,
        "whitelist": _compile_rules(whitelist),
        "blacklist": _compile_rules(blacklist),
    }


def set_url_policy(mode: str = "off", whitelist: Any = None, blacklist: Any = None) -> None:
    """设置全局出站 URL 访问策略。

    mode:
      - ``off``：不限制（默认）
      - ``blacklist``：命中黑名单即拒绝，其余放行
      - ``whitelist``：仅允许命中白名单；黑名单仍然一票否决

    规则支持：
      - 域名：``example.com``（同时匹配子域）、``*.example.com``（仅子域）
      - 可选端口/路径：``api.example.com/v1``、``http://127.0.0.1:8000/mcp``
      - 完整 URL 前缀：``https://api.example.com/v1``
    """
    _URL_POLICY.update(_build_url_policy(mode, whitelist, blacklist))


def set_request_url_policy(
    mode: str = "off", whitelist: Any = None, blacklist: Any = None
) -> None:
    """为当前异步请求/任务设置公司级出站 URL 策略（不影响其他并发租户）。"""
    _REQUEST_URL_POLICY.set(_build_url_policy(mode, whitelist, blacklist))


def clear_request_url_policy() -> None:
    """清除当前异步请求/任务的租户级覆盖，回落到全局策略。"""
    _REQUEST_URL_POLICY.set(None)


def get_url_policy() -> dict[str, Any]:
    """返回当前生效策略的只读快照（供诊断/测试使用）。"""
    policy = _REQUEST_URL_POLICY.get() or _URL_POLICY
    return {
        "mode": policy["mode"],
        "whitelist_count": len(policy["whitelist"]),
        "blacklist_count": len(policy["blacklist"]),
    }


def _rule_matches(
    rule: tuple[str, str, bool, int | None, str],
    scheme: str,
    host: str,
    port: int,
    path: str,
) -> bool:
    r_scheme, r_host, wildcard_only, r_port, r_path = rule
    if r_scheme and r_scheme != scheme:
        return False
    if r_port is not None and r_port != port:
        return False
    if wildcard_only:
        if host == r_host or not host.endswith("." + r_host):
            return False
    elif host != r_host and not host.endswith("." + r_host):
        return False
    if r_path:
        base = r_path.rstrip("/")
        if path != base and not path.startswith(base + "/"):
            return False
    return True


def _enforce_url_policy(scheme: str, host: str, port: int, path: str) -> None:
    """执行白/黑名单策略；拒绝时抛 UnsafeUrl。"""
    policy = _REQUEST_URL_POLICY.get() or _URL_POLICY
    mode = policy["mode"]
    if mode == "off":
        return
    blacklist = policy["blacklist"]
    if blacklist and any(_rule_matches(r, scheme, host, port, path) for r in blacklist):
        raise UnsafeUrl(f"目标 URL 命中出站访问黑名单（主机：{host}）")
    if mode == "whitelist":
        whitelist = policy["whitelist"]
        if not whitelist or not any(
            _rule_matches(r, scheme, host, port, path) for r in whitelist
        ):
            raise UnsafeUrl(f"目标 URL 不在出站访问白名单内（主机：{host}）")


def _embedded_ipv4(ip: Any) -> Iterable[Any]:
    """产出 IPv6 地址中内嵌的 IPv4 地址（用于检查映射/隧道地址）。"""
    if not isinstance(ip, ipaddress.IPv6Address):
        return ()
    values = []
    if ip.ipv4_mapped is not None:
        values.append(ip.ipv4_mapped)
    if ip.sixtofour is not None:
        values.append(ip.sixtofour)
    if ip.teredo is not None:
        server, client = ip.teredo
        values.extend([server, client])
    return values


def _is_public_ip(value: str) -> bool:
    """判断 IP 字符串是否为可访问的公网地址。"""
    raw = str(value).split("%", 1)[0]  # 去掉 IPv6 zone id（fe80::1%eth0）
    try:
        ip = ipaddress.ip_address(raw)
    except ValueError:
        return False

    # IPv4-mapped IPv6（::ffff:127.0.0.1）必须按内层 IPv4 判断。
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped

    if not ip.is_global:
        return False

    # 6to4 / Teredo 可能把内网 IPv4 包在“看起来公网”的 IPv6 里。
    if any(not embedded.is_global for embedded in _embedded_ipv4(ip)):
        return False
    return True


def _allow_internal() -> bool:
    """是否放行内网/本机地址（AGENT_SCOPE_ALLOW_INTERNAL_URLS，默认关闭）。"""
    return str(os.getenv("AGENT_SCOPE_ALLOW_INTERNAL_URLS") or "").strip().lower() in (
        "1", "true", "yes", "on",
    )


def _normalize_host(host: str) -> str:
    value = str(host or "").strip().rstrip(".")
    if not value:
        raise UnsafeUrl("URL 缺少主机名")
    if not _allow_internal() and (
        value.lower() in ("localhost", "localhost.localdomain")
        or value.lower().endswith(".localhost")
    ):
        raise UnsafeUrl("目标主机属于本机地址，已拒绝")
    try:
        # 非 ASCII 域名统一转成 IDNA，避免解析器与校验器看到不同的主机名。
        return value.encode("idna").decode("ascii") if not value.isascii() else value
    except UnicodeError as exc:
        raise UnsafeUrl(f"非法主机名：{exc}") from exc


def _parse_url(url: str) -> tuple[str, str, int, str]:
    if not isinstance(url, str) or not url.strip():
        raise UnsafeUrl("URL 不能为空")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in url):
        raise UnsafeUrl("URL 包含非法控制字符")

    parts = urlsplit(url.strip())
    scheme = parts.scheme.lower()
    if scheme not in ("http", "https"):
        raise UnsafeUrl("仅允许 http/https 协议")
    if parts.username is not None or parts.password is not None:
        raise UnsafeUrl("URL 不允许包含用户名或密码")

    host = _normalize_host(parts.hostname or "")
    try:
        port = parts.port or (443 if scheme == "https" else 80)
    except ValueError as exc:
        raise UnsafeUrl(f"URL 端口非法：{exc}") from exc
    if not (0 < port < 65536):
        raise UnsafeUrl("URL 端口非法")
    return scheme, host, port, (parts.path or "/")


def _resolve(host: str, port: int) -> list[str]:
    """解析主机名，返回去重后的 IP 字符串列表（DNS 失败即拒绝）。"""
    try:
        ipaddress.ip_address(host.split("%", 1)[0])
        return [host]
    except ValueError:
        pass

    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise UnsafeUrl(f"目标主机解析失败：{exc}") from exc

    addresses: list[str] = []
    for info in infos:
        addr = str(info[4][0])
        if addr not in addresses:
            addresses.append(addr)
    if not addresses:
        raise UnsafeUrl("目标主机没有解析到任何地址")
    return addresses


def check_url_sync(url: str) -> tuple[bool, str]:
    """同步校验 URL 是否可安全访问，返回 ``(allowed, reason)``。"""
    try:
        scheme, host, port, path = _parse_url(url)
        _enforce_url_policy(scheme, host, port, path)
        addresses = _resolve(host, port)
        for addr in addresses:
            if not _allow_internal() and not _is_public_ip(addr):
                raise UnsafeUrl(f"目标地址 {addr} 属于内网/保留地址，已拒绝")
    except UnsafeUrl as exc:
        return False, str(exc)
    except Exception as exc:  # noqa: BLE001 - 闸门必须 fail-closed
        return False, f"URL 安全校验失败：{type(exc).__name__}: {exc}"
    return True, ""


async def check_url(url: str) -> tuple[bool, str]:
    """异步校验 URL 是否可安全访问，返回 ``(allowed, reason)``。

    DNS 解析放到线程池，避免阻塞事件循环；解析失败按拒绝处理。
    """
    try:
        scheme, host, port, path = _parse_url(url)
        _enforce_url_policy(scheme, host, port, path)
        addresses = await asyncio.to_thread(_resolve, host, port)
        for addr in addresses:
            if not _allow_internal() and not _is_public_ip(addr):
                raise UnsafeUrl(f"目标地址 {addr} 属于内网/保留地址，已拒绝")
    except UnsafeUrl as exc:
        return False, str(exc)
    except Exception as exc:  # noqa: BLE001 - 闸门必须 fail-closed
        return False, f"URL 安全校验失败：{type(exc).__name__}: {exc}"
    return True, ""


__all__ = [
    "UnsafeUrl",
    "check_url",
    "check_url_sync",
    "set_url_policy",
    "set_request_url_policy",
    "clear_request_url_policy",
    "get_url_policy",
]
