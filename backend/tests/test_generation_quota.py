from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from datetime import datetime, timedelta, timezone
from threading import Barrier, Event
from uuid import UUID

import pytest
from alembic import command
from pydantic import SecretStr
from sqlalchemy import delete, inspect, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.core.config import GeminiCostBound, GenerationLimits, settings
from app.models import AuthSession, GeneratedContent, GenerationQuotaState, GenerationReservation, User
from app.providers import gemini
from app.providers.text import GenerationError
from app.repositories.campaign import get_campaign_for_update
from app.services import generation_quota
from app.services.provider_input import CredentialScanError, contains_credential
from app.services.tenant import get_tenant
from test_tenant_authorization import (
    BUSINESSES, CAMPAIGNS, LEGACY, MARKETING, actors, create_campaign, request_blocked_on_row,
    security_engine, write_clock,
)


def configure(monkeypatch, **overrides):
    monkeypatch.setattr(settings, "generation_limits", GenerationLimits(**overrides))


def reserve_state(engine):
    with Session(engine) as db:
        return (
            db.scalar(select(GenerationQuotaState.spent_microusd)),
            db.scalars(select(GenerationReservation).order_by(GenerationReservation.reserved_at)).all(),
        )


def generate(client, campaign_id, *, business=None, body=None):
    return client.post(f"{CAMPAIGNS}/{campaign_id}/generate-text", json={} if body is None else body,
                       headers={"X-Business-ID": business} if business else None)


def campaign_pair(actors, scope):
    owner = actors["owner"]
    first = create_campaign(owner, {**MARKETING, "language": "both"})
    if scope != "user":
        other = actors["editor"] if scope == "business" else actors["outsider"]
        return (owner, first, None), (other, create_campaign(other, MARKETING), None)
    original = owner.headers["X-Business-ID"]
    new = owner.post(BUSINESSES, json={"display_name": "Alternate bakery"}).json()["id"]
    owner.headers["X-Business-ID"] = new
    second = create_campaign(owner, MARKETING)
    owner.headers["X-Business-ID"] = original
    return (owner, first, original), (owner, second, new)


def send(target):
    client, campaign_id, business_id = target
    return generate(client, campaign_id, business=business_id)


@pytest.mark.parametrize("scope", ["user", "business", "global"])
def test_daily_quota_and_utc_rollover(actors, security_engine, provider, monkeypatch, scope):
    configure(monkeypatch, **{f"{scope}_requests_per_day": 1})
    now = datetime(2030, 6, 1, 23, 59, 50, tzinfo=timezone.utc)
    monkeypatch.setattr(generation_quota, "_now", lambda _: now)
    first, second = campaign_pair(actors, scope)

    saved = send(first)
    assert saved.status_code == 201
    assert {row["language"] for row in saved.json()["contents"]} == {"arabic", "english"}
    blocked = send(second)
    assert blocked.status_code == 429 and blocked.headers["Retry-After"] == "10"
    assert blocked.json() == {"detail": "Daily generation quota exhausted"}
    assert len(provider.calls) == 1
    spent, rows = reserve_state(security_engine)
    assert spent == len(rows) == 1 and rows[0].released_at is not None

    now += timedelta(seconds=10)
    assert send(second).status_code == 201
    assert len(provider.calls) == 2
    assert reserve_state(security_engine)[0] == 2


def test_spend_is_never_refunded_or_reset_at_midnight(actors, security_engine, provider, monkeypatch):
    configure(monkeypatch, spend_ceiling_microusd=7)
    monkeypatch.setattr(provider, "max_charge_microusd", lambda: 7)
    now = datetime(2030, 6, 1, 12, tzinfo=timezone.utc)
    monkeypatch.setattr(generation_quota, "_now", lambda _: now)
    first, second = campaign_pair(actors, "global")
    assert send(first).status_code == 201
    now += timedelta(days=1)
    blocked = send(second)
    assert blocked.status_code == 429 and "Retry-After" not in blocked.headers
    assert blocked.json() == {"detail": "Generation spend ceiling reached"}
    spent, rows = reserve_state(security_engine)
    assert spent == 7 and len(rows) == len(provider.calls) == 1
    assert rows[0].charge_microusd == spent and rows[0].released_at is not None


