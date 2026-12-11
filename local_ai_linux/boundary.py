"""Verify the effective Linux sandbox before importing any inference dependency."""

import ctypes as ct
import errno
import os
from pathlib import Path
import platform
import re
import socket
import stat


FAKE_LIMITS = (256 * 1024**2, 64, 1, 8 * 1024**2)
GPU_LIMITS = (10 * 1024**3, 128, 2, 64 * 1024**2)
SHM_LIMIT = 16 * 1024**2
SYSTEM_MOUNTS = frozenset({
    "/", "/proc", "/dev", "/dev/pts", "/sys", "/sys/fs/cgroup", "/dev/mqueue", "/dev/shm", "/scratch",
    "/etc/resolv.conf", "/etc/hostname", "/etc/hosts", "/proc/bus", "/proc/fs", "/proc/irq", "/proc/sys",
    "/proc/sysrq-trigger", "/proc/acpi", "/proc/interrupts", "/proc/kcore", "/proc/keys", "/proc/latency_stats",
    "/proc/scsi", "/proc/timer_list", "/sys/firmware",
})
DRIVER_FILES = frozenset({
    "libcuda.so.1", "libcuda.so.1.1", "libcuda_loader.so", "libcudadebugger.so.1", "libdxcore.so",
    "libnvidia-gpucomp.so", "libnvidia-ml.so.1", "libnvidia-ml_loader.so", "libnvidia-ptxjitcompiler.so.1",
    "libnvdxgdmal.so.1", "nvcubins.bin", "nvidia-smi",
})

LANDLOCK_CANARY = "/opt/stage3c-canary"
LANDLOCK_READ = (1 << 2) | (1 << 3)  # READ_FILE, READ_DIR
LANDLOCK_WRITE = (1 << 1) | (1 << 14)  # WRITE_FILE, TRUNCATE
LANDLOCK_SCRATCH = LANDLOCK_READ | LANDLOCK_WRITE | sum(1 << bit for bit in (4, 5, 7, 8, 13))


def _status():
    return dict(line.split(":", 1) for line in Path("/proc/self/status").read_text().splitlines())


def _verify_limits(gpu):
    memory, pids, cpu, scratch = GPU_LIMITS if gpu else FAKE_LIMITS
    root = Path("/sys/fs/cgroup")
    for name, expected in (("memory.max", str(memory)), ("memory.swap.max", "0"),
                           ("pids.max", str(pids)), ("cpu.max", f"{cpu * 100000} 100000")):
        if (root / name).read_text().strip() != expected:
            raise RuntimeError("The expected cgroup limit is not effective")
    filesystem = os.statvfs("/scratch")
    if filesystem.f_blocks * filesystem.f_frsize != scratch:
        raise RuntimeError("Scratch limit is not effective")
    shared = os.statvfs("/dev/shm")
    if shared.f_blocks * shared.f_frsize != SHM_LIMIT:
        raise RuntimeError("Shared memory limit is not effective")


class _Instruction(ct.Structure):
    _fields_ = [("code", ct.c_ushort), ("jt", ct.c_ubyte), ("jf", ct.c_ubyte), ("k", ct.c_uint32)]


class _Program(ct.Structure):
    _fields_ = [("length", ct.c_ushort), ("instructions", ct.POINTER(_Instruction))]


def _deny_nonlocal_socket_families():
    # Stack a restrictive filter on top of Docker's builtin profile. The syscall
    # numbers and seccomp_data argument layout below are for native Linux x86_64.
    if platform.machine() != "x86_64" or ct.sizeof(ct.c_void_p) != 8:
        raise RuntimeError("Only native Linux amd64 is supported")
    allow, deny = 0x7FFF0000, 0x00050000 | errno.EPERM
    instructions = (_Instruction * 10)(
        (0x20, 0, 0, 4),            # Load seccomp_data.arch.
        (0x15, 0, 7, 0xC000003E),   # Require AUDIT_ARCH_X86_64.
        (0x20, 0, 0, 0),            # Load seccomp_data.nr.
        (0x45, 5, 0, 0x40000000),   # Reject the x32 syscall ABI.
        (0x15, 1, 0, 41),           # socket
        (0x15, 0, 2, 53),           # socketpair, or go straight to ALLOW.
        (0x20, 0, 0, 16),           # Load low 32 bits of the first argument.
        (0x15, 0, 1, socket.AF_UNIX),
        (0x06, 0, 0, allow),
        (0x06, 0, 0, deny),
    )
    program = _Program(len(instructions), instructions)
    libc = ct.CDLL(None, use_errno=True)
    libc.prctl.argtypes = [ct.c_int, ct.c_ulong, ct.c_void_p, ct.c_ulong, ct.c_ulong]
    # Python starts as PID 1 with one thread. Future processes and threads inherit
    # the filter and no-new-privileges. Docker's base profile is checked first.
    if len(list(Path("/proc/self/task").iterdir())) != 1 or libc.prctl(22, 2, ct.byref(program), 0, 0):
        raise RuntimeError("The socket policy could not be installed")


