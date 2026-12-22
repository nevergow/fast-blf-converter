"""Shared pytest teardown to prevent Qt top-level widget accumulation across tests.

Without destroying top-level QWidgets created by GUI tests, hundreds of hidden
MainWindow/PreviewWorkspace trees remain registered in the single QApplication
and get re-polished on every subsequent setStyleSheet()/processEvents(), causing
quadratic slowdown across a full `pytest tests/` run.
"""
from __future__ import annotations

import gc
import sys

import pytest


@pytest.fixture(autouse=True)
def _cleanup_leaked_qt_widgets():
    before_ids: set[int] = set()
    qtwidgets = sys.modules.get("PySide6.QtWidgets")
    if qtwidgets is not None:
        app = qtwidgets.QApplication.instance()
        if app is not None:
            before_ids = {id(w) for w in app.topLevelWidgets()}

    yield

    qtwidgets = sys.modules.get("PySide6.QtWidgets")
    if qtwidgets is None:
        return
    app = qtwidgets.QApplication.instance()
    if app is None:
        return

    qtcore = sys.modules.get("PySide6.QtCore")
    leaked = [w for w in app.topLevelWidgets() if id(w) not in before_ids]
    for widget in leaked:
        try:
            widget.hide()
        except RuntimeError:
            continue
        try:
            widget.close()
        except RuntimeError:
            pass
        try:
            widget.deleteLater()
        except RuntimeError:
            pass

    if leaked:
        if qtcore is not None:
            qtcore.QCoreApplication.sendPostedEvents(
                None, qtcore.QEvent.Type.DeferredDelete
            )
        app.processEvents()
        gc.collect()
        if qtcore is not None:
            qtcore.QCoreApplication.sendPostedEvents(
                None, qtcore.QEvent.Type.DeferredDelete
            )
        app.processEvents()
