//! v0.11：Rust 侧原始样本级计算信号引擎（时间对齐 + 表达式树求值 + 状态算子）。
//!
//! 关键不变量：
//! * 一律在原始解码样本 `(raw_t, f64)` 上执行对齐与求值，绝不拿抽稀后的桶做减法/微分；
//! * 默认对齐语义与 CANalyzer / CAPL `on signal` 一致（`union`：任一输入更新即触发重算，
//!   其余输入零阶保持，全部输入均出现首值后开始输出；同一时间戳合并为单个样本）；
//! * 同时支持按指定触发信号（`trigger`）与固定周期重采样（`fixed`）；
//! * 表达式树由 Python 侧经 `ast` 白名单编译成 JSON 传入，零脚本注入面。

use std::cmp::Ordering;
use std::collections::{BTreeSet, BinaryHeap, HashMap};

use serde::Deserialize;

use crate::error::CoreError;

/// 固定周期重采样输出点数硬上限（防止用户输入极端频率导致 OOM）。
const MAX_FIXED_POINTS: usize = 5_000_000;
/// 同一时间戳合并容差（1 纳秒）。
const SAME_TS_EPS: f64 = 1e-9;
/// 计算信号 JSON 规范大小上限（128 KiB，与 AI_INTERFACE_SPEC §2 对齐）。
pub const MAX_SPEC_JSON_BYTES: usize = 128 * 1024;
/// JSON 原始嵌套深度上限（迭代扫描，先于 serde_json 反序列化阻断深层恶意输入）。
pub const MAX_JSON_NESTING_DEPTH: usize = 64;
/// AST 最大逻辑深度（与 AI_INTERFACE_SPEC §2 对齐）。
pub const MAX_AST_DEPTH: usize = 32;
/// AST 最大节点数（与 AI_INTERFACE_SPEC §2 对齐）。
pub const MAX_AST_NODES: usize = 1024;
/// 滑动平均最大窗口点数。
pub const MAX_MOVAVG_WINDOW: usize = 100_000;
/// 固定采样率上限（Hz）。
const MAX_FIXED_HZ: f64 = 1_000_000.0;
/// 信号 key 最大长度。
const MAX_KEY_BYTES: usize = 512;

#[derive(Debug, Clone, Deserialize)]
#[serde(tag = "mode", rename_all = "snake_case")]
pub enum AlignMode {
    /// 默认：所有输入时间戳并集，任一输入更新即重算，其余输入 ZOH（同 CANalyzer / CAPL）。
    Union,
    /// 仅在指定触发信号更新的时刻重算，其余输入 ZOH。
    Trigger { key: String },
    /// 固定周期均匀网格重采样（Hz），所有输入 ZOH。
    Fixed { hz: f64 },
}

impl Default for AlignMode {
    fn default() -> Self {
        Self::Union
    }
}

#[derive(Debug, Clone, Deserialize)]
#[serde(tag = "op", rename_all = "snake_case")]
pub enum ExprNode {
    Const { value: f64 },
    Var { key: String },
    Unary { fn_name: String, arg: Box<ExprNode> },
    Binary { fn_name: String, left: Box<ExprNode>, right: Box<ExprNode> },
    Ternary { fn_name: String, a: Box<ExprNode>, b: Box<ExprNode>, c: Box<ExprNode> },
    /// 微分 d(arg)/dt
    Diff { arg: Box<ExprNode> },
    /// 梯形积分 ∫ arg dt
    Integral { arg: Box<ExprNode> },
    /// 一阶低通滤波 lowpass(arg, tau_s)
    Lowpass { arg: Box<ExprNode>, tau: f64 },
    /// 滑动平均 movavg(arg, window_n)
    Movavg { arg: Box<ExprNode>, window: usize },
    /// 时间延迟 delay(arg, delay_s)
    Delay { arg: Box<ExprNode>, seconds: f64 },
}

#[derive(Debug, Clone, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ComputedSpec {
    pub key: String,
    pub name: String,
    #[serde(default)]
    pub unit: Option<String>,
    #[serde(default)]
    pub expr_text: String,
    #[serde(default)]
    pub align: AlignMode,
    pub ast: ExprNode,
}

const ALLOWED_UNARY_FNS: &[&str] = &[
    "neg", "pos", "not", "abs", "sqrt", "exp", "log", "log10", "sin", "cos", "tan", "asin",
    "acos", "atan", "floor", "ceil", "round",
];

const ALLOWED_BINARY_FNS: &[&str] = &[
    "add", "sub", "mul", "div", "pow", "mod", "min", "max", "atan2", "lt", "le", "gt", "ge",
    "eq", "ne", "and", "or",
];

const ALLOWED_TERNARY_FNS: &[&str] = &["where", "clip"];

/// 迭代检查 JSON 字节数与最大嵌套深度（零递归，先于反序列化拦截恶意深层 JSON）。
pub fn check_json_bounds(raw: &str, max_bytes: usize, max_depth: usize) -> Result<(), CoreError> {
    if raw.len() > max_bytes {
        return Err(CoreError::bad_config(format!(
            "JSON 载荷体积超限：{} 字节（上限 {} 字节）",
            raw.len(),
            max_bytes
        )));
    }
    let mut depth: usize = 0;
    let mut in_string = false;
    let mut escaped = false;
    for b in raw.bytes() {
        if in_string {
            if escaped {
                escaped = false;
            } else if b == b'\\' {
                escaped = true;
            } else if b == b'"' {
                in_string = false;
            }
            continue;
        }
        match b {
            b'"' => in_string = true,
            b'{' | b'[' => {
                depth += 1;
                if depth > max_depth {
                    return Err(CoreError::bad_config(format!(
                        "JSON 嵌套深度超过安全上限（max_depth={max_depth}）"
                    )));
                }
            }
            b'}' | b']' => {
                depth = depth.saturating_sub(1);
            }
            _ => {}
        }
    }
    Ok(())
}

