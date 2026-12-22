//! v2.0 declarative AST validator, segment-aware alignment engine, and vectorized evaluator.
//!
//! Shared Rust core for AI v2 `filter` (N3), `derive` (N4), and `aggregate`/`detect` (N5).
//! Implements `docs/AI_INTERFACE_SPEC.md` Sections 4–5 with strict AST whitelisting,
//! three-valued logic, exact DBC enum label resolution, ZOH alignment with `max_gap_s`,
//! and zero cross-segment state leakage.

use std::cmp::Ordering;
use std::collections::{BTreeSet, BinaryHeap, HashMap, VecDeque};

use serde::{Deserialize, Serialize};

use crate::computed::{MAX_AST_DEPTH, MAX_AST_NODES};
use crate::error::CoreError;

const SAME_TS_EPS: f64 = 1e-9;
const MAX_FIXED_POINTS: usize = 5_000_000;
const MAX_FIXED_HZ: f64 = 10_000.0;
const MAX_SHIFT_N: i64 = 1_000_000;
const MAX_ROLLING_POINTS: usize = 1_000_000;
const MAX_ROLLING_DURATION_S: f64 = 86_400.0;
const MAX_STRING_BYTES: usize = 512;

pub const V2_ALLOWED_FNS: &[&str] = &[
    "add", "sub", "mul", "div", "mod", "neg",
    "eq", "ne", "lt", "le", "gt", "ge",
    "and", "or", "not",
    "abs", "sqrt", "pow", "log", "exp", "round", "clip", "sign",
    "if", "ifs", "fillna", "is_nan",
    "shift", "diff", "dt", "rate", "cumsum", "cumtrapz",
    "rolling_mean", "rolling_median", "rolling_min", "rolling_max", "rolling_std",
    "row_min", "row_max", "row_mean", "row_std", "row_sum",
    "lowpass", "delay", "log10", "sin", "cos", "tan", "asin", "acos", "atan",
    "floor", "ceil", "atan2", "spread",
];

#[derive(Debug, Clone, Deserialize)]
#[serde(tag = "mode", rename_all = "snake_case")]
pub enum V2Alignment {
    Union {
        #[serde(default)]
        max_gap_s: Option<f64>,
    },
    Trigger {
        key: String,
        #[serde(default)]
        max_gap_s: Option<f64>,
    },
    Fixed {
        hz: f64,
        #[serde(default)]
        max_gap_s: Option<f64>,
    },
}

impl Default for V2Alignment {
    fn default() -> Self {
        Self::Union { max_gap_s: None }
    }
}

impl V2Alignment {
    pub fn max_gap_s(&self) -> Option<f64> {
        match self {
            Self::Union { max_gap_s }
            | Self::Trigger { max_gap_s, .. }
            | Self::Fixed { max_gap_s, .. } => *max_gap_s,
        }
    }

    pub fn validate(&self) -> Result<(), CoreError> {
        if let Some(gap) = self.max_gap_s() {
            if !gap.is_finite() || gap <= 0.0 {
                return Err(CoreError::bad_config("alignment.max_gap_s 必须为正有限数"));
            }
        }
        match self {
            Self::Union { .. } => Ok(()),
            Self::Trigger { key, .. } => {
                if key.trim().is_empty() || key.len() > MAX_STRING_BYTES {
                    return Err(CoreError::bad_config("alignment.key 非法"));
                }
                Ok(())
            }
            Self::Fixed { hz, .. } => {
                if !hz.is_finite() || *hz <= 0.0 || *hz > MAX_FIXED_HZ {
                    return Err(CoreError::bad_config(format!(
                        "alignment.hz 必须在 (0, {MAX_FIXED_HZ}] 内"
                    )));
                }
                Ok(())
            }
        }
    }
}

#[derive(Debug, Clone, Copy, Serialize, Deserialize)]
pub struct V2Segment {
    pub start: f64,
    pub end: f64,
    pub duration: f64,
    pub end_inclusive: bool,
}

#[derive(Debug, Clone, Deserialize)]
#[serde(untagged)]
pub enum V2Const {
    Bool(bool),
    Number(f64),
    Str(String),
    Null,
}

#[derive(Debug, Clone, Deserialize)]
#[serde(tag = "op", rename_all = "snake_case")]
pub enum V2Ast {
    Const {
        value: V2Const,
    },
    Var {
        key: String,
    },
    Glob {
        pattern: String,
    },
    Call {
        #[serde(rename = "fn")]
        fn_name: String,
        args: Vec<V2Ast>,
    },
}

/// Metadata required for exact DBC enum text comparison in `eq`/`ne`.
#[derive(Debug, Clone, Default)]
pub struct SignalEnumMeta {
    pub enum_values: Vec<(i64, String)>,
    pub factor: f64,
    pub offset: f64,
}

impl SignalEnumMeta {
    pub fn resolve_unique_raw_code(&self, label: &str) -> Result<i64, CoreError> {
        if !self.factor.is_finite() || !self.offset.is_finite() || self.factor == 0.0 {
            return Err(CoreError::bad_config("枚举信号缩放系数非法，无法映射枚举文本"));
        }
        if self.enum_values.is_empty() {
            return Err(CoreError::bad_config(format!(
                "该信号未定义 DBC 枚举表，无法与枚举文本 {label:?} 比较"
            )));
        }
        let mut matched: Vec<i64> = Vec::new();
        for (raw, text) in &self.enum_values {
            if text == label {
                matched.push(*raw);
            }
        }
        match matched.len() {
            0 => Err(CoreError::bad_config(format!(
                "未知 DBC 枚举标签 {label:?}"
            ))),
            1 => Ok(matched[0]),
            _ => Err(CoreError::bad_config(format!(
                "枚举标签 {label:?} 对应多个原始码 {:?}，存在歧义",
                matched
            ))),
        }
    }

    pub fn phys_to_known_raw(&self, phys: f64) -> Option<i64> {
        if !phys.is_finite() || !self.factor.is_finite() || !self.offset.is_finite() || self.factor == 0.0 {
            return None;
        }
        let raw_f = (phys - self.offset) / self.factor;
        if !raw_f.is_finite() {
            return None;
        }
        let rounded = raw_f.round();
        if (raw_f - rounded).abs() > 1e-6 {
            return None;
        }
        let code = rounded as i64;
        if self.enum_values.iter().any(|(c, _)| *c == code) {
            Some(code)
        } else {
            None
        }
    }
}

/// Validate V2 AST depth, node count, function whitelist, and string bounds.
pub fn validate_v2_ast(root: &V2Ast) -> Result<(usize, usize), CoreError> {
    let mut nodes: usize = 0;
    let mut max_depth: usize = 0;
    let mut stack: Vec<(&V2Ast, usize)> = vec![(root, 1)];
    while let Some((node, depth)) = stack.pop() {
        nodes += 1;
        if nodes > MAX_AST_NODES {
            return Err(CoreError::bad_config(format!(
                "v2 AST 节点数超过上限（{MAX_AST_NODES}）"
            )));
        }
        if depth > MAX_AST_DEPTH {
            return Err(CoreError::bad_config(format!(
                "v2 AST 嵌套深度超过上限（{MAX_AST_DEPTH}）"
            )));
        }
        if depth > max_depth {
            max_depth = depth;
        }
        match node {
            V2Ast::Const { value } => match value {
                V2Const::Number(v) if !v.is_finite() => {
                    return Err(CoreError::bad_config("AST 常量数值必须为有限浮点数"));
                }
                V2Const::Str(s) if s.len() > MAX_STRING_BYTES => {
                    return Err(CoreError::bad_config("AST 字符串常量超过 512 字节上限"));
                }
                _ => {}
            },
            V2Ast::Var { key } => {
                if key.trim().is_empty() || key.len() > MAX_STRING_BYTES {
                    return Err(CoreError::bad_config("AST 变量 key 非法"));
                }
            }
            V2Ast::Glob { pattern } => {
                if pattern.trim().is_empty() || pattern.len() > MAX_STRING_BYTES {
                    return Err(CoreError::bad_config("AST glob 模式非法"));
                }
            }
            V2Ast::Call { fn_name, args } => {
                if !V2_ALLOWED_FNS.contains(&fn_name.as_str()) {
                    return Err(CoreError::bad_config(format!(
                        "不允许的 v2 函数名：{fn_name:?}"
                    )));
                }
                if args.len() > 256 {
                    return Err(CoreError::bad_config("函数参数个数超过 256 上限"));
                }
                for arg in args {
                    stack.push((arg, depth + 1));
                }
            }
        }
    }
    Ok((max_depth, nodes))
}

