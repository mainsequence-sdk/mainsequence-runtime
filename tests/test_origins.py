from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.testclient import TestClient

from mainsequence_runtime import (
    OriginPolicyError,
    cors_origin_rules,
    normalize_allowed_origins,
    normalize_request_origin,
    origin_policy_allows,
)

ORIGIN_VECTORS: dict[str, Any] = json.loads(
    (Path(__file__).resolve().parent / "compatibility" / "origin-vectors.json").read_text(
        encoding="utf-8"
    )
)
SITE_ORIGIN = "https://a13f2158-2f2d-4aa2-887f-96d725d9f30f.sites.example.org"


@pytest.mark.parametrize("vector", ORIGIN_VECTORS["normalization"])
def test_origin_vectors_normalization(vector: dict[str, str]) -> None:
    assert normalize_allowed_origins([vector["input"]]) == [vector["expected"]]


@pytest.mark.parametrize("origin", ORIGIN_VECTORS["invalid"])
def test_origin_vectors_invalid(origin: str) -> None:
    with pytest.raises(OriginPolicyError):
        normalize_allowed_origins([origin])


@pytest.mark.parametrize("vector", ORIGIN_VECTORS["matches"])
def test_origin_vectors_matches(vector: dict[str, Any]) -> None:
    assert origin_policy_allows(vector["policy"], vector["origin"]) is vector["allowed"]


def test_normalizes_and_deduplicates_canonical_values() -> None:
    assert normalize_allowed_origins(
        [
            " HTTPS://EXAMPLE.COM/ ",
            "https://example.com",
            "https://*.sites.example.org",
        ]
    ) == [
        "https://example.com",
        "https://*.sites.example.org",
    ]


@pytest.mark.parametrize(
    "origin",
    [
        "*",
        "ftp://example.com",
        "https://user@example.com",
        "https://example.com/path",
        "https://example.com?query=1",
        "https://example.com#fragment",
        "https://*.127.0.0.1",
        "https://nested.*.example.com",
    ],
)
def test_rejects_malformed_and_universal_values(origin: str) -> None:
    with pytest.raises(OriginPolicyError):
        normalize_allowed_origins([origin])


def test_wildcard_matches_one_leftmost_label_with_exact_scheme_and_port() -> None:
    policy = ["https://*.example.com:8443"]

    assert origin_policy_allows(policy, "HTTPS://APP.EXAMPLE.COM:8443/")
    for origin in (
        "https://example.com:8443",
        "https://nested.app.example.com:8443",
        "http://app.example.com:8443",
        "https://app.example.com",
    ):
        assert not origin_policy_allows(policy, origin), origin


def test_request_origin_must_be_concrete() -> None:
    with pytest.raises(OriginPolicyError):
        normalize_request_origin("https://*.example.com")


def test_policy_enforces_count_and_length_bounds() -> None:
    with pytest.raises(OriginPolicyError):
        normalize_allowed_origins([f"https://host-{index}.example.com" for index in range(33)])
    with pytest.raises(OriginPolicyError):
        normalize_allowed_origins(["https://" + "a" * 2049])
    with pytest.raises(OriginPolicyError):
        normalize_allowed_origins("https://example.com")  # type: ignore[arg-type]


# CORS options, as the platform's former launcher computed them.


def test_partitions_exact_and_wildcard_origins() -> None:
    exact_origins, allow_origin_regex = cors_origin_rules(
        ["http://localhost:5173", "https://*.sites.example.org"]
    )

    assert exact_origins == ["http://localhost:5173"]
    assert allow_origin_regex is not None
    assert re.fullmatch(allow_origin_regex, SITE_ORIGIN) is not None


def test_wildcard_matches_exactly_one_hostname_label() -> None:
    _, allow_origin_regex = cors_origin_rules(["https://*.sites.example.org"])

    assert allow_origin_regex is not None
    for origin in (
        "https://sites.example.org",
        "https://nested.example.sites.example.org",
        "https://example.sites.example.org.evil.example",
    ):
        assert re.fullmatch(allow_origin_regex, origin) is None, origin


def test_wildcard_origin_passes_real_cors_preflight() -> None:
    exact_origins, allow_origin_regex = cors_origin_rules(["https://*.sites.example.org"])
    app = FastAPI()
    app.add_middleware(
        CORSMiddleware,
        allow_origins=exact_origins,
        allow_origin_regex=allow_origin_regex,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    response = TestClient(app).options(
        "/",
        headers={
            "Origin": SITE_ORIGIN,
            "Access-Control-Request-Method": "GET",
            "Access-Control-Request-Headers": "authorization,x-resource-release-uid",
        },
    )

    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == SITE_ORIGIN
    assert "x-resource-release-uid" in response.headers["access-control-allow-headers"]


def test_combines_multiple_wildcard_origins() -> None:
    exact_origins, allow_origin_regex = cors_origin_rules(
        ["https://*.sites.example.org", "https://*.apps.example.org"]
    )

    assert exact_origins == []
    assert allow_origin_regex is not None
    for origin in ("https://example.sites.example.org", "https://example.apps.example.org"):
        assert re.fullmatch(allow_origin_regex, origin) is not None


def test_rejects_universal_wildcard() -> None:
    with pytest.raises(OriginPolicyError):
        cors_origin_rules(["*"])


def test_normalizes_exact_origins() -> None:
    assert cors_origin_rules([" HTTPS://EXAMPLE.COM/ "]) == (["https://example.com"], None)


@pytest.mark.parametrize(
    "origin",
    [
        "https://prefix*.sites.example.org",
        "https://*.*.example.org",
        "https://*.sites.example.org/path",
        "*.sites.example.org",
    ],
)
def test_rejects_unsafe_wildcard_forms(origin: str) -> None:
    with pytest.raises(OriginPolicyError):
        cors_origin_rules([origin])


def test_rejects_out_of_range_wildcard_port() -> None:
    with pytest.raises(OriginPolicyError):
        cors_origin_rules(["https://*.sites.example.org:65536"])
