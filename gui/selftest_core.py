#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""主窗口解析、预设配置与树状态离屏自检（``gui/selftest_core.py``）。

负责 ``--selftest-deep``、``--selftest-parse``、``--selftest-config`` 与 ``--dump-check-states``。
通过惰性解析主窗口类与公开方法驱动自检，避免模块导入期循环依赖。
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QColor, QPixmap
from PySide6.QtWidgets import QAbstractItemView, QApplication, QMainWindow, QTreeWidget, QTreeWidgetItem

try:
    import presets as preset_store  # type: ignore
    import theme_tokens  # type: ignore
    from check_delegate import CheckStateDelegate  # type: ignore
    from signal_tree import MSG_ROLE, NODE_DBC, NODE_ROLE  # type: ignore
except ImportError:
    from gui import presets as preset_store  # type: ignore
    from gui import theme_tokens  # type: ignore
    from gui.check_delegate import CheckStateDelegate  # type: ignore
    from gui.signal_tree import MSG_ROLE, NODE_DBC, NODE_ROLE  # type: ignore

try:
    import fast_blf_core as core  # type: ignore
except Exception:  # noqa: BLE001
    core = None  # type: ignore

CHANNEL_CHOICES = ["Ch1", "Ch2", "Ch3", "Ch4", "Ch5", "Ch6", "Ch7", "Ch8"]
RESAMPLE_CHOICES: list[tuple[str, float | None]] = [
    ("保持原始时序", None),
    ("1 Hz", 1.0),
    ("10 Hz", 10.0),
    ("20 Hz", 20.0),
    ("50 Hz", 50.0),
    ("100 Hz", 100.0),
    ("200 Hz", 200.0),
    ("500 Hz", 500.0),
]
FORMAT_CHOICES: list[tuple[str, str]] = [
    ("CSV (通用表格)", "csv"), ("Parquet (极速列存)", "parquet"), ("Excel (.xlsx 多Sheet)", "xlsx"),
]
DUMP_CHECK_STATES_DEFAULT = (Path(__file__).resolve().parent.parent
                             / "docs" / "screenshots" / "check-states.png")
DUMP_CHECK_WIDTH = 420


def _main_window_cls():
    for mod_name in ("__main__", "gui.main", "main"):
        mod = sys.modules.get(mod_name)
        cls = getattr(mod, "MainWindow", None) if mod is not None else None
        if cls is not None:
            return cls
    try:
        from main import MainWindow  # type: ignore
    except ImportError:
        from gui.main import MainWindow  # type: ignore
    return MainWindow


def _destroy_window(window: QMainWindow) -> None:
    """显式销毁主窗口。

    PySide6 在解释器退出时可能以错误顺序释放 QObject（Windows 打包态表现为
    ``0xC0000409`` / ``-1073740791``，macOS 下表现为 ``shared QObject`` 警告）。
    在未进入 ``app.exec()``（loop level 0）的自检里，单纯 ``processEvents()``
    不会派发 ``QEvent.Type.DeferredDelete``，因此必须显式调用
    ``sendPostedEvents(None, DeferredDelete)`` 确保窗口与已结束的 worker 完整析构。
    """
    try:
        window.close()
        window.deleteLater()
        app = QApplication.instance()
        if app is not None:
            for _ in range(2):
                app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
                app.processEvents()
    except RuntimeError:  # 底层 C++ 对象已被销毁
        pass


def _pump_scan(app: QApplication, window: MainWindow, timeout: float = 30.0) -> bool:
    """无事件循环的自检里驱动 Qt 事件，直到 BLF 扫描与 DBC 解析线程均结束（成功 True / 超时 False）。"""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.processEvents()
        if window.scan_worker is None and window.dbc_worker is None:
            return True
        time.sleep(0.005)
    return False


def _pump_convert(app: QApplication, window: MainWindow, timeout: float = 600.0) -> bool:
    """无事件循环的自检里驱动 Qt 事件，直到转换线程结束（成功 True / 超时 False）。"""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.processEvents()
        if window.convert_worker is None:
            app.processEvents()
            return True
        time.sleep(0.002)
    return False


