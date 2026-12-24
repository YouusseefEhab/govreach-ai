"""Standalone CLI for one local Docker engine. It has no MarketPilot imports."""

import argparse
from contextlib import contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
from queue import Empty, Queue
import secrets
import shutil
from statistics import median, quantiles
import subprocess
import tempfile
from threading import Lock, Thread
from time import monotonic
from uuid import UUID, uuid4

if __package__:
    from .boundary import FAKE_LIMITS, GPU_LIMITS, SHM_LIMIT
    from .bundle import DIGEST, _json, _regular, verify_model
    from .protocol import Failure, METRICS, Op, ProtocolError, SECURITY, Request, receive, send
    from .runtime import GPU_MODES, MODEL_MODES, MODES, PROOF_MODES
else:
    from boundary import FAKE_LIMITS, GPU_LIMITS, SHM_LIMIT
    from bundle import DIGEST, _json, _regular, verify_model
    from protocol import Failure, METRICS, Op, ProtocolError, SECURITY, Request, receive, send
    from runtime import GPU_MODES, MODEL_MODES, MODES, PROOF_MODES


PREFIX = "marketpilot-stage3b-"
LABEL = "org.marketpilot.stage3b."
ENTRYPOINT = ["/usr/local/bin/python", "-IB", "/opt/marketpilot/runtime.py"]
OP_LIMITS = {Op.HELLO: 8, Op.PROBE: 8, Op.LOAD: 180, Op.INFER: 35, Op.PHOTO: 35, Op.STOP: 5}


class SandboxError(RuntimeError):
    pass


class UncertainStop(SandboxError):
    pass


class RuntimeCanceled(SandboxError):
    pass


class Rejected(SandboxError):
    def __init__(self, code):
        self.reason = Failure(code)
        super().__init__(self.reason.name)


def _scratch(bytes_limit):
    return f"rw,noexec,nosuid,nodev,size={bytes_limit},uid=65532,gid=65532,mode=0700"


def _flags(gpu):
    memory, pids, cpu, scratch = GPU_LIMITS if gpu else FAKE_LIMITS
    return ("--pull=never", "--platform=linux/amd64", "--interactive", "--network=none", "--read-only",
            "--user=65532:65532", "--cap-drop=ALL", "--security-opt=no-new-privileges=true",
            "--security-opt=seccomp=builtin", "--ipc=private", "--cgroupns=private", "--log-driver=none",
            "--no-healthcheck", "--ulimit=core=0:0", "--ulimit=nofile=256:256", "--ulimit=fsize=67108864:67108864",
            f"--memory={memory}", f"--memory-swap={memory}", f"--cpus={cpu}", f"--pids-limit={pids}",
            f"--tmpfs=/scratch:{_scratch(scratch)}", f"--shm-size={SHM_LIMIT}")


_STANDALONE = object()


def _device_selector(mode, device):
    if device is _STANDALONE:
        # The standalone diagnostics retain their legacy device index. The
        # application worker always supplies its selector and cannot fall back.
        return "0"
    if mode != "gpu" or not isinstance(device, UUID) or not device.int:
        raise SandboxError("Invalid GPU selector")
    return f"GPU-{device}"


