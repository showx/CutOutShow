"""FIFO admission for memory-intensive requests to the local preview server."""

import os
import subprocess
import sys
import threading
import time
from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass


DEFAULT_MAX_WAITING = 8
DEFAULT_WAIT_TIMEOUT = 300
DEFAULT_MIN_FREE_MB = 512
_MIB = 1024 ** 2


def available_memory_mb():
    """Available physical memory in MiB, including reclaimable pages where known."""
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        class MemoryStatus(ctypes.Structure):
            _fields_ = [("length", wintypes.DWORD), ("load", wintypes.DWORD),
                        ("total_phys", ctypes.c_uint64), ("avail_phys", ctypes.c_uint64),
                        ("total_pagefile", ctypes.c_uint64), ("avail_pagefile", ctypes.c_uint64),
                        ("total_virtual", ctypes.c_uint64), ("avail_virtual", ctypes.c_uint64),
                        ("avail_extended", ctypes.c_uint64)]

        status = MemoryStatus()
        status.length = ctypes.sizeof(status)
        if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            raise ctypes.WinError()
        return status.avail_phys // _MIB
    if sys.platform.startswith("linux"):
        from linux_cgroups import memory_headroom_bytes

        with open("/proc/meminfo", encoding="ascii") as info:
            for line in info:
                if line.startswith("MemAvailable:"):
                    return memory_headroom_bytes(int(line.split()[1]) * 1024) // _MIB
    if sys.platform == "darwin":
        import re

        output = subprocess.check_output(["/usr/bin/vm_stat"], text=True, timeout=2)
        page_size = re.search(r"page size of (\d+) bytes", output)
        pages = re.findall(r"^Pages (?:free|inactive):\s+(\d+)", output, re.MULTILINE)
        if page_size and len(pages) == 2:
            return sum(map(int, pages)) * int(page_size[1]) // _MIB
        raise ValueError("vm_stat")
    free_pages = os.sysconf("SC_AVPHYS_PAGES")
    page_size = os.sysconf("SC_PAGE_SIZE")
    if free_pages < 0 or page_size <= 0:
        raise OSError("sysconf")
    available = free_pages * page_size
    if sys.platform.startswith("linux"):
        available = memory_headroom_bytes(available)
    return available // _MIB


class QueueRejected(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


@dataclass(eq=False)
class _Ticket:
    token: str | None


class JobQueue:
    """Run one job on its request thread. Waiters hold tickets, never image bodies."""

    def __init__(self, max_waiting=DEFAULT_MAX_WAITING, wait_timeout=DEFAULT_WAIT_TIMEOUT,
                 min_free_mb=DEFAULT_MIN_FREE_MB):
        if type(max_waiting) is not int or max_waiting < 0:
            raise ValueError("队列等待数量必须是非负整数")
        if type(wait_timeout) not in (int, float) or not 0 < wait_timeout <= threading.TIMEOUT_MAX:
            raise ValueError("排队超时必须是有效的正秒数")
        if type(min_free_mb) is not int or min_free_mb < 0:
            raise ValueError("可用内存门槛必须是非负整数")
        self.max_waiting = max_waiting
        self.wait_timeout = wait_timeout
        self.min_free_mb = min_free_mb
        self._condition = threading.Condition()
        self._waiting = deque()
        self._active = None

    def position(self, token):
        """One-based waiting position, excluding the active job."""
        with self._condition:
            if token is not None:
                for index, ticket in enumerate(self._waiting, 1):
                    if ticket.token == token:
                        return index
            return None

    def snapshot(self):
        with self._condition:
            return {"active": int(self._active is not None), "waiting": len(self._waiting),
                    "max_waiting": self.max_waiting, "wait_timeout": self.wait_timeout,
                    "min_free_mb": self.min_free_mb}

    def _memory_ready(self):
        if not self.min_free_mb:
            return True
        try:
            return available_memory_mb() >= self.min_free_mb
        except (OSError, ValueError, subprocess.SubprocessError, AttributeError) as exc:
            raise QueueRejected(503, "无法读取系统可用内存，请检查系统或将 --min-free-mb 设为 0") from exc

    def _acquire(self, ticket):
        with self._condition:
            if ticket.token is not None:
                if (self._active and self._active.token == ticket.token) or self.position(ticket.token):
                    raise QueueRejected(409, "任务编号已在队列中或正在处理")
            if (self._active or self._waiting) and len(self._waiting) >= self.max_waiting:
                raise QueueRejected(429, "处理队列已满，请稍后重试")

            deadline = time.monotonic() + self.wait_timeout
            self._waiting.append(ticket)
            memory_blocked = False
            try:
                while True:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        if memory_blocked:
                            raise QueueRejected(503, f"系统可用内存低于 {self.min_free_mb} MiB，排队超时，请释放内存后重试")
                        raise QueueRejected(503, "排队超时，请稍后重试")
                    if self._waiting[0] is ticket and self._active is None:
                        if self._memory_ready():
                            self._active = ticket
                            return
                        memory_blocked = True
                        if not self.max_waiting:
                            raise QueueRejected(503, f"系统可用内存低于 {self.min_free_mb} MiB，请释放内存后重试")
                        remaining = min(remaining, 1.0)
                    self._condition.wait(remaining)
            finally:
                self._waiting.remove(ticket)
                if self._active is None:
                    self._condition.notify_all()

    @contextmanager
    def slot(self, token=None):
        self._acquire(_Ticket(token))
        try:
            yield
        finally:
            with self._condition:
                self._active = None
                self._condition.notify_all()
