"""v2.0 `run` / `pipeline` single-session orchestration primitive (Roadmap N7).

Implements docs/AI_INTERFACE_SPEC.md Section 10 and `$defs/RunRequest` /
`$defs/RunResponse` in docs/schemas/ai_interface_v2.schema.json.
Shares a single Rust/Polars PlotSession across all steps, validates typed
dependencies before execution, and strictly enforces the 64 KiB total budget
without silently dropping requested steps. Zero Qt imports.
"""
from __future__ import annotations

import re
from contextlib import ExitStack
from dataclasses import replace
from typing import Any

from cli.schema import (
    ERR_BAD_ARGS,
    ERR_DEPENDENCY_ERROR,
    CliError,
    clean_float,
)
from cli.v2_aggregate import _validate_aggregate_params, run_v2_aggregate
from cli.v2_context import ResolvedContext
from cli.v2_derive import _validate_derive_params, run_v2_derive
from cli.v2_detect import _validate_detect_params, run_v2_detect
from cli.v2_export import _validate_export_params, run_v2_export
from cli.v2_filter import _validate_filter_params, run_v2_filter
from cli.v2_inspect import _validate_inspect_params, run_v2_inspect
from cli.v2_render import MAX_ANNOTATIONS, _validate_render_params, run_v2_render
from cli.v2_schema import (
    MAX_PIPELINE_STEPS,
    enforce_response_budget,
    v2_ok_payload,
)
from cli.v2_session import open_v2_session

_STEP_ID_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_VALID_OPS = ("inspect", "filter", "derive", "aggregate", "detect", "render", "export")
_ALLOWED_STEP_KEYS: dict[str, set[str]] = {
    "inspect": {"id", "op", "params", "input_from"},
    "filter": {"id", "op", "params", "input_from"},
    "derive": {"id", "op", "params", "input_from"},
    "aggregate": {"id", "op", "params", "input_from"},
    "detect": {"id", "op", "params", "input_from"},
    "render": {"id", "op", "params", "input_from", "annotations_from"},
    "export": {"id", "op", "params", "input_from", "annotations_from", "summary_from"},
}


def _validate_step_id(val: Any, label: str) -> str:
    if not isinstance(val, str) or not (1 <= len(val) <= 64) or not _STEP_ID_RE.match(val):
        raise CliError(ERR_BAD_ARGS, f"{label} must match ^[A-Za-z_][A-Za-z0-9_]*$ (1..64 chars)")
    return val


def _prevalidate_step_params(op: str, params: dict[str, Any]) -> None:
    if op == "inspect":
        _validate_inspect_params(params)
    elif op == "filter":
        _validate_filter_params(params)
    elif op == "derive":
        _validate_derive_params(params)
    elif op == "aggregate":
        _validate_aggregate_params(params)
    elif op == "detect":
        _validate_detect_params(params)
    elif op == "render":
        _validate_render_params(params)
    elif op == "export":
        _validate_export_params(params)


