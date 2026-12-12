"""P1.4 migration and shared writer regressions using synthetic source records."""

from pathlib import Path
from uuid import UUID

import pytest
from alembic import command
from alembic.config import Config
from playmatch import metadata_enrichment
from playmatch.config import Settings
from playmatch.database import Database
from playmatch.metadata_enrichment import (
    EnrichmentLeaseLost,
    MetadataEnricher,
    game_appid_text,
    protected_record,
    write_provider_record,
)
from playmatch.models import (
    CatalogImport,
    CatalogSource,
    EnrichmentJob,
    EnrichmentState,
    GameRecord,
    GameSearchTerm,
    MetadataReviewReceipt,
    MetadataReviewTarget,
    SearchRevision,
    SteamDirectoryApp,
)
from playmatch.providers.metadata_sources import normalize_steam_app
from sqlalchemy import inspect, select

APPID = 4294967295
SLUG = f"steam-{APPID}"
AT = "2026-11-18T00:00:00+00:00"


def sample(*, rawg=True, appid=APPID, at=AT):
    result, error = normalize_steam_app(
        {
            "steam_appid": appid,
            "name": "Synthetic",
            "type": "game",
            "short_description": "Synthetic test record",
            "platforms": {"windows": True},
        },
        appid,
        at,
        rawg={
            "id": 65,
            "_playmatch_verified_steam_appid": appid,
            "slug": "synthetic",
            "tags": [{"name": "lunarfixture"}],
        }
        if rawg
        else None,
    )
    assert error is None
    return result


@pytest.fixture
def db(tmp_path):
    database = Database(f"sqlite:///{tmp_path / 'storage.db'}")
    try:
        database.migrate()
        yield database
    finally:
        database.close()


def test_upgrade_keeps_ambiguous_legacy_rows_indexed_and_receipts_separate(db):
    config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    with db.engine.begin() as connection:
        config.attributes["connection"] = connection
        command.downgrade(config, "0009")
        assert not inspect(connection).has_table("metadata_review_receipts")
    with db.sessions() as session, session.begin():
        for slug in ("legacy", SLUG):
            payload = {**sample()["payload"], "id": slug}
            session.add(GameRecord(id=slug, title="Synthetic", payload=payload))
        session.add(CatalogImport(key="a", content_hash="a" * 64, created_at=AT, report={}))
    db.migrate()
    with db.sessions() as session, session.begin():
        target = session.get(MetadataReviewTarget, 1).target_id
        assert UUID(hex=target).version == 4
        lookup = select(GameRecord.id).where(game_appid_text(session).in_([str(APPID)]))
        assert set(session.scalars(lookup)) == {"legacy", SLUG}
        sql = lookup.compile(db.engine, compile_kwargs={"literal_binds": True})
        plan = session.connection().exec_driver_sql(f"EXPLAIN QUERY PLAN {sql}").all()
        assert "ix_games_steam_app_id" in str(plan)
        assert "ix_catalog_sources_game_id" in {
            index["name"] for index in inspect(db.engine).get_indexes("catalog_sources")
        }
        session.add(MetadataReviewReceipt(key="a", content_hash="b" * 64, created_at=AT, report={}))
    db.migrate()
    with db.sessions() as session:
        assert session.get(MetadataReviewTarget, 1).target_id == target
        assert session.get(CatalogImport, "a").content_hash == "a" * 64
        assert session.get(MetadataReviewReceipt, "a").content_hash == "b" * 64


def write(session, data, appid=APPID):
    write_provider_record(
        session,
        appid,
        session.get(GameRecord, f"steam-{appid}"),
        data["payload"],
        data["sources"],
        valid_until=2_000_000_000,
    )


