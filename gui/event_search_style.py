#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""事件检索面板的样式表（与控件逻辑分离，便于单独核对深 / 浅主题）。"""

from __future__ import annotations

from typing import Any

try:
    import theme_tokens
except ImportError:
    from gui import theme_tokens


def stylesheet(pal: Any | None = None) -> str:
    """返回面板及其子控件的完整 QSS；``pal`` 缺省取当前主题。"""
    pal = pal if pal is not None else theme_tokens.current()
    return (
        f"QFrame#eventSearchPanel, QFrame#eventSearchBar, QFrame#eventSearchFooter "
        f"{{ background:{pal.surface_header}; }}"
        f"QFrame#eventSearchBar {{ border-top:1px solid {pal.border}; }}"
        f"QFrame#eventSearchFooter {{ border-top:1px solid {pal.border}; }}"
        f"QWidget#eventSearchForm {{ background:{pal.surface}; }}"
        f"QWidget#eventSearchForm QDoubleSpinBox:disabled {{ color:{pal.text_secondary}; }}"
        f"QLabel {{ color:{pal.text_secondary}; font-size:11px; }}"
        f"QLabel#eventSearchSummary {{ color:{pal.text_primary}; }}"
        f'QLabel#eventSearchSummary[kind="warn"] {{ color:{pal.warning}; font-weight:600; }}'
        f'QLabel#eventSearchSummary[kind="error"] {{ color:{pal.error}; font-weight:600; }}'
        f'QLabel#eventSearchSummary[kind="run"] {{ color:{pal.accent}; }}'
        f'QLabel#eventSearchRangeHint[warn="true"] {{ color:{pal.warning}; }}'
        f"QLabel#eventSearchHint {{ color:{pal.text_muted}; }}"
        f"QToolButton {{ border:0; border-radius:4px; padding:3px 6px; background:transparent; "
        f"color:{pal.text_primary}; font-size:11px; }}"
        f"QToolButton:hover {{ background:{pal.hover}; }}"
        f"QToolButton:disabled {{ color:{pal.text_muted}; }}"
        f"QToolButton#eventSearchPick, QToolButton#eventSearchHistoryBtn, "
        f"QToolButton#eventSearchPresetBtn, QToolButton#eventSearchRefreshRange "
        f"{{ border:1px solid {pal.border}; background:{pal.control}; }}"
        f"QToolButton::menu-indicator {{ image:none; }}"
        f"QPushButton#eventSearchRun {{ background:{pal.accent}; color:{pal.icon_on_primary}; "
        f"border:0; border-radius:4px; padding:4px 18px; font-weight:600; }}"
        f"QPushButton#eventSearchRun:hover {{ background:{pal.accent_hover}; }}"
        f"QPushButton#eventSearchRun:disabled {{ background:{pal.control}; color:{pal.text_muted}; }}"
        f'QPushButton#eventSearchRun[stale="true"] {{ border:2px solid {pal.warning}; }}'
        f"QProgressBar#eventSearchProgress {{ border:0; background:{pal.border}; }}"
        f"QProgressBar#eventSearchProgress::chunk {{ background:{pal.accent}; }}"
        f"QTableView#eventSearchTable {{ border:0; gridline-color:{pal.border}; background:{pal.surface}; "
        f"alternate-background-color:{pal.surface_header}; color:{pal.text_primary}; "
        f"selection-background-color:{pal.row_selected}; selection-color:{pal.text_primary}; }}"
        f"QHeaderView::section {{ padding:3px 6px; border:0; border-right:1px solid {pal.border}; "
        f"border-bottom:1px solid {pal.border}; background:{pal.surface_header}; "
        f"color:{pal.text_secondary}; }}"
    )


__all__ = ["stylesheet"]
