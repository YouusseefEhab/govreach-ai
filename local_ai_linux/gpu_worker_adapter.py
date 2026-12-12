"""Operator-only Stage 3E GPU adapter for an independently approved disposable test."""

from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date
import json
from pathlib import Path
import re
import shutil
from tempfile import TemporaryDirectory, gettempdir, mkdtemp
from typing import Callable
from uuid import UUID

from app.creative_container_profile import REAL_CONTAINER_CANDIDATE, ReviewedGpuTest
from app.creative_local_image import LocalImageUncertain

from .bundle import DIGEST, HERE, _json, _regular, verify_model
from .supervisor import PREFIX, Docker, SandboxError, gpu_hold, release_gpu_hold, require_gpu_hold
from .worker_adapter import WorkerContainerAdapter


REVIEW_SCOPE = "stage3e-disposable-synthetic-only"
TEST_POSTGRES_IMAGE = "docker.io/library/postgres@sha256:ce81150802644ddfac1db4da9e63be6f2a3818aa6ee98a7a28838aeea65dc37a"
TEST_POSTGRES_LABEL = "org.marketpilot.stage3e.postgres"
STAGING_PREFIX = "marketpilot-stage3e-model-"


def read_external_review(path):
    if not path.is_absolute() or path != path.resolve(strict=True) or path.is_relative_to(HERE.parent):
        raise ValueError("Supply the independent review record outside the repository")
    if any(not _regular(parent, directory=True) for parent in path.parents):
        raise ValueError("The independent review record must be in an ordinary local directory")
    record = json.loads(_json(path, limit=4096))
    fields = {"reviewer", "decision", "approved_on", "scope", "profile_digest", "evidence_ref"}
    if (not isinstance(record, dict) or set(record) != fields or record["decision"] != "approved"
            or record["scope"] != REVIEW_SCOPE or record["profile_digest"] != REAL_CONTAINER_CANDIDATE.digest
            or any(not isinstance(record[key], str) or not 1 <= len(record[key].strip()) <= 240
                   or not record[key].isprintable() for key in ("reviewer", "evidence_ref"))
            or not isinstance(record["approved_on"], str)
            or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", record["approved_on"])
            or date.fromisoformat(record["approved_on"]) > date.today()):
        raise ValueError("Independent approval for the exact synthetic test scope is required")
    return record["profile_digest"]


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
    if (not re.fullmatch(r"/marketpilot-stage3e-pg-[0-9a-f]{32}", name)
            or labels.get(TEST_POSTGRES_LABEL) != name[1:] or spec["Config"]["Image"] != TEST_POSTGRES_IMAGE
            or not spec["State"]["Running"] or not spec["HostConfig"]["AutoRemove"]
            or not {"rw", "nosuid", "nodev", "size=256m"} <= limits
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
    review_file: Path
    model: Path
    observe: Callable[[str, tuple[int, ...]], None] = _ignore_observation
    pending: set[UUID] = field(default_factory=set, init=False, repr=False, compare=False)

    def __post_init__(self):
        if type(self.review) is not ReviewedGpuTest or not isinstance(self.business_id, UUID):
            raise ValueError("An independently reviewed synthetic scope is required")
        self.review.require_profile(self.profile)
        if read_external_review(self.review_file) != self.review.approved_digest:
            raise ValueError("Independent GPU test approval differs")
        if (self.model.name != "bundle" or not self.model.parent.name.startswith(STAGING_PREFIX)
                or self.model.parent.parent != Path(gettempdir()).resolve(strict=True)):
            raise ValueError("Only disposable verified model staging can be mounted")

    def _name(self, nonce):
        return PREFIX + "gpu"  # Shares the single physical-device slot with Stage 3C.

    def _observe(self, event, values):
        self.observe(event, values)

    @contextmanager
    def _execution(self, docker, nonce):
        if read_external_review(self.review_file) != self.review.approved_digest:
            raise ValueError("Independent GPU test approval differs")
        confirmed = [True]
        try:
            with gpu_hold(nonce.hex, docker.daemon_id, self._name(nonce), confirmed):
                self.pending.add(nonce)
                yield self.model, confirmed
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


@contextmanager
def staged_gpu_test(*, review_file, model, postgres, port, business_id, observe=_ignore_observation):
    """Verify operator-supplied evidence before creating a model mount or starting any child."""
    digest = read_external_review(review_file)
    manifest = _json(HERE / "model_manifest.json")
    lock = _json(HERE / "linux-amd64-cu126.lock.json")
    REAL_CONTAINER_CANDIDATE.verify_gpu_candidate(approved_digest=digest, verified_manifest=manifest, verified_wheel_lock=lock)
    with TemporaryDirectory(prefix="marketpilot-stage3e-docker-") as config:
        docker = Docker(Path(config))
        docker.verify_image(REAL_CONTAINER_CANDIDATE.image, "gpu", REAL_CONTAINER_CANDIDATE.wheel_lock_sha256)
        system_id = disposable_cluster_id(docker, postgres, port)
    review = ReviewedGpuTest(digest, system_id, port, manifest, lock)
    verify_model(model)
    parent = Path(gettempdir()).resolve(strict=True)
    stage = Path(mkdtemp(prefix=STAGING_PREFIX, dir=parent))
    adapter = None
    try:
        copy = stage / "bundle"
        shutil.copytree(model, copy, symlinks=True)
        verify_model(copy)
        adapter = GpuTestContainerAdapter(REAL_CONTAINER_CANDIDATE, business_id, review, review_file, copy, observe)
        yield adapter
    finally:
        if adapter is None or not adapter.pending:
            if stage.parent != parent or stage.resolve(strict=True) != stage or not _regular(stage, directory=True):
                raise ValueError("Cannot verify the disposable model staging directory")
            shutil.rmtree(stage)
