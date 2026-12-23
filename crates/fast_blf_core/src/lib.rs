//! fast_blf_core —— Fast BLF Converter 的 Rust/PyO3 内核。
//!
//! Step 1：`error`（稳定错误模型）与 `bit_slice`（Intel/Motorola 跨字节位运算）。
//! Step 2a：`decoder`（DBC 解码计划 + BLF 只读扫描）与 Python 侧 `scan`。
//! Step 2b 会继续追加 `exporter` / `convert`（签名见 docs/INTERFACE.md）。
//!
//! 注意：本 crate 的 `extension-module` 是可选 feature，`cargo test` 不启用它。

use std::collections::{BTreeMap, BTreeSet, HashMap};
use std::panic::{catch_unwind, AssertUnwindSafe};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, AtomicU8, AtomicU64, Ordering};
use std::sync::{Arc, Mutex, OnceLock, RwLock};
use std::time::{Duration, Instant};

use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};
use rayon::prelude::*;

mod bit_slice;
pub mod computed;
mod dbc_norm;
mod decoder;
mod error;
mod excel_time_format;
mod exporter;
pub mod external_merge;
pub mod external_preview;
mod external_standalone;
pub mod external_table;
mod external_xls;
mod fast_blf;
pub mod frame_cache;
pub mod mdf3;
pub mod mdf4;
pub mod plot_session;
mod series;
pub mod v2_expr;

use decoder::progress::Dispatch;

pub use bit_slice::{decode_physical, extract_bits, ByteOrder};
pub use dbc_norm::{normalize_dbc_bytes, NormOutcome};
pub use decoder::{
    decode_signal_bytes, process_file, read_file_timing, sanitize_identifier, scan_file, table_name,
    DecodePlan, FileScan, FileStat, FileTiming, GlobalMin, MessagePlan, Progress, Selection,
    ShardRef, ShardSink, SignalPlan, TableKey, TableShards, WallClock, BAD_TIME_HEADER,
};
pub use frame_cache::{
    read_record_at, read_timestamp_at, CacheMeta, CacheOpen, CacheOptions, CachedMessageMeta,
    CachedRecord, CACHE_BUDGET_EXCEEDED, CACHE_FORMAT_VERSION, CLASSIC_STRIDE, FD_STRIDE,
};
pub use plot_session::PlotSession;
pub use error::{
    CoreError, BAD_CONFIG, BLF_OPEN, BLF_PARSE, DBC_PARSE, DISK_FULL, EMPTY_RESULT, EXPORT_FAILED,
    EXPORT_INTERNAL, NO_DBC_FOR_CHANNEL,
};
pub use exporter::{
    catch_export_panic, export, export_with_runtime, materialize_computed_shards, EnumLookup,
    EnumTables, ExportFormat, ExportOptions, ExportPanicContext, ExportReport, ExportRuntime,
    FillPolicy, TableResult, TimeFormat,
};

// ---------------------------------------------------------------------------
// 导出日志 / panic 钩子
// ---------------------------------------------------------------------------

/// 运行期可更新的 panic 日志路径（RwLock 支持多次任务切换日志路径）。
static PANIC_LOG_PATH: OnceLock<RwLock<Option<String>>> = OnceLock::new();
/// 全局 panic hook 只装一次，避免多次 import / 多次 convert 叠加。
static PANIC_HOOK_INSTALLED: OnceLock<()> = OnceLock::new();

fn panic_log_slot() -> &'static RwLock<Option<String>> {
    PANIC_LOG_PATH.get_or_init(|| RwLock::new(None))
}

fn current_panic_log_path() -> Option<String> {
    panic_log_slot().read().ok().and_then(|g| g.clone())
}

/// 追加一行带 ISO8601 时间戳的日志；任何 I/O 失败都静默忽略（日志不能反过来搞崩导出）。
pub(crate) fn append_log_line(path: &Path, message: &str) {
    use std::io::Write;
    let line = format!(
        "[{}] {message}\n",
        chrono::Utc::now().format("%Y-%m-%dT%H:%M:%S%.3fZ")
    );
    if let Ok(mut file) = std::fs::OpenOptions::new()
        .create(true)
        .append(true)
        .open(path)
    {
        let _ = file.write_all(line.as_bytes());
        let _ = file.flush();
    }
}

/// 向已配置的 `gui.log` 写入一条性能诊断记录（未配置路径时零开销静默跳过）。
pub(crate) fn log_perf_line(message: &str) {
    if let Some(path) = current_panic_log_path() {
        append_log_line(Path::new(&path), message);
    }
}

/// 记录 `log_path`（每次调用刷新最新路径）并安装全局 panic hook（只安装一次）。
fn configure_export_log(log_path: Option<&str>) {
    if let Some(path) = log_path {
        if !path.is_empty() {
            if let Ok(mut guard) = panic_log_slot().write() {
                *guard = Some(path.to_string());
            }
        }
    }
    if PANIC_HOOK_INSTALLED.set(()).is_err() {
        return;
    }
    let previous = std::panic::take_hook();
    std::panic::set_hook(Box::new(move |info| {
        if let Some(path) = current_panic_log_path() {
            let thread = std::thread::current()
                .name()
                .unwrap_or("<unnamed>")
                .to_string();
            let (file, line, column) = info
                .location()
                .map(|location| {
                    (
                        location.file().to_string(),
                        location.line().to_string(),
                        location.column().to_string(),
                    )
                })
                .unwrap_or_else(|| ("<unknown>".to_string(), "0".to_string(), "0".to_string()));
            let message = panic_payload_text(info.payload());
            append_log_line(
                Path::new(&path),
                &format!(
                    "panic thread={thread} location={file}:{line}:{column} \
                     file={file} line={line} message={message}"
                ),
            );
        }
        previous(info);
    }));
}

/// 从 panic payload 取出可读文本（截断到 500 字符，避免日志爆量）。
fn panic_payload_text(payload: &(dyn std::any::Any + Send)) -> String {
    let raw = if let Some(text) = payload.downcast_ref::<&str>() {
        (*text).to_string()
    } else if let Some(text) = payload.downcast_ref::<String>() {
        text.clone()
    } else {
        "(非字符串 panic payload)".to_string()
    };
    const MAX_CHARS: usize = 500;
    if raw.chars().count() > MAX_CHARS {
        raw.chars().take(MAX_CHARS).collect::<String>() + "…（已截断）"
    } else {
        raw
    }
}

// Python 侧异常类名必须是 `CoreError`（见 INTERFACE.md §4），但 Rust 结构体已占用该名字，
// 故 PyO3 异常类型取名 `CoreErrorPy`，注册时用字符串 "CoreError" 暴露给 Python。
pyo3::create_exception!(fast_blf_core, CoreErrorPy, pyo3::exceptions::PyException);

impl From<CoreError> for PyErr {
    fn from(err: CoreError) -> Self {
        // 与 CoreError 的 Display 保持一致，保证 str(e) == "{code}: {message}"。
        CoreErrorPy::new_err(format!("{}: {}", err.code, err.message))
    }
}

/// 相邻两次 Python 进度回调的最小间隔（INTERFACE §2）。
pub const PROGRESS_THROTTLE: Duration = Duration::from_millis(50);

/// 进度回调节流器：热路径（含 rayon 工作线程）产生的 [`Progress`] 经此统一转发给 Python。
///
/// * 相邻两次真正转发间隔 ≥ [`PROGRESS_THROTTLE`]，窗口内的事件直接丢弃（不排队）。
/// * 每次转发都用 [`Python::attach`] 取 GIL；GIL 天然串行化，故允许来自工作线程。
/// * 回调抛出的异常被吞掉并记入 `warnings`，绝不中断任务。
/// * phase 1 的 `done/total` 由 `process_file`/`scan_file` 以「本文件」维度给出
///   （`0/1` → `1/1`）；本类型把它映射成「已完成文件数 / 文件总数」，让 GUI 能显示 `3/8`。
/// * 两个例外保证 GUI 一定能看到"开始"和"100%"：phase 切换时打开闸门、最后一个文件
///   完成时无条件转发一次。
pub struct ProgressThrottle {
    callback: Option<Py<PyAny>>,
    /// 上次真正转发的时间；`None` 表示尚未转发过（首个事件必放行）。
    last_emit: Mutex<Option<Instant>>,
    /// 上次转发所属的 phase；phase 切换时打开闸门，保证每个阶段都有首个事件。
    last_phase: AtomicU8,
    /// 回调异常等非致命告警，任务结束后并入 `warnings`。
    warnings: Mutex<Vec<String>>,
    /// 解码与导出共用的取消标志；可由任务 token 或进度回调置位。
    cancel: Arc<AtomicBool>,
    /// 已完成的文件数（phase 1）。
    files_done: AtomicU64,
    /// phase 1 已发给 Python 的最大 done（防止多线程竞争 GIL 造成回调 done 倒退）。
    max_dispatched_p1: AtomicU64,
    /// 文件总数（phase 1）。
    files_total: u64,
    /// 已读取的磁盘总字节数（用于单大文件 / 多大文件平滑百分比进度）。
    bytes_done: AtomicU64,
    /// 输入 BLF 文件总字节数（0 表示不携带字节维度）。
    bytes_total: u64,
}

impl ProgressThrottle {
    /// 新建节流器；`files_total` 为本次任务的文件总数（phase 1 的 `total`）。
    pub fn new(callback: Option<Py<PyAny>>, files_total: u64) -> Self {
        Self::with_total_bytes(callback, files_total, 0)
    }

    /// 新建支持字节级进度的节流器。
    pub fn with_total_bytes(
        callback: Option<Py<PyAny>>,
        files_total: u64,
        bytes_total: u64,
    ) -> Self {
        Self::with_cancel_flag(
            callback,
            files_total,
            bytes_total,
            Arc::new(AtomicBool::new(false)),
        )
    }

    fn with_cancel_flag(
        callback: Option<Py<PyAny>>,
        files_total: u64,
        bytes_total: u64,
        cancel: Arc<AtomicBool>,
    ) -> Self {
        Self {
            callback,
            last_emit: Mutex::new(None),
            last_phase: AtomicU8::new(0),
            warnings: Mutex::new(Vec::new()),
            cancel,
            files_done: AtomicU64::new(0),
            max_dispatched_p1: AtomicU64::new(0),
            files_total,
            bytes_done: AtomicU64::new(0),
            bytes_total,
        }
    }

    /// 累加已读取的磁盘字节增量。
    pub fn add_bytes(&self, delta: u64) {
        if delta > 0 {
            self.bytes_done.fetch_add(delta, Ordering::Relaxed);
        }
    }

