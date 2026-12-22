"""Minimal Toolbox v1.0 trusted plugin registry, DataContext, and invoke service (Roadmap N9).

Strictly implements `docs/TOOLBOX_DEV.md` §4–§5 and `$defs/Plugin` / `$defs/Input` /
`$defs/Result` in `docs/schemas/toolbox_v1.schema.json`.
Shared identically by CLI (`python -m cli toolbox list/run`), MCP (`toolbox_list`/`toolbox_run`),
and future GUI Toolbox panels. Zero Qt imports, zero dynamic code loading.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from cli.schema import (
    ERR_BAD_ARGS,
    ERR_LIMIT_EXCEEDED,
    ERR_UNSUPPORTED,
    CliError,
    clean_float,
    dumps_compact,
)
from cli.v2_schema import MAX_RESPONSE_BYTES
from cli.toolbox_mapping import (
    DIRECTIONAL_ROLES,
    TOOLBOX_SCHEMA_VERSION,
    validate_mapping,
)
from cli.v2_aggregate import run_v2_aggregate
from cli.v2_context import ResolvedContext, resolve_v2_context
from cli.v2_derive import replay_derived_into_session, run_v2_derive
from cli.v2_export import run_v2_export
from cli.v2_session import open_v2_session

_ALLOWED_INPUT_KEYS = {"schema_version", "plugin_id", "context_ref", "mapping", "parameters"}


class ToolboxDataContext:
    """Read-only standardized data context passed to pure Toolbox calculation operators.

    Wraps a single shared Rust `PlotSession` + validated `mapping.json` so plugins
    never touch GUI state or PlotSession private internals.
    """

    def __init__(
        self,
        *,
        resolved: ResolvedContext,
        mapping: dict[str, Any],
        session_tuple: tuple[Any, dict[str, Any], dict[str, Any]],
    ) -> None:
        self.resolved = resolved
        self.mapping = mapping
        self._session_tuple = session_tuple
        self._materialized: dict[str, tuple[str, dict[str, Any]]] = {}
        self._bindings_by_role: dict[str, list[dict[str, Any]]] = {}
        for b in mapping["bindings"]:
            self._bindings_by_role.setdefault(b["role"], []).append(b)
        for role, items in self._bindings_by_role.items():
            if role == "cell_voltages":
                items.sort(key=lambda x: int(x.get("element_index", 0)))

    def role_binding(self, role: str) -> dict[str, Any]:
        items = self._bindings_by_role.get(role) or []
        if not items:
            raise CliError(ERR_BAD_ARGS, f"Required role {role!r} is missing from mapping")
        return items[0]

    def role_bindings(self, role: str) -> list[dict[str, Any]]:
        return list(self._bindings_by_role.get(role) or [])

    def _normalized_ast(self, binding: dict[str, Any]) -> dict[str, Any]:
        """Build declarative v2 AST for `sign * (phys * factor + offset)`."""
        var_node: dict[str, Any] = {"op": "var", "key": binding["signal_key"]}
        factor = float(binding["factor"])
        offset = float(binding["offset"])
        sign = int(binding["sign"])
        expr: dict[str, Any] = var_node
        if factor != 1.0:
            expr = {"op": "call", "fn": "mul", "args": [expr, {"op": "const", "value": factor}]}
        if offset != 0.0:
            expr = {"op": "call", "fn": "add", "args": [expr, {"op": "const", "value": offset}]}
        if sign == -1:
            expr = {"op": "call", "fn": "neg", "args": [expr]}
        return expr

    def materialize_normalized_role(self, role: str, *, alias: str | None = None) -> tuple[str, dict[str, Any], ResolvedContext]:
        """Ensure a normalized derived series exists in the shared session for `role`.

        Returns `(signal_key, binding, updated_context)`.
        """
        if role in self._materialized:
            sig_key, b = self._materialized[role]
            return sig_key, b, self.resolved
        b = self.role_binding(role)
        # Fast path: identity transform -> use raw canonical signal_key directly!
        if float(b["factor"]) == 1.0 and float(b["offset"]) == 0.0 and int(b["sign"]) == 1:
            self._materialized[role] = (b["signal_key"], b)
            return b["signal_key"], b, self.resolved

        did = alias or f"tb_{role}"
        res, combined_derived = run_v2_derive(
            self.resolved,
            {
                "definitions": [
                    {
                        "id": did,
                        "name": f"{role} (normalized)",
                        "unit": b["unit"],
                        "ast": self._normalized_ast(b),
                    }
                ]
            },
            session_tuple=self._session_tuple,
            return_combined_derived=True,
        )
        sig_key = str((res.get("data") or {}).get("signals", [{}])[0].get("key") or did)
        from dataclasses import replace

        new_ctx = replace(self.resolved, derived=combined_derived)
        self.resolved = new_ctx
        self._materialized[role] = (sig_key, b)
        return sig_key, b, new_ctx

    def aggregate_role(self, role: str, metrics: list[dict[str, Any]]) -> tuple[dict[str, Any], dict[str, Any]]:
        sig_key, b, ctx = self.materialize_normalized_role(role)
        agg = run_v2_aggregate(
            ctx,
            {"signals": [sig_key], "metrics": metrics},
            session_tuple=self._session_tuple,
        )
        rows = (agg.get("data") or {}).get("rows") or []
        return (rows[0] if rows else {"count": 0, "valid_count": 0, "values": {}}), b

    def envelope_role(self, role: str, *, max_points: int = 80) -> tuple[dict[str, Any], dict[str, Any]]:
        sig_key, b, ctx = self.materialize_normalized_role(role)
        exp = run_v2_export(
            ctx,
            {"format": "envelope", "signals": [sig_key], "max_points": min(200, max(1, int(max_points)))},
            session_tuple=self._session_tuple,
        )
        series_list = (exp.get("data") or {}).get("series") or []
        return (series_list[0] if series_list else {"buckets": []}), b


@dataclass(frozen=True)
class ToolboxPlugin:
    meta: dict[str, Any]
    validate_params: Callable[[dict[str, Any]], dict[str, Any]]
    calculate: Callable[[ToolboxDataContext, dict[str, Any]], dict[str, Any]]


# ---- Built-in generic example plugin 1: `analysis.role_range` (TOOLBOX_DEV.md §4.1) ----
def _validate_role_range_params(params: dict[str, Any]) -> dict[str, Any]:
    extra = set(params.keys()) - {"include_mean"}
    if extra:
        raise CliError(ERR_BAD_ARGS, f"Unexpected parameters for analysis.role_range: {sorted(extra)}")
    inc = params.get("include_mean", True)
    if not isinstance(inc, bool):
        raise CliError(ERR_BAD_ARGS, "parameters.include_mean must be boolean")
    return {"include_mean": inc}


def _calc_role_range(ctx: ToolboxDataContext, params: dict[str, Any]) -> dict[str, Any]:
    metrics: list[dict[str, Any]] = [
        {"id": "min", "op": "min"},
        {"id": "max", "op": "max"},
        {"id": "argmin", "op": "argmin"},
        {"id": "argmax", "op": "argmax"},
    ]
    if params["include_mean"]:
        metrics.append({"id": "mean", "op": "mean"})

    row, binding = ctx.aggregate_role("pack_voltage", metrics)
    vals = row.get("values") or {}
    sig_key = binding["signal_key"]
    unit = binding["unit"]

    table_rows: list[dict[str, Any]] = []
    vmax = clean_float(vals.get("max"), ndigits=6)
    tmax = clean_float(vals.get("argmax"), ndigits=6)
    vmin = clean_float(vals.get("min"), ndigits=6)
    tmin = clean_float(vals.get("argmin"), ndigits=6)

    max_row: dict[str, Any] = {"cells": ["Maximum", vmax]}
    if tmax is not None:
        max_row["jump"] = {"start": max(0.0, tmax - 0.1), "end": max(0.0, tmax + 0.1), "signals": [sig_key]}
    table_rows.append(max_row)

    min_row: dict[str, Any] = {"cells": ["Minimum", vmin]}
    if tmin is not None:
        min_row["jump"] = {"start": max(0.0, tmin - 0.1), "end": max(0.0, tmin + 0.1), "signals": [sig_key]}
    table_rows.append(min_row)

    if params["include_mean"]:
        table_rows.append({"cells": ["Mean", clean_float(vals.get("mean"), ndigits=6)]})

    env, _ = ctx.envelope_role("pack_voltage", max_points=80)
    points: list[dict[str, Any]] = []
    for bk in (env.get("buckets") or [])[:200]:
        t = clean_float(bk.get("t"), ndigits=6)
        mn = clean_float(bk.get("min"), ndigits=6)
        mx = clean_float(bk.get("max"), ndigits=6)
        mu = clean_float(bk.get("mean"), ndigits=6)
        if t is None:
            continue
        pt: dict[str, Any] = {"x": t, "y": mu, "min": mn, "max": mx}
        if tmax is not None and mx is not None and vmax is not None and abs(mx - vmax) <= 1e-6:
            pt["jump"] = {"start": max(0.0, t - 0.1), "end": max(0.0, t + 0.1), "signals": [sig_key]}
        points.append(pt)

    return {
        "schema_version": TOOLBOX_SCHEMA_VERSION,
        "tables": [
            {
                "id": "range",
                "name": "电压统计",
                "columns": [
                    {"id": "metric", "name": "统计项", "unit": "", "type": "string"},
                    {"id": "value", "name": "电压", "unit": unit, "type": "number"},
                ],
                "rows": table_rows,
                "total_rows": len(table_rows),
                "truncated": False,
            }
        ],
        "charts": [
            {
                "id": "voltage",
                "title": "电压范围",
                "kind": "envelope",
                "x_label": "时间",
                "x_unit": "s",
                "y_label": "电压",
                "y_unit": unit,
                "series": [{"name": "pack_voltage", "points": points}],
                "truncated": False,
            }
        ],
        "warnings": [],
        "artifacts": [],
    }


# ---- Built-in generic example plugin 2: `analysis.current_summary` (validates sign flip & direction gate) ----
def _validate_current_summary_params(params: dict[str, Any]) -> dict[str, Any]:
    if params:
        raise CliError(ERR_BAD_ARGS, f"Unexpected parameters for analysis.current_summary: {sorted(params.keys())}")
    return {}


def _calc_current_summary(ctx: ToolboxDataContext, _params: dict[str, Any]) -> dict[str, Any]:
    metrics = [
        {"id": "min", "op": "min"},
        {"id": "max", "op": "max"},
        {"id": "mean", "op": "mean"},
        {"id": "charge_as", "op": "trapz"},
    ]
    row, binding = ctx.aggregate_role("pack_current", metrics)
    vals = row.get("values") or {}
    t_rows = [
        {"cells": ["Max Charge Current", clean_float(vals.get("max"), ndigits=6)]},
        {"cells": ["Min (Peak Discharge) Current", clean_float(vals.get("min"), ndigits=6)]},
        {"cells": ["Mean Current", clean_float(vals.get("mean"), ndigits=6)]},
        {"cells": ["Net Charge Integral (A·s)", clean_float(vals.get("charge_as"), ndigits=6)]},
    ]
    return {
        "schema_version": TOOLBOX_SCHEMA_VERSION,
        "tables": [
            {
                "id": "current_summary",
                "name": "标准电流统计（充电为正）",
                "columns": [
                    {"id": "metric", "name": "指标", "unit": "", "type": "string"},
                    {"id": "value", "name": "数值", "unit": binding["unit"], "type": "number"},
                ],
                "rows": t_rows,
                "total_rows": len(t_rows),
                "truncated": False,
            }
        ],
        "charts": [],
        "warnings": [],
        "artifacts": [],
    }


# ---- Static trusted plugin registry (no dynamic imports or model-specified module paths) ----
_TRUSTED_REGISTRY: dict[str, ToolboxPlugin] = {
    "analysis.role_range": ToolboxPlugin(
        meta={
            "schema_version": TOOLBOX_SCHEMA_VERSION,
            "id": "analysis.role_range",
            "name": "标准角色范围统计",
            "description": "对所选时间窗的标准化电压计算范围与平均值",
            "required_roles": ["pack_voltage"],
            "parameter_schema": {
                "$schema": "https://json-schema.org/draft/2020-12/schema",
                "type": "object",
                "properties": {"include_mean": {"type": "boolean", "default": True}},
                "additionalProperties": False,
            },
            "supports_waveform_jump": True,
        },
        validate_params=_validate_role_range_params,
        calculate=_calc_role_range,
    ),
    "analysis.current_summary": ToolboxPlugin(
        meta={
            "schema_version": TOOLBOX_SCHEMA_VERSION,
            "id": "analysis.current_summary",
            "name": "标准电流方向与积分统计",
            "description": "按充电为正标准方向计算电流极值与安秒积分（未知方向或待复核时拒绝计算）",
            "required_roles": ["pack_current"],
            "parameter_schema": {
                "$schema": "https://json-schema.org/draft/2020-12/schema",
                "type": "object",
                "properties": {},
                "additionalProperties": False,
            },
            "supports_waveform_jump": False,
        },
        validate_params=_validate_current_summary_params,
        calculate=_calc_current_summary,
    ),
}


def list_toolbox_plugins() -> list[dict[str, Any]]:
    """Return static metadata list of all registered trusted Toolbox plugins."""
    return [dict(_TRUSTED_REGISTRY[pid].meta) for pid in sorted(_TRUSTED_REGISTRY.keys())]


def invoke_toolbox(request: dict[str, Any]) -> dict[str, Any]:
    """Validate `$defs/Input`, enforce mapping & direction gates, and execute a registered plugin."""
    if not isinstance(request, dict):
        raise CliError(ERR_BAD_ARGS, "Toolbox input must be a JSON object")
    extra = set(request.keys()) - _ALLOWED_INPUT_KEYS
    if extra:
        raise CliError(ERR_BAD_ARGS, f"Unexpected keys in Toolbox input: {sorted(extra)}")
    if request.get("schema_version") != TOOLBOX_SCHEMA_VERSION:
        raise CliError(ERR_BAD_ARGS, f"Toolbox input schema_version must be {TOOLBOX_SCHEMA_VERSION!r}")

    plugin_id = request.get("plugin_id")
    if not isinstance(plugin_id, str) or not plugin_id:
        raise CliError(ERR_BAD_ARGS, "Toolbox input requires non-empty string plugin_id")
    plugin = _TRUSTED_REGISTRY.get(plugin_id)
    if plugin is None:
        raise CliError(
            ERR_UNSUPPORTED,
            f"Unknown or unregistered Toolbox plugin: {plugin_id!r}",
            details={"plugin_id": plugin_id, "available_plugins": sorted(_TRUSTED_REGISTRY.keys())},
        )

    raw_params = request.get("parameters")
    if not isinstance(raw_params, dict) or len(raw_params) > 64:
        raise CliError(ERR_BAD_ARGS, "Toolbox input parameters must be an object (<= 64 properties)")
    clean_params = plugin.validate_params(raw_params)

    ctx_ref = request.get("context_ref")
    if not isinstance(ctx_ref, dict) or not ctx_ref.get("id") or not ctx_ref.get("path"):
        raise CliError(ERR_BAD_ARGS, "Toolbox input requires context_ref.{id, path}")
    resolved = resolve_v2_context({"ref": ctx_ref})

    with open_v2_session(resolved) as session_tuple:
        session, info, origin = session_tuple
        catalog, _alias = replay_derived_into_session(session, info, resolved, origin)
        catalog_keys = {str(s.get("key") or "") for s in catalog if s.get("key")}

        mapping = validate_mapping(
            request.get("mapping"),
            dbc_by_channel=resolved.dbc_by_channel,
            catalog_keys=catalog_keys,
        )

        # Check required roles presence & pending-review gates
        by_role: dict[str, list[dict[str, Any]]] = {}
        for b in mapping["bindings"]:
            by_role.setdefault(b["role"], []).append(b)

        missing_roles: list[str] = []
        pending_review: list[dict[str, Any]] = []
        for req_role in plugin.meta["required_roles"]:
            items = by_role.get(req_role) or []
            if not items:
                missing_roles.append(req_role)
                continue
            for item in items:
                if item["review_required"] or (
                    req_role in DIRECTIONAL_ROLES and item.get("source_current_direction") == "unknown"
                ):
                    pending_review.append(
                        {
                            "role": req_role,
                            "signal_key": item["signal_key"],
                            "reason": item.get("review_reason") or "binding requires human review before execution",
                        }
                    )
        if missing_roles:
            raise CliError(
                ERR_BAD_ARGS,
                f"Plugin {plugin_id!r} missing required mapped roles: {missing_roles}",
                details={"missing_roles": missing_roles},
            )
        if pending_review:
            raise CliError(
                ERR_BAD_ARGS,
                f"Plugin {plugin_id!r} blocked: required role bindings require manual review",
                details={"pending_review": pending_review},
            )

        data_ctx = ToolboxDataContext(
            resolved=resolved,
            mapping=mapping,
            session_tuple=session_tuple,
        )
        result = plugin.calculate(data_ctx, clean_params)

    encoded = dumps_compact(result).encode("utf-8")
    if len(encoded) > MAX_RESPONSE_BYTES:
        raise CliError(
            ERR_LIMIT_EXCEEDED,
            f"Toolbox result exceeds {MAX_RESPONSE_BYTES} byte budget ({len(encoded)} bytes)",
            details={"bytes": len(encoded), "max_bytes": MAX_RESPONSE_BYTES},
        )
    return result


__all__ = [
    "ToolboxDataContext",
    "ToolboxPlugin",
    "invoke_toolbox",
    "list_toolbox_plugins",
]
