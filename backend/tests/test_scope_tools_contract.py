"""scope/ 工具层契约测试：入口签名、function 路由、错误信封与统一分发。"""

from __future__ import annotations

import ast
import asyncio
import importlib
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scope.main import async_dispatch  # noqa: E402


SCOPE_TOOL_ENTRIES = (
    ("scope.tools.db.main_db", "async_db_tools", {"list_databases", "list_tables", "describe_table", "table_data", "count_table", "run_query"}),
    ("scope.tools.db.main_db", "async_db_write_tools", {"insert_row", "update_rows", "delete_rows", "run_write"}),
    ("scope.tools.net.main_net", "async_req_tools", {"get_weather", "getcityid", "get_weather_wttr", "http_request", "download"}),
    ("scope.tools.net.main_crawl", "async_crawl_tools", {"crawl", "crawl_many", "deep_crawl", "screenshot", "extract_pdf"}),
    ("scope.tools.mail.main_mail", "async_email_tools", {"send_email", "receive_email", "find_email", "to_mail"}),
    ("scope.tools.system.main_sys", "async_sys_tools", {"cmd_run"}),
    ("scope.tools.rag.main_rag", "async_rag_tools", {"write", "read", "search", "delete", "delete_collection", "list", "documents", "list_documents", "storage", "ensure_storage"}),
)


def _assert_envelope(result: dict, *, expected_code: int | None = None) -> None:
    assert isinstance(result, dict), result
    assert {"code", "data", "message"} <= set(result), result
    assert isinstance(result["code"], int)
    assert "msg" not in result
    if expected_code is not None:
        assert result["code"] == expected_code, result


@pytest.mark.parametrize("module_name,entry_name,supported", SCOPE_TOOL_ENTRIES)
def test_scope_tool_entry_rejects_bad_input(module_name, entry_name, supported):
    module = importlib.import_module(module_name)
    entry = getattr(module, entry_name)
    _assert_envelope(asyncio.run(entry("not-a-dict")), expected_code=400)
    _assert_envelope(asyncio.run(entry({})), expected_code=400)
    _assert_envelope(
        asyncio.run(entry({"function": "__no_such_function__"})),
        expected_code=400,
    )


@pytest.mark.parametrize("module_name,entry_name,supported", SCOPE_TOOL_ENTRIES)
def test_scope_tool_dispatch_branches_match_contract(module_name, entry_name, supported):
    """工具入口的支持清单与路由分支/常量声明必须一致。"""
    module = importlib.import_module(module_name)
    if module_name.endswith("main_db"):
        attr = "WRITE_FUNCTIONS" if entry_name == "async_db_write_tools" else "FUNCTIONS"
        found = set(getattr(module, attr))
    elif module_name.endswith("main_rag"):
        found = set(module.FUNCTIONS)
    else:
        tree = ast.parse(Path(module.__file__).read_text(encoding="utf-8"))
        found = set()
        for node in ast.walk(tree):
            if not isinstance(node, ast.Compare):
                continue
            if not (
                isinstance(node.left, ast.Name)
                and node.left.id == "function"
                and len(node.ops) == 1
                and isinstance(node.ops[0], ast.Eq)
                and len(node.comparators) == 1
                and isinstance(node.comparators[0], ast.Constant)
                and isinstance(node.comparators[0].value, str)
            ):
                continue
            found.add(node.comparators[0].value)
    assert found == supported, (module_name, found ^ supported)


def test_mcp_tool_entry_contract():
    from scope.tools.mcp.main_mcp import async_mcp_tools

    _assert_envelope(asyncio.run(async_mcp_tools("not-a-dict")), expected_code=400)
    # 未配置 MCP：返回错误信封但不裸抛异常
    result = asyncio.run(async_mcp_tools({}))
    _assert_envelope(result)
    assert result["code"] in (200, 400)


def test_scope_dispatch_contract():
    async def scenario():
        for bad in (
            "not-a-dict",
            {},
            {"domain": "tool"},
            {"action": "ping"},
            {"domain": "unknown-domain", "action": "x"},
            {"domain": "tool", "action": "unknown-tool"},
            {"domain": "system", "action": "unknown-action"},
        ):
            _assert_envelope(await async_dispatch(bad), expected_code=400)

        ping = await async_dispatch({"domain": "system", "action": "ping"})
        _assert_envelope(ping, expected_code=200)
        assert ping["data"] == {"ok": True}

        caps = await async_dispatch({"domain": "system", "action": "capabilities"})
        _assert_envelope(caps, expected_code=200)
        for domain in ("tool", "rag", "llm", "media", "agent", "permission", "middleware", "workspace", "realtime", "config", "system"):
            assert domain in caps["data"]
        for tool in ("db", "net", "mail", "mcp", "system", "rag"):
            assert tool in caps["data"]["tool"]

        # tool 分发：空业务参数应返回统一错误信封
        bad_tool = await async_dispatch({"domain": "tool", "action": "db", "data": {}})
        _assert_envelope(bad_tool, expected_code=400)

        # config 分发：缺少 key 返回 400，未命中 action 返回 400
        _assert_envelope(
            await async_dispatch({"domain": "config", "action": "get", "data": {}}),
            expected_code=400,
        )
        _assert_envelope(
            await async_dispatch({"domain": "config", "action": "bad"}),
            expected_code=400,
        )

    asyncio.run(scenario())


def test_net_file_gate_contract():
    from scope.tools.net._fs import _check_read, _check_write, _to_bool_tuple

    assert _to_bool_tuple((True, "")) == (True, "")
    assert _to_bool_tuple((False, "denied")) == (False, "denied")
    assert _to_bool_tuple({"code": 200, "data": {"allowed": False, "reason": "x"}}) == (
        False,
        "x",
    )
    for bad in (None, "not-a-dict", {"path": ""}, {"path": {"x": 1}}):
        for fn in (_check_read, _check_write):
            result = fn(bad)
            _assert_envelope(result, expected_code=400)
            assert result["code"] == 400
