"""Real storage, locks and worker with synthetic Steam Store / RAWG HTTP responses."""

import asyncio
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from uuid import uuid4

import httpx
import pytest
from playmatch import metadata_review
from playmatch.config import Settings
from playmatch.database import Database
from playmatch.metadata_enrichment import MetadataEnricher
from playmatch.metadata_review import apply_review, preview
from playmatch.models import (
    CatalogImport,
    CatalogLock,
    CatalogSource,
    EnrichmentJob,
    EnrichmentState,
    GameRecord,
    GameSearchTerm,
    MetadataQualityDaily,
    MetadataQualityReceipt,
    MetadataReviewReceipt,
    MetadataReviewTarget,
    SearchRevision,
    SteamDirectoryApp,
)
from playmatch.providers.metadata_sources import SteamRawgMetadataProvider, SteamStoreClient
from playmatch.review_bundle import ReviewError, make_candidate
from playmatch.review_collection import collect_batch
from playmatch.search_terms import postings
from playmatch.semantic_index import build_index, index_status
from sqlalchemy import event, insert, select, text
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.exc import OperationalError


@pytest.fixture
def db(tmp_path):
    url = os.getenv("METADATA_REVIEW_TEST_DATABASE_URL")
    admin = None
    if url:
        if os.getenv("PLAYMATCH_ALLOW_DISPOSABLE_DB") != "yes":
            raise RuntimeError("Explicit disposable database permission required")
        assert make_url(url).get_backend_name() == "postgresql"
        schema = "pm_review_" + uuid4().hex
        admin = Database(url)
        with admin.engine.begin() as connection:
            connection.execute(text(f'CREATE SCHEMA "{schema}"'))
        url = make_url(url).update_query_dict({"options": "-csearch_path=" + schema})
    db = Database(url or f"sqlite:///{tmp_path / 'review.sqlite'}")
    try:
        db.migrate()
        with db.sessions() as session, session.begin():
            for appid in (101, 102):
                session.add(
                    SteamDirectoryApp(
                        appid=appid,
                        name=f"Fixture {appid}",
                        name_normalized=f"fixture {appid}",
                        source_modified=100,
                        first_seen=100,
                        last_seen=100,
                    )
                )
        yield db
    finally:
        db.close()
        if admin:
            with admin.engine.begin() as connection:
                connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
            admin.close()


@pytest.fixture
def url(db):
    return db.engine.url.render_as_string(hide_password=False)


def steam(appid, description="observatory", kind="game"):
    return {
        "success": True,
        "data": {
            "name": f"Fixture {appid}",
            "type": kind,
            "steam_appid": appid,
            "platforms": {"windows": True},
            "short_description": description,
        },
    }


def batch(*appids, rawg=False, description="observatory", dlc=None):
    fixture = {
        "steam_store": {
            str(i): steam(i, description, "dlc" if i == dlc else "game") for i in appids
        }
    }
    if rawg:
        fixture["rawg"] = {
            "/games": {"results": [{"id": 42}]},
            "/games/42/stores": {"results": [{"url": "https://store.steampowered.com/app/101/"}]},
            "/games/42": {"id": 42, "slug": "fixture", "tags": [{"name": "Horror"}]},
        }
    items, observations = asyncio.run(collect_batch(list(appids), fixture=fixture))
    return make_candidate(
        items, observations, mode="synthetic", provider="steam_rawg" if rawg else "steam_store"
    )


def apply(url, review, key="review-1"):
    return apply_review(url, review, key=key, confirm_sha256=review["sha256"])


def actions(review):
    return {item["appid"]: item["action"] for item in review["plan"]}


def rows(db, *models):
    """Capture detached values, including generated SQL terms and scheduler state."""
    with db.sessions() as session:
        return [
            session.execute(select(table).order_by(*table.primary_key)).all()
            for table in (model.__table__ for model in models)
        ]