def _spec_valid(spec, image, nonce, mode, model, apparmor, device=_STANDALONE):
    host, config = spec["HostConfig"], spec["Config"]
    gpu = mode in GPU_MODES
    memory, pids, cpu, scratch = GPU_LIMITS if gpu else FAKE_LIMITS
    binds = host.get("Mounts") or []
    actual = [mount for mount in (spec.get("Mounts") or []) if mount["Destination"] != "/scratch"]
    if model is None:
        if binds or actual:
            return False
    else:
        if (len(binds) != 1 or binds[0]["Source"] != str(model) or binds[0]["Target"] != "/model"
                or binds[0]["Type"] != "bind" or binds[0]["ReadOnly"] is not True
                or len(actual) != 1 or actual[0]["Type"] != "bind" or actual[0]["Destination"] != "/model"
                or actual[0]["RW"] is not False or actual[0]["Propagation"] != "rprivate"):
            return False
    devices = host.get("DeviceRequests") or []
    if gpu:
        if (len(devices) != 1 or devices[0]["DeviceIDs"] != [_device_selector(mode, device)]
                or devices[0]["Capabilities"] != [["gpu"]]
                or devices[0]["Count"] != 0 or devices[0]["Driver"] or devices[0]["Options"]
                or host.get("DeviceCgroupRules")):
            return False
    elif devices or (device is not None and device is not _STANDALONE):
        return False
    return (
        spec["Image"] == image and config["Image"] == image and config["Labels"].get(LABEL + "nonce") == nonce
        and config["Entrypoint"] == ENTRYPOINT and config["Cmd"] == [mode] and config["User"] == "65532:65532"
        and config["OpenStdin"] and not config["Tty"] and not config.get("ExposedPorts") and not config.get("Volumes")
        and host["NetworkMode"] == "none" and not set(spec["NetworkSettings"]["Networks"]) - {"none"}
        and host["ReadonlyRootfs"] and not host["Privileged"] and not host["CapAdd"] and not host["Devices"]
        and not host["Binds"] and not host["VolumesFrom"] and not host["PidMode"] and not host["PortBindings"]
        and not host.get("OomKillDisable") and not host["PublishAllPorts"]
        and host["IpcMode"] == "private" and host["CgroupnsMode"] == "private" and not host["AutoRemove"]
        and host["RestartPolicy"]["Name"] in {"", "no"} and host["LogConfig"]["Type"] == "none"
        and set(host["CapDrop"]) == {"ALL"}
        and set(host["SecurityOpt"]) == {"no-new-privileges=true", "seccomp=builtin"}
        and (not apparmor or spec["AppArmorProfile"] not in {"", "unconfined"})
        and host["Memory"] == memory and host["MemorySwap"] == memory and host["NanoCpus"] == cpu * 10**9
        and host["PidsLimit"] == pids and host["Tmpfs"] == {"/scratch": _scratch(scratch)} and host["ShmSize"] == SHM_LIMIT
        and {(item["Name"], item["Soft"], item["Hard"]) for item in host["Ulimits"]}
        >= {("core", 0, 0), ("nofile", 256, 256), ("fsize", 67108864, 67108864)}
    )


