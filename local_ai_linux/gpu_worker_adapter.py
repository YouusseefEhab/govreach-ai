"""Operator-only Stage 3E GPU adapter for an independently approved disposable test."""

from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
import re
import shutil
from tempfile import TemporaryDirectory, mkdtemp
from time import monotonic
from typing import Callable
from uuid import UUID

from sqlalchemy import text

from app.creative_container_profile import REAL_CONTAINER_CANDIDATE, ReviewedGpuTest
from app.creative_local_image import LocalImageUncertain
from app.providers.ollama import require_visual_gpu_idle
from app.providers.text import GenerationError

from .bundle import DIGEST, HERE, _json, _regular, verify_model
from .stage3e_approval import launched_deadline, read_approval
from .supervisor import PREFIX, Docker, SandboxError, gpu_hold, release_gpu_hold, require_gpu_hold
from .worker_adapter import WorkerContainerAdapter


TEST_POSTGRES_IMAGE = "docker.io/library/postgres@sha256:ce81150802644ddfac1db4da9e63be6f2a3818aa6ee98a7a28838aeea65dc37a"
TEST_POSTGRES_LABEL = "org.marketpilot.stage3e.postgres"
STAGING_PREFIX = "marketpilot-stage3e-model-"
TEST_DB = "marketpilot_integration_test"


@dataclass(frozen=True, slots=True)
class DisposablePreflight:
    """Read-only identity checks used before fixture writes and on actual connections."""

    daemon_id: str
    container_id: str
    system_id: str
    port: int
    assert_authorized: Callable[[], None]

    def check_target(self, url):
        self.assert_authorized()
        if (url.drivername, url.host, url.port, url.database, url.username) != (
            "postgresql+psycopg", "127.0.0.1", self.port, TEST_DB, "marketpilot_test",
        ):
            raise ValueError("The Stage 3E database endpoint changed")
        with TemporaryDirectory(prefix="marketpilot-stage3e-docker-") as config:
            docker = Docker(Path(config))
            if docker.daemon_id != self.daemon_id or disposable_cluster_id(docker, self.container_id, self.port) != self.system_id:
                raise ValueError("The Stage 3E disposable cluster changed")
            profile = REAL_CONTAINER_CANDIDATE
            docker.verify_image(profile.image, "gpu", profile.wheel_lock_sha256)

    def check_connection(self, connection, schema):
        self.assert_authorized()
        if connection.dialect.name != "postgresql" or connection.dialect.driver != "psycopg":
            raise ValueError("Stage 3E requires the verified PostgreSQL connection")
        info = connection.connection.driver_connection.info
        if (info.hostaddr, info.port, info.dbname, info.user) != ("127.0.0.1", self.port, TEST_DB, "marketpilot_test"):
            raise ValueError("The Stage 3E database connection changed")
        actual = connection.execute(text(
            "SELECT pg_catalog.current_database(), pg_catalog.current_schema(), system_identifier::text "
            "FROM pg_catalog.pg_control_system()"
        )).one()
        if actual != (TEST_DB, schema, self.system_id):
            raise ValueError("The Stage 3E database, schema or system identifier changed")


def disposable_cluster_id(docker, container, port):
    if not DIGEST.fullmatch(container) or type(port) is not int or not 1024 <= port <= 65535 or port == 5432:
        raise ValueError("An exact disposable PostgreSQL container and port are required")
    docker.confirm_daemon()
    spec = docker.inspect(container)
    name = spec["Name"]
    labels = spec["Config"]["Labels"] or {}
    tmpfs = spec["HostConfig"]["Tmpfs"] or {}
    ports = spec["NetworkSettings"]["Ports"]
    limits = set(tmpfs.get("/var/lib/postgresql/data", "").split(","))
    pgdata = [field for field in spec["Config"].get("Env", []) if field.startswith("PGDATA=")]
    if (not re.fullmatch(r"/marketpilot-stage3e-pg-[0-9a-f]{32}", name)
            or labels.get(TEST_POSTGRES_LABEL) != name[1:] or spec["Config"]["Image"] != TEST_POSTGRES_IMAGE
            or not spec["State"]["Running"] or not spec["HostConfig"]["AutoRemove"]
            or not {"rw", "nosuid", "nodev", "size=256m"} <= limits
            or pgdata != ["PGDATA=/var/lib/postgresql/data"]
            or spec["HostConfig"].get("Binds") or spec["HostConfig"].get("VolumesFrom")
            or any(mount["Type"] != "tmpfs" for mount in spec["Mounts"])
            or ports != {"5432/tcp": [{"HostIp": "127.0.0.1", "HostPort": str(port)}]}):
        raise ValueError("PostgreSQL test container identity or isolation does not match")
    evidence = docker._run(
        "exec", container, "psql", "-XAt", "-U", "marketpilot_test", "-d", "marketpilot_integration_test",
        "-c", "SELECT current_database(), system_identifier FROM pg_catalog.pg_control_system()",
    ).decode("ascii").strip()
    docker.confirm_daemon()
    match = re.fullmatch(r"marketpilot_integration_test\|([1-9][0-9]{0,19})", evidence)
    if match is None:
        raise ValueError("Disposable database identity could not be verified")
    return match[1]


def _ignore_observation(_event, _values):
    pass


