"""Large-catalog recall, real SQL and fixtures only. No model quality claims."""

import time
from pathlib import Path
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from playmatch import candidate_search, semantic_index
from playmatch.candidate_search import CatalogChanged, catalog_context, indexed_shortlist, shortlist
from playmatch.config import Settings
from playmatch.main import create_app
from playmatch.models import (
    EmbeddingIndex,
    EmbeddingPointer,
    EmbeddingVector,
    GameRecord,
    SearchRevision,
)
from playmatch.retrieval import EmbeddingUnavailable, search_catalog
from playmatch.semantic_index import IndexUnavailable, activate_index, build_index, index_status
from sqlalchemy import event, insert, update


class Encoder:
    def __init__(self):
        self.queries = []
        self.documents = 0

    def encode_documents(self, texts, timeout):
        self.documents += len(texts)
        # The last row has no lexical overlap but the closest synthetic vector.
        vectors = {"row-39": [1, 0], "row-01": [4, 3]}
        return [vectors.get(text.split()[0], [0, 1]) for text in texts]

    def encode(self, texts, timeout):
        self.queries.extend(texts)
        return [[1, 0]]


@pytest.fixture
def cfg():
    return Settings(
        _env_file=None,
        llm_api_key="",
        llm_model="",
        retrieval_mode="indexed_hybrid",
        retrieval_candidate_limit=32,
        embedding_model="fixture",
        embedding_base_url="http://127.0.0.1:9090/v1",
        embedding_revision="candidate-test-v1",
        semantic_min_score=0.65,
    )


@pytest.fixture
def db(review_db, catalog):
    with review_db.sessions() as session, session.begin():
        for i in range(40):
            key = f"row-{i:02d}"
            payload = {
                **catalog[0],
                "id": key,
                "steam_app_id": 10000 + i,
                "title": key,
                "description": "sunflower" if i in (0, 1) else "distant",
            }
            session.add(GameRecord(id=key, title=key, payload=payload))
    return review_db


@pytest.fixture
def active(db, cfg):
    return build_index(db, cfg, activate=True, client=Encoder())


def revision(db):
    with db.sessions() as session:
        return session.get(SearchRevision, 1).revision


def candidates(db, cfg, query="sunflower", *, limit=32, intent=None, feedback=(), client=None):
    return indexed_shortlist(
        db, cfg, intent or {}, query, feedback, limit, revision(db), client=client or Encoder()
    )


def test_only_one_query_embedding_and_no_full_payload_materialization(db, cfg, active, monkeypatch):
    prepared = Encoder()
    queries = []

    def encode(texts, timeout):
        assert db.engine.pool.checkedout() == 0
        prepared.queries.extend(texts)
        return [[7.0, 0.0]]

    prepared.encode = encode
    monkeypatch.setattr(semantic_index, "embedding_client", lambda *_: prepared)
    monkeypatch.setattr(semantic_index, "catalog_rows", lambda *_: pytest.fail("full scan"))

    def capture(_conn, _cursor, sql, _params, context, _many):
        sql = " ".join(sql.lower().split())
        columns = sql.partition(" from ")[0]
        if "games.payload" in columns:
            assert "games.id in (" in sql and " limit " in sql
            queries.append("payload")
        if "embedding_vectors.vector " in columns + " " or "embedding_vectors.vector," in columns:
            assert context.execution_options["yield_per"] == 32
            queries.append("vectors")

    with db.sessions() as session:
        rows, context = catalog_context(session, 32)
        assert not rows and context["eligible_count"] == 40
        assert shortlist(session, {}, "lighthouse", [], 32)[0] == []
    event.listen(db.engine, "before_cursor_execute", capture)
    try:
        rows, scope, scores = indexed_shortlist(
            db, cfg, {}, "lighthouse", [], 32, context["revision"]
        )
    finally:
        event.remove(db.engine, "before_cursor_execute", capture)
    assert queries == ["vectors", "payload"]
    assert [r["id"] for r in rows] == ["row-39", "row-01"]
    assert scores == pytest.approx([1, 0.8])
    assert scope["lexical_candidate_count"] == 0
    assert scope["candidate_count"] == scope["semantic_candidate_count"] == 2
    assert scope["candidate_source"] == "sql_semantic_rrf"
    assert scope["eligible_corpus_size"] == 40 and not scope["candidate_truncated"]
    assert scope["index_id"] == active["index_id"]
    assert scope["index_generation"] == 1 and scope["index_dimensions"] == 2
    assert prepared.queries == ["lighthouse"] and not prepared.documents


