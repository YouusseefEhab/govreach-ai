"""Check Git candidates for excluded artifacts and obvious credentials.

This is a focused repository guard, not a complete secret-scanning product.
"""

import json
from pathlib import Path
import re
import subprocess

from dotenv import dotenv_values


ROOT = Path(__file__).resolve().parents[1]
EXCLUDED_PARTS = {
    "node_modules", ".venv", "venv", ".venv-ci", "__pycache__", ".pytest_cache", "dist", ".git",
    ".certs", ".direnv", "secrets", "db-backups", "backups",
}
PRIVATE_NAMES = {".envrc", ".pgpass", "pgpass.conf", "service-account.json"}
PRIVATE_SUFFIXES = (
    ".pem", ".key", ".crt", ".cer", ".pfx", ".p12", ".dump", ".pgdump", ".backup",
    ".sql.gz", ".dump.sql", ".backup.sql", ".sqlite", ".sqlite3", ".db", ".secret.json",
)
TOKEN_PATTERNS = [
    re.compile(rb"AIza[0-9A-Za-z_-]{30,}"),
    re.compile(rb"ghp_[0-9A-Za-z]{30,}"),
    re.compile(rb"github_pat_[0-9A-Za-z_]{40,}"),
    re.compile(rb"sk-proj-[0-9A-Za-z_-]{20,}"),
    re.compile(rb"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"),
]


def is_excluded(path: Path) -> bool:
    name = path.name.lower()
    return (
        bool({part.lower() for part in path.parts} & EXCLUDED_PARTS) or
        name in PRIVATE_NAMES or name.endswith(PRIVATE_SUFFIXES) or
        (name.startswith("client_secret_") and name.endswith(".json")) or
        (name.startswith(".env") and name != ".env.example") or
        path.parts[:2] in {("data", "raw"), ("data", "processed"), ("data", "tmp")}
    )


def has_mail_keyring(data: bytes) -> bool:
    if not data.removeprefix(b"\xef\xbb\xbf").lstrip().startswith(b"{"):
        return False
    try:
        document = json.loads(data)
    except (ValueError, RecursionError):
        return False
    if not isinstance(document, dict) or not isinstance(document.get("active"), str):
        return False
    keys = document.get("keys")
    return isinstance(keys, dict) and any(
        isinstance(key, str) and re.fullmatch(r"[A-Za-z0-9_-]{43}", key) for key in keys.values()
    )


def main():
    result = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"],
        cwd=ROOT, capture_output=True, check=True,
    )
    paths = sorted(set(result.stdout.decode("utf-8").split("\0")) - {""})
    local_values = dotenv_values(ROOT / ".env") if (ROOT / ".env").exists() else {}
    secrets = [
        value.encode("utf-8") for name, value in local_values.items()
        if name in {"GEMINI_API_KEY", "OPENAI_API_KEY", "JWT_SECRET"} and value and len(value) >= 12
    ]
    findings = []
    for name in paths:
        path = Path(name)
        if is_excluded(path):
            findings.append((name, "excluded local file"))
            continue
        absolute = ROOT / path
        if not absolute.is_file():
            continue
        data = absolute.read_bytes()
        if (any(pattern.search(data) for pattern in TOKEN_PATTERNS) or any(secret in data for secret in secrets)
                or has_mail_keyring(data)):
            findings.append((name, "possible credential; value suppressed"))
    if findings:
        for name, reason in findings:
            print(f"{name}: {reason}")
        return 1
    print(f"Repository guard passed for {len(paths)} Git candidates. Credential values were not printed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
