"""Single-flight, latest-only native waveform refinement.

The worker owns immutable query parameters and never accesses GUI state. All
requests, revisions, counters and accepted results are managed on the Qt thread.
"""
from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Qt, Signal, Slot

try:
    from plot_viewport import query_view
except ImportError:
    from gui.plot_viewport import query_view


@dataclass(frozen=True)
class ViewRequest:
    revision: int
    session: object
    bounds: tuple[float, float]
    width: int
    keys: tuple[str, ...]
    scope: tuple[str, ...] | None
    time_format: str


class _ViewJob(QRunnable):
    def __init__(self, request: ViewRequest, reply):
        super().__init__()
        self.request = request
        self.reply = reply

    def run(self):
        req = self.request
        result, error = None, None
        try:
            result = query_view(req.session, *req.bounds, req.width, req.scope)
        except Exception as exc:  # Native errors are reported on the GUI thread.
            error = f"{type(exc).__name__}: {exc}"
        try:
            self.reply.emit((req, result, error))
        except RuntimeError:
            # The owner may close while the native call is running.
            pass


class LatestViewRefiner(QObject):
    ready = Signal(object, object, object)
    _reply = Signal(object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._revision = 0
        self._pending = None
        self._running = False
        self.started = 0
        self.applied = 0
        self.discarded = 0
        self.failed = 0
        self._reply.connect(self._accept, Qt.ConnectionType.QueuedConnection)

    @property
    def busy(self) -> bool:
        return self._running or self._pending is not None

    def invalidate(self) -> None:
        self._revision += 1
        if self._pending is not None:
            self.discarded += 1
            self._pending = None

    def request(self, session, bounds, width, keys, scope, time_format) -> None:
        self.invalidate()
        self._pending = ViewRequest(self._revision, session, tuple(bounds), width,
                                    tuple(keys), None if scope is None else tuple(scope), time_format)
        self._start_latest()

    def _start_latest(self) -> None:
        if self._running or self._pending is None:
            return
        request, self._pending = self._pending, None
        self._running = True
        self.started += 1
        QThreadPool.globalInstance().start(_ViewJob(request, self._reply))

    @Slot(object)
    def _accept(self, reply) -> None:
        self._running = False
        request, result, error = reply
        if request.revision == self._revision:
            self.ready.emit(request, result, error)
        else:
            self.discarded += 1
        self._start_latest()
