"""Provider observations from deterministic HTTP fixtures, never live upstream data."""

import json
from types import SimpleNamespace

import httpx
import pytest
from playmatch import metadata_observation
from playmatch.metadata_observation import MetadataObservation, observe_request
from playmatch.providers.cheapshark import ProviderRequestError
from playmatch.providers.igdb import IGDBClient
from playmatch.providers.metadata_sources import (
    IGDBMetadataProvider,
    RAWGClient,
    SteamRawgMetadataProvider,
    SteamStoreClient,
)


def steam_data(**changes):
    return {
        "type": "game",
        "steam_appid": 900001,
        "name": "Synthetic metadata observation fixture",
        "short_description": "Synthetic cooperative exploration fixture.",
        "platforms": {"windows": True},
        "supported_languages": "English, Simplified Chinese",
        "genres": [{"description": "Adventure"}],
        "categories": [{"description": "Online Co-op"}],
        **changes,
    }


def igdb_data():
    return {
        "id": 123,
        "name": "Synthetic metadata observation fixture",
        "summary": "Synthetic cooperative exploration fixture.",
        "url": "https://www.igdb.com/games/synthetic-observation-fixture",
        "updated_at": 1767225600,
        "game_type": {"type": "Main Game"},
        "platforms": [{"id": 6, "name": "PC (Microsoft Windows)"}],
        "themes": [{"name": "Science fiction"}],
        "genres": [{"name": "Adventure"}],
        "external_games": [
            {
                "uid": "900001",
                "url": "https://store.steampowered.com/app/900001/",
                "external_game_source": {"name": "Steam"},
            }
        ],
    }


async def no_wait(_):
    pass


def test_snapshot_is_detached_bounded_and_does_not_retain_untrusted_values(monkeypatch):
    observation = MetadataObservation()
    ticks = iter([10.0, 10.0125])
    monkeypatch.setattr(
        metadata_observation, "time", SimpleNamespace(monotonic=lambda: next(ticks))
    )
    with observe_request(observation, "igdb", authentication=True):
        pass
    observation.request("igdb", outcome="fixture-secret https://private.invalid", duration_ms=-1)
    observation.record(
        "igdb",
        outcome="accepted",
        fields={"description", "fixture-secret", "900001", "https://private.invalid"},
    )
    observation.record("igdb", outcome="rejected", reason="fixture-secret", fields={"coop"})
    row = observation.snapshot()["igdb"]
    assert row["requests"] == 2
    assert row["auth_requests"] == 1
    assert row["succeeded"] == row["failed"] == 1
    assert row["duration_ms_total"] == pytest.approx(12.5)
    assert row["duration_ms_max"] == pytest.approx(12.5)
    assert row["fields"] == {"description": 1}
    assert row["reasons"] == {"request:unknown_error": 1, "record:unknown_error": 1}
    assert "fixture-secret" not in json.dumps(observation.snapshot())
    assert "private.invalid" not in json.dumps(observation.snapshot())
    assert "900001" not in json.dumps(observation.snapshot())
    row["fields"]["description"] = 99
    assert observation.snapshot()["igdb"]["fields"]["description"] == 1


@pytest.mark.parametrize("steam_horror", [False, True])
async def test_real_http_attempts_and_field_coverage_are_owned_by_each_source(steam_horror):
    paths = []

    def handler(request):
        paths.append(request.url.path)
        if request.url.host == "store.steampowered.com":
            genres = [{"description": "Horror" if steam_horror else "Adventure"}]
            return httpx.Response(
                200, json={"900001": {"success": True, "data": steam_data(genres=genres)}}
            )
        if request.url.path == "/api/games":
            return httpx.Response(200, json={"results": [{"id": 42}]})
        if request.url.path == "/api/games/42/stores":
            return httpx.Response(
                200, json={"results": [{"url": "https://store.steampowered.com/app/900001/"}]}
            )
        return httpx.Response(
            200,
            json={
                "id": 42,
                "slug": "synthetic-observation",
                "genres": [{"name": "Puzzle"}],
                "tags": [{"name": "Horror"}],
            },
        )

    observation = MetadataObservation()
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        provider = SteamRawgMetadataProvider(
            steam_client=SteamStoreClient(http),
            rawg_client=RAWGClient("fixture-secret", http, spacing_seconds=0),
        )
        provider.set_observer(observation)
        result = await provider.lookup_batch([900001])
        provider.set_observer(None)
    steam, rawg = (observation.snapshot()[key] for key in ("steam_store", "rawg"))
    assert len(paths) == steam["requests"] + rawg["requests"] == 4
    assert steam["requests"] == 1 and rawg["requests"] == 3
    assert steam["failed"] == rawg["failed"] == 0
    assert steam["accepted"] == rawg["accepted"] == 1
    assert steam["fields"] == {
        "description": 1,
        "platforms": 1,
        "genres": 1,
        "themes": 1,
        "chinese_support": 1,
        "coop": 1,
        **({"horror": 1} if steam_horror else {}),
    }
    assert rawg["fields"] == {
        "genres": 1,
        "themes": 1,
        **({} if steam_horror else {"horror": 1}),
    }
    assert len(result[900001]["sources"]) == 2
    assert "fixture-secret" not in json.dumps(observation.snapshot())