class Docker:
    def __init__(self, config):
        if os.name == "nt":
            executable = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Docker/Docker/resources/bin/docker.exe"
            host = "npipe:////./pipe/dockerDesktopLinuxEngine"
        else:
            executable, host = Path("/usr/bin/docker"), "unix:///var/run/docker.sock"
        self.command = [str(executable), "--host", host, "--config", str(config)]
        allowed = {"SYSTEMROOT", "WINDIR", "PATH", "LOCALAPPDATA", "TEMP", "TMP"}
        self.environment = {name: value for name, value in os.environ.items() if name.upper() in allowed}
        support = self._json("info", "--format", "{{json .}}")
        self.daemon_id = support["ID"]
        security = support["SecurityOptions"] or []
        self.apparmor = any("name=apparmor" in option for option in security)
        if (not self.daemon_id or support["OSType"] != "linux" or support["Architecture"] not in {"x86_64", "amd64"}
                or str(support["CgroupVersion"]) != "2" or not any("name=seccomp" in option for option in security)
                or not all(support[key] for key in ("MemoryLimit", "SwapLimit", "CpuCfsQuota", "PidsLimit"))):
            raise SandboxError("The local engine lacks required cgroup or security enforcement")

    def _run(self, *arguments):
        try:
            return subprocess.run([*self.command, *arguments], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL, env=self.environment, timeout=8, check=True).stdout
        except (OSError, subprocess.SubprocessError):
            raise SandboxError(f"Docker {arguments[0]} failed") from None

    def _json(self, *arguments):
        return json.loads(self._run(*arguments))

    def verify_image(self, image, profile, lock):
        if not image.startswith("sha256:") or not DIGEST.fullmatch(image[7:]):
            raise SandboxError("Supply the locally built immutable image ID")
        [spec] = self._json("image", "inspect", image)
        labels = spec["Config"]["Labels"] or {}
        if (spec["Id"] != image or spec["Os"] != "linux" or spec["Architecture"] != "amd64"
                or labels.get(LABEL + "profile") != profile
                or labels.get(LABEL + "boundary") != "stage3c-landlock"
                or (profile != "fake" and (not lock or not DIGEST.fullmatch(lock) or labels.get(LABEL + "lock") != lock))):
            raise SandboxError("The image does not match the reviewed runtime profile")

    def inspect(self, container):
        [spec] = self._json("container", "inspect", container)
        if spec["Id"] != container:
            raise SandboxError("Unexpected container identity")
        return spec

    def create(self, name, nonce, image, mode, model, device=_STANDALONE):
        gpu = mode in GPU_MODES
        arguments = [f"--gpus=device={_device_selector(mode, device)}"] if gpu else []
        if model:
            # Docker --mount uses CSV. Refuse ambiguous local paths before constructing the argument.
            if any(character in str(model) for character in ',"\r\n'):
                raise SandboxError("Model staging directory cannot be expressed as one bind mount")
            arguments.extend(("--mount", f"type=bind,source={model},destination=/model,readonly,bind-propagation=rprivate"))
        result = self._run("create", *_flags(gpu), "--name", name, "--label", f"{LABEL}nonce={nonce}",
                           *arguments, image, mode).decode("ascii").strip()
        if not DIGEST.fullmatch(result):
            raise SandboxError("Docker did not confirm the created container ID")
        return result

    def attach(self, container):
        return subprocess.Popen([*self.command, "start", "--attach", "--interactive", container],
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                env=self.environment, bufsize=0)

    def confirm_daemon(self):
        if self._run("info", "--format", "{{.ID}}").decode().strip() != self.daemon_id:
            raise SandboxError("Docker engine identity changed")

    def reap(self, container, nonce):
        try:
            self.confirm_daemon()
            spec = self.inspect(container)
            if spec["Config"]["Labels"].get(LABEL + "nonce") != nonce:
                raise SandboxError("Refusing to remove another run's container")
            if spec["State"]["Running"]:
                try:
                    self._run("kill", "--signal=KILL", container)
                except SandboxError:
                    pass  # It may have exited between inspect and kill. Verify below.
            state = self.inspect(container)["State"]
            if state["Running"] or state["Pid"] or state["Status"] not in {"created", "exited"}:
                raise SandboxError("The Linux PID namespace did not stop")
            # Non-force remove also refuses a concurrent start between inspect and remove.
            self._run("container", "rm", container)
            remaining = self._run("container", "ls", "--all", "--filter", f"id={container}", "--format", "{{.ID}}")
            self.confirm_daemon()
            if remaining.strip():
                raise SandboxError("Container removal could not be confirmed")
            return state["ExitCode"], bool(state["OOMKilled"])
        except (SandboxError, OSError, ValueError, KeyError) as error:
            raise UncertainStop("Docker could not confirm that this runtime stopped and was removed") from error


class Client:
    def __init__(self, process):
        self.process = process
        self.available = True
        self.lock = Lock()

    def exchange(self, operation, reply, data=b"", *, seconds=None, cancel=None, sent=None):
        timeout = OP_LIMITS[operation] if seconds is None else seconds
        if not 0 < timeout <= OP_LIMITS[operation] or not self.lock.acquire(blocking=False):
            raise SandboxError("Invalid deadline or overlapping operation")
        try:
            if not self.available:
                raise SandboxError("This runtime session is closed")
            return self._exchange(operation, reply, data, timeout, cancel, sent)
        except BaseException:
            self.available = False
            raise
        finally:
            self.lock.release()

    def _exchange(self, operation, reply, data, seconds, cancel, sent):
        result = Queue(maxsize=1)
        nonce = secrets.token_bytes(16)

        def communicate():
            try:
                send(self.process.stdin, operation, nonce, data)
                if sent is not None:
                    sent.set()
                result.put(receive(self.process.stdout, reply, Op.ERROR, nonce=nonce))
            except (OSError, ProtocolError) as error:
                result.put(error)

        if cancel and cancel.is_set():
            raise RuntimeCanceled("Runtime canceled")
        Thread(target=communicate, daemon=True).start()
        deadline = monotonic() + seconds
        while True:
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise TimeoutError(f"Runtime deadline expired in {operation.name}")
            if cancel and cancel.is_set():
                raise RuntimeCanceled("Runtime canceled")
            try:
                answer = result.get(timeout=min(remaining, 0.05))
                break
            except Empty:
                continue
        if cancel and cancel.is_set():
            raise RuntimeCanceled("Runtime canceled")
        if monotonic() >= deadline:
            raise TimeoutError(f"Runtime deadline expired in {operation.name}")
        if isinstance(answer, Exception):
            raise SandboxError(f"Missing or invalid runtime response in {operation.name}") from None
        actual, _, packet = answer
        if actual is Op.ERROR:
            self._confirm_terminal_reply(1)
            raise Rejected(packet[0])
        return packet

    def finish(self, *, seconds=None, cancel=None):
        self.exchange(Op.STOP, Op.STOP, seconds=seconds, cancel=cancel)
        self._confirm_terminal_reply(0)

    def _confirm_terminal_reply(self, expected_exit):
        self.process.stdin.close()
        try:
            if self.process.wait(timeout=5) != expected_exit or self.process.stdout.read(1):
                raise SandboxError("Runtime did not exit cleanly after its final frame")
        except subprocess.TimeoutExpired:
            raise SandboxError("Runtime did not stop after its terminal reply") from None