@dataclass(frozen=True, slots=True)
class GpuTestContainerAdapter(WorkerContainerAdapter):
    review: ReviewedGpuTest
    preflight: DisposablePreflight
    url: object
    review_file: Path
    root: Path
    model: Path
    host_deadline: float
    observe: Callable[[str, tuple[int, ...]], None] = _ignore_observation
    pending: set[UUID] = field(default_factory=set, init=False, repr=False, compare=False)

    def __post_init__(self):
        if type(self.review) is not ReviewedGpuTest or not isinstance(self.business_id, UUID):
            raise ValueError("An independently reviewed synthetic scope is required")
        self.review.require_profile(self.profile)
        self.preflight.assert_authorized()
        if (self.model.name != "bundle" or not self.model.parent.name.startswith(STAGING_PREFIX)
                or self.model.parent.parent != self.root):
            raise ValueError("Only disposable verified model staging can be mounted")

    def _name(self, nonce):
        return PREFIX + "gpu"  # Shares the single physical-device slot with Stage 3C.

    def _observe(self, event, values):
        self.observe(event, values)

    def _assert_review(self):
        approval = read_approval(self.review_file)
        launched_deadline(approval)
        _match_preflight(approval, self.preflight, self.url, self.root)
        return approval.gpu_uuid

    def _before_load(self, evidence, device):
        # Exact post-maintenance CPU baseline. Any drift needs a fresh review.
        if evidence != (3, 0, 7):
            raise SandboxError("Unexpected seccomp, AppArmor or Landlock evidence")
        # Both operator scopes re-authenticate the signed host/GPU binding here.
        if self._assert_review() != device:
            raise SandboxError("Approved GPU changed during startup")
        # Startup takes time. Recheck immediately before permitting model load.
        try:
            require_visual_gpu_idle()
        except GenerationError:
            raise SandboxError("Ollama unload not confirmed") from None

    @contextmanager
    def _execution(self, docker, nonce):
        device = self._assert_review()
        if not isinstance(device, UUID) or not device.int:
            raise SandboxError("Missing approved GPU identity")
        self.preflight.check_target(self.url)
        if docker.daemon_id != self.preflight.daemon_id or monotonic() >= self.host_deadline:
            raise ValueError("Stage 3E daemon or wall-clock preflight failed")
        confirmed = [True]
        try:
            with gpu_hold(nonce.hex, docker.daemon_id, self._name(nonce), confirmed):
                try:
                    require_visual_gpu_idle()
                except GenerationError:
                    raise SandboxError("Ollama unload not confirmed") from None
                self.pending.add(nonce)
                yield self.model, confirmed, device
        finally:
            if confirmed[0]:
                self.pending.discard(nonce)

    def reap(self, engine, container, nonce):
        try:
            with self._docker() as docker:
                name = self._name(nonce)
                require_gpu_hold(nonce.hex, engine, name)
                result = self._reap(docker, engine, container, nonce)
                release_gpu_hold(nonce.hex, engine, name)
                self.pending.discard(nonce)
                return result
        except (SandboxError, OSError, ValueError, KeyError, TypeError) as error:
            raise LocalImageUncertain from error


def _match_preflight(approval, preflight, url, root):
    if (approval.daemon_id, approval.postgres_id, approval.system_id, approval.endpoint, approval.root) != (
        preflight.daemon_id, preflight.container_id, preflight.system_id, f"{url.host}:{url.port}", root,
    ):
        raise ValueError("The approved Stage 3E test target changed")


@contextmanager
def staged_gpu_test(*, preflight, url, review_file, root, deadline, model, business_id, observe=_ignore_observation):
    """Verify operator-supplied evidence before creating a model mount or starting any child."""
    approval = read_approval(review_file)
    launched_deadline(approval)
    _match_preflight(approval, preflight, url, root)
    with _verified_stage(preflight, url, root, deadline, model) as (copy, review, pending):
        adapter = GpuTestContainerAdapter(REAL_CONTAINER_CANDIDATE, business_id, review, preflight, url, review_file,
                                          root, copy, deadline, observe)
        pending.append(adapter)
        yield adapter


@contextmanager
def _verified_stage(preflight, url, root, deadline, model):
    """Staging only. Does not confer authority to launch a container."""
    preflight.check_target(url)
    if monotonic() >= deadline:
        raise TimeoutError("Stage 3E staging deadline expired")
    digest = REAL_CONTAINER_CANDIDATE.digest
    manifest = _json(HERE / "model_manifest.json")
    lock = _json(HERE / "linux-amd64-cu126.lock.json")
    REAL_CONTAINER_CANDIDATE.verify_gpu_candidate(approved_digest=digest, verified_manifest=manifest, verified_wheel_lock=lock)
    with TemporaryDirectory(prefix="marketpilot-stage3e-docker-") as config:
        docker = Docker(Path(config))
        if docker.daemon_id != preflight.daemon_id:
            raise ValueError("Stage 3E daemon changed")
        docker.verify_image(REAL_CONTAINER_CANDIDATE.image, "gpu", REAL_CONTAINER_CANDIDATE.wheel_lock_sha256)
    review = ReviewedGpuTest(digest, preflight.system_id, preflight.port, manifest, lock)
    verify_model(model)
    if monotonic() >= deadline:
        raise TimeoutError("Stage 3E source verification deadline expired")
    stage = Path(mkdtemp(prefix=STAGING_PREFIX, dir=root))
    adapters = []
    try:
        copy = stage / "bundle"
        shutil.copytree(model, copy, symlinks=True)
        verify_model(copy)
        if monotonic() >= deadline:
            raise TimeoutError("Stage 3E staging deadline expired")
        yield copy, review, adapters
    finally:
        if not any(adapter.pending for adapter in adapters):
            if stage.parent != root or stage.resolve(strict=True) != stage or not _regular(stage, directory=True):
                raise ValueError("Cannot verify the disposable model staging directory")
            shutil.rmtree(stage)
