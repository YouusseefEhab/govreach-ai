from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
import os
from pathlib import Path
import subprocess
import sys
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
from app.creative_background import BackgroundFrame, RGB_BYTES
from app.creative_container_profile import ATTEMPT_SECONDS, ContainerProfile
from app.creative_local_image import LocalImageCanceled, LocalImageFailed, LocalImageUnavailable, LocalImageUncertain, profile_digest
from app.creative_media import DemoImageProvider, InvalidImage, normalize, synthetic_upload, visual
from app.creative_storage import LocalAssetStore, StorageError
from app.creative_video import Video, VideoExecutionUncertain
from app.main import app
from app.models import AuthSession, Campaign, Membership, SecurityAuditEvent
from app.models.creative import assets, container_attempts, job_inputs, jobs, objects, plans, reservations, reviews, revision_links, variants
from app.services import auth, creative
from scripts.creative_manifest import build_manifest, orphaned_keys, verify_manifest
from scripts.diagnostic_auth import DIAGNOSTIC_ORIGIN, owner_client


FIXTURES = Path(__file__).resolve().parents[1] / "app" / "creative_fixtures"
MARKETING = {
    "campaign_type": "marketing", "title": "Synthetic bakery", "objective": "Invite customers to visit",
    "business_name": "Demo Bakery", "offer_summary": "Made for weekend pickup",
    "target_audience": "Local families", "language": "both", "brief": "Use a simple layout",
}
ARABIC_COPY = {"headline": "معجنات Cairo 24", "description": "استلم علبة المعجنات (الجمعة)، الساعة ١٢!"}


@pytest.fixture
def test_engine(request):
    if request.node.get_closest_marker("stage3e_hardware") and not request.config.getoption("--postgres-integration"):
        pytest.fail("Explicit disposable PostgreSQL is required before Stage 3E fixtures")
    fixture = "postgres_migration_db" if request.config.getoption("--postgres-integration") else "migration_db"
    config, engine = request.getfixturevalue(fixture)
    preflight = config.attributes.get("stage3e_preflight")

    def upgrade(revision):
        if preflight is None:
            command.upgrade(config, revision)
            return
        preflight.check_target(engine.url)
        with engine.begin() as connection:
            config.attributes["connection"] = connection
            try:
                command.upgrade(config, revision)
            finally:
                config.attributes.pop("connection")

    upgrade("b7e4c92af016")
    with Session(engine) as db, db.begin():
        db.add_all(Campaign(title=f"Legacy quarantine {number}", objective="Unassigned") for number in range(3))
    target = getattr(request, "param", "head")
    upgrade(target)
    with engine.connect() as connection:
        if target == "head":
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


def create_plan(client, **changes):
    campaign = client.post("/api/v1/campaigns", json={**MARKETING, **changes})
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


@pytest.fixture
def video_plan(client, store, monkeypatch):
    monkeypatch.setattr(settings, "creative_video_enabled", True)
    path, english = create_plan(client)
    saved = client.post(path + "-plans", json={"arabic_copy": ARABIC_COPY})
    assert saved.status_code == 201
    return path, {**english, "plan_id": saved.json()["id"], "locale": "ar-EG", "ratio": "9:16", "duration_seconds": 6}


class FixtureVideo:
    data = b"\x00\x00\x00\x18ftyp" + b"synthetic storage fixture"

    def render(self, frames, ratio, seconds, job_id):
        assert ratio == "9:16" and seconds == 6
        assert all(frame.startswith(b"\x89PNG") for frame in frames) and frames[0] != frames[1]
        return Video(self.data, 396, 704, 6000, 15, "h264")


@pytest.mark.parametrize("test_engine", ["2ce1d2470fb9"], indirect=True)
def test_review_history_migrates_the_last_decision_without_changing_approved_media(request, client, test_engine, store):
    path, options = create_plan(client)
    # Populate the historical schema without running the current worker against it.
    with test_engine.begin() as connection:
        plan = connection.execute(select(plans).where(plans.c.id == UUID(options["plan_id"]))).mappings().one()
        scope = {"business_id": plan["business_id"], "campaign_id": plan["campaign_id"]}
        actor, at = plan["author_id"], auth.utc_now()
        job, blob, asset, ident = (uuid4() for _ in range(4))
        digest, size = store.put(blob, DemoImageProvider().render(plan["snapshot"], "en", "1:1", None))
        connection.execute(jobs.insert().values(**scope, id=job, plan_id=plan["id"], actor_id=actor, idempotency_key=uuid4(),
                                               request_hash="0" * 64, locale="en", ratio="1:1", state="completed",
                                               attempt=1, created_at=at, finished_at=at))
        connection.execute(reservations.insert().values(**scope, id=uuid4(), job_id=job, actor_id=actor, utc_day=at.date(),
                                                       work_units=1, slot_at=at, released_at=at))
        connection.execute(objects.insert().values(**scope, id=blob, job_id=job, state="sealed", digest=digest, size=size, created_at=at))
        connection.execute(assets.insert().values(**scope, id=asset, object_id=blob, kind="generated", mime_type="image/png",
                                                 width=720, height=720, created_at=at))
        connection.execute(variants.insert().values(**scope, id=ident, job_id=job, asset_id=asset, created_at=at,
                                                   review_status="approved", review_version=4, reviewed_by=actor, reviewed_at=at))
    fixture = "postgres_migration_db" if request.config.getoption("--postgres-integration") else "migration_db"
    config, _ = request.getfixturevalue(fixture)
    command.upgrade(config, "head")
    with test_engine.connect() as connection:
        assert compare_metadata(MigrationContext.configure(connection), Base.metadata) == []
        assert connection.scalar(select(objects.c.digest)) == digest
        assert connection.execute(select(reservations.c.local_image_profile_digest)).one() == (None,)
    base = f"{path}-variants/{ident}"
    assert client.get(base).json()["review_status"] == "approved"
    [event] = client.get(base + "/history").json()
    assert (event["version"], event["decision"], event["actor_id"], event["historical"]) == (4, "approved", str(actor), True)
    [retained] = client.get(path + "-variants").json()
    assert retained["plan_revision"] == 1 and retained["media_available"]
    asset_url = f"/api/v1/businesses/{client.headers['X-Business-ID']}/creative-assets/{retained['asset_id']}/media"
    png = client.get(asset_url)
    assert png.status_code == 200 and png.headers["content-type"] == "image/png"
    assert png.content.startswith(b"\x89PNG\r\n\x1a\n") and sha256(png.content).hexdigest() == digest
    assert client.head(asset_url).headers["content-length"] == str(len(png.content))


