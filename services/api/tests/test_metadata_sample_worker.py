"""Synthetic HTTP only. Exercise actual lease, budget and observation transactions."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import httpx
import pytest
from playmatch import metadata_enrichment
from playmatch.config import Settings
from playmatch.metadata_enrichment import MetadataEnricher, enrichment_status
from playmatch.models import (
    CatalogSource,
    EnrichmentJob,
    EnrichmentState,
    GameRecord,
    GameSearchTerm,
    SteamDirectoryApp,
)
from playmatch.providers.metadata_sources import (
    RAWGClient,
    SteamRawgMetadataProvider,
    SteamStoreClient,
)
from sqlalchemy import select

DAY = 86400


def discover(review_db, count):
    with review_db.sessions() as session, session.begin():
        for appid in range(1, count + 1):
            session.add(
                SteamDirectoryApp(
                    appid=appid,
                    name=f"Sample {appid}",
                    name_normalized=f"sample {appid}",
                    first_seen=1,
                    last_seen=1,
                )
            )


def settings(budget, batch_size=10):
    return Settings(
        _env_file=None,
        metadata_enrichment_enabled=True,
        metadata_provider="steam_store",
        metadata_daily_requests=budget,
        metadata_batch_size=batch_size,
    )


@pytest.mark.parametrize(
    "units,budget,batch_size,due,selected",
    [
        (1, 6, 10, 10, 6),
        (1, 100, 4, 8, 4),
        (1, 100, 10, 2, 2),
        (6, 13, 10, 8, 2),
        (6, 100, 10, 3, 3),
        (6, 100, 10, 0, 0),
    ],
)
def test_claim_reserves_only_selected_due_apps(review_db, units, budget, batch_size, due, selected):
    discover(review_db, due)
    client = SimpleNamespace(request_units_per_app=units, request_reservation=100)
    worker = MetadataEnricher(review_db, settings(budget, batch_size), client)
    batch = worker.claim()
    assert ([i for i, _ in batch.identities] if batch else []) == list(range(1, selected + 1))
    with review_db.sessions() as session:
        state = session.get(EnrichmentState, 1)
        assert state.reserved_requests == selected * units <= budget
        assert state.lease_token == (batch.token if batch else None)
        for job in session.scalars(select(EnrichmentJob)):
            selected_job = job.appid <= selected
            assert job.status == ("processing" if selected_job else "pending")
            assert job.attempts == int(selected_job)
            assert job.lease_token == (batch.token if selected_job else None)


def test_competing_claims_obey_remainder_and_resume_at_utc_midnight(review_db, monkeypatch):
    now = 20_000 * DAY + 60
    monkeypatch.setattr(metadata_enrichment, "database_now", lambda _session: now)
    discover(review_db, 4)
    worker = MetadataEnricher(review_db, settings(13), SimpleNamespace(request_units_per_app=6))
    with ThreadPoolExecutor(max_workers=2) as pool:
        attempts = list(pool.map(lambda _: worker.claim(), range(2)))
    (claim,) = [result for result in attempts if result]
    assert [i for i, _ in claim.identities] == [1, 2]
    worker.apply(claim, {1: {"error": "unmatched"}, 2: {"error": "unmatched"}})
    now += 3  # Existing two-second scheduler throttle has elapsed.
    assert worker.claim() is None
    with review_db.sessions() as session:
        state = session.get(EnrichmentState, 1)
        assert state.lease_token is None
        assert state.next_request_at == 20_001 * DAY
        assert state.last_error == "daily_budget_exhausted"
        assert state.reserved_requests == 12
        assert session.get(EnrichmentJob, 3).attempts == 0
    now = 20_001 * DAY
    next_claim = worker.claim()
    assert [i for i, _ in next_claim.identities] == [3, 4]
    with review_db.sessions() as session:
        state = session.get(EnrichmentState, 1)
        assert state.request_day == 20_001 and state.reserved_requests == 12
        assert state.last_error is None


@pytest.mark.parametrize(
    "client,cost", [(object(), 6), (SimpleNamespace(request_reservation=9), 9)]
)
def test_legacy_fixed_batch_reservations_are_not_multiplied(review_db, client, cost):
    discover(review_db, 5)
    worker = MetadataEnricher(review_db, settings(cost), client)
    assert len(worker.claim().identities) == 5
    with review_db.sessions() as session:
        assert session.get(EnrichmentState, 1).reserved_requests == cost


@pytest.mark.parametrize("invalid", [0, -1, True, 1.5])
def test_malformed_provider_rate_cannot_disable_quota(review_db, invalid):
    with pytest.raises(ValueError):
        MetadataEnricher(review_db, settings(6), SimpleNamespace(request_units_per_app=invalid))


def response(appid):
    return httpx.Response(
        200,
        json={
            str(appid): {
                "success": True,
                "data": {
                    "steam_appid": appid,
                    "name": f"Sample {appid}",
                    "type": "game",
                    "platforms": {"windows": True},
                    "short_description": "Synthetic test record",
                },
            }
        },
    )


@pytest.mark.parametrize("rawg", [True, False])
async def test_provider_requests_and_reserved_upper_bound_remain_distinct(review_db, rawg):
    discover(review_db, 8)
    calls = []

    def handler(request):
        calls.append(request.url.host)
        if request.url.host == "api.rawg.io":
            return httpx.Response(200, json={"results": []})
        return response(int(request.url.params["appids"]))

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = SteamRawgMetadataProvider(
            steam_client=SteamStoreClient(client, spacing_seconds=0),
            rawg_client=RAWGClient("synthetic", client, spacing_seconds=0) if rawg else None,
        )
        config = settings(6)
        if rawg:
            config.metadata_provider = "steam_rawg"
        assert await MetadataEnricher(review_db, config, provider).tick()
    with review_db.sessions() as session:
        status = enrichment_status(session, config)
        assert status["reserved_requests_today"] == 6
        assert status["jobs_by_state"] == (
            {"ready": 1, "pending": 7} if rawg else {"ready": 6, "pending": 2}
        )
        assert sum(p["requests"] for p in status["quality"]["providers"]) == len(calls)
        assert len(calls) == (2 if rawg else 6)


@pytest.mark.parametrize("failure", ["rate_limited", "timeout"])
async def test_late_split_failure_backs_off_batch_without_publishing_prefix(
    review_db, monkeypatch, failure
):
    discover(review_db, 3)
    assert 0 < metadata_enrichment.LOOKUP_TIMEOUT_SECONDS < metadata_enrichment.LEASE_SECONDS
    calls = []
    batch_timeout = None

    def capture_timeout(when):
        nonlocal batch_timeout
        batch_timeout = asyncio.timeout_at(when)
        return batch_timeout

    async def handler(request):
        appid = int(request.url.params["appids"])
        calls.append(appid)
        if appid == 2:
            if failure == "rate_limited":
                return httpx.Response(429)
            # Expire the real worker timeout only after the SQL claim and first
            # HTTP response, independent of database speed or event-loop load.
            assert batch_timeout is not None
            batch_timeout.reschedule(asyncio.get_running_loop().time())
            await asyncio.Event().wait()
        return response(appid)

    if failure == "timeout":
        monkeypatch.setattr(
            metadata_enrichment,
            "asyncio",
            SimpleNamespace(get_running_loop=asyncio.get_running_loop, timeout_at=capture_timeout),
        )
    config = settings(6)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = SteamRawgMetadataProvider(
            steam_client=SteamStoreClient(client, spacing_seconds=0)
        )
        worker = MetadataEnricher(review_db, config, provider)
        assert await asyncio.wait_for(worker.tick(), timeout=10)
    assert calls == [1, 2]
    with review_db.sessions() as session:
        state = session.get(EnrichmentState, 1)
        assert state.lease_token is None and state.last_error == failure
        assert state.next_request_at > state.heartbeat_at and state.last_success is None
        jobs = list(session.scalars(select(EnrichmentJob)))
        assert len(jobs) == 3
        assert all(
            j.status == "backoff" and j.lease_token is None and j.last_error == failure
            for j in jobs
        )
        for model in (GameRecord, CatalogSource, GameSearchTerm):
            assert session.scalar(select(model)) is None
        status = enrichment_status(session, config)
        assert status["reserved_requests_today"] == 3
        steam = status["quality"]["providers"][0]
        assert (steam["requests"], steam["succeeded"], steam["failed"]) == (2, 1, 1)