pub fn collect_v2_ast_vars(root: &V2Ast) -> Vec<String> {
    let mut keys: BTreeSet<String> = BTreeSet::new();
    let mut stack: Vec<&V2Ast> = vec![root];
    while let Some(node) = stack.pop() {
        match node {
            V2Ast::Var { key } => {
                keys.insert(key.clone());
            }
            V2Ast::Call { args, .. } => {
                for a in args {
                    stack.push(a);
                }
            }
            V2Ast::Const { .. } | V2Ast::Glob { .. } => {}
        }
    }
    keys.into_iter().collect()
}

/// Parse duration string like `"5s"`, `"500ms"`, `"2m"`, `"1h"` into positive seconds.
pub fn parse_duration_str(raw: &str) -> Result<f64, CoreError> {
    let s = raw.trim();
    if s.is_empty() {
        return Err(CoreError::bad_config("时长字符串不能为空"));
    }
    let (num_str, mult) = if let Some(p) = s.strip_suffix("ms") {
        (p, 0.001)
    } else if let Some(p) = s.strip_suffix('s') {
        (p, 1.0)
    } else if let Some(p) = s.strip_suffix('m') {
        (p, 60.0)
    } else if let Some(p) = s.strip_suffix('h') {
        (p, 3600.0)
    } else {
        return Err(CoreError::bad_config(format!(
            "非法时长格式 {raw:?}（仅支持 ms/s/m/h 后缀，例如 \"5s\"）"
        )));
    };
    let n: f64 = num_str
        .parse()
        .map_err(|_| CoreError::bad_config(format!("非法时长数值：{raw:?}")))?;
    if !n.is_finite() || n <= 0.0 {
        return Err(CoreError::bad_config(format!("时长必须为正数：{raw:?}")));
    }
    let secs = n * mult;
    if secs > MAX_ROLLING_DURATION_S {
        return Err(CoreError::bad_config(format!(
            "时长窗口超过上限 {MAX_ROLLING_DURATION_S}s：{raw:?}"
        )));
    }
    Ok(secs)
}

#[derive(Copy, Clone, Debug)]
struct MergeHeapItem {
    t: f64,
    stream_idx: usize,
    sample_idx: usize,
}

impl PartialEq for MergeHeapItem {
    fn eq(&self, other: &Self) -> bool {
        self.t.to_bits() == other.t.to_bits()
            && self.stream_idx == other.stream_idx
            && self.sample_idx == other.sample_idx
    }
}
impl Eq for MergeHeapItem {}
impl PartialOrd for MergeHeapItem {
    fn partial_cmp(&self, other: &Self) -> Option<Ordering> {
        Some(self.cmp(other))
    }
}
impl Ord for MergeHeapItem {
    fn cmp(&self, other: &Self) -> Ordering {
        other
            .t
            .total_cmp(&self.t)
            .then_with(|| other.stream_idx.cmp(&self.stream_idx))
            .then_with(|| other.sample_idx.cmp(&self.sample_idx))
    }
}

/// Filter a raw `(t, v)` stream to `[seg_start, seg_end]` (or `)` if `!end_inclusive`),
/// deduplicating identical timestamps (within `SAME_TS_EPS`) by keeping the last record.
fn clip_and_dedup_stream(
    samples: &[(f64, f64)],
    seg_start: f64,
    seg_end: f64,
    end_inclusive: bool,
) -> Vec<(f64, f64)> {
    let mut out: Vec<(f64, f64)> = Vec::new();
    for &(t, v) in samples {
        if !t.is_finite() {
            continue;
        }
        if t < seg_start {
            continue;
        }
        if end_inclusive {
            if t > seg_end {
                continue;
            }
        } else if t >= seg_end {
            continue;
        }
        if let Some(last) = out.last_mut() {
            if (t - last.0).abs() <= SAME_TS_EPS {
                last.1 = v;
                continue;
            }
        }
        out.push((t, v));
    }
    out
}

/// Segment-local v2 ZOH alignment honoring `max_gap_s` and per-segment state reset.
pub fn align_segment_v2(
    keys: &[String],
    raw_streams: &HashMap<String, Vec<(f64, f64)>>,
    alignment: &V2Alignment,
    seg_start: f64,
    seg_end: f64,
    end_inclusive: bool,
) -> Result<(Vec<f64>, HashMap<String, Vec<f64>>), CoreError> {
    alignment.validate()?;
    if keys.is_empty() {
        return Ok((Vec::new(), HashMap::new()));
    }
    let clipped: Vec<Vec<(f64, f64)>> = keys
        .iter()
        .map(|k| {
            raw_streams
                .get(k)
                .map(|s| clip_and_dedup_stream(s, seg_start, seg_end, end_inclusive))
                .unwrap_or_default()
        })
        .collect();
    let max_gap = alignment.max_gap_s();

    match alignment {
        V2Alignment::Union { .. } => align_union_v2(keys, &clipped, max_gap),
        V2Alignment::Trigger { key: trigger_key, .. } => {
            let trig_idx = keys.iter().position(|k| k == trigger_key).ok_or_else(|| {
                CoreError::bad_config(format!("触发信号 `{trigger_key}` 未包含在对齐键集中"))
            })?;
            align_on_grid_v2(keys, &clipped, &clipped[trig_idx].iter().map(|&(t, _)| t).collect::<Vec<_>>(), max_gap)
        }
        V2Alignment::Fixed { hz, .. } => {
            let mut t_lo = seg_start;
            let mut t_hi = seg_end;
            if !t_lo.is_finite() || !t_hi.is_finite() {
                let mut mn = f64::INFINITY;
                let mut mx = f64::NEG_INFINITY;
                for s in &clipped {
                    if let Some(&(t0, _)) = s.first() {
                        mn = mn.min(t0);
                    }
                    if let Some(&(t1, _)) = s.last() {
                        mx = mx.max(t1);
                    }
                }
                if !mn.is_finite() || !mx.is_finite() {
                    return Ok((Vec::new(), keys.iter().map(|k| (k.clone(), Vec::new())).collect()));
                }
                if !t_lo.is_finite() {
                    t_lo = mn;
                }
                if !t_hi.is_finite() {
                    t_hi = mx;
                }
            }
            if t_hi < t_lo {
                return Ok((Vec::new(), keys.iter().map(|k| (k.clone(), Vec::new())).collect()));
            }
            let dt = 1.0 / *hz;
            let est = (((t_hi - t_lo) * *hz).floor() as usize).saturating_add(2);
            if est > MAX_FIXED_POINTS {
                return Err(CoreError::new(
                    "LIMIT_EXCEEDED",
                    format!("固定频率网格点数（约 {est}）超过上限 {MAX_FIXED_POINTS}"),
                ));
            }
            let mut grid: Vec<f64> = Vec::with_capacity(est);
            let mut step = 0usize;
            loop {
                let t = t_lo + (step as f64) * dt;
                if end_inclusive {
                    if t > t_hi + SAME_TS_EPS {
                        break;
                    }
                } else if t >= t_hi - SAME_TS_EPS {
                    break;
                }
                grid.push(t);
                step += 1;
                if grid.len() > MAX_FIXED_POINTS {
                    return Err(CoreError::new(
                        "LIMIT_EXCEEDED",
                        format!("固定频率网格点数超过上限 {MAX_FIXED_POINTS}"),
                    ));
                }
            }
            align_on_grid_v2(keys, &clipped, &grid, max_gap)
        }
    }
}

