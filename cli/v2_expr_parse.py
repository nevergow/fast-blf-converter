"""Restricted text-to-v2-AST parser for CLI conditions and formulas (zero eval/exec).

Parses human-friendly expressions such as:
    current > 10 and BMS_Mode == "Drive"
    row_max([Cell_V_*]) - row_min([Cell_V_*])
    if(Current > 0, Voltage * Current / 1000, 0)
into schema-compliant `$defs/Ast` objects.
"""
from __future__ import annotations

import ast
import math
import re
from typing import Any

from cli.schema import ERR_EXPR_ERROR, CliError

MAX_EXPR_TEXT_BYTES = 16 * 1024
MAX_PARSE_DEPTH = 32
MAX_PARSE_NODES = 1024

_BRACKET_RE = re.compile(r"\[([^\[\]]+)\]|`([^`]+)`")
_IF_CALL_RE = re.compile(r"\bif\s*\(")

_BINOP_MAP: dict[type[ast.operator], str] = {
    ast.Add: "add",
    ast.Sub: "sub",
    ast.Mult: "mul",
    ast.Div: "div",
    ast.Mod: "mod",
    ast.Pow: "pow",
}

_CMP_MAP: dict[type[ast.cmpop], str] = {
    ast.Eq: "eq",
    ast.NotEq: "ne",
    ast.Lt: "lt",
    ast.LtE: "le",
    ast.Gt: "gt",
    ast.GtE: "ge",
}

_FN_ALIASES: dict[str, str] = {
    "__v2_if__": "if",
    "where": "if",
    "ln": "log",
    "avg": "row_mean",
    "movavg": "rolling_mean",
    "integral": "cumtrapz",
}


def _rewrite_if_keyword(text: str) -> str:
    """Replace `if(` outside quoted string literals with `__v2_if__(` so Python ast can parse it."""
    out: list[str] = []
    i = 0
    n = len(text)
    quote: str | None = None
    while i < n:
        ch = text[i]
        if quote is not None:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(text[i + 1])
                i += 2
                continue
            if ch == quote:
                quote = None
            i += 1
            continue
        if ch in ("'", '"'):
            quote = ch
            out.append(ch)
            i += 1
            continue
        # Check for standalone `if(`
        if text[i : i + 2] == "if" and (i == 0 or not (text[i - 1].isalnum() or text[i - 1] == "_")):
            j = i + 2
            while j < n and text[j].isspace():
                j += 1
            if j < n and text[j] == "(":
                out.append("__v2_if__")
                i += 2
                continue
        out.append(ch)
        i += 1
    return "".join(out)