/// 迭代校验 AST 深度、总节点数、白名单函数名与字面量参数范围。
pub fn validate_ast(root: &ExprNode) -> Result<(usize, usize), CoreError> {
    let mut stack: Vec<(&ExprNode, usize)> = vec![(root, 1)];
    let mut max_depth: usize = 0;
    let mut nodes: usize = 0;

    while let Some((node, depth)) = stack.pop() {
        if depth > MAX_AST_DEPTH {
            return Err(CoreError::bad_config(format!(
                "表达式 AST 深度超限：超过上限 {MAX_AST_DEPTH}"
            )));
        }
        nodes += 1;
        if nodes > MAX_AST_NODES {
            return Err(CoreError::bad_config(format!(
                "表达式 AST 节点数超限：超过上限 {MAX_AST_NODES}"
            )));
        }
        if depth > max_depth {
            max_depth = depth;
        }
        match node {
            ExprNode::Const { value } => {
                if !value.is_finite() {
                    return Err(CoreError::bad_config("表达式常量必须为有限数值"));
                }
            }
            ExprNode::Var { key } => {
                let k = key.trim();
                if k.is_empty() || k.len() > MAX_KEY_BYTES {
                    return Err(CoreError::bad_config("表达式变量 key 非法或超长"));
                }
            }
            ExprNode::Unary { fn_name, arg } => {
                if !ALLOWED_UNARY_FNS.contains(&fn_name.as_str()) {
                    return Err(CoreError::bad_config(format!(
                        "不支持的一元函数：`{fn_name}`"
                    )));
                }
                stack.push((arg, depth + 1));
            }
            ExprNode::Binary {
                fn_name,
                left,
                right,
            } => {
                if !ALLOWED_BINARY_FNS.contains(&fn_name.as_str()) {
                    return Err(CoreError::bad_config(format!(
                        "不支持的二元函数：`{fn_name}`"
                    )));
                }
                stack.push((right, depth + 1));
                stack.push((left, depth + 1));
            }
            ExprNode::Ternary { fn_name, a, b, c } => {
                if !ALLOWED_TERNARY_FNS.contains(&fn_name.as_str()) {
                    return Err(CoreError::bad_config(format!(
                        "不支持的三元函数：`{fn_name}`"
                    )));
                }
                stack.push((c, depth + 1));
                stack.push((b, depth + 1));
                stack.push((a, depth + 1));
            }
            ExprNode::Diff { arg } | ExprNode::Integral { arg } => {
                stack.push((arg, depth + 1));
            }
            ExprNode::Lowpass { arg, tau } => {
                if !tau.is_finite() || *tau < 0.0 {
                    return Err(CoreError::bad_config("lowpass 时间常数 tau 必须为非负有限值"));
                }
                stack.push((arg, depth + 1));
            }
            ExprNode::Movavg { arg, window } => {
                if *window == 0 || *window > MAX_MOVAVG_WINDOW {
                    return Err(CoreError::bad_config(format!(
                        "movavg 窗口点数必须在 1..={MAX_MOVAVG_WINDOW} 之间"
                    )));
                }
                stack.push((arg, depth + 1));
            }
            ExprNode::Delay { arg, seconds } => {
                if !seconds.is_finite() {
                    return Err(CoreError::bad_config("delay 时长必须为有限数值"));
                }
                stack.push((arg, depth + 1));
            }
        }
    }
    Ok((max_depth, nodes))
}

/// 校验完整的 `ComputedSpec`（字段长度、对齐模式与 AST 白名单/资源上限）。
pub fn validate_spec(spec: &ComputedSpec) -> Result<(), CoreError> {
    if spec.key.trim().is_empty() || spec.key.len() > MAX_KEY_BYTES {
        return Err(CoreError::bad_config("计算信号 key 为空或超过长度上限"));
    }
    if spec.name.trim().is_empty() || spec.name.len() > MAX_KEY_BYTES {
        return Err(CoreError::bad_config("计算信号名称为空或超过长度上限"));
    }
    match &spec.align {
        AlignMode::Union => {}
        AlignMode::Trigger { key } => {
            if key.trim().is_empty() || key.len() > MAX_KEY_BYTES {
                return Err(CoreError::bad_config("trigger 对齐模式缺少合法触发信号 key"));
            }
        }
        AlignMode::Fixed { hz } => {
            if !hz.is_finite() || *hz <= 0.0 || *hz > MAX_FIXED_HZ {
                return Err(CoreError::bad_config(format!(
                    "fixed 对齐采样率必须处于 (0, {MAX_FIXED_HZ}] Hz"
                )));
            }
        }
    }
    validate_ast(&spec.ast)?;
    Ok(())
}

