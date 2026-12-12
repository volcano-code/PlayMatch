"""Account recovery and verification on isolated SQLite or PostgreSQL schemas."""

import secrets
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import Mock
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from playmatch import account_codes, main
from playmatch.account_mail import AccountMailError
from playmatch.config import Settings
from playmatch.main import create_app
from playmatch.models import AccountChallenge, SessionRecord, UserRecord
from playmatch.security import SESSION_COOKIE, RateLimiter, password_hasher, verify_password
from pydantic import ValidationError
from sqlalchemy import func, inspect, select, text, update
from sqlalchemy.exc import SQLAlchemyError

AUTH = "/api/v1/auth/"
VERIFY = AUTH + "email-verification/"
RESET = AUTH + "password-reset/"
EMAIL = "player+mail@example.test"
OTHER = "other@example.test"
FIRST = "initial-fixture-password"
SECOND = "replacement-fixture-password"


def config_values():
    return {
        "account_email_enabled": True,
        "account_code_secret": secrets.token_hex(32),
        "smtp_host": "smtp.invalid",
        "smtp_username": "synthetic",
        "smtp_password": secrets.token_hex(16),
        "smtp_from": "accounts@example.test",
    }


@pytest.fixture
def account(review_db, catalog, monkeypatch):
    settings = Settings(
        _env_file=None,
        database_url=review_db.engine.url.render_as_string(hide_password=False),
        run_execution_mode="external",
        **config_values(),
    )
    app = create_app(settings, catalog=catalog)
    app.state.account_sender = Mock()
    # Use deterministic, distinct codes for purpose/replay assertions.
    sequence = iter(range(17, 200))
    monkeypatch.setattr(account_codes.secrets, "randbelow", lambda _: next(sequence))
    with TestClient(app) as browser:
        yield browser


def signup(client, email=EMAIL):
    result = client.post(AUTH + "register", json={"email": email, "password": FIRST})
    assert result.status_code == 201
    assert result.json()["email_verified"] is False
    return result.json()["id"]


def request_code(client, flow, email=EMAIL):
    sender = client.app.state.account_sender
    before = sender.call_count
    body = {"email": email} if flow == RESET else None
    response = client.post(flow + "request", json=body)
    assert response.status_code == 202 and response.headers["cache-control"] == "no-store"
    assert sender.call_count == before + 1
    _, recipient, purpose, code = sender.call_args.args
    assert recipient == email.lower() and purpose == ("reset" if flow == RESET else "verify")
    assert len(code) == 8 and code.isascii() and code.isdigit()
    assert code not in response.text and email not in response.text
    return code


def reset(client, code, email=EMAIL, password=SECOND):
    return client.post(
        RESET + "confirm", json={"email": email, "code": code, "new_password": password}
    )


def verify(client, code):
    return client.post(VERIFY + "confirm", json={"code": code})


def test_disabled_by_default_and_no_test_mailbox_route(client):
    assert client.get("/api/v1/capabilities").json()["account_email"] == "disabled"
    assert client.post("/__e2e/account-code", json={}).status_code == 404
    signup(client)
    assert client.post(VERIFY + "request").status_code == 503
    assert client.post(RESET + "request", json={"email": EMAIL}).status_code == 503
    assert reset(client, "11111111").status_code == 503
    assert verify(client, "11111111").status_code == 503


def test_verification_requires_same_account_and_purpose(account):
    client = account
    assert client.post(VERIFY + "request").status_code == 401
    assert verify(client, "11111111").status_code == 401
    caps = client.get("/api/v1/capabilities").json()
    assert caps["account_email"] == "configured" and caps["price_alerts"]["external_email"] is False
    uid = signup(client, EMAIL.upper())
    assert not client.app.state.account_sender.called
    original = client.cookies[SESSION_COOKIE]
    code = request_code(client, VERIFY)
    other_code = request_code(client, RESET)
    assert code.startswith("0")
    assert verify(client, other_code).status_code == 400
    assert reset(client, code).status_code == 400
    signup(client, OTHER)
    assert verify(client, code).status_code == 400
    assert client.get(AUTH + "me").json()["email_verified"] is False
    client.cookies.clear()
    client.cookies.set(SESSION_COOKIE, original)
    expected = {"id": uid, "email": EMAIL, "email_verified": True}
    assert verify(client, code).json() == expected
    assert verify(client, code).status_code == 400
    assert client.get(AUTH + "me").json() == expected
    client.app.state.rate_limiter = RateLimiter()
    assert client.post(VERIFY + "request").status_code == 202
    assert client.app.state.account_sender.call_count == 2
    assert reset(client, other_code).status_code == 204
    assert client.post(AUTH + "login", json={"email": EMAIL, "password": SECOND}).json() == expected


