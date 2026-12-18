"""Stage 3E admission, provenance, and opt-in disposable GPU verification."""

from contextlib import contextmanager
from io import BytesIO
import json
import os
from pathlib import Path
from threading import Event
from time import monotonic, time
from types import SimpleNamespace
from uuid import UUID, uuid4

from PIL import Image
import pytest
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.creative_background import BackgroundFrame, RGB_BYTES
from app.creative_container_profile import REAL_CONTAINER_CANDIDATE, ReviewedGpuTest
from app.creative_local_image import LocalImageFailed, LocalImageUnavailable, LocalImageUncertain
from app.models.creative import container_attempts, jobs, reservations
from app.services import creative
from scripts.diagnostic_auth import owner_client
from scripts.isolated_database import test_database_url as isolated_url
from test_creative import ARABIC_COPY, SimulatedContainer, create_plan, enter_container, inject_container, queue, store, test_engine


@pytest.fixture
def gpu_module(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2]))
    from local_ai_linux import gpu_worker_adapter
    return gpu_worker_adapter


@pytest.fixture
def stage3e_preflight(request, gpu_module, tmp_path):
    from local_ai_linux.stage3e_approval import launched_deadline, read_approval
    from local_ai_linux.stage3e_run import CLEANUP_RESERVE_SECONDS

    if not request.config.getoption("--postgres-integration"):
        pytest.fail("Explicit disposable PostgreSQL is required before Stage 3E fixtures")
    review_file = Path(os.environ["MARKETPILOT_STAGE3E_REVIEW"])
    approval = read_approval(review_file)
    deadline = monotonic() + launched_deadline(approval) - time() - CLEANUP_RESERVE_SECONDS
    if monotonic() >= deadline or not tmp_path.resolve(strict=True).is_relative_to(approval.root / "fixtures"):
        pytest.fail("Stage 3E deadline or disposable fixture root does not match approval")
    url = isolated_url()
    if approval.endpoint != f"{url.host}:{url.port}":
        pytest.fail("Stage 3E database endpoint does not match approval")
    proof = gpu_module.DisposablePreflight(approval.daemon_id, approval.postgres_id, approval.system_id, url.port,
                                          approval.assert_current)
    request.node.stage3e_context = (approval.root, review_file, deadline)
    return proof


def checked_review(system_id="1", port=65000):
    root = Path(__file__).resolve().parents[2] / "local_ai_linux"
    return ReviewedGpuTest(REAL_CONTAINER_CANDIDATE.digest, system_id, port,
                           (root / "model_manifest.json").read_bytes(), (root / "linux-amd64-cu126.lock.json").read_bytes())


def test_offline_candidate_matches_pinned_scan_and_preserves_cuda_payload(gpu_module):
    from local_ai_linux.audit_layers import PINS

    root = Path(__file__).resolve().parents[2] / "local_ai_linux"
    prior, candidate = [json.loads((root / f"stage4b{stage}-scan.json").read_bytes()) for stage in (2, 3)]
    for scan in (prior, candidate):
        assert PINS[scan["manifest"]] == (scan["config"], len(scan["layers"]), scan["image"])
    assert candidate["image"] == REAL_CONTAINER_CANDIDATE.image != prior["image"]
    assert REAL_CONTAINER_CANDIDATE.digest == "b7bf508b9a07f130cb33705c03559faecd95443ee3a3e58f0eaa4daa32a7f9c1"
    assert not REAL_CONTAINER_CANDIDATE.real_routing_enabled
    assert candidate["layers"][1]["diff_id"] == prior["layers"][8]["diff_id"]
    assert candidate["locked_versions_matched"] == 71
    assert candidate["wheel_elf_record_hashes_matched"] == 182
    assert candidate["unassigned_elf"] == prior["unassigned_elf"]
    assert candidate["database"] == prior["database"] and candidate["scanner"] == prior["scanner"]
    removed = {r[3] for r in prior["matches"]} - {r[3] for r in candidate["matches"]}
    pip = {r[3] for r in prior["matches"] if r[1] == "pip"}
    assert len(pip) == 6
    assert pip | {"CVE-2026-124851", "CVE-2026-135901"} <= removed