fn align_union_v2(
    keys: &[String],
    clipped: &[Vec<(f64, f64)>],
    max_gap: Option<f64>,
) -> Result<(Vec<f64>, HashMap<String, Vec<f64>>), CoreError> {
    let k = keys.len();
    let mut heap: BinaryHeap<MergeHeapItem> = BinaryHeap::with_capacity(k);
    for (s_idx, s) in clipped.iter().enumerate() {
        if let Some(&(t, _)) = s.first() {
            heap.push(MergeHeapItem {
                t,
                stream_idx: s_idx,
                sample_idx: 0,
            });
        }
    }
    let est = clipped.iter().map(|s| s.len()).max().unwrap_or(0);
    let mut out_t: Vec<f64> = Vec::with_capacity(est);
    let mut out_cols: Vec<Vec<f64>> = (0..k).map(|_| Vec::with_capacity(est)).collect();
    let mut latest_val: Vec<f64> = vec![f64::NAN; k];
    let mut latest_t: Vec<f64> = vec![f64::NAN; k];

    while let Some(first) = heap.pop() {
        let cur_t = first.t;
        let mut batch = vec![first];
        while let Some(&peek) = heap.peek() {
            if (peek.t - cur_t).abs() <= SAME_TS_EPS {
                batch.push(heap.pop().unwrap());
            } else {
                break;
            }
        }
        for item in batch {
            let s = &clipped[item.stream_idx];
            let (st, sv) = s[item.sample_idx];
            latest_val[item.stream_idx] = if sv.is_finite() { sv } else { f64::NAN };
            latest_t[item.stream_idx] = st;
            let next_idx = item.sample_idx + 1;
            if next_idx < s.len() {
                heap.push(MergeHeapItem {
                    t: s[next_idx].0,
                    stream_idx: item.stream_idx,
                    sample_idx: next_idx,
                });
            }
        }
        out_t.push(cur_t);
        for i in 0..k {
            let mut val = latest_val[i];
            if val.is_finite() {
                if let Some(gap) = max_gap {
                    if !latest_t[i].is_finite() || (cur_t - latest_t[i]) > gap {
                        val = f64::NAN;
                    }
                }
            }
            out_cols[i].push(val);
        }
    }

    let mut vars = HashMap::with_capacity(k);
    for (i, key) in keys.iter().enumerate() {
        vars.insert(key.clone(), std::mem::take(&mut out_cols[i]));
    }
    Ok((out_t, vars))
}

fn align_on_grid_v2(
    keys: &[String],
    clipped: &[Vec<(f64, f64)>],
    grid: &[f64],
    max_gap: Option<f64>,
) -> Result<(Vec<f64>, HashMap<String, Vec<f64>>), CoreError> {
    let k = keys.len();
    let n = grid.len();
    let mut vars = HashMap::with_capacity(k);
    for i in 0..k {
        let s = &clipped[i];
        let mut col = Vec::with_capacity(n);
        let mut ptr = 0usize;
        let mut last_v = f64::NAN;
        let mut last_t = f64::NAN;
        for &gt in grid {
            while ptr < s.len() && s[ptr].0 <= gt + SAME_TS_EPS {
                last_t = s[ptr].0;
                last_v = if s[ptr].1.is_finite() { s[ptr].1 } else { f64::NAN };
                ptr += 1;
            }
            let mut val = last_v;
            if val.is_finite() {
                if let Some(gap) = max_gap {
                    if !last_t.is_finite() || (gt - last_t) > gap {
                        val = f64::NAN;
                    }
                }
            }
            col.push(val);
        }
        vars.insert(keys[i].clone(), col);
    }
    Ok((grid.to_vec(), vars))
}

#[derive(Debug, Clone)]
pub enum EvalVec {
    Num(Vec<f64>),
    Bool(Vec<Option<bool>>),
    Str(String),
}

impl EvalVec {
    pub fn as_num(&self, n: usize) -> Result<Vec<f64>, CoreError> {
        match self {
            Self::Num(v) => Ok(v.clone()),
            Self::Bool(b) => Ok(b
                .iter()
                .map(|x| match x {
                    Some(true) => 1.0,
                    Some(false) => 0.0,
                    None => f64::NAN,
                })
                .collect()),
            Self::Str(s) => Err(CoreError::bad_config(format!(
                "字符串字面量 {s:?} 不能直接用于数值运算（长度 {n}）"
            ))),
        }
    }

    pub fn as_bool(&self) -> Result<Vec<Option<bool>>, CoreError> {
        match self {
            Self::Bool(b) => Ok(b.clone()),
            Self::Num(v) => Ok(v
                .iter()
                .map(|&x| if x.is_finite() { Some(x != 0.0) } else { None })
                .collect()),
            Self::Str(s) => Err(CoreError::bad_config(format!(
                "字符串字面量 {s:?} 不能作为布尔条件"
            ))),
        }
    }
}

fn round_half_away_from_zero(x: f64, digits: i32) -> f64 {
    if !x.is_finite() {
        return f64::NAN;
    }
    let scale = 10f64.powi(digits);
    let scaled = x * scale;
    if !scaled.is_finite() {
        return f64::NAN;
    }
    let out = scaled.round() / scale;
    if out.is_finite() { out } else { f64::NAN }
}

fn extract_const_number(node: &V2Ast, label: &str) -> Result<f64, CoreError> {
    match node {
        V2Ast::Const { value: V2Const::Number(v) } if v.is_finite() => Ok(*v),
        V2Ast::Call { fn_name, args } if fn_name == "neg" && args.len() == 1 => {
            Ok(-extract_const_number(&args[0], label)?)
        }
        _ => Err(CoreError::bad_config(format!("{label} 必须为有限数值常量"))),
    }
}

fn extract_const_int(node: &V2Ast, label: &str) -> Result<i64, CoreError> {
    let v = extract_const_number(node, label)?;
    let r = v.round();
    if (v - r).abs() > 1e-9 {
        return Err(CoreError::bad_config(format!("{label} 必须为整数常量")));
    }
    Ok(r as i64)
}

fn eval_enum_cmp(
    var_key: &str,
    label: &str,
    negate: bool,
    vars: &HashMap<String, Vec<f64>>,
    metas: &HashMap<String, SignalEnumMeta>,
    n: usize,
) -> Result<EvalVec, CoreError> {
    let meta = metas.get(var_key).ok_or_else(|| {
        CoreError::bad_config(format!(
            "信号 `{var_key}` 无 DBC 枚举定义，无法与枚举文本 {label:?} 比较"
        ))
    })?;
    let target_raw = meta.resolve_unique_raw_code(label)?;
    let col = vars.get(var_key).ok_or_else(|| {
        CoreError::bad_config(format!("缺失输入信号 `{var_key}`"))
    })?;
    let mut out = Vec::with_capacity(n);
    for &phys in col {
        match meta.phys_to_known_raw(phys) {
            Some(code) => out.push(Some(if negate { code != target_raw } else { code == target_raw })),
            None => out.push(None),
        }
    }
    Ok(EvalVec::Bool(out))
}

fn compute_median(buf: &mut [f64]) -> f64 {
    if buf.is_empty() {
        return f64::NAN;
    }
    buf.sort_by(|a, b| a.total_cmp(b));
    let m = buf.len();
    if m % 2 == 1 {
        buf[m / 2]
    } else {
        0.5 * (buf[m / 2 - 1] + buf[m / 2])
    }
}

