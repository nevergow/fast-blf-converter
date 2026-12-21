#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""统一信号上下文菜单构建器（``gui/plot_signal_menu.py``）。

供图例、顶部信号胶囊条（··· 与右键）、泳道顶条（···）、实时读数表、
游标详表与双击泳道弹窗共享，确保任意位置对普通信号与计算信号的操作一致。
"""

from __future__ import annotations

from PySide6.QtGui import QAction
from PySide6.QtWidgets import QMenu

try:
    import i18n  # type: ignore
    import icons as ui_icons  # type: ignore
except ImportError:
    from gui import i18n  # type: ignore
    from gui import icons as ui_icons  # type: ignore


def is_computed_key(key: str | None) -> bool:
    return bool(key) and str(key).startswith("calc/")


def populate_signal_menu(
    menu: QMenu,
    *,
    key: str,
    visible: bool = True,
    is_computed: bool | None = None,
    can_style: bool = True,
    can_y_range: bool = True,
    can_display: bool = True,
    can_solo: bool = True,
    can_hide: bool = True,
    can_xy: bool = True,
    can_remove: bool = True,
) -> dict[str, QAction]:
    """向 *menu* 填充统一的信号动作集合，返回 ``action_id -> QAction`` 映射。"""
    actions: dict[str, QAction] = {}
    computed = is_computed_key(key) if is_computed is None else bool(is_computed)

    if can_style:
        actions["style"] = menu.addAction(
            ui_icons.icon("gear", size=14),
            i18n.tr("曲线样式设置") + "…",
        )
    actions["color"] = menu.addAction(
        ui_icons.icon("sliders-h", size=14),
        i18n.tr("修改曲线颜色") + "…",
    )
    if can_y_range:
        actions["y_range"] = menu.addAction(
            ui_icons.icon("fit-y", size=14),
            i18n.tr("设置 Y 轴范围…"),
        )
    if can_display:
        actions["display"] = menu.addAction(
            ui_icons.icon("sliders-h", size=14),
            i18n.tr("显示设置（自定义单位 / 小数位）…"),
        )

    if can_hide or can_solo:
        menu.addSeparator()
        if can_hide:
            actions["vis"] = menu.addAction(
                ui_icons.icon("eye-off" if visible else "eye", size=14),
                i18n.tr("在画布中隐藏") if visible else i18n.tr("在画布中显示"),
            )
        if can_solo:
            actions["solo"] = menu.addAction(
                ui_icons.icon("waveform", size=14),
                i18n.tr("仅看此曲线（独奏）"),
            )

    if computed:
        menu.addSeparator()
        actions["edit_computed"] = menu.addAction(
            ui_icons.icon("gear", size=14),
            i18n.tr("编辑计算公式 (ƒ)…"),
        )
        actions["delete_computed"] = menu.addAction(
            ui_icons.icon("trash", size=14),
            i18n.tr("删除计算信号"),
        )

    if can_xy:
        menu.addSeparator()
        actions["set_x"] = menu.addAction(
            ui_icons.icon("waveform", size=14),
            i18n.tr("设为 X-Y 横轴 (X)"),
        )
        actions["set_y"] = menu.addAction(
            ui_icons.icon("waveform", size=14),
            i18n.tr("设为 X-Y 纵轴 (Y)"),
        )

    if can_remove:
        menu.addSeparator()
        actions["remove"] = menu.addAction(
            ui_icons.icon("remove", size=14),
            i18n.tr("移出已选信号"),
        )

    return actions


def populate_computed_formula_actions(
    menu: QMenu,
    *,
    computed_targets: list[tuple[str, str]],
) -> tuple[dict[QAction, str], dict[QAction, str]]:
    """在画布 / 坐标轴右键菜单中按目标计算信号追加「编辑计算公式 (ƒ)…」与「删除计算信号」。"""
    edit_map: dict[QAction, str] = {}
    del_map: dict[QAction, str] = {}
    if not computed_targets:
        return edit_map, del_map
    seen: set[str] = set()
    unique: list[tuple[str, str]] = []
    for k, name in computed_targets:
        if k and is_computed_key(k) and k not in seen:
            seen.add(k)
            unique.append((k, name or k))
    if not unique:
        return edit_map, del_map
    if len(unique) == 1:
        k, _name = unique[0]
        act_e = menu.addAction(ui_icons.icon("gear", size=14), i18n.tr("编辑计算公式 (ƒ)…"))
        act_d = menu.addAction(ui_icons.icon("trash", size=14), i18n.tr("删除计算信号"))
        edit_map[act_e] = k
        del_map[act_d] = k
    else:
        sub_e = menu.addMenu(ui_icons.icon("gear", size=14), i18n.tr("编辑计算公式 (ƒ)…"))
        for k, name in unique:
            act_e = sub_e.addAction(f"ƒ {name}")
            edit_map[act_e] = k
        sub_d = menu.addMenu(ui_icons.icon("trash", size=14), i18n.tr("删除计算信号"))
        for k, name in unique:
            act_d = sub_d.addAction(f"ƒ {name}")
            del_map[act_d] = k
    return edit_map, del_map