def _validate_run_params(params: dict[str, Any]) -> tuple[list[dict[str, Any]], list[str]]:
    if not isinstance(params, dict):
        raise CliError(ERR_BAD_ARGS, "run params must be an object")
    extra = set(params.keys()) - {"steps", "return_steps"}
    if extra:
        raise CliError(ERR_BAD_ARGS, f"Unexpected run params: {sorted(extra)}")

    raw_steps = params.get("steps")
    if not isinstance(raw_steps, list) or not (1 <= len(raw_steps) <= MAX_PIPELINE_STEPS):
        raise CliError(
            ERR_BAD_ARGS,
            f"params.steps must be an array of 1..{MAX_PIPELINE_STEPS} steps",
        )

    cleaned_steps: list[dict[str, Any]] = []
    seen_ops: dict[str, str] = {}

    for idx, raw_step in enumerate(raw_steps):
        if not isinstance(raw_step, dict):
            raise CliError(ERR_BAD_ARGS, f"steps[{idx}] must be an object")
        op = raw_step.get("op")
        if op not in _VALID_OPS:
            raise CliError(ERR_BAD_ARGS, f"steps[{idx}].op must be one of {_VALID_OPS}")
        step_extra = set(raw_step.keys()) - _ALLOWED_STEP_KEYS[op]
        if step_extra:
            raise CliError(
                ERR_BAD_ARGS,
                f"Unexpected keys in step {raw_step.get('id')!r} ({op}): {sorted(step_extra)}",
            )

        sid = _validate_step_id(raw_step.get("id"), f"steps[{idx}].id")
        if sid in seen_ops:
            raise CliError(
                ERR_DEPENDENCY_ERROR,
                f"Duplicate step id {sid!r}",
                details={"step_id": sid},
            )

        step_params = raw_step.get("params")
        if not isinstance(step_params, dict):
            raise CliError(ERR_BAD_ARGS, f"steps[{idx}].params must be an object")

        # Validate typed references strictly against already-declared prior steps
        input_from = raw_step.get("input_from")
        if input_from is not None:
            input_from = _validate_step_id(input_from, f"steps[{idx}].input_from")
            if input_from not in seen_ops:
                raise CliError(
                    ERR_DEPENDENCY_ERROR,
                    f"Step {sid!r} input_from={input_from!r} must refer to a prior step",
                    details={"step_id": sid, "ref": input_from},
                )

        annotations_from = raw_step.get("annotations_from")
        if annotations_from is not None:
            annotations_from = _validate_step_id(annotations_from, f"steps[{idx}].annotations_from")
            if annotations_from not in seen_ops:
                raise CliError(
                    ERR_DEPENDENCY_ERROR,
                    f"Step {sid!r} annotations_from={annotations_from!r} must refer to a prior step",
                    details={"step_id": sid, "ref": annotations_from},
                )
            if seen_ops[annotations_from] != "detect":
                raise CliError(
                    ERR_DEPENDENCY_ERROR,
                    f"Step {sid!r} annotations_from={annotations_from!r} must refer to a 'detect' step, "
                    f"got {seen_ops[annotations_from]!r}",
                    details={"step_id": sid, "ref": annotations_from, "ref_op": seen_ops[annotations_from]},
                )

        summary_from = raw_step.get("summary_from")
        if summary_from is not None:
            summary_from = _validate_step_id(summary_from, f"steps[{idx}].summary_from")
            if summary_from not in seen_ops:
                raise CliError(
                    ERR_DEPENDENCY_ERROR,
                    f"Step {sid!r} summary_from={summary_from!r} must refer to a prior step",
                    details={"step_id": sid, "ref": summary_from},
                )
            if seen_ops[summary_from] != "aggregate":
                raise CliError(
                    ERR_DEPENDENCY_ERROR,
                    f"Step {sid!r} summary_from={summary_from!r} must refer to an 'aggregate' step, "
                    f"got {seen_ops[summary_from]!r}",
                    details={"step_id": sid, "ref": summary_from, "ref_op": seen_ops[summary_from]},
                )
            if step_params.get("format") != "summary":
                raise CliError(
                    ERR_BAD_ARGS,
                    f"Step {sid!r} uses summary_from but export.format is {step_params.get('format')!r} (expected 'summary')",
                    details={"step_id": sid},
                )

        _prevalidate_step_params(op, step_params)

        seen_ops[sid] = op
        entry: dict[str, Any] = {"id": sid, "op": op, "params": step_params}
        if input_from is not None:
            entry["input_from"] = input_from
        if annotations_from is not None:
            entry["annotations_from"] = annotations_from
        if summary_from is not None:
            entry["summary_from"] = summary_from
        cleaned_steps.append(entry)

    raw_ret = params.get("return_steps")
    if raw_ret is None:
        return_steps = [cleaned_steps[-1]["id"]]
    else:
        if not isinstance(raw_ret, list) or not (1 <= len(raw_ret) <= MAX_PIPELINE_STEPS):
            raise CliError(
                ERR_BAD_ARGS,
                f"params.return_steps must be a non-empty array of <= {MAX_PIPELINE_STEPS} step ids",
            )
        return_steps = []
        seen_ret: set[str] = set()
        for rsid in raw_ret:
            sid = _validate_step_id(rsid, "params.return_steps[]")
            if sid in seen_ret:
                raise CliError(ERR_BAD_ARGS, f"Duplicate id in params.return_steps: {sid!r}")
            if sid not in seen_ops:
                raise CliError(
                    ERR_DEPENDENCY_ERROR,
                    f"params.return_steps refers to unknown step id {sid!r}",
                    details={"step_id": sid},
                )
            seen_ret.add(sid)
            return_steps.append(sid)

    return cleaned_steps, return_steps