def run_selftest_deep() -> int:
    """``--selftest-deep``：程序化跑通 Step 6a 主流程（BLF + DBC → 四级信号树）。

    * 成功：打印一行 ``DEEP_OK channels=.. dbc_nodes=.. messages=..`` 摘要（便于 grep），返回 0；
    * 任何断言失败：打印 ``DEEP_FAIL <原因>`` 并返回 2；
    * 内核缺失：打印 ``DEEP_SKIP no_kernel`` 并返回 0（不算失败）。

    必须在 :class:`QApplication` 已构造后调用（会构造真实的 ``MainWindow``）。
    """
    if core is None:
        print("DEEP_SKIP no_kernel")
        return 0
    root = Path(__file__).resolve().parent.parent
    blf_path = root / "fixtures" / "multi_channel.blf"
    dbc_path = root / "fixtures" / "demo.dbc"
    missing = [str(p) for p in (blf_path, dbc_path) if not p.is_file()]
    if missing:
        # 打包后 fixtures/ 不随包发布，这时应优雅跳过而不是报失败（与 no_kernel 同一约定）。
        print(f"DEEP_SKIP no_fixture {' '.join(missing)}")
        return 0
    window: MainWindow | None = None
    try:
        window = _main_window_cls()()
        dbc_map = {1: str(dbc_path), 2: str(dbc_path)}
        window.dbc_by_channel = dict(dbc_map)
        report = core.scan([str(blf_path)], dict(dbc_map))
        window.channel_summary = report.get("channels") or {}
        window._populate_signal_tree()

        channels = window.signal_model.rowCount()
        # 不再预置 Ch1~Ch8 空通道：只显示已绑定 DBC / 扫描观测 / 手动添加的通道。
        expected_channels = len(
            {int(k) for k in window.channel_summary if str(k).isdigit()} | {int(k) for k in dbc_map}
        )
        if channels != expected_channels:
            print(f"DEEP_FAIL channels={channels} expected={expected_channels}")
            return 2
        dbc_nodes = sum(
            1 for row in range(channels)
            for idx in range(window.signal_model.item(row).rowCount())
            if window.signal_model.item(row).child(idx).data(NODE_ROLE) == NODE_DBC)
        if dbc_nodes != 2:
            print(f"DEEP_FAIL dbc_nodes={dbc_nodes} expected=2")
            return 2
        messages = [str(msg.data(MSG_ROLE) or "") for row in range(channels)
                    for msg in window._iter_messages(window.signal_model.item(row))]
        if len(messages) < 3:
            print(f"DEEP_FAIL messages={len(messages)} expected>=3")
            return 2
        absent = {"VehSpd", "BattTemp", "Insulation"} - set(messages)
        if absent:
            print(f"DEEP_FAIL missing_messages={','.join(sorted(absent))}")
            return 2
        collected = window._collect_dbc_by_channel()
        if collected != dbc_map:
            print(f"DEEP_FAIL dbc_readback={collected!r} expected={dbc_map!r}")
            return 2

        # Step 11：DBC 节点要能反映"该 DBC 被规范化过"。
        def _dbc_node_texts(model) -> list[str]:
            return [
                str(model.item(row).child(idx).text())
                for row in range(model.rowCount())
                for idx in range(model.item(row).rowCount())
                if model.item(row).child(idx).data(NODE_ROLE) == NODE_DBC
            ]

        # 1) 纯 ASCII 夹具 DBC 未被规范化 → 节点文本绝不能出现「已规范化」。
        clean_texts = _dbc_node_texts(window.signal_model)
        if any("已规范化" in text for text in clean_texts):
            print(f"DEEP_FAIL clean_dbc_marked_normalized texts={clean_texts!r}")
            return 2
        # 2) 临时 GBK DBC（含中文 CM_ 注释）走一次扫描 → 节点文本必须出现「已规范化」。
        gbk_dir = Path(tempfile.mkdtemp(prefix="fblf_deep_gbk_"))
        gbk_dbc = gbk_dir / "gbk.dbc"
        gbk_dbc.write_bytes(
            b'VERSION ""\n\n'
            b"BO_ 291 VehSpd: 8 Vector__XXX\n"
            b' SG_ Spd : 0|16@1+ (0.01,0) [0|0] "km/h" Vector__XXX\n\n'
            b'CM_ BO_ 291 "\xB3\xB5\xCB\xD9\xD0\xC5\xBA\xC5";\n'
        )
        gbk_report = core.scan([], {1: str(gbk_dbc)})
        window.dbc_by_channel = {1: str(gbk_dbc)}
        window.channel_summary = gbk_report.get("channels") or {}
        window._populate_signal_tree()
        gbk_texts = _dbc_node_texts(window.signal_model)
        if not any("已规范化" in text for text in gbk_texts):
            print(f"DEEP_FAIL gbk_dbc_not_marked texts={gbk_texts!r}")
            return 2
    except Exception as exc:  # noqa: BLE001 - 自检要把任何异常变成可 grep 的失败行
        print(f"DEEP_FAIL {type(exc).__name__}: {exc}")
        return 2
    finally:
        if window is not None:
            _destroy_window(window)
    print(f"DEEP_OK channels={channels} dbc_nodes={dbc_nodes} messages={len(messages)}")
    return 0


