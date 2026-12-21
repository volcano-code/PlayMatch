"""Synthetic Steam observations exercising real SQL, leases and consent changes."""

import os
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from uuid import uuid4

import pytest
from fastapi import HTTPException
from playmatch.database import Database
from playmatch.models import (
    GameRecord,
    NotificationRecord,
    PriceAlertEvent,
    UserRecord,
    WatchRecord,
)
from playmatch.notifications import (
    CONSENT_VERSION,
    NotificationOutbox,
    configure_alert,
    invalidate_alert,
    lock_alerts,
    record_observation,
)
from playmatch.run_queue import database_now, now_iso
from playmatch.schemas import AlertInput
from sqlalchemy import select, text
from sqlalchemy.engine import make_url

CN_CONSENT = "observed-cny-inapp-v1"


@pytest.fixture
def database_url(settings):
    url = os.getenv("ALERT_TEST_DATABASE_URL")
    if not url:
        yield settings.database_url
        return
    parsed = make_url(url)
    if (
        os.getenv("PLAYMATCH_ALLOW_DISPOSABLE_DB") != "yes"
        or parsed.get_backend_name() != "postgresql"
        or not (parsed.database or "").endswith("_test")
    ):
        raise RuntimeError("Explicit disposable notification test database required")
    schema = "pm_cny_" + uuid4().hex
    with closing(Database(url)) as admin:
        with admin.engine.begin() as connection:
            connection.execute(text(f'CREATE SCHEMA "{schema}"'))
        try:
            yield parsed.update_query_dict({"options": "-csearch_path=" + schema})
        finally:
            with admin.engine.begin() as connection:
                connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))


@pytest.fixture
def cny(database_url, catalog):
    with closing(Database(database_url)) as db:
        db.migrate()
        game = catalog[0]
        with db.sessions() as session, session.begin():
            session.add(GameRecord(id=game["id"], title=game["title"], payload=game))
            session.add(
                UserRecord(
                    id="u", email="u@example.test", password_hash="fixture", created_at=now_iso()
                )
            )
            session.flush()
            session.add(
                WatchRecord(
                    id="w",
                    user_id="u",
                    game_id=game["id"],
                    target_minor=1000,
                    country="CN",
                    currency="CNY",
                    created_at=now_iso(),
                )
            )
        yield db, game


def configure(cny, version=0, consent=CN_CONSENT, *, available=True):
    db, game = cny
    command = AlertInput(
        enabled=consent is not None, expected_version=version, consent_version=consent
    )
    with db.sessions() as session, session.begin():
        watch = configure_alert(
            session, "u", game["id"], command, steam_cn_prices_enabled=available
        )
        return watch.alert_state, watch.alert_version, watch.alert_consent


def quote(game, amount=1000, package_id=None):
    stamp = now_iso()
    app_id = game["steam_app_id"]
    offer = {
        "id": "synthetic",
        "provider": "steam_store",
        "country": "CN",
        "currency": "CNY",
        "price_minor": amount,
        "regular_price_minor": 2000,
        "store": "Steam",
        "url": f"https://store.steampowered.com/app/{app_id}/?cc=cn",
        "fetched_at": stamp,
        "source_updated_at": None,
        "edition": "Synthetic game",
        "edition_scope": "package" if package_id else "app",
        "package_id": package_id,
        "activation_status": "unknown",
        "eligible_for_best": False,
    }
    return {
        "game_id": game["id"],
        "steam_app_id": app_id,
        "provider": "steam_store",
        "country": "CN",
        "currency": "CNY",
        "supported": True,
        "status": "partial",
        "notices": [],
        "fetched_at": stamp,
        "best_offer_id": None,
        "offers": [offer],
    }


def observe(cny, result=None):
    db, game = cny
    with db.sessions() as session, session.begin():
        started = database_now(session)
        return record_observation(session, "u", game, result or quote(game), started)


def test_cny_separate_consent_and_revocation_when_disabled(cny):
    assert observe(cny) == "disabled"
    with pytest.raises(HTTPException) as exc:
        configure(cny, consent=CONSENT_VERSION)
    assert exc.value.status_code == 422
    with pytest.raises(HTTPException) as exc:
        configure(cny, available=False)
    assert exc.value.status_code == 409
    assert configure(cny) == ("armed", 1, CN_CONSENT)
    with pytest.raises(HTTPException) as exc:
        configure(cny, available=False)
    assert exc.value.status_code == 409
    assert configure(cny, 1, None, available=False) == ("off", 2, None)
    assert observe(cny) == "disabled"


def test_cny_consent_cannot_authorize_us_or_missing_target(cny):
    db, _ = cny
    for country, currency, target in [("US", "USD", 500), ("CN", "USD", 500), ("CN", "CNY", None)]:
        with db.sessions() as session, session.begin():
            watch = session.get(WatchRecord, "w")
            watch.country, watch.currency, watch.target_minor = country, currency, target
        with pytest.raises(HTTPException) as exc:
            configure(cny)
        assert exc.value.status_code == 422


