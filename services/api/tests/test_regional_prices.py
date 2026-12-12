"""Offline API and provider-boundary checks for the two price markets."""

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
    assert caps["price_alerts"]["supported_price_countries"] == ["US"]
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
