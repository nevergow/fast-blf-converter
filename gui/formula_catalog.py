"""Structured function catalog for the redesigned Formula Editor (Roadmap N8).

Groups functions into three collapsible categories matching the visual mockups
(`01-functions-light.png` / `02-functions-dark.png`):
- 时序计算 (Time-Series)
- 数学与条件 (Math & Condition)
- 多信号聚合 (Multi-Signal Aggregation)
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class FormulaFuncMeta:
    name: str
    category: str
    signature: str
    summary: str
    example: str
    insert_template: str
    cursor_offset: int
    keywords: tuple[str, ...] = ()


CATEGORY_TIME_SERIES = "时序计算"
CATEGORY_MATH_COND = "数学与条件"
CATEGORY_MULTI_AGG = "多信号聚合"

CATEGORY_ORDER: tuple[str, ...] = (
    CATEGORY_TIME_SERIES,
    CATEGORY_MATH_COND,
    CATEGORY_MULTI_AGG,
)

# Note: Keep the first 5 entries of 时序计算 aligned with the design mockups
# (lowpass, movavg, diff, integral, delay), and list full supported math & multi-signal functions.
FORMULA_FUNCTIONS: tuple[FormulaFuncMeta, ...] = (
    # ---- 时序计算 ----
    FormulaFuncMeta(
        name="lowpass",
        category=CATEGORY_TIME_SERIES,
        signature="(x, tau)",
        summary="一阶低通 · τ 为时间常数(s)",
        example="lowpass(x, 0.2)",
        insert_template="lowpass(, 0.2)",
        cursor_offset=-6,
        keywords=("滤波", "低通", "平滑", "filter", "tau"),
    ),
    FormulaFuncMeta(
        name="movavg",
        category=CATEGORY_TIME_SERIES,
        signature="(x, n)",
        summary="滑动平均 · n 为窗口点数",
        example="movavg(x, 10)",
        insert_template="movavg(, 10)",
        cursor_offset=-5,
        keywords=("滑动平均", "均值", "滤波", "rolling", "smooth"),
    ),
    FormulaFuncMeta(
        name="diff",
        category=CATEGORY_TIME_SERIES,
        signature="(x)",
        summary="求一阶时间导数 dx/dt",
        example="diff(x)",
        insert_template="diff()",
        cursor_offset=-1,
        keywords=("导数", "变化率", "斜率", "derivative", "slope"),
    ),
    FormulaFuncMeta(
        name="integral",
        category=CATEGORY_TIME_SERIES,
        signature="(x)",
        summary="累计时间积分（梯形法）",
        example="integral(x)",
        insert_template="integral()",
        cursor_offset=-1,
        keywords=("积分", "累计", "能量", "安时", "trapz"),
    ),
    FormulaFuncMeta(
        name="delay",
        category=CATEGORY_TIME_SERIES,
        signature="(x, s)",
        summary="信号延迟 · s 为秒数",
        example="delay(x, 0.1)",
        insert_template="delay(, 0.1)",
        cursor_offset=-6,
        keywords=("延迟", "滞后", "偏移", "shift", "lag"),
    ),
    # ---- 数学与条件 (18 项) ----
    FormulaFuncMeta(
        name="where",
        category=CATEGORY_MATH_COND,
        signature="(cond, a, b)",
        summary="条件分支 · 满足取 a 否则 b",
        example="where(x > 0, x, 0)",
        insert_template="where(, , 0)",
        cursor_offset=-6,
        keywords=("条件", "如果", "分支", "if", "select"),
    ),
    FormulaFuncMeta(
        name="abs",
        category=CATEGORY_MATH_COND,
        signature="(x)",
        summary="绝对值",
        example="abs(x)",
        insert_template="abs()",
        cursor_offset=-1,
        keywords=("绝对值", "幅值"),
    ),
    FormulaFuncMeta(
        name="clip",
        category=CATEGORY_MATH_COND,
        signature="(x, lo, hi)",
        summary="将数值限幅在 [lo, hi]",
        example="clip(x, -100, 100)",
        insert_template="clip(, -100, 100)",
        cursor_offset=-12,
        keywords=("限幅", "截断", "clamp", "limit"),
    ),
    FormulaFuncMeta(
        name="sqrt",
        category=CATEGORY_MATH_COND,
        signature="(x)",
        summary="平方根（负数返回空值）",
        example="sqrt(x)",
        insert_template="sqrt()",
        cursor_offset=-1,
        keywords=("开方", "平方根"),
    ),
    FormulaFuncMeta(
        name="pow",
        category=CATEGORY_MATH_COND,
        signature="(x, p)",
        summary="幂运算 x^p",
        example="pow(x, 2)",
        insert_template="pow(, 2)",
        cursor_offset=-4,
        keywords=("幂", "平方", "次方"),
    ),
    FormulaFuncMeta(
        name="exp",
        category=CATEGORY_MATH_COND,
        signature="(x)",
        summary="自然指数 e^x",
        example="exp(x)",
        insert_template="exp()",
        cursor_offset=-1,
        keywords=("指数",),
    ),
    FormulaFuncMeta(
        name="ln",
        category=CATEGORY_MATH_COND,
        signature="(x)",
        summary="自然对数 ln(x)",
        example="ln(x)",
        insert_template="ln()",
        cursor_offset=-1,
        keywords=("对数", "log"),
    ),
    FormulaFuncMeta(
        name="log10",
        category=CATEGORY_MATH_COND,
        signature="(x)",
        summary="常用对数 log10(x)",
        example="log10(x)",
        insert_template="log10()",
        cursor_offset=-1,
        keywords=("对数", "分贝"),
    ),
    FormulaFuncMeta(
        name="sin",
        category=CATEGORY_MATH_COND,
        signature="(x)",
        summary="正弦（弧度）",
        example="sin(x)",
        insert_template="sin()",
        cursor_offset=-1,
        keywords=("三角", "正弦"),
    ),
    FormulaFuncMeta(
        name="cos",
        category=CATEGORY_MATH_COND,
        signature="(x)",
        summary="余弦（弧度）",
        example="cos(x)",
        insert_template="cos()",
        cursor_offset=-1,
        keywords=("三角", "余弦"),
    ),
    FormulaFuncMeta(
        name="tan",
        category=CATEGORY_MATH_COND,
        signature="(x)",
        summary="正切（弧度）",
        example="tan(x)",
        insert_template="tan()",
        cursor_offset=-1,
        keywords=("三角", "正切"),
    ),
    FormulaFuncMeta(
        name="asin",
        category=CATEGORY_MATH_COND,
        signature="(x)",
        summary="反正弦（返回弧度）",
        example="asin(x)",
        insert_template="asin()",
        cursor_offset=-1,
        keywords=("三角", "反正弦"),
    ),
    FormulaFuncMeta(
        name="acos",
        category=CATEGORY_MATH_COND,
        signature="(x)",
        summary="反余弦（返回弧度）",
        example="acos(x)",
        insert_template="acos()",
        cursor_offset=-1,
        keywords=("三角", "反余弦"),
    ),
    FormulaFuncMeta(
        name="atan",
        category=CATEGORY_MATH_COND,
        signature="(x)",
        summary="反正切（返回弧度）",
        example="atan(x)",
        insert_template="atan()",
        cursor_offset=-1,
        keywords=("三角", "反正切"),
    ),
    FormulaFuncMeta(
        name="floor",
        category=CATEGORY_MATH_COND,
        signature="(x)",
        summary="向下取整",
        example="floor(x)",
        insert_template="floor()",
        cursor_offset=-1,
        keywords=("取整", "向下"),
    ),
    FormulaFuncMeta(
        name="ceil",
        category=CATEGORY_MATH_COND,
        signature="(x)",
        summary="向上取整",
        example="ceil(x)",
        insert_template="ceil()",
        cursor_offset=-1,
        keywords=("取整", "向上"),
    ),
    FormulaFuncMeta(
        name="round",
        category=CATEGORY_MATH_COND,
        signature="(x)",
        summary="四舍五入取整",
        example="round(x)",
        insert_template="round()",
        cursor_offset=-1,
        keywords=("四舍五入", "取整"),
    ),
    FormulaFuncMeta(
        name="sign",
        category=CATEGORY_MATH_COND,
        signature="(x)",
        summary="符号函数（-1 / 0 / 1）",
        example="sign(x)",
        insert_template="sign()",
        cursor_offset=-1,
        keywords=("符号", "方向", "正负"),
    ),
    # ---- 多信号聚合 (6 项) ----
    FormulaFuncMeta(
        name="max",
        category=CATEGORY_MULTI_AGG,
        signature="(a, b, ...)",
        summary="多路信号逐点最大值",
        example="max(a, b)",
        insert_template="max(, )",
        cursor_offset=-3,
        keywords=("最大", "极值", "单体", "通配"),
    ),
    FormulaFuncMeta(
        name="min",
        category=CATEGORY_MULTI_AGG,
        signature="(a, b, ...)",
        summary="多路信号逐点最小值",
        example="min(a, b)",
        insert_template="min(, )",
        cursor_offset=-3,
        keywords=("最小", "极值", "单体", "通配"),
    ),
    FormulaFuncMeta(
        name="mean",
        category=CATEGORY_MULTI_AGG,
        signature="(a, b, ...)",
        summary="多路信号逐点均值",
        example="mean([CellV_1], [CellV_2])",
        insert_template="mean(, )",
        cursor_offset=-3,
        keywords=("平均", "均值", "单体"),
    ),
    FormulaFuncMeta(
        name="sum",
        category=CATEGORY_MULTI_AGG,
        signature="(a, b, ...)",
        summary="多路信号逐点求和",
        example="sum([I_1], [I_2])",
        insert_template="sum(, )",
        cursor_offset=-3,
        keywords=("求和", "总和", "累加"),
    ),
    FormulaFuncMeta(
        name="spread",
        category=CATEGORY_MULTI_AGG,
        signature="(a, b, ...)",
        summary="极差 max - min（压差/温差）",
        example="max(a, b) - min(a, b)",
        insert_template="max(, ) - min(, )",
        cursor_offset=-13,
        keywords=("压差", "温差", "极差", "一致性"),
    ),
    FormulaFuncMeta(
        name="hypot",
        category=CATEGORY_MULTI_AGG,
        signature="(a, b)",
        summary="合成幅值 sqrt(a² + b²)",
        example="sqrt(pow(a, 2) + pow(b, 2))",
        insert_template="sqrt(pow(, 2) + pow(, 2))",
        cursor_offset=-16,
        keywords=("合成", "矢量", "模长", "加速度"),
    ),
)


def functions_by_category(query: str = "") -> list[tuple[str, list[FormulaFuncMeta]]]:
    """Return `[(category, [FormulaFuncMeta, ...])]` filtered by optional query."""
    needle = str(query or "").strip().lower()
    grouped: dict[str, list[FormulaFuncMeta]] = {c: [] for c in CATEGORY_ORDER}
    for fn in FORMULA_FUNCTIONS:
        if needle:
            hay = " ".join((fn.name, fn.signature, fn.summary, fn.example, " ".join(fn.keywords))).lower()
            if needle not in hay:
                continue
        grouped.setdefault(fn.category, []).append(fn)
    return [(cat, grouped.get(cat, [])) for cat in CATEGORY_ORDER]


def lookup_function(name: str) -> FormulaFuncMeta | None:
    low = str(name or "").strip().lower()
    for fn in FORMULA_FUNCTIONS:
        if fn.name.lower() == low:
            return fn
    return None


__all__ = [
    "CATEGORY_MATH_COND",
    "CATEGORY_MULTI_AGG",
    "CATEGORY_ORDER",
    "CATEGORY_TIME_SERIES",
    "FORMULA_FUNCTIONS",
    "FormulaFuncMeta",
    "functions_by_category",
    "lookup_function",
]