/// 解析并严格校验计算信号 JSON 规范（大小、嵌套深度、字段白名单与 AST 上限）。
pub fn parse_computed_spec(raw_json: &str) -> Result<ComputedSpec, CoreError> {
    check_json_bounds(raw_json, MAX_SPEC_JSON_BYTES, MAX_JSON_NESTING_DEPTH)?;
    let spec: ComputedSpec = serde_json::from_str(raw_json)
        .map_err(|err| CoreError::bad_config(format!("计算信号 JSON 规范解析失败：{err}")))?;
    validate_spec(&spec)?;
    Ok(spec)
}

/// 递归收集表达式树中引用的全部信号 key（含触发信号）。
pub fn collect_referenced_keys(spec: &ComputedSpec) -> Vec<String> {
    let mut keys = BTreeSet::new();
    collect_ast_keys(&spec.ast, &mut keys);
    if let AlignMode::Trigger { key } = &spec.align {
        if !key.trim().is_empty() {
            keys.insert(key.clone());
        }
    }
    keys.into_iter().collect()
}

fn collect_ast_keys(node: &ExprNode, out: &mut BTreeSet<String>) {
    match node {
        ExprNode::Const { .. } => {}
        ExprNode::Var { key } => {
            if !key.trim().is_empty() {
                out.insert(key.clone());
            }
        }
        ExprNode::Unary { arg, .. }
        | ExprNode::Diff { arg }
        | ExprNode::Integral { arg }
        | ExprNode::Lowpass { arg, .. }
        | ExprNode::Movavg { arg, .. }
        | ExprNode::Delay { arg, .. } => collect_ast_keys(arg, out),
        ExprNode::Binary { left, right, .. } => {
            collect_ast_keys(left, out);
            collect_ast_keys(right, out);
        }
        ExprNode::Ternary { a, b, c, .. } => {
            collect_ast_keys(a, out);
            collect_ast_keys(b, out);
            collect_ast_keys(c, out);
        }
    }
}

/// Min-heap 条目（用于 k 路归并时间戳）。
#[derive(Debug, Clone, Copy)]
struct HeapItem {
    t: f64,
    stream_idx: usize,
    sample_idx: usize,
}

impl PartialEq for HeapItem {
    fn eq(&self, other: &Self) -> bool {
        self.t.to_bits() == other.t.to_bits()
            && self.stream_idx == other.stream_idx
            && self.sample_idx == other.sample_idx
    }
}

impl Eq for HeapItem {}

impl PartialOrd for HeapItem {
    fn partial_cmp(&self, other: &Self) -> Option<Ordering> {
        Some(self.cmp(other))
    }
}

impl Ord for HeapItem {
    fn cmp(&self, other: &Self) -> Ordering {
        // BinaryHeap 是最大堆，翻转比较使最小时间戳在堆顶
        other
            .t
            .total_cmp(&self.t)
            .then_with(|| other.stream_idx.cmp(&self.stream_idx))
            .then_with(|| other.sample_idx.cmp(&self.sample_idx))
    }
}

/// 对多路原始样本流做时间对齐，返回 `(aligned_times, aligned_vars)`。
pub fn align_streams(
    keys: &[String],
    raw_streams: &HashMap<String, Vec<(f64, f64)>>,
    mode: &AlignMode,
) -> Result<(Vec<f64>, HashMap<String, Vec<f64>>), CoreError> {
    if keys.is_empty() {
        return Ok((Vec::new(), HashMap::new()));
    }
    let mut slices: Vec<&[(f64, f64)]> = Vec::with_capacity(keys.len());
    for key in keys {
        let Some(stream) = raw_streams.get(key) else {
            return Err(CoreError::bad_config(format!(
                "计算信号缺少输入流：{key}"
            )));
        };
        if stream.is_empty() {
            return Ok((Vec::new(), HashMap::new()));
        }
        slices.push(stream.as_slice());
    }

    match mode {
        AlignMode::Union => align_union(keys, &slices),
        AlignMode::Trigger { key: trigger_key } => align_trigger(keys, &slices, trigger_key),
        AlignMode::Fixed { hz } => align_fixed(keys, &slices, *hz),
    }
}

fn align_union(
    keys: &[String],
    slices: &[&[(f64, f64)]],
) -> Result<(Vec<f64>, HashMap<String, Vec<f64>>), CoreError> {
    let k = keys.len();
    if k == 1 {
        let s = slices[0];
        let mut ts = Vec::with_capacity(s.len());
        let mut vs = Vec::with_capacity(s.len());
        for &(t, v) in s {
            if t.is_finite() && v.is_finite() {
                ts.push(t);
                vs.push(v);
            }
        }
        let mut vars = HashMap::with_capacity(1);
        vars.insert(keys[0].clone(), vs);
        return Ok((ts, vars));
    }

    let mut heap: BinaryHeap<HeapItem> = BinaryHeap::with_capacity(k);
    for (s_idx, s) in slices.iter().enumerate() {
        if let Some((pos, &(t, _))) = s
            .iter()
            .enumerate()
            .find(|(_, &(t, v))| t.is_finite() && v.is_finite())
        {
            heap.push(HeapItem {
                t,
                stream_idx: s_idx,
                sample_idx: pos,
            });
        } else {
            return Ok((Vec::new(), HashMap::new()));
        }
    }

    let max_len = slices.iter().map(|s| s.len()).max().unwrap_or(0);
    let mut out_t: Vec<f64> = Vec::with_capacity(max_len);
    let mut out_cols: Vec<Vec<f64>> = (0..k).map(|_| Vec::with_capacity(max_len)).collect();
    let mut latest: Vec<f64> = vec![f64::NAN; k];
    let mut seen: Vec<bool> = vec![false; k];
    let mut seen_count: usize = 0;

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
            let s = slices[item.stream_idx];
            latest[item.stream_idx] = s[item.sample_idx].1;
            if !seen[item.stream_idx] {
                seen[item.stream_idx] = true;
                seen_count += 1;
            }
            // 推进该流到下一个有限样本
            let mut next_idx = item.sample_idx + 1;
            while next_idx < s.len() {
                let (nt, nv) = s[next_idx];
                if nt.is_finite() && nv.is_finite() {
                    heap.push(HeapItem {
                        t: nt,
                        stream_idx: item.stream_idx,
                        sample_idx: next_idx,
                    });
                    break;
                }
                next_idx += 1;
            }
        }
        if seen_count == k {
            out_t.push(cur_t);
            for i in 0..k {
                out_cols[i].push(latest[i]);
            }
        }
    }

    let mut vars = HashMap::with_capacity(k);
    for (i, key) in keys.iter().enumerate() {
        vars.insert(key.clone(), std::mem::take(&mut out_cols[i]));
    }
    Ok((out_t, vars))
}

