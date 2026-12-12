"""Host-only bridge between the creative worker and MPIB. Fake containers only."""

from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from subprocess import SubprocessError
from tempfile import TemporaryDirectory
from time import monotonic
from uuid import UUID

from app.creative_background import BackgroundFrame, VisualPalette, VisualSubject
from app.creative_container_profile import ContainerProfile
from app.creative_local_image import LocalImageCanceled, LocalImageFailed, LocalImageUncertain

from .protocol import METRICS, Op, Request, SECURITY
from .supervisor import LABEL, OP_LIMITS, Client, Docker, RuntimeCanceled, SandboxError, _spec_valid


def _name(nonce):
    return f"marketpilot-stage3d-fake-{nonce.hex}"


@dataclass(frozen=True, slots=True)
class FakeContainerAdapter:
    profile: ContainerProfile
    business_id: UUID

    def __post_init__(self):
        if self.profile.mode != "fake" or not isinstance(self.business_id, UUID):
            raise ValueError("Only a fixed synthetic container and business are allowed")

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
        if (spec["Name"] != "/" + _name(nonce) or spec["Image"] != self.profile.image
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
        class Cancellation:
            def is_set(self):
                return not active()

        cancel = Cancellation()

        def remaining(operation):
            seconds = min(8 if operation is Op.LOAD else OP_LIMITS[operation], deadline - monotonic())
            if seconds <= 0:
                raise TimeoutError
            return seconds

        def receive(operation, reply, payload=b""):
            return client.exchange(operation, reply, payload, seconds=remaining(operation), cancel=cancel)

        container = process = None
        try:
            with self._docker() as docker:
                try:
                    docker.verify_image(self.profile.image, "fake", None)
                    docker.confirm_daemon()
                    if cancel.is_set():
                        raise LocalImageCanceled
                    launching("creating", daemon_id=docker.daemon_id)
                    container = docker.create(_name(nonce), nonce.hex, self.profile.image, "fake", None)
                    launching("created", container_id=container)
                    spec = self._inspect(docker, container, nonce)
                    if not _spec_valid(spec, self.profile.image, nonce.hex, "fake", None, docker.apparmor):
                        raise SandboxError("Container configuration failed validation")
                    docker.confirm_daemon()
                    launching("running")
                    process = docker.attach(container)
                    client = Client(process)
                    receive(Op.HELLO, Op.BOOTED)
                    seccomp, apparmor, landlock = SECURITY.unpack(receive(Op.PROBE, Op.PROVED))
                    if seccomp < 2 or apparmor != int(docker.apparmor) or landlock < 3:
                        raise SandboxError("Container did not prove its isolation")
                    receive(Op.LOAD, Op.READY)
                    visual = Request(int(request.subject is VisualSubject.COFFEE),
                                     int(request.palette is VisualPalette.AMBER), request.seed)
                    packet = receive(Op.INFER, Op.IMAGE, visual.pack())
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