def test_owner_revision_creates_a_new_version_and_scoped_comparison(client, test_engine, store):
    path, options = create_plan(client)
    scope_business = client.headers["X-Business-ID"]
    assert queue(client, path, options).status_code == 202
    assert creative.process_one(test_engine, store)
    [original] = client.get(path + "-variants").json()
    base = path + f"-variants/{original['id']}"
    media = f"/api/v1/businesses/{scope_business}/creative-assets/{original['asset_id']}/media"
    before = client.get(media).content
    assert client.patch(base + "/review", json={"decision": "approved", "expected_version": 0}).status_code == 200
    req = {"decision": "changes_requested", "expected_version": 1, "reason": "  استخدم لقطة Cairo 24 أوضح. "}
    for bad in ({**req, "reason": "  "}, {**req, "reason": "A" * 501}, {**req, "reason": "Bearer " + "demo1" * 5}):
        result = client.patch(base + "/review", json=bad)
        assert result.status_code == 422
        if bad["reason"].startswith("Bearer"):
            assert bad["reason"] not in result.text
    assert client.patch(base + "/review", json=req, headers={"X-CSRF-Token": "invalid"}).status_code == 403
    with test_engine.begin() as connection:
        connection.execute(Membership.__table__.update().values(role="editor"))
    assert client.patch(base + "/review", json=req).status_code == 403
    with test_engine.begin() as connection:
        connection.execute(Membership.__table__.update().values(role="owner"))

    accepted = client.patch(base + "/review", json=req)
    assert (accepted.status_code, accepted.json()["review_status"], accepted.json()["review_version"]) == (200, "approved", 2)
    assert client.patch(base + "/review", json=req).status_code == 409
    assert client.patch(base + "/review", json={"decision": "rejected", "expected_version": 2}).status_code == 409
    request, approval = client.get(base + "/history").json()
    assert request["reason"] == req["reason"].strip()
    assert (request["decision"], approval["decision"]) == ("changes_requested", "approved")
    assert request["actor_id"] == approval["actor_id"] and request["created_at"] >= approval["created_at"]
    assert client.get(base + "/history", params={"before_version": 2, "limit": 1}).json() == [approval]
    assert queue(client, path, {**options, "revision_request_id": approval["id"]}).status_code == 422
    assert queue(client, path, {**options, "revision_request_id": uuid4().hex}).status_code == 404

    second_plan = client.post(path + "-plans", json={"theme": "amber", "arabic_copy": ARABIC_COPY}).json()
    revised = {"plan_id": second_plan["id"], "ratio": "16:9", "locale": "ar-EG", "revision_request_id": request["id"]}
    key = uuid4()
    admitted = queue(client, path, revised, key)
    assert admitted.status_code == 202
    assert queue(client, path, revised, key).json() == admitted.json()
    assert creative.process_one(test_engine, store)
    new, old = client.get(path + "-variants").json()
    assert (new["review_status"], old["review_status"]) == ("draft", "approved")
    assert new["source_variant_id"] == old["id"] and new["revision_request_id"] == request["id"]
    assert client.get(media).content == before
    params = {"left": old["id"], "right": new["id"]}
    comparison = client.get(path + "-compare", params=params)
    assert comparison.status_code == 200
    assert comparison.headers["cache-control"] == "no-store"
    assert (comparison.json()["left"]["plan_revision"], comparison.json()["right"]["plan_revision"]) == (1, 2)
    assert {"locale", "ratio", "plan_revision", "review_status", "rendered_media"} <= set(comparison.json()["changes"])
    assert "digest" not in comparison.text and "objective" not in comparison.text
    other_campaign, other_options = create_plan(client)
    assert queue(client, other_campaign, {**other_options, "revision_request_id": request["id"]}).status_code == 404
    assert client.get(other_campaign + "-compare", params=params).status_code == 404
    other_business = client.post("/api/v1/businesses", json={"display_name": "Other workspace"}).json()["id"]
    other_headers = {"X-Business-ID": other_business}
    assert client.get(path + "-compare", params=params, headers=other_headers).status_code == 404
    assert client.get(base + "/history", headers=other_headers).status_code == 404
    new_route = f"{path}-variants/{new['id']}"
    assert client.patch(new_route + "/review", json={"decision": "rejected", "expected_version": 0}).json()["review_status"] == "rejected"
    assert client.get(new_route + "/history").json()[0]["decision"] == "rejected"
    assert client.get(base).json()["review_status"] == "approved"
    with test_engine.connect() as connection:
        assert connection.scalar(select(revision_links.c.review_id)) == UUID(request["id"])
        assert len(connection.execute(select(reviews)).all()) == 3
        assert "creative_changes_requested" in connection.scalars(select(SecurityAuditEvent.action)).all()
    assert client.delete(path.removesuffix("/creative")).status_code == 204
    with test_engine.connect() as connection:
        assert connection.execute(select(reviews)).first() is None
        assert connection.execute(select(revision_links)).first() is None


def test_two_owner_review_writes_with_same_version_have_one_winner(client, test_engine, store):
    path, options = create_plan(client)
    assert queue(client, path, options).status_code == 202
    assert creative.process_one(test_engine, store)
    [variant] = client.get(path + "-variants").json()
    route = f"{path}-variants/{variant['id']}"
    payload = {"decision": "changes_requested", "expected_version": 0, "reason": "Show the box from the front."}
    if test_engine.dialect.name == "postgresql":
        with ThreadPoolExecutor(max_workers=2) as threads:
            submitted = [threads.submit(client.patch, route + "/review", json=payload) for _ in range(2)]
            responses = [future.result(timeout=8) for future in submitted]
    else:
        responses = [client.patch(route + "/review", json=payload) for _ in range(2)]
    assert sorted(response.status_code for response in responses) == [200, 409]
    assert len(client.get(route + "/history").json()) == 1


