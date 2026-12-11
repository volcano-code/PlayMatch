"""Synthetic source-observation acceptance; no live provider requests or credentials."""

import asyncio
import copy
import json
import os
import threading
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest
from fastapi.testclient import TestClient
from playmatch import metadata_enrichment, metadata_quality, metadata_worker
from playmatch.config import Settings
from playmatch.database import Database
from playmatch.main import create_app
from playmatch.metadata_enrichment import LEASE_SECONDS, MetadataEnricher
from playmatch.metadata_observation import MetadataObservation
from playmatch.models import (
    CatalogSource,
    EnrichmentJob,
    EnrichmentState,
    GameRecord,
    GameSearchTerm,
    MetadataQualityDaily,
    MetadataQualityReceipt,
    SteamDirectoryApp,
)
from playmatch.providers.metadata_sources import SteamRawgMetadataProvider, SteamStoreClient
from sqlalchemy import delete, event, func, select, update
from sqlalchemy.exc import OperationalError

DAY_SECONDS = 86400
APPID = 900001
PRIVATE_SENTINEL = "synthetic-private-error-sentinel"


@pytest.fixture
def quality_db(tmp_path):
    url = os.getenv("METADATA_QUALITY_TEST_DATABASE_URL")
    if url and os.getenv("PLAYMATCH_ALLOW_DISPOSABLE_DB") != "yes":
        raise RuntimeError("Explicit disposable database permission required")
    database = Database(url or ("sqlite:///" + str(tmp_path / "metadata-quality.db")))
    database.migrate()
    with database.sessions() as session, session.begin():
        for model in (
            MetadataQualityReceipt,
            MetadataQualityDaily,
            EnrichmentJob,
            EnrichmentState,
            CatalogSource,
            GameSearchTerm,
            GameRecord,
            SteamDirectoryApp,
        ):
            session.execute(delete(model))
        session.add(EnrichmentState(id=1))
    try:
        yield database
    finally:
        database.close()


@pytest.fixture
def quality_clock(monkeypatch):
    # Fixed synthetic dates make UTC rollover/retention independent of wall time.
    clock = {"now": 20_000 * DAY_SECONDS + 43_200.0}
    monkeypatch.setattr(metadata_quality, "database_now", lambda _session: clock["now"])
    return clock


def snapshot(database):
    with database.sessions() as session:
        return metadata_quality.quality_status(session)


def provider_row(report, provider="steam_store"):
    return next(row for row in report["providers"] if row["provider"] == provider)


def observation(provider="steam_store", *, duration=8.0):
    sample = MetadataObservation()
    sample.request(provider, outcome="ok", duration_ms=duration)
    sample.record(provider, outcome="accepted", fields={"description"})
    return sample


def cfg(database, **extra):
    return Settings(
        _env_file=None,
        database_url=database.engine.url.render_as_string(hide_password=False),
        run_execution_mode="external",
        metadata_enrichment_enabled=True,
        llm_model="",
        llm_api_key="",
        **extra,
    )


def discover(database):
    with database.sessions() as session, session.begin():
        session.add(
            SteamDirectoryApp(
                appid=APPID,
                name="Synthetic Quality Fixture",
                name_normalized="synthetic quality fixture",
                source_modified=100,
                price_change_number=1,
                first_seen=100,
                last_seen=100,
                full_generation=1,
            )
        )


def steam_response():
    return {
        str(APPID): {
            "success": True,
            "data": {
                "steam_appid": APPID,
                "type": "game",
                "name": "Synthetic Quality Fixture",
                "about_the_game": "Synthetic fixture only: explore a science fiction world.",
                "header_image": f"https://cdn.akamai.steamstatic.com/steam/apps/{APPID}/header.jpg",
                "platforms": {"windows": True},
                "genres": [{"id": "1", "description": "Action"}],
            },
        }
    }


async def tick_with_transport(database, handler):
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as transport:
        provider = SteamRawgMetadataProvider(steam_client=SteamStoreClient(transport))
        return await MetadataEnricher(database, cfg(database), provider).tick()


def deny_network(*_args, **_kwargs):
    raise AssertionError("A read-only quality/health operation attempted outbound HTTP")


def test_unobserved_and_empty_batches_do_not_invent_available_providers(quality_db, quality_clock):
    initial = snapshot(quality_db)
    assert initial["status"] == "not_observed"
    assert initial["observed_batches"] == 0
    assert initial["last_observed_at"] is None
    assert initial["providers"] == []

    metadata_quality.record_quality(quality_db, "empty-batch", MetadataObservation())
    assert snapshot(quality_db) == initial
    with quality_db.sessions() as session:
        assert session.scalar(select(func.count()).select_from(MetadataQualityReceipt)) == 0


