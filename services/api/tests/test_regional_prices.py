"""Offline API and provider-boundary checks for the two price markets."""

import asyncio
from argparse import Namespace
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from playmatch.main import create_app
from playmatch.models import PriceAlertEvent
from playmatch.notifications import CONSENT_VERSION
from playmatch.providers.cheapshark import CheapSharkClient
from playmatch.providers.steam_prices import SteamPriceClient
from playmatch.schemas import OfferResponse
from sqlalchemy import select

PATH = "/api/v1/games/farm/offers"


def forbidden(*args, **kwargs):
    pytest.fail("Unexpected price provider call")


@pytest.fixture
def cn_client(settings, catalog, monkeypatch):
    settings.steam_cn_prices_enabled = True
    settings.run_execution_mode = "external"
    monkeypatch.setattr(CheapSharkClient, "get_offers", forbidden)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", forbidden)
    with TestClient(create_app(settings, catalog=catalog)) as client:
        yield client


def test_cn_capability_and_invalid_queries_are_local(cn_client):
    caps = cn_client.get("/api/v1/capabilities").json()
    assert caps["pricing_regions"] == {
        "US": {"currency": "USD", "provider": "cheapshark", "enabled": True},
        "CN": {"currency": "CNY", "provider": "steam_store", "enabled": True},
    }
    assert caps["supported_price_countries"] == ["US", "CN"]
    assert caps["price_alerts"]["supported_price_countries"] == ["US", "CN"]
    assert caps["price_alerts"]["consent_versions"] == {
        "US": CONSENT_VERSION,
        "CN": "observed-cny-inapp-v1",
    }
    health = cn_client.get("/api/v1/providers/health").json()["steam_store"]
    assert health["cn_prices"]["status"] == "configured_unprobed"
    assert health["live_probe_performed"] is False
    assert cn_client.get(PATH + "?country=CA").status_code == 422
    assert cn_client.get("/api/v1/games/missing/offers?country=CN").status_code == 404


def test_disabled_region_no_us_substitution(client, monkeypatch):
    monkeypatch.setattr(CheapSharkClient, "get_offers", forbidden)
    monkeypatch.setattr(SteamPriceClient, "get_offers", forbidden)
    caps = client.get("/api/v1/capabilities").json()
    assert caps["supported_price_countries"] == ["US"]
    assert caps["pricing_regions"]["CN"]["enabled"] is False
    assert caps["price_alerts"]["supported_price_countries"] == ["US"]
    assert caps["price_alerts"]["consent_versions"] == {"US": CONSENT_VERSION}
    assert (
        client.get("/api/v1/providers/health").json()["steam_store"]["cn_prices"]["status"]
        == "disabled"
    )
    data = client.get(PATH + "?country=CN").json()
    assert data["status"] == "unsupported" and data["currency"] is None
    assert data["offers"] == [] and data["best_offer_id"] is None
    assert data["provider"] == "steam_store" and data["steam_app_id"] == 104