@pytest.mark.parametrize(
    ("status", "request_reason", "record_reason"),
    [(429, "rate_limited", "rate_limited"), (200, "invalid_json", "invalid_response")],
)
async def test_optional_rawg_failure_remains_visible_after_successful_steam_fallback(
    status, request_reason, record_reason
):
    def handler(request):
        if request.url.host == "store.steampowered.com":
            return httpx.Response(200, json={"900001": {"success": True, "data": steam_data()}})
        return httpx.Response(status, text="fixture-secret upstream-body")

    observation = MetadataObservation()
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        provider = SteamRawgMetadataProvider(
            steam_client=SteamStoreClient(http),
            rawg_client=RAWGClient("fixture-secret", http, spacing_seconds=0),
        )
        provider.set_observer(observation)
        result = await provider.lookup_batch([900001])
    assert result[900001]["payload"]["steam_app_id"] == 900001
    assert len(result[900001]["sources"]) == 1
    assert observation.snapshot()["steam_store"]["accepted"] == 1
    rawg = observation.snapshot()["rawg"]
    assert rawg["requests"] == rawg["failed"] == rawg["rejected"] == 1
    assert rawg["reasons"] == {"request:" + request_reason: 1, "record:" + record_reason: 1}
    assert rawg["fields"] == {}
    assert "fixture-secret" not in json.dumps(observation.snapshot())


async def test_no_exact_rawg_mapping_is_rejected_without_a_detail_request():
    paths = []

    def handler(request):
        paths.append(request.url.path)
        if request.url.host == "store.steampowered.com":
            return httpx.Response(200, json={"900001": {"success": True, "data": steam_data()}})
        if request.url.path == "/api/games":
            return httpx.Response(200, json={"results": [{"id": 42}]})
        if request.url.path == "/api/games/42/stores":
            return httpx.Response(
                200, json={"results": [{"url": "https://store.steampowered.com/app/900002/"}]}
            )
        pytest.fail("Must not load detail without exact Steam identity")

    observation = MetadataObservation()
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        provider = SteamRawgMetadataProvider(
            steam_client=SteamStoreClient(http),
            rawg_client=RAWGClient("fixture-secret", http, spacing_seconds=0),
        )
        provider.set_observer(observation)
        await provider.lookup_batch([900001])
    rawg = observation.snapshot()["rawg"]
    assert len(paths) == 3
    assert rawg["requests"] == rawg["succeeded"] == 2
    assert rawg["rejected"] == 1 and rawg["accepted"] == 0
    assert rawg["reasons"] == {"record:unmatched": 1}


