"""Approval and pre-DDL regressions. These tests never launch a GPU runtime."""

from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
from secrets import token_hex
import sqlite3
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep, time
from types import SimpleNamespace
from uuid import uuid4

from alembic import command
from alembic.config import Config
import pytest
from sqlalchemy import create_engine, event, text

from app.core.config import settings
import postgres_integration
from test_creative_gpu import gpu_module


def test_ed25519_verifies_known_vector_and_rejects_a_modified_message(gpu_module):
    from local_ai_linux.stage3e_approval import _verify_signature

    # RFC 8032 section 7.1, public key and signature for the empty message.
    key = bytes.fromhex("d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a")
    sig = bytes.fromhex("e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e06522490155"
                        "5fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b")
    _verify_signature(key, sig, b"")
    with pytest.raises(ValueError, match="Invalid Stage 3E signature"):
        _verify_signature(key, sig, b"modified")


def test_scope_tamper_and_replay_fail_closed(gpu_module, tmp_path, monkeypatch):
    from local_ai_linux import stage3e_approval as approval

    ledger = tmp_path / "state" / "runs.sqlite3"
    monkeypatch.setattr(approval, "ledger_path", lambda: ledger)
    ledger_id = approval.initialize_ledger()
    with pytest.raises(FileExistsError):
        approval.initialize_ledger()
    approval_id = uuid4().hex
    root = tmp_path / ("marketpilot-stage3e-run-" + approval_id)
    root.mkdir()
    path = tmp_path / "synthetic-envelope.json"
    commit, host = "1" * 40, "2" * 64
    fake_keys = [b"a" * 32, b"b" * 32]
    monkeypatch.setattr(approval, "committed_revision", lambda: commit)
    device = uuid4()
    monkeypatch.setattr(approval, "_host_binding", lambda: (host, device))
    monkeypatch.setattr(approval, "REVIEWERS", {sha256(fake_keys[0]).hexdigest(): "synthetic reviewer"})
    monkeypatch.setattr(approval, "OWNERS", {sha256(fake_keys[1]).hexdigest(): "synthetic owner"})
    # This is an isolated parser probe. These bytes are not keys or valid signatures.
    monkeypatch.setattr(approval, "_verify_signature", lambda *_: None)
    payload = {"approval_id": approval_id, "scope": approval.SCOPE, "commit": commit, "host_id": host,
               "image": approval.REAL_CONTAINER_CANDIDATE.image, "profile_digest": approval.REAL_CONTAINER_CANDIDATE.digest,
               "daemon_id": "simulated", "postgres_id": "3" * 64, "system_id": "1", "endpoint": "127.0.0.1:65000",
               "root": str(root), "root_id": approval.isolation_id(root), "ledger_id": ledger_id,
               "cases": approval.CASES, "wall_seconds": 900,
               "expires_at": (datetime.now(timezone.utc) + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ"),
               "independent_reviewer": {"identity": "synthetic reviewer", "decision": "approved"},
               "project_owner": {"identity": "synthetic owner", "decision": "accepted"}}
    signatures = dict(zip(("independent_reviewer", "project_owner"),
                          ({"public_key": key.hex(), "signature": "0" * 128} for key in fake_keys)))
    raw = json.dumps({"payload": payload, "signatures": signatures})
    path.write_text(raw, encoding="ascii")
    grant = approval.read_approval(path)
    token = "4" * 64
    approval.consume(grant, token, time() + 200)
    with pytest.raises(ValueError, match="already been consumed"):
        approval.consume(approval.read_approval(path), "5" * 64, time() + 200)
    with pytest.raises(ValueError, match="bounded approval launcher"):
        approval.launched_deadline(grant)
    monkeypatch.setenv("MARKETPILOT_STAGE3E_WATCHDOG_TOKEN", token)
    parent_pid = os.getpid()
    monkeypatch.setattr(approval.os, "getppid", lambda: parent_pid)
    assert approval.launched_deadline(grant) > time()
    with monkeypatch.context() as child:
        child.setattr(approval.os, "getpid", lambda: parent_pid + 1)
        with pytest.raises(ValueError, match="claim does not match"):
            approval.launched_deadline(grant)
    path.write_text(raw + "\n", encoding="ascii")
    with pytest.raises(ValueError, match="edited"):
        grant.assert_current()
    path.write_text(json.dumps({"payload": {**payload, "host_id": "wrong"}, "signatures": signatures}), encoding="ascii")
    with pytest.raises(ValueError, match="scope"):
        approval.read_approval(path)
    path.write_text(raw, encoding="ascii")
    root.rename(tmp_path / "old-root")
    root.mkdir()
    with pytest.raises(ValueError, match="isolation directory"):
        grant.assert_current()


@pytest.mark.skipif(os.name != "nt" or sys.prefix == sys.base_prefix, reason="Windows venv redirector")
@pytest.mark.parametrize("redirector", [True, False], ids=["original-rejected", "direct-accepted"])
def test_watchdog_windows_venv_parent_claim(gpu_module, tmp_path, monkeypatch, redirector):
    from local_ai_linux import stage3e_approval as approval, stage3e_watchdog as watchdog

    ledger = tmp_path / "state" / "runs.sqlite3"
    monkeypatch.setattr(approval, "ledger_path", lambda: ledger)
    grant = SimpleNamespace(ledger_id=approval.initialize_ledger(), approval_id=uuid4().hex,
                            fingerprint=token_hex(32), expires=time() + 120, assert_current=lambda: None)
    env = {key: os.environ[key] for key in ("SYSTEMROOT", "WINDIR", "PATH", "TEMP", "TMP") if key in os.environ}
    env["MARKETPILOT_STAGE3E_WATCHDOG_TOKEN"] = token_hex(32)
    approval.consume(grant, env["MARKETPILOT_STAGE3E_WATCHDOG_TOKEN"], time() + 60)
    if redirector:
        # Reproduce only the former executable choice, with identical supervision.
        monkeypatch.setattr(watchdog, "_interpreter", lambda environment: (sys.executable, environment))
    probe = tmp_path / "parent_probe.py"
    probe.write_text("""
import json, os, sys, pytest
from pathlib import Path
from types import SimpleNamespace
repo, ledger, grant = sys.argv[1:]
sys.path[:0] = [repo, str(Path(repo) / "backend")]
from local_ai_linux import stage3e_approval as approval
approval.ledger_path = lambda: Path(ledger)
assert Path(pytest.__file__).is_relative_to(sys.prefix)
Path("observed.json").write_text(json.dumps([os.getpid(), os.getppid(), sys.prefix, sys.executable,
                                             sys._base_executable]), encoding="ascii")
try:
    approval.launched_deadline(SimpleNamespace(**json.loads(grant)))
except ValueError as exc:
    if str(exc) != "Stage 3E watchdog or replay claim does not match":
        raise
    raise SystemExit(42)
""", encoding="ascii")
    fields = {k: getattr(grant, k) for k in ("ledger_id", "approval_id", "fingerprint", "expires")}
    args = [str(Path(__file__).resolve().parents[2]), str(ledger), json.dumps(fields)]
    result = watchdog.run_bounded(probe.stem, args, cwd=tmp_path, environment=env, deadline=monotonic() + 20)
    assert result == (42 if redirector else 0)
    pid, parent, *identity = json.loads((tmp_path / "observed.json").read_text(encoding="ascii"))
    assert identity == [sys.prefix, sys.executable, sys._base_executable]
    assert (parent == os.getpid()) == (not redirector)
    with sqlite3.connect(ledger) as db:
        assert db.execute("SELECT pid, child FROM claims").fetchall() == [(os.getpid(), None if redirector else pid)]
    with pytest.raises(ValueError, match="already been consumed"):
        approval.assert_unused(grant)


@pytest.mark.skipif(os.name != "nt" or sys.prefix == sys.base_prefix, reason="Windows venv redirector")
def test_watchdog_rejects_venv_override(gpu_module):
    from local_ai_linux.stage3e_watchdog import _interpreter

    with pytest.raises(ValueError, match="interpreter configuration"):
        _interpreter({"__PyVenv_Launcher__": "unexpected.exe"})


@pytest.mark.skipif(os.name != "nt", reason="Windows Job Object verification")
def test_watchdog_bounds_the_test_process_and_its_children(gpu_module, tmp_path):
    from local_ai_linux.stage3e_watchdog import run_bounded

    probe = tmp_path / "synthetic_watchdog_probe.py"
    probe.write_text(
        "import pathlib, subprocess, sys, time\n"
        "subprocess.Popen([sys.executable, '-B', '-c', "
        "\"import pathlib,time; time.sleep(4); pathlib.Path('late').touch()\"])\n"
        "pathlib.Path('started').touch()\n"
        "time.sleep(20)\n", encoding="ascii",
    )
    start = monotonic()
    result = run_bounded(probe.stem, [], cwd=tmp_path, environment=dict(os.environ, PYTHONPATH=str(tmp_path)),
                         deadline=start + 2)
    assert result == 124 and monotonic() - start < 8
    assert (tmp_path / "started").is_file()
    sleep(3)  # The synthetic descendant would have written its marker by now.
    assert not (tmp_path / "late").exists()


@pytest.fixture
def disposable_target(request, gpu_module):
    if not request.config.getoption("--postgres-integration"):
        pytest.skip("Explicit disposable PostgreSQL is required")
    ident = os.environ.get("MARKETPILOT_STAGE3E_TEST_POSTGRES_ID")
    if not ident:
        pytest.skip("Requires the newly provisioned Stage 3E test container ID")
    url = postgres_integration.postgres_test_url()
    with TemporaryDirectory(prefix="marketpilot-stage3e-negative-") as directory:
        docker = gpu_module.Docker(Path(directory))
        system = gpu_module.disposable_cluster_id(docker, ident, url.port)
        return url, gpu_module.DisposablePreflight(docker.daemon_id, ident, system, url.port, lambda: None)


@pytest.mark.parametrize("fault", ["approval", "daemon", "endpoint", "cluster", "changed_connection"])
def test_stage3e_failed_preflight_performs_zero_writes(disposable_target, gpu_module, monkeypatch, fault):
    from dataclasses import replace

    url, proof = disposable_target
    monitor = create_engine(url, hide_parameters=True)
    statements = []

    def snapshot():
        with monitor.connect() as connection:
            return connection.scalars(text("SELECT nspname FROM pg_catalog.pg_namespace ORDER BY nspname")).all()

    def track(engine_url, **kwargs):
        engine = create_engine(engine_url, **kwargs)

        @event.listens_for(engine, "before_cursor_execute")
        def record(_conn, _cursor, statement, *_):
            statements.append(statement.split(maxsplit=1)[0].upper())

        return engine

    monkeypatch.setattr(postgres_integration, "create_engine", track)

    def deny():
        raise ValueError("unverified synthetic approval")

    if fault == "approval":
        proof = replace(proof, assert_authorized=deny)
    elif fault == "daemon":
        proof = replace(proof, daemon_id="different-daemon")
    elif fault == "endpoint":
        proof = replace(proof, port=65000 if url.port != 65000 else 65001)
    elif fault in {"cluster", "changed_connection"}:
        proof = replace(proof, system_id="1" if proof.system_id != "1" else "2")
        if fault == "changed_connection":
            monkeypatch.setattr(gpu_module.DisposablePreflight, "check_target", lambda *_: None)
    try:
        before = snapshot()
        with pytest.raises(ValueError):
            with postgres_integration.isolated_postgres_schema(preflight=proof):
                pytest.fail("failed preflight reached schema setup")
        assert snapshot() == before
        assert statements == (["SELECT"] if fault == "changed_connection" else [])
    finally:
        monitor.dispose()


def test_stage3e_verified_connection_is_used_for_migrations(disposable_target, monkeypatch):
    _, proof = disposable_target
    with postgres_integration.isolated_postgres_schema(preflight=proof) as (_, engine):
        # A new engine from app settings would hit SQLite and fail this test.
        monkeypatch.setattr(settings, "database_url", "sqlite+pysqlite:///:memory:")
        cfg = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
        with engine.begin() as db:
            cfg.attributes["connection"] = db
            command.upgrade(cfg, "head")
            assert db.scalar(text("SELECT version_num FROM alembic_version")) == "8ea51c427b39"