def test_video_private_ranges_review_and_digest_restore(client, test_engine, store, video_plan, tmp_path, monkeypatch):
    path, options = video_plan
    denied = queue(client, path, {**options, "locale": "en"})
    assert denied.status_code == 422
    upload = client.post(path + "-uploads", content=(FIXTURES / "demo.png").read_bytes(),
                         headers={"Content-Type": "image/png"})
    assert upload.status_code == 201
    options["input_asset_id"] = upload.json()["id"]
    key = uuid4()
    queued = queue(client, path, options, key)
    assert queued.status_code == 202 and queued.json()["duration_seconds"] == 6
    assert queue(client, path, options, key).json() == queued.json()
    assert queue(client, path, {**options, "duration_seconds": 7}, key).status_code == 409
    with test_engine.connect() as connection:
        digest = connection.scalar(select(job_inputs.c.asset_digest))
        assert digest == connection.scalar(select(objects.c.digest))
        assert connection.scalar(select(reservations.c.work_units)) == 6

    fake = FixtureVideo()
    assert creative.process_one(test_engine, store, video_provider=fake)
    [variant] = client.get(path + "-variants").json()
    assert variant["plan_revision"] == 2 and variant["media_available"]
    detail = client.get(f"{path}-variants/{variant['id']}").json()
    assert [(scene["number"], scene["start_ms"], scene["duration_ms"]) for scene in detail["scenes"]] == [(1, 0, 3000), (2, 3000, 3000)]
    assert all((scene["headline"], scene["caption"]) == (ARABIC_COPY["headline"], ARABIC_COPY["description"])
               for scene in detail["scenes"])
    assert detail["scenes"][0]["reference_asset_id"] is None
    assert detail["scenes"][1]["reference_asset_id"] == upload.json()["id"] and detail["scenes"][1]["reference_available"]
    metadata = next(asset for asset in client.get(path + "-assets").json() if asset["id"] == variant["asset_id"])
    assert (metadata["mime_type"], metadata["duration_ms"], metadata["width"], metadata["height"],
            metadata["fps"], metadata["codec"], metadata["video_reference"]) == ("video/mp4", 6000, 396, 704, 15, "h264", False)
    original = client.headers["X-Business-ID"]
    preview = f"/api/v1/businesses/{original}/creative-assets/{variant['asset_id']}/media"
    head = client.head(preview)
    assert head.status_code == 200 and head.content == b""
    assert head.headers["content-type"] == "video/mp4"
    assert int(head.headers["content-length"]) == len(fake.data)
    for requested, expected in (("bytes=0-7", fake.data[:8]), ("bytes=8-", fake.data[8:]), ("bytes=-4", fake.data[-4:])):
        partial = client.get(preview, headers={"Range": requested})
        assert partial.status_code == 206 and partial.content == expected
        assert partial.headers["accept-ranges"] == "bytes"
        assert partial.headers["cache-control"] == "no-store"
        assert partial.headers["x-content-type-options"] == "nosniff"
        assert partial.headers["cross-origin-resource-policy"] == "same-origin"
    for invalid in ("bytes=99-", "bytes=0-2,4-8", "bytes=-0", "bytes=2-1", "bytes=-"):
        response = client.get(preview, headers={"Range": invalid})
        assert response.status_code == 416
        assert response.headers["content-range"] == f"bytes */{len(fake.data)}"
    other = client.post("/api/v1/businesses", json={"display_name": "Other synthetic team"}).json()["id"]
    assert client.get(preview.replace(original, other), headers={"Range": "bytes=0-7"}).status_code == 404
    with TestClient(app, base_url=DIAGNOSTIC_ORIGIN) as anonymous:
        assert anonymous.get(preview, headers={"Range": "bytes=0-7"}).status_code == 401
    review = path + f"-variants/{variant['id']}/review"
    assert client.patch(review, json={"decision": "approved", "expected_version": 0},
                        headers={"Origin": "https://foreign.example.test"}).status_code == 403
    assert client.patch(review, json={"decision": "approved", "expected_version": 0}).status_code == 200
    assert client.patch(review, json={"decision": "rejected", "expected_version": 0}).status_code == 409
    assert client.get(preview).content == fake.data

    with test_engine.connect() as connection:
        rows = connection.execute(select(objects.c.id, objects.c.digest, objects.c.size)
                                  .where(objects.c.state == "sealed")).all()
    manifest = build_manifest(rows, store)
    assert sum(entry.get("mime_type") == "video/mp4" for entry in manifest) == 1
    restored_root = tmp_path / "restored"
    restored_root.mkdir(mode=0o700)
    restored = LocalAssetStore(restored_root)
    for ident, digest, size in rows:
        restored.put(ident, store.read(ident, digest, size))
    verify_manifest(rows, restored, manifest)
    video_entry = next(entry for entry in manifest if entry.get("mime_type") == "video/mp4")
    assert (store.root / f"{UUID(video_entry['id']).hex}.png").read_bytes() == fake.data
    restored._path(UUID(video_entry["id"]), ".png").write_bytes(b"damaged video")
    with pytest.raises(StorageError):
        verify_manifest(rows, restored, manifest)
    with test_engine.begin() as connection:
        connection.execute(objects.update().where(objects.c.id == UUID(video_entry["id"])).values(state="unverified"))
    missing = client.get(f"{path}-variants/{variant['id']}")
    assert missing.status_code == 200 and not missing.json()["media_available"]
    assert client.get(preview, headers={"Range": "bytes=0-7"}).status_code == 404
    assert client.get(f"{path}-variants/{variant['id']}/history").json()[0]["decision"] == "approved"
    now = auth.utc_now()
    monkeypatch.setattr(auth, "utc_now", lambda: now + timedelta(hours=13))
    assert client.get(preview, headers={"Range": "bytes=0-7"}).status_code == 401


def test_english_storyboard_uses_frozen_reviewed_copy_and_approved_image(client, test_engine, store, video_plan, provider):
    path, options = video_plan
    generated = client.post(path.removesuffix("/creative") + "/generate-text", json={})
    assert generated.status_code == 201
    english = next(item for item in generated.json()["contents"] if item["language"] == "english")
    assert client.patch("/api/v1/contents/" + str(english["id"]), json={"review_status": "approved"}).status_code == 200
    saved = client.post(path + "-plans", json={})
    assert saved.status_code == 201 and saved.json()["english_video_copy_available"]
    image_spec = {"plan_id": saved.json()["id"], "locale": "en", "ratio": "9:16"}
    assert queue(client, path, image_spec).status_code == 202
    assert creative.process_one(test_engine, store)
    [image] = client.get(path + "-variants").json()
    video_spec = {**image_spec, "duration_seconds": 6, "input_asset_id": image["asset_id"]}
    assert queue(client, path, video_spec).status_code == 404
    review = path + f"-variants/{image['id']}/review"
    assert client.patch(review, json={"decision": "approved", "expected_version": 0}).status_code == 200
    assert queue(client, path, video_spec).status_code == 202
    assert client.patch("/api/v1/contents/" + str(english["id"]), json={"content": {"headline": "A newer draft"}}).status_code == 200
    observed = []

    def capture(snapshot, locale, ratio, source):
        observed.append((snapshot["video_english_copy"], source is not None))
        return DemoImageProvider().render(snapshot, locale, ratio, source)

    assert creative.process_one(test_engine, store, render=capture, video_provider=FixtureVideo())
    frozen = {"headline": english["content"]["headline"], "description": english["content"]["awareness_message"]}
    assert observed == [(frozen, False), (frozen, True)]
    assert [item["review_status"] for item in client.get(path + "-variants").json()] == ["draft", "approved"]
    manual = {"english_video_copy": {"headline": "Weekend pastry box", "description": "Pick up your pastry box on Friday."}}
    with test_engine.begin() as connection:
        connection.execute(Membership.__table__.update().values(role="editor"))
    assert client.post(path + "-plans", json=manual).status_code == 403
    with test_engine.begin() as connection:
        connection.execute(Membership.__table__.update().values(role="owner"))
    accepted = client.post(path + "-plans", json=manual)
    assert accepted.status_code == 201 and accepted.json()["english_video_copy_available"]


@pytest.mark.parametrize("change", ["cancel", "expiry", "role", "sandbox_lost", "stale_fence"])
def test_video_worker_does_not_publish_after_authorization_or_fence_loss(client, test_engine, store, video_plan, change, monkeypatch):
    path, options = video_plan
    ident = queue(client, path, options).json()["id"]

    class Interrupted(FixtureVideo):
        def render(self, frames, ratio, seconds, job_id):
            if change == "cancel":
                assert client.post(path + f"-jobs/{ident}/cancel").status_code == 200
            elif change == "expiry":
                now = auth.utc_now()
                monkeypatch.setattr(auth, "utc_now", lambda: now + timedelta(hours=13))
            elif change == "role":
                with test_engine.begin() as connection:
                    connection.execute(Membership.__table__.update().values(role="viewer"))
            elif change == "sandbox_lost":
                raise VideoExecutionUncertain
            else:
                with test_engine.begin() as connection:
                    connection.execute(jobs.update().values(lease_until=auth.utc_now()-timedelta(seconds=1)))
                assert not creative.process_one(test_engine, store)
            return super().render(frames, ratio, seconds, job_id)

    assert creative.process_one(test_engine, store, video_provider=Interrupted())
    assert_empty(test_engine)
    with test_engine.connect() as connection:
        state = connection.scalar(select(jobs.c.state))
        released = connection.scalar(select(reservations.c.released_at))
    assert state == ("ambiguous" if change in {"sandbox_lost", "stale_fence"} else "canceled")
    if change == "sandbox_lost":
        assert released is None
        assert client.post(path + f"-jobs/{ident}/retry", headers={"Idempotency-Key": str(uuid4())}).status_code == 409


