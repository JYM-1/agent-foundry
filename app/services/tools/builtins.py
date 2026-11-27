from __future__ import annotations

import ast
import math
import operator
from datetime import UTC, datetime
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.core.errors import AppError

_BIN_OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}
_UNARY_OPS = {ast.UAdd: operator.pos, ast.USub: operator.neg}
_FUNCTIONS = {
    "abs": abs,
    "round": round,
    "min": min,
    "max": max,
    "sqrt": math.sqrt,
    "log": math.log,
    "sin": math.sin,
    "cos": math.cos,
}


def _eval_node(node: ast.AST, depth: int = 0) -> Any:
    if depth > 20:
        raise AppError("expression nested too deeply", code="tool_error", status_code=422)
    if isinstance(node, ast.Expression):
        return _eval_node(node.body, depth + 1)
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
        return node.value
    if isinstance(node, ast.BinOp) and type(node.op) in _BIN_OPS:
        left = _eval_node(node.left, depth + 1)
        right = _eval_node(node.right, depth + 1)
        if isinstance(node.op, ast.Pow) and (abs(right) > 100 or abs(left) > 1e6):
            raise AppError("exponent too large", code="tool_error", status_code=422)
        return _BIN_OPS[type(node.op)](left, right)
    if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY_OPS:
        return _UNARY_OPS[type(node.op)](_eval_node(node.operand, depth + 1))
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
        func = _FUNCTIONS.get(node.func.id)
        if func is None or node.keywords:
            raise AppError(f"function '{node.func.id}' is not allowed", code="tool_error", status_code=422)
        return func(*[_eval_node(arg, depth + 1) for arg in node.args])
    raise AppError("unsupported expression", code="tool_error", status_code=422)


def calculator(expression: str) -> dict[str, Any]:
    if len(expression) > 300:
        raise AppError("expression too long", code="tool_error", status_code=422)
    try:
        tree = ast.parse(expression, mode="eval")
    except SyntaxError as exc:
        raise AppError(f"invalid expression: {exc.msg}", code="tool_error", status_code=422) from exc
    result = _eval_node(tree)
    if isinstance(result, float) and (math.isinf(result) or math.isnan(result)):
        raise AppError("result is not a finite number", code="tool_error", status_code=422)
    return {"expression": expression, "result": result}


def current_time(timezone: str = "UTC") -> dict[str, Any]:
    try:
        zone = UTC if timezone.upper() == "UTC" else ZoneInfo(timezone)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise AppError(f"unknown timezone '{timezone}'", code="tool_error", status_code=422) from exc
    now = datetime.now(zone)
    return {"iso": now.isoformat(), "timezone": str(zone), "epoch": int(now.timestamp())}


BUILTIN_TOOLS: dict[str, dict[str, Any]] = {
    "calculator": {
        "description": "计算安全的算术表达式（数字、+ - * / // % **、sqrt/log/sin/cos）。",
        "input_schema": {
            "type": "object",
            "properties": {"expression": {"type": "string", "description": "例如 (12+4)*3/2"}},
            "required": ["expression"],
            "additionalProperties": False,
        },
        "handler": calculator,
    },
    "current_time": {
        "description": "返回指定 IANA 时区的当前日期与时间。",
        "input_schema": {
            "type": "object",
            "properties": {"timezone": {"type": "string", "description": "IANA 时区，例如 Asia/Shanghai"}},
            "additionalProperties": False,
        },
        "handler": current_time,
    },
}