    /// 推送渐进式流式预览快照（不阻塞缓存落盘，供 GUI 边加载边出图）。
    pub fn emit_partial_preview(
        &self,
        snap: frame_cache::PartialPreviewSnapshot,
        time_format: TimeFormat,
    ) {
        let Some(callback) = self.callback.as_ref() else {
            return;
        };
        let bytes_done_val = if self.bytes_total > 0 {
            self.bytes_done.load(Ordering::Relaxed).min(self.bytes_total)
        } else {
            0
        };
        let done_files = self.files_done.load(Ordering::Relaxed);
        let t0_raw = snap.t_min;
        let t1_raw = snap.t_max;
        let convert_t = |raw: f64| -> f64 {
            match time_format {
                TimeFormat::RelativeS => raw - t0_raw,
                TimeFormat::RelativeMs => (raw - t0_raw) * 1000.0,
                TimeFormat::UnixS => raw,
                TimeFormat::Absolute => raw - t0_raw,
            }
        };
        let t_min_out = convert_t(t0_raw);
        let t_max_out = convert_t(t1_raw);
        let t_min_str: Option<String> = snap.abs_min_micros.and_then(|us| {
            let secs = us.div_euclid(1_000_000);
            let sub_us = us.rem_euclid(1_000_000) as u32;
            chrono::DateTime::from_timestamp(secs, sub_us * 1000)
                .map(|dt| dt.format("%Y-%m-%d %H:%M:%S%.6f").to_string())
        });

        let called = Python::attach(|py| -> PyResult<()> {
            let event = PyDict::new(py);
            event.set_item("phase", 1u8)?;
            event.set_item("stage", "preview_chunk")?;
            event.set_item("done", done_files)?;
            event.set_item("total", self.files_total)?;
            event.set_item("bytes_done", bytes_done_val)?;
            event.set_item("bytes_total", self.bytes_total)?;

            let pv = PyDict::new(py);
            pv.set_item("t_min", t_min_out)?;
            pv.set_item("t_max", t_max_out)?;
            pv.set_item("raw_min", t0_raw)?;
            pv.set_item("raw_max", t1_raw)?;
            pv.set_item("t_min_str", t_min_str.as_deref())?;
            pv.set_item("t_max_str", py.None())?;
            let series_list = PyList::empty(py);
            for s in &snap.series {
                let sd = PyDict::new(py);
                sd.set_item("key", &s.key)?;
                sd.set_item("channel", s.channel)?;
                sd.set_item("frame_id", s.frame_id)?;
                sd.set_item("message", &s.message)?;
                sd.set_item("signal", &s.signal)?;
                sd.set_item("unit", &s.unit)?;
                if let Some(signal) = &s.enum_signal {
                    set_enum_values(py, &sd, &signal.enum_values)?;
                    sd.set_item("factor", signal.factor)?;
                    sd.set_item("offset", signal.offset)?;
                }
                let t_vec: Vec<f64> = s.t.iter().map(|&v| convert_t(v)).collect();
                sd.set_item("t", t_vec)?;
                sd.set_item("min", &s.min)?;
                sd.set_item("max", &s.max)?;
                sd.set_item("mean", &s.mean)?;
                series_list.append(sd)?;
            }
            pv.set_item("series", series_list)?;
            event.set_item("partial_preview", pv)?;
            callback.call1(py, (event,))?;
            Ok(())
        });
        if let Err(err) = called {
            let message = format!("渐进预览回调异常（已忽略）：{err}");
            let lowered = message.to_ascii_lowercase();
            if lowered.contains("cancel") || message.contains("取消") {
                self.cancel.store(true, Ordering::SeqCst);
            }
        }
    }

    /// 取消标志（共享给 exporter，在 phase 2 行块边界检查）。
    pub fn cancel_flag(&self) -> Arc<AtomicBool> {
        Arc::clone(&self.cancel)
    }

    /// 解码/扫描热路径事件：先做文件维度映射，再按 50ms 节流。
    ///
    /// 返回值表示事件是否被转发（`false` = 被丢弃）。即使被丢弃，文件完成计数仍会推进，
    /// 避免全局进度因节流而丢步；**每个文件的完成事件都无条件转发**（不再只有最后一个），
    /// 保证 GUI 能看到 `1/N、2/N …` 每一级台阶；帧级事件仍走 50ms 节流。
    pub fn emit_decode(&self, payload: Progress) -> bool {
        self.emit_decode_with_dispatch(payload, Dispatch::Timed)
    }

    fn emit_decode_with_dispatch(&self, payload: Progress, dispatch: Dispatch) -> bool {
        // 在映射（会推进 files_done）之前判断：本事件是否为「单个文件完成」。
        let is_file_complete =
            payload.phase == 1 && payload.total > 0 && payload.done >= payload.total;
        let mapped = self.map_file_dimension(payload);
        if is_file_complete || dispatch == Dispatch::Milestone {
            self.force(mapped);
            return true;
        }
        self.emit(mapped)
    }

    /// phase 2（合并/导出）事件：只做节流，`done/total` 已是步数。
    pub fn emit(&self, payload: Progress) -> bool {
        if !self.open_gate(payload.phase) {
            return false;
        }
        self.dispatch(&payload);
        true
    }

    /// 取走回调异常告警（供 `convert` 汇总进返回值）。
    pub fn take_warnings(&self) -> Vec<String> {
        std::mem::take(
            &mut *self
                .warnings
                .lock()
                .unwrap_or_else(|poison| poison.into_inner()),
        )
    }

    /// 把「本文件完成」映射成「全局已完成文件数 / 文件总数」。
    fn map_file_dimension(&self, mut payload: Progress) -> Progress {
        if payload.phase != 1 {
            return payload;
        }
        // process_file/scan_file 用 total=1、done=0/1 表示单个文件是否完成。
        if payload.total > 0 && payload.done >= payload.total {
            let done = self.files_done.fetch_add(1, Ordering::SeqCst) + 1;
            payload.done = done;
        } else {
            payload.done = self.files_done.load(Ordering::SeqCst);
        }
        if self.files_total > 0 {
            payload.total = self.files_total;
        }
        payload
    }

    /// 时间闸门：同 phase 内距上次转发不足 50ms 时返回 `false`（事件丢弃）。
    /// phase 切换时无条件打开闸门，保证每个阶段的首个事件都能到达 GUI。
    fn open_gate(&self, phase: u8) -> bool {
        let mut last = self
            .last_emit
            .lock()
            .unwrap_or_else(|poison| poison.into_inner());
        let previous_phase = self.last_phase.swap(phase, Ordering::SeqCst);
        let too_soon = previous_phase == phase
            && last
                .map(|previous| previous.elapsed() < PROGRESS_THROTTLE)
                .unwrap_or(false);
        if too_soon {
            return false;
        }
        *last = Some(Instant::now());
        true
    }

    /// 无条件转发一次（文件完成或单 BLF 的解码里程碑）。
    fn force(&self, payload: Progress) {
        self.dispatch(&payload);
        self.last_phase.store(payload.phase, Ordering::SeqCst);
        *self
            .last_emit
            .lock()
            .unwrap_or_else(|poison| poison.into_inner()) = Some(Instant::now());
    }

    /// 真正调用 Python 回调（未提供回调时静默跳过）；异常吞掉记 warnings。
    fn dispatch(&self, payload: &Progress) {
        let Some(callback) = self.callback.as_ref() else {
            return;
        };
        let done_val = if payload.phase == 1 {
            self.max_dispatched_p1
                .fetch_max(payload.done, Ordering::SeqCst)
                .max(payload.done)
        } else {
            payload.done
        };
        let bytes_done_val = if self.bytes_total > 0 {
            self.bytes_done
                .load(Ordering::Relaxed)
                .min(self.bytes_total)
        } else {
            0
        };
        let called = Python::attach(|py| -> PyResult<()> {
            let event = PyDict::new(py);
            event.set_item("phase", payload.phase)?;
            event.set_item("stage", &payload.stage)?;
            event.set_item("done", done_val)?;
            event.set_item("total", payload.total)?;
            event.set_item("file", payload.file.as_deref())?;
            event.set_item("frames_done", payload.frames_done)?;
            event.set_item("message", &payload.message)?;
            if self.bytes_total > 0 {
                event.set_item("bytes_done", bytes_done_val)?;
                event.set_item("bytes_total", self.bytes_total)?;
            }
            callback.call1(py, (event,))?;
            Ok(())
        });
        if let Err(err) = called {
            let message = format!("进度回调异常（已忽略）：{err}");
            let lowered = message.to_ascii_lowercase();
            if lowered.contains("cancel") || message.contains("取消") {
                // 用户取消：置位 AtomicBool，phase 2 在行块边界中止并返回"已取消"。
                self.cancel.store(true, Ordering::SeqCst);
            }
            self.warnings
                .lock()
                .unwrap_or_else(|poison| poison.into_inner())
                .push(message);
        }
    }
}

/// 返回内核版本号（来自 Cargo.toml 的 CARGO_PKG_VERSION）。
#[pyfunction]
fn version() -> &'static str {
    env!("CARGO_PKG_VERSION")
}

/// scan 输出前的中间结构：一条待列出的报文及其观测值。
///
/// * `plan` 命中 DBC 计划时为 `Some`（带信号列表与 DBC 名），未绑 DBC 的观测报文为 `None`；
/// * 完全没有帧观测（`blf_paths == []` 等）时，`frame_count=0` / `cycle_ms=None` / `is_fd=false`。
struct ScanMessage<'a> {
    id: u32,
    frame_count: u64,
    cycle_ms: Option<f64>,
    is_fd: bool,
    plan: Option<&'a MessagePlan>,
}