@pytest.mark.parametrize("limit", ["user_daily", "business_daily", "global_daily"])
def test_video_quota_counts_seconds_and_preserves_image_budget(client, test_engine, video_plan, limit, monkeypatch):
    path, options = video_plan
    monkeypatch.setattr(settings, "creative_video_limits", settings.creative_video_limits.model_copy(update={limit: 11}))
    if test_engine.dialect.name == "postgresql":
        with ThreadPoolExecutor(max_workers=2) as workers:
            slots = [workers.submit(queue, client, path, options) for _ in range(2)]
            results = [slot.result(timeout=8) for slot in slots]
    else:
        results = [queue(client, path, options), queue(client, path, options)]
    assert sorted(item.status_code for item in results) == [202, 429]
    without_duration = {key: value for key, value in options.items() if key != "duration_seconds"}
    assert queue(client, path, without_duration).status_code == 202
    with test_engine.connect() as connection:
        assert sorted(connection.scalars(select(reservations.c.work_units)).all()) == [1, 6]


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


@pytest.fixture
def local_profile(client, test_engine, monkeypatch):
    digest = profile_digest()
    monkeypatch.setattr(settings, "creative_image_backend", "local_fake")
    monkeypatch.setattr(settings, "creative_local_image_business_id", UUID(client.headers["X-Business-ID"]))
    monkeypatch.setattr(settings, "creative_local_image_profile", digest)

    def configured(config):
        if config.creative_local_image_profile != digest:
            raise LocalImageUnavailable
        return digest

    def isolated(connection):
        assert connection.engine is test_engine

    monkeypatch.setattr(creative, "verified_profile", configured)
    monkeypatch.setattr(creative, "verify_demo_database", isolated)
    return digest


@dataclass
class SimulatedContainer:
    business_id: UUID
    profile: ContainerProfile = ContainerProfile("sha256:" + "1" * 64)
    execute: object = None
    recover: object = None

    def generate(self, request, nonce, deadline, active, launching, cleanup):
        assert active()
        launching("creating", daemon_id="synthetic-test-engine")
        return self.execute(request, nonce, deadline, active, launching, cleanup)

    def reap(self, daemon, container, nonce):
        return self.recover(daemon, container, nonce)


def inject_container(monkeypatch, container):
    admit = creative.admit

    def synthetic_admit(*args, **kwargs):
        return admit(*args, **kwargs, container=container)

    monkeypatch.setattr(creative, "admit", synthetic_admit)


def container_state(engine):
    with engine.connect() as connection:
        attempt = connection.execute(select(container_attempts)).mappings().one()
        reservation = connection.execute(select(reservations).where(
            reservations.c.id == attempt["reservation_id"],
        )).mappings().one()
        return attempt, reservation


def enter_container(launching):
    launching("created", container_id="2" * 64)
    launching("running")


def test_real_profile_identity_requires_independent_approval():
    manifest = b'{"revision":"' + b"a" * 40 + b'"}'
    lock = b"synthetic locked wheels"
    profile = ContainerProfile("sha256:" + "b" * 64, "gpu", sha256(manifest).hexdigest(),
                               sha256(lock).hexdigest(), "a" * 40)
    assert not profile.real_routing_enabled
    assert profile.digest != ContainerProfile(profile.image).digest
    assert profile.verify_gpu_candidate(approved_digest=profile.digest, verified_manifest=manifest,
                                        verified_wheel_lock=lock) == profile.digest
    for approval, model, wheels in (("0" * 64, manifest, lock), (profile.digest, b"tampered", lock),
                                    (profile.digest, manifest, b"tampered")):
        with pytest.raises(ValueError, match="Unapproved"):
            profile.verify_gpu_candidate(approved_digest=approval, verified_manifest=model, verified_wheel_lock=wheels)


@pytest.mark.parametrize("test_engine", ["63f0a8de2b17"], indirect=True)
def test_container_migration_preserves_started_stage2_hold(request, client, test_engine, store, local_profile):
    path, options = create_plan(client)
    key = uuid4()
    job = queue(client, path, options, key).json()["id"]
    claim = creative._claim(test_engine)
    assert claim["id"] == UUID(job) and claim["local_image_profile_digest"] == local_profile
    assert creative._prepare(test_engine, claim) is not None
    with test_engine.connect() as connection:
        before = connection.execute(select(reservations)).one()
    fixture = "postgres_migration_db" if request.config.getoption("--postgres-integration") else "migration_db"
    config, _ = request.getfixturevalue(fixture)
    command.upgrade(config, "head")
    with test_engine.connect() as connection:
        assert connection.execute(select(reservations)).one() == before
        assert connection.execute(select(container_attempts)).first() is None
        assert compare_metadata(MigrationContext.configure(connection), Base.metadata) == []
    assert queue(client, path, options, key).json()["id"] == job


@pytest.mark.parametrize("locale", ["en", "ar-EG"])
def test_container_profile_long_cold_start_and_private_review(client, test_engine, store, monkeypatch, locale):
    container = SimulatedContainer(UUID(client.headers["X-Business-ID"]))
    inject_container(monkeypatch, container)
    path, options = create_plan(client)
    if locale == "ar-EG":
        plan = client.post(path + "-plans", json={"arabic_copy": ARABIC_COPY}).json()
        options = {**options, "plan_id": plan["id"], "locale": locale}
    key = uuid4()
    assert queue(client, path, {**options, "seed": 123, "provider": "test"}).status_code == 422
    job = queue(client, path, options, key).json()["id"]
    assert queue(client, path, options, key).json()["id"] == job
    assert not creative.process_one(test_engine, store)  # Never fall back.
    start = auth.utc_now()
    elapsed = [0]
    monkeypatch.setattr(creative, "clock", lambda _: start + timedelta(seconds=elapsed[0]))
    monkeypatch.setattr(creative, "monotonic", lambda: 1000 + elapsed[0])

    def execute(request, nonce, _, active, launching, cleanup):
        assert 0 <= request.seed < (1 << 63)
        enter_container(launching)
        for elapsed[0] in (12, 42, 65, 95, 125):
            assert active()
            with test_engine.connect() as connection:
                assert connection.scalar(select(jobs.c.state)) == "running"
        attempt, held = container_state(test_engine)
        assert attempt["nonce"] == nonce and auth.as_utc(attempt["deadline"]) == start + timedelta(seconds=ATTEMPT_SECONDS)
        assert held["released_at"] is None
        cleanup("stopping")
        cleanup("stopped")
        return BackgroundFrame(b"\x22" * RGB_BYTES)

    container.execute = execute
    assert creative.process_one(test_engine, store, container=container)
    [variant] = client.get(path + "-variants").json()
    assert variant["review_status"] == "draft" and variant["locale"] == locale
    media = f"/api/v1/businesses/{container.business_id}/creative-assets/{variant['asset_id']}/media"
    assert client.get(media).headers["content-type"] == "image/png"
    with owner_client(lambda: Session(test_engine)) as other:
        assert other.get(media).status_code == 404
    assert client.patch(path + f"-variants/{variant['id']}/review", json={
        "decision": "approved", "expected_version": variant["review_version"],
    }).status_code == 200
    attempt, slot = container_state(test_engine)
    assert attempt["phase"] == "stopped" and slot["released_at"] is not None


