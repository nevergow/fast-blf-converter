"""Idempotent formula code formatter for the redesigned formula editor (Roadmap N8).

Preserves exact operator precedence, bracketed signal/variable/wildcard references
(`[Signal]`, `[ch1/Msg/Sig]`, `[CellV_*]`), string literals, and numeric literals.
Never invents or drops tokens; if the expression has syntax errors, returns the
original text alongside an actionable error message without mutating user input.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class _Tok:
    kind: str  # NUM, IDENT, REF, STR, OP, LP, RP, COMMA, EOF
    text: str
    pos: int


_TWO_CHAR_OPS = {"==", "!=", ">=", "<=", "&&", "||", "**"}
_ONE_CHAR_OPS = set("+-*/^><!%")


def _tokenize(src: str) -> list[_Tok]:
    out: list[_Tok] = []
    i = 0
    n = len(src)
    while i < n:
        ch = src[i]
        if ch.isspace():
            i += 1
            continue
        if ch == "[":
            end = src.find("]", i + 1)
            if end < 0:
                raise ValueError(f"未闭合的引用括号 '['（位置 {i + 1}）")
            out.append(_Tok("REF", src[i : end + 1], i))
            i = end + 1
            continue
        if ch in ('"', "'"):
            q = ch
            j = i + 1
            buf = [q]
            closed = False
            while j < n:
                c = src[j]
                buf.append(c)
                if c == "\\" and j + 1 < n:
                    j += 1
                    buf.append(src[j])
                elif c == q:
                    closed = True
                    j += 1
                    break
                j += 1
            if not closed:
                raise ValueError(f"未闭合的字符串字面量（位置 {i + 1}）")
            out.append(_Tok("STR", "".join(buf), i))
            i = j
            continue
        if ch.isdigit() or (ch == "." and i + 1 < n and src[i + 1].isdigit()):
            j = i
            while j < n and (src[j].isdigit() or src[j] == "."):
                j += 1
            if j < n and src[j] in ("e", "E"):
                k = j + 1
                if k < n and src[k] in ("+", "-"):
                    k += 1
                if k < n and src[k].isdigit():
                    j = k
                    while j < n and src[j].isdigit():
                        j += 1
            out.append(_Tok("NUM", src[i:j], i))
            i = j
            continue
        if ch.isalpha() or ch == "_" or ord(ch) > 127:
            j = i + 1
            while j < n and (src[j].isalnum() or src[j] == "_" or ord(src[j]) > 127):
                j += 1
            word = src[i:j]
            lw = word.lower()
            if lw in ("and", "or", "not"):
                out.append(_Tok("OP", lw, i))
            else:
                out.append(_Tok("IDENT", word, i))
            i = j
            continue
        if i + 1 < n and src[i : i + 2] in _TWO_CHAR_OPS:
            out.append(_Tok("OP", src[i : i + 2], i))
            i += 2
            continue
        if ch in _ONE_CHAR_OPS:
            out.append(_Tok("OP", ch, i))
            i += 1
            continue
        if ch == "(":
            out.append(_Tok("LP", "(", i))
            i += 1
            continue
        if ch == ")":
            out.append(_Tok("RP", ")", i))
            i += 1
            continue
        if ch == ",":
            out.append(_Tok("COMMA", ",", i))
            i += 1
            continue
        raise ValueError(f"无法识别的字符 {ch!r}（位置 {i + 1}）")
    out.append(_Tok("EOF", "", n))
    return out


class _Parser:
    def __init__(self, toks: list[_Tok]) -> None:
        self.toks = toks
        self.idx = 0

    def peek(self) -> _Tok:
        return self.toks[self.idx]

    def eat(self, kind: str | None = None) -> _Tok:
        t = self.toks[self.idx]
        if kind is not None and t.kind != kind:
            raise ValueError(f"语法错误：期望 {kind}，实际为 {t.text or '结尾'}")
        self.idx += 1
        return t

    def parse(self) -> dict[str, Any]:
        node = self.parse_or()
        if self.peek().kind != "EOF":
            raise ValueError(f"多余的符号：{self.peek().text!r}")
        return node

    def parse_or(self) -> dict[str, Any]:
        node = self.parse_and()
        while self.peek().kind == "OP" and self.peek().text in ("or", "||"):
            op = self.eat().text
            node = {"t": "bin", "op": op, "l": node, "r": self.parse_and()}
        return node

    def parse_and(self) -> dict[str, Any]:
        node = self.parse_cmp()
        while self.peek().kind == "OP" and self.peek().text in ("and", "&&"):
            op = self.eat().text
            node = {"t": "bin", "op": op, "l": node, "r": self.parse_cmp()}
        return node

    def parse_cmp(self) -> dict[str, Any]:
        node = self.parse_add()
        while self.peek().kind == "OP" and self.peek().text in ("==", "!=", ">=", "<=", ">", "<"):
            op = self.eat().text
            node = {"t": "bin", "op": op, "l": node, "r": self.parse_add()}
        return node

    def parse_add(self) -> dict[str, Any]:
        node = self.parse_mul()
        while self.peek().kind == "OP" and self.peek().text in ("+", "-"):
            op = self.eat().text
            node = {"t": "bin", "op": op, "l": node, "r": self.parse_mul()}
        return node

    def parse_mul(self) -> dict[str, Any]:
        node = self.parse_pow()
        while self.peek().kind == "OP" and self.peek().text in ("*", "/", "%"):
            op = self.eat().text
            node = {"t": "bin", "op": op, "l": node, "r": self.parse_pow()}
        return node

    def parse_pow(self) -> dict[str, Any]:
        node = self.parse_unary()
        if self.peek().kind == "OP" and self.peek().text in ("^", "**"):
            op = self.eat().text
            node = {"t": "bin", "op": op, "l": node, "r": self.parse_pow()}
        return node

    def parse_unary(self) -> dict[str, Any]:
        if self.peek().kind == "OP" and self.peek().text in ("-", "+", "not", "!"):
            op = self.eat().text
            return {"t": "unary", "op": op, "x": self.parse_unary()}
        return self.parse_atom()

    def parse_atom(self) -> dict[str, Any]:
        t = self.peek()
        if t.kind in ("NUM", "REF", "STR"):
            self.eat()
            return {"t": "lit", "v": t.text}
        if t.kind == "IDENT":
            self.eat()
            if self.peek().kind == "LP":
                self.eat("LP")
                args: list[dict[str, Any]] = []
                if self.peek().kind != "RP":
                    args.append(self.parse_or())
                    while self.peek().kind == "COMMA":
                        self.eat("COMMA")
                        args.append(self.parse_or())
                self.eat("RP")
                return {"t": "call", "fn": t.text, "args": args}
            return {"t": "lit", "v": t.text}
        if t.kind == "LP":
            self.eat("LP")
            inner = self.parse_or()
            self.eat("RP")
            return {"t": "paren", "x": inner}
        raise ValueError(f"语法错误：无法解析 {t.text or '结尾'!r}")


def _render_inline(node: dict[str, Any]) -> str:
    nt = node["t"]
    if nt == "lit":
        return str(node["v"])
    if nt == "paren":
        return f"({_render_inline(node['x'])})"
    if nt == "unary":
        op = node["op"]
        inner = _render_inline(node["x"])
        if op == "not":
            return f"not {inner}"
        return f"{op}{inner}"
    if nt == "bin":
        return f"{_render_inline(node['l'])} {node['op']} {_render_inline(node['r'])}"
    if nt == "call":
        args_s = ", ".join(_render_inline(a) for a in node["args"])
        return f"{node['fn']}({args_s})"
    return ""


def _should_multiline_call(node: dict[str, Any], max_width: int) -> bool:
    if node.get("t") != "call":
        return False
    args = node.get("args") or []
    if len(args) <= 1:
        inline = _render_inline(node)
        return len(inline) > max_width
    inline = _render_inline(node)
    if len(inline) > max_width:
        return True
    # Multi-argument calls with compound expressions break cleanly like the design mockup:
    # lowpass(\n    [PackVoltage] * [PackCurrent] / 1000,\n    0.2\n)
    has_compound = any(a.get("t") in ("bin", "call", "paren") for a in args)
    return has_compound and len(inline) > 30


def _render_pretty(node: dict[str, Any], indent: int = 0, max_width: int = 44) -> str:
    pad = "    " * indent
    nt = node["t"]
    if nt == "call" and _should_multiline_call(node, max_width):
        args = node["args"]
        lines = [f"{node['fn']}("]
        for idx, arg in enumerate(args):
            rendered = _render_pretty(arg, indent + 1, max_width)
            comma = "," if idx + 1 < len(args) else ""
            lines.append(f"{'    ' * (indent + 1)}{rendered}{comma}")
        lines.append(f"{pad})")
        return "\n".join(lines)
    if nt == "bin":
        left = _render_pretty(node["l"], indent, max_width)
        right = _render_pretty(node["r"], indent, max_width)
        return f"{left} {node['op']} {right}"
    if nt == "paren":
        inner = _render_pretty(node["x"], indent, max_width)
        return f"({inner})"
    if nt == "unary":
        inner = _render_pretty(node["x"], indent, max_width)
        return f"not {inner}" if node["op"] == "not" else f"{node['op']}{inner}"
    return _render_inline(node)


def format_formula(expr: str, *, max_width: int = 44) -> tuple[str, str | None]:
    """Format a formula string cleanly and idempotently.

    Returns `(formatted_text, error_message)`. On parse errors, returns `(expr, error)`
    so the caller never loses the user's in-progress text.
    """
    raw = str(expr or "")
    if not raw.strip():
        return "", None
    try:
        toks = _tokenize(raw)
        ast = _Parser(toks).parse()
        formatted = _render_pretty(ast, indent=0, max_width=max_width)
        return formatted, None
    except ValueError as exc:
        return raw, str(exc)


__all__ = ["format_formula"]
