"""GUI-owned latest-only mailbox for native enum readouts."""
from dataclasses import dataclass
import logging
import math

from PySide6.QtCore import QObject, QRunnable, QThreadPool, QTimer, Qt, Signal, Slot

_LOG = logging.getLogger(__name__)
_MAX_KEYS = 256
_MAX_TIMES = 8


@dataclass(frozen=True)
class _ReadRequest:
    revision: int
    keys: tuple[str, ...]
    times: tuple[float, ...]
    offset: float


class _ReadJob(QRunnable):
    def __init__(self, request, sample, reply):
        super().__init__()
        self.request = request
        self.sample = sample
        self.reply = reply

    def run(self):
        req = self.request
        values = {t: {} for t in req.times}
        try:
            for i in range(0, len(req.keys), _MAX_KEYS):
                keys = req.keys[i:i + _MAX_KEYS]
                for j in range(0, len(req.times), _MAX_TIMES):
                    times = req.times[j:j + _MAX_TIMES]
                    try:
                        batch = self.sample(list(keys), [t + req.offset for t in times])
                        for key in keys:
                            row = batch.get(key)
                            if row is not None:
                                for t, value in zip(times, row, strict=True):
                                    values[t][key] = value
                    except Exception:
                        _LOG.exception("Enum readout failed (keys %d–%d, times %s)", i, i + len(keys), times)
                        for t in times:
                            for key in keys:
                                values[t].pop(key, None)
        finally:
            try:
                self.reply.emit((req, values))
            except RuntimeError:
                # Receiver was destroyed while the native call was running.
                pass


class EnumSampleQuery(QObject):
    """Only the worker calls the bound native method; the UI owns all versions.

    Keep accepted results only for current times, including empty results. A
    changing hover therefore doesn't re-read an unchanged cursor, nor does an
    exception/absent value result in a refresh loop.
    """

    changed = Signal()
    _reply = Signal(object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._sample = None
        self._context = None
        self._target = None
        self._revision = 0
        self._running = False
        self._values = {}
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._start_latest)
        self._reply.connect(self._accept, Qt.ConnectionType.QueuedConnection)

    def set_source(self, sample):
        self._sample = sample
        self.invalidate()

    def invalidate(self):
        self._timer.stop()
        self._context = None
        self._target = None
        self._values.clear()
        self._revision += 1

    def request(self, keys, times, *, mode, offset):
        if self._sample is None:
            return
        keys = tuple(sorted(set(keys)))
        times = tuple(sorted({t for t in times if t is not None and math.isfinite(t)})) if keys else ()
        context = (keys, mode, offset)
        if context != self._context:
            self.invalidate()
            self._context = context
        if self._target is not None and self._target.times == times:
            return
        self._revision += 1
        self._target = _ReadRequest(self._revision, keys, times, offset)
        self._values = {t: self._values[t] for t in times if t in self._values}
        if times and not self._running and not self._timer.isActive():
            self._timer.start(0)

    def value(self, key, time):
        return self._values.get(time, {}).get(key)

    @Slot()
    def _start_latest(self):
        target = self._target
        if self._running or self._sample is None or target is None:
            return
        missing = tuple(t for t in target.times if t not in self._values)
        if not missing:
            return
        self._running = True
        request = _ReadRequest(target.revision, target.keys, missing, target.offset)
        QThreadPool.globalInstance().start(_ReadJob(request, self._sample, self._reply))

    @Slot(object)
    def _accept(self, reply):
        self._running = False
        request, values = reply
        if self._target is not None and request.revision == self._target.revision:
            self._values.update(values)
            self.changed.emit()
        self._start_latest()
