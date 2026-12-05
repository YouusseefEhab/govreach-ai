"""Local evidence for the private-pilot checklist. A local result cannot approve a release."""

import argparse
import json
from pathlib import Path
import re
import subprocess


ROOT = Path(__file__).resolve().parents[1]
EXTERNAL_CONTROLS = (
    "hosted_ci", "deployed_image_identity", "deployed_database_revision", "private_environment",
    "https_ingress", "certificate_validity", "firewall_isolation", "mail_recovery", "off_host_restore",
    "secret_custody", "operational_owner_signoff",
)


def release_report(candidate: str, head: str | None, clean: bool | None) -> dict:
    valid_sha = re.fullmatch(r"[0-9a-f]{40}", candidate) is not None
    return {
        "decision": "NO-GO",
        "candidate_sha": candidate if valid_sha else None,
        "candidate": "PASS" if valid_sha and candidate == head and clean is True
        else ("UNKNOWN" if head is None or clean is None else "FAIL"),
        "controls": dict.fromkeys(EXTERNAL_CONTROLS, "UNKNOWN"),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("candidate", help="Full Git commit SHA for the proposed release")
    args = parser.parse_args()
    head, clean = None, None
    try:
        def git(*parameters: str) -> str:
            return subprocess.check_output(["git", *parameters], text=True, cwd=ROOT, timeout=5).strip()

        head = git("rev-parse", "HEAD")
        clean = not git("--no-optional-locks", "status", "--porcelain", "--untracked-files=all")
    except (OSError, subprocess.SubprocessError):
        pass
    print(json.dumps(release_report(args.candidate, head, clean), sort_keys=True))
    raise SystemExit(1)


if __name__ == "__main__":
    main()
