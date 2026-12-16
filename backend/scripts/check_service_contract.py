"""检查服务层契约：公开入口只接收 params 字典，且字典键必须为字符串字面量。"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SERVICES = ROOT / "app" / "services"

# 纯辅助 / 路径工具 / 进程入口：不遵循 params 字典协议，显式允许。
EXPLICIT_PARAM_HELPERS = {
    "app/services/access/tools/evaluate.py:approval_sources_of",
    "app/services/account/auth/token.py:async_bump_token_version",
    "app/services/agent/collaboration/roundtable_flow.py:build_mention_tool",
    "app/services/agent/resources/subagents.py:catalog_tool_names",
    "app/services/agent/resources/subagents.py:shrink_tool_names",
    "app/services/agent/resources/subagents.py:async_cleanup_all_expired",
    "app/services/agent/runtime/confirmations.py:permission_db_path",
    "app/services/agent/runtime/confirmations.py:create_partner_approval_handler",
    "app/services/agent/runtime/scope_bridge.py:tenant_root",
    "app/services/agent/runtime/scope_bridge.py:user_root",
    "app/services/agent/runtime/scope_bridge.py:company_dir",
    "app/services/agent/runtime/scope_bridge.py:dept_dir",
    "app/services/agent/runtime/scope_bridge.py:migrate_user_dirs",
    "app/services/agent/structured_output.py:normalize_fields",
    "app/services/agent/structured_output.py:fields_to_json_schema",
    "app/services/agent/structured_output.py:build_structured_instruction",
    "app/services/agent/structured_output.py:extract_json_object",
    "app/services/agent/structured_output.py:validate_structured_value",
    "app/services/agent/structured_output.py:parse_structured_output",
    "app/services/integrations/bots/stream_worker.py:main",
}


def _literal_key(node: ast.AST) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _collect_params_keys(
    node: ast.AST, path: str, errors: list[str]
) -> set[str]:
    """收集函数体内对 params 字典的字符串字面量键；拒绝动态/非字符串键。"""
    keys: set[str] = set()
    for child in ast.walk(node):
        if child is node:
            continue
        # params["key"]
        if isinstance(child, ast.Subscript) and isinstance(child.value, ast.Name):
            if child.value.id == "params":
                key = _literal_key(child.slice)
                if key is None:
                    errors.append(
                        f"{path}:{node.name}@{child.lineno} params 字典键必须是字符串字面量"
                    )
                else:
                    keys.add(key)
        # params.get("key") / params.pop("key") / params.setdefault("key", ...)
        if isinstance(child, ast.Call) and isinstance(child.func, ast.Attribute):
            owner = child.func.value
            if (
                isinstance(owner, ast.Name)
                and owner.id == "params"
                and child.func.attr in ("get", "pop", "setdefault")
            ):
                if not child.args:
                    errors.append(
                        f"{path}:{node.name}@{child.lineno} params.{child.func.attr} 缺少字典键"
                    )
                    continue
                key = _literal_key(child.args[0])
                if key is None:
                    errors.append(
                        f"{path}:{node.name}@{child.lineno} params.{child.func.attr} 的字典键必须是字符串字面量"
                    )
                else:
                    keys.add(key)
        # "key" in params
        if isinstance(child, ast.Compare) and isinstance(child.left, ast.Constant):
            if isinstance(child.left.value, str) and any(
                isinstance(op, (ast.In, ast.NotIn)) for op in child.ops
            ):
                if any(
                    isinstance(comp, ast.Name) and comp.id == "params"
                    for comp in child.comparators
                ):
                    keys.add(child.left.value)
    return keys


def _arity_ok(node: ast.FunctionDef | ast.AsyncFunctionDef) -> list[str]:
    """公开入口必须只接收一个名为 params 的位置参数（可带默认值）。"""
    return [arg.arg for arg in node.args.args]


def main() -> int:
    errors: list[str] = []
    checked = 0
    total_keys: set[str] = set()
    for path_abs in sorted(SERVICES.rglob("*.py")):
        try:
            rel = path_abs.relative_to(ROOT).as_posix()
        except ValueError:
            rel = path_abs.as_posix()
        tree = ast.parse(path_abs.read_text(encoding="utf-8"))
        for node in tree.body:
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            if node.name.startswith("_"):
                continue
            qualified = f"{rel}:{node.name}"
            if qualified in EXPLICIT_PARAM_HELPERS:
                continue
            checked += 1
            args = _arity_ok(node)
            if args != ["params"]:
                errors.append(
                    f"{qualified}@{node.lineno} 公开服务入口必须只接收 params: dict，当前 {args}"
                )
                continue
            # 允许整体转发 params 或无键访问的入口（保留统一字典签名）；
            # 只要访问了字典键，就必须是字符串字面量并在下方校验。
            keys = _collect_params_keys(node, f"{path_abs}:{node.name}", errors)
            total_keys.update(keys)
    if errors:
        print("服务契约检查失败：")
        for item in errors:
            print(" -", item)
        return 1
    print(
        "服务契约检查通过："
        f"{checked} 个公开服务入口全部使用 params 字典，"
        f"共检查 {len(total_keys)} 个字典键且均为字符串字面量"
        f"（另有 {len(EXPLICIT_PARAM_HELPERS)} 个显式参数辅助函数例外）。"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