def catalog_state(db):
    return rows(
        db,
        GameRecord,
        CatalogSource,
        GameSearchTerm,
        CatalogLock,
        SearchRevision,
        MetadataReviewReceipt,
    )


def assert_indexed(session, record):
    terms = session.execute(
        select(GameSearchTerm.term, GameSearchTerm.weight).where(
            GameSearchTerm.game_id == record.id
        )
    )
    assert dict(terms.all()) == postings(record.payload)


def test_exact_receipt_and_multi_source_data_survive_offline_replay(db, url, monkeypatch):
    candidate = batch(101, rawg=True)

    def deny(*_args, **_kwargs):
        pytest.fail("Preview and apply must never refresh a provider")

    monkeypatch.setattr(httpx.AsyncClient, "send", deny)
    monkeypatch.setattr(httpx.Client, "send", deny)
    untouched = (EnrichmentState, EnrichmentJob, MetadataQualityDaily, MetadataQualityReceipt)
    before = rows(db, *untouched)
    review = preview(url, candidate, key="review-1")
    assert actions(review) == {101: "inserted"}
    receipt = apply(url, review)
    assert receipt["key"] == "review-1" and receipt["sha256"] == review["sha256"]
    assert receipt["inserted"] == 1 and receipt["updated"] == 0
    after = catalog_state(db)
    assert apply(url, review) == receipt
    assert catalog_state(db) == after
    assert rows(db, *untouched) == before
    with db.sessions() as session:
        row = session.get(GameRecord, "steam-101")
        assert row.metadata_origin == "provider_auto" and not row.recommendation_blocked
        payload = row.payload
        assert payload == candidate["items"][0]["payload"]
        assert payload["metadata_status"] == "provider"
        assert payload["coop"] == payload["chinese_support"] == "unknown"
        assert payload["horror"] == "yes" and "Horror" in payload["themes"]
        assert any(
            item["field"] == "horror" and item["url"] == "https://rawg.io/games/fixture"
            for item in payload["evidence"]
        )
        sources = {s.provider_id: s for s in session.scalars(select(CatalogSource))}
        assert set(sources) == {"steam-store:101", "rawg:42"}
        for expected in candidate["items"][0]["sources"]:
            source = sources[expected["provider_id"]]
            assert source.content_hash == expected["content_hash"]
            assert source.observed_at == expected["observed_at"]
        observed = datetime.fromisoformat(sources["steam-store:101"].observed_at)
        assert row.metadata_valid_until == (observed + timedelta(days=7)).timestamp()
        assert_indexed(session, row)
        assert session.get(CatalogLock, 1).revision == 1
        assert session.get(SearchRevision, 1).revision == 1
        assert session.get(MetadataReviewReceipt, "review-1").report == receipt
    unchanged = preview(url, candidate, key="review-2")
    assert actions(unchanged) == {101: "unchanged"}
    assert apply(url, unchanged, "review-2")["unchanged"] == 1
    assert catalog_state(db)[:-1] == after[:-1]


def test_update_replaces_provenance_and_terms_and_invalidates_vector_snapshot(db, url):
    class SyntheticEncoder:
        def encode_documents(self, texts, timeout):
            return [[1, 2, 3] for _ in texts]

    apply(url, preview(url, batch(101, rawg=True), key="review-1"))
    settings = Settings(
        _env_file=None,
        embedding_base_url="http://localhost:9090/v1",
        embedding_revision="fixture",
        embedding_model="fixture",
    )
    build_index(db, settings, activate=True, client=SyntheticEncoder())
    assert index_status(db, settings)["status"] == "ready"
    updated = preview(url, batch(101, description="archipelago"), key="review-2")
    assert actions(updated) == {101: "updated"}
    assert apply(url, updated, "review-2")["updated"] == 1
    assert index_status(db, settings)["status"] == "stale"
    with db.sessions() as session:
        row = session.get(GameRecord, "steam-101")
        assert row.payload["description"] == "archipelago"
        assert row.payload["horror"] == "unknown"
        assert session.get(CatalogSource, "rawg:42") is None
        assert session.get(CatalogSource, "steam-store:101") is not None
        assert_indexed(session, row)
        assert session.get(CatalogLock, 1).revision == 2
        assert session.get(SearchRevision, 1).revision == 2