@pytest.mark.parametrize("scope", ["user", "business", "global", "spend"])
def test_simultaneous_http_admissions_on_separate_postgres_connections(
    request, actors, security_engine, provider, monkeypatch, scope,
):
    if not request.config.getoption("--postgres-integration"):
        pytest.skip("Requires concurrent PostgreSQL transactions")
    configure(monkeypatch, **({"spend_ceiling_microusd": 1} if scope == "spend" else {f"{scope}_concurrency": 1}))
    first, second = campaign_pair(actors, scope)
    ready, entered, finish = Barrier(2), Event(), Event()
    reserve, dispatch = generation_quota.reserve, provider.generate
    connections = []

    def reserve_together(db, *args):
        connections.append(db.connection().connection.driver_connection)
        ready.wait(timeout=8)
        return reserve(db, *args)

    def delayed(*args):
        entered.set()
        assert finish.wait(8)
        return dispatch(*args)

    monkeypatch.setattr(generation_quota, "reserve", reserve_together)
    monkeypatch.setattr(provider, "generate", delayed)
    with ThreadPoolExecutor(max_workers=2) as pool:
        attempts = [pool.submit(send, target) for target in (first, second)]
        try:
            assert entered.wait(8)
            completed, pending = wait(attempts, timeout=8, return_when=FIRST_COMPLETED)
            assert len(completed) == len(pending) == 1
            blocked = completed.pop().result()
            assert blocked.status_code == 429 and "Retry-After" not in blocked.headers
            expected = "Generation spend ceiling reached" if scope == "spend" else "Generation concurrency limit reached"
            assert blocked.json() == {"detail": expected}
            spent, rows = reserve_state(security_engine)
            assert spent == len(rows) == 1 and rows[0].released_at is None
        finally:
            finish.set()
        assert pending.pop().result(timeout=8).status_code == 201
    assert connections[0] is not connections[1]
    assert len(provider.calls) == 1
    assert reserve_state(security_engine)[1][0].released_at is not None


@pytest.mark.parametrize("outcome", ["terminal", "timeout", "unknown"])
def test_provider_failures_keep_charge_and_only_terminal_errors_release_slot(
    actors, security_engine, provider, monkeypatch, caplog, outcome,
):
    configure(monkeypatch, user_concurrency=1)
    owner = actors["owner"]
    cid = create_campaign(owner, MARKETING)
    if outcome == "terminal":
        provider.error = GenerationError(502, "Invalid provider output", provider_finished=True)
    elif outcome == "timeout":
        provider.error = GenerationError(504, "Generation timed out")
    else:
        provider.error = RuntimeError("private-transport-marker")
    failure = generate(owner, cid)
    assert failure.status_code == {"terminal": 502, "timeout": 504, "unknown": 503}[outcome]
    assert "private-transport-marker" not in failure.text + caplog.text
    spent, rows = reserve_state(security_engine)
    assert spent == len(rows) == len(provider.calls) == 1
    assert (rows[0].released_at is not None) == (outcome == "terminal")
    assert owner.get(f"{CAMPAIGNS}/{cid}/contents").json() == []

    provider.error = None
    second = generate(owner, cid)
    assert second.status_code == (201 if outcome == "terminal" else 429)
    assert len(provider.calls) == (2 if outcome == "terminal" else 1)


def test_abandoned_slot_survives_review_deadline_and_keeps_charge(
    actors, security_engine, provider, monkeypatch,
):
    configure(monkeypatch, user_concurrency=1)
    owner = actors["owner"]
    cid = create_campaign(owner, MARKETING)
    business = UUID(owner.headers["X-Business-ID"])
    now = datetime(2030, 6, 1, 12, tzinfo=timezone.utc)
    monkeypatch.setattr(generation_quota, "_now", lambda _: now)
    with Session(security_engine) as db:
        actor = db.execute(select(AuthSession.user_id, AuthSession.id).join(User)
                           .where(User.email == "owner@example.test")).one()
        tenant = get_tenant(db, business, actor.user_id, actor.id, for_write=True)
        assert get_campaign_for_update(db, business, cid) is not None
        abandoned = generation_quota.reserve(db, tenant, provider)
    # Simulate a dead worker after the durable admission, without dispatching anything.
    now += timedelta(days=1)
    assert generate(owner, cid).status_code == 429
    spent, rows = reserve_state(security_engine)
    assert spent == 1 and rows[0].id == abandoned and rows[0].released_at is None
    assert rows[0].review_after.replace(tzinfo=timezone.utc) < now
    assert provider.calls == []

    assert not hasattr(generation_quota, "release")


