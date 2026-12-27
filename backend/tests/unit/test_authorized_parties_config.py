from ipaddress import ip_network

import pytest
from pydantic import ValidationError

from app.config import Settings

BASE = {
    "DATABASE_URL": "postgresql://user:pass@localhost/test_db",
}


def test_authorized_parties_default_to_normalized_frontend_origin():
    configured = Settings(**BASE, FRONTEND_URL="HTTP://LOCALHOST:5173/")
    assert configured.FRONTEND_URL == "http://localhost:5173"
    assert configured.CLERK_AUTHORIZED_PARTIES_LIST == [
        "http://localhost:5173",
        "http://127.0.0.1:5173",
    ]


def test_authorized_parties_accept_multiple_exact_origins():
    configured = Settings(
        **BASE,
        FRONTEND_URL="https://app.example.com",
        CLERK_AUTHORIZED_PARTIES="https://app.example.com, https://preview.example.com:444",
    )
    assert configured.CLERK_AUTHORIZED_PARTIES_LIST == [
        "https://app.example.com",
        "https://preview.example.com:444",
    ]


def test_computed_lists_are_cached_after_first_access():
    configured = Settings(**BASE, FRONTEND_URL="http://localhost:5173")
    cors = configured.CORS_ORIGINS_LIST
    parties = configured.CLERK_AUTHORIZED_PARTIES_LIST
    hostnames = configured.TURNSTILE_ALLOWED_HOSTNAMES_LIST
    networks = configured.TRUSTED_PROXY_NETWORKS

    assert configured.CORS_ORIGINS_LIST is cors
    assert configured.CLERK_AUTHORIZED_PARTIES_LIST is parties
    assert configured.TURNSTILE_ALLOWED_HOSTNAMES_LIST is hostnames
    assert configured.TRUSTED_PROXY_NETWORKS is networks


def test_changing_a_source_field_invalidates_its_cached_lists():
    configured = Settings(
        **BASE,
        FRONTEND_URL="http://localhost:5173",
        TURNSTILE_ALLOWED_HOSTNAMES="cronos.pt",
    )
    first_cors = configured.CORS_ORIGINS_LIST
    first_parties = configured.CLERK_AUTHORIZED_PARTIES_LIST
    first_hostnames = configured.TURNSTILE_ALLOWED_HOSTNAMES_LIST
    first_networks = configured.TRUSTED_PROXY_NETWORKS

    configured.CORS_ORIGINS = "https://app.example.com"
    configured.CLERK_AUTHORIZED_PARTIES = "https://app.example.com"
    configured.TURNSTILE_ALLOWED_HOSTNAMES = "forms.cronos.pt"
    configured.TRUSTED_PROXY_IPS = "10.0.0.0/8"

    assert configured.CORS_ORIGINS_LIST == ["https://app.example.com"]
    assert configured.CORS_ORIGINS_LIST is not first_cors
    assert configured.CLERK_AUTHORIZED_PARTIES_LIST == [
        "https://app.example.com",
        "http://localhost:5173",
        "http://127.0.0.1:5173",
    ]
    assert configured.CLERK_AUTHORIZED_PARTIES_LIST is not first_parties
    assert configured.TURNSTILE_ALLOWED_HOSTNAMES_LIST == ["forms.cronos.pt"]
    assert configured.TURNSTILE_ALLOWED_HOSTNAMES_LIST is not first_hostnames
    assert configured.TRUSTED_PROXY_NETWORKS == [ip_network("10.0.0.0/8")]
    assert configured.TRUSTED_PROXY_NETWORKS is not first_networks


def test_changing_environment_or_frontend_invalidates_dependent_lists():
    configured = Settings(**BASE, FRONTEND_URL="http://localhost:5173")
    first_cors = configured.CORS_ORIGINS_LIST
    first_parties = configured.CLERK_AUTHORIZED_PARTIES_LIST

    configured.ENVIRONMENT = "staging"
    assert configured.CORS_ORIGINS_LIST != first_cors
    assert configured.CLERK_AUTHORIZED_PARTIES_LIST != first_parties

    configured.FRONTEND_URL = "https://app.example.com"
    assert configured.CORS_ORIGINS_LIST == ["https://app.example.com"]
    assert configured.CLERK_AUTHORIZED_PARTIES_LIST == ["https://app.example.com"]


@pytest.mark.parametrize("clock_skew_ms", [-1, 60_001])
def test_clerk_clock_skew_must_be_bounded(clock_skew_ms):
    with pytest.raises(ValidationError, match="CLERK_CLOCK_SKEW_MS"):
        Settings(
            **BASE,
            FRONTEND_URL="https://app.example.com",
            CLERK_CLOCK_SKEW_MS=clock_skew_ms,
        )


@pytest.mark.parametrize("timeout_seconds", [0, 31])
def test_clerk_access_timeout_must_be_bounded(timeout_seconds):
    with pytest.raises(ValidationError, match="CLERK_ACCESS_TIMEOUT_SECONDS"):
        Settings(
            **BASE,
            FRONTEND_URL="https://app.example.com",
            CLERK_ACCESS_TIMEOUT_SECONDS=timeout_seconds,
        )


@pytest.mark.parametrize(
    "parties",
    [
        "https://*.example.com",
        "https://app.example.com/path",
        "https://app.example.com?x=1",
        "https://other.example.com",
    ],
)
def test_invalid_or_mismatched_authorized_parties_fail_startup(parties):
    with pytest.raises(ValidationError):
        Settings(
            **BASE,
            FRONTEND_URL="https://app.example.com",
            CLERK_AUTHORIZED_PARTIES=parties,
        )