def test_reset_revokes_all_sessions_pending_codes_and_never_logs_in(account, review_db):
    uid = signup(account)
    first = account.cookies[SESSION_COOKIE]
    account.cookies.clear()
    login = {"email": EMAIL, "password": FIRST}
    assert account.post(AUTH + "login", json=login).status_code == 200
    verify_code = request_code(account, VERIFY)
    code = request_code(account, RESET, EMAIL.upper())
    with review_db.sessions() as session:
        row = session.get(AccountChallenge, (uid, "reset"))
        assert row.code_mac != code and len(row.code_mac) == 64
        assert session.scalar(select(func.count()).select_from(SessionRecord)) == 2
    result = reset(account, code)
    assert result.status_code == 204 and not result.content
    assert SESSION_COOKIE not in account.cookies
    assert reset(account, code).status_code == 400
    with review_db.sessions() as session:
        assert not session.scalars(select(SessionRecord)).all()
        assert not session.scalars(select(AccountChallenge)).all()
        user = session.get(UserRecord, uid)
        assert not user.email_verified
        assert user.password_hash.startswith("$argon2id$") and verify_password(
            user.password_hash, SECOND
        )
    account.cookies.set(SESSION_COOKIE, first)
    assert account.get(AUTH + "me").status_code == 401
    assert account.post(AUTH + "login", json=login).status_code == 401
    account.cookies.clear()
    assert account.post(AUTH + "login", json={**login, "password": SECOND}).status_code == 200
    assert verify(account, verify_code).status_code == 400


def test_reset_from_different_session_does_not_revoke_unrelated_user(account):
    signup(account)
    other_id = signup(account, OTHER)
    code = request_code(account, RESET)
    assert reset(account, code, OTHER).status_code == 400
    assert reset(account, code).status_code == 204
    assert account.get(AUTH + "me").json()["id"] == other_id


def test_requests_hide_existence_even_on_transport_error(account, caplog):
    signup(account)
    sender = account.app.state.account_sender
    sender.side_effect = AccountMailError("fixture-provider-private")
    results = [account.post(RESET + "request", json={"email": email}) for email in (EMAIL, OTHER)]
    assert [r.status_code for r in results] == [202, 202]
    assert results[0].json() == results[1].json() and sender.call_count == 1
    assert "fixture-provider-private" not in caplog.text and EMAIL not in caplog.text
    assert reset(account, sender.call_args.args[-1]).status_code == 400
    for email in (EMAIL.upper(), OTHER):
        limited = account.post(RESET + "request", json={"email": email})
        assert limited.status_code == 429 and 0 < int(limited.headers["retry-after"]) <= 60
    assert sender.call_count == 1


def test_expiry_rotation_and_restart(account, review_db):
    signup(account)
    code = request_code(account, RESET)
    state = account.app.state
    state.rate_limiter = RateLimiter()
    assert account.post(RESET + "request", json={"email": EMAIL}).status_code == 202
    assert state.account_sender.call_count == 1  # Persistent cooldown across restart.
    with review_db.sessions.begin() as session:
        session.execute(update(AccountChallenge).values(issued_at=AccountChallenge.issued_at - 61))
    state.rate_limiter = RateLimiter()
    new_code = request_code(account, RESET)
    assert reset(account, code).status_code == 400
    with review_db.sessions.begin() as session:
        session.execute(update(AccountChallenge).values(issued_at=AccountChallenge.issued_at - 600))
    assert reset(account, new_code).status_code == 400
    assert account.get(AUTH + "me").status_code == 200


def test_attempt_limit_survives_new_limiter_and_key_rotation(account, review_db):
    uid = signup(account)
    code = request_code(account, RESET)
    for _ in range(5):
        assert reset(account, "99999999").status_code == 400
    account.app.state.rate_limiter = RateLimiter()
    assert reset(account, code).status_code == 400
    with review_db.sessions() as session:
        assert session.get(AccountChallenge, (uid, "reset")).guesses_left == 0
    verify_code = request_code(account, VERIFY)
    account.app.state.settings.account_code_secret = Settings(**config_values()).account_code_secret
    assert verify(account, verify_code).status_code == 400


@pytest.mark.parametrize("flow", [VERIFY, RESET])
def test_cross_site_denied_and_sensitive_inputs_never_echoed(account, flow):
    signup(account)
    for suffix in ("request", "confirm"):
        result = account.post(
            flow + suffix, json={"email": EMAIL}, headers={"Origin": "https://invalid.example"}
        )
        assert result.status_code == 403
    assert not account.app.state.account_sender.called
    for field in (12345678, "１２３４５６７８", "bad-code", "00000001\n"):
        body = {"code": field}
        if flow == RESET:
            body.update(email=EMAIL, new_password=SECOND)
        response = account.post(flow + "confirm", json=body)
        assert response.status_code == 422 and "input" not in response.text
        assert str(field) not in response.text and SECOND not in response.text
    for path in ("login", "register"):
        response = account.post(AUTH + path, json={"email": "bad", "password": SECOND})
        assert response.status_code == 422 and SECOND not in response.text
    code = request_code(account, RESET)
    assert reset(account, code, password="too-short").status_code == 422
    assert reset(account, code).status_code == 204


