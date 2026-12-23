#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""后台 Rust 内核调度线程与孤儿线程回收（``gui/main_worker.py``）。

包含 :class:`Worker`、:data:`_ORPHAN_MAIN_WORKERS`、:func:`_close_orphan_session`
与 :func:`_reap_or_orphan_worker`。所有进度/结果均通过 Qt Signal 回传主线程，绝不在工作线程触碰控件。
"""

from __future__ import annotations

import logging

from PySide6.QtCore import QObject, QThread, Signal

try:
    import report_html as report_builder  # type: ignore
    from log_setup import LOGGER_NAME  # type: ignore
except ImportError:
    from gui import report_html as report_builder  # type: ignore
    from gui.log_setup import LOGGER_NAME  # type: ignore

logger = logging.getLogger(LOGGER_NAME)

try:  # pragma: no cover - 取决于是否已 maturin develop
    import fast_blf_core as core  # type: ignore
except Exception:  # noqa: BLE001
    core = None  # type: ignore

KERNEL_MISSING_TEXT = "⚠ Rust 内核未就绪（请先 maturin develop）"

#: 窗口关闭 / 切换文件时若旧 Worker 仍在后台跑，先脱离父对象并保活到这里，等 finished 后自动回收。
_ORPHAN_MAIN_WORKERS: set[QThread] = set()


class Worker(QThread):
    """``mode="scan"`` 调 ``core.scan``；``mode="convert"`` 调 ``core.convert``。"""

    progress = Signal(dict)
    finished_ok = Signal(dict)
    failed = Signal(str)

    def __init__(self, mode: str, config: dict | None = None, blf_paths: list[str] | None = None,
                 dbc_map: dict[int, str] | None = None,
                 initial_keys: list[str] | None = None,
                 report_meta: dict | None = None,
                 report_out_path: str | None = None,
                 parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.mode = mode
        self.config = config or {}
        self.blf_paths = list(blf_paths or [])
        self.dbc_map = dict(dbc_map or {})
        #: Step 18：打开 PlotSession 时首屏激活的信号（最多 3 条，按勾选顺序）。
        self.initial_keys = list(initial_keys or [])
        self.report_meta = dict(report_meta or {})
        self.report_out_path = report_out_path
        #: 内核异常的稳定错误码（如 CACHE_BUDGET_EXCEEDED / CANCELLED），供预览窗口/状态区区分处理。
        self.error_code: str | None = None
        self._cancelled = False
        token_type = getattr(core, "CancelToken", None) if mode == "convert" else None
        self._cancel_token = token_type() if token_type is not None else None

    def cancel(self) -> None:
        """请求取消；转换直接通知内核，旧内核及其他任务保留回调路径。"""
        self._cancelled = True
        if self._cancel_token is not None:
            self._cancel_token.cancel()

    def _progress_bridge(self, payload: dict) -> None:
        """运行在 Rust 工作线程：只允许 emit，禁止触碰任何控件。"""
        if self._cancelled:
            raise RuntimeError("CANCELLED: 用户已取消任务")
        self.progress.emit(dict(payload))

    def run(self) -> None:  # noqa: D401 - QThread 入口
        if core is None:
            self.failed.emit(KERNEL_MISSING_TEXT)
            return
        try:
            if self.mode == "scan":
                report = core.scan(self.blf_paths, self.dbc_map, self._progress_bridge)
            elif self.mode == "parse_dbc":
                if hasattr(core, "parse_dbc"):
                    report = core.parse_dbc(self.dbc_map)
                else:
                    report = core.scan([], self.dbc_map, None)
            elif self.mode == "series":
                # Step 16：画图数据只走 series_for_plot（内核侧抽稀），GUI 不解码 BLF。
                report = core.series_for_plot(self.config)
            elif self.mode == "export_html":
                self.progress.emit({"message": "正在抽稀采样数据…"})
                series_report = core.series_for_plot(self.config)
                if self._cancelled:
                    raise RuntimeError("CANCELLED: 用户已取消任务")
                if not isinstance(series_report, dict) or not series_report.get("ok"):
                    raise RuntimeError("取数失败：内核返回 ok=False")
                self.progress.emit({"message": "正在渲染离线 HTML 报告…"})
                out_path = self.report_out_path or report_builder.default_report_name()
                report = report_builder.generate_report(series_report, self.report_meta, out_path)
            elif self.mode == "session":
                report = self._open_plot_session()
            else:
                config = self.config
                paths = config.get("blf_paths") or []
                if self.mode == "convert" and len(paths) == 1 and str(paths[0]).lower().endswith(".blf"):
                    config = {**config, "gui_decode_milestones": True}
                if self._cancel_token is not None:
                    config = {**config, "cancel_token": self._cancel_token}
                report = core.convert(config, self._progress_bridge)
        except BaseException as exc:  # noqa: BLE001 - pyo3 PanicException 是 BaseException 子类
            # Step 22：``pyo3_runtime.PanicException`` 不走 ``Exception``，必须抓 BaseException，
            # 否则 QThread 里 panic 会静默吞掉（窗口化下连 stderr 都没有）。先落盘再按原路径上报。
            text = str(exc)
            if self._cancelled or "CANCELLED" in text or "用户已取消" in text:
                self.error_code = "CANCELLED"
                logger.info("worker cancelled mode=%s", self.mode)
                self.failed.emit("已取消任务")
                return
            self.error_code = next((code for code in (
                "CACHE_BUDGET_EXCEEDED", "BAD_CONFIG", "EMPTY_RESULT", "DISK_FULL",
                "BLF_OPEN", "BLF_PARSE", "DBC_PARSE") if code in text), None)
            logger.exception("worker failed mode=%s code=%s", self.mode, self.error_code)
            self.failed.emit(f"{type(exc).__name__}: {text}")
            return
        if isinstance(report, dict):
            self.finished_ok.emit(report)
        else:
            self.failed.emit(f"内核返回了非预期类型：{type(report).__name__}")

    def _open_plot_session(self) -> dict:
        """Step 18：在 Worker 线程里打开 PlotSession，带确定进度 + 首屏预激活。

        返回给主线程的 dict 里直接携带 PlotSession 对象；**所有** ``view()`` 都由
        预览窗口在窗口变化时调用，Worker 这里只做 open / add_signals / stats。
        """
        session = core.open_plot_session(self.config, self._progress_bridge)
        try:
            if self._cancelled:
                raise RuntimeError("CANCELLED: 用户已取消任务")
            time_format = str(self.config.get("time_format") or "relative_s")
            # 使用 O(1) 轻量 time_bounds 探测 absolute 与 unix_s，避免对 2 万信号 DBC 重复 4 次序列化 info()。
            has_tb = hasattr(session, "time_bounds")
            if time_format == "absolute":
                abs_info = session.time_bounds() if has_tb else session.info()
            else:
                session.set_time_format("absolute")
                abs_info = session.time_bounds() if has_tb else session.info()
            if time_format == "unix_s":
                raw_info = abs_info if time_format == "absolute" else (session.time_bounds() if has_tb else session.info())
            else:
                session.set_time_format("unix_s")
                raw_info = session.time_bounds() if has_tb else session.info()
            session.set_time_format(time_format)
            raw_min = float(raw_info.get("t_min") or 0.0)
            raw_max = float(raw_info.get("t_max") or (raw_min + 1.0))
            raw_keys = [str(key) for key in self.initial_keys if key]
            # 外部台架信号（ext/…）只有主线程把 external_sources 同步进会话后才存在；
            # Worker 打开会话的这一刻它们还不在 Rust 会话里，直接 add_signals/stats 会
            # BAD_CONFIG 未知信号 key。主线程会在 _open_preview_session 里同步后再续上。
            keys = [k for k in raw_keys if not k.startswith("ext/")]
            if not raw_keys:
                info_init = session.info()
                keys = [str(item.get("key")) for item in (info_init.get("signals") or [])
                        if item.get("cached")][:3]
            if self._cancelled:
                raise RuntimeError("CANCELLED: 用户已取消任务")
            if keys:
                self.progress.emit({
                    "phase": 3,
                    "stage": "pyramid",
                    "done": 0,
                    "total": len(keys),
                    "message": f"正在建立曲线索引（{len(keys)} 条信号）…",
                })
                session.add_signals(keys)
                self.progress.emit({
                    "phase": 3,
                    "stage": "pyramid",
                    "done": len(keys),
                    "total": len(keys),
                    "message": "曲线索引就绪",
                })
            if self._cancelled:
                raise RuntimeError("CANCELLED: 用户已取消任务")
            stats = session.stats(keys) if keys else []
            # 优先使用 O(K) 轻量 info_for_keys，避免在 2 万信号 DBC 上持 GIL 全量序列化卡顿 UI
            sel_keys: list[str] = []
            for ch, msgs in (self.config.get("selected") or {}).items():
                if isinstance(msgs, dict):
                    for mname, sigs in msgs.items():
                        for sname in (sigs or []):
                            sel_keys.append(f"ch{ch}/{mname}/{sname}")
            info_keys = list(dict.fromkeys([*keys, *sel_keys]))
            if info_keys and hasattr(session, "info_for_keys"):
                info = session.info_for_keys(info_keys)
            else:
                info = session.info()
            return {
                "session": session,
                "info": info,
                "stats": stats,
                "initial_keys": keys,
                "config": dict(self.config),
                "format_meta": {
                    "raw_min": raw_min,
                    "raw_max": raw_max,
                    "abs_min_str": abs_info.get("t_min_str"),
                    "abs_max_str": abs_info.get("t_max_str"),
                },
            }
        except Exception:
            # 任何失败都必须释放句柄，避免缓存文件句柄泄漏。
            try:
                session.close()
            except Exception:  # noqa: BLE001
                pass
            raise


def _close_orphan_session(report: object) -> None:
    """孤儿 session Worker 延迟结束时立即关闭其 PlotSession 句柄，避免句柄泄漏。"""
    if isinstance(report, dict) and report.get("session") is not None:
        try:
            report["session"].close()
        except Exception:  # noqa: BLE001
            pass


def _reap_or_orphan_worker(worker: QThread | None, wait_ms: int = 3000) -> None:
    """协作取消并在 ``wait_ms`` 内等待线程结束；超时仍在跑则脱离父对象并延后回收。"""
    if worker is None:
        return
    cancel = getattr(worker, "cancel", None)
    if callable(cancel):
        try:
            cancel()
        except Exception:  # noqa: BLE001
            pass
    try:
        running = worker.isRunning()
    except RuntimeError:
        return
    if running:
        worker.wait(max(0, int(wait_ms)))
        try:
            running = worker.isRunning()
        except RuntimeError:
            return
    if not running:
        return
    for sig_name in ("progress", "finished_ok", "failed", "finished"):
        sig = getattr(worker, sig_name, None)
        if sig is not None:
            try:
                sig.disconnect()
            except (RuntimeError, TypeError):
                pass
    finished_ok = getattr(worker, "finished_ok", None)
    if finished_ok is not None:
        try:
            finished_ok.connect(_close_orphan_session)
        except (RuntimeError, TypeError):
            pass
    try:
        worker.setParent(None)
    except RuntimeError:
        return
    _ORPHAN_MAIN_WORKERS.add(worker)

    def _cleanup_orphan(w: QThread = worker) -> None:
        _ORPHAN_MAIN_WORKERS.discard(w)
        try:
            w.deleteLater()
        except RuntimeError:
            pass

    try:
        worker.finished.connect(_cleanup_orphan)
        if not worker.isRunning():
            _cleanup_orphan()
    except RuntimeError:
        _ORPHAN_MAIN_WORKERS.discard(worker)