def test_gpu_profile_requires_pinned_bytes_and_separate_live_approval(gpu_module, tmp_path):
    from local_ai_linux.stage3e_approval import read_approval
    review = checked_review()
    assert review.require_profile(REAL_CONTAINER_CANDIDATE) == REAL_CONTAINER_CANDIDATE.digest
    assert not REAL_CONTAINER_CANDIDATE.real_routing_enabled
    with pytest.raises(ValueError):
        ReviewedGpuTest("0" * 64, "1", 65000, review.manifest, review.wheel_lock)
    with pytest.raises(ValueError):
        ReviewedGpuTest(review.approved_digest, "1", 65000, review.manifest + b" ", review.wheel_lock)
    with pytest.raises(ValueError):
        ReviewedGpuTest(review.approved_digest, "1", 5432, review.manifest, review.wheel_lock)
    with pytest.raises(OSError):
        read_approval(tmp_path / "missing-review.json")
    pending = tmp_path / "pending-review.json"
    pending.write_text('{"decision":"pending"}', encoding="ascii")
    with pytest.raises(ValueError, match="authenticated approval"):
        read_approval(pending)


@pytest.mark.parametrize("unsafe", ["alias", "persistent_volume", "external_port", "wrong_target"])
def test_gpu_postgres_verification_refuses_non_disposable_targets(gpu_module, unsafe):
    ident = "5" * 64
    name = "marketpilot-stage3e-pg-" + "3" * 32
    spec = {
        "Name": "/" + name,
        "Config": {"Image": gpu_module.TEST_POSTGRES_IMAGE, "Labels": {gpu_module.TEST_POSTGRES_LABEL: name},
                   "Env": ["PGDATA=/var/lib/postgresql/data"]},
        "State": {"Running": True},
        "HostConfig": {"AutoRemove": True, "Tmpfs": {"/var/lib/postgresql/data": "rw,nosuid,nodev,size=256m"}},
        "Mounts": [],
        "NetworkSettings": {"Ports": {"5432/tcp": [{"HostIp": "127.0.0.1", "HostPort": "65000"}]}},
    }
    reply = b"marketpilot_integration_test|7320000000000000000\n"
    docker = SimpleNamespace(confirm_daemon=lambda: None, inspect=lambda _id: spec, _run=lambda *_: reply)
    assert gpu_module.disposable_cluster_id(docker, ident, 65000) == "7320000000000000000"
    if unsafe == "alias":
        ident = name
    elif unsafe == "persistent_volume":
        spec["Mounts"] = [{"Type": "volume"}]
    elif unsafe == "external_port":
        spec["NetworkSettings"]["Ports"]["5432/tcp"][0]["HostIp"] = "0.0.0.0"
    else:
        reply = b"govreach|7320000000000000000\n"
    with pytest.raises(ValueError):
        gpu_module.disposable_cluster_id(docker, ident, 65000)