def _expect_denied(action, *acceptable):
    try:
        action()
    except OSError as error:
        if error.errno in acceptable:
            return
        raise
    raise RuntimeError("A forbidden operation unexpectedly succeeded")


def _read(path):
    with open(path, "rb") as stream:
        stream.read(1)


def _write(path):
    with open(path, "xb") as stream:
        stream.write(b"synthetic")


def _verify_mounts(mounts, *, gpu, model):
    allowed = SYSTEM_MOUNTS | ({"/model"} if model else set())
    if gpu and not any(stat.S_ISCHR(path.stat().st_mode) for path in (Path("/dev/dxg"), Path("/dev/nvidia0")) if path.exists()):
        raise RuntimeError("The expected NVIDIA compute device is absent")
    for target in mounts.keys() - allowed:
        path = Path(target)
        is_driver_file = path.name in DRIVER_FILES and (
            path.parent == Path("/usr/lib/x86_64-linux-gnu")
            or re.fullmatch(r"/usr/lib/wsl/drivers/[a-z0-9_.-]+_amd64_[0-9a-f]+", str(path.parent))
            or target == "/usr/bin/nvidia-smi"
        )
        is_device = re.fullmatch(r"/dev/(dxg|nvidia0|nvidiactl|nvidia-uvm|nvidia-uvm-tools)", target)
        if not gpu or not (is_driver_file or is_device) or "ro" not in mounts[target]:
            raise RuntimeError("The runtime has an unexpected effective mount")


class _PathRule(ct.Structure):
    _pack_ = 1
    _fields_ = [("access", ct.c_uint64), ("parent", ct.c_int32)]


def _confine_filesystem(*, gpu, model):
    # Linux x86_64 native syscall numbers. The seccomp gate verifies the ABI first.
    call = ct.CDLL(None, use_errno=True).syscall
    call.restype = ct.c_long
    abi = call(444, None, 0, 1)  # LANDLOCK_CREATE_RULESET_VERSION
    if not 3 <= abi <= 255:
        raise RuntimeError("Landlock ABI 3 or later is required")
    rights = ct.c_uint64((1 << 15) - 1)  # Includes REFER and TRUNCATE. No EXECUTE rule is granted.
    ruleset = call(444, ct.byref(rights), ct.sizeof(rights), 0)
    if ruleset < 0:
        raise OSError(ct.get_errno(), "Could not create a Landlock ruleset")
    readable = ["/usr", "/etc", "/proc", "/sys", "/opt/marketpilot"]
    if gpu and Path("/opt/dependencies").is_dir():
        readable.append("/opt/dependencies")
    if model:
        readable.append("/model")
    rules = [(path, LANDLOCK_READ) for path in readable]
    rules.extend((path, LANDLOCK_SCRATCH) for path in ("/scratch", "/dev/shm"))
    rules.append(("/dev", 1 << 3))  # List container devices without opening arbitrary device nodes.
    rules.extend((path, 1 << 2) for path in ("/dev/random", "/dev/urandom", "/dev/zero"))
    rules.append(("/dev/null", (1 << 2) | (1 << 1)))
    if gpu:
        # The WSL NVIDIA driver names newly created threads through task/<tid>/comm.
        # Resolve /proc/self to our own PID when installing the rule. Future threads
        # inherit this subtree, while the rest of /proc remains read-only to us.
        rules.append(("/proc/self/task", LANDLOCK_WRITE))
        for node in ("dxg", "nvidia0", "nvidiactl", "nvidia-uvm", "nvidia-uvm-tools"):
            path = Path("/dev") / node
            if path.exists() and stat.S_ISCHR(path.stat().st_mode):
                rules.append((path, (1 << 2) | (1 << 1)))
    try:
        for path, rights in rules:
            handle = os.open(path, os.O_PATH | os.O_CLOEXEC)
            try:
                rule = _PathRule(rights, handle)
                if call(445, ruleset, 1, ct.byref(rule), 0):
                    raise OSError(ct.get_errno(), "Could not install a Landlock path rule")
            finally:
                os.close(handle)
        if call(446, ruleset, 0):
            raise OSError(ct.get_errno(), "Could not enforce the Landlock ruleset")
    finally:
        os.close(ruleset)
    return abi