def test_shared_writer_replaces_snapshot_sources_and_terms_without_creating_jobs(db):
    term = select(GameSearchTerm).where(GameSearchTerm.term == "lunarfixture")
    with db.sessions() as session, session.begin():
        assert not protected_record(None)
        write(session, sample())
    with db.sessions() as session, session.begin():
        assert session.scalar(term)
        assert session.get(CatalogSource, "rawg:65")
        revision = session.get(SearchRevision, 1).revision
        write(session, sample(rawg=False, at="2026-11-19T00:00:00+00:00"))
    with db.sessions() as session:
        game = session.get(GameRecord, SLUG)
        assert game.metadata_origin == "provider_auto"
        assert game.metadata_valid_until == 2_000_000_000
        assert session.scalar(term) is None
        assert session.get(SearchRevision, 1).revision > revision
        assert session.get(CatalogSource, "rawg:65") is None
        assert session.get(CatalogSource, f"steam-store:{APPID}").game_id == SLUG
        assert session.get(EnrichmentJob, APPID) is None


@pytest.mark.parametrize("bad", ["appid", "slug", "curated", "duplicate", "mapping", "hash"])
def test_invalid_identity_or_provenance_never_writes(db, bad):
    data = sample()
    if bad == "appid":
        data["payload"]["steam_app_id"] = str(APPID)
    elif bad == "slug":
        data["payload"]["id"] = "steam-1"
    elif bad == "curated":
        data["payload"]["metadata_status"] = "curated"
    elif bad == "duplicate":
        data["sources"].append(data["sources"][0])
    elif bad == "mapping":
        data["sources"][0]["provider_id"] = "steam-store:1"
    else:
        data["sources"][0]["content_hash"] = "z" * 64
    with db.sessions() as session, session.begin():
        with pytest.raises(ValueError):
            write(session, data)
        assert session.get(GameRecord, SLUG) is None
        assert session.scalar(select(CatalogSource)) is None


def test_remapped_source_and_newly_protected_row_rejected_before_mutation(db):
    with db.sessions() as session, session.begin():
        write(session, sample())
    with db.sessions() as session, session.begin():
        with pytest.raises(ValueError):
            write(session, sample(appid=42), 42)
        assert session.get(GameRecord, "steam-42") is None
        assert session.get(CatalogSource, "rawg:65").game_id == SLUG
        row = session.get(GameRecord, SLUG)
        row.metadata_origin = "manual"
        assert protected_record(row)
        with pytest.raises(ValueError):
            write(session, sample(rawg=False))
        assert row.metadata_origin == "manual"


def claim(db):
    with db.sessions() as session, session.begin():
        session.add(
            SteamDirectoryApp(
                appid=APPID,
                name="Synthetic",
                name_normalized="synthetic",
                first_seen=1,
                last_seen=1,
            )
        )
    worker = MetadataEnricher(
        db,
        Settings(_env_file=None, metadata_enrichment_enabled=True, metadata_provider="steam_store"),
        None,
    )
    return worker, worker.claim()


@pytest.mark.parametrize("ambiguous", [False, True])
def test_worker_never_duplicates_noncanonical_operator_records(db, ambiguous):
    worker, batch = claim(db)
    with db.sessions() as session, session.begin():
        for slug in ["old", "older"] if ambiguous else ["old"]:
            payload = {**sample()["payload"], "id": slug}
            session.add(GameRecord(id=slug, title="Synthetic", payload=payload))
    worker.apply(batch, {APPID: sample()})
    with db.sessions() as session:
        assert session.get(GameRecord, SLUG) is None
        job = session.get(EnrichmentJob, APPID)
        assert job.status == ("rejected" if ambiguous else "preserved")
        assert job.last_error == ("identity_conflict" if ambiguous else None)


def test_worker_cannot_publish_if_lease_expires_while_writing(db, monkeypatch):
    worker, batch = claim(db)
    with db.sessions() as session:
        expiry = session.get(EnrichmentState, 1).lease_until
    clock = iter([expiry - 1, expiry])
    monkeypatch.setattr(metadata_enrichment, "database_now", lambda _session: next(clock))
    with pytest.raises(EnrichmentLeaseLost):
        worker.apply(batch, {APPID: sample()})
    with db.sessions() as session:
        assert session.get(GameRecord, SLUG) is None
        assert session.scalar(select(CatalogSource)) is None
        assert session.scalar(select(GameSearchTerm)) is None
        assert session.get(EnrichmentJob, APPID).lease_token == batch.token