fn eval_rolling(
    fn_name: &str,
    times: &[f64],
    vals: &[f64],
    window_node: &V2Ast,
) -> Result<Vec<f64>, CoreError> {
    let n = vals.len();
    enum WinSpec {
        Points(usize),
        Seconds(f64),
    }
    let spec = match window_node {
        V2Ast::Const { value: V2Const::Number(v) } => {
            let r = v.round();
            if !v.is_finite() || (v - r).abs() > 1e-9 || r < 1.0 || r as usize > MAX_ROLLING_POINTS {
                return Err(CoreError::bad_config(format!(
                    "{fn_name} 点数窗口必须为 1..={MAX_ROLLING_POINTS} 的正整数"
                )));
            }
            WinSpec::Points(r as usize)
        }
        V2Ast::Const { value: V2Const::Str(s) } => WinSpec::Seconds(parse_duration_str(s)?),
        _ => {
            return Err(CoreError::bad_config(format!(
                "{fn_name} 窗口参数必须为正整数或时长字符串（例如 \"5s\"）"
            )));
        }
    };

    let mut out = vec![f64::NAN; n];
    if n == 0 {
        return Ok(out);
    }

    match fn_name {
        "rolling_mean" | "rolling_std" => {
            let is_std = fn_name == "rolling_std";
            let mut left = 0usize;
            let mut sum = 0.0f64;
            let mut sum_sq = 0.0f64;
            let mut cnt = 0usize;
            for i in 0..n {
                let v = vals[i];
                if v.is_finite() {
                    sum += v;
                    sum_sq += v * v;
                    cnt += 1;
                }
                let target_left = match spec {
                    WinSpec::Points(w) => (i + 1).saturating_sub(w),
                    WinSpec::Seconds(dur) => {
                        let cut = times[i] - dur;
                        let mut l = left;
                        while l <= i && times[l] <= cut {
                            l += 1;
                        }
                        l
                    }
                };
                while left < target_left {
                    let lv = vals[left];
                    if lv.is_finite() {
                        sum -= lv;
                        sum_sq -= lv * lv;
                        cnt -= 1;
                    }
                    left += 1;
                }
                if cnt > 0 {
                    let mean = sum / cnt as f64;
                    if is_std {
                        let var = (sum_sq / cnt as f64 - mean * mean).max(0.0);
                        out[i] = var.sqrt();
                    } else {
                        out[i] = mean;
                    }
                }
            }
        }
        "rolling_min" | "rolling_max" => {
            let is_max = fn_name == "rolling_max";
            let mut dq: VecDeque<usize> = VecDeque::new();
            let mut left = 0usize;
            for i in 0..n {
                let target_left = match spec {
                    WinSpec::Points(w) => (i + 1).saturating_sub(w),
                    WinSpec::Seconds(dur) => {
                        let cut = times[i] - dur;
                        while left <= i && times[left] <= cut {
                            left += 1;
                        }
                        left
                    }
                };
                while let Some(&front) = dq.front() {
                    if front < target_left {
                        dq.pop_front();
                    } else {
                        break;
                    }
                }
                let v = vals[i];
                if v.is_finite() {
                    while let Some(&back) = dq.back() {
                        let bv = vals[back];
                        let drop = if is_max { bv <= v } else { bv >= v };
                        if drop {
                            dq.pop_back();
                        } else {
                            break;
                        }
                    }
                    dq.push_back(i);
                }
                if let Some(&front) = dq.front() {
                    out[i] = vals[front];
                }
            }
        }
        "rolling_median" => {
            let mut left = 0usize;
            let mut scratch: Vec<f64> = Vec::new();
            for i in 0..n {
                let target_left = match spec {
                    WinSpec::Points(w) => (i + 1).saturating_sub(w),
                    WinSpec::Seconds(dur) => {
                        let cut = times[i] - dur;
                        while left <= i && times[left] <= cut {
                            left += 1;
                        }
                        left
                    }
                };
                scratch.clear();
                for &v in &vals[target_left..=i] {
                    if v.is_finite() {
                        scratch.push(v);
                    }
                }
                out[i] = compute_median(&mut scratch);
            }
        }
        _ => return Err(CoreError::bad_config(format!("未知滑动窗口函数：{fn_name}"))),
    }
    Ok(out)
}