def _open_for_write(path):
    os.close(os.open(path, os.O_WRONLY | os.O_CLOEXEC))


def prove_boundary(*, gpu, model):
    fields = _status()
    if (os.getpid() != 1 or os.getuid() != 65532 or os.geteuid() != 65532 or os.getgid() != 65532
            or fields["NoNewPrivs"].strip() != "1" or fields["Seccomp"].strip() != "2"
            or any(int(fields[key], 16) for key in ("CapInh", "CapPrm", "CapEff", "CapBnd", "CapAmb"))
            or any(not stat.S_ISFIFO(os.fstat(fd).st_mode) for fd in (0, 1, 2))):
        raise RuntimeError("The expected process restrictions are absent")
    if any(os.environ.get(key) for key in ("DATABASE_URL", "GEMINI_API_KEY", "OPENAI_API_KEY", "HF_TOKEN",
                                          "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY")):
        raise RuntimeError("The container inherited an unexpected environment")
    _verify_limits(gpu)
    mounts = {parts[4]: set(parts[5].split(",")) for line in Path("/proc/self/mountinfo").read_text().splitlines()
              if (parts := line.split())}
    _verify_mounts(mounts, gpu=gpu, model=model)
    if "ro" not in mounts.get("/", ()) or not {"rw", "noexec", "nosuid", "nodev"} <= mounts.get("/scratch", set()):
        raise RuntimeError("A runtime mount is not hardened")
    network = Path("/proc/net/dev").read_text().splitlines()[2:]
    if {line.partition(":")[0].strip() for line in network} != {"lo"}:
        raise RuntimeError("The container has an unexpected network interface")
    if model:
        if "ro" not in mounts.get("/model", ()):
            raise RuntimeError("The model bind is not read-only")
        _read("/model/model_index.json")
    elif "/model" in mounts or any(Path("/model").iterdir()):
        raise RuntimeError("The fake runtime was given a model")
    for path in ("/var/run/docker.sock", "/run/desktop/mnt/host/c", "/mnt/c", "/host", "/root/.ssh",
                 "/workspace/.env", "/var/lib/postgresql/data", "/private-media"):
        _expect_denied(lambda: os.stat(path), errno.ENOENT, errno.EACCES)
    _expect_denied(lambda: _write("/opt/marketpilot/synthetic-write-probe"), errno.EROFS, errno.EACCES)
    scratch = Path("/scratch/probe")
    _write(scratch)
    _read(scratch)
    scratch.unlink()
    before = int(fields["Seccomp_filters"])
    _deny_nonlocal_socket_families()
    after = int(_status()["Seccomp_filters"])
    if after != before + 1:
        raise RuntimeError("The additional seccomp filter is not active")
    for family in (socket.AF_INET, socket.AF_INET6, socket.AF_PACKET, socket.AF_VSOCK):
        _expect_denied(lambda: socket.socket(family, socket.SOCK_STREAM).close(), errno.EPERM)
    try:
        profile = Path("/proc/self/attr/apparmor/current").read_text().strip("\0\n")
    except OSError as error:
        if error.errno not in (errno.ENOENT, errno.EINVAL):
            raise
        profile = ""
    if profile and profile != "unconfined" and not profile.endswith(" (enforce)"):
        raise RuntimeError("AppArmor is configured without enforcement")
    _read(LANDLOCK_CANARY)
    abi = _confine_filesystem(gpu=gpu, model=model)
    _expect_denied(lambda: _read(LANDLOCK_CANARY), errno.EACCES)
    for path in ("/proc/self/comm", "/proc/1/oom_score_adj"):
        _expect_denied(lambda: _open_for_write(path), errno.EACCES)
    own_thread = f"/proc/self/task/{os.getpid()}/comm"
    if gpu:
        _open_for_write(own_thread)
    else:
        _expect_denied(lambda: _open_for_write(own_thread), errno.EACCES)
    _read("/opt/marketpilot/runtime.py")
    _write(scratch)
    scratch.unlink()
    return after, int(profile.endswith(" (enforce)")), abi