fn align_trigger(
    keys: &[String],
    slices: &[&[(f64, f64)]],
    trigger_key: &str,
) -> Result<(Vec<f64>, HashMap<String, Vec<f64>>), CoreError> {
    let k = keys.len();
    let Some(trig_idx) = keys.iter().position(|x| x == trigger_key) else {
        return Err(CoreError::bad_config(format!(
            "触发信号 `{trigger_key}` 不在输入信号列表中"
        )));
    };
    let trig = slices[trig_idx];
    let mut out_t: Vec<f64> = Vec::with_capacity(trig.len());
    let mut out_cols: Vec<Vec<f64>> = (0..k).map(|_| Vec::with_capacity(trig.len())).collect();
    let mut cursors: Vec<usize> = vec![0; k];
    let mut latest: Vec<f64> = vec![f64::NAN; k];
    let mut has_val: Vec<bool> = vec![false; k];

    for &(t, tv) in trig {
        if !t.is_finite() || !tv.is_finite() {
            continue;
        }
        latest[trig_idx] = tv;
        has_val[trig_idx] = true;
        let mut all_ready = true;
        for i in 0..k {
            if i == trig_idx {
                continue;
            }
            let s = slices[i];
            let mut pos = cursors[i];
            while pos < s.len() && s[pos].0 <= t + SAME_TS_EPS {
                if s[pos].0.is_finite() && s[pos].1.is_finite() {
                    latest[i] = s[pos].1;
                    has_val[i] = true;
                }
                pos += 1;
            }
            cursors[i] = pos;
            if !has_val[i] {
                all_ready = false;
            }
        }
        if all_ready {
            out_t.push(t);
            for i in 0..k {
                out_cols[i].push(latest[i]);
            }
        }
    }

    let mut vars = HashMap::with_capacity(k);
    for (i, key) in keys.iter().enumerate() {
        vars.insert(key.clone(), std::mem::take(&mut out_cols[i]));
    }
    Ok((out_t, vars))
}

fn align_fixed(
    keys: &[String],
    slices: &[&[(f64, f64)]],
    hz: f64,
) -> Result<(Vec<f64>, HashMap<String, Vec<f64>>), CoreError> {
    if !hz.is_finite() || hz <= 0.0 || hz > 100_000.0 {
        return Err(CoreError::bad_config(format!(
            "固定重采样频率非法：{hz}（允许范围 0 < Hz ≤ 100000）"
        )));
    }
    let k = keys.len();
    let mut t_start = f64::NEG_INFINITY;
    let mut t_end = f64::NEG_INFINITY;
    for s in slices {
        let first = s
            .iter()
            .find(|&&(t, v)| t.is_finite() && v.is_finite())
            .map(|&(t, _)| t);
        let last = s
            .iter()
            .rev()
            .find(|&&(t, v)| t.is_finite() && v.is_finite())
            .map(|&(t, _)| t);
        let (Some(f), Some(l)) = (first, last) else {
            return Ok((Vec::new(), HashMap::new()));
        };
        if f > t_start {
            t_start = f;
        }
        if l > t_end {
            t_end = l;
        }
    }
    if !t_start.is_finite() || !t_end.is_finite() || t_end < t_start {
        return Ok((Vec::new(), HashMap::new()));
    }
    let step = 1.0 / hz;
    let count_f = ((t_end - t_start) * hz).floor() + 1.0;
    if !count_f.is_finite() || count_f > MAX_FIXED_POINTS as f64 {
        return Err(CoreError::bad_config(format!(
            "固定周期重采样点数过多（约 {:.0} 点，上限 {MAX_FIXED_POINTS}），请降低采样率或改用事件并集对齐",
            count_f
        )));
    }
    let n = (count_f as usize).max(1);
    let mut out_t: Vec<f64> = Vec::with_capacity(n);
    let mut out_cols: Vec<Vec<f64>> = (0..k).map(|_| Vec::with_capacity(n)).collect();
    let mut cursors: Vec<usize> = vec![0; k];
    let mut latest: Vec<f64> = vec![f64::NAN; k];
    let mut has_val: Vec<bool> = vec![false; k];

    for step_idx in 0..n {
        let t = t_start + (step_idx as f64) * step;
        let mut all_ready = true;
        for i in 0..k {
            let s = slices[i];
            let mut pos = cursors[i];
            while pos < s.len() && s[pos].0 <= t + SAME_TS_EPS {
                if s[pos].0.is_finite() && s[pos].1.is_finite() {
                    latest[i] = s[pos].1;
                    has_val[i] = true;
                }
                pos += 1;
            }
            cursors[i] = pos;
            if !has_val[i] {
                all_ready = false;
            }
        }
        if all_ready {
            out_t.push(t);
            for i in 0..k {
                out_cols[i].push(latest[i]);
            }
        }
    }

    let mut vars = HashMap::with_capacity(k);
    for (i, key) in keys.iter().enumerate() {
        vars.insert(key.clone(), std::mem::take(&mut out_cols[i]));
    }
    Ok((out_t, vars))
}

