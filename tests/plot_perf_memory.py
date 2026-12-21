"""Current and peak process RSS in bytes without third-party dependencies."""
from __future__ import annotations

import ctypes
import os
from pathlib import Path
import sys


def _mac_rss() -> int:
    # mach/task_info.h: MACH_TASK_BASIC_INFO, always the 64-bit layout.
    class Info(ctypes.Structure):
        _fields_ = [("virtual_size", ctypes.c_uint64), ("resident_size", ctypes.c_uint64),
                    ("resident_size_max", ctypes.c_uint64), ("user_time", ctypes.c_int32 * 2),
                    ("system_time", ctypes.c_int32 * 2), ("policy", ctypes.c_int32),
                    ("suspend_count", ctypes.c_int32)]

    lib = ctypes.CDLL(None)
    task = ctypes.c_uint32.in_dll(lib, "mach_task_self_")
    info = Info()
    count = ctypes.c_uint32(ctypes.sizeof(info) // ctypes.sizeof(ctypes.c_uint32))
    task_info = lib.task_info
    task_info.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.POINTER(ctypes.c_int32),
                          ctypes.POINTER(ctypes.c_uint32)]
    task_info.restype = ctypes.c_int
    result = task_info(task, 20, ctypes.cast(ctypes.byref(info), ctypes.POINTER(ctypes.c_int32)),
                       ctypes.byref(count))
    if result != 0:
        raise OSError(f"mach_task_basic_info failed: {result}")
    return int(info.resident_size)


def _windows_rss() -> tuple[int, int]:
    from ctypes import wintypes

    class Counters(ctypes.Structure):
        _fields_ = [("cb", wintypes.DWORD), ("page_faults", wintypes.DWORD),
                    *[(name, ctypes.c_size_t) for name in (
                        "peak_working_set", "working_set", "peak_paged_pool", "paged_pool",
                        "peak_nonpaged_pool", "nonpaged_pool", "pagefile", "peak_pagefile")]]

    kernel = ctypes.windll.kernel32
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    query = ctypes.windll.psapi.GetProcessMemoryInfo
    query.argtypes = [wintypes.HANDLE, ctypes.POINTER(Counters), wintypes.DWORD]
    query.restype = wintypes.BOOL
    counters = Counters()
    counters.cb = ctypes.sizeof(counters)
    if not query(kernel.GetCurrentProcess(), ctypes.byref(counters), counters.cb):
        raise ctypes.WinError()
    return int(counters.working_set), int(counters.peak_working_set)


def current_rss() -> int:
    if sys.platform == "darwin":
        return _mac_rss()
    if sys.platform == "win32":
        return _windows_rss()[0]
    # Linux procfs reports process resident pages.
    return int(Path("/proc/self/statm").read_text().split()[1]) * os.sysconf("SC_PAGE_SIZE")


def rss_peak() -> int:
    if sys.platform == "win32":
        return _windows_rss()[1]
    import resource
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * (1 if sys.platform == "darwin" else 1024)