@pytest.mark.parametrize("cause", ["cancel", "expiry", "role", "deleted", "deadline", "stale"])
def test_container_lost_authority_cannot_publish(client, test_engine, store, monkeypatch, cause):
    container = SimulatedContainer(UUID(client.headers["X-Business-ID"]))
    inject_container(monkeypatch, container)
    path, options = create_plan(client)
    job = queue(client, path, options).json()["id"]
    tick = [1000]
    monkeypatch.setattr(creative, "monotonic", lambda: tick[0])

    def execute(_, __, ___, active, launching, cleanup):
        enter_container(launching)
        if cause == "cancel":
            for _ in range(2):
                assert client.post(f"{path}-jobs/{job}/cancel").status_code == 200
        elif cause == "deleted":
            assert client.delete(path.removesuffix("/creative")).status_code == 204
        else:
            with test_engine.begin() as connection:
                if cause == "expiry":
                    connection.execute(AuthSession.__table__.update().values(revoked_at=auth.utc_now()))
                elif cause == "role":
                    connection.execute(Membership.__table__.update().values(role="viewer"))
                elif cause == "deadline":
                    connection.execute(container_attempts.update().values(deadline=auth.utc_now() - timedelta(seconds=1)))
                else:
                    connection.execute(jobs.update().values(fence=uuid4()))
        tick[0] += 6
        assert not active()
        cleanup("stopping")
        cleanup("stopped")
        raise LocalImageCanceled

    container.execute = execute
    assert creative.process_one(test_engine, store, container=container)
    assert_empty(test_engine)
    attempt, slot = container_state(test_engine)
    assert attempt["phase"] == "stopped"
    assert (slot["released_at"] is None) == (cause in {"deleted", "stale"})


@pytest.mark.parametrize("loss", ["no_create_id", "daemon_changed", "worker_crash", "cleanup_timeout"])
def test_container_lost_attempt_requires_exact_stop_proof(client, test_engine, store, monkeypatch, loss):
    container = SimulatedContainer(UUID(client.headers["X-Business-ID"]))
    inject_container(monkeypatch, container)
    path, options = create_plan(client)
    job = queue(client, path, options).json()["id"]

    def execute(_, __, ___, active, launching, cleanup):
        if loss == "no_create_id":
            raise LocalImageFailed
        enter_container(launching)
        if loss == "worker_crash":
            raise WorkerStopped
        cleanup("stopping")
        raise LocalImageUncertain

    container.execute = execute
    if loss == "worker_crash":
        with pytest.raises(WorkerStopped):
            creative.process_one(test_engine, store, container=container)
    else:
        assert creative.process_one(test_engine, store, container=container)
    assert_empty(test_engine)
    attempt, slot = container_state(test_engine)
    assert slot["released_at"] is None
    assert client.post(f"{path}-jobs/{job}/retry", headers={"Idempotency-Key": str(uuid4())}).status_code == 409

    def unverified(*_):
        raise LocalImageUncertain

    container.recover = unverified
    assert not creative.recover_container(test_engine, container, slot["id"])
    assert container_state(test_engine)[1]["released_at"] is None
    if loss == "no_create_id":
        assert attempt["phase"] == "creating"
        return
    if loss == "worker_crash":
        with test_engine.begin() as connection:
            connection.execute(jobs.update().values(lease_until=auth.utc_now() - timedelta(seconds=2)))

    def verified(daemon, ident, nonce):
        assert (daemon, ident, nonce) == (attempt["daemon_id"], attempt["container_id"], attempt["nonce"])

    container.recover = verified
    assert creative.recover_container(test_engine, container, slot["id"])
    assert not creative.recover_container(test_engine, container, slot["id"])
    assert container_state(test_engine)[1]["released_at"] is not None
    assert client.post(f"{path}-jobs/{job}/retry", headers={"Idempotency-Key": str(uuid4())}).status_code == 202


def test_fake_container_job_cannot_change_identity_or_fall_back(client, test_engine, store, monkeypatch):
    business = UUID(client.headers["X-Business-ID"])
    original = SimulatedContainer(business)
    inject_container(monkeypatch, original)
    path, options = create_plan(client)
    key = uuid4()
    first = queue(client, path, options, key).json()
    original.profile = ContainerProfile("sha256:" + "2" * 64)
    assert queue(client, path, options, key).json()["id"] == first["id"]
    assert not creative.process_one(test_engine, store, container=original)
    assert not creative.process_one(test_engine, store)
    job = f"{path}-jobs/{first['id']}"
    assert client.post(job + "/cancel").json()["state"] == "canceled"
    assert client.post(job + "/retry", headers={"Idempotency-Key": str(uuid4())}).status_code == 503
    with test_engine.connect() as db:
        assert db.execute(select(container_attempts)).first() is None
        assert db.scalars(select(reservations.c.local_image_profile_digest)).all() == [SimulatedContainer(business).profile.digest]
    assert_empty(test_engine)