def test_steam_observation_through_real_adapter_and_no_alert(cn_client, monkeypatch):
    # Install an in-memory transport, keeping the actual request builder, parser
    # and HTTP route. Neither the session nor client-supplied AppID is forwarded.
    requested = []

    def respond(request):
        requested.append(request.url)
        assert not {"cookie", "authorization", "x-forwarded-for"}.intersection(request.headers)
        payload = {
            "type": "game",
            "steam_appid": 104,
            "name": "Synthetic Farm",
            "is_free": False,
            "price_overview": {"initial": 6740, "final": 3370, "currency": "CNY"},
            "packages": [1, 2],
        }
        return httpx.Response(200, json={"104": {"success": True, "data": payload}})

    async def local_transport(self, request):
        return await httpx.MockTransport(respond).handle_async_request(request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", local_transport)
    signup = {"email": "regional@example.invalid", "password": "test-only-regional-password"}
    assert cn_client.post("/api/v1/auth/register", json=signup).status_code == 201
    target = {"game_id": "farm", "country": "CN", "currency": "CNY", "target_minor": 5000}
    assert cn_client.post("/api/v1/watchlist", json=target).status_code == 200
    command = {"enabled": True, "expected_version": 0, "consent_version": CONSENT_VERSION}
    assert cn_client.put("/api/v1/watchlist/farm/alert", json=command).status_code == 422
    assert cn_client.post("/api/v1/watchlist/farm/check").status_code == 409
    response = cn_client.get(PATH + "?country=CN&steam_app_id=999&provider=cheapshark")
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    assert len(requested) == 1
    assert requested[0].params["appids"] == "104" and requested[0].params["cc"] == "cn"
    data = response.json()
    assert data["country"] == "CN" and data["currency"] == "CNY"
    assert data["steam_app_id"] == 104 and data["provider"] == "steam_store"
    assert data["status"] == "partial" and data["best_offer_id"] is None
    assert data["alert_evaluation"] == "not_requested"
    (offer,) = data["offers"]
    assert offer["price_minor"] == 3370 and offer["regular_price_minor"] == 6740
    assert offer["edition_scope"] == "app" and offer["package_id"] is None
    assert offer["activation_status"] == "unknown" and not offer["eligible_for_best"]
    assert offer["fetched_at"] == data["fetched_at"] and offer["source_updated_at"] is None
    with cn_client.app.state.database.sessions() as session:
        assert session.scalar(select(PriceAlertEvent)) is None


def raw_result():
    time = "2026-11-02T00:00:00Z"
    offer = {
        "id": "steam_store:CN:package:888",
        "provider": "steam_store",
        "country": "CN",
        "currency": "CNY",
        "store": "Steam",
        "price_minor": 2345,
        "regular_price_minor": 3000,
        "url": "https://store.steampowered.com/app/104/?cc=cn",
        "fetched_at": time,
        "edition": "Synthetic Farm",
        "edition_scope": "package",
        "package_id": 888,
        "eligible_for_best": False,
        "activation_status": "unknown",
    }
    return {
        "supported": True,
        "status": "partial",
        "offers": [offer],
        "best_offer_id": None,
        "country": "CN",
        "currency": "CNY",
        "fetched_at": time,
        "notices": ["fixture"],
    }


@pytest.mark.parametrize(
    "envelope,offer",
    [
        ({"country": "US"}, {}),
        ({"currency": "USD"}, {}),
        ({"game_id": "other"}, {}),
        ({"steam_app_id": 105}, {}),
        ({"provider": "cheapshark"}, {}),
        ({"supported": False}, {}),
        ({"status": "unavailable"}, {}),
        ({"best_offer_id": "steam_store:CN:package:888"}, {}),
        ({"alert_evaluation": "queued"}, {}),
        ({}, {"country": "US"}),
        ({}, {"provider": "cheapshark"}),
        ({}, {"currency": "USD"}),
        ({}, {"price_minor": True}),
        ({}, {"price_minor": 3001}),
        ({}, {"package_id": None}),
        ({}, {"edition_scope": "app"}),
        ({}, {"activation_status": "verified"}),
        ({}, {"eligible_for_best": True}),
        ({}, {"fetched_at": "2026-11-02T00:00:01Z"}),
        ({}, {"source_updated_at": "2026-11-02T00:00:00Z"}),
        ({}, {"url": "https://store.steampowered.com/app/105/?cc=cn"}),
    ],
)
def test_inconsistent_data_rejected(envelope, offer):
    raw = raw_result()
    raw.update(envelope)
    raw["offers"][0].update(offer)
    with pytest.raises(ValueError):
        OfferResponse.from_provider(raw=raw, game_id="farm", steam_app_id=104, country="CN")


def test_invalid_provider_output_discarded(cn_client, monkeypatch):
    async def wrong_market(*args):
        return {**raw_result(), "currency": "USD"}

    monkeypatch.setattr(SteamPriceClient, "get_offers", wrong_market)
    data = cn_client.get(PATH + "?country=CN").json()
    assert data["status"] == "unavailable" and data["supported"] is True
    assert data["currency"] == "CNY" and data["offers"] == []
    assert "fixture" not in str(data)


def test_us_unchanged_default_market(cn_client, monkeypatch):
    async def us(self, app_id, country):
        assert app_id == 104 and country == "US"
        raw = raw_result()
        raw.update(country="US", currency="USD")
        row = raw["offers"][0]
        row.update(
            id="synthetic",
            country="US",
            currency="USD",
            provider="cheapshark",
            url="https://www.cheapshark.com/redirect?dealID=synthetic",
        )
        del row["edition_scope"], row["package_id"]
        return raw

    monkeypatch.setattr(CheapSharkClient, "get_offers", us)
    data = cn_client.get(PATH).json()
    assert data["provider"] == "cheapshark" and data["steam_app_id"] == 104
    assert data["currency"] == "USD" and data["offers"][0]["edition_scope"] == "listing"


@pytest.mark.parametrize(
    "live,enabled,expected", [(False, True, 0), (True, False, 2), (True, True, 0)]
)
async def test_regional_probe_is_opt_in_and_excludes_amounts(
    monkeypatch, settings, live, enabled, expected
):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[3]))
    from scripts import probe_providers

    settings.steam_cn_prices_enabled = enabled
    monkeypatch.setattr(probe_providers, "get_settings", lambda: settings)
    monkeypatch.setattr(CheapSharkClient, "get_offers", forbidden)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", forbidden)
    called = []

    async def fake(self, app_id, country):
        called.append((app_id, country))
        return raw_result()

    monkeypatch.setattr(SteamPriceClient, "get_offers", fake)
    args = Namespace(live=live, country="CN", igdb_search=None, app_id=[104])
    report, status = await probe_providers.probe(args)
    assert status == expected
    assert report["cheapshark"] == []
    if live and enabled:
        assert called == [(104, "CN")]
        (item,) = report["steam_store"]
        assert item["edition_scopes"] == ["package"]
        assert item["activation_statuses"] == ["unknown"]
        assert "price_minor" not in str(report) and "2345" not in str(item["notices"])
    else:
        assert called == [] and report["steam_store"] == []