def _events_to_annotations(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Convert `detect` events into render/export `Annotation` objects (capped at 100)."""
    anns: list[dict[str, Any]] = []
    for ev in events[:MAX_ANNOTATIONS]:
        s0 = clean_float(ev.get("start"), ndigits=6)
        s1 = clean_float(ev.get("end"), ndigits=6)
        if s0 is None or s1 is None:
            continue
        detail = ev.get("detail") or {}
        mode = str(detail.get("mode") or "event")
        sig = str(detail.get("signal") or "")
        short_sig = sig.rsplit("/", 1)[-1] if "/" in sig else sig
        if mode == "state_change":
            to_lbl = detail.get("to_label")
            to_raw = detail.get("to_raw")
            lbl = f"{short_sig}->{to_lbl if to_lbl is not None else to_raw}"
        elif mode == "edge":
            pk = ev.get("peak")
            lbl = f"{short_sig} edge ({pk})" if pk is not None else f"{short_sig} edge"
        else:
            pk = ev.get("peak")
            lbl = f"{short_sig} ({pk})" if pk is not None else f"{short_sig} event"
        anns.append(
            {
                "start": max(0.0, s0),
                "end": max(max(0.0, s0), s1),
                "label": lbl[:128] or "event",
                "note": f"mode={mode}, duration={ev.get('duration')}s"[:512],
            }
        )
    return anns


def _collect_step_artifacts(op: str, payload: dict[str, Any]) -> list[dict[str, Any]]:
    data = payload.get("data") or {}
    out: list[dict[str, Any]] = []
    if op == "render" and isinstance(data.get("artifact"), dict):
        out.append(data["artifact"])
    elif op == "export" and isinstance(data.get("artifacts"), list):
        out.extend(a for a in data["artifacts"] if isinstance(a, dict))
    return out


def run_v2_pipeline(
    resolved: ResolvedContext,
    params: dict[str, Any],
    *,
    workspace: str | None = None,
) -> dict[str, Any]:
    """Execute a validated v2.0 `run` pipeline within a single shared PlotSession."""
    steps, return_steps = _validate_run_params(params)

    needs_session = any(s["op"] != "inspect" for s in steps)

    step_ctx: dict[str, ResolvedContext] = {}
    step_results: dict[str, dict[str, Any]] = {}
    step_all_events: dict[str, list[dict[str, Any]]] = {}
    step_agg_rows: dict[str, list[dict[str, Any]]] = {}
    completed_steps: list[str] = []
    completed_artifacts: list[dict[str, Any]] = []
    all_warnings: list[str] = []

    current_ctx = resolved
    origin: dict[str, Any] = resolved.origin or {"unix_s": None, "has_wall_clock": False}

    with ExitStack() as stack:
        session_tuple: tuple[Any, dict[str, Any], dict[str, Any]] | None = None
        if needs_session:
            session_tuple = stack.enter_context(open_v2_session(resolved))
            origin = session_tuple[2]

        for step in steps:
            sid = step["id"]
            op = step["op"]
            sparams = step["params"]
            in_ctx = step_ctx[step["input_from"]] if "input_from" in step else current_ctx

            try:
                if op == "inspect":
                    res = run_v2_inspect(in_ctx, sparams)
                    out_ctx = in_ctx
                    if isinstance(res.get("origin"), dict):
                        origin = res["origin"]
                elif op == "filter":
                    res, full_segments = run_v2_filter(
                        in_ctx,
                        sparams,
                        workspace=workspace,
                        session_tuple=session_tuple,
                        return_full_segments=True,
                    )
                    ctx_ref = (res.get("data") or {}).get("context_ref") or {}
                    out_ctx = replace(
                        in_ctx,
                        origin=res.get("origin") or origin,
                        window=None,
                        manifest_window=None,
                        segments=full_segments,
                        ref_id=ctx_ref.get("id"),
                        ref_path=ctx_ref.get("path"),
                    )
                elif op == "derive":
                    res, combined_derived = run_v2_derive(
                        in_ctx,
                        sparams,
                        workspace=workspace,
                        session_tuple=session_tuple,
                        return_combined_derived=True,
                    )
                    ctx_ref = (res.get("data") or {}).get("context_ref") or {}
                    out_ctx = replace(
                        in_ctx,
                        origin=res.get("origin") or origin,
                        derived=combined_derived,
                        ref_id=ctx_ref.get("id"),
                        ref_path=ctx_ref.get("path"),
                    )
                elif op == "aggregate":
                    res = run_v2_aggregate(in_ctx, sparams, session_tuple=session_tuple)
                    step_agg_rows[sid] = list((res.get("data") or {}).get("rows") or [])
                    out_ctx = in_ctx
                elif op == "detect":
                    res, all_events = run_v2_detect(
                        in_ctx,
                        sparams,
                        session_tuple=session_tuple,
                        return_all_events=True,
                    )
                    step_all_events[sid] = all_events
                    out_ctx = in_ctx
                elif op == "render":
                    ann_override = None
                    if "annotations_from" in step:
                        ann_override = _events_to_annotations(step_all_events[step["annotations_from"]])
                    res = run_v2_render(
                        in_ctx,
                        sparams,
                        workspace=workspace,
                        session_tuple=session_tuple,
                        annotations_override=ann_override,
                    )
                    out_ctx = in_ctx
                elif op == "export":
                    ann_override = None
                    if "annotations_from" in step:
                        ann_override = _events_to_annotations(step_all_events[step["annotations_from"]])
                    summary_override = None
                    if "summary_from" in step:
                        summary_override = list(step_agg_rows[step["summary_from"]])
                    res = run_v2_export(
                        in_ctx,
                        sparams,
                        session_tuple=session_tuple,
                        summary_override_rows=summary_override,
                        annotations_override=ann_override,
                    )
                    out_ctx = in_ctx
                else:
                    raise CliError(ERR_BAD_ARGS, f"Unsupported pipeline step op: {op!r}")
            except CliError as exc:
                merged_details = dict(exc.details or {})
                merged_details["failed_step"] = sid
                merged_details["completed_steps"] = list(completed_steps)
                if completed_artifacts:
                    merged_details["completed_artifacts"] = list(completed_artifacts)
                raise CliError(exc.code, f"Pipeline step {sid!r} ({op}) failed: {exc.message}", details=merged_details) from exc

            step_ctx[sid] = out_ctx
            step_results[sid] = res
            current_ctx = out_ctx
            completed_steps.append(sid)
            completed_artifacts.extend(_collect_step_artifacts(op, res))
            for w in (res.get("warnings") or []):
                if isinstance(w, str) and w and w not in all_warnings and len(all_warnings) < 32:
                    all_warnings.append(w)

    selected_results = [{"id": sid, "result": step_results[sid]} for sid in return_steps]
    payload = v2_ok_payload(
        "run",
        origin,
        {
            "completed_steps": completed_steps,
            "results": selected_results,
        },
        total_matched=len(return_steps),
        returned=len(selected_results),
        truncated=False,
        warnings=all_warnings,
    )
    # Per spec §10: refuse to silently drop requested return_steps if > 64 KiB budget.
    return enforce_response_budget(payload, items_path=None)


__all__ = ["run_v2_pipeline"]