def test_two_branches_rrf_cap_ties_and_semantic_alignment(db, cfg, active):
    rows, scope, scores = candidates(db, cfg, limit=3)
    # row-01 is second on both lists, row-00 and row-39 are tied on just one each.
    assert [row["id"] for row in rows] == ["row-01", "row-00", "row-39"]
    assert scores == pytest.approx([0.8, 0.0, 1.0])
    assert scope["lexical_candidate_count"] == scope["semantic_candidate_count"] == 2
    assert not scope["candidate_truncated"]
    capped, metadata, aligned = candidates(db, cfg, limit=2)
    assert capped == rows[:2] and aligned == scores[:2] and metadata["candidate_truncated"]
    assert metadata["candidate_count"] == metadata["candidate_limit"] == 2
    ranked, actual, warnings = search_catalog(
        capped, {}, "sunflower", [], cfg, semantic_resolver=lambda *_: (aligned, {})
    )
    assert not warnings and actual["retrieval"] == "indexed_hybrid_rrf"
    assert ranked[0]["game"]["id"] == "row-01"
    assert ranked[0]["semantic_score"] == pytest.approx(0.8)


def test_semantic_threshold_and_explicit_exclusions_apply_before_cap(db, cfg, active):
    cfg.semantic_min_score = 0.9
    feedback = [{"kind": "owned", "game_id": "row-39"}, {"kind": "exclude", "game_id": "row-00"}]
    rows, scope, scores = candidates(db, cfg, feedback=feedback)
    assert [row["id"] for row in rows] == ["row-01"] and scores == pytest.approx([0.8])
    assert not scope["semantic_candidate_count"]
    rows, _, scores = candidates(db, cfg, feedback=feedback, intent={"exclude_owned": False})
    assert [row["id"] for row in rows] == ["row-01", "row-39"]
    assert scores == pytest.approx([0.8, 1.0])


def test_all_hard_requirements_and_single_player_evidence_before_top_k(db, cfg):
    changes = [
        {"horror": "unknown"},
        {"platforms": ["Switch"]},
        {"chinese_support": "unknown"},
        {"themes": ["恐怖"]},
        {"coop": "unknown"},
        {"evidence": []},
        {"evidence": [{"field": "single_player", "observed_at": None}]},
    ]
    evidence = [{"field": "single_player", "observed_at": "2026-01-01T00:00:00Z"}]
    with db.sessions() as session, session.begin():
        for i in range(40):
            row = session.get(GameRecord, f"row-{i:02d}")
            flag = changes[i] if i < len(changes) else {}
            row.payload = {**row.payload, "evidence": evidence, **flag}
    build_index(db, cfg, activate=True, client=Encoder())
    intent = {
        "platform": "PC",
        "coop_required": True,
        "coop_mode": "online",
        "single_player_required": True,
        "chinese_required": True,
        "exclude_horror": True,
        "excluded_themes": ["恐怖"],
    }
    rows, scope, scores = candidates(db, cfg, intent=intent, limit=2)
    assert [row["id"] for row in rows] == ["row-07", "row-39"]
    assert scores == [0.0, 1.0] and scope["candidate_truncated"]
    client = Encoder()
    rows, scope, scores = candidates(db, cfg, intent={**intent, "players": 2}, client=client)
    assert not rows and not scores and not client.queries and scope["candidate_count"] == 0
    assert scope["query_embedded"] is False


def test_migrated_pointer_requires_explicit_full_reactivation(db, cfg, active):
    config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    with db.engine.begin() as connection:
        config.attributes["connection"] = connection
        command.downgrade(config, "0010")
        command.upgrade(config, "0011")
    client = Encoder()
    assert index_status(db, cfg)["status"] == "stale"
    with pytest.raises(IndexUnavailable, match="index_stale"):
        candidates(db, cfg, client=client)
    assert not client.queries
    restored = activate_index(db, cfg, active["index_id"], 1)
    assert restored["generation"] == 2 and restored["changed"]
    assert index_status(db, cfg)["status"] == "ready"
    assert not activate_index(db, cfg, active["index_id"], 2)["changed"]
    assert candidates(db, cfg)[1]["index_generation"] == 2


