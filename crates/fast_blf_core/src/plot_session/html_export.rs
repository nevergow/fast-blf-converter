//! PlotSession 自包含离线 HTML 报告渲染与原子落盘（纯数据输入，不触碰 SessionInner 状态）。

use std::collections::BTreeMap;
use std::path::PathBuf;
use std::sync::atomic::{AtomicU64, Ordering};

use serde_json::json;

use super::time_axis::TimeInfo;
use super::{SignalStats, StatRow, ViewData};
use crate::error::CoreError;

pub(super) fn write_html_report(path: &str, html: &str) -> Result<u64, CoreError> {
    let target = PathBuf::from(path);
    if let Some(parent) = target.parent() {
        if !parent.as_os_str().is_empty() {
            std::fs::create_dir_all(parent).map_err(|err| {
                CoreError::export_failed(format!(
                    "创建 HTML 报告目录失败：{}（{err}）",
                    parent.display()
                ))
            })?;
        }
    }
    let file_name = target
        .file_name()
        .and_then(|name| name.to_str())
        .unwrap_or("report.html");
    static HTML_TMP_NONCE: AtomicU64 = AtomicU64::new(1);
    let pid = std::process::id();
    let nonce = HTML_TMP_NONCE.fetch_add(1, Ordering::Relaxed);
    let tmp = target.with_file_name(format!(".{file_name}.{pid}.{nonce}.tmp"));
    if let Err(err) = std::fs::write(&tmp, html.as_bytes()) {
        let _ = std::fs::remove_file(&tmp);
        return Err(CoreError::export_failed(format!(
            "写入 HTML 报告失败：{}（{err}）",
            tmp.display()
        )));
    }
    if let Err(err) = std::fs::rename(&tmp, &target) {
        let _ = std::fs::remove_file(&tmp);
        return Err(CoreError::export_failed(format!(
            "替换 HTML 报告失败：{}（{err}）",
            target.display()
        )));
    }
    Ok(html.len() as u64)
}

/// 全精度数字文本（Rust 的 f64 显示是 round-trip 最短形式，不截断有效数字）。
fn number_text(value: f64) -> String {
    serde_json::json!(value).to_string()
}

