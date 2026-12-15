"""Opt-in CPU-only browser harness. Never installed by the application."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from secrets import token_hex
from threading import Lock
from time import monotonic, sleep
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import select, text

from app.creative_container_profile import ContainerProfile
from app.creative_local_image import LocalImageFailed
from app.models import User
from app.models.creative import assets, container_attempts, jobs, objects, reservations, variants
from app.services import creative, creative_review
from local_ai_linux.supervisor import Docker, SandboxError
from local_ai_linux.worker_adapter import FakeContainerAdapter
from postgres_integration import TEST_DATABASE, TEST_URL_ENV, isolated_postgres_schema


POSTGRES = "docker.io/library/postgres@sha256:ce81150802644ddfac1db4da9e63be6f2a3818aa6ee98a7a28838aeea65dc37a"


class TemporaryCluster:
    """Only the exact daemon, new tmpfs container and system ID created by this invocation."""

    def __init__(self, directory, image):
        self.profile = ContainerProfile(image)  # fake only, no model configuration
        self.docker = Docker(directory)
        self.docker.verify_image(image, "fake", None)
        self.name = "marketpilot-stage4b-pg-" + uuid4().hex
        self.retain = False

    def verify_container(self):
        self.docker.confirm_daemon()
        spec = self.docker.inspect(self.container)
        host = spec["HostConfig"]
        if (spec["Name"] != "/" + self.name or spec["Config"]["Image"] != POSTGRES
                or not host["AutoRemove"] or not spec["State"]["Running"]
                or host.get("Binds") or host.get("VolumesFrom")
                or host["Tmpfs"] != {"/var/lib/postgresql/data": "rw,nosuid,nodev,size=256m"}
                or any(m["Type"] != "tmpfs" for m in spec["Mounts"])):
            raise RuntimeError("Unverified disposable cluster")
        return spec["NetworkSettings"]["Ports"]

    def check_target(self, url):
        if (self.verify_container() != {"5432/tcp": [{"HostIp": "127.0.0.1", "HostPort": str(self.port)}]}
                or (url.host, url.port, url.username, url.database) !=
                ("127.0.0.1", self.port, "marketpilot_test", TEST_DATABASE)):
            raise RuntimeError("Disposable endpoint changed")

    def check_connection(self, connection, schema):
        info = connection.connection.driver_connection.info
        actual = connection.execute(text(
            "SELECT current_database(), current_schema(), system_identifier::text FROM pg_catalog.pg_control_system()"
        )).one()
        if ((info.hostaddr, info.port, info.user) != ("127.0.0.1", self.port, "marketpilot_test")
                or actual != (TEST_DATABASE, schema, self.system)):
            raise RuntimeError("Disposable connection changed")

    @contextmanager
    def database(self, monkeypatch):
        password = token_hex(24)
        self.docker.environment["POSTGRES_PASSWORD"] = password
        try:
            self.container = self.docker._run(
                "run", "-d", "--rm", "--pull=never", "--name", self.name, "--publish", "127.0.0.1::5432",
                "--tmpfs", "/var/lib/postgresql/data:rw,nosuid,nodev,size=256m", "-e", "POSTGRES_PASSWORD",
                "-e", "POSTGRES_USER=marketpilot_test", "-e", f"POSTGRES_DB={TEST_DATABASE}", POSTGRES,
            ).decode("ascii").strip()
        finally:
            self.docker.environment.pop("POSTGRES_PASSWORD")
        try:
            [endpoint] = self.verify_container()["5432/tcp"]
            self.port = int(endpoint["HostPort"])
            if self.port == 5432 or not 1024 <= self.port <= 65535 or endpoint["HostIp"] != "127.0.0.1":
                raise RuntimeError("Expected a random loopback port")
            deadline = monotonic() + 30
            while True:
                try:
                    self.docker._run("exec", self.container, "pg_isready", "-q", "-h", "127.0.0.1",
                                     "-U", "marketpilot_test", "-d", TEST_DATABASE)
                    break
                except SandboxError:
                    if monotonic() >= deadline:
                        raise RuntimeError("Disposable PostgreSQL did not start") from None
                    sleep(0.25)
            self.system = self.docker._run(
                "exec", self.container, "psql", "-XAt", "-U", "marketpilot_test", "-d", TEST_DATABASE,
                "-c", "SELECT system_identifier FROM pg_catalog.pg_control_system()",
            ).decode("ascii").strip()
            monkeypatch.setenv(TEST_URL_ENV, f"postgresql+psycopg://marketpilot_test:{password}@127.0.0.1:{self.port}/{TEST_DATABASE}")
            with isolated_postgres_schema(preflight=self, retain=lambda: self.retain) as (_, engine):
                yield engine
        finally:
            if self.retain:
                print(f"Unresolved worker hold. Retained {self.name} for reconciliation.")
            else:
                self.verify_container()
                self.docker._run("stop", "--time", "5", self.container)
                if self.docker._run("container", "ls", "--all", "--filter", f"id={self.container}", "--quiet").strip():
                    raise RuntimeError("Disposable cluster removal unconfirmed")
                print("Stage 4B temporary PostgreSQL container removed")


@contextmanager
def browser_worker(cluster, engine, store, business, monkeypatch):
    """Dispatch committed jobs independently of the HTTP request. No worker control route."""
    with engine.connect() as connection:
        owner = connection.scalar(select(User.id).where(User.email == "creative-owner@browser.example.test"))
    profile = cluster.profile
    original = creative.admit
    launched = {}
    keys = set()
    lock = Lock()
    campaign_id = None

    def run(job_id, reject):
        events = {}

        class ObservedFake(FakeContainerAdapter):
            def generate(self, request, nonce, *args):
                with engine.connect() as db:
                    bound = db.execute(select(jobs.c.id).join(
                        reservations, reservations.c.job_id == jobs.c.id,
                    ).join(container_attempts, container_attempts.c.reservation_id == reservations.c.id).where(
                        *creative.scoped(jobs, business, campaign_id), *creative.scoped(reservations, business, campaign_id),
                        jobs.c.actor_id == owner, jobs.c.attempt == 1, jobs.c.fence == container_attempts.c.fence,
                        container_attempts.c.nonce == nonce, reservations.c.local_image_profile_digest == profile.digest,
                    )).scalar_one()
                if bound != job_id:
                    raise LocalImageFailed()
                frame = super().generate(request, nonce, *args)
                if reject:
                    # One deterministic rejection after confirmed stop, before composition.
                    raise LocalImageFailed()
                return frame

            def _observe(self, event, values):
                events[event] = values

        adapter = ObservedFake(profile, business)
        processed = creative.process_one(engine, store, container=adapter)
        assert processed and {"sandbox", "loaded", "image", "removed"} <= events.keys()
        with engine.connect() as db:
            attempt = db.execute(select(container_attempts, reservations.c.released_at).join(
                reservations, reservations.c.id == container_attempts.c.reservation_id,
            ).where(reservations.c.job_id == job_id)).mappings().one()
            assert attempt["phase"] == "stopped" and attempt["released_at"] is not None
            assert attempt["daemon_id"] == cluster.docker.daemon_id and attempt["container_id"]
            sealed = db.execute(select(objects.c.id).where(
                objects.c.job_id == job_id, objects.c.state == "sealed",
            )).all()
            assert len(sealed) == (0 if reject else 1)
        assert not cluster.docker._run("container", "ls", "--all", "--filter", f"id={attempt['container_id']}", "--quiet").strip()
        assert events["removed"] == (0, 0)
        print(f"CPU fake: sandbox={events['sandbox']} stopped, removed, released, sealed={len(sealed)}")

    def admit(db, tenant, campaign, data, key, *, retry_of=None):
        nonlocal campaign_id
        if (tenant.business_id != business or tenant.user_id != owner or data.duration_seconds is not None
                or data.input_asset_id is not None):
            raise HTTPException(403, "Outside synthetic test scope")
        with lock:
            if campaign_id is not None and campaign.id != campaign_id:
                raise HTTPException(404, "Outside synthetic test scope")
            if key not in keys and len(keys) >= 3:
                raise HTTPException(429, "Synthetic walkthrough complete")
            record = original(db, tenant, campaign, data, key, retry_of=retry_of,
                              container=FakeContainerAdapter(profile, business))
            keys.add(key)
            campaign_id = record["campaign_id"]
            if record["id"] not in launched:
                cluster.retain = True  # fail closed if worker shutdown or the final DB check fails
                launched[record["id"]] = pool.submit(run, record["id"], not launched)
            return record

    with ThreadPoolExecutor(max_workers=1) as pool, monkeypatch.context() as patch:
        patch.setattr(creative, "admit", admit)
        patch.setattr(creative_review, "simulation_profile", lambda: (business, profile.digest))
        try:
            yield
        finally:
            pool.shutdown(wait=True)
            with engine.connect() as db:
                cluster.retain = db.scalar(select(reservations.c.id).where(creative.ACTIVE_LOCAL_IMAGE_SLOT)) is not None
            for result in launched.values():
                result.result()
        assert len(launched) == 3 and not cluster.retain
        with engine.connect() as db:
            assert db.scalars(select(variants.c.review_status).join(assets, assets.c.id == variants.c.asset_id)
                              .where(assets.c.mime_type == "image/png").order_by(variants.c.created_at)).all() == [
                "approved", "draft",
            ]