/// 只读扫描：给 GUI 建三级信号树（契约见 `docs/INTERFACE.md` §1）。
///
/// 返回结构严格为 `{"files": [...], "channels": {...}}`；单个文件失败或某个通道的 DBC
/// 解析失败都只落到对应条目的 `error` / `dbc_error`，绝不抛异常中断整批任务。
#[pyfunction]
#[pyo3(signature = (blf_paths, dbc_by_channel, progress_cb=None))]
pub fn scan<'py>(
    py: Python<'py>,
    blf_paths: Vec<String>,
    dbc_by_channel: HashMap<u32, String>,
    progress_cb: Option<Py<PyAny>>,
) -> PyResult<Bound<'py, PyDict>> {
    // 通道 → DBC 路径；key 已经是 1-based，之后全程 1-based。
    let mut dbc_map: BTreeMap<u32, PathBuf> = BTreeMap::new();
    for (channel, path) in &dbc_by_channel {
        dbc_map.insert(*channel, PathBuf::from(path));
    }

    let paths: Vec<PathBuf> = blf_paths.iter().map(PathBuf::from).collect();
    let total_bytes: u64 = paths
        .iter()
        .map(|p| std::fs::metadata(p).map(|m| m.len()).unwrap_or(0))
        .sum();
    // 热路径回调统一走节流器：允许来自 rayon 工作线程，GIL 天然串行化。
    let throttle = Arc::new(ProgressThrottle::with_total_bytes(
        progress_cb,
        paths.len() as u64,
        total_bytes,
    ));
    let cancel_flag = throttle.cancel_flag();
    let parallel_containers = paths.len() < rayon::current_num_threads().max(2);
    // DBC 解析与 BLF / INCA .dat 扫描全程 detach，绝不持有 GIL 阻塞 Qt 主线程或并行 DBC 解析线程。
    let (plan, dbc_errors, dbc_notes, scans, mdf_files): (
        DecodePlan,
        BTreeMap<u32, CoreError>,
        BTreeMap<u32, Vec<String>>,
        Vec<FileScan>,
        Vec<mdf3::Mdf3File>,
    ) = py.detach(|| {
        let (plan, dbc_errors, dbc_notes) =
            DecodePlan::build_lenient(&dbc_map, &Selection::default());
        let results: Vec<(FileScan, Option<mdf3::Mdf3File>)> = paths
            .par_iter()
            .map(|path| {
                let throttle = Arc::clone(&throttle);
                let throttle_bytes = Arc::clone(&throttle);
                let cancel_flag = Arc::clone(&cancel_flag);
                let emit = move |payload: Progress| {
                    throttle.emit_decode(payload);
                };
                let on_bytes = move |delta: u64| {
                    throttle_bytes.add_bytes(delta);
                };
                if mdf3::is_mdf3_path(path) {
                    let size = std::fs::metadata(path).map(|m| m.len()).unwrap_or(0);
                    let fname = path
                        .file_name()
                        .map(|s| s.to_string_lossy().to_string())
                        .unwrap_or_else(|| path.to_string_lossy().to_string());
                    emit(Progress {
                        phase: 1,
                        stage: "scan".to_string(),
                        done: 0,
                        total: 1,
                        file: Some(fname.clone()),
                        frames_done: 0,
                        message: format!("扫描 DAT/MDF {fname}"),
                    });
                    let out = match catch_unwind(AssertUnwindSafe(|| mdf3::Mdf3File::open(path))) {
                        Ok(Ok(mdf)) => {
                            let frames: u64 = mdf.groups.iter().map(|g| g.num_records).sum();
                            on_bytes(size);
                            emit(Progress {
                                phase: 1,
                                stage: "scan".to_string(),
                                done: 1,
                                total: 1,
                                file: Some(fname.clone()),
                                frames_done: frames,
                                message: format!("完成 {fname}"),
                            });
                            let mdf_start = mdf.start_epoch;
                            (
                                FileScan {
                                    path: path.to_string_lossy().to_string(),
                                    size,
                                    ok: true,
                                    error: None,
                                    start_epoch: mdf_start.is_finite().then_some(mdf_start),
                                    t_min: mdf_start.is_finite().then_some(mdf_start),
                                    t_max: None,
                                    ..Default::default()
                                },
                                Some(mdf),
                            )
                        }
                        Ok(Err(err)) => {
                            on_bytes(size);
                            emit(Progress {
                                phase: 1,
                                stage: "scan".to_string(),
                                done: 1,
                                total: 1,
                                file: Some(fname),
                                frames_done: 0,
                                message: format!("扫描失败：{}", err.message),
                            });
                            (
                                FileScan {
                                    path: path.to_string_lossy().to_string(),
                                    size,
                                    ok: false,
                                    error: Some(err.to_string()),
                                    ..Default::default()
                                },
                                None,
                            )
                        }
                        Err(payload) => (
                            FileScan {
                                path: path.to_string_lossy().to_string(),
                                size,
                                ok: false,
                                error: Some(
                                    CoreError::export_internal(format!(
                                        "扫描 DAT/MDF 阶段内部异常：{}",
                                        panic_payload_text(payload.as_ref())
                                    ))
                                    .to_string(),
                                ),
                                ..Default::default()
                            },
                            None,
                        ),
                    };
                    return out;
                }
                let scan_res = match catch_unwind(AssertUnwindSafe(|| {
                    decoder::scan_file_cancellable_with_bytes(
                        path,
                        &plan,
                        &cancel_flag,
                        &emit,
                        &on_bytes,
                        parallel_containers,
                    )
                })) {
                    Ok(res) => res,
                    Err(payload) => FileScan {
                        path: path.to_string_lossy().to_string(),
                        size: std::fs::metadata(path).map(|m| m.len()).unwrap_or(0),
                        ok: false,
                        error: Some(
                            CoreError::export_internal(format!(
                                "扫描阶段内部异常：{}",
                                panic_payload_text(payload.as_ref())
                            ))
                            .to_string(),
                        ),
                        ..Default::default()
                    },
                };
                (scan_res, None)
            })
            .collect();
        let mut scans = Vec::with_capacity(results.len());
        let mut mdf_files = Vec::new();
        for (sc, mdf) in results {
            scans.push(sc);
            if let Some(m) = mdf {
                mdf_files.push(m);
            }
        }
        (plan, dbc_errors, dbc_notes, scans, mdf_files)
    });
    if cancel_flag.load(Ordering::Relaxed) {
        return Err(CoreError::cancelled("已取消：用户在扫描阶段取消了任务").into());
    }

    // ---------------- files ----------------
    let out = PyDict::new(py);
    let files_list = PyList::empty(py);
    let mut global_t_min = f64::INFINITY;
    let mut global_t_max = f64::NEG_INFINITY;
    let mut global_start_epoch = f64::INFINITY;
    let mut has_wall_clock = false;
    for file_scan in &scans {
        let file_dict = PyDict::new(py);
        file_dict.set_item("path", &file_scan.path)?;
        file_dict.set_item("size", file_scan.size)?;
        file_dict.set_item("ok", file_scan.ok)?;
        file_dict.set_item("error", file_scan.error.as_deref())?;
        set_optional_number(py, &file_dict, "start_epoch", file_scan.start_epoch)?;
        set_optional_number(py, &file_dict, "t_min", file_scan.t_min)?;
        set_optional_number(py, &file_dict, "t_max", file_scan.t_max)?;
        let dur = match (file_scan.t_min, file_scan.t_max) {
            (Some(lo), Some(hi)) if hi >= lo => Some(hi - lo),
            _ => None,
        };
        set_optional_number(py, &file_dict, "duration_s", dur)?;
        if let Some(se) = file_scan.start_epoch {
            if se.is_finite() && se > 946_684_800.0 {
                has_wall_clock = true;
                global_start_epoch = global_start_epoch.min(se);
            }
        }
        if let Some(lo) = file_scan.t_min {
            if lo.is_finite() {
                global_t_min = global_t_min.min(lo);
            }
        }
        if let Some(hi) = file_scan.t_max {
            if hi.is_finite() {
                global_t_max = global_t_max.max(hi);
            }
        }
        files_list.append(file_dict)?;
    }
    out.set_item("files", files_list)?;
    let tb_dict = PyDict::new(py);
    let tb_min = global_t_min.is_finite().then_some(global_t_min);
    let tb_max = global_t_max.is_finite().then_some(global_t_max);
    let tb_dur = match (tb_min, tb_max) {
        (Some(lo), Some(hi)) if hi >= lo => Some(hi - lo),
        _ => None,
    };
    let tb_start = global_start_epoch.is_finite().then_some(global_start_epoch);
    set_optional_number(py, &tb_dict, "t_min", tb_min)?;
    set_optional_number(py, &tb_dict, "t_max", tb_max)?;
    set_optional_number(py, &tb_dict, "duration_s", tb_dur)?;
    set_optional_number(py, &tb_dict, "start_epoch", tb_start)?;
    tb_dict.set_item("has_wall_clock", has_wall_clock)?;
    out.set_item("time_bounds", tb_dict)?;

    // ---------------- 跨文件聚合 (channel, id) ----------------
    let mut frame_counts: BTreeMap<(u32, u32), u64> = BTreeMap::new();
    let mut frame_is_fd: BTreeMap<(u32, u32), bool> = BTreeMap::new();
    let mut cycles: BTreeMap<(u32, u32), Vec<f64>> = BTreeMap::new();
    for file_scan in &scans {
        for (&key, &count) in &file_scan.frame_counts {
            *frame_counts.entry(key).or_insert(0) += count;
        }
        for (&key, &is_fd) in &file_scan.frame_is_fd {
            *frame_is_fd.entry(key).or_insert(false) |= is_fd;
        }
        for (&key, &cycle) in &file_scan.cycle_estimate {
            cycles.entry(key).or_default().push(cycle);
        }
    }

    // 是否完全没有帧观测：`blf_paths == []`、所有文件都打不开、或 BLF 里 0 帧都算。
    // 此时按已绑 DBC 的计划补全报文列表（frame_count=0 / cycle_ms=None / is_fd=false），
    // 供"还没加 BLF 就先解析 DBC 看信号树"使用（INTERFACE §1）。
    let no_observations = frame_counts.is_empty();

    let mut channel_ids: BTreeSet<u32> = dbc_map.keys().copied().collect();
    for &(channel, _) in frame_counts.keys() {
        channel_ids.insert(channel);
    }

    // ---------------- channels ----------------
    let channels_dict = PyDict::new(py);
    for channel in channel_ids {
        let channel_dict = PyDict::new(py);
        match dbc_map.get(&channel) {
            Some(path) => channel_dict.set_item("dbc", path.to_string_lossy().to_string())?,
            None => channel_dict.set_item("dbc", py.None())?,
        }
        match dbc_errors.get(&channel) {
            Some(err) => channel_dict.set_item("dbc_error", err.to_string())?,
            None => channel_dict.set_item("dbc_error", py.None())?,
        }
        // Step 11：解析成功但被规范化过（去 BOM / GB18030 解码 / 忽略不支持语句）时，
        // 把 notes 拼成一行短文本回传给 GUI；未规范化 → None；解析失败 → None
        // （失败原因连同 notes 已在 `dbc_error` 里）。
        let dbc_note: Option<String> = if dbc_errors.contains_key(&channel) {
            None
        } else {
            dbc_notes
                .get(&channel)
                .filter(|notes| !notes.is_empty())
                .map(|notes| notes.join("；"))
        };
        match dbc_note {
            Some(note) => channel_dict.set_item("dbc_note", note)?,
            None => channel_dict.set_item("dbc_note", py.None())?,
        }

        let messages_list = PyList::empty(py);
        // DBC 解析失败的通道：按要求 `messages` 为空数组，错误只在 dbc_error 里。
        if !dbc_errors.contains_key(&channel) {
            // (id, frame_count, cycle_ms, is_fd, DBC 计划)。
            //
            // * 有帧观测时：只列观测到的 `(channel, id)`（既有语义；frame_counts 是
            //   BTreeMap，过滤后天然按 id 升序）；
            // * 完全没有观测时（含 `blf_paths == []`）：按 DBC 计划列出该通道的全部报文，
            //   frame_count=0 / cycle_ms=None / is_fd=false，绝不因"观测不到帧"而丢报文。
            let mut entries: Vec<ScanMessage<'_>> = Vec::new();
            if no_observations {
                let mut plan_messages: Vec<&MessagePlan> = plan
                    .messages()
                    .filter(|message| message.channel == channel)
                    .collect();
                plan_messages.sort_by_key(|message| message.frame_id);
                for message in plan_messages {
                    entries.push(ScanMessage {
                        id: message.frame_id,
                        frame_count: 0,
                        cycle_ms: None,
                        is_fd: false,
                        plan: Some(message),
                    });
                }
            } else {
                for (&(ch, id), &count) in
                    frame_counts.iter().filter(|((ch, _), _)| *ch == channel)
                {
                    entries.push(ScanMessage {
                        id,
                        frame_count: count,
                        cycle_ms: cycles.get(&(ch, id)).and_then(median_of),
                        is_fd: frame_is_fd.get(&(ch, id)).copied().unwrap_or(false),
                        plan: plan.lookup(ch, id),
                    });
                }
            }

            for entry in entries {
                let message_plan = entry.plan;
                let message_dict = PyDict::new(py);
                let is_extended = (entry.id & (1 << 31)) != 0;
                let masked_id = entry.id & 0x1FFF_FFFF;
                message_dict.set_item("id", entry.id)?;
                message_dict.set_item("id_hex", format!("0x{:X}", masked_id))?;
                message_dict.set_item("is_extended", is_extended)?;
                match message_plan {
                    Some(plan_message) => message_dict.set_item("name", &plan_message.name)?,
                    None => message_dict.set_item("name", format!("ID_0x{:X}", masked_id))?,
                }
                match entry.cycle_ms {
                    Some(cycle_ms) => message_dict.set_item("cycle_ms", cycle_ms)?,
                    None => message_dict.set_item("cycle_ms", py.None())?,
                }
                message_dict.set_item("frame_count", entry.frame_count)?;
                message_dict.set_item("is_fd", entry.is_fd)?;

                let signals_list = PyList::empty(py);
                if let Some(plan_message) = message_plan {
                    for signal in &plan_message.signals {
                        let signal_dict = PyDict::new(py);
                        signal_dict.set_item("name", &signal.name)?;
                        signal_dict.set_item("unit", &signal.unit)?;
                        signal_dict.set_item("bit_len", signal.bit_len)?;
                        signal_dict.set_item("is_signed", signal.is_signed)?;
                        signal_dict.set_item(
                            "byte_order",
                            match signal.order {
                                ByteOrder::Intel => "intel",
                                ByteOrder::Motorola => "motorola",
                            },
                        )?;
                        signal_dict.set_item("factor", signal.factor)?;
                        signal_dict.set_item("offset", signal.offset)?;
                        set_optional_number(py, &signal_dict, "min", signal.min)?;
                        set_optional_number(py, &signal_dict, "max", signal.max)?;
                        set_enum_values(py, &signal_dict, &signal.enum_values)?;
                        set_optional_comment(&signal_dict, signal.comment.as_deref())?;
                        signals_list.append(signal_dict)?;
                    }
                }
                message_dict.set_item("signals", signals_list)?;
                messages_list.append(message_dict)?;
            }
        }
        channel_dict.set_item("messages", messages_list)?;
        channels_dict.set_item(channel.to_string(), channel_dict)?;
    }

    // ---------------- INCA / MDF 3.x (.dat) 虚拟通道 ----------------
    if !mdf_files.is_empty() {
        let mdf_plans = mdf3::build_mdf_message_plans(&mdf_files);
        let mut group_frames: HashMap<String, u64> = HashMap::new();
        let mut group_cycles: HashMap<String, Vec<f64>> = HashMap::new();
        for mdf in &mdf_files {
            for g in &mdf.groups {
                *group_frames.entry(g.group_name.clone()).or_insert(0) += g.num_records;
                if let Some(c) = g.cycle_ms {
                    group_cycles
                        .entry(g.group_name.clone())
                        .or_default()
                        .push(c);
                }
            }
        }
        let earliest_mdf = mdf_files
            .iter()
            .min_by(|a, b| a.start_epoch.total_cmp(&b.start_epoch));
        let start_str = earliest_mdf
            .and_then(|m| m.start_wall.as_ref())
            .map(|w| {
                format!(
                    "{:04}-{:02}-{:02} {:02}:{:02}:{:02}.{:03}",
                    w.year, w.month, w.day, w.hour, w.minute, w.second, w.millis
                )
            });
        let start_src = earliest_mdf.map(|m| m.start_source.label_zh().to_string());
        let mdf_note = match (&start_str, &start_src) {
            (Some(st), Some(src)) => Some(format!("启动时间：{st}（{src}）")),
            _ => None,
        };

        let ch_dict = PyDict::new(py);
        ch_dict.set_item("dbc", py.None())?;
        ch_dict.set_item("dbc_error", py.None())?;
        ch_dict.set_item("dbc_note", mdf_note.as_deref())?;
        ch_dict.set_item("source_type", "mdf")?;
        ch_dict.set_item("start_time", start_str.as_deref())?;
        ch_dict.set_item("start_time_source", start_src.as_deref())?;

        let messages_list = PyList::empty(py);
        for plan_msg in &mdf_plans {
            let msg_dict = PyDict::new(py);
            msg_dict.set_item("id", plan_msg.frame_id)?;
            msg_dict.set_item("id_hex", "MDF")?;
            msg_dict.set_item("is_extended", false)?;
            msg_dict.set_item("name", &plan_msg.name)?;
            let cyc = group_cycles.get(&plan_msg.name).and_then(median_of);
            match cyc {
                Some(v) => msg_dict.set_item("cycle_ms", v)?,
                None => msg_dict.set_item("cycle_ms", py.None())?,
            }
            let fc = group_frames.get(&plan_msg.name).copied().unwrap_or(0);
            msg_dict.set_item("frame_count", fc)?;
            msg_dict.set_item("is_fd", false)?;

            let signals_list = PyList::empty(py);
            for signal in &plan_msg.signals {
                let signal_dict = PyDict::new(py);
                signal_dict.set_item("name", &signal.name)?;
                signal_dict.set_item("unit", &signal.unit)?;
                signal_dict.set_item("bit_len", signal.bit_len)?;
                signal_dict.set_item("is_signed", signal.is_signed)?;
                signal_dict.set_item(
                    "byte_order",
                    match signal.order {
                        ByteOrder::Intel => "intel",
                        ByteOrder::Motorola => "motorola",
                    },
                )?;
                signal_dict.set_item("factor", signal.factor)?;
                signal_dict.set_item("offset", signal.offset)?;
                set_optional_number(py, &signal_dict, "min", signal.min)?;
                set_optional_number(py, &signal_dict, "max", signal.max)?;
                set_enum_values(py, &signal_dict, &signal.enum_values)?;
                set_optional_comment(&signal_dict, signal.comment.as_deref())?;
                signals_list.append(signal_dict)?;
            }
            msg_dict.set_item("signals", signals_list)?;
            messages_list.append(msg_dict)?;
        }
        ch_dict.set_item("messages", messages_list)?;
        channels_dict.set_item(mdf3::MDF_VIRTUAL_CHANNEL.to_string(), ch_dict)?;
    }
    out.set_item("channels", channels_dict)?;

    Ok(out)
}