def test_migration_and_restart_preserve_real_attempt_counters(quality_db, quality_clock):
    sample = observation(duration=10.0)
    sample.request("steam_store", outcome="rate_limited", duration_ms=30.0)
    sample.record("steam_store", outcome="rejected", reason="unmatched")
    sample.request("igdb", outcome="ok", duration_ms=4.0, authentication=True)
    sample.request("igdb", outcome="ok", duration_ms=16.0)
    sample.record("igdb", outcome="accepted", fields={"description", "chinese_support"})
    metadata_quality.record_quality(quality_db, "multi-source-batch", sample)

    expected = snapshot(quality_db)
    assert expected["status"] == "observed"
    assert expected["observed_batches"] == 1  # One batch, not one receipt per provider.
    assert expected["last_observed_at"] == quality_clock["now"]
    assert {row["provider"] for row in expected["providers"]} == {"steam_store", "igdb"}
    steam = provider_row(expected)
    assert (steam["requests"], steam["succeeded"], steam["failed"]) == (2, 1, 1)
    assert (steam["accepted"], steam["rejected"], steam["skipped"]) == (1, 1, 0)
    assert steam["duration_ms_total"] == pytest.approx(40.0)
    assert steam["duration_ms_max"] == pytest.approx(30.0)
    assert steam["mean_duration_ms"] == pytest.approx(20.0)
    assert steam["reasons"] == {"request:rate_limited": 1, "record:unmatched": 1}
    assert steam["fields"] == {"description": 1}
    igdb = provider_row(expected, "igdb")
    assert igdb["requests"] == 2 and igdb["auth_requests"] == 1
    assert igdb["fields"] == {"description": 1, "chinese_support": 1}

    url = quality_db.engine.url
    quality_db.close()
    reopened = Database(url)
    try:
        reopened.migrate()  # An already-migrated database must remain readable and unchanged.
        assert snapshot(reopened) == expected
    finally:
        reopened.close()


@pytest.mark.parametrize("same_token", [True, False], ids=["same-receipt", "distinct-receipts"])
def test_concurrent_batch_receipts_never_double_count_or_lose_updates(
    quality_db, quality_clock, same_token
):
    barrier = threading.Barrier(2)

    def write(index):
        barrier.wait(timeout=5)
        token = "shared-batch" if same_token else f"separate-batch-{index}"
        metadata_quality.record_quality(quality_db, token, observation())

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(write, index) for index in range(2)]
        for future in futures:
            future.result(timeout=15)
    expected = 1 if same_token else 2
    report = snapshot(quality_db)
    assert report["observed_batches"] == expected
    assert provider_row(report)["requests"] == expected
    assert provider_row(report)["accepted"] == expected
    assert provider_row(report)["fields"] == {"description": expected}


def test_quality_report_uses_one_database_snapshot_during_a_concurrent_commit(
    quality_db, quality_clock
):
    metadata_quality.record_quality(quality_db, "before-read", observation())
    waiting_for_read = True

    def commit_after_read_starts(_conn, _cursor, statement, _parameters, _context, _executemany):
        nonlocal waiting_for_read
        if (
            waiting_for_read
            and statement.lstrip().upper().startswith("SELECT")
            and MetadataQualityDaily.__tablename__ in statement
        ):
            # Another connection commits while the original read's cursor is open.
            # Turn the hook off first because the writer also reads a daily row.
            waiting_for_read = False
            metadata_quality.record_quality(quality_db, "during-read", observation())

    event.listen(quality_db.engine, "after_cursor_execute", commit_after_read_starts)
    try:
        report = snapshot(quality_db)
    finally:
        event.remove(quality_db.engine, "after_cursor_execute", commit_after_read_starts)
    assert not waiting_for_read, "The concurrent commit must overlap the quality read"
    assert (report["observed_batches"], provider_row(report)["requests"]) == (1, 1)
    next_report = snapshot(quality_db)
    assert (next_report["observed_batches"], provider_row(next_report)["requests"]) == (2, 2)


def test_replayed_receipt_cannot_change_counts_or_move_to_a_new_utc_day(quality_db, quality_clock):
    metadata_quality.record_quality(quality_db, "replayed-batch", observation())
    original = snapshot(quality_db)
    quality_clock["now"] += DAY_SECONDS
    replacement = observation("rawg", duration=900.0)
    metadata_quality.record_quality(quality_db, "replayed-batch", replacement)
    report = snapshot(quality_db)
    assert report["observed_batches"] == 1
    assert report["last_observed_at"] == original["last_observed_at"]
    assert report["providers"] == original["providers"]


