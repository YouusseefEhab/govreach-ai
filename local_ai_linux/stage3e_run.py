"""Run only the independently authorized disposable Stage 3E cases under a watchdog."""

import argparse
import json
import os
from pathlib import Path
from secrets import token_hex
from tempfile import TemporaryDirectory
from time import monotonic, time

from scripts.isolated_database import test_database_url

from .bundle import HERE
from .gpu_worker_adapter import DisposablePreflight, Docker, disposable_cluster_id
from .stage3e_approval import assert_unused, committed_revision, consume, initialize_ledger, isolation_id, ledger_path, machine_id, read_approval
from .stage3e_watchdog import run_bounded


CLEANUP_RESERVE_SECONDS = 60


def _describe(root, postgres):
    url = test_database_url()
    if url.host != "127.0.0.1" or url.username != "marketpilot_test":
        raise ValueError("Use the exact Stage 3E disposable PostgreSQL endpoint")
    with TemporaryDirectory(prefix="marketpilot-stage3e-docker-") as config:
        docker = Docker(Path(config))
        system_id = disposable_cluster_id(docker, postgres, url.port)
    print(json.dumps({"commit": committed_revision(), "host_id": machine_id(), "daemon_id": docker.daemon_id,
                      "postgres_id": postgres, "system_id": system_id, "endpoint": f"{url.host}:{url.port}",
                      "root": str(root), "root_id": isolation_id(root), "ledger_path": str(ledger_path())}))


def _verify(review):
    approval = read_approval(review)
    assert_unused(approval)
    url = test_database_url()
    if approval.endpoint != f"{url.host}:{url.port}":
        raise ValueError("Stage 3E approval database endpoint differs")
    target = DisposablePreflight(approval.daemon_id, approval.postgres_id, approval.system_id, url.port,
                                 approval.assert_current)
    target.check_target(url)
    return approval


def _run(review, model):
    start = monotonic()
    started = time()
    approval = _verify(review)
    budget = min(approval.wall_seconds, approval.expires - started)
    if monotonic() - start >= budget - CLEANUP_RESERVE_SECONDS:
        raise TimeoutError("Stage 3E preflight deadline expired before launch")
    # Reserve a fresh fixture path without letting pytest delete a pre-existing one.
    temp_parent = approval.root / "fixtures"
    temp_parent.mkdir(mode=0o700)
    token = token_hex(32)
    consume(approval, token, started + budget)
    environment = dict(os.environ)
    for name in ("PYTEST_ADDOPTS", "PYTEST_PLUGINS", "MARKETPILOT_STAGE3E_POSTGRES_ID"):
        environment.pop(name, None)
    environment.update({"PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1", "PYTHONDONTWRITEBYTECODE": "1",
                        "PYTHONPATH": os.pathsep.join((str(HERE.parent / "backend"), str(HERE.parent))),
                        "MARKETPILOT_STAGE3E_RUN": "1", "MARKETPILOT_STAGE3E_REVIEW": str(review),
                        "MARKETPILOT_STAGE3E_MODEL": str(model), "MARKETPILOT_STAGE3E_WATCHDOG_TOKEN": token})
    selection = "disposable_hardware" if len(approval.cases) == 2 else "disposable_hardware and one-reviewed-draft"
    arguments = ["-xq", "-s", "-p", "no:cacheprovider",
                 "--basetemp", str(temp_parent / "pytest"), "--postgres-integration", "tests/test_creative_gpu.py",
                 "-k", selection]
    return run_bounded("pytest", arguments, cwd=HERE.parent / "backend", environment=environment, deadline=start + budget)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("init-ledger")
    describe = commands.add_parser("describe")
    describe.add_argument("--root", required=True, type=Path)
    describe.add_argument("--postgres", required=True)
    verify = commands.add_parser("verify")
    verify.add_argument("--review", required=True, type=Path)
    run = commands.add_parser("run")
    run.add_argument("--review", required=True, type=Path)
    run.add_argument("--model", required=True, type=Path)
    args = parser.parse_args()
    if args.command == "init-ledger":
        print(initialize_ledger())
    elif args.command == "describe":
        _describe(args.root, args.postgres)
    elif args.command == "verify":
        approval = _verify(args.review)
        print(json.dumps({"approval_id": approval.approval_id, "cases": approval.cases, "verified": True, "consumed": False}))
    else:
        return _run(args.review, args.model)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