def run_selftest_parse() -> int:
    """``--selftest-parse``：解析信号确定进度 + 通道粘性 / 手动添加的无人值守验证。

    * 成功：打印 ``PARSE_OK values=[...] channels=N added_ch9=ok``，返回 0；
    * 断言失败：打印 ``PARSE_FAIL <原因>``，返回 2；
    * 内核 / 夹具缺失：打印 ``PARSE_SKIP ...``，返回 0（与 no_kernel 同一约定）。
    """
    if core is None:
        print("PARSE_SKIP no_kernel")
        return 0
    root = Path(__file__).resolve().parent.parent
    src = root / "fixtures" / "multi_channel.blf"
    dbc = root / "fixtures" / "demo.dbc"
    missing = [str(p) for p in (src, dbc) if not p.is_file()]
    if missing:
        print(f"PARSE_SKIP no_fixture {' '.join(missing)}")
        return 0
    app = QApplication.instance()
    if app is None:
        print("PARSE_FAIL no_qapplication")
        return 2
    window: MainWindow | None = None
    try:
        window = _main_window_cls()()
        window.quiet_dialogs = True  # 无人值守：任何模态弹窗都会挂死自检
        temp_root = Path(tempfile.mkdtemp(prefix="fblf_parse_selftest_"))
        blf_paths = []
        for index in range(3):  # 复制 3 份：让文件级进度有 3 格
            dst = temp_root / f"copy{index + 1}.blf"
            shutil.copyfile(src, dst)
            blf_paths.append(str(dst.resolve()))
        window.clear_files()
        window.add_blf_paths(blf_paths)
        window.dbc_by_channel = {1: str(dbc.resolve()), 2: str(dbc.resolve())}
        window._refresh_dbc_label()
        # valueChanged 只在数值"变化"时触发；3 份小 BLF 的扫描可能在 200ms 心跳前
        # 就从 0 直接跳到 100，故把起始值也纳入序列，保证 ≥2 个不同取值可被观测。
        recorded: list[int] = [window.progress_bar.value()]
        window.progress_bar.valueChanged.connect(lambda value: recorded.append(int(value)))
        window.start_parse_signals()
        if window.scan_worker is None:
            print("PARSE_FAIL scan_not_started")
            return 2
        if not _pump_scan(app, window, timeout=60.0):
            print("PARSE_FAIL timeout")
            return 2
        for previous, current in zip(recorded, recorded[1:]):
            if current < previous:
                print(f"PARSE_FAIL non_monotonic values={recorded}")
                return 2
        if not recorded or recorded[-1] != 100:
            print(f"PARSE_FAIL not_100 values={recorded}")
            return 2
        unique = sorted(set(recorded))
        if len(unique) < 2:
            print(f"PARSE_FAIL too_few_values values={unique}")
            return 2
        channels = window.signal_model.rowCount()
        if channels < 1 or channels > len(CHANNEL_CHOICES):
            print(f"PARSE_FAIL channels={channels} expected=1..{len(CHANNEL_CHOICES)}")
            return 2
        if window._channel_item(7) is None:
            print("PARSE_FAIL channel_7_missing")
            return 2
        before = window.signal_model.rowCount()
        if not window._add_channel(9):
            print("PARSE_FAIL add_ch9_first_false")
            return 2
        after = window.signal_model.rowCount()
        if after <= before:
            print(f"PARSE_FAIL rowcount_not_grown before={before} after={after}")
            return 2
        if window._add_channel(9):
            print("PARSE_FAIL add_ch9_second_true")
            return 2
    except Exception as exc:  # noqa: BLE001 - 自检要把任何异常变成可 grep 的失败行
        print(f"PARSE_FAIL {type(exc).__name__}: {exc}")
        return 2
    finally:
        if window is not None:
            _destroy_window(window)
    print(f"PARSE_OK values={unique} channels={channels} added_ch9=ok")
    return 0


