"""CPU settings shared by the preview process and its inference engines."""

import os
import sys

from linux_cgroups import cgroup_directories


def _quota_threads(version, directory):
    try:
        if version == 2:
            quota, period = (directory / "cpu.max").read_text(encoding="ascii").split()
            if quota == "max":
                return None
        else:
            quota = (directory / "cpu.cfs_quota_us").read_text(encoding="ascii")
            period = (directory / "cpu.cfs_period_us").read_text(encoding="ascii")
        quota, period = int(quota), int(period)
    except (OSError, ValueError):
        return None
    if quota > 0 and period > 0:
        return max(1, quota // period)
    return None


def _available_cpus():
    count = getattr(os, "process_cpu_count", os.cpu_count)() or 1
    if sys.platform == "linux":
        try:
            count = min(count, len(os.sched_getaffinity(0)))
        except (AttributeError, OSError):
            pass
        try:
            directories = cgroup_directories("cpu")
        except OSError:
            directories = ()
        for version, directory in directories:
            limit = _quota_threads(version, directory)
            if limit is not None:
                count = min(count, limit)
    return max(1, count)


def default_cpu_threads():
    return min(4, _available_cpus())


cpu_threads = default_cpu_threads()


def configure_cpu_threads(count):
    """Apply once at startup, before importing NumPy or starting workers."""
    if type(count) is not int or count < 1:
        raise ValueError("CPU 线程数必须为正整数")
    global cpu_threads
    cpu_threads = min(count, _available_cpus())
    for name in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "VECLIB_MAXIMUM_THREADS"):
        os.environ[name] = str(cpu_threads)
    return cpu_threads


def session_options():
    import onnxruntime as ort

    options = ort.SessionOptions()
    options.intra_op_num_threads = cpu_threads
    options.inter_op_num_threads = 1
    # Cached sessions should release their CPUs between inference calls.
    options.add_session_config_entry("session.intra_op.allow_spinning", "0")
    options.add_session_config_entry("session.inter_op.allow_spinning", "0")
    return options