@pytest.mark.parametrize("price,package", [(1000, None), (999, 901), (0, None)])
def test_native_cny_threshold_and_snapshot(cny, price, package):
    db, game = cny
    configure(cny)
    assert observe(cny, quote(game, 1001)) == "above_target"
    assert observe(cny, quote(game, price, package)) == "queued"
    outbox = NotificationOutbox(db)
    assert outbox.process_one()
    assert configure(cny) == ("notified", 1, CN_CONSENT)
    assert not outbox.process_one()
    with db.sessions() as session:
        payload = session.scalars(select(NotificationRecord)).one().payload
        assert (payload["provider"], payload["country"], payload["currency"]) == (
            "steam_store",
            "CN",
            "CNY",
        )
        assert payload["price_minor"] == price and payload["target_minor"] == 1000
        assert payload["steam_app_id"] == game["steam_app_id"]
        assert payload["offer_url"] == quote(game)["offers"][0]["url"]
        assert payload["edition_scope"] == ("package" if package else "app")
        assert payload["package_id"] == package
        assert payload["purchase_eligibility"] == "not_verified"


def test_inconsistent_or_unavailable_quotes_keep_rule_armed(cny):
    db, game = cny
    configure(cny)
    bad = quote(game)
    for patch in (
        {"steam_app_id": 123},
        {"game_id": "other"},
        {"provider": "cheapshark"},
        {"offers": bad["offers"] * 2},
        {"offers": []},
        {"status": "ok"},
    ):
        assert observe(cny, {**bad, **patch}) == "no_qualifying_offers"
    for patch in (
        {"country": "US"},
        {"currency": "USD"},
        {"price_minor": True},
        {"price_minor": 1.5},
        {"url": "https://store.steampowered.com/app/123/?cc=cn"},
        {"activation_status": "verified"},
        {"package_id": 5},
        {"source_updated_at": now_iso()},
    ):
        item = {**bad["offers"][0], **patch}
        assert observe(cny, {**bad, "offers": [item]}) == "no_qualifying_offers"
    for stamp in ["2020-01-01T00:00:00Z", "2099-01-01T00:00:00Z"]:
        bad["fetched_at"] = bad["offers"][0]["fetched_at"] = stamp
        assert observe(cny, bad) == "no_qualifying_offers"
    assert observe(cny, {**bad, "status": "unavailable", "offers": []}) == "unavailable"
    assert observe(cny, {**bad, "currency": "USD"}) == "unsupported"
    with db.sessions() as session:
        assert session.get(WatchRecord, "w").alert_state == "armed"
        assert session.scalar(select(PriceAlertEvent)) is None


def test_concurrent_cny_checks_and_consumers_deliver_once(cny):
    db, _ = cny
    configure(cny)
    with ThreadPoolExecutor(max_workers=4) as pool:
        assert list(pool.map(lambda _: observe(cny), range(8))).count("queued") == 1
        assert sum(pool.map(lambda _: NotificationOutbox(db).process_one(), range(8))) == 1
    with db.sessions() as session:
        assert session.scalars(select(PriceAlertEvent)).one().status == "delivered"
        assert session.scalars(select(NotificationRecord)).one().user_id == "u"


def test_rollback_and_region_change_suppress_delivery(cny):
    db, game = cny
    configure(cny)
    with db.sessions() as session:
        assert (
            record_observation(session, "u", game, quote(game), database_now(session)) == "queued"
        )
        session.rollback()
    assert observe(cny) == "queued"
    outbox = NotificationOutbox(db)
    claim = outbox.claim()
    with db.sessions() as session, session.begin():
        lock_alerts(session)
        watch = session.get(WatchRecord, "w")
        invalidate_alert(session, watch)
        watch.country, watch.currency = "US", "USD"
    assert not outbox.deliver(claim)
    with db.sessions() as session:
        assert session.scalar(select(NotificationRecord)) is None
        assert session.get(PriceAlertEvent, claim.event_id).status == "suppressed"
    with pytest.raises(HTTPException) as exc:
        configure(cny)
    assert exc.value.status_code == 409
    assert configure(cny, 2, CONSENT_VERSION) == ("armed", 3, CONSENT_VERSION)
    assert observe(cny) == "unsupported"


@pytest.mark.parametrize(
    "patch",
    [
        {
            "country": "US",
            "currency": "USD",
            "provider": "cheapshark",
            "steam_app_id": None,
            "edition_scope": "listing",
            "offer_url": "https://www.cheapshark.com/redirect?dealID=x",
        },
        {"offer_url": "https://store.steampowered.com/app/104/?cc=cn&other=1"},
        {"steam_app_id": 123, "offer_url": "https://store.steampowered.com/app/123/?cc=cn"},
        {"target_minor": 1500},
        {"price_minor": 1001},
    ],
)
def test_mismatched_delivery_snapshot_never_notifies(cny, patch):
    db, _ = cny
    configure(cny)
    assert observe(cny) == "queued"
    outbox = NotificationOutbox(db)
    claim = outbox.claim()
    with db.sessions() as session, session.begin():
        event = session.get(PriceAlertEvent, claim.event_id)
        event.payload = {**event.payload, **patch}
    assert not outbox.deliver(claim)
    with db.sessions() as session:
        assert session.get(PriceAlertEvent, claim.event_id).failure_code == "invalid_snapshot"
        assert session.scalar(select(NotificationRecord)) is None
