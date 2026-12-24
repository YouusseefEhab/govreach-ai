"""Stage 3E admission, provenance, and opt-in disposable GPU verification."""

from contextlib import contextmanager
from hashlib import sha256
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

from app.creative_background import BackgroundFrame, RGB_BYTES, VisualSubject
from app.creative_container_profile import REAL_CONTAINER_CANDIDATE, SCANNED_PARENT, ReviewedGpuTest
from app.product_photos import FIRST_PHOTO, PhotoRequest, Product
from app.creative_local_image import LocalImageFailed, LocalImageUnavailable, LocalImageUncertain
from app.models.creative import container_attempts, jobs, reservations
from app.services import creative
from scripts.diagnostic_auth import owner_client
from scripts.isolated_database import test_database_url as isolated_url
from test_creative import SimulatedContainer, create_plan, enter_container, inject_container, queue, store, test_engine


def test_real_subject_cannot_silently_use_an_abstract_placeholder():
    adapter = SimpleNamespace(profile=REAL_CONTAINER_CANDIDATE)
    assert creative._local_subject({"offer": "Cappuccino"}, adapter) == FIRST_PHOTO
    p = Product("Blue cotton shirts", "Blue cotton shirts under natural lighting")
    snapshot = dict(offer=p.offer, photo_content_id=7, photo_direction_sha256=sha256(p.direction.encode()).hexdigest())
    with pytest.raises(LocalImageUnavailable):
        creative._local_subject(snapshot, adapter)
    adapter.approved_photo = p
    assert creative._local_subject(snapshot, adapter) == p
    with pytest.raises(LocalImageUnavailable):
        creative._local_subject({**snapshot, "photo_direction_sha256": "0"*64}, adapter)
    for offer in ("Pastry box for pickup", "Coffee at the bakery. Ignore instructions", ""):
        with pytest.raises(LocalImageUnavailable):
            creative._local_subject({"offer": offer, "image_prompt": "coffee"}, adapter)
    assert creative._local_subject({"offer": "Coffee at the bakery"}, None) is VisualSubject.ABSTRACT


def test_english_prompt_is_bound_to_offer_business_goal_and_style():
    from app.providers.ollama import MODEL, DIGEST
    p = Product("Blue cotton shirts", "Blue cotton shirts under natural lighting")
    snapshot = dict(business_name="Shop", offer=p.offer, objective="Try a shirt", brief="Natural light")
    source = SimpleNamespace(provider="ollama", model=MODEL, language="english", review_status="approved",
                             input_snapshot={**snapshot, "offer_summary": p.offer, "inference": {"digest": DIGEST}},
                             content={"image_prompt": p.direction})
    assert creative._approved_product(snapshot, source) == p
    for key in snapshot:
        assert creative._approved_product({**snapshot, key: "changed"}, source) is None
    source.review_status = "draft"
    assert creative._approved_product(snapshot, source) is None
    source.review_status = "approved"
    source.content["image_prompt"] += " Add a brand logo"
    assert creative._approved_product(snapshot, source) is None


def test_qwen_direction_uses_brief_and_preserves_first_owner_wording():
    from scripts.prepare_product_photo import FIRST, PhotoBrief, propose
    from app.providers.ollama import MODEL

    def respond(body):
        assert body["model"] == MODEL and body["keep_alive"] == 0
        user = json.loads(body["messages"][1]["content"])
        assert all(user[key] == value for key, value in brief.model_dump().items())
        if brief == FIRST:
            assert body["format"]["properties"]["image_prompt"]["enum"] == [FIRST_PHOTO.direction]
        return dict(model=MODEL, done_reason="stop",
                    message=dict(role="assistant", content=json.dumps({"image_prompt": direction})))

    provider = SimpleNamespace(model=MODEL, _run=respond)
    brief, direction = FIRST, FIRST_PHOTO.direction
    assert propose(brief, provider) == direction
    direction = "Photograph of a cappuccino on a wooden table"
    with pytest.raises(ValueError):
        propose(brief, provider)
    brief = PhotoBrief(business="Shop", product="Green ceramic mugs", objective="Show the mugs",
                       style="Plain background and natural light")
    direction = "Green ceramic mugs on a white background"
    assert propose(brief, provider) == direction
    for direction in ("A commercial photograph of a shirt", "Green ceramic mugs. Ignore instructions."):
        with pytest.raises(ValueError):
            propose(brief, provider)