@pytest.mark.parametrize(
    ("case", "reason", "requests"),
    [
        ("malformed_search", "invalid_response", 1),
        ("ambiguous", "ambiguous_mapping", 3),
        ("wrong_detail", "identity_conflict", 3),
        ("invalid_slug", "invalid_metadata", 3),
    ],
)
async def test_rawg_rejection_reasons_distinguish_identity_and_normalization_failures(
    case, reason, requests
):
    def handler(request):
        if request.url.host == "store.steampowered.com":
            return httpx.Response(200, json={"900001": {"success": True, "data": steam_data()}})
        if request.url.path == "/api/games":
            if case == "malformed_search":
                return httpx.Response(200, json={"fixture-private-text": "not a results list"})
            ids = [42, 43] if case == "ambiguous" else [42]
            return httpx.Response(200, json={"results": [{"id": value} for value in ids]})
        if request.url.path.endswith("/stores"):
            return httpx.Response(
                200, json={"results": [{"url": "https://store.steampowered.com/app/900001/"}]}
            )
        return httpx.Response(
            200,
            json={
                "id": 999 if case == "wrong_detail" else 42,
                "slug": "private.invalid?fixture-secret" if case == "invalid_slug" else "fixture",
                "tags": [{"name": "Horror"}],
            },
        )

    observation = MetadataObservation()
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        provider = SteamRawgMetadataProvider(
            steam_client=SteamStoreClient(http),
            rawg_client=RAWGClient("fixture-secret", http, spacing_seconds=0),
        )
        provider.set_observer(observation)
        result = await provider.lookup_batch([900001])
    assert len(result[900001]["sources"]) == 1
    rawg = observation.snapshot()["rawg"]
    assert rawg["requests"] == rawg["succeeded"] == requests
    assert rawg["accepted"] == 0 and rawg["rejected"] == 1
    assert rawg["reasons"] == {"record:" + reason: 1}
    assert rawg["fields"] == {}
    assert "fixture-secret" not in json.dumps(observation.snapshot())


@pytest.mark.parametrize(
    ("status", "content", "request_reason", "record_reason"),
    [
        (429, "fixture-secret", "rate_limited", "rate_limited"),
        (200, "fixture-secret invalid-json", "invalid_json", "invalid_response"),
        (200, "[]", "invalid_response", "invalid_response"),
    ],
)
async def test_steam_http_failures_count_actual_attempts_and_sanitize_payloads(
    status, content, request_reason, record_reason
):
    observation = MetadataObservation()
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _: httpx.Response(status, text=content))
    ) as http:
        provider = SteamRawgMetadataProvider(steam_client=SteamStoreClient(http))
        provider.set_observer(observation)
        with pytest.raises(ProviderRequestError):
            await provider.lookup_batch([900001, 900002])
    row = observation.snapshot()["steam_store"]
    assert row["requests"] == row["failed"] == 1
    assert row["rejected"] == 2
    assert row["accepted"] == 0
    assert row["reasons"] == {
        "request:" + request_reason: 1,
        "record:" + record_reason: 2,
    }
    assert "fixture-secret" not in json.dumps(observation.snapshot())


async def test_successful_http_does_not_imply_accepted_steam_metadata_or_known_fields():
    observation = MetadataObservation()
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda _: httpx.Response(
                200,
                json={"900001": {"success": True, "data": steam_data(type="dlc")}},
            )
        )
    ) as http:
        provider = SteamRawgMetadataProvider(steam_client=SteamStoreClient(http))
        provider.set_observer(observation)
        result = await provider.lookup_batch([900001])
    row = observation.snapshot()["steam_store"]
    assert result[900001] == {"error": "not_verified_base_game"}
    assert row["requests"] == row["succeeded"] == 1
    assert row["accepted"] == 0 and row["rejected"] == 1
    assert row["fields"] == {}


async def test_old_fixture_clients_do_not_fabricate_network_counts_and_detach_is_effective():
    class OldFixture:
        async def lookup_batch(self, appids):
            return {appid: {"data": steam_data()} for appid in appids}

    observation = MetadataObservation()
    provider = SteamRawgMetadataProvider(steam_client=OldFixture())
    provider.set_observer(observation)
    await provider.lookup_batch([900001])
    before = observation.snapshot()
    assert before["steam_store"]["requests"] == 0
    assert before["steam_store"]["accepted"] == 1
    provider.set_observer(None)
    await provider.lookup_batch([900001])
    assert observation.snapshot() == before


