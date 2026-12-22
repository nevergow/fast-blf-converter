#!/usr/bin/env python3
"""Generate or verify the Rust crate section of THIRD_PARTY_NOTICES.md.

Uses only the Python standard library and ``cargo metadata``.
The script replaces only the block delimited by:
    <!-- BEGIN RUST CRATES -->
    ...
    <!-- END RUST CRATES -->
so hand-maintained notices for Qt/PySide6, Apache ECharts, CPython, and
bundled C libraries stay intact.

Usage:
    python3 scripts/gen_third_party_notices.py
    python3 scripts/gen_third_party_notices.py --check
    python3 scripts/gen_third_party_notices.py --stdout
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

BEGIN_MARKER = "<!-- BEGIN RUST CRATES -->"
END_MARKER = "<!-- END RUST CRATES -->"


def _repo_root() -> Path:
    return Path(__file__).resolve().parent.parent


def _run_cargo_metadata(root: Path, offline: bool = True) -> dict:
    cmd = ["cargo", "metadata", "--format-version", "1", "--locked"]
    if offline:
        cmd.append("--offline")
    env = os.environ.copy()
    cargo_bin = Path.home() / ".cargo" / "bin"
    if cargo_bin.is_dir():
        path_parts = env.get("PATH", "").split(os.pathsep) if env.get("PATH") else []
        if str(cargo_bin) not in path_parts:
            env["PATH"] = str(cargo_bin) + os.pathsep + env.get("PATH", "")
    proc = subprocess.run(
        cmd,
        cwd=str(root),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0 and offline:
        # Fallback without --offline if cache needs metadata resolution
        proc = subprocess.run(
            ["cargo", "metadata", "--format-version", "1", "--locked"],
            cwd=str(root),
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
    if proc.returncode != 0:
        raise RuntimeError(
            f"cargo metadata failed (exit={proc.returncode}): {proc.stderr.strip()}"
        )
    return json.loads(proc.stdout)


def _collect_crates(meta: dict, include_dev: bool = False) -> list[dict]:
    packages = {pkg["id"]: pkg for pkg in meta.get("packages", [])}
    workspace_members = set(meta.get("workspace_members", []))
    resolve = meta.get("resolve") or {}
    nodes = {node["id"]: node for node in resolve.get("nodes", [])}

    visited: set[str] = set()
    queue = list(workspace_members)
    while queue:
        current = queue.pop()
        if current in visited:
            continue
        visited.add(current)
        node = nodes.get(current)
        if not node:
            continue
        for dep in node.get("deps", []):
            dep_kinds = dep.get("dep_kinds") or []
            if include_dev or not dep_kinds or any(
                dk.get("kind") != "dev" for dk in dep_kinds
            ):
                queue.append(dep["pkg"])

    third_party_ids = visited - workspace_members
    crates: list[dict] = []
    for pkg_id in third_party_ids:
        pkg = packages.get(pkg_id)
        if not pkg:
            continue
        name = pkg["name"]
        version = pkg["version"]
        license_expr = pkg.get("license")
        if not license_expr:
            license_file = pkg.get("license_file")
            license_expr = f"See {license_file}" if license_file else "UNKNOWN"
        repo = (
            pkg.get("repository")
            or pkg.get("homepage")
            or f"https://crates.io/crates/{name}"
        )
        crates.append(
            {
                "name": name,
                "version": version,
                "license": license_expr.strip(),
                "repository": repo.strip(),
            }
        )

    crates.sort(key=lambda item: (item["name"].lower(), item["name"], item["version"]))
    return crates


def _escape_md_cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ").strip()


def render_rust_section(crates: list[dict]) -> str:
    unique_names = len({c["name"] for c in crates})
    lines = [
        BEGIN_MARKER,
        f"以下清单由 `scripts/gen_third_party_notices.py` 基于 `cargo metadata --format-version 1 --locked --offline` 自动生成（不含开发/测试专用依赖），共 **{len(crates)}** 个 crate 条目（**{unique_names}** 个不同 crate 名称）。",
        "",
        "- 全部运行时与构建期 Rust 依赖均采用宽松开源许可（`MIT`、`Apache-2.0`、`Apache-2.0 WITH LLVM-exception`、`BSD-2-Clause`、`BSD-3-Clause`、`Zlib`、`Unicode-3.0`、`ISC`、`BSL-1.0`、`Unlicense`、`0BSD`、`CC0-1.0`、`MIT-0`）。",
        "- 注：`r-efi` 为三选一许可 `MIT OR Apache-2.0 OR LGPL-2.1-or-later`，本项目按 `MIT` / `Apache-2.0` 选用。",
        "- 对应许可全文保存在本仓库与发行目录的 `LICENSES/` 目录下（项目自身 MIT 许可位于根目录 `LICENSE`）。",
        "",
        "| Crate | Version | License | Repository |",
        "| --- | --- | --- | --- |",
    ]
    for crate in crates:
        name = _escape_md_cell(crate["name"])
        version = _escape_md_cell(crate["version"])
        lic = _escape_md_cell(crate["license"])
        repo = _escape_md_cell(crate["repository"])
        lines.append(f"| `{name}` | `{version}` | `{lic}` | {repo} |")
    lines.append(END_MARKER)
    return "\n".join(lines)


def _replace_section(doc: str, rendered: str) -> str:
    start = doc.find(BEGIN_MARKER)
    end = doc.find(END_MARKER)
    if start == -1 or end == -1 or end < start:
        raise ValueError(
            f"Missing or malformed markers ({BEGIN_MARKER} / {END_MARKER}) in THIRD_PARTY_NOTICES.md"
        )
    end_after = end + len(END_MARKER)
    return doc[:start] + rendered + doc[end_after:]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Generate or verify the Rust crate inventory in THIRD_PARTY_NOTICES.md."
    )
    parser.add_argument(
        "--notices",
        type=Path,
        default=None,
        help="Path to THIRD_PARTY_NOTICES.md (defaults to repo root).",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Check whether THIRD_PARTY_NOTICES.md is up to date without writing.",
    )
    parser.add_argument(
        "--stdout",
        action="store_true",
        help="Print the generated Rust crate Markdown section to stdout.",
    )
    parser.add_argument(
        "--include-dev",
        action="store_true",
        help="Include dev-only dependencies in addition to normal/build dependencies.",
    )
    args = parser.parse_args(argv)

    root = _repo_root()
    notices_path = args.notices or (root / "THIRD_PARTY_NOTICES.md")

    meta = _run_cargo_metadata(root)
    crates = _collect_crates(meta, include_dev=args.include_dev)
    rendered = render_rust_section(crates)

    if args.stdout:
        print(rendered)
        return 0

    current = notices_path.read_text(encoding="utf-8")
    updated = _replace_section(current, rendered)

    if args.check:
        if current == updated:
            print(
                f"OK: {notices_path} is up to date ({len(crates)} crate entries)."
            )
            return 0
        print(
            f"OUT OF DATE: {notices_path} differs from cargo metadata. "
            "Run: python3 scripts/gen_third_party_notices.py",
            file=sys.stderr,
        )
        return 1

    notices_path.write_text(updated, encoding="utf-8")
    print(f"Updated {notices_path} with {len(crates)} Rust crate entries.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
