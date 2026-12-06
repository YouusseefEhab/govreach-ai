from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from threading import Event
from uuid import UUID, uuid4

from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from fastapi.testclient import TestClient
from PIL import Image
import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import Base
from app.creative_media import DemoImageProvider, InvalidImage, normalize, synthetic_upload
from app.creative_storage import LocalAssetStore, StorageError
from app.main import app
from app.models import AuthSession, Campaign, Membership, SecurityAuditEvent
from app.models.creative import jobs, objects, plans, reservations, variants
from app.services import auth, creative
from scripts.creative_manifest import build_manifest, orphaned_keys, verify_manifest
from scripts.diagnostic_auth import DIAGNOSTIC_ORIGIN


FIXTURES = Path(__file__).resolve().parents[1] / "app" / "creative_fixtures"
MARKETING = {
    "campaign_type": "marketing", "title": "Synthetic bakery", "objective": "Invite customers to visit",
    "business_name": "Demo Bakery", "offer_summary": "Made for weekend pickup",
    "target_audience": "Local families", "language": "both", "brief": "Use a simple layout",
}


@pytest.fixture
def test_engine(request):
    fixture = "postgres_migration_db" if request.config.getoption("--postgres-integration") else "migration_db"
    config, engine = request.getfixturevalue(fixture)
    command.upgrade(config, "b7e4c92af016")
    with Session(engine) as db, db.begin():
        db.add_all(Campaign(title=f"Legacy quarantine {number}", objective="Unassigned") for number in range(3))
    command.upgrade(config, "head")
    with engine.connect() as connection:
        assert compare_metadata(MigrationContext.configure(connection), Base.metadata) == []
        assert connection.scalars(select(Campaign.business_id).where(Campaign.title.like("Legacy quarantine %"))).all() == [
            None, None, None,
        ]
    return engine


@pytest.fixture
def store(tmp_path, monkeypatch):
    root = tmp_path / "media"
    root.mkdir(mode=0o700)
    monkeypatch.setattr(settings, "creative_demo_enabled", True)
    monkeypatch.setattr(settings, "creative_storage_root", root)
    return LocalAssetStore(root)


def create_plan(client):
    campaign = client.post("/api/v1/campaigns", json=MARKETING)
    assert campaign.status_code == 201, campaign.text
    path = f"/api/v1/campaigns/{campaign.json()['id']}/creative"
    saved = client.post(path + "-plans", json={"theme": "blue"})
    assert saved.status_code == 201, saved.text
    return path, {"plan_id": saved.json()["id"], "ratio": "1:1", "locale": "en"}


def queue(client, path, options, key=None):
    return client.post(path + "-jobs", json=options, headers={"Idempotency-Key": str(key or uuid4())})


def assert_empty(engine):
    with engine.connect() as connection:
        assert connection.execute(select(variants)).first() is None


def test_private_upload_generation_preview_review_and_deletion(client, test_engine, store):
    path, options = create_plan(client)
    upload = client.post(path + "-uploads", content=(FIXTURES / "demo.jpg").read_bytes(),
                         headers={"Content-Type": "image/jpeg"})
    assert upload.status_code == 201, upload.text
    key = uuid4()
    options["input_asset_id"] = upload.json()["id"]
    created = queue(client, path, options, key)
    assert created.status_code == 202, created.text
    assert queue(client, path, options, key).json()["id"] == created.json()["id"]
    assert queue(client, path, {**options, "ratio": "16:9"}, key).status_code == 409
    assert creative.process_one(test_engine, store)
    [variant] = client.get(path + "-variants").json()
    assert variant["review_status"] == "draft"
    media = f"/api/v1/businesses/{client.headers['X-Business-ID']}/creative-assets/{variant['asset_id']}/media"
    preview = client.get(media)
    assert preview.status_code == 200
    assert preview.headers["cache-control"] == "no-store"
    assert preview.headers["x-content-type-options"] == "nosniff"
    assert preview.headers["content-type"] == "image/png"
    assert client.head(media, headers={"If-None-Match": "*"}).status_code == 200
    with TestClient(app, base_url=DIAGNOSTIC_ORIGIN) as anonymous:
        assert anonymous.get(media).status_code == 401
    review = path + f"-variants/{variant['id']}/review"
    assert client.patch(review, json={"decision": "approved", "expected_version": 0}).status_code == 200
    assert client.patch(review, json={"decision": "rejected", "expected_version": 0}).status_code == 409
    assert client.patch(review, json={"decision": "approved", "expected_version": 1},
                        headers={"Origin": "https://foreign.example.test"}).status_code == 403
    with test_engine.begin() as connection:
        connection.execute(Membership.__table__.update().values(role="viewer"))
    assert client.get(media).status_code == 200
    assert client.patch(review, json={"decision": "rejected", "expected_version": 1}).status_code == 403
    with test_engine.begin() as connection:
        connection.execute(Membership.__table__.update().values(role="owner"))
    other = client.post("/api/v1/businesses", json={"display_name": "Other workspace"}).json()["id"]
    foreign_media = media.replace(client.headers["X-Business-ID"], other)
    assert client.get(foreign_media).status_code == 404
    assert client.get(path + "-assets", headers={"X-Business-ID": other}).status_code == 404
    assert client.get("/api/v1/campaigns/1/creative-plans").status_code == 404
    assert client.delete(path.removesuffix("/creative")).status_code == 204
    assert client.get(media).status_code == 404
    assert creative.cleanup_one(test_engine, store) and creative.cleanup_one(test_engine, store)
    assert not list(store.root.iterdir())
    with Session(test_engine) as db:
        assert db.scalars(select(reservations.c.job_id)).one() == UUID(created.json()["id"])
        assert "creative_approved" in db.scalars(select(SecurityAuditEvent.action)).all()


