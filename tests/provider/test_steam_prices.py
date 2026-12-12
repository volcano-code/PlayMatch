"""Synthetic Steam Store responses only. This suite makes no external requests."""

import asyncio
import json
from datetime import UTC, datetime

import httpx
import pytest
from playmatch.providers import steam_prices
from playmatch.providers.steam_prices import SteamPriceClient


def listing(**overrides):
    data = {
        "type": "game",
        "name": "测试游戏",
        "steam_appid": 42,
        "is_free": False,
        "price_overview": {
            "currency": "CNY",
            "initial": 1234,
            "final": 617,
            "discount_percent": 50,
            "final_formatted": "¥ 6.17",
        },
        "packages": [987],
        "package_groups": [
            {
                "name": "default",
                "is_recurring_subscription": "false",
                "subs": [
                    {
                        "packageid": 987,
                        "option_text": "测试游戏 - ¥ 6.17",
                        "price_in_cents_with_discount": 617,
                    }
                ],
            }
        ],
    }
    return {"42": {"success": True, "data": data | overrides}}


async def query(payload):
    transport = httpx.MockTransport(lambda _: httpx.Response(200, json=payload))
    async with httpx.AsyncClient(transport=transport) as http:
        async with SteamPriceClient(http) as provider:
            return await provider.get_offers(42)


async def test_single_app_exact_native_minor_units_and_package_provenance():
    requests = []

    def handle(request):
        requests.append(request)
        return httpx.Response(200, json=listing())

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as http:
        async with SteamPriceClient(http) as provider:
            result = await provider.get_offers(42, "cn")
        assert not http.is_closed
    (request,) = requests
    assert request.method == "GET"
    assert str(request.url.copy_with(query=None)) == "https://store.steampowered.com/api/appdetails"
    assert dict(request.url.params) == {
        "appids": "42",
        "cc": "cn",
        "l": "schinese",
        "filters": "basic,price_overview,packages,package_groups",
    }
    assert result["supported"] is True
    assert result["country"] == "CN" and result["currency"] == "CNY"
    assert result["status"] == "partial" and result["best_offer_id"] is None
    assert datetime.fromisoformat(result["fetched_at"]).tzinfo == UTC
    (offer,) = result["offers"]
    assert offer == {
        "id": "steam_store:CN:package:987",
        "provider": "steam_store",
        "country": "CN",
        "store": "Steam",
        "currency": "CNY",
        "price_minor": 617,
        "regular_price_minor": 1234,
        "edition": "测试游戏",
        "edition_scope": "package",
        "package_id": 987,
        "url": "https://store.steampowered.com/app/42/?cc=cn",
        "source_updated_at": None,
        "fetched_at": result["fetched_at"],
        "activation_status": "unknown",
        "eligible_for_best": False,
    }


@pytest.mark.parametrize(
    "changes",
    [
        {"packages": None},
        {"packages": [987, 111]},
        {"packages": [987.0]},
        {"package_groups": []},
        {"package_groups": [None]},
        {"group": {"name": "deluxe"}},
        {"group": {"is_recurring_subscription": "true"}},
        {"group": {"is_recurring_subscription": None}},
        {"group": {"subs": []}},
        {"group": {"subs": [None]}},
        {"sub": {"packageid": 222}},
        {"sub": {"packageid": 987.0}},
        {"sub": {"option_text": "测试游戏 - Deluxe - ¥ 6.17"}},
        {"sub": {"option_text": "测试游戏 DLC - ¥ 6.17"}},
        {"sub": {"option_text": "测试游戏 - 豪华版"}},
        {"sub": {"option_text": "测试游戏 - "}},
        {"sub": {"currency": "USD"}},
        {"sub": {"country": "US"}},
        {"sub": {"option_text": None}},
        {"sub": {"is_free_license": True}},
        {"sub": {"price_in_cents_with_discount": 610}},
        {"sub": {"price_in_cents_with_discount": 617.0}},
    ],
)
async def test_unknown_or_contradictory_purchase_option_retains_only_app_price(changes):
    payload = listing()
    data = payload["42"]["data"]
    group = data["package_groups"][0]
    if "sub" in changes:
        group["subs"][0].update(changes["sub"])
    elif "group" in changes:
        group.update(changes["group"])
    else:
        data.update(changes)
    result = await query(payload)
    (offer,) = result["offers"]
    assert offer["edition_scope"] == "app"
    assert offer["package_id"] is None
    assert offer["id"] == "steam_store:CN:app:42"
    assert offer["price_minor"] == 617
    assert offer["eligible_for_best"] is False
    assert result["best_offer_id"] is None


async def test_another_purchase_option_even_at_identical_price_is_ambiguous():
    payload = listing()
    group = payload["42"]["data"]["package_groups"][0]
    group["subs"].append(group["subs"][0] | {"packageid": 123})
    result = await query(payload)
    assert result["offers"][0]["edition_scope"] == "app"