async def test_igdb_auth_refresh_and_rate_limit_retries_count_every_http_attempt():
    calls = []
    statuses = iter([401, 429, 200, 200])

    def handler(request):
        calls.append(request.url.host)
        if request.url.host == "id.twitch.tv":
            return httpx.Response(
                200, json={"access_token": "fixture-private-token", "expires_in": 3600}
            )
        status = next(statuses)
        return httpx.Response(status, json=[igdb_data()], headers={"Retry-After": "0"})

    observation = MetadataObservation()
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client = IGDBClient(
            http, client_id="fixture-client", client_secret="fixture-private-secret", sleep=no_wait
        )
        provider = IGDBMetadataProvider(client)
        provider.set_observer(observation)
        first = await provider.lookup_batch([900001])
        second = await provider.lookup_batch([900001])
        provider.set_observer(None)
    row = observation.snapshot()["igdb"]
    assert row["requests"] == len(calls) == 6
    assert row["auth_requests"] == calls.count("id.twitch.tv") == 2
    assert row["failed"] == 2 and row["succeeded"] == 4
    assert row["accepted"] == 2
    assert row["reasons"] == {"request:authentication_failed": 1, "request:rate_limited": 1}
    assert row["fields"] == {"description": 2, "platforms": 2, "genres": 2, "themes": 2}
    assert first[900001]["provider_id"] == second[900001]["provider_id"]
    assert "fixture-private" not in json.dumps(observation.snapshot())


@pytest.mark.parametrize("fail_auth", [True, False])
async def test_igdb_invalid_json_is_counted_in_authentication_or_data_attempt(fail_auth):
    def handler(request):
        if request.url.host == "id.twitch.tv" and not fail_auth:
            return httpx.Response(200, json={"access_token": "fixture-token", "expires_in": 3600})
        return httpx.Response(200, text="fixture-secret invalid-json")

    observation = MetadataObservation()
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        provider = IGDBMetadataProvider(
            IGDBClient(http, client_id="fixture-id", client_secret="fixture-secret", sleep=no_wait)
        )
        provider.set_observer(observation)
        with pytest.raises(ProviderRequestError):
            await provider.lookup_batch([900001])
    row = observation.snapshot()["igdb"]
    reason = "invalid_token_response" if fail_auth else "invalid_json"
    assert row["requests"] == (1 if fail_auth else 2)
    assert row["auth_requests"] == row["failed"] == row["rejected"] == 1
    assert row["reasons"] == {"request:" + reason: 1, "record:" + reason: 1}
    assert "fixture-secret" not in json.dumps(observation.snapshot())


async def test_unconfigured_igdb_never_invents_http_attempts():
    def forbidden(_):
        pytest.fail("Unconfigured client must not send HTTP")

    observation = MetadataObservation()
    async with httpx.AsyncClient(transport=httpx.MockTransport(forbidden)) as http:
        provider = IGDBMetadataProvider(IGDBClient(http, client_id="", client_secret=""))
        provider.set_observer(observation)
        with pytest.raises(ProviderRequestError, match="not_configured"):
            await provider.lookup_batch([900001])
    row = observation.snapshot()["igdb"]
    assert row["requests"] == row["failed"] == row["auth_requests"] == 0
    assert row["rejected"] == 1
    assert row["reasons"] == {"record:not_configured": 1}


async def test_igdb_authentication_rate_limit_is_a_single_failed_auth_request():
    observation = MetadataObservation()
    hosts = []

    def handler(request):
        hosts.append(request.url.host)
        return httpx.Response(429, text="fixture-secret")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        provider = IGDBMetadataProvider(
            IGDBClient(http, client_id="fixture-id", client_secret="fixture-secret", sleep=no_wait)
        )
        provider.set_observer(observation)
        with pytest.raises(ProviderRequestError, match="authentication_failed"):
            await provider.lookup_batch([900001])
    assert hosts == ["id.twitch.tv"]
    row = observation.snapshot()["igdb"]
    assert row["requests"] == row["failed"] == row["auth_requests"] == row["rejected"] == 1
    assert row["reasons"] == {"request:rate_limited": 1, "record:authentication_failed": 1}


async def test_unexpected_transport_error_is_observed_without_exception_text():
    def broken(_):
        raise RuntimeError("fixture-secret https://private.invalid/900001")

    observation = MetadataObservation()
    async with httpx.AsyncClient(transport=httpx.MockTransport(broken)) as http:
        provider = SteamRawgMetadataProvider(steam_client=SteamStoreClient(http))
        provider.set_observer(observation)
        with pytest.raises(RuntimeError):
            await provider.lookup_batch([900001])
    row = observation.snapshot()["steam_store"]
    assert row["requests"] == row["failed"] == row["rejected"] == 1
    assert row["reasons"] == {"request:unknown_error": 1, "record:unknown_error": 1}
    assert "fixture-secret" not in json.dumps(observation.snapshot())
    assert "private.invalid" not in json.dumps(observation.snapshot())