@pytest.mark.parametrize("outcome", ["complete", "cancel", "child_exit", "uncertain_reap", "expired", "stale_fence"])
def test_worker_with_actual_fake_container(client, test_engine, store, monkeypatch, outcome):
    image = os.environ.get("MARKETPILOT_STAGE3D_TEST_FAKE_IMAGE")
    if not image or test_engine.dialect.name != "postgresql":
        pytest.skip("Requires an explicit fake image ID and disposable PostgreSQL")
    from local_ai_linux import supervisor
    from local_ai_linux.worker_adapter import FakeContainerAdapter

    container = FakeContainerAdapter(ContainerProfile(image), UUID(client.headers["X-Business-ID"]))
    inject_container(monkeypatch, container)
    path, options = create_plan(client)
    job = queue(client, path, options).json()["id"]
    original = supervisor.Client.exchange
    reaping = supervisor.Docker.reap

    def exchange(peer, operation, reply, payload=b"", **options):
        if operation is supervisor.Op.INFER:
            if outcome == "cancel":
                with test_engine.begin() as connection:
                    connection.execute(jobs.update().values(cancel_at=auth.utc_now()))
                raise supervisor.RuntimeCanceled
            if outcome == "child_exit":
                attempt, _ = container_state(test_engine)
                with container._docker() as other:
                    other._run("kill", "--signal=KILL", attempt["container_id"])
        return original(peer, operation, reply, payload, **options)

    def unavailable(*_):
        raise supervisor.UncertainStop("Synthetic daemon disconnection")

    def before_publication(stage):
        if stage != "promoted":
            return
        with test_engine.begin() as db:
            if outcome == "expired":
                session_id = db.scalar(select(jobs.c.session_id).where(jobs.c.id == UUID(job)))
                db.execute(AuthSession.__table__.update().where(AuthSession.id == session_id).values(
                    idle_expires_at=auth.utc_now() - timedelta(seconds=1),
                ))
            elif outcome == "stale_fence":
                db.execute(jobs.update().where(jobs.c.id == UUID(job)).values(fence=uuid4()))

    monkeypatch.setattr(supervisor.Client, "exchange", exchange)
    if outcome == "uncertain_reap":
        monkeypatch.setattr(supervisor.Docker, "reap", unavailable)
    try:
        assert creative.process_one(test_engine, store, container=container, checkpoint=before_publication)
        attempt, slot = container_state(test_engine)
        assert attempt["container_id"] is not None
        assert (slot["released_at"] is None) == (outcome in {"uncertain_reap", "stale_fence"})
        expected = {"complete": "completed", "cancel": "canceled", "child_exit": "failed",
                    "uncertain_reap": "ambiguous", "expired": "canceled", "stale_fence": "running"}
        with test_engine.connect() as db:
            state, fence = db.execute(select(jobs.c.state, jobs.c.fence).where(jobs.c.id == UUID(job))).one()
            assert state == expected[outcome]
            if outcome == "stale_fence":
                assert fence != attempt["fence"]  # the obsolete worker cannot terminate another claim
            assert len(db.execute(select(objects).where(objects.c.state == "sealed")).all()) == (outcome == "complete")
        if outcome == "expired":
            assert client.get(path + "-variants").status_code == 401
            assert_empty(test_engine)
        else:
            assert client.get(f"{path}-jobs/{job}").json()["state"] == expected[outcome]
            assert len(client.get(path + "-variants").json()) == (outcome == "complete")
    finally:
        monkeypatch.setattr(supervisor.Docker, "reap", reaping)
        if outcome == "uncertain_reap":
            attempt, slot = container_state(test_engine)
            with pytest.raises(LocalImageUncertain):
                container.reap("different-daemon", attempt["container_id"], attempt["nonce"])
            with pytest.raises(LocalImageUncertain):
                container.reap(attempt["daemon_id"], attempt["container_id"], uuid4())
            assert container_state(test_engine)[1]["released_at"] is None
            assert creative.recover_container(test_engine, container, slot["id"])
    with container._docker() as docker:
        assert not docker._run("container", "ls", "--all", "--filter", f"id={attempt['container_id']}", "--format", "{{.ID}}").strip()


def test_container_slot_is_shared_across_postgres_workers(client, test_engine, store, monkeypatch, tmp_path):
    if test_engine.dialect.name != "postgresql":
        pytest.skip("Independent PostgreSQL worker transactions required")
    container = SimulatedContainer(UUID(client.headers["X-Business-ID"]))
    inject_container(monkeypatch, container)
    monkeypatch.setattr(settings, "creative_limits", settings.creative_limits.model_copy(update={"user_active": 2}))
    path, options = create_plan(client)
    for _ in range(2):
        assert queue(client, path, options).status_code == 202
    entered, release = Event(), Event()

    def execute(_, __, ___, active, launching, cleanup):
        enter_container(launching)
        entered.set()
        assert release.wait(10)
        raise LocalImageUncertain

    def independent_worker():
        code = """
import os
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID
from sqlalchemy import create_engine, text
from app.core.config import settings
from app.creative_container_profile import ContainerProfile
from app.creative_storage import LocalAssetStore
from app.services.creative import process_one

engine = create_engine(os.environ['MP_STAGE3D_WORKER_DATABASE'], hide_parameters=True)
with engine.connect() as connection:
    assert connection.execute(text('select current_database(), current_schema()')).one() == (
        'marketpilot_integration_test', os.environ['MP_STAGE3D_WORKER_SCHEMA'],
    )
settings.creative_demo_enabled = True
profile = ContainerProfile('sha256:' + '1' * 64)
adapter = SimpleNamespace(profile=profile, business_id=UUID(os.environ['MP_STAGE3D_WORKER_BUSINESS']))
assert not process_one(engine, LocalAssetStore(Path(os.environ['MP_STAGE3D_WORKER_STORE'])), container=adapter)
"""
        with test_engine.connect() as connection:
            schema = connection.exec_driver_sql("SELECT current_schema()").scalar_one()
        environment = {k: v for k, v in os.environ.items() if k.upper() in {"SYSTEMROOT", "WINDIR"}} | {
            "DATABASE_URL": "sqlite+pysqlite:///:memory:",
            "PYTHONPATH": str(Path(__file__).resolve().parents[1]),
            "MP_STAGE3D_WORKER_DATABASE": test_engine.url.render_as_string(hide_password=False),
            "MP_STAGE3D_WORKER_SCHEMA": schema,
            "MP_STAGE3D_WORKER_BUSINESS": str(container.business_id),
            "MP_STAGE3D_WORKER_STORE": str(tmp_path / "media"),
        }
        completed = subprocess.run([sys.executable, "-B", "-c", code], cwd=tmp_path, env=environment,
                                   capture_output=True, timeout=8)
        return completed.returncode == 0

    container.execute = execute
    with ThreadPoolExecutor(max_workers=3) as workers:
        first = workers.submit(creative.process_one, test_engine, store, container=container)
        try:
            assert entered.wait(8)
            others = [workers.submit(independent_worker) for _ in range(2)]
            assert all(worker.result(timeout=9) for worker in others)
        finally:
            release.set()
        assert first.result(timeout=6)
    assert not creative.process_one(test_engine, store, container=container)
    assert container_state(test_engine)[1]["released_at"] is None


