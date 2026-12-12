"""Synthetic observations only. Never query price providers during tests."""

import asyncio
import json

import pytest
from playmatch import workflow


@pytest.mark.parametrize(
    ("country", "query", "amount"),
    [
        ("CN", "预算人民币19.99元", 1999),
        ("CN", "预算 0 元", 0),
        ("CN", "预算 50", 5000),
        ("CN", "预算为 50 块钱", 5000),
        ("CN", "预算：80块", 8000),
        ("US", "预算为25美金", 2500),
        ("CN", "时间预算 8 小时", None),
        ("CN", "预算 12 人民币", 1200),
        ("CN", "不超过 5 小时", None),
        ("US", "under 20 GB", None),
        ("CN", "预算 10.999 元", None),
        ("CN", "不超过 ￥ 50", 5000),
        ("CN", "预算 CNY 30", 3000),
        ("US", "under $3.50", 350),
        ("US", "预算 12.34 美元", 1234),
    ],
)
def test_regional_minor_units(country, query, amount):
    intent = workflow.rule_intent({"query": query, "country": country})
    assert intent["budget_minor"] == amount
    assert intent["players"] is None
    assert intent["budget_currency_conflict"] is None


def run_budget(settings, catalog, *, country="CN", query="经营", amount=1000, progress=None):
    graph = workflow.build_graph(settings, progress or (lambda *_: None))
    return graph.invoke(
        {
            "request": {"country": country, "query": query, "budget_minor": amount},
            "catalog": catalog,
            "feedback": [],
        }
    )


@pytest.mark.parametrize(
    ("country", "query"),
    [
        ("CN", "经营预算 100 美元"),
        ("CN", "经营预算：20美元"),
        ("CN", "经营预算为20美金"),
        ("CN", "经营预算 30 刀"),
        ("CN", "经营预算 300 韩元"),
        ("CN", "经营预算 60 KRW"),
        ("US", "经营预算 50 块"),
        ("CN", "经营 under $15"),
        ("CN", "经营预算 300 日元"),
        ("CN", "经营预算 30 元，不超过 5 USD"),
        ("US", "经营预算人民币 50 元"),
        ("US", "经营预算 ¥50"),
    ],
)
def test_currency_conflict_blocks_even_with_form_budget(
    monkeypatch, settings, catalog, country, query
):
    settings.steam_cn_prices_enabled = True
    monkeypatch.setattr(workflow, "_prices_for", lambda *_: pytest.fail("conflicted budget"))
    result = run_budget(settings, catalog, country=country, query=query)
    assert result["intent"]["budget_currency_conflict"]
    assert result["results"]
    assert any("币种" in item for item in result["results"][0]["tradeoffs"])


def test_no_price_request_for_disabled_cn_or_absent_budget(monkeypatch, settings, catalog):
    monkeypatch.setattr(workflow, "_prices_for", lambda *_: pytest.fail("unrequested price"))
    settings.steam_cn_prices_enabled = False
    result = run_budget(settings, catalog)
    assert any("未启用" in item for item in result["warnings"])
    settings.steam_cn_prices_enabled = True
    result = run_budget(settings, catalog, amount=None)
    assert not any("预算" in item for item in result["results"][0]["tradeoffs"])


def quote(app_id, *, package_id=None, amount=3999):
    fetched = "2026-10-20T12:34:56Z"
    scope = "package" if package_id else "app"
    return {
        "supported": True,
        "country": "CN",
        "currency": "CNY",
        "status": "partial",
        "fetched_at": fetched,
        "best_offer_id": None,
        "notices": ["fixture-only provider notice"],
        "offers": [
            {
                "id": f"steam_store:CN:{scope}:{package_id or app_id}",
                "provider": "steam_store",
                "store": "Steam",
                "country": "CN",
                "currency": "CNY",
                "price_minor": amount,
                "regular_price_minor": 5999,
                "url": f"https://store.steampowered.com/app/{app_id}/?cc=cn",
                "fetched_at": fetched,
                "edition": "Synthetic game",
                "edition_scope": scope,
                "package_id": package_id,
                "activation_status": "unknown",
                "eligible_for_best": False,
            }
        ],
    }


@pytest.fixture
def cn_prices(settings, monkeypatch):
    settings.steam_cn_prices_enabled = True

    def no_us_fallback(*args, **kwargs):
        pytest.fail("Unexpected US lookup")

    monkeypatch.setattr(workflow, "CheapSharkClient", no_us_fallback)

    def install(lookup):
        monkeypatch.setattr(workflow.SteamPriceClient, "get_offers", lookup)

    return install


