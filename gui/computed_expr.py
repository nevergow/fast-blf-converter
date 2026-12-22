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
import sys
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
if _HAS_QT:
    try:
        from formula_dialog_v2 import ComputedSignalDialogV2 as _ComputedSignalDialogBase
    except ImportError:
        from gui.formula_dialog_v2 import ComputedSignalDialogV2 as _ComputedSignalDialogBase
else:
    _ComputedSignalDialogBase = QDialog  # type: ignore[assignment,misc]


class ComputedSignalDialog(_ComputedSignalDialogBase):
    """计算信号创建/编辑对话框（N8 改版双栏工作台，完整兼容既有调用与单测接口）。"""

    def __init__(
        self,
        *,
        available_signals: list[dict],
        existing: ComputedSignalSpec | None = None,
        preview_fn: Callable[[str], dict] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(
            available_signals=available_signals,
            existing=existing,
            preview_fn=preview_fn,
            parent=parent,
            computed_expr_mod=sys.modules[__name__],
        )