def test_release_storage_failure_saves_no_drafts_and_keeps_slot(actors, security_engine, provider, monkeypatch):
    configure(monkeypatch, user_concurrency=1)
    owner = actors["owner"]
    cid = create_campaign(owner, MARKETING)
    count = 0
    now = generation_quota._now

    def unavailable_on_release(db):
        nonlocal count
        count += 1
        if count == 2:
            raise OperationalError("private-storage-marker", {}, RuntimeError())
        return now(db)

    monkeypatch.setattr(generation_quota, "_now", unavailable_on_release)
    failed = generate(owner, cid)
    assert failed.status_code == 503 and failed.json() == {"detail": "Generation quota unavailable"}
    assert owner.get(f"{CAMPAIGNS}/{cid}/contents").json() == []
    spent, rows = reserve_state(security_engine)
    assert spent == len(rows) == 1 and rows[0].released_at is None
    assert generate(owner, cid).status_code == 429 and len(provider.calls) == 1


@pytest.mark.parametrize("condition", ["missing", "failed", "configuration-mismatch", "uncosted", "zero-spend"])
def test_quota_fails_closed_before_provider(actors, security_engine, provider, monkeypatch, condition, caplog):
    owner = actors["owner"]
    cid = create_campaign(owner, MARKETING)
    calls = 0
    if condition == "missing":
        with Session(security_engine) as db, db.begin():
            db.execute(delete(GenerationQuotaState))
    elif condition == "failed":
        def unavailable(*_):
            raise OperationalError("private-storage-marker", {}, RuntimeError())
        monkeypatch.setattr(generation_quota, "_counts", unavailable)
    elif condition == "configuration-mismatch":
        assert generate(owner, cid).status_code == 201
        calls = 1
        configure(monkeypatch, global_requests_per_day=25)
    elif condition == "uncosted":
        monkeypatch.setattr(provider, "max_charge_microusd", lambda: None)
    else:
        configure(monkeypatch, spend_ceiling_microusd=0)
    response = generate(owner, cid)
    assert response.status_code == (429 if condition == "zero-spend" else 503)
    assert "private-storage-marker" not in response.text + caplog.text
    assert len(provider.calls) == calls and len(reserve_state(security_engine)[1]) == calls


def test_expiry_during_generation_quota_lock_wait_rejects_before_dispatch(
    request, security_engine, write_clock, actors, provider,
):
    if not request.config.getoption("--postgres-integration"):
        pytest.skip("Requires PostgreSQL row locks")
    owner = actors["owner"]
    cid = create_campaign(owner, MARKETING)
    gate = select(GenerationQuotaState.id).where(GenerationQuotaState.id == 1)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with request_blocked_on_row(security_engine, gate, lambda: pool.submit(generate, owner, cid)) as pending:
            write_clock.return_value += timedelta(seconds=60)
        assert pending.result(timeout=8).status_code == 401
    assert provider.calls == [] and reserve_state(security_engine) == (0, [])


@pytest.mark.parametrize(("marketing", "field"), [
    (False, "title"), (False, "objective"), (False, "audience"), (False, "invalid-audience"),
    (True, "brief"), (True, "audience"), (True, "invalid-audience"),
])
def test_both_prompt_paths_reject_credentials_without_reserving_or_leaking(
    actors, security_engine, provider, caplog, marketing, field,
):
    marker = "Authorization: Bearer synthetic-quota-test-token-012345"
    owner = actors["owner"]
    stored = field not in ("audience", "invalid-audience")
    campaign = {**(MARKETING if marketing else LEGACY), "language": "both"}
    if stored:
        campaign[field] = marker
    cid = create_campaign(owner, campaign)
    audience = "Drivers" if stored else marker
    if field == "invalid-audience":
        audience += "x" * 300
    denied = generate(owner, cid, body={"audience": audience})
    assert denied.status_code == 422
    assert marker not in denied.text + caplog.text
    assert provider.calls == [] and reserve_state(security_engine) == (0, [])
    assert owner.get(f"{CAMPAIGNS}/{cid}/contents").json() == []


