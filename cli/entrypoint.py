"""Standalone console CLI & stdio MCP entrypoint for PyInstaller frozen bundles (Roadmap B1)."""
from __future__ import annotations

import sys
from pathlib import Path

_ROOT = str(Path(__file__).resolve().parent.parent)
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

# Keep headless CLI/MCP strictly Qt-free. In shared onedir PyInstaller bundles,
# PySide6 native binaries coexist in the same directory for the GUI executable
# while cli_a excludes PySide6 Python support modules; blocking PySide6 here
# guarantees optional Qt imports (e.g. gui/computed_expr.py) cleanly hit
# ImportError instead of loading a partial libshiboken runtime.
sys.modules.setdefault("PySide6", None)  # type: ignore[arg-type]
sys.modules.setdefault("shiboken6", None)  # type: ignore[arg-type]

from cli.main import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