/// 仅解析 DBC（不读任何 BLF、不占用 Rayon 全局池、全程释放 GIL）。
///
/// 返回结构为 `{"channels": {...}}`，与 `scan([], dbc_by_channel)` 的 `channels` 字段完全一致，
/// 供 GUI 在 BLF 扫描进行中也能真正并发解析全部或单个通道的 DBC。
#[pyfunction]
pub fn parse_dbc<'py>(
    py: Python<'py>,
    dbc_by_channel: HashMap<u32, String>,
) -> PyResult<Bound<'py, PyDict>> {
    let mut dbc_map: BTreeMap<u32, PathBuf> = BTreeMap::new();
    for (channel, path) in &dbc_by_channel {
        dbc_map.insert(*channel, PathBuf::from(path));
    }
    let (plan, dbc_errors, dbc_notes) = py.detach(|| {
        DecodePlan::build_lenient(&dbc_map, &Selection::default())
    });

    let out = PyDict::new(py);
    let channels_dict = PyDict::new(py);
    for (&channel, path) in &dbc_map {
        let channel_dict = PyDict::new(py);
        channel_dict.set_item("dbc", path.to_string_lossy().to_string())?;
        match dbc_errors.get(&channel) {
            Some(err) => channel_dict.set_item("dbc_error", err.to_string())?,
            None => channel_dict.set_item("dbc_error", py.None())?,
        }
        let dbc_note: Option<String> = if dbc_errors.contains_key(&channel) {
            None
        } else {
            dbc_notes
                .get(&channel)
                .filter(|notes| !notes.is_empty())
                .map(|notes| notes.join("；"))
        };
        match dbc_note {
            Some(note) => channel_dict.set_item("dbc_note", note)?,
            None => channel_dict.set_item("dbc_note", py.None())?,
        }

        let messages_list = PyList::empty(py);
        if !dbc_errors.contains_key(&channel) {
            let mut plan_messages: Vec<&MessagePlan> = plan
                .messages()
                .filter(|message| message.channel == channel)
                .collect();
            plan_messages.sort_by_key(|message| message.frame_id);
            for message in plan_messages {
                let message_dict = PyDict::new(py);
                let is_extended = (message.frame_id & (1 << 31)) != 0;
                let masked_id = message.frame_id & 0x1FFF_FFFF;
                message_dict.set_item("id", message.frame_id)?;
                message_dict.set_item("id_hex", format!("0x{:X}", masked_id))?;
                message_dict.set_item("is_extended", is_extended)?;
                message_dict.set_item("name", &message.name)?;
                message_dict.set_item("cycle_ms", py.None())?;
                message_dict.set_item("frame_count", 0u64)?;
                message_dict.set_item("is_fd", message.is_fd)?;

                let signals_list = PyList::empty(py);
                for signal in &message.signals {
                    let signal_dict = PyDict::new(py);
                    signal_dict.set_item("name", &signal.name)?;
                    signal_dict.set_item("unit", &signal.unit)?;
                    signal_dict.set_item("bit_len", signal.bit_len)?;
                    signal_dict.set_item("is_signed", signal.is_signed)?;
                    signal_dict.set_item(
                        "byte_order",
                        match signal.order {
                            ByteOrder::Intel => "intel",
                            ByteOrder::Motorola => "motorola",
                        },
                    )?;
                    signal_dict.set_item("factor", signal.factor)?;
                    signal_dict.set_item("offset", signal.offset)?;
                    set_optional_number(py, &signal_dict, "min", signal.min)?;
                    set_optional_number(py, &signal_dict, "max", signal.max)?;
                    set_enum_values(py, &signal_dict, &signal.enum_values)?;
                    set_optional_comment(&signal_dict, signal.comment.as_deref())?;
                    signals_list.append(signal_dict)?;
                }
                message_dict.set_item("signals", signals_list)?;
                messages_list.append(message_dict)?;
            }
        }
        channel_dict.set_item("messages", messages_list)?;
        channels_dict.set_item(channel.to_string(), channel_dict)?;
    }
    out.set_item("channels", channels_dict)?;
    Ok(out)
}

/// 把 `Option<f64>` 写入 dict：`Some` → float，`None` → Python `None`。
fn set_optional_number(
    py: Python<'_>,
    dict: &Bound<'_, PyDict>,
    key: &str,
    value: Option<f64>,
) -> PyResult<()> {
    match value {
        Some(number) if number.is_finite() => dict.set_item(key, number),
        _ => dict.set_item(key, py.None()),
    }
}

/// 当信号包含 DBC `CM_ SG_` 注释时将其写入 `comment`。
fn set_optional_comment(
    dict: &Bound<'_, PyDict>,
    comment: Option<&str>,
) -> PyResult<()> {
    if let Some(text) = comment {
        if !text.is_empty() {
            dict.set_item("comment", text)?;
        }
    }
    Ok(())
}

/// 当信号包含 DBC `VAL_` 枚举映射时将其序列化为 `enum_values: dict[int, str]`。
fn set_enum_values(
    py: Python<'_>,
    dict: &Bound<'_, PyDict>,
    enum_values: &[(i64, String)],
) -> PyResult<()> {
    if !enum_values.is_empty() {
        let ev_dict = PyDict::new(py);
        for (raw_val, desc) in enum_values {
            ev_dict.set_item(*raw_val, desc)?;
        }
        dict.set_item("enum_values", ev_dict)?;
    }
    Ok(())
}