def _sync_directory(path):
    if os.name != "nt":
        descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)


def _gpu_hold_path():
    root = Path.home() / ".marketpilot-stage3b"
    if any(not _regular(path, directory=True) for path in (root, *root.parents)):
        raise SandboxError("GPU hold directory must be an ordinary local directory")
    return root / "gpu.hold"


def require_gpu_hold(nonce, daemon_id, name):
    marker = _gpu_hold_path()
    if json.loads(_json(marker, limit=1024)) != {"daemon": daemon_id, "name": name, "nonce": nonce}:
        raise SandboxError("GPU hold belongs to a different attempt")
    return marker


def release_gpu_hold(nonce, daemon_id, name):
    marker = require_gpu_hold(nonce, daemon_id, name)
    marker.unlink()
    _sync_directory(marker.parent)


@contextmanager
def gpu_hold(nonce, daemon_id, name, confirmed):
    (Path.home() / ".marketpilot-stage3b").mkdir(mode=0o700, exist_ok=True)
    marker = _gpu_hold_path()
    with marker.open("x", encoding="ascii") as stream:
        json.dump({"daemon": daemon_id, "name": name, "nonce": nonce}, stream)
        stream.flush()
        os.fsync(stream.fileno())
    _sync_directory(marker.parent)
    try:
        yield
    finally:
        if confirmed[0]:
            release_gpu_hold(nonce, daemon_id, name)


@contextmanager
def open_runtime(docker, image, mode, *, model=None, lock=None, stopped=None, confirmed=None):
    if mode not in MODES or (mode in MODEL_MODES) != (model is not None):
        raise SandboxError("Invalid fixed runtime profile")
    gpu = mode in GPU_MODES
    profile = "gpu-proof" if mode in PROOF_MODES else "gpu" if mode in {"gpu", "gpu-probe"} else "fake"
    docker.verify_image(image, profile, lock)
    nonce = uuid4().hex
    name = PREFIX + ("gpu" if gpu else f"fake-{nonce}")
    if confirmed is None:
        confirmed = [True]

    @contextmanager
    def run():
        container, process = None, None
        try:
            confirmed[0] = False
            start = monotonic()
            container = docker.create(name, nonce, image, mode, model)
            if not _spec_valid(docker.inspect(container), image, nonce, mode, model, docker.apparmor):
                raise SandboxError("Docker did not apply the required isolation settings")
            process = docker.attach(container)
            client = Client(process)
            client.exchange(Op.HELLO, Op.BOOTED)
            evidence = SECURITY.unpack(client.exchange(Op.PROBE, Op.PROVED))
            if evidence[0] < 2 or evidence[1] != int(docker.apparmor) or evidence[2] < 3:
                raise SandboxError("Docker and runtime security evidence disagree")
            cold = round((monotonic() - start) * 1000)
            load = () if mode in {"gpu-probe", "device-probe"} else METRICS.unpack(
                client.exchange(Op.LOAD, Op.READY, seconds=180 if gpu else 8))
            yield client, evidence, cold, load
            client.finish()
        finally:
            try:
                if process is not None:
                    if process.poll() is None:
                        process.kill()
                    process.wait(timeout=5)
                    process.stdin.close()
                    process.stdout.close()
            finally:
                if container is not None:
                    outcome = docker.reap(container, nonce)
                    confirmed[0] = True
                    if stopped is not None:
                        stopped.append(outcome)
                elif gpu and not confirmed[0]:
                    raise UncertainStop("GPU container creation could not be confirmed. The hold was retained.")

    if gpu:
        with gpu_hold(nonce, docker.daemon_id, name, confirmed), run() as session:
            yield session
    else:
        with run() as session:
            yield session