/// Evaluate a validated V2 AST over a single contiguous aligned segment.
pub fn eval_v2_ast_on_grid(
    node: &V2Ast,
    times: &[f64],
    vars: &HashMap<String, Vec<f64>>,
    metas: &HashMap<String, SignalEnumMeta>,
) -> Result<EvalVec, CoreError> {
    let n = times.len();
    match node {
        V2Ast::Const { value } => match value {
            V2Const::Number(v) => Ok(EvalVec::Num(vec![*v; n])),
            V2Const::Bool(b) => Ok(EvalVec::Bool(vec![Some(*b); n])),
            V2Const::Str(s) => Ok(EvalVec::Str(s.clone())),
            V2Const::Null => Ok(EvalVec::Num(vec![f64::NAN; n])),
        },
        V2Ast::Var { key } => {
            let col = vars.get(key).ok_or_else(|| {
                CoreError::bad_config(format!("未知信号或变量 `{key}`"))
            })?;
            Ok(EvalVec::Num(col.clone()))
        }
        V2Ast::Glob { pattern } => Err(CoreError::bad_config(format!(
            "未展开的 glob 模式 {pattern:?}（仅允许作为 row_* / spread 参数使用）"
        ))),
        V2Ast::Call { fn_name, args } => {
            let f = fn_name.as_str();
            match f {
                // ---- Arithmetic & Unary ----
                "neg" => {
                    if args.len() != 1 {
                        return Err(CoreError::bad_config("neg 需要 1 个参数"));
                    }
                    let a = eval_v2_ast_on_grid(&args[0], times, vars, metas)?.as_num(n)?;
                    Ok(EvalVec::Num(a.into_iter().map(|x| if x.is_finite() { -x } else { f64::NAN }).collect()))
                }
                "add" | "sub" | "mul" | "div" | "mod" | "pow" | "atan2" => {
                    if args.len() != 2 {
                        return Err(CoreError::bad_config(format!("{f} 需要 2 个参数")));
                    }
                    let l = eval_v2_ast_on_grid(&args[0], times, vars, metas)?.as_num(n)?;
                    let r = eval_v2_ast_on_grid(&args[1], times, vars, metas)?.as_num(n)?;
                    let mut out = Vec::with_capacity(n);
                    for i in 0..n {
                        let (a, b) = (l[i], r[i]);
                        let v = if !a.is_finite() || !b.is_finite() {
                            f64::NAN
                        } else {
                            match f {
                                "add" => a + b,
                                "sub" => a - b,
                                "mul" => a * b,
                                "div" => if b == 0.0 { f64::NAN } else { a / b },
                                "mod" => if b == 0.0 { f64::NAN } else { a % b },
                                "pow" => a.powf(b),
                                "atan2" => a.atan2(b),
                                _ => unreachable!(),
                            }
                        };
                        out.push(if v.is_finite() { v } else { f64::NAN });
                    }
                    Ok(EvalVec::Num(out))
                }
                // ---- Comparisons (including exact DBC enum label comparison) ----
                "eq" | "ne" => {
                    if args.len() != 2 {
                        return Err(CoreError::bad_config(format!("{f} 需要 2 个参数")));
                    }
                    let negate = f == "ne";
                    match (&args[0], &args[1]) {
                        (V2Ast::Var { key }, V2Ast::Const { value: V2Const::Str(label) })
                        | (V2Ast::Const { value: V2Const::Str(label) }, V2Ast::Var { key }) => {
                            return eval_enum_cmp(key, label, negate, vars, metas, n);
                        }
                        _ => {}
                    }
                    let lv = eval_v2_ast_on_grid(&args[0], times, vars, metas)?;
                    let rv = eval_v2_ast_on_grid(&args[1], times, vars, metas)?;
                    match (lv, rv) {
                        (EvalVec::Bool(lb), EvalVec::Bool(rb)) => {
                            let out = (0..n)
                                .map(|i| match (lb[i], rb[i]) {
                                    (Some(a), Some(b)) => Some(if negate { a != b } else { a == b }),
                                    _ => None,
                                })
                                .collect();
                            Ok(EvalVec::Bool(out))
                        }
                        (l_any, r_any) => {
                            let l = l_any.as_num(n)?;
                            let r = r_any.as_num(n)?;
                            let out = (0..n)
                                .map(|i| {
                                    if l[i].is_finite() && r[i].is_finite() {
                                        Some(if negate { l[i] != r[i] } else { l[i] == r[i] })
                                    } else {
                                        None
                                    }
                                })
                                .collect();
                            Ok(EvalVec::Bool(out))
                        }
                    }
                }
                "lt" | "le" | "gt" | "ge" => {
                    if args.len() != 2 {
                        return Err(CoreError::bad_config(format!("{f} 需要 2 个参数")));
                    }
                    let l = eval_v2_ast_on_grid(&args[0], times, vars, metas)?.as_num(n)?;
                    let r = eval_v2_ast_on_grid(&args[1], times, vars, metas)?.as_num(n)?;
                    let out = (0..n)
                        .map(|i| {
                            if l[i].is_finite() && r[i].is_finite() {
                                let res = match f {
                                    "lt" => l[i] < r[i],
                                    "le" => l[i] <= r[i],
                                    "gt" => l[i] > r[i],
                                    "ge" => l[i] >= r[i],
                                    _ => unreachable!(),
                                };
                                Some(res)
                            } else {
                                None
                            }
                        })
                        .collect();
                    Ok(EvalVec::Bool(out))
                }
                // ---- Three-valued logic ----
                "not" => {
                    if args.len() != 1 {
                        return Err(CoreError::bad_config("not 需要 1 个参数"));
                    }
                    let b = eval_v2_ast_on_grid(&args[0], times, vars, metas)?.as_bool()?;
                    Ok(EvalVec::Bool(b.into_iter().map(|x| x.map(|v| !v)).collect()))
                }
                "and" | "or" => {
                    if args.len() < 2 {
                        return Err(CoreError::bad_config(format!("{f} 至少需要 2 个参数")));
                    }
                    let mut acc = eval_v2_ast_on_grid(&args[0], times, vars, metas)?.as_bool()?;
                    for arg in &args[1..] {
                        let rhs = eval_v2_ast_on_grid(arg, times, vars, metas)?.as_bool()?;
                        for i in 0..n {
                            acc[i] = if f == "and" {
                                match (acc[i], rhs[i]) {
                                    (Some(false), _) | (_, Some(false)) => Some(false),
                                    (Some(true), Some(true)) => Some(true),
                                    _ => None,
                                }
                            } else {
                                match (acc[i], rhs[i]) {
                                    (Some(true), _) | (_, Some(true)) => Some(true),
                                    (Some(false), Some(false)) => Some(false),
                                    _ => None,
                                }
                            };
                        }
                    }
                    Ok(EvalVec::Bool(acc))
                }
                // ---- Math & Clamp ----
                "abs" | "sqrt" | "exp" | "log10" | "sin" | "cos" | "tan" | "asin" | "acos"
                | "atan" | "floor" | "ceil" | "sign" => {
                    if args.len() != 1 {
                        return Err(CoreError::bad_config(format!("{f} 需要 1 个参数")));
                    }
                    let a = eval_v2_ast_on_grid(&args[0], times, vars, metas)?.as_num(n)?;
                    let out = a
                        .into_iter()
                        .map(|x| {
                            if !x.is_finite() {
                                return f64::NAN;
                            }
                            let v = match f {
                                "abs" => x.abs(),
                                "sqrt" => if x < 0.0 { f64::NAN } else { x.sqrt() },
                                "exp" => x.exp(),
                                "log10" => if x <= 0.0 { f64::NAN } else { x.log10() },
                                "sin" => x.sin(),
                                "cos" => x.cos(),
                                "tan" => x.tan(),
                                "asin" => if (-1.0..=1.0).contains(&x) { x.asin() } else { f64::NAN },
                                "acos" => if (-1.0..=1.0).contains(&x) { x.acos() } else { f64::NAN },
                                "atan" => x.atan(),
                                "floor" => x.floor(),
                                "ceil" => x.ceil(),
                                "sign" => if x > 0.0 { 1.0 } else if x < 0.0 { -1.0 } else { 0.0 },
                                _ => unreachable!(),
                            };
                            if v.is_finite() { v } else { f64::NAN }
                        })
                        .collect();
                    Ok(EvalVec::Num(out))
                }
                "log" => {
                    if args.is_empty() || args.len() > 2 {
                        return Err(CoreError::bad_config("log 需要 1 或 2 个参数"));
                    }
                    let a = eval_v2_ast_on_grid(&args[0], times, vars, metas)?.as_num(n)?;
                    let base_ln = if args.len() == 2 {
                        let base = extract_const_number(&args[1], "log base")?;
                        if base <= 0.0 || (base - 1.0).abs() <= 1e-12 {
                            return Err(CoreError::bad_config("log 底数必须为正且不等于 1"));
                        }
                        Some(base.ln())
                    } else {
                        None
                    };
                    let out = a
                        .into_iter()
                        .map(|x| {
                            if !x.is_finite() || x <= 0.0 {
                                f64::NAN
                            } else {
                                let v = match base_ln {
                                    Some(bln) => x.ln() / bln,
                                    None => x.ln(),
                                };
                                if v.is_finite() { v } else { f64::NAN }
                            }
                        })
                        .collect();
                    Ok(EvalVec::Num(out))
                }
                "round" => {
                    if args.is_empty() || args.len() > 2 {
                        return Err(CoreError::bad_config("round 需要 1 或 2 个参数"));
                    }
                    let a = eval_v2_ast_on_grid(&args[0], times, vars, metas)?.as_num(n)?;
                    let digits = if args.len() == 2 {
                        let d = extract_const_int(&args[1], "round digits")?;
                        if !(-15..=15).contains(&d) {
                            return Err(CoreError::bad_config("round digits 必须在 -15..=15 内"));
                        }
                        d as i32
                    } else {
                        0
                    };
                    Ok(EvalVec::Num(a.into_iter().map(|x| round_half_away_from_zero(x, digits)).collect()))
                }
                "clip" => {
                    if args.len() != 3 {
                        return Err(CoreError::bad_config("clip 需要 3 个参数：clip(x, lo, hi)"));
                    }
                    let x = eval_v2_ast_on_grid(&args[0], times, vars, metas)?.as_num(n)?;
                    let lo = extract_const_number(&args[1], "clip lo")?;
                    let hi = extract_const_number(&args[2], "clip hi")?;
                    if lo > hi {
                        return Err(CoreError::bad_config("clip 参数要求 lo <= hi"));
                    }
                    Ok(EvalVec::Num(x.into_iter().map(|v| if v.is_finite() { v.clamp(lo, hi) } else { f64::NAN }).collect()))
                }
                // ---- Conditionals & Nulls ----
                "if" => {
                    if args.len() != 3 {
                        return Err(CoreError::bad_config("if 需要 3 个参数：if(cond, a, b)"));
                    }
                    let cond = eval_v2_ast_on_grid(&args[0], times, vars, metas)?.as_bool()?;
                    let a = eval_v2_ast_on_grid(&args[1], times, vars, metas)?.as_num(n)?;
                    let b = eval_v2_ast_on_grid(&args[2], times, vars, metas)?.as_num(n)?;
                    let out = (0..n)
                        .map(|i| match cond[i] {
                            Some(true) => a[i],
                            Some(false) => b[i],
                            None => f64::NAN,
                        })
                        .collect();
                    Ok(EvalVec::Num(out))
                }
                "ifs" => {
                    if args.len() < 2 || args.len() % 2 != 0 {
                        return Err(CoreError::bad_config("ifs 需要成对的 (cond, value) 参数"));
                    }
                    let pairs = args.len() / 2;
                    let mut conds = Vec::with_capacity(pairs);
                    let mut vals = Vec::with_capacity(pairs);
                    for p in 0..pairs {
                        conds.push(eval_v2_ast_on_grid(&args[2 * p], times, vars, metas)?.as_bool()?);
                        vals.push(eval_v2_ast_on_grid(&args[2 * p + 1], times, vars, metas)?.as_num(n)?);
                    }
                    let mut out = vec![f64::NAN; n];
                    for i in 0..n {
                        for p in 0..pairs {
                            match conds[p][i] {
                                Some(true) => {
                                    out[i] = vals[p][i];
                                    break;
                                }
                                Some(false) => continue,
                                None => {
                                    // Per spec §5.1: unknown condition blocks subsequent branches -> null
                                    out[i] = f64::NAN;
                                    break;
                                }
                            }
                        }
                    }
                    Ok(EvalVec::Num(out))
                }
                "fillna" => {
                    if args.len() != 2 {
                        return Err(CoreError::bad_config("fillna 需要 2 个参数：fillna(x, fallback)"));
                    }
                    let x = eval_v2_ast_on_grid(&args[0], times, vars, metas)?.as_num(n)?;
                    let fb = eval_v2_ast_on_grid(&args[1], times, vars, metas)?.as_num(n)?;
                    let out = (0..n)
                        .map(|i| if x[i].is_finite() { x[i] } else { fb[i] })
                        .collect();
                    Ok(EvalVec::Num(out))
                }
                "is_nan" => {
                    if args.len() != 1 {
                        return Err(CoreError::bad_config("is_nan 需要 1 个参数"));
                    }
                    let v = eval_v2_ast_on_grid(&args[0], times, vars, metas)?;
                    let out = match v {
                        EvalVec::Num(xs) => xs.into_iter().map(|x| Some(!x.is_finite())).collect(),
                        EvalVec::Bool(bs) => bs.into_iter().map(|b| Some(b.is_none())).collect(),
                        EvalVec::Str(_) => vec![Some(false); n],
                    };
                    Ok(EvalVec::Bool(out))
                }
                // ---- Time-series & Calculus ----
                "dt" => {
                    if !args.is_empty() {
                        return Err(CoreError::bad_config("dt() 不接受参数"));
                    }
                    let mut out = vec![f64::NAN; n];
                    for i in 1..n {
                        let d = times[i] - times[i - 1];
                        if d.is_finite() {
                            out[i] = d;
                        }
                    }
                    Ok(EvalVec::Num(out))
                }
                "shift" => {
                    if args.len() != 2 {
                        return Err(CoreError::bad_config("shift 需要 2 个参数：shift(x, n)"));
                    }
                    let x = eval_v2_ast_on_grid(&args[0], times, vars, metas)?.as_num(n)?;
                    let k = extract_const_int(&args[1], "shift n")?;
                    if k.abs() > MAX_SHIFT_N {
                        return Err(CoreError::bad_config(format!("shift 步长绝对值超过上限 {MAX_SHIFT_N}")));
                    }
                    let mut out = vec![f64::NAN; n];
                    for i in 0..n {
                        let src = (i as i64) - k;
                        if src >= 0 && (src as usize) < n {
                            out[i] = x[src as usize];
                        }
                    }
                    Ok(EvalVec::Num(out))
                }
                "diff" => {
                    // v2 diff(x): first-order value difference x[i] - x[i-1] (NOT derivative; rate(x) is derivative)
                    if args.len() != 1 {
                        return Err(CoreError::bad_config("diff 需要 1 个参数"));
                    }
                    let x = eval_v2_ast_on_grid(&args[0], times, vars, metas)?.as_num(n)?;
                    let mut out = vec![f64::NAN; n];
                    for i in 1..n {
                        if x[i].is_finite() && x[i - 1].is_finite() {
                            let d = x[i] - x[i - 1];
                            if d.is_finite() {
                                out[i] = d;
                            }
                        }
                    }
                    Ok(EvalVec::Num(out))
                }
                "rate" => {
                    if args.len() != 1 {
                        return Err(CoreError::bad_config("rate 需要 1 个参数"));
                    }
                    let x = eval_v2_ast_on_grid(&args[0], times, vars, metas)?.as_num(n)?;
                    let mut out = vec![f64::NAN; n];
                    for i in 1..n {
                        let dt = times[i] - times[i - 1];
                        if dt > 0.0 && dt.is_finite() && x[i].is_finite() && x[i - 1].is_finite() {
                            let r = (x[i] - x[i - 1]) / dt;
                            if r.is_finite() {
                                out[i] = r;
                            }
                        }
                    }
                    Ok(EvalVec::Num(out))
                }
                "cumsum" => {
                    if args.len() != 1 {
                        return Err(CoreError::bad_config("cumsum 需要 1 个参数"));
                    }
                    let x = eval_v2_ast_on_grid(&args[0], times, vars, metas)?.as_num(n)?;
                    let mut out = vec![f64::NAN; n];
                    let mut acc = 0.0f64;
                    for i in 0..n {
                        if x[i].is_finite() {
                            acc += x[i];
                            out[i] = if acc.is_finite() { acc } else { f64::NAN };
                        }
                    }
                    Ok(EvalVec::Num(out))
                }
                "cumtrapz" => {
                    if args.len() != 1 {
                        return Err(CoreError::bad_config("cumtrapz 需要 1 个参数"));
                    }
                    let x = eval_v2_ast_on_grid(&args[0], times, vars, metas)?.as_num(n)?;
                    let mut out = vec![f64::NAN; n];
                    let mut acc = 0.0f64;
                    let mut prev_valid: Option<(f64, f64)> = None;
                    for i in 0..n {
                        let v = x[i];
                        if v.is_finite() {
                            if let Some((pt, pv)) = prev_valid {
                                let dt = times[i] - pt;
                                if dt > 0.0 && dt.is_finite() {
                                    acc += 0.5 * (pv + v) * dt;
                                }
                            }
                            out[i] = if acc.is_finite() { acc } else { f64::NAN };
                            prev_valid = Some((times[i], v));
                        } else {
                            // Per spec §5.2: missing emits null, accumulator preserved, no integration across gap
                            prev_valid = None;
                        }
                    }
                    Ok(EvalVec::Num(out))
                }
                "lowpass" => {
                    if args.len() != 2 {
                        return Err(CoreError::bad_config("lowpass 需要 2 个参数：lowpass(x, tau_s)"));
                    }
                    let x = eval_v2_ast_on_grid(&args[0], times, vars, metas)?.as_num(n)?;
                    let tau = extract_const_number(&args[1], "lowpass tau")?;
                    if tau < 0.0 {
                        return Err(CoreError::bad_config("lowpass 时间常数 tau 必须 >= 0"));
                    }
                    if tau == 0.0 {
                        return Ok(EvalVec::Num(x));
                    }
                    let mut out = vec![f64::NAN; n];
                    let mut state: Option<(f64, f64)> = None;
                    for i in 0..n {
                        let v = x[i];
                        if !v.is_finite() {
                            state = None;
                            continue;
                        }
                        let y = match state {
                            None => v,
                            Some((pt, py)) => {
                                let dt = (times[i] - pt).max(0.0);
                                let alpha = 1.0 - (-dt / tau).exp();
                                py + alpha * (v - py)
                            }
                        };
                        out[i] = y;
                        state = Some((times[i], y));
                    }
                    Ok(EvalVec::Num(out))
                }
                "delay" => {
                    if args.len() != 2 {
                        return Err(CoreError::bad_config("delay 需要 2 个参数：delay(x, seconds)"));
                    }
                    let x = eval_v2_ast_on_grid(&args[0], times, vars, metas)?.as_num(n)?;
                    let sec = extract_const_number(&args[1], "delay seconds")?;
                    let mut out = vec![f64::NAN; n];
                    let mut j = 0usize;
                    for i in 0..n {
                        let target = times[i] - sec;
                        while j + 1 < n && times[j + 1] <= target + SAME_TS_EPS {
                            j += 1;
                        }
                        if sec >= 0.0 {
                            if n > 0 && times[j] <= target + SAME_TS_EPS {
                                out[i] = x[j];
                            }
                        } else {
                            let idx = times.partition_point(|&t| t <= target + SAME_TS_EPS);
                            if idx > 0 {
                                out[i] = x[idx - 1];
                            }
                        }
                    }
                    Ok(EvalVec::Num(out))
                }
                // ---- Rolling windows ----
                "rolling_mean" | "rolling_median" | "rolling_min" | "rolling_max" | "rolling_std" => {
                    if args.len() != 2 {
                        return Err(CoreError::bad_config(format!("{f} 需要 2 个参数：{f}(x, window)")));
                    }
                    let x = eval_v2_ast_on_grid(&args[0], times, vars, metas)?.as_num(n)?;
                    Ok(EvalVec::Num(eval_rolling(f, times, &x, &args[1])?))
                }
                // ---- Cross-column row aggregations ----
                "row_min" | "row_max" | "row_mean" | "row_std" | "row_sum" | "spread" => {
                    if args.is_empty() {
                        return Err(CoreError::bad_config(format!("{f} 至少需要 1 个参数")));
                    }
                    let mut cols: Vec<Vec<f64>> = Vec::with_capacity(args.len());
                    for arg in args {
                        cols.push(eval_v2_ast_on_grid(arg, times, vars, metas)?.as_num(n)?);
                    }
                    let mut out = vec![f64::NAN; n];
                    for i in 0..n {
                        let mut cnt = 0usize;
                        let mut mn = f64::INFINITY;
                        let mut mx = f64::NEG_INFINITY;
                        let mut sum = 0.0f64;
                        let mut sum_sq = 0.0f64;
                        for col in &cols {
                            let v = col[i];
                            if v.is_finite() {
                                cnt += 1;
                                if v < mn { mn = v; }
                                if v > mx { mx = v; }
                                sum += v;
                                sum_sq += v * v;
                            }
                        }
                        if cnt > 0 {
                            out[i] = match f {
                                "row_min" => mn,
                                "row_max" => mx,
                                "row_sum" => sum,
                                "row_mean" => sum / cnt as f64,
                                "row_std" => {
                                    let mean = sum / cnt as f64;
                                    (sum_sq / cnt as f64 - mean * mean).max(0.0).sqrt()
                                }
                                "spread" => mx - mn,
                                _ => unreachable!(),
                            };
                        }
                    }
                    Ok(EvalVec::Num(out))
                }
                _ => Err(CoreError::bad_config(format!("不支持的 v2 函数：{f:?}"))),
            }
        }
    }
}

