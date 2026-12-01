"""Shared checks for obvious credentials at the text-provider boundary."""

import re
from unicodedata import normalize

from app.providers.text import GenerationError


_CREDENTIAL = re.compile(
    r"""
    -----BEGIN[ ](?:[A-Z0-9]+[ ])*PRIVATE[ ]KEY(?:[ ]BLOCK)?-----
    | \b(?:AIza[A-Za-z0-9_-]{35}|sk-[A-Za-z0-9_-]{20,}
        |(?:sk|rk)_(?:live|test)_[A-Za-z0-9]{16,}|gh[pousr]_[A-Za-z0-9]{30,})(?![A-Za-z0-9_-])
    | \beyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{12,}\b
    | (?i:\bauthorization["']?[ ]*[:=][ ]*["']?(?:bearer|basic)[ ]+)[A-Za-z0-9._~+/-]{12,}
    | (?i:\bbearer[ ]+)(?=[A-Za-z0-9._~+/-]*[0-9._~+/-])[A-Za-z0-9._~+/-]{16,}
    | (?i:(?<![a-z0-9])(?:api[_ -]?key|client[_ -]?secret|access[_ -]?token|password))
        ["']?[ ]*[:=][ ]*["']?(?=[A-Za-z0-9._~+/=!@#-]*[0-9._~+/=!@#-])
        [A-Za-z0-9._~+/=!@#-]{12,}
    """,
    re.VERBOSE,
)
_AUTHORIZATION_VALUE = re.compile(r"""^["']?(?:bearer|basic) +[A-Za-z0-9._~+/-]{12,}""", re.IGNORECASE)
_HEADER_NAMES = {"authorization", "proxy-authorization"}
_PRINT_QUOTES = str.maketrans("‘’“”", "''\"\"")
_WHITESPACE = re.compile(r"\s+")
_MAX_DEPTH = 32
_MAX_NODES = 4096
_MAX_BYTES = 256 * 1024


class CredentialScanError(ValueError):
    """Input could not be screened within safe limits."""


def _normalized(value: str) -> str:
    # Normalize only for comparison. The original campaign text remains intact.
    return _WHITESPACE.sub(" ", normalize("NFKC", value).translate(_PRINT_QUOTES)).strip()


def _is_authorization_field(value: object) -> bool:
    return (
        isinstance(value, str) and len(value) <= 64
        and _normalized(value).strip("\"'").casefold() in _HEADER_NAMES
    )


def _scan(value: object) -> tuple[bool, str | None]:
    pending = [(value, 0, None, False)]
    visited = scanned_bytes = 0
    while pending:
        node, depth, field, authorization = pending.pop()
        visited += 1
        if depth > _MAX_DEPTH:
            raise CredentialScanError
        if isinstance(node, str):
            if len(node) > _MAX_BYTES - scanned_bytes:
                raise CredentialScanError
            try:
                scanned_bytes += len(node.encode("utf-8"))
            except UnicodeError:
                raise CredentialScanError from None
            if scanned_bytes > _MAX_BYTES:
                raise CredentialScanError
            candidate = _normalized(node)
            if _CREDENTIAL.search(candidate) or (authorization and _AUTHORIZATION_VALUE.match(candidate)):
                return True, field
        elif isinstance(node, dict):
            if visited + len(pending) + 2 * len(node) > _MAX_NODES:
                raise CredentialScanError
            for key, item in reversed(node.items()):
                if not isinstance(key, str):
                    raise CredentialScanError
                name = key if depth == 0 else field
                pending.append((item, depth + 1, name, _is_authorization_field(key)))
                pending.append((key, depth + 1, name, False))
        elif isinstance(node, (list, tuple)):
            if visited + len(pending) + len(node) > _MAX_NODES:
                raise CredentialScanError
            header_pair = len(node) == 2 and _is_authorization_field(node[0])
            pending.extend(
                (item, depth + 1, field, authorization or (header_pair and index == 1))
                for index, item in enumerate(node)
            )
        elif node is not None and not isinstance(node, (bool, int, float)):
            raise CredentialScanError
    return False, None


def contains_credential(value: object) -> bool:
    return _scan(value)[0]


def validate_provider_inputs(inputs: dict[str, object]) -> None:
    # Keys are fixed by generation code. Return the field name and never the matched value.
    try:
        matched, field = _scan(inputs)
    except CredentialScanError:
        raise GenerationError(422, "Generation input could not be safely screened") from None
    if matched:
        raise GenerationError(422, f"Remove credential-like text from {field} before generating a draft.")
