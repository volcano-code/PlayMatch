"""P1.5 Steam AppDetails requests, using only synthetic HTTP streams."""

import json
from datetime import UTC, datetime
from types import SimpleNamespace

import httpx
import pytest
from playmatch.metadata_observation import MetadataObservation
from playmatch.providers import metadata_sources
from playmatch.providers.cheapshark import ProviderRequestError
from playmatch.providers.metadata_sources import (
    RAWGClient,
    SteamRawgMetadataProvider,
    SteamStoreClient,
)


def success(appid):
    return {
        "success": True,
        "data": {
            "steam_appid": appid,
            "type": "game",
            "name": "Synthetic sample",
            "short_description": "Synthetic fixture.",
            "platforms": {"windows": True},
        },
    }


async def test_one_request_per_app_in_order_with_pacing_and_independent_rejections(monkeypatch):
    clock = 0
    requests = []
    observations = MetadataObservation()
    entries = {"1": success(1), "3": {"success": False}, "4": success(5), "2": success(2)}

    async def sleep(delay):
        nonlocal clock
        clock += delay

    async def handler(request):
        nonlocal clock
        appid = request.url.params["appids"]
        requests.append((appid, clock))
        clock += 1 if appid == "3" else 0.125
        assert request.method == "GET"
        assert (
            request.url.host == "store.steampowered.com" and request.url.path == "/api/appdetails"
        )
        assert dict(request.url.params) == {"appids": appid, "l": "english", "cc": "us"}
        return httpx.Response(200, json={appid: entries[appid]})

    monkeypatch.setattr(metadata_sources, "time", SimpleNamespace(monotonic=lambda: clock))
    monkeypatch.setattr(metadata_sources.asyncio, "sleep", sleep)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        provider = SteamRawgMetadataProvider(steam_client=SteamStoreClient(http))
        provider.set_observer(observations)
        result = await provider.lookup_batch([1, 3, 4, 2])
    assert requests == [("1", 0), ("3", 0.5), ("4", 1.5), ("2", 2)]
    assert result[1]["payload"]["id"] == "steam-1"
    assert result[3] == {"error": "unmatched"}
    assert result[4] == {"error": "identity_conflict"}
    assert result[2]["payload"]["id"] == "steam-2"
    steam = observations.snapshot()["steam_store"]
    assert steam["requests"] == steam["succeeded"] == 4
    assert steam["accepted"] == steam["rejected"] == 2


async def test_timestamp_bound_to_each_response_for_sources_and_evidence(monkeypatch):
    second = 0

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 1, 1, 0, 0, second, tzinfo=UTC)

    def handler(request):
        nonlocal second
        second += 1
        appid = request.url.params["appids"]
        return httpx.Response(200, json={appid: success(int(appid))})

    monkeypatch.setattr(metadata_sources, "datetime", Clock)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        provider = SteamRawgMetadataProvider(steam_client=SteamStoreClient(http, spacing_seconds=0))
        result = await provider.lookup_batch([1, 2])
    for appid, entry in result.items():
        expected = f"2026-01-01T00:00:0{appid}+00:00"
        assert entry["observed_at"] == expected
        assert entry["updated_at"] == int(datetime.fromisoformat(expected).timestamp() * 1000)
        assert {source["observed_at"] for source in entry["sources"]} == {expected}
        assert {row["observed_at"] for row in entry["payload"]["evidence"]} == {expected}


@pytest.mark.parametrize(
    ("failure", "code"),
    [
        (429, "rate_limited"),
        (403, "authentication_failed"),
        (400, "provider_unavailable"),
        (503, "provider_unavailable"),
        (302, "provider_unavailable"),
        ("disconnect", "network_unavailable"),
        ("timeout", "timeout"),
        ("bad_body", "invalid_response"),
    ],
)
async def test_infrastructure_error_aborts_remaining_batch_without_retries_or_redirects(
    failure, code
):
    requested = []
    observations = MetadataObservation()

    def handler(request):
        requested.append(request.url.params["appids"])
        if requested == ["1"]:
            return httpx.Response(200, json={"1": success(1)})
        if failure == "disconnect":
            raise httpx.ConnectError("private")
        if failure == "timeout":
            raise httpx.ReadTimeout("private")
        if failure == "bad_body":
            return httpx.Response(200, content=b"private")
        return httpx.Response(
            failure, text="private", headers={"Location": "https://example.invalid"}
        )

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler), follow_redirects=True
    ) as http:
        provider = SteamRawgMetadataProvider(steam_client=SteamStoreClient(http, spacing_seconds=0))
        provider.set_observer(observations)
        with pytest.raises(ProviderRequestError) as error:
            await provider.lookup_batch([1, 2, 3])
    assert requested == ["1", "2"]
    assert str(error.value) == code
    steam = observations.snapshot()["steam_store"]
    assert steam["requests"] == 2
    assert steam["succeeded"] == steam["failed"] == 1
    assert steam["rejected"] == 3 and steam["accepted"] == 0
    assert steam["reasons"]["record:" + code] == 3
    assert "private" not in json.dumps(steam)


async def test_stream_is_closed_on_first_oversize_chunk(monkeypatch):
    monkeypatch.setattr(metadata_sources, "MAX_RESPONSE_BYTES", 10)
    observations = MetadataObservation()

    class Chunked(httpx.AsyncByteStream):
        closed = False

        async def __aiter__(self):
            yield b"12345"
            yield b"678901"
            pytest.fail("The client must not wait for the rest of an oversized response")

        async def aclose(self):
            self.closed = True

    body = Chunked()
    transport = httpx.MockTransport(lambda _: httpx.Response(200, stream=body))
    async with httpx.AsyncClient(transport=transport) as http:
        client = SteamStoreClient(http)
        client.set_observer(observations)
        with pytest.raises(ProviderRequestError, match="response_too_large"):
            await client.lookup_batch([1])
        assert body.closed
    assert observations.snapshot()["steam_store"]["reasons"] == {"request:response_too_large": 1}


async def test_rejects_entire_invalid_batch_before_network_and_advertises_per_app_cost():
    def forbidden(_):
        pytest.fail("The whole batch must be validated before the first request")

    async with httpx.AsyncClient(transport=httpx.MockTransport(forbidden)) as http:
        client = SteamStoreClient(http)
        for invalid in ([], [1, 1], [1, True], [1, 0], [1, 2**32], [1, []], list(range(1, 12))):
            with pytest.raises(ValueError):
                await client.lookup_batch(invalid)
        plain = SteamRawgMetadataProvider(steam_client=client)
        rawg = SteamRawgMetadataProvider(
            steam_client=client, rawg_client=RAWGClient("fixture", http)
        )
        assert plain.request_units_per_app == 1
        assert rawg.request_units_per_app == 6