@pytest.mark.parametrize(
    "payload",
    [
        [],
        {"43": listing()["42"]},
        {"42": {"success": False}},
        {"42": {"success": 1, "data": listing()["42"]["data"]}},
        {"42": {"success": True, "data": "invalid"}},
        listing(steam_appid=43),
        listing(steam_appid=42.0),
        listing(steam_appid="42"),
        listing(type="dlc"),
        listing(fullgame={"appid": 1}),
        listing(country="US"),
        listing(name="   "),
        listing(name="abc\n\x00"),
        listing(is_free=True),
        listing(is_free=0),
        listing(price_overview=None),
        listing(price_overview={}),
    ],
)
async def test_failed_identity_or_missing_price_never_creates_an_offer(payload):
    result = await query(payload)
    assert result["offers"] == []
    assert result["status"] == "unavailable"
    assert result["best_offer_id"] is None


@pytest.mark.parametrize(
    "overrides",
    [
        {"currency": "USD"},
        {"currency": "RMB"},
        {"currency": None},
        {"country": "US"},
        {"final": "617"},
        {"final": 617.0},
        {"final": False},
        {"final": -1},
        {"final": 0},
        {"final": 0, "discount_percent": 100.0},
        {"final": 1235},
        {"initial": 1234.0},
        {"initial": True, "final": 1},
        {"initial": 100_000_001},
        {"initial": 0, "final": 0, "discount_percent": 100},
        {"final": None, "final_formatted": "¥ 6.17"},
    ],
)
async def test_rejects_currency_mismatch_or_invalid_fen(overrides):
    payload = listing()
    payload["42"]["data"]["price_overview"].update(overrides)
    result = await query(payload)
    assert result["offers"] == [] and result["status"] == "unavailable"


async def test_formatted_price_is_never_used_to_calculate_price():
    payload = listing()
    payload["42"]["data"]["price_overview"]["final_formatted"] = "¥ 0.01"
    result = await query(payload)
    assert result["offers"][0]["price_minor"] == 617
    assert result["offers"][0]["edition_scope"] == "app"


async def test_explicit_full_discount_can_have_zero_final_price():
    payload = listing()
    payload["42"]["data"]["price_overview"].update(final=0, discount_percent=100)
    result = await query(payload)
    assert result["offers"][0]["price_minor"] == 0
    assert result["offers"][0]["eligible_for_best"] is False


async def test_other_region_or_invalid_app_id_never_sends_a_request():
    def forbidden(_):
        pytest.fail("unexpected provider call")

    async with httpx.AsyncClient(transport=httpx.MockTransport(forbidden)) as http:
        provider = SteamPriceClient(http)
        result = await provider.get_offers(42, "US")
        assert not result["supported"] and result["status"] == "unsupported"
        assert result["currency"] is None
        for app_id in (True, 0, -1, 2**32, "42"):
            result = await provider.get_offers(app_id)
            assert result["offers"] == [] and result["status"] == "unavailable"


@pytest.mark.parametrize("retry_after, delay", [("120", 120), ("invalid", 60)])
async def test_429_stops_new_clients_in_the_process_until_cooldown_ends(
    monkeypatch, retry_after, delay
):
    now = 10.0
    monkeypatch.setattr(steam_prices, "monotonic", lambda: now)
    monkeypatch.setattr(steam_prices, "_retry_at", 0.0)
    requests = []

    def handle(request):
        requests.append(request)
        if len(requests) == 1:
            return httpx.Response(429, headers={"Retry-After": retry_after})
        return httpx.Response(200, json=listing())

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as http:
        first = SteamPriceClient(http)
        result = await first.get_offers(42)
        assert result["status"] == "unavailable" and first.rate_limited
        assert "限流" in result["notices"][0]
        now += delay - 1
        second = SteamPriceClient(http)
        assert (await second.get_offers(42))["offers"] == []
        assert len(requests) == 1 and second.rate_limited
        now += 1
        assert (await second.get_offers(42))["offers"]
        assert len(requests) == 2 and not second.rate_limited


@pytest.mark.parametrize("case", ["redirect", "timeout", "invalid", "large", "error", "slow"])
async def test_transport_failures_are_sanitized_and_never_retried(case):
    requests = []

    async def handle(request):
        requests.append(request)
        if case == "redirect":
            return httpx.Response(302, headers={"Location": "https://example.org/private"})
        if case == "timeout":
            raise httpx.ReadTimeout("private diagnostic", request=request)
        if case == "invalid":
            return httpx.Response(200, content=b"private diagnostic")
        if case == "large":
            body = b" " * steam_prices.MAX_RESPONSE_BYTES + json.dumps(listing()).encode()
            return httpx.Response(200, content=body)
        if case == "slow":
            await asyncio.sleep(1)
            pytest.fail("deadline missed")
        return httpx.Response(500, text="private diagnostic")

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handle), follow_redirects=True
    ) as http:
        result = await SteamPriceClient(http, timeout=0.1).get_offers(42)
    assert len(requests) == 1
    assert result["status"] == "unavailable" and result["offers"] == []
    assert result["fetched_at"] is None
    assert "private" not in str(result)