def test_only_eligible_discovered_games_are_written(db, url):
    review = preview(url, batch(101, 102, 103, dlc=102), key="review-1")
    assert actions(review) == {101: "inserted", 102: "rejected", 103: "rejected"}
    reasons = {entry["appid"]: entry["reason"] for entry in review["plan"]}
    assert reasons[102] == "not_verified_base_game" and reasons[103] == "missing_discovery"
    report = apply(url, review)
    assert report["inserted"] == 1 and report["rejected"] == 2
    with db.sessions() as session:
        assert list(session.scalars(select(GameRecord.id))) == ["steam-101"]
        assert session.get(SteamDirectoryApp, 103) is None


def test_all_rejected_batch_is_not_receipted(db, url):
    review = preview(url, batch(103), key="review-1")
    assert actions(review) == {103: "rejected"}
    before = catalog_state(db)
    with pytest.raises(ReviewError, match="all_rejected"):
        apply(url, review)
    assert catalog_state(db) == before


def manual(catalog, appid=101):
    payload = {**catalog[0], "id": f"steam-{appid}", "steam_app_id": appid}
    return GameRecord(id=payload["id"], title=payload["title"], payload=payload)


@pytest.mark.parametrize(
    ("origin", "status"), [("provider_auto", "curated"), ("manual", "provider")]
)
def test_preserved_ownership_does_not_touch_payload_terms_or_sources(
    db, url, catalog, origin, status
):
    with db.sessions() as session, session.begin():
        row = manual(catalog)
        row.metadata_origin = origin
        row.payload["metadata_status"] = status
        session.add(row)
    before = catalog_state(db)
    review = preview(url, batch(101), key="review-1")
    assert actions(review) == {101: "preserved"}
    report = apply(url, review)
    assert report["preserved"] == 1 and report["updated"] == 0
    assert catalog_state(db)[:-1] == before[:-1]


@pytest.mark.parametrize(
    "change", ["payload", "origin", "blocked", "expiry", "source", "discovery"]
)
def test_target_state_changes_invalidate_whole_review_even_without_catalog_revision(
    db, url, change
):
    apply(url, preview(url, batch(101), key="review-1"))
    review = preview(url, batch(101, 102, description="replacement"), key="review-2")
    assert actions(review) == {101: "updated", 102: "inserted"}
    with db.sessions() as session, session.begin():
        row = session.get(GameRecord, "steam-101")
        if change == "payload":
            row.payload = {**row.payload, "description": "edited"}
        elif change == "origin":
            row.metadata_origin = "manual"
        elif change == "blocked":
            row.recommendation_blocked = True
        elif change == "expiry":
            row.metadata_valid_until -= 60
        elif change == "source":
            session.get(CatalogSource, "steam-store:101").content_hash = "f" * 64
        else:
            session.get(SteamDirectoryApp, 101).source_modified += 1
    before = catalog_state(db)
    with pytest.raises(ReviewError, match="target_changed"):
        apply(url, review, "review-2")
    assert catalog_state(db) == before


def test_absent_at_preview_cannot_switch_to_preserved_or_updated(db, url, catalog):
    review = preview(url, batch(101, 102), key="review-1")
    with db.sessions() as session, session.begin():
        session.add(manual(catalog))
    before = catalog_state(db)
    with pytest.raises(ReviewError, match="target_changed"):
        apply(url, review)
    assert catalog_state(db) == before


