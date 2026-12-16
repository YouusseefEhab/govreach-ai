"""External single-use operator command. No HTTP route can invoke this launcher."""

import argparse
from getpass import getpass
import json
import os
from pathlib import Path
from secrets import token_hex
import sys
from time import monotonic, time

from app.core.security import hash_password
from scripts.isolated_database import TEST_URL_ENV, test_database_url

from . import stage3e_approval as base
from .browser_approval import bindings, read_browser, signing_bytes
from .bundle import HERE
from .gpu_worker_adapter import DisposablePreflight
from .stage3e_watchdog import run_bounded


def target(grant):
    approval = grant.approval
    url = test_database_url()
    if approval.endpoint != f"{url.host}:{url.port}":
        raise ValueError("Browser database endpoint differs")
    proof = DisposablePreflight(approval.daemon_id, approval.postgres_id, approval.system_id, url.port, grant.check)
    proof.check_target(url)
    return proof


def verify(path):
    grant = read_browser(path)
    base.assert_unused(grant.approval)
    if any(grant.media.iterdir()):
        raise ValueError("New private media directory required")
    base._external(grant.approval.root / "https.key")
    target(grant)
    return grant


def run(path, model):
    if not sys.stdin.isatty():
        raise ValueError("Interactive operator console required")
    original = verify(path)
    password = getpass("New disposable owner passphrase (20-100 characters): ")
    if not 20 <= len(password.strip()) <= 100 or password != password.strip():
        raise ValueError("Invalid disposable passphrase length")
    password_hash = hash_password(password)
    del password
    start, now = monotonic(), time()
    grant = verify(path)
    if grant != original:
        raise ValueError("Browser grant changed during operator setup")
    a = grant.approval
    budget = min(a.wall_seconds, a.expires - now)
    if monotonic() - start >= budget - 60:
        raise TimeoutError("Insufficient approved time")
    scratch = a.root / "browser-fixtures"
    scratch.mkdir(mode=0o700)
    token = token_hex(32)
    env = {k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR", "PATH", "TEMP", "TMP", "USERPROFILE",
                                      "LOCALAPPDATA", "APPDATA", "PROGRAMDATA", "COMSPEC", "PATHEXT", TEST_URL_ENV)
           if k in os.environ}
    env.update(PYTEST_DISABLE_PLUGIN_AUTOLOAD="1", MARKETPILOT_STAGE3E_WATCHDOG_TOKEN=token,
               MP_BROWSER_ENVELOPE=str(path), MP_BROWSER_MODEL=str(model), MP_BROWSER_OWNER_HASH=password_hash)
    base.consume(a, token, now + budget)
    return run_bounded("pytest", ["-xqs", "--tb=no", "-p", "no:cacheprovider", "--basetemp", str(scratch / "pytest"),
                                  "tests/browser_gpu_case.py::test_single_browser_draft"],
                       cwd=HERE.parent / "backend", environment=env, deadline=start + budget)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("bindings").add_argument("--root", required=True, type=Path)
    sign = commands.add_parser("signing-bytes")
    sign.add_argument("--payload", required=True, type=Path)
    sign.add_argument("--out", required=True, type=Path)
    for name in ("verify", "run"):
        command = commands.add_parser(name)
        command.add_argument("--review", required=True, type=Path)
        if name == "run":
            command.add_argument("--model", required=True, type=Path)
    args = parser.parse_args()
    if args.action == "bindings":
        print(json.dumps(bindings(args.root)))
    elif args.action == "signing-bytes":
        data = signing_bytes(args.payload)
        base._external(args.out.parent, directory=True)
        with args.out.open("xb") as target_file:
            target_file.write(data)
    elif args.action == "verify":
        verify(args.review)
        print("Verified unused browser grant. No GPU execution.")
    else:
        return run(args.review, args.model)


if __name__ == "__main__":
    raise SystemExit(main())
