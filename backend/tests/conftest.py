import json
import os
from pathlib import Path
import smtplib
from unittest.mock import patch

import pytest
from alembic.config import Config
from pydantic_settings import DotEnvSettingsSource, EnvSettingsSource
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from postgres_integration import isolated_postgres_schema, postgres_test_url

# Configure before importing app settings; never use the development database.
os.environ["DATABASE_URL"] = "sqlite+pysqlite:///:memory:"
os.environ["GEMINI_API_KEY"] = ""

# Isolate application startup from the developer dotenv and inherited app settings.
with (
    patch.object(DotEnvSettingsSource, "_load_env_vars", return_value={}),
    patch.object(EnvSettingsSource, "_load_env_vars", return_value={"database_url": os.environ["DATABASE_URL"]}),
):
    from app.core.config import settings
from app.core.database import Base, get_db
from app.main import app
from app.models import GenerationQuotaState
from app.api.dependencies.text import get_text_provider
from app.schemas.generation import TextPackage
from scripts.diagnostic_auth import owner_client


def pytest_addoption(parser):
    parser.addoption(
        "--postgres-integration",
        action="store_true",
        help="Run integration scenarios against the dedicated PostgreSQL test database.",
    )


def pytest_configure(config):
    config.addinivalue_line("markers", "stage3e_hardware: requires authenticated disposable preflight")
    if config.getoption("--postgres-integration"):
        postgres_test_url()


@pytest.hookimpl(trylast=True)
def pytest_collection_modifyitems(config, items):
    if os.environ.get("MARKETPILOT_STAGE3E_RUN") != "1":
        return
    from local_ai_linux.stage3e_approval import launched_deadline, read_approval

    path = os.environ.get("MARKETPILOT_STAGE3E_REVIEW")
    if not path:
        raise pytest.UsageError("Stage 3E requires the bounded approval launcher")
    try:
        approval = read_approval(Path(path))
        launched_deadline(approval)
    except (ValueError, OSError) as error:
        raise pytest.UsageError(str(error)) from None
    expected = [f"test_gpu_disposable_hardware[{case}]" for case in approval.cases]
    if (not config.getoption("--postgres-integration") or config.getoption("maxfail") != 1
            or [item.name for item in items] != expected
            or any(item.path.name != "test_creative_gpu.py" or not item.get_closest_marker("stage3e_hardware") for item in items)):
        raise pytest.UsageError("Stage 3E requires only the authorized sequential cases and stop-on-first-failure")


@pytest.fixture(autouse=True)
def prevent_live_external_calls(monkeypatch, request):
    from app.providers import ollama
    from google import genai

    def blocked(*args, **kwargs):
        raise AssertionError("Unexpected live provider call")

    monkeypatch.setattr(genai, "Client", blocked)
    monkeypatch.setattr(smtplib, "SMTP_SSL", blocked)
    local_test = (request.node.path.name == "test_ollama.py" and request.node.originalname == "test_local_campaign"
                  and os.environ.get("MARKETPILOT_TEST_OLLAMA") == "1")
    if not local_test and (request.node.get_closest_marker("stage3e_hardware")
                           or request.node.path.name == "browser_gpu_case.py"):
        # The guarded worker must check /api/ps under the GPU hold. It cannot generate text.
        monkeypatch.setattr(ollama.OllamaTextProvider, "_exchange", blocked)
    elif not local_test:
        monkeypatch.setattr(ollama, "_client", blocked)
        monkeypatch.setattr(ollama, "_loopback_only", blocked)


class FakeTextProvider:
    marketing_copy = {
        "english": {
            "headline": "Cairo Bakery's weekend pastry box",
            "slogan": "Make it a pastry weekend",
            "awareness_message": "Order an assorted pastry box from Cairo Bakery for weekend pickup.",
            "social_caption": "Planning the weekend? Pick up an assorted pastry box from Cairo Bakery.",
            "call_to_action": "Order your pastry box for pickup.",
        },
        "arabic": {
            "headline": "علبة معجنات الويك إند من كايرو بيكري",
            "slogan": "خلّي الويك إند بطعم المعجنات",
            "awareness_message": "اطلب علبة معجنات مشكلة من كايرو بيكري واستلمها في الويك إند.",
            "social_caption": "بتخطط للويك إند؟ اطلب علبة معجنات مشكلة من كايرو بيكري.",
            "call_to_action": "اطلب علبة المعجنات للاستلام.",
        },
    }

    provider_name = "fake"
    model = "test-model"

    def __init__(self):
        self.calls = []
        self.error = None
        self.result = None

    def max_charge_microusd(self):
        return 1

    def generate(self, instructions, input_data, languages):
        inputs = json.loads(input_data)
        self.calls.append((instructions, inputs, languages))
        if self.error:
            raise self.error
        if self.result is not None:
            return self.result
        if inputs.get("campaign_type") == "marketing":
            return {language: TextPackage(**self.marketing_copy[language]) for language in languages}
        return {
            language: TextPackage(**{
                field: "اربط حزامك قبل ما تتحرك." if language == "arabic" else "Buckle up before setting off."
                for field in TextPackage.model_fields
            }) for language in languages
        }


@pytest.fixture
def provider(monkeypatch):
    fake = FakeTextProvider()
    monkeypatch.setitem(app.dependency_overrides, get_text_provider, lambda: fake)
    return fake


@pytest.fixture
def migration_db(tmp_path, monkeypatch):
    url = f"sqlite:///{(tmp_path / 'migration.db').as_posix()}"
    monkeypatch.setattr(settings, "database_url", url)
    config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    engine = create_engine(url)

    @event.listens_for(engine, "connect")
    def enable_foreign_keys(connection, _):
        connection.execute("PRAGMA foreign_keys=ON")

    try:
        yield config, engine
    finally:
        engine.dispose()


@pytest.fixture
def postgres_migration_db(monkeypatch, request):
    protected = request.node.get_closest_marker("stage3e_hardware") is not None
    preflight = request.getfixturevalue("stage3e_preflight") if protected else None
    with isolated_postgres_schema(retain=lambda: getattr(request.node, "retain_gpu_test_evidence", False),
                                  preflight=preflight) as (url, engine):
        monkeypatch.setattr(settings, "database_url", url.render_as_string(hide_password=False))
        config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
        if preflight is not None:
            config.attributes["stage3e_preflight"] = preflight
        yield config, engine


@pytest.fixture
def test_engine():
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    @event.listens_for(engine, "connect")
    def enable_foreign_keys(connection, _):
        # SQLite defaults to ignoring foreign keys; exercise PostgreSQL semantics.
        connection.execute("PRAGMA foreign_keys=ON")

    Base.metadata.create_all(engine)
    with engine.begin() as connection:
        connection.execute(GenerationQuotaState.__table__.insert().values(id=1, spent_microusd=0))
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture
def db(test_engine):
    with Session(test_engine) as session:
        yield session


@pytest.fixture
def client(test_engine):

    def test_db():
        with Session(test_engine) as session:
            yield session

    previous_overrides = app.dependency_overrides.copy()
    app.dependency_overrides[get_db] = test_db
    try:
        with owner_client(lambda: Session(test_engine)) as test_client:
            yield test_client
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(previous_overrides)