@pytest.mark.parametrize("conflict", ["older", "same-time-hash", "same-time-payload", "remap"])
def test_stale_observations_and_identity_conflicts_block_other_valid_writes(
    db, url, catalog, conflict
):
    candidate = batch(101, 102)
    if conflict == "remap":
        with db.sessions() as session, session.begin():
            session.add(manual(catalog, 999))
            session.flush()
            session.add(
                CatalogSource(
                    provider_id="steam-store:101",
                    game_id="steam-999",
                    observed_at="2020-01-01T00:00:00+00:00",
                    content_hash="e" * 64,
                )
            )
    elif conflict == "older":
        apply(url, preview(url, batch(101, description="more recent"), key="review-1"))
    else:
        apply(url, preview(url, candidate, key="review-1"))
        with db.sessions() as session, session.begin():
            source = session.get(CatalogSource, "steam-store:101")
            if conflict == "same-time-hash":
                source.content_hash = "e" * 64
            else:
                row = session.get(GameRecord, "steam-101")
                row.payload = {**row.payload, "description": "other"}
            session.delete(session.get(CatalogSource, "steam-store:102"))
            session.flush()
            session.delete(session.get(GameRecord, "steam-102"))
    review = preview(url, candidate, key="review-2")
    assert actions(review) == {101: "rejected", 102: "inserted"}
    assert review["plan"][0]["blocking"]
    assert (
        review["plan"][0]["reason"]
        == {
            "older": "stale_observation",
            "same-time-hash": "observation_conflict",
            "same-time-payload": "observation_conflict",
            "remap": "source_remap",
        }[conflict]
    )
    before = catalog_state(db)
    with pytest.raises(ReviewError, match="conflicting_records"):
        apply(url, review, "review-2")
    assert catalog_state(db) == before


@pytest.mark.parametrize("identity", ["ambiguous", "slug_collision"])
def test_legacy_slug_ambiguity_cannot_create_or_overwrite_a_game(db, url, catalog, identity):
    with db.sessions() as session, session.begin():
        other = manual(catalog)
        if identity == "ambiguous":
            session.add(manual(catalog))
            other.id = other.payload["id"] = "legacy-slug"
        else:
            other.payload["steam_app_id"] = 999
        session.add(other)
    review = preview(url, batch(101, 102), key="review-1")
    assert actions(review) == {101: "rejected", 102: "inserted"}
    assert review["plan"][0]["blocking"]
    before = catalog_state(db)
    with pytest.raises(ReviewError, match="conflicting_records"):
        apply(url, review)
    assert catalog_state(db) == before


def test_legacy_import_keys_are_separate_and_a_review_key_is_bound_to_one_payload(db, url):
    with db.sessions() as session, session.begin():
        session.add(
            CatalogImport(key="review-1", content_hash="a" * 64, created_at="old", report={})
        )
    review = preview(url, batch(101), key="review-1")
    with pytest.raises(ReviewError, match="approval_mismatch"):
        apply(url, review, "other-key")
    other = preview(url, batch(102), key="review-1")
    assert apply(url, review)["inserted"] == 1
    before = catalog_state(db)
    with pytest.raises(ReviewError, match="key_conflict"):
        apply(url, other)
    assert catalog_state(db) == before
    with db.sessions() as session:
        assert session.get(CatalogImport, "review-1").content_hash == "a" * 64


def test_different_database_even_with_identical_rows_requires_own_preview(db, url):
    review = preview(url, batch(101), key="review-1")
    with db.sessions() as session, session.begin():
        session.get(MetadataReviewTarget, 1).target_id = uuid4().hex
    before = catalog_state(db)
    with pytest.raises(ReviewError, match="wrong_target"):
        apply(url, review)
    assert catalog_state(db) == before