/// 在已对齐的时间序列上递归求值表达式树，支持任意嵌套状态算子。
pub fn eval_ast(
    node: &ExprNode,
    times: &[f64],
    vars: &HashMap<String, Vec<f64>>,
) -> Result<Vec<f64>, CoreError> {
    let n = times.len();
    match node {
        ExprNode::Const { value } => Ok(vec![*value; n]),
        ExprNode::Var { key } => vars
            .get(key)
            .cloned()
            .ok_or_else(|| CoreError::bad_config(format!("公式引用了未对齐的信号：`{key}`"))),
        ExprNode::Unary { fn_name, arg } => {
            let mut xs = eval_ast(arg, times, vars)?;
            match fn_name.as_str() {
                "neg" => xs.iter_mut().for_each(|v| *v = -*v),
                "pos" => {}
                "not" => xs
                    .iter_mut()
                    .for_each(|v| *v = if *v == 0.0 || v.is_nan() { 1.0 } else { 0.0 }),
                "abs" => xs.iter_mut().for_each(|v| *v = v.abs()),
                "sqrt" => xs
                    .iter_mut()
                    .for_each(|v| *v = if *v >= 0.0 { v.sqrt() } else { f64::NAN }),
                "exp" => xs.iter_mut().for_each(|v| *v = v.exp()),
                "log" => xs
                    .iter_mut()
                    .for_each(|v| *v = if *v > 0.0 { v.ln() } else { f64::NAN }),
                "log10" => xs
                    .iter_mut()
                    .for_each(|v| *v = if *v > 0.0 { v.log10() } else { f64::NAN }),
                "sin" => xs.iter_mut().for_each(|v| *v = v.sin()),
                "cos" => xs.iter_mut().for_each(|v| *v = v.cos()),
                "tan" => xs.iter_mut().for_each(|v| *v = v.tan()),
                "asin" => xs.iter_mut().for_each(|v| *v = v.asin()),
                "acos" => xs.iter_mut().for_each(|v| *v = v.acos()),
                "atan" => xs.iter_mut().for_each(|v| *v = v.atan()),
                "floor" => xs.iter_mut().for_each(|v| *v = v.floor()),
                "ceil" => xs.iter_mut().for_each(|v| *v = v.ceil()),
                "round" => xs.iter_mut().for_each(|v| *v = v.round()),
                other => {
                    return Err(CoreError::bad_config(format!("不支持的一元函数：`{other}`")));
                }
            }
            Ok(xs)
        }
        ExprNode::Binary {
            fn_name,
            left,
            right,
        } => {
            let ls = eval_ast(left, times, vars)?;
            let rs = eval_ast(right, times, vars)?;
            let mut out = Vec::with_capacity(n);
            match fn_name.as_str() {
                "add" => {
                    for i in 0..n {
                        out.push(ls[i] + rs[i]);
                    }
                }
                "sub" => {
                    for i in 0..n {
                        out.push(ls[i] - rs[i]);
                    }
                }
                "mul" => {
                    for i in 0..n {
                        out.push(ls[i] * rs[i]);
                    }
                }
                "div" => {
                    for i in 0..n {
                        out.push(if rs[i].abs() > 0.0 {
                            ls[i] / rs[i]
                        } else {
                            f64::NAN
                        });
                    }
                }
                "pow" => {
                    for i in 0..n {
                        out.push(ls[i].powf(rs[i]));
                    }
                }
                "mod" => {
                    for i in 0..n {
                        out.push(if rs[i].abs() > 0.0 {
                            ls[i] % rs[i]
                        } else {
                            f64::NAN
                        });
                    }
                }
                "min" => {
                    for i in 0..n {
                        out.push(ls[i].min(rs[i]));
                    }
                }
                "max" => {
                    for i in 0..n {
                        out.push(ls[i].max(rs[i]));
                    }
                }
                "atan2" => {
                    for i in 0..n {
                        out.push(ls[i].atan2(rs[i]));
                    }
                }
                "lt" => {
                    for i in 0..n {
                        out.push(if ls[i] < rs[i] { 1.0 } else { 0.0 });
                    }
                }
                "le" => {
                    for i in 0..n {
                        out.push(if ls[i] <= rs[i] { 1.0 } else { 0.0 });
                    }
                }
                "gt" => {
                    for i in 0..n {
                        out.push(if ls[i] > rs[i] { 1.0 } else { 0.0 });
                    }
                }
                "ge" => {
                    for i in 0..n {
                        out.push(if ls[i] >= rs[i] { 1.0 } else { 0.0 });
                    }
                }
                "eq" => {
                    for i in 0..n {
                        out.push(if (ls[i] - rs[i]).abs() <= 1e-12 {
                            1.0
                        } else {
                            0.0
                        });
                    }
                }
                "ne" => {
                    for i in 0..n {
                        out.push(if (ls[i] - rs[i]).abs() > 1e-12 {
                            1.0
                        } else {
                            0.0
                        });
                    }
                }
                "and" => {
                    for i in 0..n {
                        let a = ls[i] != 0.0 && !ls[i].is_nan();
                        let b = rs[i] != 0.0 && !rs[i].is_nan();
                        out.push(if a && b { 1.0 } else { 0.0 });
                    }
                }
                "or" => {
                    for i in 0..n {
                        let a = ls[i] != 0.0 && !ls[i].is_nan();
                        let b = rs[i] != 0.0 && !rs[i].is_nan();
                        out.push(if a || b { 1.0 } else { 0.0 });
                    }
                }
                other => {
                    return Err(CoreError::bad_config(format!("不支持的二元函数：`{other}`")));
                }
            }
            Ok(out)
        }
        ExprNode::Ternary { fn_name, a, b, c } => {
            let va = eval_ast(a, times, vars)?;
            let vb = eval_ast(b, times, vars)?;
            let vc = eval_ast(c, times, vars)?;
            let mut out = Vec::with_capacity(n);
            match fn_name.as_str() {
                "where" => {
                    for i in 0..n {
                        let cond = va[i] != 0.0 && !va[i].is_nan();
                        out.push(if cond { vb[i] } else { vc[i] });
                    }
                }
                "clip" => {
                    for i in 0..n {
                        let lo = vb[i].min(vc[i]);
                        let hi = vb[i].max(vc[i]);
                        out.push(va[i].clamp(lo, hi));
                    }
                }
                other => {
                    return Err(CoreError::bad_config(format!("不支持的三元函数：`{other}`")));
                }
            }
            Ok(out)
        }
        ExprNode::Diff { arg } => {
            let xs = eval_ast(arg, times, vars)?;
            let mut out = Vec::with_capacity(n);
            for i in 0..n {
                if i == 0 {
                    out.push(0.0);
                } else {
                    let dt = times[i] - times[i - 1];
                    if dt > 1e-12 && xs[i].is_finite() && xs[i - 1].is_finite() {
                        out.push((xs[i] - xs[i - 1]) / dt);
                    } else {
                        out.push(0.0);
                    }
                }
            }
            Ok(out)
        }
        ExprNode::Integral { arg } => {
            let xs = eval_ast(arg, times, vars)?;
            let mut out = Vec::with_capacity(n);
            let mut acc = 0.0f64;
            for i in 0..n {
                if i > 0 {
                    let dt = times[i] - times[i - 1];
                    if dt > 0.0 && xs[i].is_finite() && xs[i - 1].is_finite() {
                        acc += 0.5 * (xs[i] + xs[i - 1]) * dt;
                    }
                }
                out.push(acc);
            }
            Ok(out)
        }
        ExprNode::Lowpass { arg, tau } => {
            if !tau.is_finite() || *tau < 0.0 {
                return Err(CoreError::bad_config(format!(
                    "lowpass 时间常数 tau 必须 ≥ 0（实际 {tau}）"
                )));
            }
            let xs = eval_ast(arg, times, vars)?;
            let mut out = Vec::with_capacity(n);
            let mut y = 0.0f64;
            let mut init = false;
            for i in 0..n {
                let x = xs[i];
                if !x.is_finite() {
                    out.push(f64::NAN);
                    continue;
                }
                if !init || *tau <= 1e-12 {
                    y = x;
                    init = true;
                } else {
                    let dt = (times[i] - times[i.saturating_sub(1)]).max(0.0);
                    let alpha = dt / (*tau + dt);
                    y += alpha * (x - y);
                }
                out.push(y);
            }
            Ok(out)
        }
        ExprNode::Movavg { arg, window } => {
            let w = (*window).clamp(1, 100_000);
            let xs = eval_ast(arg, times, vars)?;
            let mut out = Vec::with_capacity(n);
            let mut sum = 0.0f64;
            let mut valid = 0usize;
            for i in 0..n {
                if xs[i].is_finite() {
                    sum += xs[i];
                    valid += 1;
                }
                if i >= w {
                    let old = xs[i - w];
                    if old.is_finite() {
                        sum -= old;
                        valid = valid.saturating_sub(1);
                    }
                }
                out.push(if valid > 0 {
                    sum / valid as f64
                } else {
                    f64::NAN
                });
            }
            Ok(out)
        }
        ExprNode::Delay { arg, seconds } => {
            if !seconds.is_finite() {
                return Err(CoreError::bad_config("delay 时长必须为有限数值"));
            }
            let xs = eval_ast(arg, times, vars)?;
            let mut out = Vec::with_capacity(n);
            let mut cursor = 0usize;
            for i in 0..n {
                let target_t = times[i] - *seconds;
                if *seconds >= 0.0 {
                    while cursor + 1 < n && times[cursor + 1] <= target_t + SAME_TS_EPS {
                        cursor += 1;
                    }
                    if target_t + SAME_TS_EPS < times[0] {
                        out.push(f64::NAN);
                    } else {
                        out.push(xs[cursor]);
                    }
                } else {
                    // 负延迟（超前）：二分查找不大于 target_t 的最后一点
                    let pos = times.partition_point(|&t| t <= target_t + SAME_TS_EPS);
                    if pos == 0 {
                        out.push(f64::NAN);
                    } else {
                        out.push(xs[pos - 1]);
                    }
                }
            }
            Ok(out)
        }
    }
}