def test_gpu_host_hold_requires_matching_exit_proof(gpu_module, monkeypatch, tmp_path):
    from local_ai_linux import supervisor

    monkeypatch.setattr(supervisor.Path, "home", lambda: tmp_path)
    monkeypatch.setattr(gpu_module.GpuTestContainerAdapter, "_assert_review", lambda _: None)
    preflight = SimpleNamespace(assert_authorized=lambda: None, check_target=lambda _: None, daemon_id="synthetic-engine")
    model = tmp_path / (gpu_module.STAGING_PREFIX + "simulated") / "bundle"
    adapter = gpu_module.GpuTestContainerAdapter(
        REAL_CONTAINER_CANDIDATE, uuid4(), checked_review(), preflight, None, tmp_path / "unused-review", tmp_path, model,
        monotonic() + 60,
    )
    nonce = uuid4()
    ident = "8" * 64
    proof = False

    def reap(container, label):
        assert (container, label) == (ident, nonce.hex)
        if not proof:
            raise supervisor.UncertainStop("Simulated lost daemon response")
        return 137, False

    def inspect(container):
        assert container == ident
        return {"Name": "/" + adapter._name(nonce), "Image": adapter.profile.image,
                "Config": {"Labels": {supervisor.LABEL + "nonce": nonce.hex}}}

    docker = SimpleNamespace(daemon_id="synthetic-engine", confirm_daemon=lambda: None, inspect=inspect, reap=reap)

    @contextmanager
    def simulated_docker(self):
        yield docker

    monkeypatch.setattr(gpu_module.GpuTestContainerAdapter, "_docker", simulated_docker)
    with adapter._execution(docker, nonce) as (_, confirmed):
        confirmed[0] = False  # Simulates a lost runtime after the durable launch intent.
    assert adapter.pending == {nonce}
    with pytest.raises(FileExistsError):
        with adapter._execution(docker, uuid4()):
            pytest.fail("A second process cannot take the shared device hold")
    with pytest.raises(LocalImageUncertain):
        adapter.reap(docker.daemon_id, ident, uuid4())
    with pytest.raises(LocalImageUncertain):
        adapter.reap(docker.daemon_id, ident, nonce)
    assert adapter.pending == {nonce}
    proof = True
    assert adapter.reap(docker.daemon_id, ident, nonce) == (137, False)
    assert not adapter.pending
    with adapter._execution(docker, uuid4()):
        pass


@pytest.mark.parametrize("result", ["complete", "checker_rejection", "stale_fence"])
def test_real_profile_fencing_on_disposable_postgres_with_simulated_inference(client, test_engine, store, monkeypatch, result):
    container = SimulatedContainer(UUID(client.headers["X-Business-ID"]), REAL_CONTAINER_CANDIDATE)
    container.review = checked_review()
    with Session(test_engine) as db:
        with pytest.raises(LocalImageUnavailable):
            creative._available_image_profile(db, container)
        if test_engine.dialect.name != "postgresql":
            return
        system_id = db.scalar(text("SELECT system_identifier::text FROM pg_catalog.pg_control_system()"))
    container.review = checked_review(system_id, test_engine.url.port)
    inject_container(monkeypatch, container)
    path, options = create_plan(client)
    assert queue(client, path, {**options, "provider": "gpu", "seed": 2}).status_code == 422
    queued = queue(client, path, options)
    assert queued.status_code == 202
    initial = queued.json()["id"]
    job_path = f"{path}-jobs/{initial}"
    assert client.post(job_path + "/cancel").status_code == 200
    retry = client.post(job_path + "/retry", headers={"Idempotency-Key": str(uuid4())})
    assert retry.status_code == 202
    job = UUID(retry.json()["id"])

    def execute(_request, _nonce, _deadline, active, launching, cleanup):
        enter_container(launching)
        assert active()
        if result == "stale_fence":
            with test_engine.begin() as db:
                db.execute(jobs.update().where(jobs.c.id == job).values(fence=uuid4()))
        cleanup("stopping")
        cleanup("stopped")
        if result == "checker_rejection":
            raise LocalImageFailed
        return BackgroundFrame(b"\x19" * RGB_BYTES)

    container.execute = execute
    assert creative.process_one(test_engine, store, container=container)
    assert len(client.get(path + "-variants").json()) == (result == "complete")
    with test_engine.connect() as db:
        assert db.scalars(select(reservations.c.local_image_profile_digest)).all() == [REAL_CONTAINER_CANDIDATE.digest] * 2
        assert db.scalar(select(container_attempts.c.phase)) == "stopped"
        released = db.scalar(select(reservations.c.released_at).where(reservations.c.job_id == job))
        assert (released is None) == (result == "stale_fence")


