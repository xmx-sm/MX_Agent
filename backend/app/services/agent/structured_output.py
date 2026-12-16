"""结构化输出：字段校验、JSON Schema 生成、提示词约束与结果解析。"""

from __future__ import annotations

import json
import re
from typing import Any

from app.core.deps import ApiError

FIELD_TYPES = ("string", "number", "integer", "boolean", "array", "object")
_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
MAX_FIELDS = 50


def normalize_fields(raw: Any) -> list[dict[str, Any]]:
    """规范化用户自定义字段列表。

    每项：{name, type, description, required}。
    """
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ApiError("structured_output_fields 必须是字段数组")
    if len(raw) > MAX_FIELDS:
        raise ApiError(f"结构化输出字段最多 {MAX_FIELDS} 个")
    result: list[dict[str, Any]] = []
    seen: set[str] = set()
    for index, item in enumerate(raw, 1):
        if not isinstance(item, dict):
            raise ApiError(f"第 {index} 个字段必须是对象")
        name = str(item.get("name") or "").strip()
        if not _NAME_RE.match(name):
            raise ApiError(
                f"第 {index} 个字段名不合法：需以字母/下划线开头，仅含字母数字下划线（最多 64 字符）"
            )
        if name in seen:
            raise ApiError(f"字段名重复：{name}")
        seen.add(name)
        field_type = str(item.get("type") or "string").strip().lower()
        if field_type not in FIELD_TYPES:
            raise ApiError(
                f"字段 {name} 的类型不支持：{field_type}（可选 {'/'.join(FIELD_TYPES)}）"
            )
        result.append(
            {
                "name": name,
                "type": field_type,
                "description": str(item.get("description") or "").strip()[:500],
                "required": bool(item.get("required", False)),
            }
        )
    return result


def fields_to_json_schema(fields: list[dict[str, Any]]) -> dict[str, Any]:
    """字段列表转 JSON Schema。"""
    properties: dict[str, Any] = {}
    required: list[str] = []
    for field in fields:
        name = field["name"]
        schema: dict[str, Any] = {"type": field["type"]}
        if field.get("description"):
            schema["description"] = field["description"]
        if field["type"] == "array":
            schema["items"] = {"type": "string"}
        elif field["type"] == "object":
            schema["additionalProperties"] = True
        properties[name] = schema
        if field.get("required"):
            required.append(name)
    schema: dict[str, Any] = {
        "type": "object",
        "properties": properties,
        "additionalProperties": False,
    }
    if required:
        schema["required"] = required
    return schema


def build_structured_instruction(fields: list[dict[str, Any]]) -> str:
    """生成要求模型只输出 JSON 的系统提示词片段。"""
    schema = fields_to_json_schema(fields)
    return (
        "\n\n[结构化输出要求]\n"
        "请只输出一个合法 JSON 对象，不要输出 Markdown 代码块标记或额外说明文字。\n"
        "JSON 必须严格符合以下字段定义（缺失必填字段或类型错误视为无效）：\n"
        + json.dumps(schema, ensure_ascii=False)
    )


def extract_json_object(text: str) -> dict[str, Any]:
    """从模型输出中提取 JSON 对象（容错 Markdown 代码块/前后说明）。"""
    raw = str(text or "").strip()
    if raw.startswith("```"):
        raw = re.sub(r"^```[a-zA-Z0-9_-]*\s*", "", raw)
        raw = re.sub(r"\s*```$", "", raw).strip()
    try:
        value = json.loads(raw)
        if isinstance(value, dict):
            return value
    except (TypeError, ValueError):
        pass
    start = raw.find("{")
    end = raw.rfind("}")
    if start >= 0 and end > start:
        try:
            value = json.loads(raw[start:end + 1])
            if isinstance(value, dict):
                return value
        except (TypeError, ValueError):
            pass
    raise ValueError("模型输出不是合法 JSON 对象")


def _type_ok(value: Any, expected: str) -> bool:
    if expected == "string":
        return isinstance(value, str)
    if expected == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if expected == "boolean":
        return isinstance(value, bool)
    if expected == "array":
        return isinstance(value, list)
    if expected == "object":
        return isinstance(value, dict)
    return False


def validate_structured_value(value: Any, fields: list[dict[str, Any]]) -> list[str]:
    """按字段定义做基础类型/必填校验，返回错误列表。"""
    errors: list[str] = []
    if not isinstance(value, dict):
        return ["结构化输出必须是 JSON 对象"]
    for field in fields:
        name = field["name"]
        if name not in value:
            if field.get("required"):
                errors.append(f"缺少必填字段：{name}")
            continue
        if not _type_ok(value[name], field["type"]):
            errors.append(
                f"字段 {name} 类型应为 {field['type']}，实际为 {type(value[name]).__name__}"
            )
    allowed = {field["name"] for field in fields}
    extra = [key for key in value if key not in allowed]
    if extra:
        errors.append("包含未定义字段：" + ", ".join(sorted(map(str, extra))))
    return errors


def parse_structured_output(text: str, fields: list[dict[str, Any]]) -> dict[str, Any]:
    """解析并校验结构化输出；失败抛出 ValueError。"""
    value = extract_json_object(text)
    errors = validate_structured_value(value, fields)
    if errors:
        raise ValueError("；".join(errors))
    return value


__all__ = [
    "FIELD_TYPES",
    "normalize_fields",
    "fields_to_json_schema",
    "build_structured_instruction",
    "extract_json_object",
    "validate_structured_value",
    "parse_structured_output",
]
