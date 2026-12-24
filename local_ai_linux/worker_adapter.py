"""Host-only bridge between the creative worker and MPIB."""

from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from subprocess import SubprocessError
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic
from uuid import UUID

from app.creative_background import BackgroundFrame, VisualPalette, VisualSubject
from app.creative_container_profile import ContainerProfile
from app.product_photos import FIRST_PHOTO, PhotoRequest
from app.creative_local_image import LocalImageCanceled, LocalImageFailed, LocalImageUncertain

from .protocol import METRICS, Op, PHOTO, Request, SECURITY
from .supervisor import LABEL, OP_LIMITS, Client, Docker, RuntimeCanceled, SandboxError, _spec_valid


@dataclass(frozen=True, slots=True)
class WorkerContainerAdapter:
    profile: ContainerProfile
    business_id: UUID

    def _name(self, nonce):
        return f"marketpilot-stage3d-fake-{nonce.hex}"

    @contextmanager
    def _execution(self, docker, nonce):
        if self.profile.mode != "fake":
            raise LocalImageUncertain
        yield None, [True], None

    def _observe(self, event, values):
        pass

    def _before_load(self, evidence, device):
        if self.profile.mode != "fake" or device is not None:
            raise SandboxError("GPU load requires an authenticated preflight")

    @contextmanager
    def _docker(self):
        # No access to the host Docker client config, contexts or credentials.
        with TemporaryDirectory(prefix="marketpilot-stage3d-") as directory:
            yield Docker(Path(directory))

    def _reap(self, docker, engine, container, nonce):
        if docker.daemon_id != engine:
            raise LocalImageUncertain
        docker.confirm_daemon()
        self._inspect(docker, container, nonce)
        return docker.reap(container, nonce.hex)

    def _inspect(self, docker, container, nonce):
        spec = docker.inspect(container)
        if (spec["Name"] != "/" + self._name(nonce) or spec["Image"] != self.profile.image
                or (spec["Config"]["Labels"] or {}).get(LABEL + "nonce") != nonce.hex):
            raise LocalImageUncertain
        return spec

    def reap(self, engine, container, nonce):
        try:
            with self._docker() as docker:
                return self._reap(docker, engine, container, nonce)
        except (SandboxError, OSError, ValueError, KeyError, TypeError) as error:
            raise LocalImageUncertain from error

    def generate(self, request, nonce, deadline, active, launching, cleanup):
        deadline = min(deadline, getattr(self, "host_deadline", deadline))
        sent = Event()
        observe = self._observe

        class Cancellation:
            def is_set(self):
                if sent.is_set():
                    sent.clear()
                    observe("infer_dispatched", ())
                    return not active(force=True)
                return not active()

        cancel = Cancellation()

        def remaining(operation):
            limit = 8 if operation is Op.LOAD and self.profile.mode == "fake" else OP_LIMITS[operation]
            seconds = min(limit, deadline - monotonic())
            if seconds <= 0:
                raise TimeoutError
            return seconds

        def receive(operation, reply, payload=b""):
            return client.exchange(operation, reply, payload, seconds=remaining(operation), cancel=cancel,
                                   sent=sent if operation in (Op.INFER, Op.PHOTO) else None)

        container = process = None
        try:
            with self._docker() as docker, self._execution(docker, nonce) as (model, confirmed, device):
                try:
                    mode = self.profile.mode
                    docker.verify_image(self.profile.image, mode, self.profile.wheel_lock_sha256)
                    docker.confirm_daemon()
                    if cancel.is_set():
                        raise LocalImageCanceled
                    launching("creating", daemon_id=docker.daemon_id)
                    confirmed[0] = False
                    container = docker.create(self._name(nonce), nonce.hex, self.profile.image, mode, model, device)
                    launching("created", container_id=container)
                    spec = self._inspect(docker, container, nonce)
                    if not _spec_valid(spec, self.profile.image, nonce.hex, mode, model, docker.apparmor, device):
                        raise SandboxError("Container configuration failed validation")
                    docker.confirm_daemon()
                    launching("running")
                    process = docker.attach(container)
                    client = Client(process)
                    receive(Op.HELLO, Op.BOOTED)
                    seccomp, apparmor, landlock = SECURITY.unpack(receive(Op.PROBE, Op.PROVED))
                    if seccomp < 2 or apparmor != int(docker.apparmor) or landlock < 3:
                        raise SandboxError("Container did not prove its isolation")
                    evidence = (seccomp, apparmor, landlock)
                    self._before_load(evidence, device)
                    if device is not None:
                        docker.confirm_daemon()
                        running = self._inspect(docker, container, nonce)
                        if not running["State"]["Running"] or not _spec_valid(
                            running, self.profile.image, nonce.hex, mode, model, docker.apparmor, device,
                        ):
                            raise SandboxError("Running GPU mapping or sandbox changed before load")
                    self._observe("sandbox", evidence)
                    if mode == "gpu":
                        if not isinstance(request, PhotoRequest):
                            raise SandboxError("Reviewed product photo required")
                        if request.subject != getattr(self, "approved_photo", FIRST_PHOTO):
                            raise SandboxError("Unapproved product direction")
                        operation = Op.PHOTO
                        payload = PHOTO.pack(request.seed, request.subject.direction.encode("ascii"))
                        self._observe("photo", (request.subject, request.seed))
                    else:
                        if isinstance(request, PhotoRequest):
                            raise SandboxError("No simulated product photos")
                        visual = Request(int(request.subject is VisualSubject.COFFEE),
                                         int(request.palette is VisualPalette.AMBER), request.seed)
                        operation, payload = Op.INFER, visual.pack()
                    self._observe("loaded", METRICS.unpack(receive(Op.LOAD, Op.READY)))
                    packet = receive(operation, Op.IMAGE, payload)
                    self._observe("image", METRICS.unpack_from(packet))
                    client.finish(seconds=remaining(Op.STOP), cancel=cancel)
                    if monotonic() >= deadline:
                        raise TimeoutError
                    frame = BackgroundFrame(packet[METRICS.size:])
                finally:
                    if container is not None:
                        try:
                            try:
                                if process is not None and process.poll() is None:
                                    process.kill()
                                if process is not None:
                                    process.wait(timeout=5)
                                    process.stdin.close()
                                    process.stdout.close()
                            finally:
                                cleanup("stopping")
                        finally:
                            exit_code, oom = self._reap(docker, docker.daemon_id, container, nonce)
                            cleanup("stopped")
                            confirmed[0] = True
                            self._observe("removed", (exit_code, int(oom)))
                if exit_code != 0 or oom:
                    raise LocalImageFailed
                return frame
        except RuntimeCanceled:
            raise LocalImageCanceled from None
        except TimeoutError:
            raise LocalImageFailed(timed_out=True) from None
        except (SandboxError, OSError, ValueError, KeyError, TypeError, SubprocessError):
            # The database decides whether proof permits release. A create with
            # no returned ID or unconfirmed cleanup leaves the hold in place.
            raise LocalImageFailed from None


@dataclass(frozen=True, slots=True)
class FakeContainerAdapter(WorkerContainerAdapter):
    def __post_init__(self):
        if self.profile.mode != "fake" or not isinstance(self.business_id, UUID):
            raise ValueError("Only a fixed synthetic container and business are allowed")