@pytest.mark.parametrize("revoke", ["session", "role", "cancel", "delete"])
def test_change_during_render_cannot_publish(client, test_engine, store, revoke):
    path, options = create_plan(client)
    response = queue(client, path, options)
    ident = response.json()["id"]

    def render(*args):
        if revoke == "session":
            with test_engine.begin() as connection:
                connection.execute(AuthSession.__table__.update().values(revoked_at=auth.utc_now()))
        elif revoke == "role":
            with test_engine.begin() as connection:
                connection.execute(Membership.__table__.update().values(role="viewer"))
            result = client.patch(path + f"-variants/{uuid4()}/review", json={"decision": "approved", "expected_version": 0})
            assert result.status_code == 403
        elif revoke == "cancel":
            assert client.post(path + f"-jobs/{ident}/cancel").status_code == 200
        else:
            assert client.delete(path.removesuffix("/creative")).status_code == 204
        return DemoImageProvider().render(*args)

    assert creative.process_one(test_engine, store, render)
    assert_empty(test_engine)
    with test_engine.connect() as connection:
        assert connection.scalar(select(reservations.c.released_at)) is not None
    assert creative.cleanup_one(test_engine, store)


def test_confirmed_invalid_output_can_be_retried(client, test_engine, store):
    path, options = create_plan(client)
    initial = queue(client, path, options).json()
    assert creative.process_one(test_engine, store, render=lambda *_: b"invalid output")
    job_path = path + f"-jobs/{initial['id']}"
    assert client.get(job_path).json()["state"] == "failed"
    assert_empty(test_engine)
    headers = {"Idempotency-Key": str(uuid4())}
    retried = client.post(job_path + "/retry", headers=headers)
    assert retried.status_code == 202
    assert retried.json()["id"] != initial["id"]
    assert client.post(job_path + "/retry", headers=headers).json()["id"] == retried.json()["id"]
    assert creative.process_one(test_engine, store)
    assert len(client.get(path + "-variants").json()) == 1


class WorkerStopped(BaseException):
    pass


@pytest.mark.parametrize("stage", ["claimed", "before_render", "during_render", "during_storage", "promoted", "before_commit"])
def test_interrupted_execution_is_fenced(client, test_engine, store, stage):
    path, options = create_plan(client)
    ident = queue(client, path, options).json()["id"]

    def stop(checkpoint):
        if checkpoint == stage:
            raise WorkerStopped

    def render(*args):
        stop("during_render")
        return DemoImageProvider().render(*args)

    class PartlyWrittenStore(LocalAssetStore):
        def put(self, key, data):
            self._path(key, ".stage").write_bytes(data[:32])
            raise WorkerStopped

    active_store = PartlyWrittenStore(store.root) if stage == "during_storage" else store
    with pytest.raises(WorkerStopped):
        creative.process_one(test_engine, active_store, render, checkpoint=stop)
    assert_empty(test_engine)
    with test_engine.begin() as connection:
        connection.execute(jobs.update().values(lease_until=auth.utc_now()-timedelta(seconds=1)))
    assert not creative.process_one(test_engine, store)
    record = client.get(path + f"-jobs/{ident}").json()
    assert record["state"] == ("failed" if stage == "claimed" else "ambiguous")
    if stage != "claimed":
        assert client.post(path + f"-jobs/{ident}/retry", headers={"Idempotency-Key": str(uuid4())}).status_code == 409
        with test_engine.connect() as connection:
            slot = connection.execute(select(reservations.c.slot_at, reservations.c.released_at)).one()
            assert slot.slot_at is not None and slot.released_at is None
    assert_empty(test_engine)


