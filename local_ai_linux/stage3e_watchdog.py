"""Windows process-tree deadline for the Stage 3E test runner and Docker CLIs."""

from contextlib import contextmanager
import ctypes as ct
from ctypes import wintypes as win
import os
from pathlib import Path
import subprocess
import sys
from time import monotonic


class BasicLimits(ct.Structure):
    _fields_ = [("process_time", ct.c_int64), ("job_time", ct.c_int64), ("flags", win.DWORD),
                ("min_working_set", ct.c_size_t), ("max_working_set", ct.c_size_t), ("processes", win.DWORD),
                ("affinity", ct.c_size_t), ("priority", win.DWORD), ("scheduling", win.DWORD)]


class ExtendedLimits(ct.Structure):
    _fields_ = [("basic", BasicLimits), ("io_counters", ct.c_uint64 * 6), ("memory_limits", ct.c_size_t * 4)]


@contextmanager
def _kill_on_close_job():
    if os.name != "nt":
        raise ValueError("Stage 3E requires a Windows Job Object")
    kernel = ct.WinDLL("kernel32", use_last_error=True)
    kernel.CreateJobObjectW.argtypes = (ct.c_void_p, win.LPCWSTR)
    kernel.CreateJobObjectW.restype = win.HANDLE
    kernel.SetInformationJobObject.argtypes = (win.HANDLE, ct.c_int, ct.c_void_p, win.DWORD)
    kernel.SetInformationJobObject.restype = win.BOOL
    kernel.OpenProcess.argtypes = (win.DWORD, win.BOOL, win.DWORD)
    kernel.OpenProcess.restype = win.HANDLE
    kernel.AssignProcessToJobObject.argtypes = (win.HANDLE, win.HANDLE)
    kernel.AssignProcessToJobObject.restype = win.BOOL
    kernel.CloseHandle.argtypes = (win.HANDLE,)
    kernel.CloseHandle.restype = win.BOOL
    handle = kernel.CreateJobObjectW(None, None)  # Unnamed and non-inheritable.
    if not handle:
        raise ct.WinError(ct.get_last_error())
    try:
        limits = ExtendedLimits()
        limits.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE, with no breakaway.
        if not kernel.SetInformationJobObject(handle, 9, ct.byref(limits), ct.sizeof(limits)):
            raise ct.WinError(ct.get_last_error())

        def assign(pid):
            process = kernel.OpenProcess(0x0101, False, pid)  # PROCESS_SET_QUOTA | PROCESS_TERMINATE.
            if not process:
                raise ct.WinError(ct.get_last_error())
            try:
                if not kernel.AssignProcessToJobObject(handle, process):
                    raise ct.WinError(ct.get_last_error())
            finally:
                kernel.CloseHandle(process)

        yield assign
    finally:
        kernel.CloseHandle(handle)


_BOOTSTRAP = """import sys
if sys.stdin.buffer.read(1) != b'1':
    raise SystemExit(125)
import os, runpy, site
site.main()
directory = os.getcwd()
sys.path[:0] = [directory, os.path.dirname(directory)]
sys.argv = sys.argv[1:]
runpy.run_module(sys.argv[0], run_name='__main__', alter_sys=True)
"""


def _interpreter(environment):
    if os.name != "nt" or sys.prefix == sys.base_prefix:
        return sys.executable, environment
    # The Windows venv redirector would become the interpreter's parent.
    # Reproduce its venv selection without inserting a process into the chain.
    base = Path(sys._base_executable)
    if (not base.is_absolute() or base != Path(sys.base_prefix) / "python.exe"
            or Path(sys.executable) != Path(sys.prefix) / "Scripts" / "python.exe"
            or any(key.upper() == "__PYVENV_LAUNCHER__" for key in environment)):
        raise ValueError("Unexpected Windows watchdog interpreter configuration")
    return str(base), {**environment, "__PYVENV_LAUNCHER__": sys.executable}


def run_bounded(module, arguments, *, cwd, environment, deadline):
    executable, environment = _interpreter(environment)
    child = None
    try:
        with _kill_on_close_job() as assign:
            child = subprocess.Popen([executable, "-I", "-S", "-B", "-c", _BOOTSTRAP, module, *arguments],
                                     cwd=cwd, env=environment, stdin=subprocess.PIPE, close_fds=True)
            try:
                assign(child.pid)
                if monotonic() >= deadline:
                    raise subprocess.TimeoutExpired(module, 0)
                child.stdin.write(b"1")
            finally:
                # EOF leaves the child inert if Job Object assignment fails.
                child.stdin.close()
            return child.wait(timeout=max(0, deadline - monotonic()))
    except (subprocess.TimeoutExpired, KeyboardInterrupt):
        print("Stage 3E watchdog reached its limit. Preserve all holds and reconcile any container by exact identity.",
              file=sys.stderr)
        return 124
    finally:
        if child is not None and child.poll() is None:
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                print("Stage 3E child exit could not be confirmed.", file=sys.stderr)