def test_detected_credential_in_provider_output_is_not_saved(actors, security_engine, provider, caplog):
    marker = "syntheticmarker"
    header = f"Local families \u0645\u062d\u0644\u064a\u064b\u0627 Ａｕｔｈｏｒｉｚａｔｉｏｎ：\u2028Bearer\u00a0{marker}"
    owner = actors["owner"]
    cid = create_campaign(owner, {**MARKETING, "language": "both"})
    provider.result = {lang: {**package, "headline": header} for lang, package in provider.marketing_copy.items()}
    response = generate(owner, cid)
    assert response.status_code == 502 and marker not in response.text + caplog.text
    assert len(provider.calls) == 1
    spent, rows = reserve_state(security_engine)
    assert spent == 1 and rows[0].released_at is not None
    with Session(security_engine) as db:
        assert db.scalar(select(GeneratedContent.id).where(GeneratedContent.campaign_id == cid)) is None


@pytest.mark.parametrize("campaign", [MARKETING, LEGACY], ids=["marketing", "legacy"])
@pytest.mark.parametrize("separator", ["\u00a0", "\t", "\u2028"])
def test_copied_authorization_header_is_rejected_before_reserving(
    actors, security_engine, provider, caplog, campaign, separator,
):
    owner = actors["owner"]
    cid = create_campaign(owner, campaign)
    marker = "syntheticmarker"
    audience = f"Local families \u0645\u062d\u0644\u064a\u064b\u0627 “Authorization”:{separator}“Bearer{separator}{marker}”"
    response = generate(owner, cid, body={"audience": audience})
    assert response.status_code == 422
    assert marker not in response.text + caplog.text
    assert provider.calls == [] and reserve_state(security_engine) == (0, [])
    assert owner.get(f"{CAMPAIGNS}/{cid}/contents").json() == []


@pytest.mark.parametrize("campaign", [MARKETING, LEGACY], ids=["marketing", "legacy"])
def test_nested_header_in_invalid_request_is_redacted(actors, security_engine, provider, caplog, campaign):
    owner = actors["owner"]
    cid = create_campaign(owner, campaign)
    marker = "syntheticmarker"
    response = generate(owner, cid, body={"audience": {"copy": [{"Authorization": f"Bearer\u00a0{marker}"}]}})
    assert response.status_code == 422
    assert marker not in response.text + caplog.text
    assert provider.calls == [] and reserve_state(security_engine) == (0, [])


def test_deep_malformed_input_is_redacted(actors, security_engine, provider, caplog):
    owner = actors["owner"]
    cid = create_campaign(owner, MARKETING)
    marker = "private-malformed-value"
    nested = marker
    for _ in range(550):
        nested = [nested]
    response = generate(owner, cid, body={"audience": nested})
    assert response.status_code == 422
    assert marker not in response.text + caplog.text
    assert "RecursionError" not in response.text + caplog.text
    assert provider.calls == [] and reserve_state(security_engine) == (0, [])


def test_screening_bounds_and_structured_header_pairs():
    marker = "syntheticmarker"
    assert contains_credential({"headers": [["Authorization", f"Bearer\u2028{marker}"]]})
    assert contains_credential({"headers": {"Proxy-Authorization": [f"Basic\t{marker}"]}})
    assert not contains_credential({"language": "arabic", "copy": "Arabic \u0645\u062d\u0644\u064a\u064b\u0627 and English"})
    cycle = []
    cycle.append(cycle)
    for value in (cycle, object(), {1: "non-string key"}, [None] * 4096, "\u0645" * (129 * 1024)):
        with pytest.raises(CredentialScanError):
            contains_credential(value)


def test_full_campaign_payload_with_unverified_cost_stops_before_reserving(actors, security_engine, monkeypatch):
    monkeypatch.setattr(settings, "marketing_text_provider", "gemini")
    monkeypatch.setattr(settings, "gemini_api_key", SecretStr("synthetic-only"))
    monkeypatch.setattr(settings, "gemini_cost_bound", GeminiCostBound(
        model=settings.gemini_model, max_billable_input_tokens=1, max_billable_output_tokens=3000,
        input_microusd_per_million_tokens=1_000_000, output_microusd_per_million_tokens=1_000_000,
        fixed_microusd_per_call=0,
    ))
    sdk_attempts = []

    def blocked_sdk(**kwargs):
        sdk_attempts.append(True)
        raise AssertionError("Gemini client creation is forbidden")

    monkeypatch.setattr(gemini.genai, "Client", blocked_sdk)
    owner = actors["owner"]
    cid = create_campaign(owner, {**MARKETING, "brief": "Mixed-language input \u0645\u062d\u0644\u064a\u064b\u0627 " * 100, "language": "both"})
    response = generate(owner, cid)
    assert response.status_code == 503
    assert response.json() == {"detail": "Generation cost bound is unavailable"}
    assert sdk_attempts == [] and reserve_state(security_engine) == (0, [])
    assert owner.get(f"{CAMPAIGNS}/{cid}/contents").json() == []