/// 端到端求值一个计算信号，返回仅含有限值的 `(times, values)`。
pub fn evaluate_computed_signal(
    spec: &ComputedSpec,
    raw_streams: &HashMap<String, Vec<(f64, f64)>>,
) -> Result<(Vec<f64>, Vec<f64>), CoreError> {
    let ref_keys = collect_referenced_keys(spec);
    if ref_keys.is_empty() {
        return Err(CoreError::bad_config(
            "计算公式至少需要引用一个实际信号",
        ));
    }
    let (aligned_t, aligned_vars) = align_streams(&ref_keys, raw_streams, &spec.align)?;
    if aligned_t.is_empty() {
        return Ok((Vec::new(), Vec::new()));
    }
    let raw_vals = eval_ast(&spec.ast, &aligned_t, &aligned_vars)?;
    let mut out_t = Vec::with_capacity(aligned_t.len());
    let mut out_v = Vec::with_capacity(aligned_t.len());
    for (t, v) in aligned_t.into_iter().zip(raw_vals.into_iter()) {
        if t.is_finite() && v.is_finite() {
            out_t.push(t);
            out_v.push(v);
        }
    }
    Ok((out_t, out_v))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn mk_sub_spec(align: AlignMode) -> ComputedSpec {
        ComputedSpec {
            key: "calc/diff_ab".to_string(),
            name: "A-B".to_string(),
            unit: Some("V".to_string()),
            expr_text: "A - B".to_string(),
            align,
            ast: ExprNode::Binary {
                fn_name: "sub".to_string(),
                left: Box::new(ExprNode::Var {
                    key: "ch1/M/A".to_string(),
                }),
                right: Box::new(ExprNode::Var {
                    key: "ch1/M/B".to_string(),
                }),
            },
        }
    }

    #[test]
    fn union_alignment_matches_capl_zoh_semantics() {
        let mut streams = HashMap::new();
        // A 在 t=0, 2, 4 更新；B 在 t=1, 3 更新
        // t=0 时 B 尚未出现不输出；t=1 起双方均就绪：
        // t=1: 10-2=8, t=2: 20-2=18, t=3: 20-5=15, t=4: 30-5=25
        streams.insert("ch1/M/A".to_string(), vec![(0.0, 10.0), (2.0, 20.0), (4.0, 30.0)]);
        streams.insert("ch1/M/B".to_string(), vec![(1.0, 2.0), (3.0, 5.0)]);
        let (ts, vs) = evaluate_computed_signal(&mk_sub_spec(AlignMode::Union), &streams).unwrap();
        assert_eq!(ts, vec![1.0, 2.0, 3.0, 4.0]);
        assert_eq!(vs, vec![8.0, 18.0, 15.0, 25.0]);
    }

    #[test]
    fn trigger_alignment_emits_only_on_trigger_timestamps() {
        let mut streams = HashMap::new();
        streams.insert("ch1/M/A".to_string(), vec![(0.0, 10.0), (2.0, 20.0), (4.0, 30.0)]);
        streams.insert("ch1/M/B".to_string(), vec![(1.0, 2.0), (3.0, 5.0)]);
        let spec = mk_sub_spec(AlignMode::Trigger {
            key: "ch1/M/A".to_string(),
        });
        let (ts, vs) = evaluate_computed_signal(&spec, &streams).unwrap();
        assert_eq!(ts, vec![2.0, 4.0]);
        assert_eq!(vs, vec![18.0, 25.0]);
    }

    #[test]
    fn fixed_alignment_resamples_uniformly() {
        let mut streams = HashMap::new();
        streams.insert("ch1/M/A".to_string(), vec![(0.0, 10.0), (1.0, 20.0)]);
        streams.insert("ch1/M/B".to_string(), vec![(0.0, 1.0), (1.0, 5.0)]);
        let spec = mk_sub_spec(AlignMode::Fixed { hz: 2.0 });
        let (ts, vs) = evaluate_computed_signal(&spec, &streams).unwrap();
        assert_eq!(ts, vec![0.0, 0.5, 1.0]);
        assert_eq!(vs, vec![9.0, 9.0, 15.0]);
    }

    #[test]
    fn stateful_ops_diff_integral_movavg_lowpass_delay_work() {
        let mut streams = HashMap::new();
        // 线性斜坡 x(t) = 2*t, t = 0, 1, 2, 3, 4
        streams.insert(
            "ch1/M/X".to_string(),
            vec![(0.0, 0.0), (1.0, 2.0), (2.0, 4.0), (3.0, 6.0), (4.0, 8.0)],
        );
        let var_x = || Box::new(ExprNode::Var { key: "ch1/M/X".to_string() });

        // diff(2*t) -> [0, 2, 2, 2, 2]
        let diff_spec = ComputedSpec {
            key: "calc/d".into(),
            name: "d".into(),
            unit: None,
            expr_text: "diff(X)".into(),
            align: AlignMode::Union,
            ast: ExprNode::Diff { arg: var_x() },
        };
        let (_, dv) = evaluate_computed_signal(&diff_spec, &streams).unwrap();
        assert_eq!(dv, vec![0.0, 2.0, 2.0, 2.0, 2.0]);

        // integral(2*t) -> t^2 = [0, 1, 4, 9, 16]
        let int_spec = ComputedSpec {
            key: "calc/i".into(),
            name: "i".into(),
            unit: None,
            expr_text: "integral(X)".into(),
            align: AlignMode::Union,
            ast: ExprNode::Integral { arg: var_x() },
        };
        let (_, iv) = evaluate_computed_signal(&int_spec, &streams).unwrap();
        assert_eq!(iv, vec![0.0, 1.0, 4.0, 9.0, 16.0]);

        // movavg(X, 2) -> [0, 1, 3, 5, 7]
        let ma_spec = ComputedSpec {
            key: "calc/m".into(),
            name: "m".into(),
            unit: None,
            expr_text: "movavg(X, 2)".into(),
            align: AlignMode::Union,
            ast: ExprNode::Movavg { arg: var_x(), window: 2 },
        };
        let (_, mv) = evaluate_computed_signal(&ma_spec, &streams).unwrap();
        assert_eq!(mv, vec![0.0, 1.0, 3.0, 5.0, 7.0]);

        // delay(X, 1.0) -> drops t=0, then [0, 2, 4, 6]
        let dl_spec = ComputedSpec {
            key: "calc/dl".into(),
            name: "dl".into(),
            unit: None,
            expr_text: "delay(X, 1)".into(),
            align: AlignMode::Union,
            ast: ExprNode::Delay { arg: var_x(), seconds: 1.0 },
        };
        let (dt, dlv) = evaluate_computed_signal(&dl_spec, &streams).unwrap();
        assert_eq!(dt, vec![1.0, 2.0, 3.0, 4.0]);
        assert_eq!(dlv, vec![0.0, 2.0, 4.0, 6.0]);

        // lowpass(X, 1.0) smooths monotonically below raw ramp
        let lp_spec = ComputedSpec {
            key: "calc/lp".into(),
            name: "lp".into(),
            unit: None,
            expr_text: "lowpass(X, 1.0)".into(),
            align: AlignMode::Union,
            ast: ExprNode::Lowpass { arg: var_x(), tau: 1.0 },
        };
        let (_, lpv) = evaluate_computed_signal(&lp_spec, &streams).unwrap();
        assert_eq!(lpv.len(), 5);
        assert!(lpv[4] > lpv[1] && lpv[4] < 8.0);
    }

    #[test]
    fn n1_rejects_deeply_nested_and_oversized_json() {
        let mut deep_obj = String::new();
        for _ in 0..500 {
            deep_obj.push_str(r#"{"a":"#);
        }
        deep_obj.push('1');
        for _ in 0..500 {
            deep_obj.push('}');
        }
        let err = parse_computed_spec(&deep_obj).unwrap_err();
        assert!(err.to_string().contains("嵌套深度"), "unexpected err: {err}");

        let huge = format!(r#"{{"key":"calc/x","name":"x","expr_text":"{}","ast":{{"op":"const","value":1.0}}}}"#, "a".repeat(MAX_SPEC_JSON_BYTES + 16));
        let err_big = parse_computed_spec(&huge).unwrap_err();
        assert!(err_big.to_string().contains("体积超限"), "unexpected err: {err_big}");
    }

    #[test]
    fn n1_rejects_illegal_ast_and_excess_depth_or_nodes() {
        // Unknown unary fn
        let bad_fn = r#"{"key":"calc/x","name":"x","ast":{"op":"unary","fn_name":"system","arg":{"op":"var","key":"ch1/M/A"}}}"#;
        assert!(parse_computed_spec(bad_fn).is_err());

        // Unknown op
        let bad_op = r#"{"key":"calc/x","name":"x","ast":{"op":"exec","code":"rm -rf /"}}"#;
        assert!(parse_computed_spec(bad_op).is_err());

        // Unknown top-level field
        let extra_field = r#"{"key":"calc/x","name":"x","script":"os.system('id')","ast":{"op":"var","key":"ch1/M/A"}}"#;
        assert!(parse_computed_spec(extra_field).is_err());

        // Movavg window = 0
        let bad_movavg = r#"{"key":"calc/x","name":"x","ast":{"op":"movavg","window":0,"arg":{"op":"var","key":"ch1/M/A"}}}"#;
        assert!(parse_computed_spec(bad_movavg).is_err());

        // Depth > MAX_AST_DEPTH (33 nested unary ops)
        let mut node = ExprNode::Var { key: "ch1/M/A".into() };
        for _ in 0..MAX_AST_DEPTH {
            node = ExprNode::Unary { fn_name: "abs".into(), arg: Box::new(node) };
        }
        let err_depth = validate_ast(&node).unwrap_err();
        assert!(err_depth.to_string().contains("深度超限"), "unexpected err: {err_depth}");

        // Balanced binary tree with > MAX_AST_NODES (1025 nodes: 513 leaves + 512 internal)
        fn build_balanced(leaves: usize) -> ExprNode {
            if leaves <= 1 {
                return ExprNode::Var { key: "ch1/M/A".into() };
            }
            let mid = leaves / 2;
            ExprNode::Binary {
                fn_name: "add".into(),
                left: Box::new(build_balanced(mid)),
                right: Box::new(build_balanced(leaves - mid)),
            }
        }
        let ok_tree = build_balanced(512); // 512 + 511 = 1023 <= 1024
        assert!(validate_ast(&ok_tree).is_ok());
        let too_big = build_balanced(513); // 513 + 512 = 1025 > 1024
        let err_nodes = validate_ast(&too_big).unwrap_err();
        assert!(err_nodes.to_string().contains("节点数超限"), "unexpected err: {err_nodes}");
    }
}