def test_large_catalog_queries_are_targeted_and_unrelated_changes_do_not_block(db, url, catalog):
    with db.engine.begin() as connection:
        connection.execute(
            insert(GameRecord),
            [
                {"id": f"ignored-{i}", "title": "Unrelated", "payload": {"steam_app_id": i}}
                for i in range(10000, 15001)
            ],
        )
    queries = []

    def guard(_conn, _cursor, sql, *_args):
        sql = " ".join(sql.lower().split()) + " "
        if sql.startswith("select") and (" from games " in sql or " from catalog_sources " in sql):
            queries.append(sql)
            assert " where " in sql

    def loaded(record, _context):
        assert not record.id.startswith("ignored-")

    event.listen(Engine, "before_cursor_execute", guard)
    event.listen(GameRecord, "load", loaded)
    try:
        review = preview(url, batch(101), key="review-1")
        with db.sessions() as session, session.begin():
            session.add(manual(catalog, 102))
            session.get(CatalogLock, 1).revision += 1
        assert apply(url, review)["inserted"] == 1
    finally:
        event.remove(GameRecord, "load", loaded)
        event.remove(Engine, "before_cursor_execute", guard)
    assert any(" from games " in q for q in queries)
    assert any(" from catalog_sources " in q for q in queries)


def test_preview_snapshot_is_consistent_during_concurrent_commit(db, url, catalog):
    candidate = batch(101)
    before = preview(url, candidate, key="review-1")
    changed = False

    def edit_after_first_read(_conn, _cursor, sql, *_args):
        nonlocal changed
        normalized = " ".join(sql.lower().split())
        if not changed and normalized.startswith("select") and " from " in normalized:
            changed = True
            with db.sessions() as session, session.begin():
                session.get(SteamDirectoryApp, 101).source_modified += 1
                session.add(manual(catalog))

    event.listen(Engine, "after_cursor_execute", edit_after_first_read)
    try:
        during = preview(url, candidate, key="review-1")
    finally:
        event.remove(Engine, "after_cursor_execute", edit_after_first_read)
    assert changed and during["plan"] == before["plan"]
    assert actions(preview(url, candidate, key="review-1")) == {101: "preserved"}
    with pytest.raises(ReviewError, match="target_changed"):
        apply(url, during)


@pytest.mark.parametrize("same_key", [True, False], ids=["same-receipt", "competing-reviews"])
def test_concurrent_apply_only_publishes_one_change(db, url, same_key):
    candidate = batch(101)
    first = preview(url, candidate, key="review-1")
    second = first if same_key else preview(url, candidate, key="review-2")
    start = threading.Barrier(2)

    def submit(review, key):
        start.wait(timeout=5)
        try:
            return apply(url, review, key)
        except ReviewError as error:
            assert str(error) == "target_changed"
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        left = pool.submit(submit, first, "review-1")
        right = pool.submit(submit, second, "review-1" if same_key else "review-2")
        receipts = [left.result(timeout=15), right.result(timeout=15)]
    if same_key:
        assert receipts[0] is not None and receipts[0] == receipts[1]
    else:
        assert receipts.count(None) == 1
    with db.sessions() as session:
        assert list(session.scalars(select(MetadataReviewReceipt.report))) == [
            next(filter(None, receipts))
        ]
        assert session.get(SearchRevision, 1).revision == session.get(CatalogLock, 1).revision == 1
        assert_indexed(session, session.get(GameRecord, "steam-101"))
        assert session.get(CatalogSource, "steam-store:101").game_id == "steam-101"