def benchmark(docker, image, mode, model=None, lock=None, confirmed=None):
    if mode == "gpu":
        with open_runtime(docker, image, "gpu-probe", lock=lock, confirmed=confirmed):
            pass
        verify_model(model)
    digests, metrics = [], []
    with open_runtime(docker, image, mode, model=model, lock=lock, confirmed=confirmed) as (client, evidence, cold, load):
        for seed in range(42, 62):
            packet = client.exchange(Op.INFER, Op.IMAGE, Request(seed % 2, (seed // 2) % 2, seed).pack())
            metrics.append(METRICS.unpack_from(packet))
            digests.append(sha256(packet[METRICS.size:]).hexdigest())
    times = [stat[0] for stat in metrics]
    return {"frames": len(digests), "seccomp_filters": evidence[0], "apparmor_enforced": bool(evidence[1]),
            "landlock_abi": evidence[2],
            "cold_ms": cold, "model_load_ms": load[0], "p50_ms": median(times),
            "p95_ms": round(quantiles(times, n=20, method="inclusive")[18]),
            "peak_allocated_vram": max(sample[1] for sample in [load, *metrics]),
            "peak_reserved_vram": max(sample[2] for sample in [load, *metrics]),
            "peak_sampled_device_used": max(sample[3] for sample in [load, *metrics]),
            "output_digest": sha256("".join(digests).encode("ascii")).hexdigest()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("fake", "device-probe", "gpu"))
    parser.add_argument("image", help="local immutable image ID")
    parser.add_argument("--model", type=Path, help="reviewed, ordinary offline model directory")
    parser.add_argument("--approved-lock-sha256")
    parser.add_argument("--gpu-proof", action="store_true", help="explicit standalone synthetic-only consent")
    args = parser.parse_args()
    if args.mode == "gpu" and not (args.gpu_proof and args.model and args.approved_lock_sha256):
        parser.error("GPU proof requires explicit opt-in, the approved wheel lock digest and the offline model directory")
    if args.mode != "gpu" and (args.model or args.approved_lock_sha256 or args.gpu_proof):
        parser.error("Only the inference benchmark takes model or dependency options")
    try:
        with tempfile.TemporaryDirectory(prefix=PREFIX + "docker-") as config:
            docker = Docker(config)
            if args.mode == "gpu":
                source = args.model.absolute()
                verify_model(source)
                # Never expose the source or a cache to the daemon. Only verified staged files are mounted.
                parent = Path(tempfile.gettempdir()).resolve(strict=True)
                stage = Path(tempfile.mkdtemp(prefix=PREFIX + "model-", dir=parent))
                confirmed = [True]
                try:
                    copy = stage / "bundle"
                    shutil.copytree(source, copy, symlinks=True)
                    report = benchmark(docker, args.image, args.mode, copy, args.approved_lock_sha256, confirmed)
                finally:
                    if confirmed[0]:
                        if stage.parent != parent or stage.resolve(strict=True) != stage or not _regular(stage, directory=True):
                            raise SandboxError("Cannot verify the disposable model staging path")
                        shutil.rmtree(stage)
            elif args.mode == "device-probe":
                with open_runtime(docker, args.image, "device-probe") as (_, evidence, cold, _):
                    report = {"seccomp_filters": evidence[0], "apparmor_enforced": bool(evidence[1]),
                              "landlock_abi": evidence[2], "cold_ms": cold}
            else:
                report = benchmark(docker, args.image, args.mode)
            print(json.dumps(report, sort_keys=True))
    except (OSError, ValueError, RuntimeError, KeyError, subprocess.SubprocessError) as error:
        # Exceptions from models, Docker or paths are private. Emit only fixed error metadata.
        print(json.dumps({"status": "blocked", "error": type(error).__name__,
                          "reason": error.reason.name if isinstance(error, Rejected) else None}))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
