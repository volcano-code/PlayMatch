"""Synthetic HTTP only. Provider observation counts never represent catalog writes."""

import json
from copy import deepcopy

import httpx
import pytest
from playmatch.providers.metadata_sources import normalize_steam_app
from playmatch.review_collection import collect_batch, validate_item

STEAM_URL = "https://store.steampowered.com/app/101/"
IMAGE = "https://shared.akamai.steamstatic.com/store_item_assets/steam/apps/101/header.jpg"


def steam(appid=101, **changes):
    return {
        "success": True,
        "data": {
            "type": "game",
            "steam_appid": appid,
            "name": "Synthetic demo",
            "short_description": "<p>Sample</p> &amp; fixture",
            "platforms": {"windows": True, "linux": False},
            "header_image": IMAGE + "?token=private-parameter",
            "ignored_field": "private-body",
            **changes,
        },
    }


def supplement(url=STEAM_URL):
    return {
        "/games": {"results": [{"id": 42}]},
        "/games/42/stores": {"results": [{"url": url}]},
        "/games/42": {
            "id": 42,
            "slug": "demo",
            "genres": [{"name": "Puzzle"}],
            "tags": [{"name": "Horror"}],
            "description_raw": "private-body",
        },
    }


async def test_review_replays_bounded_facts_and_attributes_fields_without_network(monkeypatch):
    async def network(*args, **kwargs):
        pytest.fail("Synthetic review escaped its mock HTTP transport")

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", network)
    primary = steam(
        genres=[{"description": "Adventure"}],
        categories=[{"description": "Online Co-op"}],
        supported_languages="English, Simplified Chinese",
    )
    fixture = {"steam_store": {"101": primary}, "rawg": supplement()}
    (item,), counts = await collect_batch([101], fixture=fixture, rawg_key="private-real-key")
    validate_item(json.loads(json.dumps(item)))
    assert "private-" not in json.dumps([item, counts])
    assert item["facts"]["rawg"]["steam_url"] == STEAM_URL
    game = item["payload"]
    assert game["image_url"] == IMAGE
    assert game["description"] == "Sample & fixture"
    assert game["coop"] == "online" and game["chinese_support"] == "verified"
    assert game["genres"] == ["Adventure", "Puzzle"]
    assert game["horror"] == "yes"
    assert {row["provider_id"] for row in item["sources"]} == {"steam-store:101", "rawg:42"}
    evidence = {(row["field"], row["url"]) for row in game["evidence"]}
    assert ("horror", "https://rawg.io/games/demo") in evidence
    assert ("genres", "https://rawg.io/games/demo") in evidence
    assert ("genres", STEAM_URL) in evidence
    assert ("coop", STEAM_URL) in evidence
    assert counts["steam_store"]["requests"] == 1 and counts["rawg"]["requests"] == 3
    assert "horror" not in counts["steam_store"]["fields"]
    assert counts["rawg"]["fields"] == {"horror": 1, "genres": 1, "themes": 1}
    # Operator validation uses the same source hashes as an ordinary worker.
    worker, _ = normalize_steam_app(
        primary["data"],
        101,
        item["observed_at"],
        rawg={**fixture["rawg"]["/games/42"], "_playmatch_verified_steam_appid": 101},
    )
    assert worker["sources"] == item["sources"]
    assert "facts" not in worker


@pytest.mark.parametrize(
    ("case", "reason"),
    [
        ("failed", "provider_unavailable"),
        ("wrong_id", "unmatched"),
        ("ambiguous", "ambiguous_mapping"),
        ("detail_mismatch", "identity_conflict"),
        ("invalid_label", "invalid_metadata"),
    ],
)
async def test_bad_supplement_retains_unknown_steam_fields(case, reason):
    rawg = supplement()
    if case == "failed":
        rawg["/games"] = 503
    elif case == "wrong_id":
        rawg = supplement("https://store.steampowered.com/app/102/")
    elif case == "ambiguous":
        rawg["/games/42/stores"]["results"].append({"url": STEAM_URL.replace("101", "102")})
    elif case == "detail_mismatch":
        rawg["/games/42"]["id"] = 42.0
    elif case == "invalid_label":
        rawg["/games/42"]["tags"].append({"name": "x" * 101})
    fixture = {"steam_store": {"101": steam()}, "rawg": rawg}
    (item,), counts = await collect_batch([101], fixture=fixture)
    assert set(item["facts"]) == {"steam_store"}
    assert len(item["sources"]) == 1
    assert all(item["payload"][k] == "unknown" for k in ("horror", "chinese_support", "coop"))
    assert counts["rawg"]["reasons"][f"record:{reason}"] == 1


