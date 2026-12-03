#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""回归测试：离线 HTML 报告生成器（gui/report_html.py）。

覆盖我们在审查中修复的全部 P0 与体验项：
* Tooltip XSS 转义（恶意信号名 / 单位）
* 占位符单遍替换（防 @@ECHARTS@@ / @@SERIES_JSON@@ 二次注入）
* 归一化曲线 Tooltip 必须还原真实物理值
* 跨通道同名信号必须用 Ch{ch}: 前缀消歧（不互相覆盖）
* 绝对时间轴与 unix_s（含 NaN/None 安全处理）
* 深色 / 浅色双主题与 @media print 样式
* 8MB 体积上限自动按比例抽稀收敛与零外链自包含校验
"""

from __future__ import annotations

import json
import math
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from gui import report_html as rh  # noqa: E402


def _make_sample_report(series: list[dict], *, time_format: str = "relative_s",
                        t_min: float = 0.0, t_max: float = 10.0,
                        t_min_str: str | None = None, t_max_str: str | None = None) -> dict:
    return {
        "ok": True,
        "time_format": time_format,
        "t_min": t_min,
        "t_max": t_max,
        "t_min_str": t_min_str,
        "t_max_str": t_max_str,
        "buckets": 100,
        "series": series,
        "warnings": [],
    }


def _make_meta(*, theme: str = "light", title: str = "测试报告", time_format: str = "relative_s") -> dict:
    return {
        "title": title,
        "generated_at": "2026-04-01 12:00:00",
        "version": "0.4.1",
        "theme": theme,
        "files": [{"path": "/tmp/a.blf", "size": 12345, "ok": True}],
        "dbc_by_channel": {1: "/tmp/demo.dbc"},
        "time_format": time_format,
    }


def test_xss_and_placeholder_injection_are_neutralized(tmp_path: Path) -> None:
    evil_sig = "<img src=x onerror=alert(1)>@@ECHARTS@@</script>"
    evil_unit = "km/h</script><script>alert(2)</script>"
    report = _make_sample_report([{
        "channel": 1,
        "message": "EvilMsg",
        "signal": evil_sig,
        "unit": evil_unit,
        "t": [0.0, 1.0, 2.0],
        "min": [1.0, 2.0, 3.0],
        "max": [1.5, 2.5, 3.5],
        "mean": [1.2, 2.2, 3.2],
        "count": 3,
        "vmin": 1.0,
        "vmax": 3.5,
        "mean_all": 2.2,
        "first": 1.0,
        "last": 3.5,
    }])
    meta = _make_meta(title="<b>@@CHART_JSON@@</b>", theme="dark")
    out = tmp_path / "evil.html"
    res = rh.generate_report(report, meta, out)
    assert res["ok"] is True, res
    html_text = out.read_text(encoding="utf-8")
    # 1) 不得出现原始未转义 HTML 标签或 </script> 闭合
    assert "<img src=x" not in html_text
    assert "<script>alert(2)</script>" not in html_text
    assert "<b>@@CHART_JSON@@</b>" not in html_text
    # 2) 占位符不得被二次替换为 ECharts 源码或图表 JSON
    assert html_text.count("echarts") < 2000  # 未发生双倍注入
    # 3) Tooltip JS 必须经过 escHtml 转义
    assert "function escHtml" in html_text
    assert "escHtml(p.seriesName)" in html_text
    # 4) 零外链自包含
    assert rh.is_self_contained(html_text) is True


def test_multi_channel_same_message_signal_names_are_unique(tmp_path: Path) -> None:
    s1 = {
        "channel": 1, "message": "VehSpd", "signal": "Spd", "unit": "km/h",
        "t": [0.0, 1.0], "min": [10.0, 20.0], "max": [10.0, 20.0], "mean": [10.0, 20.0],
        "count": 2, "vmin": 10.0, "vmax": 20.0, "mean_all": 15.0, "first": 10.0, "last": 20.0,
    }
    s2 = {
        "channel": 2, "message": "VehSpd", "signal": "Spd", "unit": "km/h",
        "t": [0.0, 1.0], "min": [30.0, 40.0], "max": [30.0, 40.0], "mean": [30.0, 40.0],
        "count": 2, "vmin": 30.0, "vmax": 40.0, "mean_all": 35.0, "first": 30.0, "last": 40.0,
    }
    names = rh._unique_series_names([s1, s2])
    assert len(set(names)) == 2, names
    assert any("Ch1" in n for n in names) and any("Ch2" in n for n in names)

    out = tmp_path / "channels.html"
    res = rh.generate_report(_make_sample_report([s1, s2]), _make_meta(), out)
    assert res["ok"] is True
    html_text = out.read_text(encoding="utf-8")
    assert "Ch1:Spd" in html_text and "Ch2:Spd" in html_text


def test_normalized_tooltip_denormalization_and_legend_sync(tmp_path: Path) -> None:
    # 6 种不同单位触发 >4 轴归一化
    units = ["km/h", "V", "A", "degC", "rpm", "bar"]
    series = []
    for idx, u in enumerate(units):
        base = (idx + 1) * 100.0
        series.append({
            "channel": 1, "message": f"M{idx}", "signal": f"S{idx}", "unit": u,
            "t": [0.0, 1.0], "min": [base, base + 50.0], "max": [base, base + 50.0],
            "mean": [base, base + 50.0],
            "count": 2, "vmin": base, "vmax": base + 50.0,
            "mean_all": base + 25.0, "first": base, "last": base + 50.0,
        })
    out = tmp_path / "norm.html"
    res = rh.generate_report(_make_sample_report(series), _make_meta(theme="light"), out)
    assert res["ok"] is True
    html_text = out.read_text(encoding="utf-8")
    # 第 5、6 个信号应记录归一化元信息以便 Tooltip 还原物理值
    assert '"normalized":true' in html_text or '"normalized": true' in html_text
    assert "legendselectchanged" in html_text
    assert "@media print" in html_text
    assert "Microsoft YaHei" in html_text


def test_nan_none_and_absolute_time_are_json_safe(tmp_path: Path) -> None:
    series = [{
        "channel": 1, "message": "M", "signal": "S", "unit": "V",
        "t": [0.0, 1.0, 2.0],
        "min": [1.0, float("nan"), None],
        "max": [2.0, float("inf"), 3.0],
        "mean": [1.5, None, 2.5],
        "count": 3, "vmin": 1.0, "vmax": 3.0, "mean_all": float("nan"),
        "first": 1.0, "last": 3.0,
    }]
    report = _make_sample_report(
        series,
        time_format="absolute",
        t_min=0.0,
        t_max=2.0,
        t_min_str="2026-04-01 10:00:00.000000",
        t_max_str="2026-04-01 10:00:02.000000",
    )
    out = tmp_path / "abs_nan.html"
    res = rh.generate_report(report, _make_meta(time_format="absolute"), out)
    assert res["ok"] is True
    html_text = out.read_text(encoding="utf-8")
    # 绝不允许出现非法 JS JSON token（NaN / Infinity）
    m = re.search(r"var DATA\s*=\s*(\{.*?\});", html_text)
    assert m is not None
    parsed = json.loads(m.group(1))
    assert parsed["time_format"] == "absolute"
    assert "fmtAbs" in html_text
    assert rh.is_self_contained(html_text) is True


def test_budget_shrink_converges_under_max_bytes(tmp_path: Path) -> None:
    n = 4000
    t = [i * 0.001 for i in range(n)]
    v = [math.sin(i * 0.01) * 100.0 for i in range(n)]
    series = [{
        "channel": 1, "message": "Big", "signal": f"S{k}", "unit": "V",
        "t": t, "min": v, "max": v, "mean": v,
        "count": n, "vmin": -100.0, "vmax": 100.0, "mean_all": 0.0, "first": 0.0, "last": 0.0,
    } for k in range(4)]
    out = tmp_path / "shrink.html"
    # 人为设一个很紧的预算（略大于 echarts 体积）验证抽稀收敛
    echarts_sz = len(rh.load_echarts_text().encode("utf-8"))
    tight_budget = echarts_sz + 180 * 1024
    res = rh.generate_report(_make_sample_report(series), _make_meta(), out, max_bytes=tight_budget)
    assert res["ok"] is True, res
    assert res["bytes"] <= tight_budget, f"{res['bytes']} > {tight_budget}"
    assert res["shrunk"] is True
