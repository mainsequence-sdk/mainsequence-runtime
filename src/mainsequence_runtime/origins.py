"""Origin rules shared by HTTP CORS and the WebSocket check.

An allowed origin is ``scheme://host[:port]``. A wildcard is allowed only as the
complete leftmost hostname label, as in ``https://*.example.com``; it matches
exactly one label, with the same scheme and port, and never the parent host.
"""

from __future__ import annotations

import ipaddress
import re
from collections.abc import Sequence
from urllib.parse import urlsplit

MAX_CORS_ALLOWED_ORIGINS = 32
MAX_CORS_ORIGIN_LENGTH = 2048

_DNS_LABEL_PATTERN = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?$")
_CORS_WILDCARD_ORIGIN_PATTERN = re.compile(
    r"^(?P<scheme>https?)://\*\.(?P<hostname>"
    r"[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+"
    r")(?::(?P<port>[0-9]{1,5}))?$"
)


class OriginPolicyError(ValueError):
    """Raised when an origin, or a list of allowed origins, is invalid."""


def _validate_hostname(hostname: str, *, wildcard: bool) -> None:
    candidate = hostname[2:] if wildcard else hostname
    try:
        ipaddress.ip_address(candidate)
    except ValueError:
        labels = candidate.split(".")
        if len(candidate) > 253 or any(not _DNS_LABEL_PATTERN.fullmatch(label) for label in labels):
            raise OriginPolicyError("Origin hostname is invalid.") from None
    else:
        if wildcard:
            raise OriginPolicyError("A wildcard origin cannot target an IP address.")


def normalize_origin(value: object) -> str:
    """Return one allowed origin in its normal form, or raise ``OriginPolicyError``."""

    origin = str(value or "").strip()
    if not origin:
        raise OriginPolicyError("Origins must not be blank.")
    if len(origin) > MAX_CORS_ORIGIN_LENGTH:
        raise OriginPolicyError(f"Origins cannot exceed {MAX_CORS_ORIGIN_LENGTH} characters.")

    try:
        parsed = urlsplit(origin)
        port = parsed.port
    except ValueError as exc:
        raise OriginPolicyError("Origin is invalid.") from exc

    scheme = parsed.scheme.lower()
    if scheme not in {"http", "https"}:
        raise OriginPolicyError("Origins must use http or https.")
    if parsed.username is not None or parsed.password is not None:
        raise OriginPolicyError("Origins cannot contain user information.")
    if parsed.path not in {"", "/"} or parsed.query or parsed.fragment:
        raise OriginPolicyError("Origins cannot contain a path, query string, or fragment.")

    hostname = str(parsed.hostname or "").lower()
    if not hostname:
        raise OriginPolicyError("Origins must contain a hostname.")
    if "*" in hostname:
        if hostname.count("*") != 1 or not hostname.startswith("*."):
            raise OriginPolicyError(
                "A wildcard is allowed only as the complete leftmost hostname label."
            )
        parent_domain = hostname[2:]
        if not parent_domain or "." not in parent_domain:
            raise OriginPolicyError(
                "A wildcard origin must target a fully qualified parent domain."
            )
        _validate_hostname(hostname, wildcard=True)
    else:
        _validate_hostname(hostname, wildcard=False)

    host = f"[{hostname}]" if ":" in hostname else hostname
    netloc = f"{host}:{port}" if port is not None else host
    return f"{scheme}://{netloc}"


def normalize_request_origin(value: object) -> str:
    """Return the ``Origin`` a request sent in its normal form; it cannot be a wildcard."""

    origin = normalize_origin(value)
    if "*" in str(urlsplit(origin).hostname or ""):
        raise OriginPolicyError("A request origin cannot contain a wildcard.")
    return origin


def normalize_allowed_origins(values: Sequence[object]) -> list[str]:
    """Return the allowed origins in normal form, without duplicates, in their order."""

    if isinstance(values, str | bytes) or not isinstance(values, Sequence):
        raise OriginPolicyError("Allowed origins must be a sequence.")
    if len(values) > MAX_CORS_ALLOWED_ORIGINS:
        raise OriginPolicyError(
            f"Allowed origins cannot contain more than {MAX_CORS_ALLOWED_ORIGINS} values."
        )

    normalized: list[str] = []
    for value in values:
        origin = normalize_origin(value)
        if origin not in normalized:
            normalized.append(origin)
    return normalized


def origin_policy_allows(allowed_origins: Sequence[object], origin: object) -> bool:
    """Return whether ``origin`` is one of ``allowed_origins`` or matches one of its wildcards."""

    normalized_origin = normalize_request_origin(origin)
    normalized_policy = normalize_allowed_origins(allowed_origins)
    origin_parts = urlsplit(normalized_origin)
    origin_hostname = str(origin_parts.hostname or "")

    for allowed_origin in normalized_policy:
        if allowed_origin == normalized_origin:
            return True

        allowed_parts = urlsplit(allowed_origin)
        allowed_hostname = str(allowed_parts.hostname or "")
        if not allowed_hostname.startswith("*."):
            continue
        if allowed_parts.scheme != origin_parts.scheme:
            continue
        if allowed_parts.port != origin_parts.port:
            continue

        parent_hostname = allowed_hostname[2:]
        if not origin_hostname.endswith(f".{parent_hostname}"):
            continue
        prefix = origin_hostname[: -(len(parent_hostname) + 1)]
        if prefix and "." not in prefix:
            return True

    return False


def cors_origin_rules(allowed_origins: Sequence[object]) -> tuple[list[str], str | None]:
    """Split allowed origins into Starlette CORS options.

    Return the exact origins, for ``allow_origins``, and one anchored regular
    expression for the wildcard origins, for ``allow_origin_regex`` (``None``
    when there is no wildcard). Raise ``OriginPolicyError`` for an invalid list.
    """

    exact_origins: list[str] = []
    wildcard_patterns: list[str] = []

    for origin in normalize_allowed_origins(allowed_origins):
        if "*" not in origin:
            exact_origins.append(origin)
            continue

        match = _CORS_WILDCARD_ORIGIN_PATTERN.fullmatch(origin)
        if match is None:
            raise OriginPolicyError(
                "Invalid wildcard CORS origin "
                f"{origin!r}. Wildcards must use the form "
                "'https://*.example.com' with '*' as the complete leftmost "
                "hostname label."
            )

        port = match.group("port")
        if port is not None and not 1 <= int(port) <= 65535:
            raise OriginPolicyError(
                f"Invalid wildcard CORS origin {origin!r}: port is out of range."
            )

        pattern = (
            rf"{re.escape(match.group('scheme'))}://"
            rf"[A-Za-z0-9-]+\.{re.escape(match.group('hostname'))}"
        )
        if port is not None:
            pattern += rf":{re.escape(port)}"
        wildcard_patterns.append(pattern)

    allow_origin_regex = None
    if wildcard_patterns:
        allow_origin_regex = rf"^(?:{'|'.join(wildcard_patterns)})$"

    return exact_origins, allow_origin_regex


__all__ = [
    "MAX_CORS_ALLOWED_ORIGINS",
    "MAX_CORS_ORIGIN_LENGTH",
    "OriginPolicyError",
    "cors_origin_rules",
    "normalize_allowed_origins",
    "normalize_origin",
    "normalize_request_origin",
    "origin_policy_allows",
]