def run_selftest_config() -> int:
    """``--selftest-config``：配置预设的保存 / 加载 / 缺失路径无人值守 round-trip。

    * 成功：打印 ``CONFIG_OK saved=.. channels=.. signals=.. export=../.. missing=..``，返回 0；
    * 断言失败：打印 ``CONFIG_FAIL <原因>`` 并返回 2；
    * 内核缺失：打印 ``CONFIG_SKIP no_kernel`` 并返回 0。
    """
    if core is None:
        print("CONFIG_SKIP no_kernel")
        return 0
    root = Path(__file__).resolve().parent.parent
    temp_root = Path(tempfile.mkdtemp(prefix="fblf_config_selftest_"))
    # 自给自足：配置自检**不依赖 fixtures/**，这样打包后的 --selftest-config 也能真跑。
    # 这里现写一个最小可用 DBC；不提供 BLF —— 内核自 Step 5 起支持"空 BLF 扫描"
    # （只按 DBC 列出报文），因此勾选恢复链路照样被完整验证。
    dbc_path = temp_root / "self_config.dbc"
    dbc_path.write_text(
        'VERSION ""\n\n\nNS_ :\n\nBS_:\n\nBU_: ECU\n\n'
        "BO_ 256 SelfMsg: 8 ECU\n"
        ' SG_ SelfVal : 0|8@1+ (1,0) [0|255] "" ECU\n',
        encoding="utf-8",
    )
    dbc = str(dbc_path)
    os.environ["FBLF_CONFIG_DIR"] = str(temp_root)  # 用临时目录当配置目录
    app = QApplication.instance()
    window: MainWindow | None = None
    print("[config] 0/6 开始（自给自足夹具已写入临时目录）", flush=True)
    try:
        assert app is not None, "QApplication 未构造"
        window = _main_window_cls()()
        print("[config] 1/6 MainWindow 构建完成", flush=True)
        selected = {"1": {"SelfMsg": ["SelfVal"]}}
        # B1/B4：6 个字段全部显式给值，保存后逐字段核对 JSON。
        export = {
            "split_by_message": False,
            "resample_hz": 10.0,
            "export_format": "parquet",
            "time_format": "absolute",
            "fill_policy": "linear",
            "ffill_max_gap_ms": 50.0,
            "time_start_s": 1.5,
            "time_end_s": 8.5,
            "slice_time_mode": "relative",
            "decode_enum_text": False,
            "export_computed": True,
        }
        # 1) 构造配置并保存，逐字段核对 JSON。
        saved = preset_store.save_preset("BMS项目A", {1: dbc, 2: dbc}, selected, export)
        assert saved.is_file(), "保存后文件不存在"
        print("[config] 2/6 预设已保存并落盘", flush=True)
        raw = json.loads(saved.read_text(encoding="utf-8"))
        assert raw.get("schema") == preset_store.SCHEMA == 2, \
            f"schema={raw.get('schema')!r}"
        assert raw.get("name") == "BMS项目A", f"name={raw.get('name')!r}"
        assert raw.get("dbc_by_channel") == {"1": dbc, "2": dbc}, "dbc_by_channel 不一致"
        assert raw.get("selected") == selected, f"selected={raw.get('selected')!r}"
        assert raw.get("export") == export, f"export={raw.get('export')!r}"
        assert set(raw.get("export") or {}) == set(preset_store.DEFAULT_EXPORT), \
            f"export 字段不全：{sorted((raw.get('export') or {}))!r}"
        # 2) 清空 UI 状态 → 走加载流程 → 断言 DBC / 勾选 / 6 个导出字段都被恢复。
        window.dbc_by_channel.clear()
        window._remove_dbc_nodes()
        window.uncheck_all_items()
        window.apply_export_policy(dict(preset_store.DEFAULT_EXPORT))
        assert window.build_selection() == {}, "清空后仍有勾选残留"
        window.apply_preset(preset_store.read_preset(saved))
        assert _pump_scan(app, window), "加载配置后的自动解析超时"
        assert window.dbc_by_channel == {1: dbc, 2: dbc}, f"DBC 映射={window.dbc_by_channel!r}"
        assert not window.missing_dbc_channels, f"误报缺失={window.missing_dbc_channels}"
        assert window.current_export_policy() == export, \
            f"导出策略={window.current_export_policy()!r}"
        # B3：加载后 6 个控件逐个同步（不是只回读 policy）。
        assert window.chk_split.isChecked() is False, "拆表复选框未同步"
        assert RESAMPLE_CHOICES[window.combo_resample.currentIndex()][1] == 10.0, \
            "重采样控件未同步"
        assert FORMAT_CHOICES[window.combo_format.currentIndex()][1] == "parquet", \
            "导出格式控件未同步"
        assert window._current_time_format() == "absolute", "时间格式控件未同步"
        assert window._fill_policy() == "linear", "填充方式控件未同步"
        assert window._fill_gap_ms() == 50.0, "最大保持时长控件未同步"
        assert window.last_restore.get("restored") == 1, f"恢复信号={window.last_restore!r}"
        assert window.last_restore.get("missed") == 0, f"未匹配={window.last_restore!r}"
        assert window.build_selection() == selected, f"恢复后勾选={window.build_selection()!r}"
        print("[config] 3/6 加载预设 + 自动解析 + 勾选/6 字段恢复完成", flush=True)
        # 3) UI 侧保存路径同样可往返（复用已恢复的勾选）。
        ui_saved = window.save_preset("UI往返")
        ui_raw = json.loads(ui_saved.read_text(encoding="utf-8"))
        assert ui_raw.get("selected") == selected, f"UI 保存 selected={ui_raw.get('selected')!r}"
        assert ui_raw.get("dbc_by_channel") == {"1": dbc, "2": dbc}, "UI 保存 DBC 不一致"
        assert ui_raw.get("export") == export, f"UI 保存 export={ui_raw.get('export')!r}"
        print("[config] 4/6 UI 侧保存往返完成", flush=True)
        channels = len(window.dbc_by_channel)
        signals = int(window.last_restore["restored"])
        policy = window.current_export_policy()
        # 3b) B2：非法值回落默认 + warnings；B4：schema 1 旧配置补默认值。
        legacy = {
            "schema": 1,
            "name": "旧版配置",
            "saved_at": "2026-01-01T00:00:00+08:00",
            "dbc_by_channel": {"1": dbc},
            "selected": selected,
            "export": {"split_by_message": True, "resample_hz": None,
                       "export_format": "csv"},
        }
        legacy_path = temp_root / "legacy_schema1.json"
        legacy_path.write_text(json.dumps(legacy, ensure_ascii=False, indent=2) + "\n",
                               encoding="utf-8")
        legacy_preset = preset_store.read_preset(legacy_path)
        expected_legacy = dict(preset_store.DEFAULT_EXPORT)
        expected_legacy.update({"split_by_message": True, "resample_hz": None,
                                "export_format": "csv"})
        assert legacy_preset.export == expected_legacy, \
            f"schema1 补齐结果={legacy_preset.export!r}"
        assert legacy_preset.export["time_format"] == "relative_s", "schema1 未补 time_format"
        assert legacy_preset.export["fill_policy"] == "hold", "schema1 未补 fill_policy"
        assert legacy_preset.export["ffill_max_gap_ms"] is None, \
            "schema1 未补 ffill_max_gap_ms"
        assert legacy_preset.warnings == [], f"schema1 误报 warnings={legacy_preset.warnings!r}"
        window.apply_export_policy(legacy_preset.export)
        assert window.current_export_policy() == expected_legacy, \
            f"schema1 控件同步={window.current_export_policy()!r}"
        bad_path = temp_root / "bad_export.json"
        bad_export = {"split_by_message": True, "resample_hz": -1,
                      "export_format": "bogus", "time_format": "bogus",
                      "fill_policy": "bogus", "ffill_max_gap_ms": 0}
        bad_path.write_text(json.dumps({"schema": 2, "name": "bad", "export": bad_export},
                                       ensure_ascii=False, indent=2) + "\n",
                            encoding="utf-8")
        bad_preset = preset_store.read_preset(bad_path)
        assert bad_preset.export["resample_hz"] is None, "非法重采样未回落"
        assert bad_preset.export["export_format"] == "csv", "非法导出格式未回落"
        assert bad_preset.export["time_format"] == "relative_s", "非法时间格式未回落"
        assert bad_preset.export["fill_policy"] == "hold", "非法填充方式未回落"
        assert bad_preset.export["ffill_max_gap_ms"] is None, "非法保持时长未回落"
        assert len(bad_preset.warnings) == 5, f"warnings={bad_preset.warnings!r}"
        # 3c) C1：settings.json 与预设分离，预设扫描不得把它当坏配置。
        settings_saved = preset_store.save_settings(
            {"cache_budget_mb": 512, "cache_dir": str(temp_root / "cache")})
        assert settings_saved.name == preset_store.SETTINGS_FILENAME, "设置文件名错误"
        settings_raw = json.loads(settings_saved.read_text(encoding="utf-8"))
        assert settings_raw == {"cache_budget_mb": 512,
                                "cache_dir": str(temp_root / "cache"),
                                "language": "auto"}, \
            f"settings={settings_raw!r}"
        assert preset_store.read_settings() == settings_raw, "设置读取不一致"
        presets_now, _skipped_now = preset_store.scan_presets()
        assert all(item.name != preset_store.SETTINGS_FILENAME for item in presets_now), \
            "settings.json 被误当预设"
        print("[config] 4b/6 schema1 兼容 / 非法回落 / settings.json 完成", flush=True)
        # 4) 缺失 DBC：一个路径指向不存在的文件，加载不得抛异常且通道进"缺失"集合。
        missing_dbc = str(temp_root / "does_not_exist.dbc")
        missing_saved = preset_store.save_preset(
            "缺失项目", {1: dbc, 2: missing_dbc}, {},
            {"split_by_message": True, "resample_hz": None, "export_format": "csv"})
        window.apply_preset(preset_store.read_preset(missing_saved))
        assert _pump_scan(app, window), "缺失 DBC 配置的自动解析超时"
        assert 2 in window.missing_dbc_channels, f"缺失集合={window.missing_dbc_channels}"
        assert window.dbc_by_channel.get(1) == dbc, "正常通道的 DBC 被误改"
        print("[config] 5/6 缺失 DBC 场景完成", flush=True)
        missing_count = len(window.missing_dbc_channels)
    except Exception as exc:  # noqa: BLE001 - 自检要把任何异常变成可 grep 的失败行
        print(f"CONFIG_FAIL {type(exc).__name__}: {exc}")
        return 2
    finally:
        if window is not None:
            _destroy_window(window)
    hz = policy["resample_hz"]
    print("[config] 6/6 全部断言通过", flush=True)
    print(f"CONFIG_OK saved={saved.name} channels={channels} signals={signals} "
          f"export={policy['export_format']}/{hz} missing={missing_count}")
    return 0