@pytest.mark.parametrize(
    "fault",
    ["missing", "model", "disabled", "old-revision", "blocked", "expired", "count", "manifest"],
)
def test_missing_or_incompatible_snapshot_fails_before_query(db, cfg, active, fault):
    with db.sessions() as session, session.begin():
        pointer = session.get(EmbeddingPointer, 1)
        if fault == "missing":
            pointer.index_id = None
        elif fault == "model":
            cfg.embedding_revision = "different"
        elif fault == "disabled":
            cfg.embedding_revision = ""
        elif fault == "old-revision":
            row = session.get(GameRecord, "row-02")
            row.payload = {**row.payload, "description": "changed text"}
        elif fault in ("blocked", "expired"):
            # Bypass ORM hooks to model membership changes without a new revision.
            values = (
                {"recommendation_blocked": True}
                if fault == "blocked"
                else {"metadata_valid_until": 0}
            )
            session.execute(update(GameRecord).where(GameRecord.id == "row-02").values(**values))
        elif fault == "count":
            session.get(EmbeddingIndex, active["index_id"]).document_count += 1
        else:
            pointer.manifest_hash = "0" * 64
    client = Encoder()
    with pytest.raises(EmbeddingUnavailable):
        candidates(db, cfg, client=client)
    assert client.queries == []


@pytest.mark.parametrize(
    "fault", ["missing", "text", "checksum", "body", "dimension", "renamed", "coordinated"]
)
def test_damage_outside_top_k_cannot_be_silently_ignored(db, cfg, active, fault):
    with db.sessions() as session, session.begin():
        row = session.get(EmbeddingVector, (active["index_id"], "row-16"))
        if fault == "missing":
            session.delete(row)
        elif fault == "text":
            row.text_hash = "f" * 64
        elif fault == "checksum":
            row.vector_hash = "0" * 64
        elif fault == "body":
            row.vector = [1.0, 0.0]
        elif fault == "dimension":
            row.vector = [1.0]
        elif fault == "renamed":
            row.game_id = "unknown"
        else:
            row.vector = [1.0, 0.0]
            row.vector_hash = semantic_index.sha(row.vector)
    with pytest.raises(EmbeddingUnavailable):
        candidates(db, cfg, limit=1)


@pytest.mark.parametrize("result", [[], [[0, 0]], [[1, 0, 0]], [[float("nan"), 2]], None])
def test_invalid_query_vectors_fail_closed(db, cfg, active, result):
    client = Encoder()
    client.encode = lambda *_: result
    with pytest.raises(EmbeddingUnavailable):
        candidates(db, cfg, client=client)


@pytest.mark.parametrize("race", ["revision", "activate", "expiry"])
def test_snapshot_changed_during_embedding_aborts_attempt(db, cfg, active, race, monkeypatch):
    client = Encoder()
    if race == "activate":
        next_index = build_index(db, cfg, client=Encoder())
    if race == "expiry":
        with db.sessions() as session, session.begin():
            session.execute(
                update(GameRecord)
                .where(GameRecord.id == "row-39")
                .values(metadata_valid_until=time.time() + 3600)
            )

    def change(texts, timeout):
        if race == "expiry":
            monkeypatch.setattr(candidate_search, "database_now", lambda _: time.time() + 7200)
        elif race == "activate":
            activate_index(db, cfg, next_index["index_id"], active["generation"])
        else:
            with db.sessions() as session, session.begin():
                session.get(GameRecord, "row-01").recommendation_blocked = True
        return [[1, 0]]

    client.encode = change
    with pytest.raises(CatalogChanged):
        candidates(db, cfg, client=client)


def test_revision_race_detected_before_embedding(db, cfg, active):
    client = Encoder()
    with pytest.raises(CatalogChanged):
        indexed_shortlist(db, cfg, {}, "sunflower", [], 32, -1, client=client)
    assert not client.queries


def test_equal_count_but_changed_membership_is_stale(db, cfg, active):
    with db.engine.begin() as connection:
        connection.execute(
            update(GameRecord).where(GameRecord.id == "row-05").values(recommendation_blocked=True)
        )
        connection.execute(
            insert(GameRecord).values(id="swapped", title="Swapped", payload={"id": "swapped"})
        )
    client = Encoder()
    with pytest.raises(IndexUnavailable, match="index_stale"):
        candidates(db, cfg, client=client)
    assert not client.queries


def test_exact_5000_boundary_and_overflow_fallback(db, cfg, catalog):
    # Bulk inserts are intentionally unposted: only a semantic match can find the last row.
    def filler(i):
        key = f"fixture-{i}"
        game = {**catalog[0], "id": key, "title": key, "steam_app_id": 10000 + i}
        return {"id": key, "title": key, "payload": game}

    with db.engine.begin() as connection:
        connection.execute(insert(GameRecord), [filler(i) for i in range(40, 5000)])
    built = build_index(db, cfg, activate=True, client=Encoder())
    client = Encoder()
    rows, scope, _ = candidates(db, cfg, "lighthouse", client=client)
    assert scope["eligible_corpus_size"] == built["document_count"] == 5000
    assert rows[0]["id"] == "row-39" and scope["lexical_candidate_count"] == 0
    with db.engine.begin() as connection:
        connection.execute(insert(GameRecord), filler(5000))
    with pytest.raises(EmbeddingUnavailable):
        candidates(db, cfg, "overflow", client=client)
    assert client.queries == ["lighthouse"]


