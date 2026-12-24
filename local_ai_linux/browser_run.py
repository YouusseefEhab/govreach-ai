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
from scripts.pillow_backport import verify_installed
from scripts.isolated_database import TEST_URL_ENV, test_database_url

from . import local_mvp, stage3e_approval as base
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


def verify(path, *, owner_only=False):
    verify_installed()
    grant = local_mvp.read_local_mvp(path) if owner_only else read_browser(path)
    base.assert_unused(grant.approval)
    if any(grant.media.iterdir()):
        raise ValueError("New private media directory required")
    base._external(grant.approval.root / "https.key")
    target(grant)
    return grant


def run(path, model, *, owner_only=False):
    if not sys.stdin.isatty():
        raise ValueError("Interactive operator console required")
    original = verify(path, owner_only=owner_only)
    password = getpass("New disposable owner passphrase (20-100 characters): ")
    if not 20 <= len(password.strip()) <= 100 or password != password.strip():
        raise ValueError("Invalid disposable passphrase length")
    password_hash = hash_password(password)
    del password
    start, now = monotonic(), time()
    grant = verify(path, owner_only=owner_only)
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
    # Never inherit policy selection from the calling environment or the grant.
    if owner_only:
        env["MP_BROWSER_LOCAL_MVP"] = "1"
    base.consume(a, token, now + budget)
    return run_bounded("pytest", ["-xqs", "--tb=no", "-p", "no:cacheprovider", "--basetemp", str(scratch / "pytest"),
                                  "tests/browser_gpu_case.py::test_single_browser_draft"],
                       cwd=HERE.parent / "backend", environment=env, deadline=start + budget)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("bindings").add_argument("--root", required=True, type=Path)
    sign = commands.add_parser("signing-bytes", allow_abbrev=False)
    sign.add_argument("--local-mvp", action="store_true")
    sign.add_argument("--payload", required=True, type=Path)
    sign.add_argument("--out", required=True, type=Path)
    for name in ("verify", "run"):
        command = commands.add_parser(name, allow_abbrev=False)
        command.add_argument("--local-mvp", action="store_true")
        command.add_argument("--review", required=True, type=Path)
        if name == "run":
            command.add_argument("--model", required=True, type=Path)
    args = parser.parse_args()
    if args.action == "bindings":
        print(json.dumps(bindings(args.root)))
    elif args.action == "signing-bytes":
        data = local_mvp.signing_bytes(args.payload) if args.local_mvp else signing_bytes(args.payload)
        base._external(args.out.parent, directory=True)
        with args.out.open("xb") as target_file:
            target_file.write(data)
    elif args.action == "verify":
        verify(args.review, owner_only=args.local_mvp)
        print("Verified unused browser grant. No GPU execution.")
    else:
        return run(args.review, args.model, owner_only=args.local_mvp)


if __name__ == "__main__":
    raise SystemExit(main())