def test_local_profile_bound_to_replay_retry_and_review(client, test_engine, store, local_profile, monkeypatch):
    path, options = create_plan(client)
    key = uuid4()
    assert client.get(path + "-plans").json()[0]["simulated_image_enabled"] is True
    assert queue(client, path, {**options, "simulated_image": False}).status_code == 422
    assert queue(client, path, {**options, "provider": "pillow", "seed": 42, "prompt": "test"}).status_code == 422
    first = queue(client, path, options, key).json()
    assert first["simulated_image"] is True and local_profile not in str(first)
    monkeypatch.setattr(settings, "creative_image_backend", "pillow")
    assert client.get(path + "-plans").json()[0]["simulated_image_enabled"] is False
    assert queue(client, path, options, key).json() == first
    assert not creative.process_one(test_engine, store)
    job_path = f"{path}-jobs/{first['id']}"
    assert client.post(job_path + "/cancel").json()["state"] == "canceled"
    retry_key = {"Idempotency-Key": str(uuid4())}
    assert client.post(job_path + "/retry", headers=retry_key).status_code == 503
    monkeypatch.setattr(settings, "creative_image_backend", "local_fake")
    monkeypatch.setattr(settings, "creative_local_image_profile", "0" * 64)
    assert client.post(job_path + "/retry", headers=retry_key).status_code == 503
    assert queue(client, path, options).status_code == 503
    monkeypatch.setattr(settings, "creative_local_image_profile", local_profile)
    retried = client.post(job_path + "/retry", headers=retry_key)
    assert retried.status_code == 202, retried.text
    assert retried.json()["simulated_image"] is True
    assert client.post(job_path + "/retry", headers=retry_key).json()["id"] == retried.json()["id"]
    assert creative.process_one(test_engine, store, render=lambda *_: pytest.fail("Pillow fallback"))
    with test_engine.connect() as connection:
        assert connection.scalars(select(reservations.c.local_image_profile_digest)).all() == [local_profile] * 2
        assert connection.scalar(select(reservations.c.released_at).where(
            reservations.c.job_id == UUID(retried.json()["id"]),
        )) is not None
    monkeypatch.setattr(settings, "creative_image_backend", "pillow")
    assert client.get(job_path).json()["simulated_image"] is True
    assert [job["simulated_image"] for job in client.get(path + "-jobs").json()] == [True, True]
    [draft] = client.get(path + "-variants").json()
    assert draft["simulated_image"] is True and local_profile not in str(draft)
    assert client.get(path + f"-variants/{draft['id']}").json()["simulated_image"] is True
    assert draft["review_status"] == "draft"
    media = f"/api/v1/businesses/{client.headers['X-Business-ID']}/creative-assets/{draft['asset_id']}/media"
    assert client.get(media).headers["content-type"] == "image/png"
    with owner_client(lambda: Session(test_engine)) as other:
        assert other.get(media).status_code == 404
    assert client.patch(path + f"-variants/{draft['id']}/review", json={
        "decision": "approved", "expected_version": draft["review_version"],
    }).status_code == 200


def test_pillow_binding_survives_opt_in_and_fixture_jobs_remain_pillow(client, test_engine, store, local_profile, monkeypatch):
    monkeypatch.setattr(settings, "creative_image_backend", "pillow")
    path, options = create_plan(client)
    old = queue(client, path, options).json()
    job_path = f"{path}-jobs/{old['id']}"
    assert client.post(job_path + "/cancel").status_code == 200
    monkeypatch.setattr(settings, "creative_image_backend", "local_fake")
    assert client.post(job_path + "/retry", headers={"Idempotency-Key": str(uuid4())}).status_code == 202
    fixture = client.post(path + "-uploads", content=(FIXTURES / "demo.png").read_bytes(), headers={"Content-Type": "image/png"})
    assert fixture.status_code == 201
    assert queue(client, path, {**options, "input_asset_id": fixture.json()["id"]}).status_code == 202
    assert [job["simulated_image"] for job in client.get(path + "-jobs").json()] == [False] * 3
    with test_engine.connect() as connection:
        assert connection.scalars(select(reservations.c.local_image_profile_digest)).all() == [None] * 3


@pytest.mark.parametrize("change", ["expiry", "role", "cancel", "stale", "uncertain", "timeout", "crash"])
def test_local_worker_fences_publication_and_retains_uncertain_slots(
    client, test_engine, store, local_profile, monkeypatch, change,
):
    path, options = create_plan(client)
    job = UUID(queue(client, path, options).json()["id"])
    terminal = {
        "expiry": "canceled", "role": "canceled", "cancel": "canceled", "stale": "ambiguous",
        "uncertain": "ambiguous", "timeout": "failed", "crash": "ambiguous",
    }

    def render(request, active, deadline):
        if change == "uncertain":
            raise LocalImageUncertain
        if change == "timeout":
            raise LocalImageFailed(timed_out=True)
        if change == "crash":
            raise WorkerStopped
        if change == "cancel":
            assert client.post(f"{path}-jobs/{job}/cancel").status_code == 200
        elif change == "expiry":
            expired = auth.utc_now() + timedelta(seconds=settings.auth_idle_timeout_seconds + 1)
            monkeypatch.setattr(auth, "utc_now", lambda: expired)
        else:
            with test_engine.begin() as connection:
                if change == "role":
                    connection.execute(Membership.__table__.update().values(role="viewer"))
                else:
                    connection.execute(jobs.update().where(jobs.c.id == job).values(lease_until=auth.utc_now() - timedelta(seconds=1)))
            if change == "stale":
                assert not creative.process_one(test_engine, store)
        # Return a late result even on cancellation to exercise the final publication fence.
        return BackgroundFrame(bytes(RGB_BYTES))

    monkeypatch.setattr(creative, "render_fake", render)
    if change == "crash":
        with pytest.raises(WorkerStopped):
            creative.process_one(test_engine, store)
        with test_engine.begin() as connection:
            connection.execute(jobs.update().where(jobs.c.id == job).values(lease_until=auth.utc_now() - timedelta(seconds=1)))
        assert not creative.process_one(test_engine, store)
    else:
        assert creative.process_one(test_engine, store)
    assert_empty(test_engine)
    with test_engine.connect() as connection:
        assert connection.scalar(select(jobs.c.state)) == terminal[change]
        slot, released = connection.execute(select(reservations.c.slot_at, reservations.c.released_at)).one()
        assert slot is not None and (released is None) == (change in {"stale", "uncertain", "crash"})
    if change in {"stale", "uncertain", "crash"}:
        assert client.post(f"{path}-jobs/{job}/retry", headers={"Idempotency-Key": str(uuid4())}).status_code == 409
        assert queue(client, path, options).status_code == 202
        assert not creative.process_one(test_engine, store)


def test_local_slot_singleton_across_postgres_connections(client, test_engine, store, local_profile, monkeypatch):
    if test_engine.dialect.name != "postgresql":
        pytest.skip("Independent PostgreSQL locking required")
    monkeypatch.setattr(settings, "creative_limits", settings.creative_limits.model_copy(update={"user_active": 2}))
    path, options = create_plan(client)
    first, second = [UUID(queue(client, path, options).json()["id"]) for _ in range(2)]
    ready, release = Event(), Event()

    def render(*_):
        ready.set()
        assert release.wait(10)
        raise LocalImageUncertain

    monkeypatch.setattr(creative, "render_fake", render)
    with ThreadPoolExecutor(max_workers=2) as threads:
        running = threads.submit(creative.process_one, test_engine, store)
        try:
            assert ready.wait(8)
            assert not threads.submit(creative.process_one, test_engine, store).result(timeout=6)
            with pytest.raises(IntegrityError), test_engine.begin() as connection:
                connection.execute(reservations.update().where(reservations.c.job_id == second).values(slot_at=auth.utc_now()))
        finally:
            release.set()
        assert running.result(timeout=6)
    assert client.delete(path.removesuffix("/creative")).status_code == 204
    next_path, next_options = create_plan(client)
    assert queue(client, next_path, next_options).status_code == 202
    assert not creative.process_one(test_engine, store)
    with test_engine.connect() as connection:
        assert connection.scalar(select(reservations.c.job_id).where(creative.ACTIVE_LOCAL_IMAGE_SLOT)) == first