def test_api_worker_semantic_only_then_explicit_stale_fallback(db, cfg, active, monkeypatch):
    encoder = Encoder()
    monkeypatch.setattr(semantic_index, "embedding_client", lambda *_: encoder)
    cfg.database_url = db.engine.url.render_as_string(hide_password=False)
    cfg.run_execution_mode = "embedded"

    def run(api, query):
        response = api.post(
            "/api/v1/runs",
            json={"query": query, "country": "CN"},
            headers={"Idempotency-Key": str(uuid4())},
        )
        assert response.status_code == 202
        created = response.json()
        headers = {"X-Run-Token": created["access_token"]}
        path = f"/api/v1/runs/{created['id']}"
        # Keep the ephemeral authorization header out of assertion output.
        stream = api.get(path + "/events", headers=headers)
        event_names = [line for line in stream.text.splitlines() if line.startswith("event: ")]
        assert event_names[-2:] == ["event: result", "event: done"]
        return api.get(path, headers=headers).json()

    with TestClient(create_app(cfg, catalog=[])) as api:
        result = run(api, "lighthouse")
        assert result["status"] == "completed"
        assert result["results"][0]["game"]["id"] == "row-39"
        intent = result["intent"]
        assert intent["retrieval"] == "indexed_hybrid_rrf"
        assert intent["candidate_source"] == "sql_semantic_rrf" and intent["query_embedded"]
        assert intent["index_id"] == active["index_id"] and intent["lexical_candidate_count"] == 0
        empty = run(api, "4 人在线合作")
        assert empty["intent"]["retrieval"] == "hard_filter_only"
        assert empty["intent"]["query_embedded"] is False and empty["results"] == []
        with db.sessions() as session, session.begin():
            session.get(GameRecord, "row-39").recommendation_blocked = True
        for query in ("lighthouse", "sunflower"):
            fallback = run(api, query)
            assert fallback["status"] == "partial"
            assert fallback["intent"]["retrieval"] == "bm25"
            assert fallback["intent"]["candidate_source"] == "sql_postings"
            assert bool(fallback["results"]) == (query == "sunflower")
            assert any("已降级" in warning for warning in fallback["warnings"])
    assert encoder.queries == ["lighthouse"] and not encoder.documents


def test_unreadable_vector_falls_back_and_allows_rebuild(db, cfg, active):
    # SQLite can contain a truncated blob. PostgreSQL enforces valid JSON but
    # permits a string instead of a numeric array.
    with db.engine.begin() as connection:
        if db.engine.dialect.name == "sqlite":
            connection.exec_driver_sql(
                "UPDATE embedding_vectors SET vector = '[' WHERE game_id = 'row-01'"
            )
        else:
            connection.execute(
                update(EmbeddingVector)
                .where(EmbeddingVector.game_id == "row-01")
                .values(vector="[")
            )
    with pytest.raises(EmbeddingUnavailable):
        candidates(db, cfg)
    with db.sessions() as session:
        catalog = semantic_index.catalog_rows(session)
    ranked, actual, warnings = search_catalog(
        catalog,
        {},
        "sunflower",
        [],
        cfg,
        semantic_resolver=lambda rows, q: semantic_index.search_index(
            db, cfg, rows, q, client=Encoder()
        ),
    )
    assert warnings and ranked and actual["retrieval"] == "bm25"
    build_index(db, cfg, activate=True, client=Encoder())
    assert candidates(db, cfg, "lighthouse")[0][0]["id"] == "row-39"


def test_lexical_fallback_checks_single_player_evidence_before_truncation(db):
    with db.sessions() as session, session.begin():
        row = session.get(GameRecord, "row-39")
        row.payload = {
            **row.payload,
            "evidence": [{"field": "single_player", "observed_at": "2026-01-01T00:00:00Z"}],
        }
    with db.sessions() as session:
        rows, scope = shortlist(session, {"single_player_required": True}, "单人", [], 32)
    assert [r["id"] for r in rows] == ["row-39"]
    assert scope["candidate_source"] == "sql_postings" and not scope["candidate_truncated"]