@pytest.mark.skipif(os.environ.get("MARKETPILOT_STAGE3E_RUN") != "1", reason="Independent GPU test opt-in required")
@pytest.mark.stage3e_hardware
@pytest.mark.parametrize("cancel", [False, True], ids=["one-reviewed-draft", "one-cancellation"])
def test_gpu_disposable_hardware(request, client, test_engine, store, monkeypatch, gpu_module, stage3e_preflight, cancel):
    if test_engine.dialect.name != "postgresql":
        pytest.fail("Explicit disposable PostgreSQL is required for Stage 3E")
    root, review_file, deadline = request.node.stage3e_context
    seen = {}
    elapsed = {}
    business = UUID(client.headers["X-Business-ID"])
    path, options = create_plan(client)
    localized = client.post(path + "-plans", json={"arabic_copy": ARABIC_COPY})
    assert localized.status_code == 201
    options = {**options, "plan_id": localized.json()["id"], "locale": "ar-EG"}
    job_path = None
    job_id = None
    dispatched = Event()
    prepared_lease = None
    renewed_lease = None

    def observe(event, values):
        nonlocal prepared_lease, renewed_lease
        seen[event] = values
        elapsed[event] = monotonic()
        if event in {"sandbox", "loaded"}:
            with test_engine.connect() as db:
                lease = db.scalar(select(jobs.c.lease_until).where(jobs.c.id == job_id))
            if event == "sandbox":
                prepared_lease = lease
            else:
                renewed_lease = lease
        if event == "infer_dispatched" and cancel:
            dispatched.set()
            assert client.post(job_path + "/cancel").status_code == 200

    with gpu_module.staged_gpu_test(
        preflight=stage3e_preflight, url=isolated_url(), review_file=review_file, root=root, deadline=deadline,
        model=Path(os.environ["MARKETPILOT_STAGE3E_MODEL"]),
        business_id=business, observe=observe,
    ) as adapter:
        inject_container(monkeypatch, adapter)
        initial = queue(client, path, options)
        assert initial.status_code == 202
        first_path = f"{path}-jobs/{initial.json()['id']}"
        assert client.post(first_path + "/cancel").status_code == 200
        retry = client.post(first_path + "/retry", headers={"Idempotency-Key": str(uuid4())})
        assert retry.status_code == 202
        job_id = UUID(retry.json()["id"])
        job_path = f"{path}-jobs/{job_id}"
        request.node.retain_gpu_test_evidence = True
        assert creative.process_one(test_engine, store, container=adapter)
        assert "sandbox" in seen and "loaded" in seen and "removed" in seen
        assert prepared_lease is not None and renewed_lease > prepared_lease
        assert elapsed["removed"] - elapsed["sandbox"] < 270
        with test_engine.connect() as db:
            attempt = db.execute(select(container_attempts)).mappings().one()
            slot = db.execute(select(reservations).where(reservations.c.job_id == job_id)).mappings().one()
        assert attempt["phase"] == "stopped" and slot["released_at"] is not None
        assert slot["local_image_profile_digest"] == adapter.profile.digest
        with adapter._docker() as docker:
            assert not docker._run("container", "ls", "--all", "--filter", f"id={attempt['container_id']}",
                                   "--format", "{{.ID}}").strip()
        drafts = client.get(path + "-variants").json()
        if cancel:
            assert dispatched.is_set() and "image" not in seen and drafts == []
            assert client.get(job_path).json()["state"] == "canceled"
        else:
            assert seen["removed"] == (0, 0) and "image" in seen
            [draft] = drafts
            assert draft["review_status"] == "draft" and draft["locale"] == "ar-EG"
            media = f"/api/v1/businesses/{business}/creative-assets/{draft['asset_id']}/media"
            assert client.get(media).status_code == 200
            with Image.open(BytesIO(client.get(media).content)) as image:
                assert image.format == "PNG" and image.width > 0 and image.height > 0
            with owner_client(lambda: Session(test_engine)) as other:
                assert other.get(media).status_code == 404
            assert client.patch(path + f"-variants/{draft['id']}/review", json={
                "decision": "approved", "expected_version": draft["review_version"],
            }).status_code == 200
        request.node.retain_gpu_test_evidence = False
        print({"canceled": cancel, "load_metrics": seen["loaded"], "image_metrics": seen.get("image"),
               "boundary": seen["sandbox"], "renewed_seconds": (renewed_lease - prepared_lease).total_seconds(),
               "runtime_seconds": round(elapsed["removed"] - elapsed["sandbox"], 3)})