/// 一组样本的中位数（用于跨文件聚合周期估计）；空切片返回 `None`。
fn median_of(samples: &Vec<f64>) -> Option<f64> {
    if samples.is_empty() {
        return None;
    }
    let mut sorted = samples.clone();
    sorted.sort_by(f64::total_cmp);
    let mid = sorted.len() / 2;
    Some(if sorted.len() % 2 == 0 {
        (sorted[mid - 1] + sorted[mid]) / 2.0
    } else {
        sorted[mid]
    })
}

/// 从 config dict 里取**必需**字段；缺失或类型不符都返回 `BAD_CONFIG`，并写明字段名。
fn config_required<'py, T>(config: &Bound<'py, PyDict>, key: &str) -> Result<T, CoreError>
where
    T: for<'a> FromPyObject<'a, 'py>,
{
    let value = config
        .get_item(key)
        .map_err(|err| CoreError::bad_config(format!("读取 config 字段 `{key}` 失败：{err}")))?
        .ok_or_else(|| CoreError::bad_config(format!("config 缺少必需字段 `{key}`")))?;
    value.extract::<T>().map_err(|err| {
        let py_err: PyErr = err.into();
        CoreError::bad_config(format!("config 字段 `{key}` 类型错误：{py_err}"))
    })
}

/// 取**可选**字段；字段缺失或值为 `None` 时返回默认值。
fn config_optional<'py, T>(
    config: &Bound<'py, PyDict>,
    key: &str,
    default: T,
) -> Result<T, CoreError>
where
    T: for<'a> FromPyObject<'a, 'py>,
{
    match config
        .get_item(key)
        .map_err(|err| CoreError::bad_config(format!("读取 config 字段 `{key}` 失败：{err}")))?
    {
        None => Ok(default),
        Some(value) if value.is_none() => Ok(default),
        Some(value) => value.extract::<T>().map_err(|err| {
            let py_err: PyErr = err.into();
            CoreError::bad_config(format!("config 字段 `{key}` 类型错误：{py_err}"))
        }),
    }
}

/// 单个文件的失败记录（`errors[]` 元素）。
struct FileError {
    file: String,
    code: String,
    message: String,
}

/// `convert` 重活阶段的结果。
struct ConvertOutcome {
    report: ExportReport,
    errors: Vec<FileError>,
    warnings: Vec<String>,
}

/// 把 `"{code}: {message}"` 拆回两部分；没有冒号时整串当 message。
fn split_code_message(text: &str) -> (String, String) {
    match text.split_once(": ") {
        Some((code, message)) => (code.to_string(), message.to_string()),
        None => (BLF_PARSE.to_string(), text.to_string()),
    }
}

/// 构造"所选内容全部落空"时的 `EMPTY_RESULT` 人话说明。
///
/// 只在 `DecodePlan` 为空、即用户选中的报文/信号**全部**落在失败通道或未绑 DBC 的通道上时
/// 调用（INTERFACE §5.9）。说明里点名涉及的通道，并带上失败通道的原始原因关键字
/// （如 `DBC`）；未绑 DBC 的通道单独列出。
pub(crate) fn empty_selection_message(
    selection: &Selection,
    dbc_map: &BTreeMap<u32, PathBuf>,
    dbc_errors: &BTreeMap<u32, CoreError>,
) -> String {
    // 选中通道：`selected` 为空表示"全选"，此时以所有已绑 DBC 的通道为准。
    let selected_channels: BTreeSet<u32> = if selection.channels.is_empty() {
        dbc_map
            .keys()
            .copied()
            .chain(dbc_errors.keys().copied())
            .collect()
    } else {
        selection.channels.keys().copied().collect()
    };

    let mut failed: Vec<String> = Vec::new();
    let mut unbound: Vec<String> = Vec::new();
    for channel in selected_channels {
        if let Some(err) = dbc_errors.get(&channel) {
            failed.push(format!("{channel}（{}）", err.message));
        } else if !dbc_map.contains_key(&channel) {
            unbound.push(channel.to_string());
        }
    }

    let mut segments: Vec<String> = Vec::new();
    if !failed.is_empty() {
        segments.push(format!(
            "所选信号全部来自 DBC 构建失败的通道：{}",
            failed.join("、")
        ));
    }
    if !unbound.is_empty() {
        segments.push(format!(
            "所选信号全部来自未绑定 DBC 的通道：{}",
            unbound.join("、")
        ));
    }
    if segments.is_empty() {
        // plan 为空但又没有失败/未绑通道：所选报文在已解析的 DBC 里都不存在。
        "所选报文/信号在已解析的 DBC 中均不存在，结果为空".to_string()
    } else {
        segments.join("；")
    }
}