async def test_review_allows_only_base_pc_identity_and_safe_projected_text():
    fixture = {
        "steam_store": {
            "101": steam(type="dlc"),
            "102": steam(102, platforms={"windows": False}),
            "103": steam(103, name="https://private.invalid/?token=private-body"),
            "104": steam(105),
        },
        "rawg": supplement(),
    }
    items, counts = await collect_batch([101, 102, 103, 104], fixture=fixture)
    assert items == [
        {"appid": 101, "error": "not_verified_base_game"},
        {"appid": 102, "error": "pc_platform_missing"},
        {"appid": 103, "error": "invalid_metadata"},
        {"appid": 104, "error": "identity_conflict"},
    ]
    assert counts["rawg"]["requests"] == 0 and counts["rawg"]["skipped"] == 4
    assert "private" not in json.dumps([items, counts])


async def test_failed_primary_is_a_single_attempt_with_per_id_rejections():
    items, counts = await collect_batch([2, 1], fixture={"steam_store": 429})
    assert items == [{"appid": i, "error": "rate_limited"} for i in (2, 1)]
    assert counts["steam_store"]["requests"] == counts["steam_store"]["failed"] == 1
    assert counts["steam_store"]["rejected"] == 2


async def test_invalid_batch_or_fixture_rejected_before_call(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Invalid requests must be rejected before opening HTTP")

    monkeypatch.setattr(httpx, "AsyncClient", forbidden)
    for invalid in ([], [1, 1], [True], [1.0], ["101"], [2**32], [0], list(range(1, 12))):
        with pytest.raises(ValueError, match="invalid_appids"):
            await collect_batch(invalid, fixture={"steam_store": {}})
    for invalid in ([], {}, {"steam_store": {}, "rawg": []}, {"steam_store": {}, "url": "other"}):
        with pytest.raises(ValueError, match="invalid_fixture"):
            await collect_batch([101], fixture=invalid)


async def test_offline_replay_rejects_untrusted_claims_even_with_a_fresh_outer_digest():
    (item,), _ = await collect_batch(
        [101], fixture={"steam_store": {"101": steam()}, "rawg": supplement()}
    )
    for path, value in (
        (("appid",), 101.0),
        (("observed_at",), "2026-01-01T00:00:00"),
        (("payload", "metadata_status"), "curated"),
        (("payload", "aliases"), ["unreviewed alias"]),
        (("payload", "steam_app_id"), 101.0),
        (("payload", "coop"), "online"),
        (("payload", "chinese_support"), "verified"),
        (("payload", "store_url"), STEAM_URL.replace("101", "102")),
        (("payload", "evidence", 0, "url"), "https://untrusted.invalid/"),
        (("payload", "evidence", 0, "extra"), True),
        (("payload", "evidence"), []),
        (("sources", 0, "content_hash"), "0" * 64),
        (("sources", 1, "provider_id"), "rawg:43"),
        (("facts", "rawg", "steam_url"), STEAM_URL + "?token=private"),
        (("facts", "rawg", "steam_url"), STEAM_URL + "../../app/102/"),
        (("facts", "rawg", "steam_url"), STEAM_URL.replace("101", "102")),
        (("facts", "rawg", "_playmatch_verified_steam_appid"), 101),
        (("facts", "steam_store", "type"), "dlc"),
        (("facts", "steam_store", "platforms", "windows"), 1),
        (("facts", "steam_store", "platforms", "windows"), False),
        (("facts", "steam_store", "categories"), ["Online Co-op"]),
    ):
        changed = deepcopy(item)
        parent = changed
        for k in path[:-1]:
            parent = parent[k]
        parent[path[-1]] = value
        with pytest.raises(ValueError, match="^invalid_metadata$"):
            validate_item(changed)
    for image in (
        IMAGE + "?token=private",
        IMAGE.replace("101", "102"),
        IMAGE.replace("https:", "http:"),
        IMAGE.replace(".com/", ".com.evil.invalid/"),
    ):
        changed = deepcopy(item)
        changed["payload"]["image_url"] = changed["facts"]["steam_store"]["image_url"] = image
        with pytest.raises(ValueError, match="^invalid_metadata$"):
            validate_item(changed)
    changed = deepcopy(item)
    changed["facts"]["rawg"]["slug"] += "\n"
    for row in changed["payload"]["evidence"]:
        if row["url"].startswith("https://rawg.io/"):
            row["url"] += "\n"
    with pytest.raises(ValueError, match="^invalid_metadata$"):
        validate_item(changed)