def test_active_slot_cannot_be_recovered_early(request, actors, security_engine, provider, monkeypatch):
    if not request.config.getoption("--postgres-integration"):
        pytest.skip("Requires concurrent PostgreSQL transactions")
    configure(monkeypatch, global_concurrency=1)
    first, second = campaign_pair(actors, "global")
    entered, finish = Event(), Event()
    clock = datetime(2030, 6, 1, tzinfo=timezone.utc)
    monkeypatch.setattr(generation_quota, "_now", lambda _: clock)
    dispatch = provider.generate

    def held(*args):
        if not entered.is_set():
            entered.set()
            assert finish.wait(10)
        return dispatch(*args)

    monkeypatch.setattr(provider, "generate", held)
    with ThreadPoolExecutor(max_workers=1) as pool:
        running = pool.submit(send, first)
        try:
            assert entered.wait(8)
            clock += timedelta(days=1)
            spent, rows = reserve_state(security_engine)
            assert spent == 1 and rows[0].review_after < clock and rows[0].released_at is None
            old_recovery = getattr(generation_quota, "release", None)
            if old_recovery is not None:
                with Session(security_engine) as db:
                    old_recovery(db, rows[0].id)
            assert send(second).json() == {"detail": "Generation concurrency limit reached"}
            assert not running.done() and provider.calls == []
            assert reserve_state(security_engine)[0] == 1
        finally:
            finish.set()
        assert running.result(timeout=8).status_code == 201
    assert send(second).status_code == 201
    spent, rows = reserve_state(security_engine)
    assert spent == len(rows) == len(provider.calls) == 2
    assert all(row.released_at is not None for row in rows)


def test_exhausted_spend_survives_downgrade_attempt(request, actors, security_engine, provider, monkeypatch):
    configure(monkeypatch, spend_ceiling_microusd=1)
    owner = actors["owner"]
    cid = create_campaign(owner, MARKETING)
    assert generate(owner, cid).status_code == 201
    assert generate(owner, cid).status_code == 429
    config, _ = request.getfixturevalue(
        "postgres_migration_db" if request.config.getoption("--postgres-integration") else "migration_db"
    )
    with pytest.raises(RuntimeError, match="Creative data requires forward recovery"):
        command.downgrade(config, "d7b43a09f3ce")
    command.upgrade(config, "head")
    assert generate(owner, cid).status_code == 429
    spent, rows = reserve_state(security_engine)
    assert spent == len(rows) == len(provider.calls) == 1


@pytest.mark.parametrize("ledger", ["empty", "charged", "unresolved"])
def test_quota_downgrade_preserves_nonempty_ledger(request, ledger):
    config, engine = request.getfixturevalue(
        "postgres_migration_db" if request.config.getoption("--postgres-integration") else "migration_db"
    )
    command.upgrade(config, "f42bc913a6e0")
    if ledger == "empty":
        command.downgrade(config, "d7b43a09f3ce")
        assert not inspect(engine).has_table("generation_reservations")
        command.upgrade(config, "f42bc913a6e0")
        assert reserve_state(engine) == (0, [])
        return

    now = datetime(2030, 6, 1, tzinfo=timezone.utc)
    with Session(engine) as db, db.begin():
        if ledger == "charged":
            db.get(GenerationQuotaState, 1).spent_microusd = 5_000_000
        db.add(GenerationReservation(
            id=UUID(int=100), user_id=UUID(int=1), business_id=UUID(int=2),
            window_start=now, reserved_at=now, review_after=now + timedelta(minutes=5),
            released_at=now if ledger == "charged" else None,
            charge_microusd=5_000_000 if ledger == "charged" else 1,
        ))
    with pytest.raises(RuntimeError, match="Generation quota downgrade requires an empty ledger"):
        command.downgrade(config, "d7b43a09f3ce")
    command.upgrade(config, "f42bc913a6e0")
    spent, rows = reserve_state(engine)
    assert spent == (5_000_000 if ledger == "charged" else 0)
    assert len(rows) == 1 and rows[0].id == UUID(int=100)
    assert (rows[0].released_at is not None) == (ledger == "charged")