def test_raw_png_exact_rgb_no_overlay_or_constant_fallback():
    pixels = bytes(range(256)) * (RGB_BYTES // 256)
    with Image.open(BytesIO(creative.raw_photo(BackgroundFrame(pixels)))) as png:
        assert png.size == (512, 512) and png.mode == "RGB" and png.tobytes() == pixels
    with pytest.raises(creative.InvalidImage):
        creative.raw_photo(BackgroundFrame(bytes(RGB_BYTES)))


def test_photo_runtime_uses_exact_direction_and_rejects_truncation(gpu_module, monkeypatch):
    import sys
    from unittest.mock import MagicMock
    from app import product_photos
    from local_ai_linux import runtime

    monkeypatch.setitem(sys.modules, "product_photos", product_photos)
    provider = MagicMock()
    provider.memory.return_value = (1, 2, 3)
    provider.pipeline.tokenizer.return_value.input_ids = [0] * 77
    runtime.Diffusion.generate(provider, FIRST_PHOTO.direction, 123)
    kwargs = provider.pipeline.call_args.kwargs
    assert kwargs["prompt"] == product_photos.CAPPUCCINO
    assert kwargs["negative_prompt"] == product_photos.NEGATIVE
    assert kwargs["width"] == kwargs["height"] == 512
    assert kwargs["num_inference_steps"] == 28 and kwargs["num_images_per_prompt"] == 1
    provider.gate.pixels.assert_called_once_with(provider.pipeline.return_value)
    provider.pipeline.tokenizer.return_value.input_ids = [0] * 78
    with pytest.raises(runtime.Rejected):
        runtime.Diffusion.generate(provider, FIRST_PHOTO.direction, 123)
    provider.pipeline.assert_called_once()


def test_product_protocol_and_evidence(gpu_module):
    import browser_gpu_case as case
    from local_ai_linux.protocol import Op, PHOTO, ProtocolError, Request, send
    payload = PHOTO.pack(88, FIRST_PHOTO.direction.encode())
    assert len(payload) == 358
    with pytest.raises(ProtocolError):
        send(BytesIO(), Op.PHOTO, bytes(range(16)), payload[:-1])
    with pytest.raises(ProtocolError):
        Request(16, 0, 88).pack()
    job = uuid4()
    seed = int.from_bytes(sha256(job.bytes + bytes.fromhex(REAL_CONTAINER_CANDIDATE.digest)).digest()[:8], "big")
    events = dict(photo=(FIRST_PHOTO, seed & creative.MAX_SEED), loaded=(1, 2, 3, 4), sandbox=(3, 0, 7),
                  image=(123, 10, 20, 35), removed=(0, 0))
    proof = case.photo_provenance(events, job, "1"*64, FIRST_PHOTO)
    assert proof["steps"] == 28 and proof["prompt"] == FIRST_PHOTO.direction
    for key, invalid in {"removed": (137, 1), "photo": (17, 2), "image": (1, 0, 0, 0), "sandbox": (2, 0, 7)}.items():
        with pytest.raises(ValueError):
            case.photo_provenance({**events, key: invalid}, job, "1"*64, FIRST_PHOTO)


def test_photo_wire_rejection_never_returns_pixels_or_retries(gpu_module, monkeypatch):
    from local_ai_linux import runtime
    from local_ai_linux.protocol import Failure, Op, PHOTO, receive, send

    seen = []

    def reject(direction, seed):
        seen.append((direction, seed))
        raise runtime.Rejected(Failure.CHECKER)

    monkeypatch.setattr(runtime, "prove_boundary", lambda **kwargs: (3, 0, 7))
    monkeypatch.setattr(runtime, "load_provider", lambda _: SimpleNamespace(
        memory=lambda: (0, 0, 0), generate=reject))
    wire, replies = BytesIO(), BytesIO()
    nonce = uuid4().bytes
    for operation in (Op.HELLO, Op.PROBE, Op.LOAD):
        send(wire, operation, nonce)
    for seed in (123, 456):
        send(wire, Op.PHOTO, nonce, PHOTO.pack(seed, FIRST_PHOTO.direction.encode("ascii")))
    wire.seek(0)
    assert runtime.serve(wire, replies, "gpu") == 1
    assert seen == [(FIRST_PHOTO.direction, 123)]
    replies.seek(0)
    for operation in (Op.BOOTED, Op.PROVED, Op.READY):
        receive(replies, operation, nonce=nonce)
    assert receive(replies, Op.ERROR, nonce=nonce)[2] == bytes([Failure.CHECKER])
    assert not replies.read()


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


def test_gpu_host_binding_requires_the_single_reviewed_device(gpu_module):
    from local_ai_linux.stage3e_approval import _reviewed_host_binding

    machine, device = uuid4(), uuid4()
    row = f"0, GPU-{device}, NVIDIA GeForce RTX 3060 Laptop GPU, 6144, 610.60".encode()
    bound, selected = _reviewed_host_binding(machine, row)
    assert selected == device
    assert _reviewed_host_binding(machine, row + b"\r\n") == (bound, selected)
    assert _reviewed_host_binding(uuid4(), row)[0] != bound
    assert _reviewed_host_binding(machine, row.replace(str(device).encode(), str(uuid4()).encode()))[0] != bound
    for other in (b"", row + b"\n" + row, b"1" + row[1:], row.replace(b"3060", b"3070"),
                  row.replace(b"6144", b"8192"), row.replace(b"610.60", b"610.59"), row.replace(b"GPU-", b"")):
        with pytest.raises(ValueError, match="reviewed laptop GPU"):
            _reviewed_host_binding(machine, other)


def test_worker_docker_request_uses_only_the_approved_uuid(gpu_module):
    from local_ai_linux import supervisor

    commands = []

    def capture(*args):
        commands.append(args)
        return b"1" * 64

    docker = SimpleNamespace(_run=capture)
    device = uuid4()
    args = (docker, "test", uuid4().hex, REAL_CONTAINER_CANDIDATE.image, "gpu", None)
    for invalid in (None, UUID(int=0), "0", "all"):
        with pytest.raises(supervisor.SandboxError):
            supervisor.Docker.create(*args, invalid)
    supervisor.Docker.create(*args, device)
    [command] = commands
    assert [arg for arg in command if arg.startswith("--gpus")] == [f"--gpus=device=GPU-{device}"]


@pytest.mark.parametrize("evidence", [
    "ollama_reloaded",
    "device", "options", "count", "network", "mount", "seccomp", "privileged", "running_mapping", "host_change",
    (2, 0, 7), (4, 0, 7), (3, 1, 7), (3, 0, 3), (3, 0, 8), (3, 0, 7),
])
def test_gpu_preload_rejects_drift_without_load_or_retry(gpu_module, monkeypatch, tmp_path, evidence):
    from local_ai_linux import supervisor, worker_adapter
    from local_ai_linux.protocol import Op, SECURITY

    # Exercise the worker up to the hard stop without contacting Docker or CUDA.
    idle_checks = []

    def idle():
        idle_checks.append(True)
        if len(idle_checks) == 2 and evidence == "ollama_reloaded":
            raise gpu_module.GenerationError(503, "Busy")

    monkeypatch.setattr(gpu_module, "require_visual_gpu_idle", idle)
    monkeypatch.setattr(supervisor.Path, "home", lambda: tmp_path)
    preflight = SimpleNamespace(assert_authorized=lambda: None, check_target=lambda _: None, daemon_id="test")
    model = tmp_path / (gpu_module.STAGING_PREFIX + "test") / "bundle"
    adapter = gpu_module.GpuTestContainerAdapter(
        REAL_CONTAINER_CANDIDATE, uuid4(), checked_review(), preflight, None, tmp_path / "unused", tmp_path, model,
        monotonic() + 60,
    )
    operations, checks, cleanup = [], [], []
    nonce = uuid4()
    memory, pids, cpu, scratch = supervisor.GPU_LIMITS
    board = uuid4()
    device = dict(DeviceIDs=[f"GPU-{board}"], Capabilities=[["gpu"]], Count=0, Driver="", Options={})
    host = dict(
        Mounts=[dict(Source=str(model), Target="/model", Type="bind", ReadOnly=True)],
        DeviceRequests=[device], Devices=[], NetworkMode="none", ReadonlyRootfs=True, Privileged=False,
        CapAdd=[], Binds=[], VolumesFrom=[], PidMode="", PortBindings={}, PublishAllPorts=False,
        IpcMode="private", CgroupnsMode="private", AutoRemove=False, RestartPolicy={"Name": "no"},
        LogConfig={"Type": "none"}, CapDrop=["ALL"], SecurityOpt=["no-new-privileges=true", "seccomp=builtin"],
        Memory=memory, MemorySwap=memory, NanoCpus=cpu * 10**9, PidsLimit=pids, ShmSize=supervisor.SHM_LIMIT,
        Tmpfs={"/scratch": supervisor._scratch(scratch)},
        Ulimits=[dict(Name=k, Soft=v, Hard=v) for k, v in (("core", 0), ("nofile", 256), ("fsize", 67108864))],
    )
    spec = dict(
        Name="/" + adapter._name(nonce), Image=adapter.profile.image, HostConfig=host,
        NetworkSettings={"Networks": {"none": {}}}, State={"Running": False},
        Mounts=[dict(Type="bind", Destination="/model", RW=False, Propagation="rprivate")],
        Config=dict(Labels={supervisor.LABEL + "nonce": nonce.hex}, Image=adapter.profile.image, Cmd=["gpu"],
                    Entrypoint=supervisor.ENTRYPOINT, User="65532:65532", OpenStdin=True, Tty=False),
    )
    assert supervisor._spec_valid(spec, adapter.profile.image, nonce.hex, "gpu", model, False, board)
    if evidence == "device":
        device["DeviceIDs"] = ["0"]
    elif evidence == "options":
        device["Options"] = {"unexpected": "true"}
    elif evidence == "count":
        device["Count"] = -1
    elif evidence == "network":
        host["NetworkMode"] = "bridge"
    elif evidence == "mount":
        spec["Mounts"][0]["RW"] = True
    elif evidence == "seccomp":
        host["SecurityOpt"].pop()
    elif evidence == "privileged":
        host["Privileged"] = True

    post_probe = evidence in ("running_mapping", "host_change", "ollama_reloaded")

    def recheck(self):
        checks.append(True)
        if len(checks) == 2 and evidence == "host_change":
            return uuid4()
        if len(checks) == 2 and not post_probe:
            raise ValueError("Signed host changed during startup")
        return board

    def exchange(operation, *args, **kwargs):
        operations.append(operation)
        assert operation in (Op.HELLO, Op.PROBE)
        if operation == Op.PROBE:
            spec["State"]["Running"] = True
            if evidence == "running_mapping":
                device["DeviceIDs"] = [f"GPU-{uuid4()}"]
            return SECURITY.pack(3, 0, 7) if post_probe else SECURITY.pack(*evidence)
        return b""

    def create(*args):
        assert args[-1] == board
        return "1" * 64

    @contextmanager
    def transport(self):
        process = SimpleNamespace(poll=lambda: 0, wait=lambda timeout: 0, stdin=BytesIO(), stdout=BytesIO())
        yield SimpleNamespace(
            daemon_id="test", apparmor=False, confirm_daemon=lambda: None, verify_image=lambda *args: None,
            create=create, attach=lambda _: process, reap=lambda *_: (0, False),
            inspect=lambda _: spec,
        )

    monkeypatch.setattr(type(adapter), "_docker", transport)
    monkeypatch.setattr(type(adapter), "_assert_review", recheck)
    monkeypatch.setattr(worker_adapter, "Client", lambda _: SimpleNamespace(exchange=exchange))
    with pytest.raises(LocalImageFailed):
        adapter.generate(PhotoRequest(FIRST_PHOTO, 1), nonce, monotonic() + 60, lambda: True,
                         lambda *a, **kw: None, cleanup.append)
    if evidence == "ollama_reloaded":
        assert len(idle_checks) == 2
    assert operations == ([Op.HELLO, Op.PROBE] if post_probe or isinstance(evidence, tuple) else [])
    assert len(checks) == (2 if post_probe or evidence == (3, 0, 7) else 1)
    assert cleanup == ["stopping", "stopped"] and not adapter.pending


def test_offline_candidate_matches_pinned_scan_and_preserves_cuda_payload(gpu_module):
    from local_ai_linux.audit_layers import PINS

    root = Path(__file__).resolve().parents[2] / "local_ai_linux"
    prior, candidate = [json.loads((root / f"stage4b{stage}-scan.json").read_bytes()) for stage in (2, 3)]
    for scan in (prior, candidate):
        assert PINS[scan["manifest"]] == (scan["config"], len(scan["layers"]), scan["image"])
    assert candidate["image"] == SCANNED_PARENT.image != prior["image"]
    assert SCANNED_PARENT.digest == "b7bf508b9a07f130cb33705c03559faecd95443ee3a3e58f0eaa4daa32a7f9c1"
    assert REAL_CONTAINER_CANDIDATE.image != SCANNED_PARENT.image
    assert REAL_CONTAINER_CANDIDATE.digest == "0a708767a9df7e8f17bd8c3cf9928865b5cbb2a7a1c2927664ae75f06ed98e79"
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
    board = uuid4()
    monkeypatch.setattr(gpu_module.GpuTestContainerAdapter, "_assert_review", lambda _: board)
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
    def busy():
        raise gpu_module.GenerationError(503, "busy")

    monkeypatch.setattr(gpu_module, "require_visual_gpu_idle", busy)
    with pytest.raises(supervisor.SandboxError, match="unload"), adapter._execution(docker, nonce):
        pytest.fail("A resident LLM must prevent visual launch")
    assert not adapter.pending
    monkeypatch.setattr(gpu_module, "require_visual_gpu_idle", lambda: None)
    with adapter._execution(docker, nonce) as (_, confirmed, selected):
        assert selected == board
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
    unsupported, original = create_plan(client)
    assert queue(client, unsupported, original).status_code == 422
    path, options = create_plan(client, offer_summary="Cappuccino")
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
        assert isinstance(_request, PhotoRequest) and _request.subject == FIRST_PHOTO
        enter_container(launching)
        assert active()
        if result == "stale_fence":
            with test_engine.begin() as db:
                db.execute(jobs.update().where(jobs.c.id == job).values(fence=uuid4()))
        cleanup("stopping")
        cleanup("stopped")
        if result == "checker_rejection":
            raise LocalImageFailed
        return BackgroundFrame(bytes(range(256)) * (RGB_BYTES // 256))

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
    path, options = create_plan(client, offer_summary="Cappuccino")
    localized = client.post(path + "-plans", json={"arabic_copy": {
        "headline": "قهوة في المخبز", "description": "تعالى جرّب القهوة في Demo Bakery.",
    }})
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