pub(super) fn render_html(
    title: &str,
    info: &TimeInfo,
    files: usize,
    view: &ViewData,
    stats: &[StatRow],
    stats_by_key: &BTreeMap<String, SignalStats>,
    signal_meta: &BTreeMap<String, (String, Option<String>)>,
) -> String {
    let series_json: Vec<serde_json::Value> = view
        .series
        .iter()
        .map(|series| {
            let stat = stats_by_key.get(&series.key).copied().unwrap_or_default();
            let (signal, unit) = signal_meta
                .get(&series.key)
                .cloned()
                .unwrap_or_else(|| (series.key.clone(), None));
            json!({
                "key": &series.key,
                "signal": signal,
                "unit": unit,
                // 契约：每条曲线都带自己的 t；与 view.t 完全一致（同一桶网格）。
                "t": &view.t,
                "min": &series.min,
                "max": &series.max,
                "mean": &series.mean,
                "count": stat.count,
                "vmin": stat.vmin,
                "vmax": stat.vmax,
                "mean_all": stat.mean,
                "first": stat.first,
                "last": stat.last,
            })
        })
        .collect();
    let axis_json: Vec<serde_json::Value> = view
        .t_axis
        .iter()
        .map(|tick| json!({"t": tick.t, "label": &tick.label}))
        .collect();
    let data = json!({
        "title": title,
        "files": files,
        "t_min": info.t_min,
        "t_max": info.t_max,
        "t_min_str": info.t_min_str,
        "t_max_str": info.t_max_str,
        "t": &view.t,
        "series": series_json,
        "t_axis": axis_json,
        "truncated": view.truncated,
    });
    // JSON 中不得出现 `</script>`，把所有 `<` 转义掉。
    let data_text = data.to_string().replace('<', "\\u003c");
    let safe_title = escape_html(title);
    let absolute_line = match (&info.t_min_str, &info.t_max_str) {
        (Some(start), Some(end)) => format!(
            "<div class=\"meta\">绝对时间（BLF 头墙钟）：{} ~ {}</div>",
            escape_html(start),
            escape_html(end)
        ),
        _ => String::new(),
    };
    let stats_rows: String = stats
        .iter()
        .map(|row| {
            let key = &row.key;
            let stat = &row.stats;
            let (signal, unit) = signal_meta
                .get(key)
                .cloned()
                .unwrap_or_else(|| (key.clone(), None));
            format!(
                "<tr><td>{}</td><td>{}</td><td>{}</td><td>{}</td><td>{}</td><td>{}</td><td>{}</td></tr>",
                escape_html(key),
                escape_html(&signal),
                escape_html(unit.as_deref().unwrap_or("")),
                stat.count,
                number_text(stat.vmin),
                number_text(stat.vmax),
                number_text(stat.mean),
            )
        })
        .collect();
    let points = view.t.len();
    format!(
        r#"<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{safe_title}</title>
<style>
body{{font-family:-apple-system,Segoe UI,Roboto,"Helvetica Neue",Arial,sans-serif;margin:0;background:#0f1115;color:#e8eaed}}
header{{padding:18px 24px;border-bottom:1px solid #262a33}}
h1{{font-size:18px;margin:0 0 6px}} .meta{{color:#9aa0a6;font-size:12px;line-height:1.7}}
table.stats{{margin-top:12px;border-collapse:collapse;font-size:12px;color:#cfd3d8}}
table.stats th,table.stats td{{border:1px solid #2a2f3a;padding:4px 8px;text-align:right;white-space:nowrap}}
table.stats th{{background:#191d24;color:#e8eaed}} table.stats td:first-child,table.stats td:nth-child(2),table.stats td:nth-child(3){{text-align:left}}
main{{padding:16px 24px 40px}} .lane{{margin:18px 0;border:1px solid #262a33;border-radius:8px;overflow:hidden;background:#14171d}}
.lane h2{{font-size:13px;margin:0;padding:8px 12px;border-bottom:1px solid #262a33;color:#cfd3d8}}
.lane canvas{{display:block;width:100%;height:200px}} .empty{{padding:30px;color:#9aa0a6}}
</style></head><body>
<header><h1>{safe_title}</h1>
<div class="meta">文件数：{files} ／ 时间范围：{t_min:.6} s ~ {t_max:.6} s ／ 已抽稀为 {points} 桶（min/max 包络，不丢峰）</div>
{absolute_line}
<table class="stats"><thead><tr><th>key</th><th>signal</th><th>unit</th><th>count</th><th>vmin</th><th>vmax</th><th>mean</th></tr></thead><tbody>{stats_rows}</tbody></table>
</header>
<main id="lanes"></main>
<script>
const DATA={data_text};
const lanes=document.getElementById('lanes');
if(!DATA.series.length){{lanes.innerHTML='<div class="empty">当前会话没有可绘制的信号。</div>';}}
const PALETTE=['#4dabf7','#f783ac','#ffd43b','#69db7c','#b197fc','#ffa94d','#63e6be','#ff6b6b'];
function fmt(v){{return Number.isFinite(v)?v.toPrecision(12):'-';}}
DATA.series.forEach((s,index)=>{{
  const box=document.createElement('div');box.className='lane';
  const head=document.createElement('h2');
  head.textContent=s.key+'  ·  '+s.signal+(s.unit?' ['+s.unit+']':'')+'  ·  '+s.count+' 点  ·  min='+fmt(s.vmin)+' max='+fmt(s.vmax)+' mean='+fmt(s.mean_all);
  const canvas=document.createElement('canvas');canvas.width=1200;canvas.height=200;
  box.appendChild(head);box.appendChild(canvas);lanes.appendChild(box);
  const ctx=canvas.getContext('2d');const W=canvas.width,H=canvas.height,pad=34;
  let lo=Infinity,hi=-Infinity;
  for(const v of s.min){{if(Number.isFinite(v)){{lo=Math.min(lo,v);hi=Math.max(hi,v);}}}}
  for(const v of s.max){{if(Number.isFinite(v)){{lo=Math.min(lo,v);hi=Math.max(hi,v);}}}}
  if(!Number.isFinite(lo)){{lo=0;hi=1;}} if(hi===lo){{hi=lo+1;}}
  const t0=DATA.t_min,t1=DATA.t_max,dt=(t1-t0)||1;
  const x=t=>pad+(t-t0)/dt*(W-pad*2);
  const y=v=>H-pad-(v-lo)/(hi-lo)*(H-pad*2);
  ctx.clearRect(0,0,W,H);ctx.strokeStyle='#2a2f3a';ctx.lineWidth=1;
  ctx.beginPath();ctx.moveTo(pad,pad);ctx.lineTo(pad,H-pad);ctx.lineTo(W-pad,H-pad);ctx.stroke();
  const color=PALETTE[index%PALETTE.length];
  const ts=(s.t&&s.t.length)?s.t:(DATA.t||[]);
  if(ts.length){{
    ctx.fillStyle=color+'55';
    ctx.beginPath();
    ts.forEach((t,i)=>{{const v=s.max[i];if(Number.isFinite(v))ctx.lineTo(x(t),y(v));}});
    for(let i=ts.length-1;i>=0;i--){{const v=s.min[i];if(Number.isFinite(v))ctx.lineTo(x(ts[i]),y(v));}}
    ctx.closePath();ctx.fill();
    ctx.strokeStyle=color;ctx.lineWidth=1.4;ctx.beginPath();
    ts.forEach((t,i)=>{{const v=s.mean[i];if(Number.isFinite(v)){{if(i===0)ctx.moveTo(x(t),y(v));else ctx.lineTo(x(t),y(v));}}}});
    ctx.stroke();
  }}
  ctx.fillStyle='#9aa0a6';ctx.font='11px monospace';ctx.textAlign='left';ctx.textBaseline='middle';
  ctx.fillText(fmt(hi),4,pad-10);ctx.fillText(fmt(lo),4,H-pad+10);
  ctx.font='10px monospace';ctx.textAlign='center';ctx.textBaseline='top';
  const axis=DATA.t_axis||[];
  if(axis.length){{
    axis.forEach(tick=>{{
      const px=x(tick.t);
      ctx.save();ctx.translate(px,H-pad+6);ctx.rotate(-Math.PI/8);
      ctx.fillText(tick.label,0,0);ctx.restore();
    }});
  }} else {{
    for(let i=0;i<=5;i++){{const tv=t0+dt*i/5;ctx.fillText(tv.toPrecision(6)+'s',x(tv),H-pad+6);}}
  }}
}});
</script></body></html>"#,
        safe_title = safe_title,
        files = files,
        t_min = info.t_min,
        t_max = info.t_max,
        points = points,
        absolute_line = absolute_line,
        stats_rows = stats_rows,
        data_text = data_text,
    )
}

fn escape_html(text: &str) -> String {
    text.replace('&', "&amp;")
        .replace('<', "&lt;")
        .replace('>', "&gt;")
        .replace('"', "&quot;")
        .replace('\'', "&#39;")
}

// ---------------------------------------------------------------------------
// Python 参数解析
// ---------------------------------------------------------------------------