/// 全量转换（契约见 `docs/INTERFACE.md` §1）。
#[pyfunction]
#[pyo3(signature = (config, progress_cb=None))]
pub fn convert<'py>(
    py: Python<'py>,
    config: &Bound<'py, PyDict>,
    progress_cb: Option<Py<PyAny>>,
) -> PyResult<Bound<'py, PyDict>> {
    let started = Instant::now();

    // ---------------- 手工提取 config（不使用 pythonize）----------------
    let cancel_flag = config_optional::<Option<Py<decoder::cancel::CancelToken>>>(
        config,
        "cancel_token",
        None,
    )?
    .map_or_else(
        || Arc::new(AtomicBool::new(false)),
        |token| token.bind(py).borrow().flag(),
    );
    decoder::cancel::check_preparation(&cancel_flag)?;
    let blf_paths: Vec<String> = config_required(config, "blf_paths")?;
    let dbc_raw: HashMap<u32, String> = config_required(config, "dbc_by_channel")?;
    let selected_raw: HashMap<String, HashMap<String, Vec<String>>> =
        config_required(config, "selected")?;
    let split_by_message: bool = config_required(config, "split_by_message")?;
    let resample_hz: Option<f64> = config_required(config, "resample_hz")?;
    let export_format: String = config_required(config, "export_format")?;
    let out_dir: String = config_required(config, "out_dir")?;
    let temp_dir: String = config_required(config, "temp_dir")?;
    let excel_row_limit: u64 = config_optional(config, "excel_row_limit", 1_000_000)?;
    let memory_budget_mb: u64 = config_optional(config, "memory_budget_mb", 1536)?;
    let gui_decode_milestones: bool = config_optional(config, "gui_decode_milestones", false)?;
    // 新增可选字段：缺省 None → 不写任何日志，行为与旧版完全一致。
    let log_path_raw: Option<String> = config_optional(config, "log_path", None)?;
    configure_export_log(log_path_raw.as_deref());
    // Step 14：填充策略与最大保持时长。
    // `fill_policy` 未显式给出时按路径取默认；`ffill` 是兼容别名（true ⇔ 显式 hold）。
    let fill_policy_raw: Option<String> = config_optional(config, "fill_policy", None)?;
    let requested_fill = match fill_policy_raw.as_deref() {
        Some(raw) => Some(FillPolicy::parse(raw).ok_or_else(|| {
            CoreError::bad_config(format!(
                "config 字段 `fill_policy` 非法：`{raw}`（合法值：{}）",
                FillPolicy::valid_values()
            ))
        })?),
        None => None,
    };
    let ffill: bool = config_optional(config, "ffill", false)?;
    let ffill_max_gap_ms: Option<f64> = config_optional(config, "ffill_max_gap_ms", None)?;
    if let Some(gap) = ffill_max_gap_ms {
        if !gap.is_finite() || gap <= 0.0 {
            return Err(CoreError::bad_config(format!(
                "config 字段 `ffill_max_gap_ms` 必须是有限正数（单位毫秒），收到 {gap}"
            ))
            .into());
        }
    }
    // `fill_policy` 优先于 `ffill`（任务书 Step 14 契约）。
    let explicit_fill = requested_fill.or(if ffill { Some(FillPolicy::Hold) } else { None });
    // 时间列口径：缺省 relative_s；非法值 BAD_CONFIG 并列出 4 个合法值。
    let time_format_raw: String = config_optional(config, "time_format", "relative_s".to_string())?;
    let time_format = TimeFormat::parse(&time_format_raw).ok_or_else(|| {
        CoreError::bad_config(format!(
            "config 字段 `time_format` 非法：`{time_format_raw}`（合法值：{}）",
            TimeFormat::valid_values()
        ))
    })?;
    // 可选导出时间范围（相对秒 [time_start_s, time_end_s] 或绝对 Unix 秒 [time_start_abs_s, time_end_abs_s]）。
    let time_start_s: Option<f64> = config_optional(config, "time_start_s", None)?;
    let time_end_s: Option<f64> = config_optional(config, "time_end_s", None)?;
    let time_start_abs_s: Option<f64> = config_optional(config, "time_start_abs_s", None)?;
    let time_end_abs_s: Option<f64> = config_optional(config, "time_end_abs_s", None)?;
    let decode_enum_text: bool = config_optional(config, "decode_enum_text", false)?;
    let computed_raw: Option<Vec<String>> = config_optional(config, "computed_signals", None)?;
    if let Some(start) = time_start_s {
        if !start.is_finite() || start < 0.0 {
            return Err(CoreError::bad_config(format!(
                "config 字段 `time_start_s` 必须是非负有限秒数，收到 {start}"
            ))
            .into());
        }
    }
    if let Some(end) = time_end_s {
        if !end.is_finite() || end < 0.0 {
            return Err(CoreError::bad_config(format!(
                "config 字段 `time_end_s` 必须是非负有限秒数，收到 {end}"
            ))
            .into());
        }
    }
    if let (Some(start), Some(end)) = (time_start_s, time_end_s) {
        if end <= start {
            return Err(CoreError::bad_config(format!(
                "config 字段 `time_end_s`（{end}）必须大于 `time_start_s`（{start}）"
            ))
            .into());
        }
    }
    if let (Some(start), Some(end)) = (time_start_abs_s, time_end_abs_s) {
        if !start.is_finite() || !end.is_finite() || end <= start {
            return Err(CoreError::bad_config(format!(
                "config 字段 `time_end_abs_s`（{end}）必须大于 `time_start_abs_s`（{start}）"
            ))
            .into());
        }
    }

    let mut computed_specs: Vec<computed::ComputedSpec> = Vec::new();
    if let Some(raw_list) = computed_raw {
        for raw_json in raw_list {
            let spec = computed::parse_computed_spec(&raw_json)?;
            computed_specs.push(spec);
        }
    }

    // ---------------- 参数转换与校验 ----------------
    let mut dbc_map: BTreeMap<u32, PathBuf> = BTreeMap::new();
    for (channel, path) in dbc_raw {
        dbc_map.insert(channel, PathBuf::from(path));
    }

    let mut selection = Selection::default();
    for (channel_text, messages) in selected_raw {
        let channel: u32 = channel_text.parse().map_err(|_| {
            CoreError::bad_config(format!("`selected` 的通道号 `{channel_text}` 不是合法整数"))
        })?;
        selection.channels.insert(channel, messages);
    }
    // 记录用户显式勾选的 (ch, msg, sig)，并把计算信号引用的原始依赖信号自动补齐进 Phase 1 解码
    let user_has_selection = !selection.channels.is_empty();
    let mut user_selected_triples: BTreeSet<(u32, String, String)> = BTreeSet::new();
    for (&ch, msgs) in &selection.channels {
        for (msg, sigs) in msgs {
            for sig in sigs {
                user_selected_triples.insert((ch, msg.clone(), sig.clone()));
            }
        }
    }
    if user_has_selection && !computed_specs.is_empty() {
        for spec in &computed_specs {
            for dep in computed::collect_referenced_keys(spec) {
                if dep.starts_with("calc/") {
                    continue;
                }
                let parts: Vec<&str> = dep.splitn(3, '/').collect();
                if parts.len() == 3 {
                    if let Some(ch_str) = parts[0].strip_prefix("ch") {
                        if let Ok(ch) = ch_str.parse::<u32>() {
                            let entry = selection
                                .channels
                                .entry(ch)
                                .or_default()
                                .entry(parts[1].to_string())
                                .or_default();
                            if !entry.iter().any(|s| s == parts[2]) {
                                entry.push(parts[2].to_string());
                            }
                        }
                    }
                }
            }
        }
    }

    let format = match export_format.to_ascii_lowercase().as_str() {
        "csv" => ExportFormat::Csv,
        "parquet" => ExportFormat::Parquet,
        "xlsx" => ExportFormat::Xlsx,
        other => {
            return Err(CoreError::bad_config(format!(
                "config 字段 `export_format` 非法：`{other}`（应为 csv/parquet/xlsx）"
            ))
            .into())
        }
    };

    // 重采样在 exporter 内部实现（Step 2c）；这里只做格式校验，不再占位报错。
    if let Some(hz) = resample_hz {
        if !hz.is_finite() || hz <= 0.0 {
            return Err(CoreError::bad_config(format!(
                "config 字段 `resample_hz` 必须是有限正数，收到 {hz}"
            ))
            .into());
        }
    }

    // Step 14：把「用户请求 + 路径」解析成**本路径最终生效**的填充策略。
    // * 拆表：同一报文内周期一致、不产生跨信号空值 → 填充不生效（`None`）；
    // * 宽表 + 重采样网格：默认 `hold`；显式 `none` 无意义 → 按 `hold` 处理并记 warning；
    // * 宽表 + 保持原始时序：默认 `none`（= 现状 `ffill=false`），可显式 hold/linear。
    let mut fill_warnings: Vec<String> = Vec::new();
    let effective_fill = if split_by_message {
        FillPolicy::None
    } else if resample_hz.is_some() {
        match explicit_fill {
            Some(FillPolicy::Linear) => FillPolicy::Linear,
            Some(FillPolicy::None) => {
                fill_warnings.push(
                    "重采样网格上 `fill_policy=none` 无意义（网格点必须有值），已按 `hold` 处理"
                        .to_string(),
                );
                FillPolicy::Hold
            }
            // 显式 hold，或未显式给出 → 路径默认 hold。
            _ => FillPolicy::Hold,
        }
    } else {
        explicit_fill.unwrap_or(FillPolicy::None)
    };
    // `ffill_max_gap_ms` 仅 `hold` 生效（其它策略即使给了也忽略）。
    let effective_gap_ms = if effective_fill == FillPolicy::Hold {
        ffill_max_gap_ms
    } else {
        None
    };

    // §5.9：单通道 DBC 失败不得拖垮整体。在 detach 中解析 DBC 与 INCA .dat 元数据，避免阻塞 GIL。
    let paths: Vec<PathBuf> = blf_paths.iter().map(PathBuf::from).collect();
    let (mut plan, dbc_errors, dbc_notes, mdf_open_warnings) = py.detach(|| {
        let (plan, dbc_errors, dbc_notes) = DecodePlan::build_lenient(&dbc_map, &selection);
        let mut mdf_files = Vec::new();
        let mut mdf_warns = Vec::new();
        for p in &paths {
            if mdf3::is_mdf3_path(p) {
                match mdf3::Mdf3File::open(p) {
                    Ok(m) => mdf_files.push(m),
                    Err(err) => mdf_warns.push(format!(
                        "打开 DAT/MDF 文件失败（{}）：{}",
                        p.display(),
                        err.message
                    )),
                }
            }
        }
        (plan, dbc_errors, dbc_notes, mdf_warns)
    });
    decoder::cancel::check_preparation(&cancel_flag)?;
    if paths.iter().any(|p| mdf3::is_mdf3_path(p)) {
        let mdf_plans = py.detach(|| {
            let mut mdf_files = Vec::new();
            for p in &paths {
                if mdf3::is_mdf3_path(p) {
                    if let Ok(m) = mdf3::Mdf3File::open(p) {
                        mdf_files.push(m);
                    }
                }
            }
            let mut tmp = DecodePlan::build_lenient(&BTreeMap::new(), &Selection::default()).0;
            tmp.extend_messages(mdf3::build_mdf_message_plans(&mdf_files));
            tmp.filter(&selection).messages().cloned().collect::<Vec<_>>()
        });
        decoder::cancel::check_preparation(&cancel_flag)?;
        plan.extend_messages(mdf_plans);
    }
    let dbc_error_reasons: BTreeMap<u32, String> = dbc_errors
        .iter()
        .map(|(&channel, err)| (channel, err.message.clone()))
        .collect();
    let mut dbc_warnings: Vec<String> = dbc_errors
        .iter()
        .map(|(&channel, err)| {
            format!(
                "通道 {channel} 的 DBC 解析失败，已跳过该通道（原因：{}）",
                err.message
            )
        })
        .collect();
    dbc_warnings.extend(mdf_open_warnings);

    // Step 9：DBC 预规范化 notes（去 BOM / GB18030 解码 / 忽略不支持语句）逐条并入 warnings，
    // 统一带 `DBC「<文件名>」：` 前缀，便于用户定位到具体通道/文件。
    let mut dbc_note_warnings: Vec<String> = Vec::new();
    for (channel, notes) in &dbc_notes {
        let label = dbc_map
            .get(channel)
            .and_then(|path| path.file_name())
            .map(|name| name.to_string_lossy().to_string())
            .unwrap_or_else(|| format!("通道 {channel}"));
        for note in notes {
            dbc_note_warnings.push(format!("DBC「{label}」：{note}"));
        }
    }

    if plan.is_empty() {
        return Err(CoreError::empty_result(empty_selection_message(
            &selection,
            &dbc_map,
            &dbc_errors,
        ))
        .into());
    }

    let total_files = paths.len() as u64;
    // 按并行线程数切分每文件的 Phase 1 缓冲预算，防止多核×多表并发超出总内存预算。
    let parallel_files = (paths.len())
        .min(rayon::current_num_threads().max(1))
        .max(1);
    let mem_budget = (memory_budget_mb as usize)
        .saturating_mul(1024 * 1024)
        / parallel_files;

    // 每文件的头部墙钟：`absolute` 需要它原样格式化；失败文件也照读（wall=None）。
    let file_timings: Vec<FileTiming> =
        py.detach(|| paths.iter().map(|path| read_file_timing(path)).collect());
    decoder::cancel::check_preparation(&cancel_flag)?;
    if time_format == TimeFormat::Absolute {
        if let Some(missing) = file_timings.iter().find(|timing| timing.wall.is_none()) {
            return Err(CoreError::new(
                BAD_TIME_HEADER,
                format!(
                    "absolute 时间口径需要 BLF 文件头墙钟，但 {} 的文件头无效",
                    missing.path.display()
                ),
            )
            .into());
        }
    }

    let opts = ExportOptions {
        split_by_message,
        resample_hz,
        format,
        out_dir: PathBuf::from(out_dir),
        excel_row_limit,
        fill_policy: effective_fill,
        ffill_max_gap_ms: effective_gap_ms,
        time_format,
        // 解码期由 ShardSink 原子统计，导出前回填。
        global_min: 0.0,
        file_timings,
    };
    let temp = PathBuf::from(temp_dir);

    let decode_milestones = gui_decode_milestones
        && progress_cb.is_some()
        && paths.len() == 1
        && paths[0]
            .extension()
            .and_then(|ext| ext.to_str())
            .is_some_and(|ext| ext.eq_ignore_ascii_case("blf"));

    // ---------------- 重活：并行解码落分片 → 合并导出 → 清理 ----------------
    let outcome: Result<ConvertOutcome, CoreError> = py.detach(|| {
        decoder::cancel::check_preparation(&cancel_flag)?;
        let sink = ShardSink::new(temp.clone())?;

        // 进度回调节流器：解码/导出期间由工作线程直接调用（GIL 串行化 + 50ms 节流），携带字节级进度。
        let total_bytes: u64 = paths
            .iter()
            .map(|p| std::fs::metadata(p).map(|m| m.len()).unwrap_or(0))
            .sum();
        let throttle = Arc::new(ProgressThrottle::with_cancel_flag(
            progress_cb,
            total_files,
            total_bytes,
            Arc::clone(&cancel_flag),
        ));
        let warnings: Mutex<Vec<String>> = Mutex::new(Vec::new());
        let parallel_containers = paths.len() < rayon::current_num_threads().max(2);

        // Phase 1：rayon 并行解码（支持 AtomicBool 即时取消 + 逐文件 catch_unwind + 多核容器流水线）。
        let results: Vec<Result<FileStat, CoreError>> = paths
            .par_iter()
            .map(|path| {
                let throttle = Arc::clone(&throttle);
                let throttle_bytes = Arc::clone(&throttle);
                let cancel_flag = Arc::clone(&cancel_flag);
                let emit = move |payload, dispatch| {
                    throttle.emit_decode_with_dispatch(payload, dispatch);
                };
                let on_bytes = move |delta: u64| {
                    throttle_bytes.add_bytes(delta);
                };
                match catch_unwind(AssertUnwindSafe(|| {
                    if mdf3::is_mdf3_path(path) {
                        decoder::process_mdf3_file_cancellable(
                            path,
                            &plan,
                            &sink,
                            mem_budget,
                            &cancel_flag,
                            &|payload| emit(payload, Dispatch::Timed),
                        )
                    } else {
                        decoder::process_file_with_progress_policy(
                            path,
                            &plan,
                            &sink,
                            mem_budget,
                            &cancel_flag,
                            &emit,
                            &on_bytes,
                            parallel_containers,
                            decode_milestones,
                        )
                    }
                })) {
                    Ok(result) => result,
                    Err(payload) => {
                        let text = panic_payload_text(payload.as_ref());
                        if let Some(log_path) = current_panic_log_path() {
                            append_log_line(
                                Path::new(&log_path),
                                &format!(
                                    "phase1 panic file={} message={text}",
                                    path.display()
                                ),
                            );
                        }
                        Err(CoreError::export_internal(format!(
                            "解码阶段 panic（{}）：{text}",
                            path.display()
                        )))
                    }
                }
            })
            .collect();

        if cancel_flag.load(Ordering::Relaxed) {
            let _ = std::fs::remove_dir_all(sink.run_dir());
            return Err(CoreError::cancelled("已取消：用户在解码阶段取消了任务"));
        }

        // 收集错误/告警（进度已在热路径发出，这里不再补发）。
        let mut file_errors: Vec<FileError> = Vec::new();
        for (idx, result) in results.iter().enumerate() {
            let file = paths
                .get(idx)
                .map(|path| path.to_string_lossy().to_string())
                .unwrap_or_default();
            match result {
                Ok(stat) => {
                    if let Some(err_text) = &stat.error {
                        let (code, detail) = split_code_message(err_text);
                        file_errors.push(FileError {
                            file: stat.path.clone(),
                            code,
                            message: detail,
                        });
                    }
                    if stat.decode_errors > 0 {
                        warnings
                            .lock()
                            .unwrap_or_else(|poison| poison.into_inner())
                            .push(format!(
                                "{} 有 {} 帧信号位提取失败，已跳过",
                                stat.path, stat.decode_errors
                            ));
                    }
                }
                Err(err) => {
                    file_errors.push(FileError {
                        file: file.clone(),
                        code: err.code.clone(),
                        message: err.message.clone(),
                    });
                }
            }
        }

        // Phase 2：合并与导出（宽表临时文件复用本次专属 run_dir，绝不落到慢速 U 盘 out_dir）。
        let mut tables = sink.tables_snapshot();
        if !computed_specs.is_empty() {
            let comp_warns = materialize_computed_shards(
                &computed_specs,
                &mut tables,
                sink.run_dir(),
                &opts.file_timings,
            )?;
            if !comp_warns.is_empty() {
                warnings
                    .lock()
                    .unwrap_or_else(|poison| poison.into_inner())
                    .extend(comp_warns);
            }
            if user_has_selection {
                tables.retain(|tkey, shards| {
                    if tkey.channel == 0 && tkey.message == "Computed" {
                        return true;
                    }
                    shards.signal_names.retain(|sig| {
                        user_selected_triples.contains(&(tkey.channel, tkey.message.clone(), sig.clone()))
                    });
                    !shards.signal_names.is_empty()
                });
            }
        }
        let export_emit = |payload: Progress| {
            throttle.emit(payload);
        };
        let mut export_opts = opts.clone();
        export_opts.global_min = sink.global_min();
        let export_runtime = ExportRuntime {
            memory_budget_mb,
            log_path: log_path_raw.as_ref().map(PathBuf::from),
            cancel: Some(throttle.cancel_flag()),
            temp_dir: Some(sink.run_dir().to_path_buf()),
            time_start_s,
            time_end_s,
            time_start_abs_s,
            time_end_abs_s,
            decode_enum_text,
            enum_tables: exporter::build_enum_tables(&plan, decode_enum_text),
        };
        let export_result = if cancel_flag.load(Ordering::Relaxed) {
            Err(CoreError::cancelled("已取消：用户在导出前取消了任务"))
        } else {
            export_with_runtime(&tables, &export_opts, &export_emit, &export_runtime)
        };

        // 只删本次任务专属的 run_<pid>_<nonce> 子目录，彻底隔离并清理（绝不影响并发实例或用户外层文件）。
        let _ = std::fs::remove_dir_all(sink.run_dir());

        let report = export_result?;
        let mut warnings = warnings
            .lock()
            .unwrap_or_else(|poison| poison.into_inner())
            .clone();
        warnings.extend(throttle.take_warnings());
        Ok(ConvertOutcome {
            report,
            errors: file_errors,
            warnings,
        })
    });

    let outcome = outcome?;
    let report = outcome.report;

    // ---------------- 组装返回值（严格按 INTERFACE §1.2）----------------
    let out = PyDict::new(py);
    out.set_item("ok", outcome.errors.is_empty() && !report.tables.is_empty())?;
    out.set_item("format_used", report.format_used.as_str())?;
    out.set_item("downgraded", report.downgraded)?;
    out.set_item("downgrade_reason", report.downgrade_reason.as_deref())?;
    out.set_item("elapsed_s", started.elapsed().as_secs_f64())?;
    out.set_item("total_rows", report.total_rows)?;

    let tables_list = PyList::empty(py);
    for table in &report.tables {
        let item = PyDict::new(py);
        item.set_item("name", &table.name)?;
        match table.channel {
            Some(channel) => item.set_item("channel", channel)?,
            None => item.set_item("channel", py.None())?,
        }
        match &table.message {
            Some(message) => item.set_item("message", message)?,
            None => item.set_item("message", py.None())?,
        }
        item.set_item("rows", table.rows)?;
        item.set_item("path", &table.path)?;
        match &table.sheet {
            Some(sheet) => item.set_item("sheet", sheet)?,
            None => item.set_item("sheet", py.None())?,
        }
        tables_list.append(item)?;
    }
    out.set_item("tables", tables_list)?;

    // 按通道回传 DBC 构建失败原因（通道号字符串 → 人话原因），供 GUI 在解析阶段直接显示。
    let dbc_errors_dict = PyDict::new(py);
    for (channel, reason) in &dbc_error_reasons {
        dbc_errors_dict.set_item(channel.to_string(), reason)?;
    }
    out.set_item("dbc_errors", dbc_errors_dict)?;

    let mut warnings = report.warnings;
    warnings.extend(dbc_warnings);
    warnings.extend(dbc_note_warnings);
    warnings.extend(outcome.warnings);
    warnings.extend(fill_warnings);
    out.set_item("warnings", warnings)?;

    let errors_list = PyList::empty(py);
    for item in &outcome.errors {
        let error = PyDict::new(py);
        error.set_item("file", &item.file)?;
        error.set_item("code", &item.code)?;
        error.set_item("message", &item.message)?;
        errors_list.append(error)?;
    }
    out.set_item("errors", errors_list)?;

    Ok(out)
}