CN_ALERT = "/api/v1/watchlist/farm/alert"
CN_CHECK = "/api/v1/watchlist/farm/check"
CN_TARGET = {"game_id": "farm", "target_minor": 2345, "country": "CN", "currency": "CNY"}
CN_COMMAND = {"enabled": True, "expected_version": 0, "consent_version": "observed-cny-inapp-v1"}


def save_cn(client):
    signup = {"email": "alerts@example.invalid", "password": "regional-test-password"}
    assert client.post("/api/v1/auth/register", json=signup).status_code == 201
    saved = client.post("/api/v1/watchlist", json=CN_TARGET)
    assert saved.status_code == 200
    assert saved.json()["alert"]["state"] == "off"


def current_quote():
    from playmatch.run_queue import now_iso

    raw = raw_result()
    raw["fetched_at"] = raw["offers"][0]["fetched_at"] = now_iso()
    return raw


def test_explicit_cny_check_delivers_only_once_and_requires_fresh_consent(cn_client, monkeypatch):
    from playmatch.notifications import NotificationOutbox

    calls = []

    async def steam(self, app_id, country):
        calls.append((app_id, country))
        raw = current_quote()
        if len(calls) == 2:
            raw["offers"][0]["price_minor"] += 1
        return raw

    monkeypatch.setattr(SteamPriceClient, "get_offers", steam)
    save_cn(cn_client)
    assert cn_client.put(CN_ALERT, json=CN_COMMAND).json()["state"] == "armed"
    assert calls == []
    assert cn_client.get(PATH + "?country=CN").json()["alert_evaluation"] == "not_requested"
    outbox = NotificationOutbox(cn_client.app.state.database)
    assert not outbox.process_one()
    # Client amounts and region query parameters never override server-side state.
    above = cn_client.post(CN_CHECK + "?country=US", json={"price_minor": 1}).json()
    assert above["alert_evaluation"] == "above_target"
    assert not outbox.process_one()
    data = cn_client.post(CN_CHECK).json()
    assert data["alert_evaluation"] == "queued" and data["country"] == "CN"
    assert cn_client.post(CN_CHECK).status_code == 409
    assert calls == [(104, "CN")] * 3
    assert outbox.process_one() and not outbox.process_one()
    inbox = cn_client.get("/api/v1/notifications").json()
    assert inbox["unread"] == inbox["total"] == 1
    payload = inbox["items"][0]["payload"]
    assert payload["currency"] == "CNY" and payload["country"] == "CN"
    assert payload["price_minor"] == payload["target_minor"] == 2345
    assert payload["edition_scope"] == "package" and payload["package_id"] == 888
    assert payload["provider"] == "steam_store" and payload["steam_app_id"] == 104
    assert payload["offer_url"] == "https://store.steampowered.com/app/104/?cc=cn"
    assert payload["purchase_eligibility"] == "not_verified"
    assert cn_client.put(CN_ALERT, json=CN_COMMAND).json()["state"] == "notified"
    assert cn_client.post(CN_CHECK).status_code == 409
    switched = cn_client.post("/api/v1/watchlist", json={"game_id": "farm", "target_minor": 2345})
    state = switched.json()["alert"]
    assert state["state"] == "off" and state["consent_version"] is None
    assert (
        cn_client.put(
            CN_ALERT, json={**CN_COMMAND, "expected_version": state["version"]}
        ).status_code
        == 422
    )


def test_disabled_cn_does_not_block_revocation(cn_client):
    save_cn(cn_client)
    settings = cn_client.app.state.settings
    settings.steam_cn_prices_enabled = False
    assert cn_client.put(CN_ALERT, json=CN_COMMAND).status_code == 409
    settings.steam_cn_prices_enabled = True
    armed = cn_client.put(CN_ALERT, json=CN_COMMAND).json()
    settings.steam_cn_prices_enabled = False
    assert cn_client.post(CN_CHECK).status_code == 409
    disable = {"enabled": False, "expected_version": armed["version"]}
    assert cn_client.put(CN_ALERT, json=disable).json()["state"] == "off"


def test_recreated_same_version_watch_rejects_inflight_observation(cn_client, monkeypatch):
    from playmatch.notifications import NotificationOutbox

    save_cn(cn_client)
    old = cn_client.put(CN_ALERT, json=CN_COMMAND).json()

    def recreate():
        assert cn_client.delete("/api/v1/watchlist/farm").status_code == 204
        assert cn_client.post("/api/v1/watchlist", json=CN_TARGET).status_code == 200
        assert cn_client.put(CN_ALERT, json=CN_COMMAND).json()["version"] == old["version"]

    async def during_lookup(self, app_id, country):
        await asyncio.to_thread(recreate)
        return current_quote()

    monkeypatch.setattr(SteamPriceClient, "get_offers", during_lookup)
    assert cn_client.post(CN_CHECK).json()["alert_evaluation"] == "stale"
    assert not NotificationOutbox(cn_client.app.state.database).process_one()
    assert cn_client.get("/api/v1/watchlist").json()["items"][0]["alert"]["state"] == "armed"