def test_arabic_copy_comes_from_approved_history_or_editor_and_is_frozen(client, test_engine, store, provider):
    path, english = create_plan(client)
    campaign = path.removesuffix("/creative")
    initial_arabic = {**english, "locale": "ar-EG"}
    rejected = queue(client, path, initial_arabic)
    assert rejected.status_code == 422
    assert "Arabic headline and description" in rejected.json()["detail"]
    with test_engine.connect() as connection:
        assert connection.execute(select(reservations)).first() is None

    generated = client.post(campaign + "/generate-text", json={})
    assert generated.status_code == 201, generated.text
    arabic, english_text = generated.json()["contents"]
    assert (arabic["language"], english_text["language"]) == ("arabic", "english")
    contents = "/api/v1/contents/"
    assert client.patch(contents + str(english_text["id"]), json={"review_status": "approved"}).status_code == 200
    no_approval = client.post(path + "-plans", json={})
    assert no_approval.status_code == 201
    assert no_approval.json()["arabic_copy_source"] is None
    assert client.patch(contents + str(arabic["id"]), json={"review_status": "approved"}).status_code == 200
    newer = client.post(campaign + "/generate-text", json={})
    assert newer.status_code == 201
    newer_arabic = contents + str(newer.json()["contents"][0]["id"])
    assert client.patch(newer_arabic, json={"content": {"headline": "An English-only headline"}}).status_code == 200
    assert client.patch(newer_arabic, json={"review_status": "approved"}).status_code == 200

    approved = client.post(path + "-plans", json={})
    assert approved.status_code == 201, approved.text
    approved_id = approved.json()["id"]
    assert approved.json()["arabic_copy_source"] == "approved"
    first_arabic = {**initial_arabic, "plan_id": approved_id, "ratio": "9:16"}
    assert queue(client, path, first_arabic).status_code == 202
    assert creative.process_one(test_engine, store)
    [original] = client.get(path + "-variants").json()
    assert original["review_status"] == "draft"
    review = path + f"-variants/{original['id']}/review"
    assert client.patch(review, json={"decision": "approved", "expected_version": 0}).status_code == 200
    media = f"/api/v1/businesses/{client.headers['X-Business-ID']}/creative-assets/{original['asset_id']}/media"
    approved_bytes = client.get(media).content

    updated = client.patch(contents + str(arabic["id"]), json={"content": {"headline": "عنوان جديد للمراجعة"}})
    assert updated.status_code == 200
    assert updated.json()["review_status"] == "draft"
    replaced = client.post(path + "-plans", json={"arabic_copy": ARABIC_COPY})
    assert replaced.status_code == 201, replaced.text
    assert replaced.json()["arabic_copy_source"] == "editor"
    for spec in (first_arabic, {**first_arabic, "plan_id": replaced.json()["id"]}, english):
        assert queue(client, path, spec).status_code == 202
        assert creative.process_one(test_engine, store)

    results = client.get(path + "-variants").json()
    assert len(results) == 4
    assert [(item["locale"], item["review_status"]) for item in results] == [
        ("en", "draft"), ("ar-EG", "draft"), ("ar-EG", "draft"), ("ar-EG", "approved"),
    ]
    assert results[-1]["id"] == original["id"]
    assert client.get(media).content == approved_bytes
    regenerate_media = media.replace(original["asset_id"], results[-2]["asset_id"])
    assert client.get(regenerate_media).content == approved_bytes

    with test_engine.connect() as connection:
        old, new = [connection.scalar(select(plans.c.snapshot).where(plans.c.id == UUID(key)))
                    for key in (approved_id, replaced.json()["id"])]
    assert (old["business_name"], old["offer"]) == (MARKETING["business_name"], MARKETING["offer_summary"])
    assert old["arabic_content_id"] == arabic["id"]
    assert old["arabic_copy"] == {
        "headline": arabic["content"]["headline"], "description": arabic["content"]["awareness_message"],
    }
    assert new["arabic_copy"] == ARABIC_COPY


@pytest.mark.parametrize("copy", [
    {"headline": "English only", "description": ARABIC_COPY["description"]},
    {"headline": ARABIC_COPY["headline"], "description": "English only ١٢،!"},
    {"headline": "نص\u202e مخفي", "description": ARABIC_COPY["description"]},
    {"headline": ARABIC_COPY["headline"], "description": "صورة " + "X" * 590},
    {"headline": ARABIC_COPY["headline"]},
])
def test_invalid_editor_copy_is_rejected_without_creating_a_plan(client, test_engine, store, copy):
    path, _ = create_plan(client)
    invalid = client.post(path + "-plans", json={"arabic_copy": copy})
    assert invalid.status_code == 422
    assert len(client.get(path + "-plans").json()) == 1


def test_credential_in_editor_copy_is_rejected_without_echoing_it(client, test_engine, store):
    path, _ = create_plan(client)
    marker = "AIza" + "a" * 34 + "-"
    copy = {**ARABIC_COPY, "description": f"رمز تجريبي {marker}"}
    result = client.post(path + "-plans", json={"arabic_copy": copy})
    assert result.status_code == 422
    assert marker not in result.text
    assert len(client.get(path + "-plans").json()) == 1


def test_pre_localization_queued_arabic_fails_without_rendering(client, test_engine, store):
    path, options = create_plan(client)
    admitted = queue(client, path, options)
    assert admitted.status_code == 202
    with test_engine.begin() as connection:
        snapshot = connection.scalar(select(plans.c.snapshot))
        connection.execute(plans.update().values(snapshot={**snapshot, "version": 1}))
        connection.execute(jobs.update().values(locale="ar-EG"))

    assert client.get(path + "-plans").json()[0]["arabic_copy_source"] is None
    assert queue(client, path, {**options, "locale": "ar-EG"}).status_code == 422

    def unexpected_render(*_):
        pytest.fail("A legacy Arabic plan without Arabic copy must fail before rendering")

    assert creative.process_one(test_engine, store, render=unexpected_render)
    state = client.get(path + "-jobs/" + admitted.json()["id"]).json()
    assert (state["state"], state["error_code"]) == ("failed", "arabic_copy_required")
    assert_empty(test_engine)
    assert not list(store.root.iterdir())
    assert queue(client, path, options).status_code == 202
    assert creative.process_one(test_engine, store)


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
    snapshot = {
        "version": 2, "theme": "amber", "business_name": "Demo Bakery", "offer": "Pickup this weekend",
        "arabic_copy": ARABIC_COPY,
    }
    provider = DemoImageProvider()
    first = provider.render(snapshot, locale, ratio, None)
    assert first == provider.render(snapshot, locale, ratio, None)
    changed_english = {**snapshot, "business_name": "Different bakery", "offer": "Order on Friday"}
    changed_arabic = {**snapshot, "arabic_copy": {"headline": "مخبز مختلف", "description": "اطلب يوم الجمعة"}}
    assert (first == provider.render(changed_english, locale, ratio, None)) == (locale == "ar-EG")
    assert (first == provider.render(changed_arabic, locale, ratio, None)) == (locale == "en")
    with Image.open(BytesIO(first)) as image:
        assert image.width * int(ratio.split(":")[1]) == image.height * int(ratio.split(":")[0])


def test_arabic_visual_order_preserves_brand_numbers_and_mirrors_brackets():
    assert visual("Cairo 24 (طازج)، استلام ١٢!", rtl=True) == (
        "!١٢ \ufee1\ufefc\ufe98\ufeb3\ufe8d ،(\ufe9d\ufeaf\ufe8e\ufec3) Cairo 24"
    )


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