def parse_v2_expr_text(expr: str) -> dict[str, Any]:
    """Parse a restricted expression string into a v2 `$defs/Ast` dictionary."""
    raw = str(expr or "").strip()
    if not raw:
        raise CliError(ERR_EXPR_ERROR, "Expression text cannot be empty")
    if len(raw.encode("utf-8")) > MAX_EXPR_TEXT_BYTES:
        raise CliError(ERR_EXPR_ERROR, f"Expression text exceeds {MAX_EXPR_TEXT_BYTES} byte limit")

    # Replace bracket/backtick references `[Cell_V_*]` or `` `ch1/M/S` `` with safe placeholder names.
    placeholders: dict[str, str] = {}

    def _sub_ref(match: re.Match[str]) -> str:
        ref_text = (match.group(1) or match.group(2) or "").strip()
        token = f"__v2_ref_{len(placeholders)}__"
        placeholders[token] = ref_text
        return token

    prepped = _BRACKET_RE.sub(_sub_ref, raw)
    prepped = _rewrite_if_keyword(prepped)
    # Convenience: allow `&&` / `||` / `!`? Keep standard Python `and` / `or` / `not` cleanly.
    try:
        tree = ast.parse(prepped, mode="eval")
    except SyntaxError as exc:
        raise CliError(ERR_EXPR_ERROR, f"Invalid expression syntax: {exc.msg}") from exc

    node_count = 0

    def _emit_ref(ref_str: str) -> dict[str, Any]:
        if "*" in ref_str or "?" in ref_str:
            return {"op": "glob", "pattern": ref_str}
        return {"op": "var", "key": ref_str}

    def _visit(node: ast.AST, depth: int) -> dict[str, Any]:
        nonlocal node_count
        if depth > MAX_PARSE_DEPTH:
            raise CliError(ERR_EXPR_ERROR, f"Expression nesting depth exceeds {MAX_PARSE_DEPTH}")
        node_count += 1
        if node_count > MAX_PARSE_NODES:
            raise CliError(ERR_EXPR_ERROR, f"Expression node count exceeds {MAX_PARSE_NODES}")

        if isinstance(node, ast.Constant):
            val = node.value
            if isinstance(val, bool):
                return {"op": "const", "value": val}
            if isinstance(val, (int, float)):
                fval = float(val)
                if not math.isfinite(fval):
                    raise CliError(ERR_EXPR_ERROR, "Non-finite numeric constant is not allowed")
                return {"op": "const", "value": val}
            if isinstance(val, str):
                if len(val) > 512:
                    raise CliError(ERR_EXPR_ERROR, "String literal exceeds 512 chars")
                return {"op": "const", "value": val}
            if val is None:
                return {"op": "const", "value": None}
            raise CliError(ERR_EXPR_ERROR, f"Unsupported literal type: {type(val).__name__}")

        if isinstance(node, ast.Name):
            ident = node.id
            if ident in placeholders:
                ref_str = placeholders[ident]
                if not ref_str:
                    raise CliError(ERR_EXPR_ERROR, "Empty signal reference")
                return _emit_ref(ref_str)
            if ident in ("true", "True"):
                return {"op": "const", "value": True}
            if ident in ("false", "False"):
                return {"op": "const", "value": False}
            if ident in ("null", "None"):
                return {"op": "const", "value": None}
            if ident in ("pi", "PI"):
                return {"op": "const", "value": math.pi}
            if ident == "e":
                return {"op": "const", "value": math.e}
            return _emit_ref(ident)

        if isinstance(node, ast.UnaryOp):
            arg = _visit(node.operand, depth + 1)
            if isinstance(node.op, ast.UAdd):
                return arg
            if isinstance(node.op, ast.USub):
                if arg.get("op") == "const" and isinstance(arg.get("value"), (int, float)) and not isinstance(arg.get("value"), bool):
                    return {"op": "const", "value": -arg["value"]}
                return {"op": "call", "fn": "neg", "args": [arg]}
            if isinstance(node.op, ast.Not):
                return {"op": "call", "fn": "not", "args": [arg]}
            raise CliError(ERR_EXPR_ERROR, f"Unsupported unary operator: {type(node.op).__name__}")

        if isinstance(node, ast.BinOp):
            fn = _BINOP_MAP.get(type(node.op))
            if fn is None:
                raise CliError(ERR_EXPR_ERROR, f"Unsupported binary operator: {type(node.op).__name__}")
            return {
                "op": "call",
                "fn": fn,
                "args": [_visit(node.left, depth + 1), _visit(node.right, depth + 1)],
            }

        if isinstance(node, ast.BoolOp):
            fn = "and" if isinstance(node.op, ast.And) else "or"
            items = [_visit(v, depth + 1) for v in node.values]
            cur = items[0]
            for nxt in items[1:]:
                cur = {"op": "call", "fn": fn, "args": [cur, nxt]}
            return cur

        if isinstance(node, ast.Compare):
            left = _visit(node.left, depth + 1)
            parts: list[dict[str, Any]] = []
            cur_left = left
            for op, comp in zip(node.ops, node.comparators):
                fn = _CMP_MAP.get(type(op))
                if fn is None:
                    raise CliError(ERR_EXPR_ERROR, f"Unsupported comparison operator: {type(op).__name__}")
                right = _visit(comp, depth + 1)
                parts.append({"op": "call", "fn": fn, "args": [cur_left, right]})
                cur_left = right
            cur = parts[0]
            for nxt in parts[1:]:
                cur = {"op": "call", "fn": "and", "args": [cur, nxt]}
            return cur

        if isinstance(node, ast.Call):
            if not isinstance(node.func, ast.Name):
                raise CliError(ERR_EXPR_ERROR, "Only direct named function calls are allowed")
            if node.keywords:
                raise CliError(ERR_EXPR_ERROR, "Keyword arguments are not allowed in v2 expressions")
            raw_fn = node.func.id
            fn = _FN_ALIASES.get(raw_fn, raw_fn)
            args = [_visit(a, depth + 1) for a in node.args]
            return {"op": "call", "fn": fn, "args": args}

        raise CliError(ERR_EXPR_ERROR, f"Disallowed syntax element in v2 expression: {type(node).__name__}")

    return _visit(tree.body, 1)


__all__ = ["parse_v2_expr_text"]