/// Convert boolean condition mask over aligned timestamps into merged non-overlapping segments.
///
/// Matches spec §2.2 & §4:
/// - True run `a..=b` produces `[times[a], times[b + 1])` (`end_inclusive=false`) when `b + 1 < n`
///   and the gap `times[b + 1] - times[b]` does not exceed `max_gap_s`;
/// - When `b == n - 1` (final sample true) or `max_gap_s` breaks the hold, `end = times[b]` with
///   `end_inclusive = true` so no duration is fabricated past the final sample.
pub fn extract_filter_segments(
    times: &[f64],
    mask: &[Option<bool>],
    max_gap_s: Option<f64>,
) -> (Vec<V2Segment>, u64) {
    let n = times.len().min(mask.len());
    let mut segs: Vec<V2Segment> = Vec::new();
    let mut matched_rows: u64 = 0;
    let mut i = 0usize;

    while i < n {
        if mask[i] != Some(true) {
            i += 1;
            continue;
        }
        let a = i;
        while i < n && mask[i] == Some(true) {
            matched_rows += 1;
            i += 1;
        }
        let b = i - 1;
        let seg_start = times[a];
        let (seg_end, end_inc) = if b + 1 < n {
            let next_t = times[b + 1];
            let gap_ok = match max_gap_s {
                Some(g) => (next_t - times[b]) <= g,
                None => true,
            };
            if gap_ok && next_t > times[b] {
                (next_t, false)
            } else {
                (times[b], true)
            }
        } else {
            (times[b], true)
        };
        segs.push(V2Segment {
            start: seg_start,
            end: seg_end,
            duration: (seg_end - seg_start).max(0.0),
            end_inclusive: end_inc,
        });
    }

    (merge_segments(segs), matched_rows)
}