/// 画图数据接口（契约见 `docs/INTERFACE.md` §1.3）：Rust 侧完成「解码 + 分桶抽稀 + 统计」，
/// 只把每信号 ≤ `buckets` 个点的结果交给 Python；绝不把百万级采样点搬进 Python。
///
/// config 字段：`blf_paths` / `dbc_by_channel` / `selected` / `time_format` / `buckets` /
/// `temp_dir`（可不用）。`buckets` 越界抛 `BAD_CONFIG`（§4 的稳定错误码）；`blf_paths` 为空返回空 series 且
/// `ok=true`。返回值的字段名逐字对应 §1.3。
#[pyfunction]
pub fn series_for_plot<'py>(
    py: Python<'py>,
    config: &Bound<'py, PyDict>,
) -> PyResult<Bound<'py, PyDict>> {
    // ---------------- 手工提取 config（与 convert 同一套 helper）----------------
    let blf_paths: Vec<String> = config_required(config, "blf_paths")?;
    let dbc_raw: HashMap<u32, String> = config_required(config, "dbc_by_channel")?;
    let selected_raw: HashMap<String, HashMap<String, Vec<String>>> =
        config_required(config, "selected")?;
    let time_format_raw: String = config_optional(config, "time_format", "relative_s".to_string())?;
    let time_format = TimeFormat::parse(&time_format_raw).ok_or_else(|| {
        CoreError::bad_config(format!(
            "config 字段 `time_format` 非法：`{time_format_raw}`（合法值：{}）",
            TimeFormat::valid_values()
        ))
    })?;
    let buckets: usize = config_optional(config, "buckets", series::DEFAULT_BUCKETS)?;
    // `temp_dir` 允许给出但本接口不用（抽稀全在内存，O(buckets×信号数)）；显式读取以兼容
    // convert 的同一份 config。
    let _temp_dir: Option<String> = config_optional(config, "temp_dir", None)?;

    let mut dbc_map: BTreeMap<u32, PathBuf> = BTreeMap::new();
    for (channel, path) in dbc_raw {
        dbc_map.insert(channel, PathBuf::from(path));
    }

    let mut selection = Selection::default();
    for (channel_text, messages) in selected_raw {
        let channel: u32 = channel_text.parse().map_err(|_| {
            CoreError::bad_config(format!("`selected` 的通道号 `{channel_text}` 不是合法整数"))
        })?;
        selection.channels.insert(channel, messages);
    }

    let request = series::SeriesRequest {
        blf_paths: blf_paths.iter().map(PathBuf::from).collect(),
        dbc_by_channel: dbc_map,
        selected: selection,
        time_format,
        buckets,
    };

    // 重活（两阶段扫描 + 解码入桶）全程 detach + catch_unwind 防 PanicException 穿透。
    let out = py.detach(|| {
        match catch_unwind(AssertUnwindSafe(|| series::series_for_plot(&request))) {
            Ok(res) => res,
            Err(payload) => Err(CoreError::export_internal(format!(
                "画图取数内部异常：{}",
                panic_payload_text(payload.as_ref())
            ))),
        }
    })?;

    // ---------------- 组装返回值（严格按 §1.3）----------------
    let result = PyDict::new(py);
    result.set_item("ok", out.ok)?;
    result.set_item("t_min", out.t_min)?;
    result.set_item("t_max", out.t_max)?;
    result.set_item("t_min_str", out.t_min_str.as_deref())?;
    result.set_item("t_max_str", out.t_max_str.as_deref())?;

    let axis_list = PyList::empty(py);
    for tick in &out.t_axis {
        let item = PyDict::new(py);
        item.set_item("t", tick.t)?;
        item.set_item("label", &tick.label)?;
        axis_list.append(item)?;
    }
    result.set_item("t_axis", axis_list)?;
    result.set_item("buckets", out.buckets)?;

    let series_list = PyList::empty(py);
    for s in &out.series {
        let item = PyDict::new(py);
        item.set_item("key", &s.key)?;
        item.set_item("channel", s.channel)?;
        item.set_item("frame_id", s.frame_id)?;
        item.set_item("message", &s.message)?;
        item.set_item("signal", &s.signal)?;
        item.set_item("unit", s.unit.as_deref())?;
        if let Some(dbc_enum) = &s.dbc_enum {
            dbc_enum.write_python(py, &item)?;
        }
        item.set_item("count", s.count)?;
        item.set_item("t", PyList::new(py, s.t.iter().copied())?)?;
        item.set_item("min", PyList::new(py, s.min.iter().copied())?)?;
        item.set_item("max", PyList::new(py, s.max.iter().copied())?)?;
        item.set_item("mean", PyList::new(py, s.mean.iter().copied())?)?;
        item.set_item("vmin", s.vmin)?;
        item.set_item("vmax", s.vmax)?;
        item.set_item("first", s.first)?;
        item.set_item("last", s.last)?;
        item.set_item("mean_all", s.mean_all)?;
        series_list.append(item)?;
    }
    result.set_item("series", series_list)?;

    let dbc_errors_dict = PyDict::new(py);
    for (channel, reason) in &out.dbc_errors {
        dbc_errors_dict.set_item(channel.to_string(), reason)?;
    }
    result.set_item("dbc_errors", dbc_errors_dict)?;
    result.set_item("warnings", out.warnings.clone())?;

    let errors_list = PyList::empty(py);
    for item in &out.errors {
        let error = PyDict::new(py);
        error.set_item("file", &item.file)?;
        error.set_item("code", &item.code)?;
        error.set_item("message", &item.message)?;
        errors_list.append(error)?;
    }
    result.set_item("errors", errors_list)?;

    Ok(result)
}

