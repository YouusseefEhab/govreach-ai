"""Verified, synthetic local image profile. Production inference is not implemented here."""

from hashlib import sha256
from importlib.metadata import PackageNotFoundError, version
import json
import os
from pathlib import Path
import subprocess
import sys
from time import monotonic

from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError

from app.core.recovery_guard import PILOT_SCHEMA_REVISION, require_released_database
from app.creative_background import BackgroundFrame, BackgroundRequest, PROMPT_VERSION, RGB_SIZE, VisualPalette


DEMO_DATABASE = "marketpilot_creative_demo"
DEMO_ORIGIN = "https://127.0.0.1:8443"
FAKE_RUNTIME = Path(__file__).with_name("creative_fake_runtime.py")
FAKE_TIMEOUT = 8
ARTIFACTS = (
    ("creative_fake_runtime.py", "16ec8c89ff434ffa7e489b2cd084778acd9913dce4adcd6b923d9d0af9805fb6"),
    ("creative_media.py", "94b9796713b2164fb5785cdef0c8fd67c604a7f19242fbcdb5e8d157e3169182"),
    ("creative_background.py", "bc5d39e7b290910ceebef9b432c1f8dd3f875654ca39bc3ae91e354e1e14491d"),
    ("creative_fonts/DejaVuSans.ttf", "7da195a74c55bef988d0d48f9508bd5d849425c1770dba5d7bfc6ce9ed848954"),
)
DEPENDENCIES = (("Pillow", "13.0.0"), ("arabic-reshaper", "3.1.0"), ("python-bidi", "0.6.12"))


def profile_digest() -> str:
    manifest = {
        "version": "stage2-fake-v1", "execution": "deterministic-fake",
        "candidate_model_revision": "451f4fe16113bff5a5d2269ed5ad43b0592e9a14",
        "candidate_weight_hashes": {
            "unet": "19da7aaa4b880e59d56843f1fcb4dd9b599c28a1d9d9af7c1143057c8ffae9f1",
            "vae": "a2b5134f4dbc140d9c11f11cba3233099e00af40f262f136c691fb7d38d2194c",
            "text_encoder": "d008943c017f0092921106440254dbbe00b6a285f7883ec8ba160c3faad88334",
            "safety_checker": "9d6a233ff6fd5ccb9f76fd99618d73369c52dd3d8222376384d0e601911089e8",
        },
        "verified_local_artifacts": ARTIFACTS, "runtime_lock": {"python": "3.12", "packages": DEPENDENCIES},
        "prompt": PROMPT_VERSION, "compositor": "pillow-v1",
        "parameters": {"size": RGB_SIZE, "frames": 1, "fake_timeout_seconds": FAKE_TIMEOUT,
                       "seed": "sha256(job UUID and profile digest) low 63 bits"},
    }
    return sha256(json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode("ascii")).hexdigest()


class LocalImageUnavailable(RuntimeError):
    pass


class LocalImageFailed(RuntimeError):
    def __init__(self, *, timed_out=False):
        self.timed_out = timed_out


class LocalImageCanceled(RuntimeError):
    pass


class LocalImageUncertain(RuntimeError):
    pass


def require_demo_settings(config) -> None:
    try:
        url = make_url(config.database_url)
    except (ArgumentError, ValueError):
        raise LocalImageUnavailable("Use the exact closed local creative demo") from None
    if (config.app_env != "development" or config.app_debug or config.pilot_process is not None or not config.creative_demo_enabled
            or config.auth_trusted_origin != DEMO_ORIGIN or config.auth_registration_enabled or config.auth_pilot_emails
            or config.auth_smtp is not None or config.auth_mail_transport not in (None, "fake")
            or config.auth_mail_smtp_file is not None or config.gemini_api_key.get_secret_value()
            or config.gemini_cost_bound is not None or config.creative_storage_root is None
            or config.creative_local_image_business_id is None or url.drivername != "postgresql+psycopg"
            or url.host != "127.0.0.1" or url.port != 5432 or url.database != DEMO_DATABASE or not url.username
            or url.query or os.environ.get("PGSERVICE") or os.environ.get("PGSERVICEFILE")):
        raise LocalImageUnavailable("Use the exact closed local creative demo")


def verify_demo_database(connection) -> None:
    if (connection.dialect.name != "postgresql" or connection.dialect.driver != "psycopg"
            or connection.connection.driver_connection.info.hostaddr != "127.0.0.1"):
        raise LocalImageUnavailable("Local image database identity is unavailable")
    identity = connection.execute(text(
        "SELECT pg_catalog.current_database(), pg_catalog.current_schema(), pg_catalog.inet_server_port()"
    )).one()
    if identity != (DEMO_DATABASE, "public", 5432):
        raise LocalImageUnavailable("Local image database identity is unavailable")
    require_released_database(connection)
    if connection.scalars(text("SELECT version_num FROM public.alembic_version")).all() != [PILOT_SCHEMA_REVISION]:
        raise LocalImageUnavailable("Local image schema is unavailable")


def verified_profile(config) -> str:
    require_demo_settings(config)
    digest = profile_digest()
    if (config.creative_image_backend != "local_fake" or config.creative_local_image_profile != digest
            or sys.version_info[:2] != (3, 12)):
        raise LocalImageUnavailable("The configured local image profile is unavailable")
    try:
        if any(version(package) != expected for package, expected in DEPENDENCIES):
            raise LocalImageUnavailable("The local image dependency lock does not match")
        for filename, expected in ARTIFACTS:
            path = FAKE_RUNTIME.parent / filename
            artifact = path.read_bytes()
            if path.suffix == ".py":
                artifact = artifact.replace(b"\r\n", b"\n")
            if sha256(artifact).hexdigest() != expected:
                raise LocalImageUnavailable("A local image artifact failed its integrity check")
    except (OSError, PackageNotFoundError):
        raise LocalImageUnavailable("A local image artifact is unavailable") from None
    return digest


def _stop(process):
    try:
        if process.poll() is None:
            process.kill()
        process.communicate(timeout=2)
    except (OSError, subprocess.SubprocessError):
        raise LocalImageUncertain("Fake image process could not be confirmed stopped") from None


def render_fake(request: BackgroundRequest, active, deadline: float) -> BackgroundFrame:
    """Run the pinned fake subprocess with bounded, fixed-format binary I/O."""
    deadline = min(deadline, monotonic() + FAKE_TIMEOUT)
    if not active():
        raise LocalImageCanceled
    if deadline <= monotonic():
        raise LocalImageFailed(timed_out=True)
    payload = bytes([int(request.palette is VisualPalette.AMBER)]) + request.seed.to_bytes(8)
    environment = {key: os.environ[key] for key in ("SYSTEMROOT", "WINDIR") if key in os.environ}
    try:
        process = subprocess.Popen([sys.executable, "-I", "-S", str(FAKE_RUNTIME)], stdin=subprocess.PIPE,
                                   stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=environment)
    except OSError:
        raise LocalImageFailed from None
    try:
        while True:
            if not active():
                raise LocalImageCanceled
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise LocalImageFailed(timed_out=True)
            try:
                pixels, _ = process.communicate(payload, timeout=min(0.2, remaining))
                break
            except subprocess.TimeoutExpired:
                payload = None
    except Exception:
        _stop(process)
        raise
    if process.returncode != 0:
        raise LocalImageFailed
    if monotonic() >= deadline:
        raise LocalImageFailed(timed_out=True)
    try:
        return BackgroundFrame(pixels)
    except ValueError:
        raise LocalImageFailed from None