@pytest.mark.parametrize(("package", "amount"), [(None, 3999), (123, 800), (None, 0)])
def test_cn_observation_is_a_dated_tradeoff_only(cn_prices, settings, catalog, package, amount):
    calls = []
    events = []

    async def lookup(self, steam_app_id, country):
        calls.append((steam_app_id, country))
        return quote(steam_app_id, package_id=package, amount=amount)

    cn_prices(lookup)
    result = run_budget(
        settings,
        catalog,
        query="经营，预算人民币10元",
        amount=None,
        progress=lambda *args: events.append(args),
    )
    assert calls == [(catalog[0]["steam_app_id"], "CN")]
    assert [item["game"]["id"] for item in result["results"]] == ["farm"]
    assert result["candidates"][0]["budget_status"] == "unverified"
    note = result["results"][0]["tradeoffs"][0]
    assert "Steam 中国区" in note
    if package:
        assert "购买包 123" in note
    else:
        assert "应用页" in note and "版本" in note
    assert "2026-10-20 12:34:56 UTC" in note
    assert f"¥{amount // 100}.{amount % 100:02d}（CNY）" in note
    assert ("高于输入金额" in note) == (amount > 1000)
    assert "激活资格未知" in note and "预算尚未核验" in note
    assert result["warnings"]
    assert "fixture-only" not in json.dumps(result)
    assert "¥" not in json.dumps([result["intent"], result["request"], events], ensure_ascii=False)


@pytest.mark.parametrize(
    "changes",
    [
        {"country": "US"},
        {"currency": "USD"},
        {"activation_status": "verified", "eligible_for_best": True},
        {"price_minor": True},
        {"fetched_at": "invalid"},
        {"url": "https://store.steampowered.com/app/999/?cc=cn"},
    ],
)
def test_mismatched_or_invalid_observation_cannot_influence_budget(
    cn_prices, settings, catalog, changes
):
    async def lookup(self, steam_app_id, country):
        raw = quote(steam_app_id)
        raw["offers"][0].update(changes)
        return raw

    cn_prices(lookup)
    result = run_budget(settings, catalog)
    assert [item["game"]["id"] for item in result["results"]] == ["farm"]
    notes = " ".join(result["results"][0]["tradeoffs"])
    assert "预算尚未核验" in notes and "¥" not in notes


@pytest.mark.parametrize("failure", ["timeout", "unavailable", None])
def test_batch_is_serial_bounded_and_keeps_candidates_on_failure(
    cn_prices, settings, catalog, monkeypatch, failure
):
    sample = [{**catalog[0], "id": f"farm-{i}", "steam_app_id": 100 + i} for i in range(7)]
    calls = []
    active = False
    if failure == "timeout":
        # Deterministic deadline at the next event-loop yield. The first
        # synthetic lookup completes without yielding so its quote survives.
        monkeypatch.setattr(workflow, "BUDGET_TIMEOUT_SECONDS", 0)

    async def lookup(self, steam_app_id, country):
        nonlocal active
        assert not active
        active = True
        calls.append(steam_app_id)
        if len(calls) == 2:
            await asyncio.sleep(0)
            if failure == "timeout":
                pytest.fail("Batch deadline did not cancel slow provider")
            if failure == "unavailable":
                return {"status": "unavailable", "offers": [], "notices": ["429"]}
        active = False
        return quote(steam_app_id)

    cn_prices(lookup)
    result = run_budget(settings, sample)
    assert len(result["results"]) == 5
    assert calls == ([100, 101] if failure else [100, 101, 102, 103, 104])
    assert all(row["budget_status"] == "unverified" for row in result["candidates"])
    assert sum("budget_observation" in row for row in result["candidates"]) == (1 if failure else 5)


def test_resumed_inconsistent_market_skips_network(monkeypatch, settings, catalog):
    settings.steam_cn_prices_enabled = True
    state = run_budget(settings, catalog, amount=None)
    state["intent"].update(currency="USD", budget_minor=500)
    monkeypatch.setattr(workflow, "_prices_for", lambda *_: pytest.fail("mixed currency"))
    output = workflow.build_graph(settings, lambda *_: None, resume_after="filter").invoke(state)
    assert any("地区与币种" in item for item in output["warnings"])
    assert all(row["budget_status"] == "unverified" for row in output["candidates"])


@pytest.mark.parametrize("verified", [True, False])
def test_us_budget_only_filters_verified_above_target(monkeypatch, settings, catalog, verified):
    async def lookup(self, steam_app_id, country):
        assert country == "US"
        raw = quote(steam_app_id)
        raw.update(country="US", currency="USD")
        raw["offers"][0].update(
            id="cheapshark:test",
            country="US",
            currency="USD",
            provider="cheapshark",
            edition_scope="listing",
            url="https://www.cheapshark.com/redirect?dealID=test",
            activation_status="verified" if verified else "unknown",
            eligible_for_best=verified,
        )
        return raw

    monkeypatch.setattr(workflow.CheapSharkClient, "get_offers", lookup)
    result = run_budget(settings, catalog, country="US")
    assert len(result["results"]) == (0 if verified else 1)