def test_concurrent_valid_confirmations_only_one_consumes(account):
    signup(account)
    code = request_code(account, RESET)
    barrier = threading.Barrier(2)

    def submit(index):
        barrier.wait(timeout=10)
        return account_codes.confirm(
            account.app.state, EMAIL, "reset", code, new_password=SECOND + str(index)
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(submit, [0, 1])) == [False, True]


def test_racing_login_cannot_issue_session_after_password_change(account, monkeypatch):
    signup(account)
    code = request_code(account, RESET)
    account.cookies.clear()

    def race(hashed, password):
        valid = verify_password(hashed, password)
        assert account_codes.confirm(account.app.state, EMAIL, "reset", code, new_password=SECOND)
        return valid

    monkeypatch.setattr(main, "verify_password", race)
    assert account.post(AUTH + "login", json={"email": EMAIL, "password": FIRST}).status_code == 401
    assert SESSION_COOKIE not in account.cookies


def test_0013_preserves_legacy_account_and_downgrades(review_db, catalog):
    cfg = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    uid = str(uuid4())
    legacy = "legacy'address@example.test"
    with review_db.engine.begin() as db:
        cfg.attributes["connection"] = db
        command.downgrade(cfg, "0012")
        db.execute(
            text(
                "INSERT INTO users (id, email, password_hash, created_at) VALUES (:id,:email,:hash,'2026-01-01')"
            ),
            {"id": uid, "email": legacy, "hash": password_hasher.hash(FIRST)},
        )
    review_db.migrate()
    config = Settings(
        _env_file=None,
        database_url=review_db.engine.url.render_as_string(hide_password=False),
        run_execution_mode="external",
        **config_values(),
    )
    with TestClient(create_app(config, catalog=catalog)) as browser:
        response = browser.post(AUTH + "login", json={"email": legacy, "password": FIRST})
        assert response.json() == {"id": uid, "email": legacy, "email_verified": False}
        assert browser.post(VERIFY + "request").status_code == 422
    with review_db.engine.begin() as db:
        cfg.attributes["connection"] = db
        command.downgrade(cfg, "0012")
        assert not inspect(db).has_table("account_challenges")
        assert db.scalar(text("SELECT id FROM users")) == uid


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("smtp_host", "https://smtp.invalid"),
        ("smtp_host", ""),
        ("smtp_password", ""),
        ("smtp_password", "line\nbreak"),
        ("smtp_username", ""),
        ("smtp_security", "clear"),
        ("smtp_from", "a@example.test,b@example.test"),
        ("account_code_secret", "short"),
        ("account_code_secret", "a" * 129),
        ("smtp_port", 65536),
        ("smtp_port", 0),
    ],
)
def test_invalid_mail_settings_fail_closed_without_disclosure(field, value):
    config = config_values()
    config[field] = value
    with pytest.raises(ValidationError) as error:
        Settings(_env_file=None, **config)
    assert "input_value" not in str(error.value)
    if config["smtp_password"]:
        assert config["smtp_password"] not in str(error.value)


def test_secrets_independent_and_not_rendered():
    config = config_values()
    valid = Settings(_env_file=None, **config)
    for field in ("smtp_password", "smtp_username", "account_code_secret", "smtp_from"):
        assert config[field] not in repr(valid)
    with pytest.raises(ValidationError):
        Settings(_env_file=None, **config, playmatch_proxy_secret=config["account_code_secret"])


def test_request_releases_all_connections_before_smtp(account):
    signup(account)
    state = account.app.state
    checked_out = []

    def capture(*args):
        checked_out.append(state.database.engine.pool.checkedout())

    state.account_sender.side_effect = capture
    request_code(account, VERIFY)
    request_code(account, RESET)
    assert checked_out == [0, 0]


def test_account_database_error_does_not_expose_parameters(account, monkeypatch, caplog):
    signup(account)
    monkeypatch.setattr(
        account_codes, "confirm", Mock(side_effect=SQLAlchemyError("private-provider-detail"))
    )
    response = reset(account, "12345678")
    assert response.status_code == 503
    assert "private-provider-detail" not in response.text + caplog.text
    assert response.headers["cache-control"] == "no-store"


def test_late_failure_does_not_cancel_newer_code(account, review_db):
    uid = signup(account)
    state = account.app.state
    new_code = []

    def first_delivery(settings, email, purpose, code):
        with review_db.sessions.begin() as session:
            session.execute(
                update(AccountChallenge).values(issued_at=AccountChallenge.issued_at - 61)
            )
        new_code.append(account_codes.issue(state, EMAIL, "reset", None)[2])
        raise AccountMailError

    state.account_sender.side_effect = first_delivery
    request_code(account, RESET)
    with review_db.sessions() as session:
        assert session.get(AccountChallenge, (uid, "reset")).guesses_left == 5
    assert reset(account, new_code[0]).status_code == 204
