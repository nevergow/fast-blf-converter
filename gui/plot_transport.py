"""Read-only waveform columns with compatibility for legacy native views."""
from __future__ import annotations

from array import array
from collections.abc import Sequence


class PackedColumn(Sequence[float]):
    """A read-only numeric sequence backed by a typed native buffer.

    Iteration and slicing reuse the buffer. Value equality preserves the GUI's
    existing list-based consumers without eagerly allocating Python floats.
    """

    __slots__ = ("_buffer",)

    def __init__(self, values):
        view = memoryview(values)
        if view.format != "d":
            view = view.cast("d")
        self._buffer = view if view.readonly else view.toreadonly()

    @property
    def buffer(self) -> memoryview:
        return self._buffer

    def __len__(self) -> int:
        return len(self._buffer)

    def __iter__(self):
        return iter(self._buffer)

    def __getitem__(self, index):
        value = self._buffer[index]
        return PackedColumn(value) if isinstance(index, slice) else value

    def __eq__(self, other):
        if self is other:
            return True
        if isinstance(other, PackedColumn):
            return self._buffer == other._buffer
        if isinstance(other, (list, tuple, memoryview)):
            return len(self) == len(other) and all(a == b for a, b in zip(self, other))
        return NotImplemented


def unpack_view(result: dict) -> dict:
    """Expose packed native columns as typed buffer views without materializing lists."""
    if result.get("_array_encoding") != "f64-native":
        return result
    result["t"] = memoryview(result["t"]).cast("d")
    for item in result["series"]:
        for name in ("min", "max", "mean"):
            item[name] = memoryview(item[name]).cast("d")
    return result


def query_view(session, t0, t1, width, keys=None):
    """Use the packed query when supported, preserving the requested key scope."""
    if keys is not None:
        if hasattr(session, "view_keys_packed"):
            return unpack_view(session.view_keys_packed(t0, t1, width, list(keys)))
        if hasattr(session, "view_keys"):
            return session.view_keys(t0, t1, width, list(keys))
    if hasattr(session, "view_packed"):
        return unpack_view(session.view_packed(t0, t1, width))
    return session.view(t0, t1, width)


def numeric_column(values):
    if isinstance(values, PackedColumn):
        return values
    if isinstance(values, memoryview):
        return PackedColumn(values)
    return list(values or [])


def time_column(values, offset: float):
    if isinstance(values, memoryview):
        if not offset:
            return PackedColumn(values)
        return PackedColumn(array("d", (t - offset for t in values)))
    return [float(t) - offset for t in values or []]