def test_inflight_worker_keeps_lease_and_old_review_cannot_overwrite_result(db, url):
    review = preview(url, batch(101), key="review-1")
    requested, release = threading.Event(), threading.Event()

    def handler(_request):
        requested.set()
        assert release.wait(timeout=15)
        return httpx.Response(200, json={"101": steam(101, "worker observation")})

    async def worker():
        settings = Settings(
            _env_file=None,
            metadata_enrichment_enabled=True,
            metadata_provider="steam_store",
            metadata_batch_size=1,
        )
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as transport:
            provider = SteamRawgMetadataProvider(steam_client=SteamStoreClient(transport))
            return await MetadataEnricher(db, settings, provider).tick()

    with ThreadPoolExecutor(max_workers=1) as pool:
        job = pool.submit(asyncio.run, worker())
        try:
            assert requested.wait(timeout=5)
            lease = rows(db, EnrichmentState, EnrichmentJob)
            with pytest.raises(ReviewError, match="active_lease"):
                apply(url, review)
            assert rows(db, EnrichmentState, EnrichmentJob) == lease
        finally:
            release.set()
        assert job.result(timeout=15)
    with pytest.raises(ReviewError, match="target_changed"):
        apply(url, review)
    with db.sessions() as session:
        assert session.get(EnrichmentJob, 101).status == "ready"
        assert session.get(EnrichmentState, 1).lease_token is None
        assert session.get(MetadataReviewReceipt, "review-1") is None
        record = session.get(GameRecord, "steam-101")
        assert record.payload["description"] == "worker observation"
        assert_indexed(session, record)


def test_late_sql_failure_rolls_back_all_records_terms_sources_and_receipt(db, url):
    review = preview(url, batch(101, 102), key="review-1")
    before = catalog_state(db)
    inserted = []

    def fail_receipt(_conn, _cursor, sql, *_args):
        if sql.lower().startswith("insert into "):
            table = sql.split()[2]
            inserted.append(table)
            if table == MetadataReviewReceipt.__tablename__:
                raise OperationalError("simulated receipt failure", None, RuntimeError())

    event.listen(Engine, "before_cursor_execute", fail_receipt)
    try:
        with pytest.raises(ReviewError, match="database_unavailable"):
            apply(url, review)
    finally:
        event.remove(Engine, "before_cursor_execute", fail_receipt)
    assert inserted.count("games") == 2
    assert {"catalog_sources", "game_search_terms", "metadata_review_receipts"} <= set(inserted)
    assert catalog_state(db) == before
    assert apply(url, review)["inserted"] == 2


def test_unrelated_worker_claim_is_never_acquired_or_released_by_operator(db, url):
    review = preview(url, batch(102), key="review-1")
    settings = Settings(
        _env_file=None,
        metadata_provider="steam_store",
        metadata_enrichment_enabled=True,
        metadata_batch_size=1,
    )
    owner = MetadataEnricher(db, settings, object()).claim()
    assert [appid for appid, _source_hash in owner.identities] == [101]
    lease = rows(db, EnrichmentState, EnrichmentJob)
    assert apply(url, review)["inserted"] == 1
    assert rows(db, EnrichmentState, EnrichmentJob) == lease


def test_after_expiry_only_exact_receipt_replay_is_allowed(db, url, monkeypatch):
    candidate = batch(101)
    first = preview(url, candidate, key="review-1")
    outstanding = preview(url, candidate, key="review-2")
    receipt = apply(url, first)
    before = catalog_state(db)
    expiry = datetime.fromisoformat(candidate["expires_at"]).timestamp()
    monkeypatch.setattr(metadata_review, "database_now", lambda _session: expiry)
    assert apply(url, first) == receipt
    with pytest.raises(ReviewError, match="expired_candidate"):
        apply(url, outstanding, "review-2")
    with pytest.raises(ReviewError, match="expired_candidate"):
        preview(url, candidate, key="review-3")
    assert catalog_state(db) == before


def test_expiry_after_plan_recheck_still_rolls_back(db, url, monkeypatch):
    candidate = batch(101)
    review = preview(url, candidate, key="review-1")
    before = catalog_state(db)
    expiry = datetime.fromisoformat(candidate["expires_at"]).timestamp()
    clock = iter([expiry - 1, expiry])
    monkeypatch.setattr(metadata_review, "database_now", lambda _session: next(clock))
    with pytest.raises(ReviewError, match="expired_candidate"):
        apply(url, review)
    assert catalog_state(db) == before
