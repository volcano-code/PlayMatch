"""Disposable-container smoke: synthetic quote -> real outbox/worker/authenticated inbox.

Never calls external price/email services. Explicit opt-in required; only this
script's UUID account and related test rows are created and cleaned up.
"""

import os
import time
from uuid import uuid4

import httpx
from playmatch.config import Settings
from playmatch.database import Database
from playmatch.models import (
    NotificationRecord,
    PriceAlertEvent,
    SessionRecord,
    UserRecord,
    WatchRecord,
)
from playmatch.notifications import lock_alerts, record_observation
from playmatch.run_queue import database_now, now_iso
from playmatch.schemas import CONSENT_BY_COUNTRY, PRICE_MARKETS, OfferResponse
from sqlalchemy import delete


def check_region(client, database, user_id, game, country):
    currency, provider = PRICE_MARKETS[country]
    app_id = game["steam_app_id"]
    saved = client.post(
        "/api/v1/watchlist",
        json={
            "game_id": game["id"],
            "target_minor": 1000,
            "country": country,
            "currency": currency,
        },
    ).raise_for_status()
    client.put(
        f"/api/v1/watchlist/{game['id']}/alert",
        json={
            "enabled": True,
            "expected_version": saved.json()["alert"]["version"],
            "consent_version": CONSENT_BY_COUNTRY[country],
        },
    ).raise_for_status()
    with database.sessions() as session, session.begin():
        started = database_now(session)
        observed = now_iso()
        quote = {
            "id": "fixture",
            "provider": provider,
            "country": country,
            "currency": currency,
            "price_minor": 799,
            "regular_price_minor": 1000,
            "fetched_at": observed,
            "activation_status": "unknown",
            "edition": "Synthetic container fixture",
            "eligible_for_best": False,
            "store": "Synthetic container fixture",
            "url": "https://www.cheapshark.com/redirect?dealID=synthetic-container-fixture",
        }
        if country == "CN":
            quote.update(
                store="Steam",
                edition_scope="app",
                url=f"https://store.steampowered.com/app/{app_id}/?cc=cn",
            )
        result = OfferResponse(
            game_id=game["id"],
            steam_app_id=app_id,
            provider=provider,
            supported=True,
            country=country,
            currency=currency,
            status="partial",
            offers=[quote],
            best_offer_id=None,
            fetched_at=observed,
            notices=["synthetic"],
        )
        assert record_observation(session, user_id, game, result.model_dump(), started) == "queued"
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        inbox = client.get("/api/v1/notifications").raise_for_status().json()
        if inbox["unread"]:
            assert inbox["unread"] == 1
            (item,) = [row for row in inbox["items"] if row["read_at"] is None]
            payload = item["payload"]
            assert (payload["country"], payload["currency"]) == (country, currency)
            assert payload["offer_url"] == quote["url"]
            assert payload["purchase_eligibility"] == "not_verified"
            read = client.post(f"/api/v1/notifications/{item['id']}/read")
            assert read.raise_for_status().json()["read_at"]
            print(
                f"Synthetic {currency} quote -> SQL outbox -> worker -> authenticated inbox passed"
            )
            return
        time.sleep(0.2)
    raise SystemExit("Notification worker did not deliver the synthetic test event")


def main():
    if os.getenv("PLAYMATCH_ALLOW_NOTIFICATION_FIXTURE") != "yes":
        raise SystemExit("Explicit disposable notification-fixture opt-in is required")
    database = Database(Settings().database_url)
    user_id = None
    try:
        with httpx.Client(base_url="http://127.0.0.1:8000", timeout=5) as client:
            assert (
                client.get("/api/v1/capabilities").json()["execution_mode"]
                == "durable_sql_external"
            )
            created = client.post(
                "/api/v1/auth/register",
                json={
                    "email": f"smoke-{uuid4().hex}@example.test",
                    "password": "Synthetic-smoke-only-785!",
                },
            )
            created.raise_for_status()
            user_id = created.json()["id"]
            games = client.get("/api/v1/games?limit=2").json()["items"]
            for country, game in zip(("US", "CN"), games, strict=True):
                check_region(client, database, user_id, game, country)
    finally:
        if user_id:
            with database.sessions() as session, session.begin():
                lock_alerts(session)
                for model in (NotificationRecord, PriceAlertEvent, WatchRecord, SessionRecord):
                    session.execute(delete(model).where(model.user_id == user_id))
                session.execute(delete(UserRecord).where(UserRecord.id == user_id))
        database.close()


if __name__ == "__main__":
    main()