def test_quality_transaction_rolls_back_receipt_with_counters_and_can_retry(
    quality_db, quality_clock
):
    def fail_daily_write(_conn, _cursor, statement, _parameters, _context, _executemany):
        if statement.lstrip().upper().startswith(("INSERT", "UPDATE")) and (
            MetadataQualityDaily.__tablename__ in statement
        ):
            raise OperationalError("synthetic daily write failure", None, RuntimeError("fixture"))

    event.listen(quality_db.engine, "before_cursor_execute", fail_daily_write)
    try:
        with pytest.raises(OperationalError):
            metadata_quality.record_quality(quality_db, "retry-after-rollback", observation())
    finally:
        event.remove(quality_db.engine, "before_cursor_execute", fail_daily_write)
    assert snapshot(quality_db)["status"] == "not_observed"
    with quality_db.sessions() as session:
        assert session.get(MetadataQualityReceipt, "retry-after-rollback") is None
    metadata_quality.record_quality(quality_db, "retry-after-rollback", observation())
    assert snapshot(quality_db)["observed_batches"] == 1
    assert provider_row(snapshot(quality_db))["requests"] == 1


def test_utc_window_rollover_is_read_only_and_new_writes_prune_expired_days(
    quality_db, quality_clock
):
    today = int(quality_clock["now"] // DAY_SECONDS)
    for age in (30, 29, 0):
        quality_clock["now"] = (today - age) * DAY_SECONDS + 1
        metadata_quality.record_quality(quality_db, f"age-{age}", observation())
    quality_clock["now"] = (today + 1) * DAY_SECONDS - 0.001
    before_midnight = snapshot(quality_db)
    assert before_midnight["window_days"] == 30
    assert before_midnight["window_start_at"] == (today - 29) * DAY_SECONDS
    assert before_midnight["observed_batches"] == 2
    assert provider_row(before_midnight)["requests"] == 2
    with quality_db.sessions() as session:
        assert session.scalar(select(func.count()).select_from(MetadataQualityDaily)) == 2

    statements = []

    def trace_sql(_conn, _cursor, statement, _parameters, _context, _executemany):
        statements.append(statement.lstrip().split()[0].upper())

    quality_clock["now"] = (today + 1) * DAY_SECONDS
    event.listen(quality_db.engine, "before_cursor_execute", trace_sql)
    try:
        after_midnight = snapshot(quality_db)
    finally:
        event.remove(quality_db.engine, "before_cursor_execute", trace_sql)
    assert after_midnight["window_start_at"] == (today - 28) * DAY_SECONDS
    assert after_midnight["observed_batches"] == 1
    assert provider_row(after_midnight)["requests"] == 1
    assert statements and set(statements) <= {"SELECT"}
    with quality_db.sessions() as session:
        # Status excludes the now-expired date without mutating retention state.
        assert session.scalar(select(func.count()).select_from(MetadataQualityDaily)) == 2
        assert session.scalar(select(func.count()).select_from(MetadataQualityReceipt)) == 2

    metadata_quality.record_quality(quality_db, "new-utc-day", observation())
    assert snapshot(quality_db)["observed_batches"] == 2
    with quality_db.sessions() as session:
        assert set(session.scalars(select(MetadataQualityDaily.day))) == {today, today + 1}
        assert session.get(MetadataQualityReceipt, "age-29") is None


def test_future_dated_observations_are_not_published_after_clock_moves_back(
    quality_db, quality_clock
):
    original_time = quality_clock["now"]
    metadata_quality.record_quality(quality_db, "today", observation())
    quality_clock["now"] += DAY_SECONDS
    metadata_quality.record_quality(quality_db, "tomorrow", observation("rawg"))
    quality_clock["now"] = original_time
    report = snapshot(quality_db)
    assert report["observed_batches"] == 1
    assert [row["provider"] for row in report["providers"]] == ["steam_store"]


def test_only_fixed_error_and_field_names_survive_persistence_and_public_reads(
    quality_db, quality_clock, monkeypatch
):
    sample = observation()
    sample.request("steam_store", outcome=PRIVATE_SENTINEL, duration_ms=3)
    sample.record("steam_store", outcome="rejected", reason=PRIVATE_SENTINEL)
    untrusted = sample.snapshot()
    untrusted["steam_store"]["request_url"] = "https://example.invalid/" + PRIVATE_SENTINEL
    untrusted["steam_store"]["reasons"]["request:" + PRIVATE_SENTINEL] = 9
    untrusted["steam_store"]["fields"][PRIVATE_SENTINEL] = 9
    untrusted[PRIVATE_SENTINEL] = copy.deepcopy(untrusted["steam_store"])
    monkeypatch.setattr(sample, "snapshot", lambda: untrusted)
    metadata_quality.record_quality(quality_db, "redacted-batch", sample)

    with quality_db.sessions() as session:
        rows = list(session.scalars(select(MetadataQualityDaily)))
        assert len(rows) == 1
        assert PRIVATE_SENTINEL not in json.dumps(rows[0].counts)
    public = snapshot(quality_db)
    assert PRIVATE_SENTINEL not in json.dumps(public)
    assert provider_row(public)["reasons"] == {
        "request:unknown_error": 1,
        "record:unknown_error": 1,
    }
    assert provider_row(public)["fields"] == {"description": 1}

    with quality_db.sessions() as session, session.begin():
        row = session.scalar(select(MetadataQualityDaily))
        row.counts = untrusted["steam_store"]
    assert PRIVATE_SENTINEL not in json.dumps(snapshot(quality_db))


def test_status_http_is_read_only_offline_and_does_not_fabricate_configured_sources(
    quality_db, quality_clock, monkeypatch
):
    metadata_quality.record_quality(quality_db, "status-sample", observation())
    settings = cfg(
        quality_db,
        rawg_api_key="synthetic-rawg-secret",
        igdb_client_id="synthetic-client",
        igdb_client_secret="synthetic-igdb-secret",
    )
    monkeypatch.setattr(httpx.AsyncClient, "send", deny_network)
    app = create_app(settings, catalog=[])
    statements = []

    def trace_sql(_conn, _cursor, statement, _parameters, _context, _executemany):
        statements.append(statement.lstrip().split()[0].upper())

    with TestClient(app) as client:
        event.listen(app.state.database.engine, "before_cursor_execute", trace_sql)
        try:
            response = client.get("/api/v1/catalog/enrichment/status")
        finally:
            event.remove(app.state.database.engine, "before_cursor_execute", trace_sql)
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    quality = response.json()["quality"]
    assert quality["status"] == "observed"
    assert quality["observed_batches"] == 1
    assert [row["provider"] for row in quality["providers"]] == ["steam_store"]
    assert statements and set(statements) <= {"SELECT"}
    assert "synthetic-rawg-secret" not in response.text
    assert "synthetic-igdb-secret" not in response.text


def test_worker_with_nothing_due_never_records_reserved_or_invented_requests(quality_db):
    assert not asyncio.run(tick_with_transport(quality_db, deny_network))
    assert snapshot(quality_db)["status"] == "not_observed"


def test_rate_limited_actual_http_is_recorded_when_the_batch_enters_backoff(quality_db):
    discover(quality_db)
    attempts = []

    def handler(request):
        attempts.append(request)
        return httpx.Response(429, text=PRIVATE_SENTINEL)

    assert asyncio.run(tick_with_transport(quality_db, handler))
    assert len(attempts) == 1
    report = snapshot(quality_db)
    steam = provider_row(report)
    assert (steam["requests"], steam["succeeded"], steam["failed"]) == (1, 0, 1)
    assert steam["reasons"]["request:rate_limited"] == 1
    assert steam["accepted"] == 0
    assert steam["fields"] == {}
    assert PRIVATE_SENTINEL not in json.dumps(report)
    with quality_db.sessions() as session:
        assert session.get(EnrichmentJob, APPID).status == "backoff"
        assert session.get(GameRecord, f"steam-{APPID}") is None


def test_lost_lease_retains_attempts_but_cannot_publish_metadata_or_take_ownership(quality_db):
    discover(quality_db)

    def handler(_request):
        with quality_db.sessions() as session, session.begin():
            session.execute(update(EnrichmentState).values(lease_token="replacement-owner"))
            session.execute(update(EnrichmentJob).values(lease_token="replacement-owner"))
        return httpx.Response(200, json=steam_response())

    assert asyncio.run(tick_with_transport(quality_db, handler))
    steam = provider_row(snapshot(quality_db))
    assert steam["requests"] == steam["succeeded"] == 1
    assert steam["accepted"] == 1  # Normalization succeeded; this is not a committed game count.
    with quality_db.sessions() as session:
        assert session.get(GameRecord, f"steam-{APPID}") is None
        assert session.get(EnrichmentState, 1).lease_token == "replacement-owner"
        assert session.get(EnrichmentJob, APPID).lease_token == "replacement-owner"


def test_real_catalog_sql_failure_still_commits_observed_http_in_separate_transaction(quality_db):
    discover(quality_db)

    def fail_catalog_insert(_conn, _cursor, statement, _parameters, _context, _executemany):
        if statement.lstrip().upper().startswith("INSERT INTO GAMES "):
            raise OperationalError("synthetic catalog write failure", None, RuntimeError("fixture"))

    event.listen(quality_db.engine, "before_cursor_execute", fail_catalog_insert)
    try:
        with pytest.raises(OperationalError, match="synthetic catalog write failure"):
            asyncio.run(
                tick_with_transport(
                    quality_db, lambda _req: httpx.Response(200, json=steam_response())
                )
            )
    finally:
        event.remove(quality_db.engine, "before_cursor_execute", fail_catalog_insert)
    assert provider_row(snapshot(quality_db))["requests"] == 1
    assert provider_row(snapshot(quality_db))["accepted"] == 1
    with quality_db.sessions() as session:
        assert session.get(GameRecord, f"steam-{APPID}") is None
        assert session.get(EnrichmentJob, APPID).status == "processing"


@pytest.mark.parametrize("catalog_fails", [False, True], ids=["catalog-success", "catalog-error"])
def test_quality_storage_failure_neither_reverts_catalog_nor_masks_its_error(
    quality_db, monkeypatch, caplog, catalog_fails
):
    discover(quality_db)

    def metrics_unavailable(*_args, **_kwargs):
        raise OperationalError(PRIVATE_SENTINEL, None, RuntimeError(PRIVATE_SENTINEL))

    def catalog_unavailable(*_args, **_kwargs):
        raise OperationalError("synthetic original catalog failure", None, RuntimeError("fixture"))

    monkeypatch.setattr(metadata_enrichment, "record_quality", metrics_unavailable)
    if catalog_fails:
        monkeypatch.setattr(MetadataEnricher, "apply", catalog_unavailable)
    with caplog.at_level("WARNING"):
        if catalog_fails:
            with pytest.raises(OperationalError, match="synthetic original catalog failure"):
                asyncio.run(
                    tick_with_transport(
                        quality_db, lambda _req: httpx.Response(200, json=steam_response())
                    )
                )
        else:
            assert asyncio.run(
                tick_with_transport(
                    quality_db, lambda _req: httpx.Response(200, json=steam_response())
                )
            )
    assert "metadata_quality_persistence_unavailable" in caplog.text
    assert PRIVATE_SENTINEL not in caplog.text
    assert snapshot(quality_db)["status"] == "not_observed"
    with quality_db.sessions() as session:
        assert (session.get(GameRecord, f"steam-{APPID}") is None) == catalog_fails


@pytest.mark.parametrize(
    "enabled,age,expected",
    [
        (True, 0, True),
        (True, LEASE_SECONDS * 2 - 1, True),
        (True, LEASE_SECONDS * 2, False),
        (True, -1, False),
        (True, None, False),
        (False, 0, False),
    ],
    ids=["fresh", "recent", "expired", "future", "missing", "disabled"],
)
def test_metadata_health_reads_only_heartbeat_not_provider_availability(
    quality_db, quality_clock, monkeypatch, enabled, age, expected
):
    now = quality_clock["now"]
    with quality_db.sessions() as session, session.begin():
        state = session.get(EnrichmentState, 1)
        state.heartbeat_at = None if age is None else now - age
        state.last_error = "provider_unavailable"  # Heartbeat does not attest upstream health.
    settings = cfg(quality_db).model_copy(update={"metadata_enrichment_enabled": enabled})
    monkeypatch.setattr(metadata_worker, "database_now", lambda _session: now)
    monkeypatch.setattr(httpx.AsyncClient, "send", deny_network)
    statements = []

    def trace_sql(_conn, _cursor, statement, _parameters, _context, _executemany):
        statements.append(statement.lstrip().split()[0].upper())

    def observed_database(url):
        database = Database(url)
        event.listen(database.engine, "before_cursor_execute", trace_sql)
        return database

    monkeypatch.setattr(metadata_worker, "Database", observed_database)
    assert metadata_worker.check_health(settings) is expected
    assert set(statements) <= {"SELECT"}
    if enabled:
        assert statements
    with quality_db.sessions() as session:
        assert session.get(EnrichmentState, 1).heartbeat_at == (None if age is None else now - age)
    assert snapshot(quality_db)["status"] == "not_observed"
