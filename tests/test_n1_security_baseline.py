"""N1 security upgrade & compatibility baseline tests.

Covers:
1. Rust `serde_json` direct dependency and ALL `Cargo.lock` resolved versions >= 1.0.157
   (RUSTSEC-2026-0649 & RUSTSEC-2026-0650).
2. `THIRD_PARTY_NOTICES.md` freshness and `deny.toml` license allowlist compliance across
   every resolved runtime Rust crate.
3. Controlled rejection of malicious deeply nested JSON, oversized JSON, illegal ASTs,
   and arbitrary script execution attempts across Rust `PlotSession`, Python formula compiler,
   headless CLI, and MCP stdio server.
4. Preservation of v1 CLI/MCP behavior and v1 `diff(x)` derivative semantics.
"""
from __future__ import annotations

import io
import json
import re
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import fast_blf_core as core
from cli import mcp_server
from cli.cmd_stats import run_stats_or_eval
from cli.schema import ERR_LIMIT_EXCEEDED, MAX_REQUEST_BYTES, CliError, loads_bounded
from cli.session_core import open_native_session
from gui.computed_expr import ExprCompileError, compile_expression


def _parse_semver_tuple(ver: str) -> tuple[int, int, int]:
    m = re.search(r"(\d+)\.(\d+)\.(\d+)", ver)
    assert m is not None, f"Cannot parse semver from {ver!r}"
    return (int(m.group(1)), int(m.group(2)), int(m.group(3)))


def _create_mini_blf_dbc(tmp_path: Path) -> tuple[Path, Path]:
    import can

    dbc_path = tmp_path / "mini.dbc"
    dbc_path.write_text(
        'VERSION ""\n'
        'NS_ :\n'
        'BS_:\n'
        'BU_: BMS\n'
        'BO_ 256 PackMsg: 8 BMS\n'
        ' SG_ Voltage : 0|16@1+ (0.1,0) [0|1000] "V" Vector__XXX\n'
        ' SG_ Current : 16|16@1- (0.1,0) [-500|500] "A" Vector__XXX\n',
        encoding="utf-8",
    )
    blf_path = tmp_path / "mini.blf"
    with can.BLFWriter(str(blf_path)) as writer:
        for i in range(6):
            # Voltage ramps linearly: 2.0 * t -> v1 diff(Voltage) == 2.0 V/s
            v_raw = int(round((2.0 * i) / 0.1))
            c_raw = int(round(10.0 / 0.1))
            data = v_raw.to_bytes(2, "little", signed=False) + c_raw.to_bytes(2, "little", signed=True) + b"\x00\x00\x00\x00"
            writer.on_message_received(
                can.Message(arbitration_id=256, data=data, timestamp=1000.0 + float(i), channel=0, is_extended_id=False)
            )
    return blf_path, dbc_path


def test_n1_serde_json_version_and_lockfile_satisfy_rustsec() -> None:
    cargo_toml = tomllib.loads((REPO_ROOT / "crates" / "fast_blf_core" / "Cargo.toml").read_text(encoding="utf-8"))
    dep = cargo_toml["dependencies"]["serde_json"]
    dep_ver = dep if isinstance(dep, str) else dep["version"]
    assert _parse_semver_tuple(dep_ver) >= (1, 0, 157), f"Direct serde_json constraint too low: {dep_ver!r}"

    lock = tomllib.loads((REPO_ROOT / "Cargo.lock").read_text(encoding="utf-8"))
    serde_json_pkgs = [p for p in lock.get("package", []) if p.get("name") == "serde_json"]
    assert serde_json_pkgs, "serde_json missing from Cargo.lock"
    for pkg in serde_json_pkgs:
        ver = str(pkg["version"])
        assert _parse_semver_tuple(ver) >= (1, 0, 157), (
            f"Cargo.lock contains vulnerable serde_json {ver} (need >= 1.0.157 for RUSTSEC-2026-0649/0650)"
        )


