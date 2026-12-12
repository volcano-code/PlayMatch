"""Synthetic peers and deterministic single-process throttling."""

import secrets
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
from fastapi import HTTPException, Request
from playmatch import security
from playmatch.security import RateLimiter, client_ip
from pydantic import SecretStr


def peer(ip, gateway, *, local=False, secret, extra=(), client=("192.0.2.4", 80)):
    settings = SimpleNamespace(
        playmatch_env="local" if local else "production",
        playmatch_proxy_secret=SecretStr(secret),
    )
    headers = [
        (b"x-forwarded-for", b"192.0.2.60"),
        (b"forwarded", b"for=203.0.113.2"),
        (b"x-real-ip", b"203.0.113.3"),
        *extra,
    ]
    if ip is not None:
        headers.append((b"x-playmatch-client-ip", ip.encode()))
    if gateway is not None:
        headers.append((b"x-playmatch-gateway", gateway.encode()))
    return Request(
        {
            "type": "http",
            "client": client,
            "headers": headers,
            "app": SimpleNamespace(state=SimpleNamespace(settings=settings)),
        }
    )


@pytest.fixture
def secret():
    return secrets.token_hex(32)


def test_local_client_uses_only_socket_peer(secret):
    assert client_ip(peer("203.0.113.1", secret, local=True, secret=secret)) == "192.0.2.4"
    assert client_ip(peer(None, None, local=True, secret=secret, client=None)) == "unknown"


@pytest.mark.parametrize(
    ("address", "canonical"),
    [
        ("198.51.100.3", "198.51.100.3"),
        ("::ffff:198.51.100.3", "198.51.100.3"),
        ("2001:0db8:0:0:0:0:0:1", "2001:db8::1"),
    ],
)
def test_production_uses_only_authenticated_canonical_ip(secret, address, canonical):
    assert client_ip(peer(address, secret, secret=secret)) == canonical


@pytest.mark.parametrize(
    "address",
    [None, "", "unknown", "127.1", "203.0.113.1:23", "1.2.3.4, 1.2.3.5", "fe80::1%eth0"],
)
def test_missing_or_ambiguous_address_is_rejected(secret, address):
    with pytest.raises(HTTPException) as error:
        client_ip(peer(address, secret, secret=secret))
    assert error.value.status_code == 403


@pytest.mark.parametrize("identity", [None, "", "ü" * 32, "a" * 64])
def test_invalid_gateway_cannot_assert_identity(secret, identity):
    with pytest.raises(HTTPException) as error:
        client_ip(peer("198.51.100.1", identity, secret=secret))
    assert error.value.status_code == 403
    assert secret not in str(error.value)


@pytest.mark.parametrize("duplicate", [b"x-playmatch-client-ip", b"x-playmatch-gateway"])
def test_duplicate_gateway_fields_fail_closed(secret, duplicate):
    with pytest.raises(HTTPException) as error:
        client_ip(peer("198.51.100.1", secret, secret=secret, extra=[(duplicate, b"192.0.2.15")]))
    assert error.value.status_code == 403


@pytest.mark.parametrize("key", ["", "weak", "a" * 129, ";" * 64])
def test_production_requires_a_valid_gateway_setting(key):
    with pytest.raises(HTTPException) as error:
        client_ip(peer("198.51.100.1", key, secret=key))
    assert error.value.status_code == 503


@pytest.fixture
def clock(monkeypatch):
    state = SimpleNamespace(now=0.0)
    monkeypatch.setattr(security, "time", SimpleNamespace(monotonic=lambda: state.now))
    return state


def denied(limiter, key, limit, window=60):
    with pytest.raises(HTTPException) as error:
        limiter.check(key, limit, window)
    assert error.value.status_code == 429
    return int(error.value.headers["Retry-After"])


def test_rejections_do_not_extend_window_and_retry_rounds_up(clock):
    limiter = RateLimiter()
    limiter.check("a", 2)
    clock.now = 10
    limiter.check("a", 2)
    limiter.check("b", 2)
    clock.now = 35.7
    assert denied(limiter, "a", 2) == 25
    clock.now = 59.9
    assert denied(limiter, "a", 2) == 1
    clock.now = 60
    limiter.check("a", 2)
    assert denied(limiter, "a", 2) == 10


def test_mixed_windows_expire_independently_without_eviction(clock):
    limiter = RateLimiter(max_keys=2)
    limiter.check("same", 1, 3600)
    limiter.check("same", 1, 60)
    clock.now = 30
    assert denied(limiter, "other", 1) == 30
    assert denied(limiter, "same", 1, 3600) == 3570
    clock.now = 60
    limiter.check("other", 1, 60)
    assert denied(limiter, "same", 1, 3600) == 3540
    clock.now = 3600
    limiter.check("same", 1, 3600)
    limiter.check("other", 1, 60)


def test_recent_activity_moves_bucket_to_the_end_of_the_expiry_order(clock):
    limiter = RateLimiter(max_keys=2)
    limiter.check("a", 2)
    clock.now = 10
    limiter.check("b", 2)
    clock.now = 20
    limiter.check("a", 2)
    clock.now = 69
    assert denied(limiter, "c", 1) == 1
    clock.now = 70
    limiter.check("c", 1)
    limiter.check("a", 2)
    assert denied(limiter, "a", 2) == 10


def test_capacity_preserves_existing_keys_and_never_grows_with_rejections(clock):
    limiter = RateLimiter(max_keys=1)
    limiter.check("existing", 2)
    for index in range(1, 100):
        assert denied(limiter, f"overflow-{index}", 1, window=index) == 60
    assert len(limiter._windows) == 1
    limiter.check("existing", 2)
    assert denied(limiter, "existing", 2) == 60


def test_concurrent_admission_is_atomic(clock):
    limiter = RateLimiter()

    def admit(_):
        try:
            limiter.check("same", 5)
        except HTTPException as error:
            assert error.status_code == 429
            return False
        return True

    with ThreadPoolExecutor(max_workers=8) as pool:
        assert sum(pool.map(admit, range(40))) == 5