def test_tenant_fk_and_competing_postgres_admissions(client, test_engine, store, monkeypatch):
    first, spec_a = create_plan(client)
    second, spec_b = create_plan(client)
    assert queue(client, second, spec_a).status_code == 404
    plan_id = UUID(spec_a["plan_id"])
    assert queue(client, first, spec_a).status_code == 202
    with pytest.raises(IntegrityError), test_engine.begin() as connection:
        connection.execute(jobs.update().where(jobs.c.plan_id == plan_id).values(plan_id=UUID(spec_b["plan_id"])))
    if test_engine.dialect.name != "postgresql":
        return
    key = uuid4()
    # Separate HTTP sessions and connections contend for one idempotency record.
    with ThreadPoolExecutor(max_workers=2) as threads:
        results = [threads.submit(queue, client, second, spec_b, key) for _ in range(2)]
        responses = [item.result(timeout=6) for item in results]
    assert [item.status_code for item in responses] == [202, 202]
    assert responses[0].json()["id"] == responses[1].json()["id"]
    ready, release = Event(), Event()

    def hold(*args):
        ready.set()
        assert release.wait(10)
        return DemoImageProvider().render(*args)

    with ThreadPoolExecutor(max_workers=1) as threads:
        running = threads.submit(creative.process_one, test_engine, store, hold)
        try:
            assert ready.wait(8)
            assert not creative.process_one(test_engine, store)
            with test_engine.connect() as connection:
                assert len(connection.execute(select(reservations)).all()) == 2
        finally:
            release.set()
        assert running.result(timeout=8)
    assert creative.process_one(test_engine, store)


@pytest.mark.parametrize("scope", ["user_daily", "business_daily", "global_daily"])
def test_each_daily_limit_serializes_admission(client, test_engine, store, monkeypatch, scope):
    monkeypatch.setattr(settings, "creative_limits", settings.creative_limits.model_copy(update={scope: 1}))
    first, spec_a = create_plan(client)
    second, spec_b = create_plan(client)
    if test_engine.dialect.name == "postgresql":
        with ThreadPoolExecutor(max_workers=2) as threads:
            requests = [threads.submit(queue, client, path, spec) for path, spec in ((first, spec_a), (second, spec_b))]
            responses = [request.result(timeout=6) for request in requests]
    else:
        responses = [queue(client, first, spec_a), queue(client, second, spec_b)]
    assert sorted(response.status_code for response in responses) == [202, 429]
    with test_engine.connect() as connection:
        assert len(connection.execute(select(reservations)).all()) == 1


@pytest.mark.parametrize("locale,ratio", [("en", "1:1"), ("ar-EG", "9:16"), ("en", "16:9")])
def test_deterministic_image_dimensions_and_bidi(locale, ratio):
    snapshot = {"theme": "amber", "business_name": "Demo Bakery مخبز", "offer": "Pickup this weekend"}
    provider = DemoImageProvider()
    first = provider.render(snapshot, locale, ratio, None)
    assert first == provider.render(snapshot, locale, ratio, None)
    with Image.open(BytesIO(first)) as image:
        assert image.width * int(ratio.split(":")[1]) == image.height * int(ratio.split(":")[0])


def test_signature_payload_bounds_metadata_and_storage_manifest(tmp_path):
    source = (FIXTURES / "demo.jpg").read_bytes()
    with Image.open(BytesIO(source)) as original:
        assert original.getexif()
    data, width, height = synthetic_upload(source, "image/jpeg")
    with Image.open(BytesIO(data)) as normalized:
        assert not normalized.getexif()
        assert not normalized.info
        assert normalized.size == (width, height)
    for payload, mime in ((source, "image/png"), (source[:40], "image/jpeg"), (b"x" * (10 * 1024 * 1024 + 1), "image/png")):
        with pytest.raises(InvalidImage):
            synthetic_upload(payload, mime)
    large = BytesIO()
    Image.new("RGB", (4097, 1)).save(large, "PNG")
    with pytest.raises(InvalidImage):
        normalize(large.getvalue(), "image/png")
    root = tmp_path / "storage"
    root.mkdir(mode=0o700)
    store = LocalAssetStore(root)
    key = uuid4()
    digest, size = store.put(key, data)
    rows = [(key, digest, size)]
    manifest = build_manifest(rows, store)
    assert manifest == [{"id": str(key), "sha256": sha256(data).hexdigest(), "bytes": len(data)}]
    verify_manifest(rows, store, manifest)
    assert orphaned_keys(store, [key]) == set()
    assert orphaned_keys(store, []) == {key}
    with pytest.raises(StorageError):
        store.put(key, data)
    store.delete(key)
    store.delete(key)
    with pytest.raises(StorageError):
        verify_manifest(rows, store, manifest)
    with pytest.raises(StorageError):
        store.read("../outside", digest, size)


def test_storage_rejects_linked_roots_and_objects(tmp_path):
    import os

    actual = tmp_path / "outside"
    actual.mkdir(mode=0o700)
    if os.name == "nt":
        import _winapi

        linked = tmp_path / "linked"
        _winapi.CreateJunction(str(actual), str(linked))
    else:
        linked = tmp_path / "linked"
        linked.symlink_to(actual, target_is_directory=True)
    with pytest.raises(StorageError):
        LocalAssetStore(linked)
    root = tmp_path / "storage"
    root.mkdir(mode=0o700)
    store = LocalAssetStore(root)
    key = uuid4()
    object_path = root / f"{key.hex}.png"
    if os.name == "nt":
        _winapi.CreateJunction(str(actual), str(object_path))
    else:
        object_path.symlink_to(actual, target_is_directory=True)
    with pytest.raises(StorageError):
        store.read(key, "0" * 64, 1)
    with pytest.raises(StorageError):
        store.delete(key)
    assert actual.is_dir()