def test_n1_third_party_notices_and_license_audit() -> None:
    proc = subprocess.run(
        [sys.executable, str(REPO_ROOT / "scripts" / "gen_third_party_notices.py"), "--check"],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"THIRD_PARTY_NOTICES check failed:\n{proc.stdout}\n{proc.stderr}"

    deny = tomllib.loads((REPO_ROOT / "deny.toml").read_text(encoding="utf-8"))
    allowed = set(deny["licenses"]["allow"])

    meta_proc = subprocess.run(
        ["cargo", "metadata", "--format-version", "1", "--locked", "--offline"],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    assert meta_proc.returncode == 0, f"cargo metadata failed: {meta_proc.stderr}"
    meta = json.loads(meta_proc.stdout)
    packages = {p["id"]: p for p in meta["packages"]}
    ws_members = set(meta["workspace_members"])
    nodes = {n["id"]: n for n in meta["resolve"]["nodes"]}

    visited: set[str] = set()
    stack = list(ws_members)
    while stack:
        cur = stack.pop()
        if cur in visited:
            continue
        visited.add(cur)
        node = nodes.get(cur)
        if not node:
            continue
        for dep in node.get("deps", []):
            kinds = dep.get("dep_kinds") or []
            if not kinds or any(dk.get("kind") != "dev" for dk in kinds):
                stack.append(dep["pkg"])

    def _spdx_satisfied(expr: str) -> bool:
        # Handle OR / AND expressions conservatively:
        # every OR-branch satisfies if all AND-terms in that branch are in `allowed`.
        cleaned = expr.replace("(", " ").replace(")", " ")
        or_branches = re.split(r"\s+OR\s+|/", cleaned)
        for branch in or_branches:
            and_terms = [t.strip() for t in re.split(r"\s+AND\s+", branch) if t.strip()]
            if and_terms and all(t in allowed for t in and_terms):
                return True
        return False

    bad: list[tuple[str, str, str]] = []
    for pkg_id in visited - ws_members:
        pkg = packages[pkg_id]
        lic = str(pkg.get("license") or "").strip()
        if not lic:
            # Some crates only declare license_file (e.g., ring/webpki/etc. if present)
            if pkg.get("license_file"):
                continue
            bad.append((pkg["name"], pkg["version"], "MISSING"))
        elif not _spdx_satisfied(lic):
            bad.append((pkg["name"], pkg["version"], lic))
    assert not bad, f"Disallowed Rust crate licenses found: {bad}"


def test_n1_rejects_malicious_json_and_illegal_ast_in_rust_session(tmp_path: Path) -> None:
    blf_path, dbc_path = _create_mini_blf_dbc(tmp_path)
    with open_native_session([str(blf_path)], {1: str(dbc_path)}) as (session, _info):
        # 1. Malicious deeply nested JSON (2000 levels) must fail cleanly without crash
        deep_json = '{"a":' * 2000 + "1" + "}" * 2000
        with pytest.raises(Exception, match="嵌套深度"):
            session.add_computed_signal(deep_json)

        # 2. Oversized JSON (> 128 KiB) must be rejected
        huge_json = json.dumps({
            "key": "calc/huge",
            "name": "huge",
            "expr_text": "x" * (MAX_REQUEST_BYTES + 2048),
            "ast": {"op": "var", "key": "ch1/PackMsg/Voltage"},
        })
        with pytest.raises(Exception, match="体积超限"):
            session.add_computed_signal(huge_json)

        # 3. Illegal AST op / unknown function / unexpected top-level script field
        for bad_spec in (
            {"key": "calc/a", "name": "a", "ast": {"op": "exec", "code": "import os"}},
            {"key": "calc/b", "name": "b", "ast": {"op": "unary", "fn_name": "eval", "arg": {"op": "var", "key": "ch1/PackMsg/Voltage"}}},
            {"key": "calc/c", "name": "c", "ast": {"op": "binary", "fn_name": "__import__", "left": {"op": "const", "value": 1.0}, "right": {"op": "const", "value": 2.0}}},
            {"key": "calc/d", "name": "d", "script": "rm -rf /", "ast": {"op": "var", "key": "ch1/PackMsg/Voltage"}},
            {"key": "calc/e", "name": "e", "ast": {"op": "movavg", "window": 0, "arg": {"op": "var", "key": "ch1/PackMsg/Voltage"}}},
        ):
            with pytest.raises(Exception):
                session.add_computed_signal(json.dumps(bad_spec))

        # 4. Excess AST depth (> 32)
        node: dict = {"op": "var", "key": "ch1/PackMsg/Voltage"}
        for _ in range(34):
            node = {"op": "unary", "fn_name": "abs", "arg": node}
        with pytest.raises(Exception, match="深度"):
            session.add_computed_signal(json.dumps({"key": "calc/deep", "name": "deep", "ast": node}))


def test_n1_rejects_arbitrary_script_execution_and_deep_expr() -> None:
    cat = ["ch1/PackMsg/Voltage", "ch1/PackMsg/Current"]
    malicious_exprs = [
        "__import__('os').system('echo pwn')",
        "eval('1+1')",
        "exec('import os')",
        "open('/etc/passwd').read()",
        "(lambda: 1)()",
        "[x for x in (1, 2)]",
        "().__class__.__bases__[0].__subclasses__()",
        "Voltage.__class__",
        "Voltage[0]",
        "f'{Voltage}'",
        "abs(x=Voltage)",
        "abs(" * 40 + "Voltage" + ")" * 40,
    ]
    for expr in malicious_exprs:
        with pytest.raises(ExprCompileError):
            compile_expression(expr, catalog_keys=cat)


def test_n1_mcp_server_rejects_deep_and_oversized_json_gracefully() -> None:
    deep_line = '{"a":' * 500 + "1" + "}" * 500
    huge_line = '{"jsonrpc":"2.0","id":1,"method":"ping","params":{"pad":"' + ("x" * (MAX_REQUEST_BYTES + 1024)) + '"}}'
    valid_ping = '{"jsonrpc":"2.0","id":9,"method":"ping"}'

    inp = io.StringIO(f"{deep_line}\n{huge_line}\n{valid_ping}\n")
    out = io.StringIO()
    rc = mcp_server.serve_stdio(stdin=inp, stdout=out)
    assert rc == 0
    lines = [json.loads(line) for line in out.getvalue().splitlines() if line.strip()]
    assert len(lines) == 3
    assert "error" in lines[0] and "LIMIT_EXCEEDED" in lines[0]["error"]["message"]
    assert "error" in lines[1] and "LIMIT_EXCEEDED" in lines[1]["error"]["message"]
    assert lines[2].get("id") == 9 and "result" in lines[2]

    with pytest.raises(CliError) as exc_info:
        loads_bounded(deep_line)
    assert exc_info.value.code == ERR_LIMIT_EXCEEDED


def test_n1_preserves_v1_eval_diff_derivative_semantics(tmp_path: Path) -> None:
    blf_path, dbc_path = _create_mini_blf_dbc(tmp_path)
    res = run_stats_or_eval(
        command="eval",
        blf_paths=[str(blf_path)],
        dbc_specs=[f"1:{dbc_path}"],
        signals=None,
        expr="diff(Voltage)",
        name="dVdt",
        unit="V/s",
    )
    assert res["ok"] is True
    assert res["schema_version"] == "1.0"
    sig = res["results"][0]
    assert sig["name"] == "dVdt"
    # Voltage ramps at 2.0 V/s; v1 diff returns [0.0, 2.0, 2.0, 2.0, 2.0, 2.0]
    assert sig["max"] == pytest.approx(2.0, abs=1e-6)
    assert sig["min"] == pytest.approx(0.0, abs=1e-6)
