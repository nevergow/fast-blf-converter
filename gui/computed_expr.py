#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""计算信号（虚拟通道）公式解析、白名单 AST 编译器、预设模板与公式编辑器对话框。

安全与正确性设计：
* 公式绝不经 ``eval()`` 执行，而是通过 Python ``ast.parse(..., mode='eval')`` 做严格白名单编译，
  输出纯数据 JSON AST 交给 Rust ``PlotSession`` 在原始样本上对齐与求值；
* 支持三种信号引用方式：
  1. 快捷变量 ``A`` / ``B``（配合预设或变量选择下拉直接点选）；
  2. 方括号或反引号精确引用 ``[Temp_High]`` / `` `ch1/M/Temp_High` ``；
  3. 直接写合法标识符信号名 ``Temp_High``（自动在当前 DBC 目录中解析）；
* 支持 11 种常用工程预设与实时语法校验 + 实时样本统计预览。
"""

from __future__ import annotations

import ast
import fnmatch
import json
import math
import re
import time
import uuid
from dataclasses import dataclass, field
from typing import Callable

try:
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import (
        QComboBox,
        QDialog,
        QDoubleSpinBox,
        QFormLayout,
        QFrame,
        QHBoxLayout,
        QLabel,
        QLineEdit,
        QListWidget,
        QListWidgetItem,
        QPushButton,
        QToolButton,
        QVBoxLayout,
        QWidget,
    )
    _HAS_QT = True
except ImportError:
    Qt = None  # type: ignore[assignment]
    QDialog = object  # type: ignore[assignment,misc]
    _HAS_QT = False


class ExprCompileError(ValueError):
    """公式语法或语义校验失败时抛出（可直接展示给用户）。"""


@dataclass(frozen=True)
class ComputedPreset:
    id: str
    label: str
    expr: str
    default_name: str
    default_unit: str
    needs_b: bool = False
    description: str = ""


COMPUTED_PRESETS: tuple[ComputedPreset, ...] = (
    ComputedPreset("sub", "差值 (A - B)", "A - B", "差值", "", True, "两信号之差，如高低温差/压差"),
    ComputedPreset("add", "求和 (A + B)", "A + B", "之和", "", True, "两信号相加"),
    ComputedPreset("mul", "乘积 (A * B)", "A * B", "乘积", "", True, "两信号相乘"),
    ComputedPreset("div", "比值 (A / B)", "where(abs(B) > 1e-9, A / B, 0)", "比值", "", True, "防除零比值"),
    ComputedPreset("abs", "绝对值 |A|", "abs(A)", "绝对值", "", False, "取绝对值"),
    ComputedPreset("diff", "微分 dA/dt", "diff(A)", "变化率", "/s", False, "一阶时间导数（如加速度/温升率）"),
    ComputedPreset("integral", "积分 ∫A dt", "integral(A)", "积分", "", False, "梯形数值积分（如安时/里程）"),
    ComputedPreset("power_kw", "电功率 U × I / 1000", "A * B / 1000", "功率", "kW", True, "电压(V) × 电流(A) 换算 kW"),
    ComputedPreset("energy_wh", "累计能量 (Wh)", "integral(A * B) / 3600", "累计能量", "Wh", True, "电压(V) × 电流(A) 梯形积分换算 Wh"),
    ComputedPreset("charge_wh", "充电能量 (Wh)", "integral(where(B > 0, A * B, 0)) / 3600", "充电能量", "Wh", True, "仅累计电流 B > 0 的充电能量 (Wh)"),
    ComputedPreset("discharge_wh", "放电能量 (Wh)", "integral(where(B < 0, -A * B, 0)) / 3600", "放电能量", "Wh", True, "仅累计电流 B < 0 的放电能量 (Wh)"),
    ComputedPreset("capacity_ah", "累计安时 (Ah)", "integral(A) / 3600", "累计安时", "Ah", False, "电流(A) 对时间积分换算 Ah"),
    ComputedPreset("cell_spread", "单体最大压差 (max - min)", "max(A, B) - min(A, B)", "单体压差", "V", True, "单体最高/最低压差（也支持通配符批量聚合：spread([CellV_*]) 或 max([CellV_*]) - min([CellV_*])）"),
    ComputedPreset("movavg", "滑动平均 (10 点)", "movavg(A, 10)", "滑动平均", "", False, "10 点尾部移动平均去噪"),
    ComputedPreset("lowpass", "一阶低通滤波 (τ=0.2s)", "lowpass(A, 0.2)", "低通滤波", "", False, "RC 一阶低通滤波平滑抖动"),
    ComputedPreset("scale", "线性缩放 (k·A + b)", "A * 1.0 + 0.0", "换算值", "", False, "自定义斜率与偏置换算"),
)


def new_computed_key() -> str:
    return f"calc/{int(time.time() * 1000)}_{uuid.uuid4().hex[:6]}"


@dataclass
class ComputedSignalSpec:
    """一条可持久化的计算信号定义。"""

    key: str = field(default_factory=new_computed_key)
    name: str = "计算信号"
    unit: str = ""
    expr: str = "A - B"
    vars: dict[str, str] = field(default_factory=dict)  # alias -> catalog key
    align_mode: str = "union"   # "union" | "trigger" | "fixed"
    trigger_key: str = ""
    fixed_hz: float = 100.0

    def to_dict(self) -> dict:
        data: dict = {
            "key": self.key,
            "name": self.name,
            "unit": self.unit,
            "expr": self.expr,
            "vars": {str(k): str(v) for k, v in (self.vars or {}).items() if k and v},
            "align_mode": self.align_mode if self.align_mode in ("union", "trigger", "fixed") else "union",
        }
        if self.align_mode == "trigger" and self.trigger_key:
            data["trigger_key"] = self.trigger_key
        if self.align_mode == "fixed":
            data["fixed_hz"] = float(self.fixed_hz)
        return data

    @classmethod
    def from_dict(cls, raw: dict) -> ComputedSignalSpec | None:
        if not isinstance(raw, dict):
            return None
        expr = str(raw.get("expr") or "").strip()
        name = str(raw.get("name") or "").strip()
        if not expr or not name:
            return None
        key = str(raw.get("key") or "").strip()
        if not key.startswith("calc/"):
            key = new_computed_key()
        align_mode = str(raw.get("align_mode") or "union").strip().lower()
        if align_mode not in ("union", "trigger", "fixed"):
            align_mode = "union"
        raw_vars = raw.get("vars")
        vars_map = (
            {str(k): str(v) for k, v in raw_vars.items() if isinstance(k, str) and isinstance(v, str) and k and v}
            if isinstance(raw_vars, dict)
            else {}
        )
        try:
            hz = float(raw.get("fixed_hz", 100.0) or 100.0)
        except (TypeError, ValueError):
            hz = 100.0
        return cls(
            key=key,
            name=name,
            unit=str(raw.get("unit") or "").strip(),
            expr=expr,
            vars=vars_map,
            align_mode=align_mode,
            trigger_key=str(raw.get("trigger_key") or "").strip(),
            fixed_hz=max(0.01, min(100000.0, hz)),
        )


# ----------------------------------------------------------------- 编译器 ----
_BRACKET_REF_RE = re.compile(r"\[([^\[\]]+)\]|`([^`]+)`")

_UNARY_FUNCS: dict[str, str] = {
    "abs": "abs",
    "sqrt": "sqrt",
    "exp": "exp",
    "log": "log",
    "ln": "log",
    "log10": "log10",
    "sin": "sin",
    "cos": "cos",
    "tan": "tan",
    "asin": "asin",
    "acos": "acos",
    "atan": "atan",
    "floor": "floor",
    "ceil": "ceil",
    "round": "round",
}

_BINARY_FUNCS: dict[str, str] = {
    "min": "min",
    "max": "max",
    "atan2": "atan2",
}

_TERNARY_FUNCS: dict[str, str] = {
    "where": "where",
    "clip": "clip",
}

_MATH_CONSTANTS: dict[str, float] = {
    "pi": math.pi,
    "PI": math.pi,
    "e": math.e,
    "E": math.e,
    "True": 1.0,
    "False": 0.0,
}


def _resolve_signal_ref(
    token: str,
    var_map: dict[str, str],
    catalog_keys: list[str],
    by_sig_name: dict[str, list[str]],
) -> str:
    """将别名 / 完整 key / 信号名解析为规范 signal key。"""
    tok = str(token or "").strip()
    if not tok:
        raise ExprCompileError("空的信号引用")
    if tok in var_map and var_map[tok]:
        return str(var_map[tok])
    if tok in catalog_keys:
        return tok
    if tok.startswith("ch") and tok.count("/") == 2:
        # 即使当前 DBC 缺失，也保留完整 key 供后续缺失提示
        return tok
    if tok.startswith("calc/"):
        return tok
    matches = by_sig_name.get(tok) or []
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        sample = "、".join(matches[:3])
        raise ExprCompileError(
            f"信号名 `{tok}` 在多个报文中重名（{sample}），请使用完整路径 `[{matches[0]}]`"
        )
    raise ExprCompileError(f"未找到信号或变量 `{tok}`（请绑定变量或在左侧列表中双击插入信号）")


def _extract_const_number(node: ast.AST, param_name: str) -> float:
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
        val = float(node.value)
        if math.isfinite(val):
            return val
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
        inner = _extract_const_number(node.operand, param_name)
        return -inner if isinstance(node.op, ast.USub) else inner
    raise ExprCompileError(f"参数 `{param_name}` 必须为常量数值")


def compile_expression(
    expr: str,
    *,
    var_map: dict[str, str] | None = None,
    catalog_keys: list[str] | None = None,
) -> tuple[dict, list[str]]:
    """通过严格 Python AST 白名单编译表达式为 Rust JSON AST，返回 ``(ast_dict, referenced_keys)``。"""
    src = str(expr or "").strip()
    if not src:
        raise ExprCompileError("公式不能为空")
    if len(src) > 16384:
        raise ExprCompileError("公式文本超过最大长度限制（16384 字符）")

    cat_list = list(catalog_keys or [])
    by_sig_name: dict[str, list[str]] = {}
    for ck in cat_list:
        parts = str(ck).split("/", 2)
        if len(parts) == 3 and parts[2]:
            by_sig_name.setdefault(parts[2], []).append(ck)

    vmap = {str(k): str(v) for k, v in (var_map or {}).items() if k and v}
    synthetic_map: dict[str, str] = {}
    synthetic_wildcard_map: dict[str, list[str]] = {}

    def _expand_wildcard(pattern: str) -> list[str]:
        pat = str(pattern or "").strip()
        has_slash = "/" in pat
        matched: list[str] = []
        for ck in cat_list:
            if str(ck).startswith("calc/"):
                continue
            target = ck if has_slash else str(ck).split("/", 2)[-1]
            if fnmatch.fnmatchcase(target, pat):
                matched.append(ck)
        if not matched:
            raise ExprCompileError(f"通配符 `[{pat}]` 未匹配到任何信号，请检查信号名前缀")
        return matched

    def _replace_ref(m: re.Match) -> str:
        raw_tok = (m.group(1) or m.group(2) or "").strip()
        if any(ch in raw_tok for ch in "*?"):
            matched = _expand_wildcard(raw_tok)
            syn = f"__fblf_wild_{len(synthetic_wildcard_map)}__"
            synthetic_wildcard_map[syn] = matched
            return syn
        resolved = _resolve_signal_ref(raw_tok, vmap, cat_list, by_sig_name)
        syn = f"__fblf_sig_{len(synthetic_map)}__"
        synthetic_map[syn] = resolved
        return syn

    preprocessed = _BRACKET_REF_RE.sub(_replace_ref, src)
    try:
        tree = ast.parse(preprocessed, mode="eval")
    except SyntaxError as exc:
        pos = f"（第 {exc.offset} 列附近）" if exc.offset else ""
        raise ExprCompileError(f"公式语法错误{pos}：{exc.msg}") from exc
    except RecursionError as exc:
        raise ExprCompileError("公式嵌套过深，超过最大深度限制（32）") from exc

    referenced: list[str] = []

    def _rec_var(key: str) -> dict:
        if key not in referenced:
            referenced.append(key)
        return {"op": "var", "key": key}

    def _fold_balanced(fn_name: str, nodes: list[dict]) -> dict:
        """平衡二叉树折叠多参数聚合（支持 100+ 单体电压而不爆栈）。"""
        assert nodes
        if len(nodes) == 1:
            return nodes[0]
        mid = len(nodes) // 2
        return {
            "op": "binary",
            "fn_name": fn_name,
            "left": _fold_balanced(fn_name, nodes[:mid]),
            "right": _fold_balanced(fn_name, nodes[mid:]),
        }

    def _expand_call_args(call_args: list[ast.AST]) -> list[dict]:
        out: list[dict] = []
        for arg in call_args:
            if isinstance(arg, ast.Name) and arg.id in synthetic_wildcard_map:
                for key in synthetic_wildcard_map[arg.id]:
                    out.append(_rec_var(key))
            else:
                out.append(_visit(arg))
        return out

    def _visit(node: ast.AST) -> dict:
        if isinstance(node, ast.Constant):
            if isinstance(node.value, bool):
                return {"op": "const", "value": 1.0 if node.value else 0.0}
            if isinstance(node.value, (int, float)) and math.isfinite(float(node.value)):
                return {"op": "const", "value": float(node.value)}
            raise ExprCompileError(f"不支持的常量类型：{node.value!r}")

        if isinstance(node, ast.Name):
            ident = node.id
            if ident in synthetic_wildcard_map:
                raise ExprCompileError("通配符信号组只能放在聚合函数 min / max / sum / mean / spread 内使用")
            if ident in synthetic_map:
                return _rec_var(synthetic_map[ident])
            if ident in vmap:
                return _rec_var(vmap[ident])
            if ident in _MATH_CONSTANTS:
                return {"op": "const", "value": _MATH_CONSTANTS[ident]}
            resolved = _resolve_signal_ref(ident, vmap, cat_list, by_sig_name)
            return _rec_var(resolved)

        if isinstance(node, ast.UnaryOp):
            op_map = {ast.USub: "neg", ast.UAdd: "pos", ast.Not: "not"}
            fn = op_map.get(type(node.op))
            if fn is None:
                raise ExprCompileError(f"不支持的一元运算符：{type(node.op).__name__}")
            return {"op": "unary", "fn_name": fn, "arg": _visit(node.operand)}

        if isinstance(node, ast.BinOp):
            op_map = {
                ast.Add: "add",
                ast.Sub: "sub",
                ast.Mult: "mul",
                ast.Div: "div",
                ast.Pow: "pow",
                ast.Mod: "mod",
            }
            fn = op_map.get(type(node.op))
            if fn is None:
                raise ExprCompileError(f"不支持的二元运算符：{type(node.op).__name__}")
            return {
                "op": "binary",
                "fn_name": fn,
                "left": _visit(node.left),
                "right": _visit(node.right),
            }

        if isinstance(node, ast.BoolOp):
            fn = "and" if isinstance(node.op, ast.And) else "or" if isinstance(node.op, ast.Or) else None
            if fn is None or len(node.values) < 2:
                raise ExprCompileError("不支持的逻辑运算")
            acc = _visit(node.values[0])
            for nxt in node.values[1:]:
                acc = {"op": "binary", "fn_name": fn, "left": acc, "right": _visit(nxt)}
            return acc

        if isinstance(node, ast.Compare):
            cmp_map = {
                ast.Lt: "lt",
                ast.LtE: "le",
                ast.Gt: "gt",
                ast.GtE: "ge",
                ast.Eq: "eq",
                ast.NotEq: "ne",
            }
            if len(node.ops) != len(node.comparators) or not node.ops:
                raise ExprCompileError("无效的比较表达式")
            left_ast = _visit(node.left)
            acc = None
            for op, comp in zip(node.ops, node.comparators):
                fn = cmp_map.get(type(op))
                if fn is None:
                    raise ExprCompileError(f"不支持的比较运算符：{type(op).__name__}")
                right_ast = _visit(comp)
                term = {"op": "binary", "fn_name": fn, "left": left_ast, "right": right_ast}
                acc = term if acc is None else {"op": "binary", "fn_name": "and", "left": acc, "right": term}
                left_ast = right_ast
            assert acc is not None
            return acc

        if isinstance(node, ast.IfExp):
            return {
                "op": "ternary",
                "fn_name": "where",
                "a": _visit(node.test),
                "b": _visit(node.body),
                "c": _visit(node.orelse),
            }

        if isinstance(node, ast.Call):
            if not isinstance(node.func, ast.Name):
                raise ExprCompileError("只允许调用内置数学/滤波函数，不支持属性调用")
            if node.keywords:
                raise ExprCompileError("内置函数不支持关键字参数")
            fname = node.func.id.lower()
            args = node.args
            if fname in _UNARY_FUNCS:
                if len(args) != 1:
                    raise ExprCompileError(f"函数 `{fname}` 需要 1 个参数（当前 {len(args)} 个）")
                return {"op": "unary", "fn_name": _UNARY_FUNCS[fname], "arg": _visit(args[0])}
            if fname in ("min", "max", "sum", "mean", "avg", "spread"):
                expanded = _expand_call_args(args)
                if not expanded:
                    raise ExprCompileError(f"聚合函数 `{fname}` 至少需要 1 个参数")
                if fname in ("min", "max"):
                    return _fold_balanced(fname, expanded)
                if fname == "sum":
                    return _fold_balanced("add", expanded)
                if fname in ("mean", "avg"):
                    total_ast = _fold_balanced("add", expanded)
                    if len(expanded) == 1:
                        return total_ast
                    return {
                        "op": "binary",
                        "fn_name": "div",
                        "left": total_ast,
                        "right": {"op": "const", "value": float(len(expanded))},
                    }
                if fname == "spread":
                    if len(expanded) == 1:
                        return {"op": "const", "value": 0.0}
                    return {
                        "op": "binary",
                        "fn_name": "sub",
                        "left": _fold_balanced("max", expanded),
                        "right": _fold_balanced("min", expanded),
                    }
            if fname in _BINARY_FUNCS:
                if len(args) != 2:
                    raise ExprCompileError(f"函数 `{fname}` 需要 2 个参数（当前 {len(args)} 个）")
                return {
                    "op": "binary",
                    "fn_name": _BINARY_FUNCS[fname],
                    "left": _visit(args[0]),
                    "right": _visit(args[1]),
                }
            if fname in _TERNARY_FUNCS:
                if len(args) != 3:
                    raise ExprCompileError(f"函数 `{fname}` 需要 3 个参数（当前 {len(args)} 个）")
                return {
                    "op": "ternary",
                    "fn_name": _TERNARY_FUNCS[fname],
                    "a": _visit(args[0]),
                    "b": _visit(args[1]),
                    "c": _visit(args[2]),
                }
            if fname == "diff":
                if len(args) != 1:
                    raise ExprCompileError("`diff(x)` 需要 1 个参数")
                return {"op": "diff", "arg": _visit(args[0])}
            if fname == "integral":
                if len(args) != 1:
                    raise ExprCompileError("`integral(x)` 需要 1 个参数")
                return {"op": "integral", "arg": _visit(args[0])}
            if fname == "lowpass":
                if len(args) != 2:
                    raise ExprCompileError("`lowpass(x, tau)` 需要 2 个参数（信号与时间常数秒）")
                tau = _extract_const_number(args[1], "tau")
                if tau < 0.0:
                    raise ExprCompileError("`lowpass(x, tau)` 的 tau 必须 ≥ 0")
                return {"op": "lowpass", "arg": _visit(args[0]), "tau": tau}
            if fname == "movavg":
                if len(args) != 2:
                    raise ExprCompileError("`movavg(x, n)` 需要 2 个参数（信号与窗口点数）")
                n_val = _extract_const_number(args[1], "n")
                if n_val < 1 or not float(n_val).is_integer():
                    raise ExprCompileError("`movavg(x, n)` 的窗口点数 n 必须为正整数")
                return {"op": "movavg", "arg": _visit(args[0]), "window": int(n_val)}
            if fname == "delay":
                if len(args) != 2:
                    raise ExprCompileError("`delay(x, s)` 需要 2 个参数（信号与延迟秒数）")
                sec = _extract_const_number(args[1], "s")
                return {"op": "delay", "arg": _visit(args[0]), "seconds": sec}
            raise ExprCompileError(
                f"不支持的函数 `{node.func.id}`（支持：abs/sqrt/exp/log/sin/cos/min/max/clip/where/diff/integral/lowpass/movavg/delay）"
            )

        raise ExprCompileError(f"公式包含不允许的语法结构：{type(node).__name__}")

    try:
        ast_dict = _visit(tree.body)
    except RecursionError as exc:
        raise ExprCompileError("公式嵌套过深，超过最大深度限制（32）") from exc
    if not referenced:
        raise ExprCompileError("公式至少需要引用一个实际信号")

    # 校验最终 AST 深度（<=32）与节点总数（<=1024），与 Rust 内核上限一致
    stack: list[tuple[dict, int]] = [(ast_dict, 1)]
    node_count = 0
    while stack:
        cur, depth = stack.pop()
        if depth > 32:
            raise ExprCompileError("表达式 AST 深度超过最大限制（32）")
        node_count += 1
        if node_count > 1024:
            raise ExprCompileError("表达式 AST 节点总数超过最大限制（1024）")
        for child_key in ("arg", "left", "right", "a", "b", "c"):
            child = cur.get(child_key)
            if isinstance(child, dict):
                stack.append((child, depth + 1))

    return ast_dict, referenced


def build_rust_spec_json(
    spec: ComputedSignalSpec,
    *,
    catalog_keys: list[str] | None = None,
) -> tuple[str, list[str], list[str]]:
    """将 :class:`ComputedSignalSpec` 编译成 Rust ``add_computed_signal`` 所需的 JSON 字符串。

    返回 ``(spec_json, referenced_keys, missing_keys)``。
    """
    cat_list = list(catalog_keys or [])
    cat_set = set(cat_list)
    ast_dict, ref_keys = compile_expression(
        spec.expr, var_map=spec.vars, catalog_keys=cat_list
    )
    if spec.align_mode == "trigger":
        trig = spec.trigger_key or (ref_keys[0] if ref_keys else "")
        if trig and trig not in ref_keys:
            ref_keys.append(trig)
        align_obj: dict = {"mode": "trigger", "key": trig}
    elif spec.align_mode == "fixed":
        align_obj = {"mode": "fixed", "hz": float(spec.fixed_hz)}
    else:
        align_obj = {"mode": "union"}

    missing = [k for k in ref_keys if cat_set and k not in cat_set]
    payload = {
        "key": spec.key,
        "name": spec.name,
        "unit": spec.unit or None,
        "expr_text": spec.expr,
        "align": align_obj,
        "ast": ast_dict,
    }
    return json.dumps(payload, ensure_ascii=False), ref_keys, missing


# --------------------------------------------------------------- 公式编辑器 --
class ComputedSignalDialog(QDialog):
    """计算信号创建/编辑对话框（预设模板 / 可点击运算符与函数栏 / 信号速插 / 语法示例 / 实时校验与试算）。"""

    _OP_BUTTONS: tuple[tuple[str, str, int, str], ...] = (
        ("A", "A", 0, "插入快捷变量 A"),
        ("B", "B", 0, "插入快捷变量 B"),
        ("+", " + ", 0, "加法"),
        ("-", " - ", 0, "减法"),
        ("×", " * ", 0, "乘法"),
        ("÷", " / ", 0, "除法"),
        ("( )", "()", -1, "插入括号并将光标移至括号内"),
        ("^", " ** ", 0, "幂运算（例如 A ** 2）"),
        (">", " > ", 0, "大于（配合 where 条件使用）"),
        ("<", " < ", 0, "小于（配合 where 条件使用）"),
        ("==", " == ", 0, "等于（配合 where 条件使用）"),
    )

    _FN_BUTTONS: tuple[tuple[str, str, int, str], ...] = (
        ("abs()", "abs()", -1, "绝对值：abs(x)"),
        ("min()", "min(, )", -3, "最小值：min(a, b)"),
        ("max()", "max(, )", -3, "最大值：max(a, b)"),
        ("clip()", "clip(, 0, 100)", -9, "限幅：clip(x, 下限, 上限)"),
        ("where()", "where( > 0, , 0)", -10, "条件分段：where(条件, 真值, 假值)，如 where(A > 50, A, 0)"),
        ("diff()", "diff()", -1, "一阶时间微分 d/dt：diff(x)"),
        ("integral()", "integral()", -1, "梯形数值积分 ∫dt：integral(x)"),
        ("lowpass()", "lowpass(, 0.2)", -6, "一阶低通滤波：lowpass(x, 时间常数秒)"),
        ("movavg()", "movavg(, 10)", -5, "滑动平均：movavg(x, 窗口点数)"),
        ("delay()", "delay(, 0.1)", -6, "信号延迟：delay(x, 延迟秒数)"),
        ("sqrt()", "sqrt()", -1, "平方根：sqrt(x)"),
    )

    def __init__(
        self,
        *,
        available_signals: list[dict],
        existing: ComputedSignalSpec | None = None,
        preview_fn: Callable[[str], dict] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("编辑计算信号" if existing is not None else "新建计算信号 (ƒ)")
        self.setMinimumSize(640, 620)
        self.resize(680, 650)
        self._signals = list(available_signals or [])
        self._catalog_keys = [str(s["key"]) for s in self._signals if s.get("key")]
        self._sig_name_counts: dict[str, int] = {}
        for s in self._signals:
            nm = str(s.get("signal") or "").strip()
            if nm:
                self._sig_name_counts[nm] = self._sig_name_counts.get(nm, 0) + 1
        self._key_to_name: dict[str, str] = {
            str(s.get("key") or ""): str(s.get("signal") or s.get("key") or "")
            for s in self._signals
            if s.get("key")
        }
        self._preview_fn = preview_fn
        self._editing_key = existing.key if existing is not None else new_computed_key()
        self._compiled_ok = False

        outer = QVBoxLayout(self)
        outer.setContentsMargins(16, 14, 16, 14)
        outer.setSpacing(9)

        # ---- 0. 一句话快速上手引导 ----
        guide_row = QHBoxLayout()
        guide_row.setSpacing(8)
        guide_lbl = QLabel(
            "写法说明：1~2 个信号直接绑定下方 A / B 后写公式（如 A - B）；"
            "多信号可在底部点「+ 插入」拼入 [信号名]，也可点击运算符/函数按钮快速组合。",
            self,
        )
        guide_lbl.setWordWrap(True)
        guide_lbl.setObjectName("hintLabel")
        guide_row.addWidget(guide_lbl, 1)

        self.btn_toggle_examples = QToolButton(self)
        self.btn_toggle_examples.setObjectName("axisRefActionBtn")
        self.btn_toggle_examples.setText("公式示例 ▾")
        self.btn_toggle_examples.setCheckable(True)
        self.btn_toggle_examples.setFixedHeight(24)
        self.btn_toggle_examples.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_toggle_examples.toggled.connect(self._on_toggle_examples)
        guide_row.addWidget(self.btn_toggle_examples, 0, Qt.AlignmentFlag.AlignTop)
        outer.addLayout(guide_row)

        # 可折叠的公式示例卡片
        self._examples_box = QFrame(self)
        self._examples_box.setObjectName("quickPickerCard")
        ex_lay = QVBoxLayout(self._examples_box)
        ex_lay.setContentsMargins(10, 8, 10, 8)
        ex_lay.setSpacing(4)
        ex_text = QLabel(
            "• 两信号差值 / 电功率：<code>A - B</code> 或 <code>A * B / 1000</code><br>"
            "• 多信号均值（在下方点选信号插入）：<code>([Temp1] + [Temp2] + [Temp3]) / 3</code><br>"
            "• 条件过滤：<code>where(A &gt; 50, A - B, 0)</code>（满足 A&gt;50 时输出 A-B，否则 0）<br>"
            "• 滤波后再求变化率：<code>diff(lowpass(A, 0.3))</code> · 限幅：<code>clip(A, -100, 100)</code>",
            self._examples_box,
        )
        ex_text.setWordWrap(True)
        ex_text.setTextFormat(Qt.TextFormat.RichText)
        ex_lay.addWidget(ex_text)
        self._examples_box.setVisible(False)
        outer.addWidget(self._examples_box)

        # ---- 1. 名称 / 单位 / 预设模板 ----
        form = QFormLayout()
        form.setSpacing(8)
        nu_row = QHBoxLayout()
        nu_row.setSpacing(8)
        self.edit_name = QLineEdit(self)
        self.edit_name.setPlaceholderText("例如：温差 / 电池功率")
        self.edit_name.setText(existing.name if existing is not None else "计算信号 1")
        self.edit_name.textChanged.connect(self._validate_live)
        nu_row.addWidget(self.edit_name, 2)
        nu_row.addWidget(QLabel("单位：", self), 0)
        self.edit_unit = QLineEdit(self)
        self.edit_unit.setPlaceholderText("可选，如 °C / kW")
        self.edit_unit.setText(existing.unit if existing is not None else "")
        nu_row.addWidget(self.edit_unit, 1)
        form.addRow("信号名称：", nu_row)

        self.combo_preset = QComboBox(self)
        self.combo_preset.addItem("手动自定义公式（自由输入或点击下方按钮拼装）", "")
        for p in COMPUTED_PRESETS:
            self.combo_preset.addItem(f"套用模板：{p.label} — {p.description}", p.id)
        self.combo_preset.currentIndexChanged.connect(self._on_preset_selected)
        form.addRow("快速模板：", self.combo_preset)

        # ---- 2. 快捷变量 A / B 绑定 ----
        ab_row = QHBoxLayout()
        ab_row.setSpacing(6)
        ab_row.addWidget(QLabel("A =", self), 0)
        self.combo_var_a = QComboBox(self)
        self.combo_var_a.setMinimumWidth(0)
        ab_row.addWidget(self.combo_var_a, 1)
        ab_row.addWidget(QLabel("B =", self), 0)
        self.combo_var_b = QComboBox(self)
        self.combo_var_b.setMinimumWidth(0)
        ab_row.addWidget(self.combo_var_b, 1)
        self._populate_signal_combos(existing)
        self.combo_var_a.currentIndexChanged.connect(self._validate_live)
        self.combo_var_b.currentIndexChanged.connect(self._validate_live)
        form.addRow("快捷变量：", ab_row)

        # ---- 3. 公式输入框 + 清空 ----
        expr_row = QHBoxLayout()
        expr_row.setSpacing(6)
        self.edit_expr = QLineEdit(self)
        self.edit_expr.setStyleSheet("font-family: monospace; font-size: 13px;")
        self.edit_expr.setPlaceholderText("输入自定义公式，如：A - B  或  ([Temp1] + [Temp2]) / 2  或  where(A > 0, A, 0)")
        self.edit_expr.setText(existing.expr if existing is not None else "A - B")
        self.edit_expr.textChanged.connect(self._validate_live)
        expr_row.addWidget(self.edit_expr, 1)
        self.btn_clear_expr = QToolButton(self)
        self.btn_clear_expr.setObjectName("axisRefActionBtn")
        self.btn_clear_expr.setText("清空")
        self.btn_clear_expr.setFixedHeight(26)
        self.btn_clear_expr.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_clear_expr.setToolTip("清空当前公式，从头自定义")
        self.btn_clear_expr.clicked.connect(self._on_clear_expr)
        expr_row.addWidget(self.btn_clear_expr, 0)
        form.addRow("计算公式：", expr_row)

        # ---- 4. 可点击运算符 & 常用函数快捷插入条 ----
        op_wrap = QWidget(self)
        op_v = QVBoxLayout(op_wrap)
        op_v.setContentsMargins(0, 0, 0, 0)
        op_v.setSpacing(4)

        op_row = QHBoxLayout()
        op_row.setContentsMargins(0, 0, 0, 0)
        op_row.setSpacing(4)
        for lbl, snippet, offset, tip in self._OP_BUTTONS:
            b = QToolButton(op_wrap)
            b.setObjectName("axisRefActionBtn")
            b.setText(lbl)
            b.setFixedHeight(23)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setToolTip(tip)
            b.clicked.connect(lambda _c=False, s=snippet, o=offset: self._insert_snippet(s, o))
            op_row.addWidget(b, 0)
        op_row.addStretch(1)
        op_v.addLayout(op_row)

        fn_row1 = QHBoxLayout()
        fn_row1.setContentsMargins(0, 0, 0, 0)
        fn_row1.setSpacing(4)
        fn_row2 = QHBoxLayout()
        fn_row2.setContentsMargins(0, 0, 0, 0)
        fn_row2.setSpacing(4)
        for idx, (lbl, snippet, offset, tip) in enumerate(self._FN_BUTTONS):
            b = QToolButton(op_wrap)
            b.setObjectName("axisRefActionBtn")
            b.setText(lbl)
            b.setFixedHeight(23)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setToolTip(tip)
            b.clicked.connect(lambda _c=False, s=snippet, o=offset: self._insert_snippet(s, o))
            (fn_row1 if idx < 6 else fn_row2).addWidget(b, 0)
        fn_row1.addStretch(1)
        fn_row2.addStretch(1)
        op_v.addLayout(fn_row1)
        op_v.addLayout(fn_row2)
        form.addRow("点击插入：", op_wrap)

        # ---- 5. 时间对齐策略 ----
        align_row = QHBoxLayout()
        align_row.setSpacing(6)
        self.combo_align = QComboBox(self)
        self.combo_align.addItem("事件并集（默认，同 CANalyzer / CAPL）", "union")
        self.combo_align.addItem("按指定触发信号时刻", "trigger")
        self.combo_align.addItem("固定周期重采样 (Hz)", "fixed")
        self.combo_align.currentIndexChanged.connect(self._on_align_changed)
        align_row.addWidget(self.combo_align, 2)

        self.combo_trigger = QComboBox(self)
        self.combo_trigger.setVisible(False)
        for s in self._signals:
            self.combo_trigger.addItem(self._sig_label(s), s["key"])
        align_row.addWidget(self.combo_trigger, 1)

        self.spin_hz = QDoubleSpinBox(self)
        self.spin_hz.setRange(0.1, 10000.0)
        self.spin_hz.setDecimals(1)
        self.spin_hz.setValue(existing.fixed_hz if existing is not None else 100.0)
        self.spin_hz.setSuffix(" Hz")
        self.spin_hz.setVisible(False)
        align_row.addWidget(self.spin_hz, 0)
        form.addRow("时间对齐：", align_row)
        outer.addLayout(form)

        if existing is not None:
            for i in range(self.combo_align.count()):
                if self.combo_align.itemData(i) == existing.align_mode:
                    self.combo_align.setCurrentIndex(i)
                    break
            if existing.trigger_key:
                for i in range(self.combo_trigger.count()):
                    if self.combo_trigger.itemData(i) == existing.trigger_key:
                        self.combo_trigger.setCurrentIndex(i)
                        break

        # ---- 6. 任意多信号检索与一键插入 ----
        ins_hdr = QHBoxLayout()
        ins_hdr.setSpacing(6)
        ins_hdr.addWidget(QLabel("插入任意信号：", self), 0)
        self.edit_sig_filter = QLineEdit(self)
        self.edit_sig_filter.setPlaceholderText("搜索信号名 / 报文名（多于 2 个信号时在此选中后插入）…")
        self.edit_sig_filter.setClearButtonEnabled(True)
        self.edit_sig_filter.textChanged.connect(self._filter_signal_list)
        ins_hdr.addWidget(self.edit_sig_filter, 1)

        self.btn_insert_sig = QToolButton(self)
        self.btn_insert_sig.setObjectName("inlineActionBtn")
        self.btn_insert_sig.setText("+ 插入到公式")
        self.btn_insert_sig.setFixedHeight(26)
        self.btn_insert_sig.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_insert_sig.setToolTip("把下方选中的信号插入当前公式光标位置（或直接双击信号行）")
        self.btn_insert_sig.clicked.connect(self._on_insert_selected_signal)
        ins_hdr.addWidget(self.btn_insert_sig, 0)
        outer.addLayout(ins_hdr)

        self.list_signals = QListWidget(self)
        self.list_signals.setMaximumHeight(120)
        self.list_signals.itemDoubleClicked.connect(self._on_insert_signal_item)
        outer.addWidget(self.list_signals)
        self._filter_signal_list("")

        # ---- 7. 实时语法校验与统计预览 ----
        status_row = QHBoxLayout()
        status_row.setSpacing(8)
        self.lbl_status = QLabel("", self)
        self.lbl_status.setWordWrap(True)
        status_row.addWidget(self.lbl_status, 1)

        self.btn_preview = QToolButton(self)
        self.btn_preview.setObjectName("styleCustomColorBtn")
        self.btn_preview.setText("试算预览")
        self.btn_preview.setFixedHeight(26)
        self.btn_preview.setVisible(self._preview_fn is not None)
        self.btn_preview.clicked.connect(self._on_preview_clicked)
        status_row.addWidget(self.btn_preview, 0)
        outer.addLayout(status_row)

        btn_row = QHBoxLayout()
        btn_row.addStretch(1)
        btn_cancel = QPushButton("取消", self)
        btn_cancel.clicked.connect(self.reject)
        self.btn_ok = QPushButton("确定", self)
        self.btn_ok.setObjectName("primaryButton")
        self.btn_ok.setDefault(True)
        self.btn_ok.clicked.connect(self.accept)
        btn_row.addWidget(btn_cancel)
        btn_row.addWidget(self.btn_ok)
        outer.addLayout(btn_row)

        self._on_align_changed()

    def _on_toggle_examples(self, checked: bool) -> None:
        self._examples_box.setVisible(bool(checked))
        self.btn_toggle_examples.setText("收起示例 ▴" if checked else "公式示例 ▾")

    def _on_clear_expr(self) -> None:
        self.edit_expr.clear()
        self.edit_expr.setFocus()

    def _insert_snippet(self, text: str, cursor_offset: int = 0) -> None:
        """在公式输入框光标处插入运算符或函数模板，并智能把光标停在括号内。"""
        self.edit_expr.insert(text)
        if cursor_offset < 0:
            pos = max(0, self.edit_expr.cursorPosition() + cursor_offset)
            self.edit_expr.setCursorPosition(pos)
        self.edit_expr.setFocus()

    def _token_for_signal_key(self, key: str) -> str:
        """若信号名在当前 DBC 中唯一，插入更易读的 `[信号名]`；重名时自动用完整 `[chX/报文/信号]`。"""
        nm = self._key_to_name.get(key, "")
        if nm and self._sig_name_counts.get(nm, 0) == 1 and "]" not in nm and "[" not in nm:
            return f"[{nm}]"
        return f"[{key}]"

    @staticmethod
    def _sig_label(s: dict) -> str:
        name = str(s.get("signal") or s.get("key") or "")
        unit = str(s.get("unit") or "").strip()
        msg = str(s.get("message") or "").strip()
        u_part = f" [{unit}]" if unit else ""
        m_part = f" · {msg}" if msg else ""
        return f"{name}{u_part}{m_part}"

    def _populate_signal_combos(self, existing: ComputedSignalSpec | None) -> None:
        self.combo_var_a.clear()
        self.combo_var_b.clear()
        self.combo_var_a.addItem("（未绑定 A）", "")
        self.combo_var_b.addItem("（未绑定 B）", "")
        for s in self._signals:
            lbl = self._sig_label(s)
            key = str(s["key"])
            self.combo_var_a.addItem(lbl, key)
            self.combo_var_b.addItem(lbl, key)
        if existing is not None:
            va = existing.vars.get("A", "")
            vb = existing.vars.get("B", "")
            for i in range(self.combo_var_a.count()):
                if self.combo_var_a.itemData(i) == va:
                    self.combo_var_a.setCurrentIndex(i)
                    break
            for i in range(self.combo_var_b.count()):
                if self.combo_var_b.itemData(i) == vb:
                    self.combo_var_b.setCurrentIndex(i)
                    break
        else:
            if len(self._signals) >= 1:
                self.combo_var_a.setCurrentIndex(1)
            if len(self._signals) >= 2:
                self.combo_var_b.setCurrentIndex(2)

    def _filter_signal_list(self, text: str) -> None:
        needle = str(text or "").strip().lower()
        self.list_signals.clear()
        for s in self._signals:
            lbl = self._sig_label(s)
            key = str(s.get("key") or "")
            if needle and needle not in lbl.lower() and needle not in key.lower():
                continue
            tok = self._token_for_signal_key(key)
            item = QListWidgetItem(lbl)
            item.setData(Qt.ItemDataRole.UserRole, key)
            item.setToolTip(f"双击或点击「+ 插入到公式」插入 `{tok}`")
            self.list_signals.addItem(item)
        if self.list_signals.count() > 0:
            self.list_signals.setCurrentRow(0)

    def _on_insert_selected_signal(self) -> None:
        item = self.list_signals.currentItem()
        if item is not None:
            self._on_insert_signal_item(item)

    def _on_insert_signal_item(self, item: QListWidgetItem) -> None:
        key = str(item.data(Qt.ItemDataRole.UserRole) or "")
        if not key:
            return
        self.edit_expr.insert(self._token_for_signal_key(key))
        self.edit_expr.setFocus()

    def _on_preset_selected(self, index: int) -> None:
        pid = str(self.combo_preset.itemData(index) or "")
        preset = next((p for p in COMPUTED_PRESETS if p.id == pid), None)
        if preset is None:
            return
        self.edit_expr.setText(preset.expr)
        if not self.edit_name.text().strip() or self.edit_name.text().startswith("计算信号"):
            self.edit_name.setText(preset.default_name)
        if preset.default_unit and not self.edit_unit.text().strip():
            self.edit_unit.setText(preset.default_unit)
        self._validate_live()

    def _on_align_changed(self) -> None:
        mode = str(self.combo_align.currentData() or "union")
        self.combo_trigger.setVisible(mode == "trigger")
        self.spin_hz.setVisible(mode == "fixed")
        self._validate_live()

    def current_spec(self) -> ComputedSignalSpec:
        vars_map: dict[str, str] = {}
        va = str(self.combo_var_a.currentData() or "").strip()
        vb = str(self.combo_var_b.currentData() or "").strip()
        if va:
            vars_map["A"] = va
        if vb:
            vars_map["B"] = vb
        mode = str(self.combo_align.currentData() or "union")
        return ComputedSignalSpec(
            key=self._editing_key,
            name=self.edit_name.text().strip() or "计算信号",
            unit=self.edit_unit.text().strip(),
            expr=self.edit_expr.text().strip(),
            vars=vars_map,
            align_mode=mode,
            trigger_key=str(self.combo_trigger.currentData() or "") if mode == "trigger" else "",
            fixed_hz=float(self.spin_hz.value()),
        )

    def _validate_live(self) -> None:
        if not hasattr(self, "lbl_status") or not hasattr(self, "btn_ok"):
            return
        spec = self.current_spec()
        if not self.edit_name.text().strip():
            self._compiled_ok = False
            self.lbl_status.setStyleSheet("color: #D14348;")
            self.lbl_status.setText("✗ 请输入计算信号名称")
            self.btn_ok.setEnabled(False)
            self.btn_preview.setEnabled(False)
            return
        try:
            _spec_json, refs, missing = build_rust_spec_json(spec, catalog_keys=self._catalog_keys)
        except ExprCompileError as exc:
            self._compiled_ok = False
            self.lbl_status.setStyleSheet("color: #D14348;")
            self.lbl_status.setText(f"✗ {exc}")
            self.btn_ok.setEnabled(False)
            self.btn_preview.setEnabled(False)
            return
        self._compiled_ok = True
        self.btn_ok.setEnabled(True)
        self.btn_preview.setEnabled(self._preview_fn is not None and not missing)
        if missing:
            self.lbl_status.setStyleSheet("color: #C97A16;")
            self.lbl_status.setText(f"⚠ 语法有效，但以下输入信号不在当前列表：{', '.join(missing)}")
        else:
            ref_names = [self._key_to_name.get(k, k) for k in refs]
            ref_summary = "、".join(ref_names[:4]) + ("…" if len(ref_names) > 4 else "")
            self.lbl_status.setStyleSheet("color: #2F855A;")
            self.lbl_status.setText(
                f"✓ 公式有效（引用 {len(refs)} 个信号：{ref_summary}）"
                if ref_names else "✓ 常量公式有效"
            )

    def _on_preview_clicked(self) -> None:
        if self._preview_fn is None or not self._compiled_ok:
            return
        try:
            spec_json, _refs, _missing = build_rust_spec_json(
                self.current_spec(), catalog_keys=self._catalog_keys
            )
            res = self._preview_fn(spec_json)
        except Exception as exc:  # noqa: BLE001
            self.lbl_status.setStyleSheet("color: #D14348;")
            self.lbl_status.setText(f"✗ 试算失败：{exc}")
            return
        cnt = int(res.get("count") or 0)
        if cnt <= 0:
            self.lbl_status.setStyleSheet("color: #C97A16;")
            self.lbl_status.setText("⚠ 试算结果为空（0 点，可能输入信号时间段无重叠）")
        else:
            vmin = float(res.get("vmin", 0.0))
            vmax = float(res.get("vmax", 0.0))
            mean = float(res.get("mean", 0.0))
            self.lbl_status.setStyleSheet("color: #2F855A;")
            self.lbl_status.setText(
                f"✓ 试算成功：{cnt:,} 点 · min={vmin:.4g} · max={vmax:.4g} · mean={mean:.4g}"
            )