/// v0.4.0：打开一个帧缓存会话（契约 `docs/INTERFACE.md` §1.4）。
///
/// config 字段：`blf_paths` / `dbc_by_channel` / `selected` / `time_format` /
/// `temp_dir` / `cache_dir` / `cache_budget_mb`。重活全程 `py.detach()`，进度回调复用
/// [`ProgressThrottle`]（`phase=1`、`stage="cache"`、文件维度 done/total、frames_done）。
#[pyfunction]
#[pyo3(signature = (config, progress_cb=None))]
pub fn open_plot_session(
    py: Python<'_>,
    config: &Bound<'_, PyDict>,
    progress_cb: Option<Py<PyAny>>,
) -> PyResult<PlotSession> {
    let blf_paths: Vec<String> = config_required(config, "blf_paths")?;
    let dbc_raw: HashMap<u32, String> = config_required(config, "dbc_by_channel")?;
    let selected_raw: HashMap<String, HashMap<String, Vec<String>>> =
        config_required(config, "selected")?;
    let time_format_raw: String =
        config_optional(config, "time_format", "relative_s".to_string())?;
    let time_format = TimeFormat::parse(&time_format_raw).ok_or_else(|| {
        CoreError::bad_config(format!(
            "config 字段 `time_format` 非法：`{time_format_raw}`（合法值：{}）",
            TimeFormat::VALID.join(" / ")
        ))
    })?;
    let temp_dir: Option<String> = config_optional(config, "temp_dir", None)?;
    let cache_dir: Option<String> = config_optional(config, "cache_dir", None)?;
    let cache_budget_mb: u64 =
        config_optional(config, "cache_budget_mb", frame_cache::DEFAULT_CACHE_BUDGET_MB)?;
    let preview_keys: Vec<String> = config_optional(config, "preview_keys", Vec::new())?;
    let log_path: Option<String> = config_optional(config, "log_path", None)?;
    configure_export_log(log_path.as_deref());

    let mut dbc_map: BTreeMap<u32, PathBuf> = BTreeMap::new();
    for (channel, path) in dbc_raw {
        dbc_map.insert(channel, PathBuf::from(path));
    }
    let mut selection = Selection::default();
    for (channel_text, messages) in selected_raw {
        let channel: u32 = channel_text.parse().map_err(|_| {
            CoreError::bad_config(format!("`selected` 的通道号 `{channel_text}` 不是合法整数"))
        })?;
        selection.channels.insert(channel, messages);
    }

    let cache_dir = match cache_dir {
        Some(path) if !path.is_empty() => PathBuf::from(path),
        _ => match temp_dir {
            Some(temp) if !temp.is_empty() => PathBuf::from(temp).join("fblf_frames"),
            _ => std::env::temp_dir().join("fblf_frames"),
        },
    };
    let paths: Vec<PathBuf> = blf_paths.iter().map(PathBuf::from).collect();
    let total_bytes: u64 = paths
        .iter()
        .map(|p| std::fs::metadata(p).map(|m| m.len()).unwrap_or(0))
        .sum();
    let throttle = Arc::new(ProgressThrottle::with_total_bytes(
        progress_cb,
        paths.len() as u64,
        total_bytes,
    ));
    let cancel_flag = throttle.cancel_flag();
    let session_config = plot_session::SessionConfig {
        blf_paths: paths,
        dbc_by_channel: dbc_map,
        selection,
        time_format,
        cache_dir,
        cache_budget_mb,
    };
    let session = py.detach(move || {
        let throttle_emit = Arc::clone(&throttle);
        let throttle_bytes = Arc::clone(&throttle);
        let throttle_preview = Arc::clone(&throttle);
        let abort_flag = Arc::clone(&cancel_flag);
        let fmt_for_preview = session_config.time_format;
        let emit = move |payload: Progress| {
            if payload.phase == 1 {
                throttle_emit.emit_decode(payload);
            } else {
                throttle_emit.emit(payload);
            }
        };
        let on_bytes = move |delta: u64| {
            throttle_bytes.add_bytes(delta);
        };
        let on_preview = move |snap: frame_cache::PartialPreviewSnapshot| {
            throttle_preview.emit_partial_preview(snap, fmt_for_preview);
        };
        let abort = move || abort_flag.load(Ordering::Relaxed);
        match catch_unwind(AssertUnwindSafe(|| {
            plot_session::open_session_cancellable(
                session_config,
                &emit,
                &on_bytes,
                &abort,
                &preview_keys,
                &on_preview,
            )
        })) {
            Ok(res) => res,
            Err(payload) => Err(CoreError::export_internal(format!(
                "打开预览会话内部异常：{}",
                panic_payload_text(payload.as_ref())
            ))),
        }
    })?;
    Ok(session)
}

/// N2：复用原生 `frame_cache::compute_cache_key` 计算数据源稳定 64 位 SHA-256 身份哈希。
#[pyfunction]
pub fn compute_source_identity(
    blf_paths: Vec<String>,
    dbc_by_channel: HashMap<u32, String>,
) -> PyResult<String> {
    let paths: Vec<PathBuf> = blf_paths.into_iter().map(PathBuf::from).collect();
    let mut dbc_map: BTreeMap<u32, PathBuf> = BTreeMap::new();
    for (ch, p) in dbc_by_channel {
        dbc_map.insert(ch, PathBuf::from(p));
    }
    frame_cache::compute_cache_key(&paths, &dbc_map).map_err(PyErr::from)
}

/// N2：使用 Rust 线性时间 `regex` 引擎（无回溯爆炸）匹配候选字符串，返回命中下标。
#[pyfunction]
pub fn regex_match_indices(pattern: &str, candidates: Vec<String>) -> PyResult<Vec<usize>> {
    if pattern.len() > 256 {
        return Err(PyErr::from(CoreError::bad_config(
            "正则表达式长度超过 256 字节上限",
        )));
    }
    let re = regex::RegexBuilder::new(pattern)
        .size_limit(1 << 20)
        .dfa_size_limit(1 << 20)
        .build()
        .map_err(|err| PyErr::from(CoreError::bad_config(format!("非法正则表达式：{err}"))))?;
    let mut matched = Vec::new();
    for (idx, text) in candidates.iter().enumerate() {
        if re.is_match(text) {
            matched.push(idx);
        }
    }
    Ok(matched)
}

/// Stage C (C1/C2): Inspect an external Excel (.xlsx) or CSV file in Rust (preview capped <= 50 rows).
#[pyfunction]
#[pyo3(signature = (path, sheet_name=None, max_preview_rows=50))]
fn inspect_external_table<'py>(
    py: Python<'py>,
    path: &str,
    sheet_name: Option<&str>,
    max_preview_rows: usize,
) -> PyResult<Py<PyAny>> {
    let p = PathBuf::from(path);
    let sh = sheet_name.map(|s| s.to_string());
    let res = py.detach(move || {
        external_table::inspect_external_table_impl(&p, sh.as_deref(), max_preview_rows)
    }).map_err(PyErr::from)?;
    let val = serde_json::to_value(&res)
        .map_err(|e| PyErr::from(CoreError::export_internal(format!("序列化外部表预览失败：{e}"))))?;
    plot_session::v2_external::json_value_to_py(py, &val)
}

/// Stage C (C1): Open an empty PlotSession (zero BLF files) for standalone external Excel/CSV analysis.
/// 外部数据预览求值：与真实导入共用 Rust 清洗 / 时间解析。
#[pyfunction]
fn evaluate_external_preview<'py>(
    py: Python<'py>,
    rows_json: &str,
    spec_json: &str,
) -> PyResult<Py<PyAny>> {
    let rows: Vec<Vec<String>> = serde_json::from_str(rows_json)
        .map_err(|e| PyErr::from(CoreError::bad_config(format!("预览行 JSON 无效：{e}"))))?;
    let spec: external_preview::PreviewSpec = serde_json::from_str(spec_json)
        .map_err(|e| PyErr::from(CoreError::bad_config(format!("预览配置 JSON 无效：{e}"))))?;
    let res = external_preview::evaluate_preview_rows(&rows, &spec);
    let val = serde_json::to_value(&res)
        .map_err(|e| PyErr::from(CoreError::export_internal(format!("序列化预览结果失败：{e}"))))?;
    plot_session::v2_external::json_value_to_py(py, &val)
}

/// 无活动 PlotSession 时对外部数据做一次真实解析（与 session.load_external_source 同一底层），
/// 供 GUI 在「待配置」状态确认配方后立刻刷新卡片状态。
#[pyfunction]
fn load_external_table_standalone<'py>(
    py: Python<'py>,
    spec_json: &str,
    origin_unix_s: Option<f64>,
    raw_t_min: Option<f64>,
) -> PyResult<Py<PyAny>> {
    let val = external_standalone::load_external_source_standalone(spec_json, origin_unix_s, raw_t_min)
        .map_err(PyErr::from)?;
    plot_session::v2_external::json_value_to_py(py, &val)
}

#[pyfunction]
fn open_empty_plot_session(py: Python<'_>, cache_dir: &str) -> PyResult<plot_session::PlotSession> {
    let dir = PathBuf::from(cache_dir);
    py.detach(move || plot_session::v2_external::open_empty_plot_session_impl(dir))
        .map_err(PyErr::from)
}

#[pymodule]
fn fast_blf_core(m: &Bound<'_, PyModule>) -> PyResult<()> {
    // A6：模块初始化即安装 panic hook；log_path 未配置时只保留原 stderr 行为。
    configure_export_log(None);
    m.add_function(wrap_pyfunction!(version, m)?)?;
    m.add_function(wrap_pyfunction!(scan, m)?)?;
    m.add_function(wrap_pyfunction!(parse_dbc, m)?)?;
    m.add_function(wrap_pyfunction!(convert, m)?)?;
    m.add_function(wrap_pyfunction!(series_for_plot, m)?)?;
    m.add_function(wrap_pyfunction!(open_plot_session, m)?)?;
    m.add_function(wrap_pyfunction!(open_empty_plot_session, m)?)?;
    m.add_function(wrap_pyfunction!(inspect_external_table, m)?)?;
    m.add_function(wrap_pyfunction!(evaluate_external_preview, m)?)?;
    m.add_function(wrap_pyfunction!(load_external_table_standalone, m)?)?;
    m.add_function(wrap_pyfunction!(compute_source_identity, m)?)?;
    m.add_function(wrap_pyfunction!(regex_match_indices, m)?)?;
    m.add_class::<decoder::cancel::CancelToken>()?;
    m.add("CoreError", m.py().get_type::<CoreErrorPy>())?;
    Ok(())
}

#[cfg(test)]
mod progress_tests {
    use super::{Progress, ProgressThrottle};

    /// 「单个文件完成」事件：`phase=1, done=1, total=1`。
    fn file_complete() -> Progress {
        Progress {
            phase: 1,
            stage: "decode".to_string(),
            done: 1,
            total: 1,
            file: None,
            frames_done: 1,
            message: String::new(),
        }
    }

    /// 「文件内帧进度」事件：`phase=1, done=0, total=1`。
    fn frame_progress() -> Progress {
        Progress {
            phase: 1,
            stage: "decode".to_string(),
            done: 0,
            total: 1,
            file: None,
            frames_done: 1,
            message: String::new(),
        }
    }

    /// T4/R5：同一节流窗口内，每个「文件完成」事件都必须被转发（不再只放行最后一个）。
    #[test]
    fn every_file_completion_is_forwarded_within_one_throttle_window() {
        let files = 8u64;
        let throttle = ProgressThrottle::new(None, files);
        for step in 0..files {
            assert!(
                throttle.emit_decode(file_complete()),
                "第 {} 个文件完成事件被节流吞掉",
                step + 1
            );
        }
    }

    /// T4/R5：帧级事件仍受 50ms 闸门约束，同一窗口内只应通过第一次。
    #[test]
    fn frame_progress_is_still_throttled_within_one_window() {
        let throttle = ProgressThrottle::new(None, 1);
        let forwarded = (0..8)
            .filter(|_| throttle.emit_decode(frame_progress()))
            .count();
        assert_eq!(forwarded, 1, "同一节流窗口内帧级事件只应通过第一次");
    }
}