/// Merge touching or overlapping sorted segments cleanly.
pub fn merge_segments(mut segs: Vec<V2Segment>) -> Vec<V2Segment> {
    if segs.len() <= 1 {
        return segs;
    }
    segs.sort_by(|a, b| a.start.total_cmp(&b.start).then_with(|| a.end.total_cmp(&b.end)));
    let mut out: Vec<V2Segment> = Vec::with_capacity(segs.len());
    for seg in segs {
        if let Some(prev) = out.last_mut() {
            let touches = seg.start < prev.end - SAME_TS_EPS
                || ((seg.start - prev.end).abs() <= SAME_TS_EPS && (prev.end_inclusive || seg.end >= seg.start));
            if touches {
                if seg.end > prev.end + SAME_TS_EPS {
                    prev.end = seg.end;
                    prev.end_inclusive = seg.end_inclusive;
                } else if (seg.end - prev.end).abs() <= SAME_TS_EPS {
                    prev.end_inclusive = prev.end_inclusive || seg.end_inclusive;
                }
                prev.duration = (prev.end - prev.start).max(0.0);
                continue;
            }
        }
        out.push(seg);
    }
    out
}

/// Intersect a list of parent segments with a closed `[win_lo, win_hi]` query window.
pub fn intersect_segments_with_window(
    parent_segments: Option<&[V2Segment]>,
    win_lo: f64,
    win_hi: f64,
) -> Vec<V2Segment> {
    match parent_segments {
        None => vec![V2Segment {
            start: win_lo,
            end: win_hi,
            duration: if win_lo.is_finite() && win_hi.is_finite() {
                (win_hi - win_lo).max(0.0)
            } else {
                0.0
            },
            end_inclusive: true,
        }],
        Some(segs) => {
            let mut out = Vec::new();
            for s in segs {
                let lo = s.start.max(win_lo);
                let (hi, end_inc) = if win_hi < s.end - SAME_TS_EPS {
                    (win_hi, true)
                } else if (win_hi - s.end).abs() <= SAME_TS_EPS {
                    (s.end, s.end_inclusive)
                } else {
                    (s.end, s.end_inclusive)
                };
                if lo > hi + SAME_TS_EPS {
                    continue;
                }
                if (lo - hi).abs() <= SAME_TS_EPS && !end_inc {
                    continue;
                }
                out.push(V2Segment {
                    start: lo,
                    end: hi,
                    duration: (hi - lo).max(0.0),
                    end_inclusive: end_inc,
                });
            }
            out
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn v2_three_valued_logic_and_enum_cmp() {
        let times = vec![0.0, 1.0, 2.0, 3.0];
        let mut vars = HashMap::new();
        // raw codes: 0="Standby", 1="Drive", 99=unknown, NaN=missing
        vars.insert("m".to_string(), vec![0.0, 1.0, 99.0, f64::NAN]);
        let mut metas = HashMap::new();
        metas.insert(
            "m".to_string(),
            SignalEnumMeta {
                enum_values: vec![(0, "Standby".into()), (1, "Drive".into())],
                factor: 1.0,
                offset: 0.0,
            },
        );
        let ast = V2Ast::Call {
            fn_name: "eq".into(),
            args: vec![
                V2Ast::Var { key: "m".into() },
                V2Ast::Const { value: V2Const::Str("Drive".into()) },
            ],
        };
        let res = eval_v2_ast_on_grid(&ast, &times, &vars, &metas).unwrap().as_bool().unwrap();
        assert_eq!(res, vec![Some(false), Some(true), None, None]);
    }

    #[test]
    fn v2_filter_segment_boundaries_and_final_point() {
        let times: Vec<f64> = (0..=25).map(|i| i as f64).collect();
        // True at 10..=19 (10 rows), false at 20 -> [10, 20) end_inclusive=false;
        // Single true at final index 25 -> [25, 25] end_inclusive=true (duration=0)
        let mut mask = vec![Some(false); times.len()];
        for i in 10..=19 {
            mask[i] = Some(true);
        }
        mask[25] = Some(true);
        let (segs, rows) = extract_filter_segments(&times, &mask, None);
        assert_eq!(rows, 11);
        assert_eq!(segs.len(), 2);
        assert_eq!(segs[0].start, 10.0);
        assert_eq!(segs[0].end, 20.0);
        assert_eq!(segs[0].duration, 10.0);
        assert!(!segs[0].end_inclusive);
        assert_eq!(segs[1].start, 25.0);
        assert_eq!(segs[1].end, 25.0);
        assert_eq!(segs[1].duration, 0.0);
        assert!(segs[1].end_inclusive);
    }

    #[test]
    fn v2_diff_vs_rate_and_rolling_duration() {
        let times = vec![0.0, 0.5, 1.5, 3.5];
        let mut vars = HashMap::new();
        vars.insert("x".into(), vec![10.0, 12.0, 16.0, 20.0]);
        let metas = HashMap::new();
        let diff_ast = V2Ast::Call { fn_name: "diff".into(), args: vec![V2Ast::Var { key: "x".into() }] };
        let rate_ast = V2Ast::Call { fn_name: "rate".into(), args: vec![V2Ast::Var { key: "x".into() }] };
        let d = eval_v2_ast_on_grid(&diff_ast, &times, &vars, &metas).unwrap().as_num(4).unwrap();
        let r = eval_v2_ast_on_grid(&rate_ast, &times, &vars, &metas).unwrap().as_num(4).unwrap();
        assert!(d[0].is_nan() && r[0].is_nan());
        assert_eq!(d[1], 2.0);
        assert_eq!(r[1], 4.0); // 2.0 / 0.5
        assert_eq!(d[2], 4.0);
        assert_eq!(r[2], 4.0); // 4.0 / 1.0
        assert_eq!(d[3], 4.0);
        assert_eq!(r[3], 2.0); // 4.0 / 2.0

        // rolling_mean(x, "2s") over (t-2, t]: at t=3.5 only (1.5, 3.5] -> index 3 only (since 1.5 <= 3.5-2.0)
        let roll_ast = V2Ast::Call {
            fn_name: "rolling_mean".into(),
            args: vec![V2Ast::Var { key: "x".into() }, V2Ast::Const { value: V2Const::Str("2s".into()) }],
        };
        let rm = eval_v2_ast_on_grid(&roll_ast, &times, &vars, &metas).unwrap().as_num(4).unwrap();
        assert_eq!(rm[0], 10.0);
        assert_eq!(rm[1], 11.0);
        assert_eq!(rm[2], (10.0 + 12.0 + 16.0) / 3.0);
        assert_eq!(rm[3], 20.0);
    }

    #[test]
    fn v2_all_five_excel_categories_nulls_and_gaps() {
        let times = vec![0.0, 1.0, 2.0, 3.0, 4.0];
        let mut vars = HashMap::new();
        vars.insert("a".into(), vec![1.0, f64::NAN, 4.0, 9.0, 16.0]);
        vars.insert("b".into(), vec![2.0, 3.0, 0.0, 3.0, 4.0]);
        let metas = HashMap::new();

        // 1. div by zero -> NaN, fillna replaces NaN, is_nan detects NaN
        let div_ast = V2Ast::Call { fn_name: "div".into(), args: vec![V2Ast::Var { key: "a".into() }, V2Ast::Var { key: "b".into() }] };
        let dv = eval_v2_ast_on_grid(&div_ast, &times, &vars, &metas).unwrap().as_num(5).unwrap();
        assert_eq!(dv[0], 0.5);
        assert!(dv[1].is_nan()); // NaN / 3
        assert!(dv[2].is_nan()); // 4 / 0
        assert_eq!(dv[3], 3.0);
        assert_eq!(dv[4], 4.0);

        // 2. cumtrapz preserves accumulator across NaN without integrating across the gap
        let ct_ast = V2Ast::Call { fn_name: "cumtrapz".into(), args: vec![V2Ast::Var { key: "a".into() }] };
        let ct = eval_v2_ast_on_grid(&ct_ast, &times, &vars, &metas).unwrap().as_num(5).unwrap();
        assert_eq!(ct[0], 0.0);
        assert!(ct[1].is_nan());
        assert_eq!(ct[2], 0.0); // restarts after gap without adding area over [0, 2]
        assert_eq!(ct[3], 6.5); // 0 + 0.5*(4+9)*1
        assert_eq!(ct[4], 19.0); // 6.5 + 0.5*(9+16)*1

        // 3. ifs: unknown condition blocks later branches
        let ifs_ast = V2Ast::Call {
            fn_name: "ifs".into(),
            args: vec![
                V2Ast::Call { fn_name: "gt".into(), args: vec![V2Ast::Var { key: "a".into() }, V2Ast::Const { value: V2Const::Number(5.0) }] },
                V2Ast::Const { value: V2Const::Number(100.0) },
                V2Ast::Const { value: V2Const::Bool(true) },
                V2Ast::Const { value: V2Const::Number(1.0) },
            ],
        };
        let iv = eval_v2_ast_on_grid(&ifs_ast, &times, &vars, &metas).unwrap().as_num(5).unwrap();
        assert_eq!(iv[0], 1.0);
        assert!(iv[1].is_nan()); // a[1] is NaN -> cond unknown -> blocked!
        assert_eq!(iv[2], 1.0);
        assert_eq!(iv[3], 100.0);
        assert_eq!(iv[4], 100.0);

        // 4. shift(b, 1) and shift(b, -1)
        let sh_pos = eval_v2_ast_on_grid(
            &V2Ast::Call { fn_name: "shift".into(), args: vec![V2Ast::Var { key: "b".into() }, V2Ast::Const { value: V2Const::Number(1.0) }] },
            &times, &vars, &metas,
        ).unwrap().as_num(5).unwrap();
        assert!(sh_pos[0].is_nan() && sh_pos[1] == 2.0 && sh_pos[4] == 3.0);

        // 5. row_max / row_min skip NaN
        let rmax = eval_v2_ast_on_grid(
            &V2Ast::Call { fn_name: "row_max".into(), args: vec![V2Ast::Var { key: "a".into() }, V2Ast::Var { key: "b".into() }] },
            &times, &vars, &metas,
        ).unwrap().as_num(5).unwrap();
        assert_eq!(rmax, vec![2.0, 3.0, 4.0, 9.0, 16.0]);

        // 6. rolling_median(b, 3)
        let rmed = eval_v2_ast_on_grid(
            &V2Ast::Call { fn_name: "rolling_median".into(), args: vec![V2Ast::Var { key: "b".into() }, V2Ast::Const { value: V2Const::Number(3.0) }] },
            &times, &vars, &metas,
        ).unwrap().as_num(5).unwrap();
        assert_eq!(rmed, vec![2.0, 2.5, 2.0, 3.0, 3.0]);
    }
}