def run_dump_check_states(png_path: str | None = None) -> int:
    """``--dump-check-states [png]``：离屏渲染三态复选框 + 行选中高亮的证据图。

    生成一个独立 ``QTreeWidget``（6 行）：前 3 行分别演示未选 / 部分选 / 全选，
    后 3 行在同样三种状态下**同时被选中**，用来证明新行高亮 ``#33475B`` 下勾选框
    依然清晰可辨。宽度固定 420，高度按行数自适应；成功打印 ``DUMP_OK <路径>``
    并返回 0，失败打印 ``DUMP_FAIL <原因>`` 并返回 2。
    """
    out = Path(png_path).expanduser() if png_path else DUMP_CHECK_STATES_DEFAULT
    out = out.resolve()
    app = QApplication.instance()
    tree = QTreeWidget()
    tree.setColumnCount(1)
    tree.setHeaderHidden(True)
    tree.setRootIsDecorated(False)
    tree.setAlternatingRowColors(False)
    tree.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    tree.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
    tree.setItemDelegate(CheckStateDelegate(tree))
    # offscreen 下光标默认压在首行，会画出 :hover 背景干扰判读；这里把 hover 钉回
    # 普通行底色，只保留「未选 / 部分选 / 全选」与「行选中 #33475B」两种证据。
    pal = theme_tokens.current()
    tree.setStyleSheet(f"QTreeWidget::item:hover {{ background-color: {pal.surface}; }}")
    specs = [
        ("☐ 未选（空框 + 灰描边）", Qt.CheckState.Unchecked, False),
        ("▣ 部分选（钢蓝框 + 8×2 横条）", Qt.CheckState.PartiallyChecked, False),
        ("☑ 全选（实心钢蓝 + 白勾）", Qt.CheckState.Checked, False),
        (f"☐ 未选 · 行选中（高亮 {pal.row_selected}）", Qt.CheckState.Unchecked, True),
        ("▣ 部分选 · 行选中（仍可辨）", Qt.CheckState.PartiallyChecked, True),
        ("☑ 全选 · 行选中（仍可辨）", Qt.CheckState.Checked, True),
    ]
    for text, state, selected in specs:
        item = QTreeWidgetItem([text])
        item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
                      | Qt.ItemFlag.ItemIsUserCheckable)
        item.setCheckState(0, state)
        tree.addTopLevelItem(item)
        item.setSelected(selected)
    # 先定位当前项再选行：setCurrentItem 会清掉其它选中，顺序反了就只剩一行高亮。
    tree.setCurrentItem(tree.topLevelItem(len(specs) - 1))
    for row in range(tree.topLevelItemCount()):
        tree.topLevelItem(row).setSelected(specs[row][2])
    tree.setFixedWidth(DUMP_CHECK_WIDTH)
    tree.show()
    tree.setFocus()
    if app is not None:
        app.processEvents()
    content = sum(tree.sizeHintForRow(row) for row in range(tree.topLevelItemCount()))
    tree.resize(DUMP_CHECK_WIDTH, max(tree.frameWidth() * 2 + content, 60))
    if app is not None:
        app.processEvents()
    pixmap = QPixmap(tree.size())
    pixmap.fill(QColor(theme_tokens.current().canvas))
    tree.render(pixmap)
    try:
        out.parent.mkdir(parents=True, exist_ok=True)
        if not pixmap.save(str(out), "PNG"):
            raise OSError("QPixmap.save 返回 False")
    except OSError as exc:
        print(f"DUMP_FAIL {out}: {exc}")
        tree.close()
        return 2
    tree.close()
    print(f"DUMP_OK {out}")
    print(f"DUMP_BYTES {out.stat().st_size}")
    return 0


def _dump_target(args: list[str]) -> str | None:
    """解析 ``--dump-check-states`` 的可选 PNG 路径（支持空格与 ``=`` 两种写法）。"""
    for pos, arg in enumerate(args):
        if arg == "--dump-check-states":
            nxt = args[pos + 1] if pos + 1 < len(args) else ""
            return nxt if nxt and not nxt.startswith("-") else str(DUMP_CHECK_STATES_DEFAULT)
        if arg.startswith("--dump-check-states="):
            value = arg.split("=", 1)[1]
            return value or str(DUMP_CHECK_STATES_DEFAULT)
    return None
