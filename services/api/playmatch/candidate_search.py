"""Bounded game retrieval with SQL postings and optional exact cosine candidates."""

from collections import Counter

from sqlalchemy import func, or_, select

from playmatch import semantic_index
from playmatch.models import GameRecord, GameSearchTerm, SearchRevision
from playmatch.retrieval import document
from playmatch.run_queue import database_now
from playmatch.search_terms import VERSION, terms


class CatalogChanged(RuntimeError):
    pass


def eligibility(now):
    return [
        GameRecord.recommendation_blocked.is_(False),
        or_(GameRecord.metadata_valid_until.is_(None), GameRecord.metadata_valid_until > now),
    ]


def catalog_context(session, limit: int):
    now = database_now(session)
    predicates = eligibility(now)
    count = session.scalar(select(func.count()).select_from(GameRecord).where(*predicates))
    revision = session.get(SearchRevision, 1).revision
    rows = (
        list(
            session.scalars(
                select(GameRecord.payload).where(*predicates).order_by(GameRecord.id).limit(limit)
            )
        )
        if count <= limit
        else []
    )
    return rows, {
        "revision": revision,
        "eligible_count": count,
        "candidate_limit": limit,
        "index_version": VERSION,
    }


def _search_plan(session, intent, query, feedback, predicates):
    excluded = [
        r["game_id"]
        for r in feedback
        if r["kind"] == "exclude" or (r["kind"] == "owned" and intent.get("exclude_owned", True))
    ]
    if excluded:
        predicates.append(GameRecord.id.not_in(excluded))
    if intent.get("single_player_required"):
        predicates.append(_single_player_evidence(session))
    platform = intent.get("platform", "PC")
    predicates.append(
        GameRecord.payload["platforms"].as_string().contains('"' + platform + '"', autoescape=True)
    )
    for key, value in (
        ("chinese_support", "verified" if intent.get("chinese_required") else None),
        ("coop", intent.get("coop_mode", "online") if intent.get("coop_required") else None),
        ("horror", "no" if intent.get("exclude_horror") else None),
    ):
        if value:
            predicates.append(GameRecord.payload[key].as_string() == value)
    for theme in intent.get("excluded_themes", []):
        predicates.append(
            ~GameRecord.search_themes.contains("\x1f" + theme.casefold() + "\x1f", autoescape=True)
        )
    query_terms = sorted(
        set(
            terms(
                " ".join([query[:2000], *intent.get("themes", []), *intent.get("search_terms", [])])
            )
        )
    )[:64]
    filter_only = not intent.get("themes") and (
        any(
            intent.get(k)
            for k in (
                "chinese_required",
                "coop_required",
                "exclude_horror",
                "excluded_themes",
                "single_player_required",
            )
        )
        or platform != "PC"
    )
    return query_terms, filter_only


def _lexical_ids(session, predicates, query_terms, filter_only, limit):
    if filter_only:
        ids = list(
            session.scalars(
                select(GameRecord.id).where(*predicates).order_by(GameRecord.id).limit(limit + 1)
            )
        )
    elif query_terms:
        ids = list(
            session.scalars(
                select(GameSearchTerm.game_id)
                .join(GameRecord, GameRecord.id == GameSearchTerm.game_id)
                .where(GameSearchTerm.term.in_(query_terms), *predicates)
                .group_by(GameSearchTerm.game_id)
                .order_by(func.sum(GameSearchTerm.weight).desc(), GameSearchTerm.game_id)
                .limit(limit + 1)
            )
        )
    else:
        ids = []
    return ids


def shortlist(session, intent, query, feedback, limit, expected_revision=None):
    revision = session.get(SearchRevision, 1).revision
    if expected_revision is not None and revision != expected_revision:
        raise CatalogChanged("Catalog changed before retrieval")
    predicates = eligibility(database_now(session))
    count = session.scalar(select(func.count()).select_from(GameRecord).where(*predicates))
    if count <= limit:
        rows = list(
            session.scalars(
                select(GameRecord.payload).where(*predicates).order_by(GameRecord.id).limit(limit)
            )
        )
        return rows, {
            "candidate_source": "complete_small_catalog",
            "eligible_corpus_size": count,
            "candidate_count": len(rows),
            "candidate_truncated": False,
        }
    query_terms, filter_only = _search_plan(session, intent, query, feedback, predicates)
    metadata = {
        "candidate_source": "sql_postings",
        "eligible_corpus_size": count,
        "candidate_limit": limit,
        "query_terms_used": len(query_terms),
        "index_version": VERSION,
    }
    if intent.get("players") and intent["players"] > 1:
        return [], {**metadata, "candidate_count": 0, "candidate_truncated": False}
    ids = _lexical_ids(session, predicates, query_terms, filter_only, limit)
    chosen = ids[:limit]
    rows = (
        {
            g["id"]: g
            for g in session.scalars(select(GameRecord.payload).where(GameRecord.id.in_(chosen)))
        }
        if chosen
        else {}
    )
    # Detect a write observed under READ COMMITTED during candidate selection.
    actual_revision = session.scalar(select(SearchRevision.revision).where(SearchRevision.id == 1))
    if actual_revision != revision:
        raise CatalogChanged("Catalog changed during retrieval")
    return [rows[i] for i in chosen if i in rows], {
        **metadata,
        "candidate_count": len(rows),
        "candidate_truncated": len(ids) > limit,
    }


def _single_player_evidence(session):
    evidence = (
        func.json_array_elements(GameRecord.payload["evidence"]).table_valued("value")
        if session.get_bind().dialect.name == "postgresql"
        else func.json_each(GameRecord.payload, "$.evidence").table_valued("value")
    )
    if session.get_bind().dialect.name == "postgresql":
        field = evidence.c.value.op("->>")("field")
        observed = evidence.c.value.op("->>")("observed_at")
    else:
        field = func.json_extract(evidence.c.value, "$.field")
        observed = func.json_extract(evidence.c.value, "$.observed_at")
    return (
        select(1)
        .select_from(evidence)
        .where(field == "single_player", observed.is_not(None), observed != "")
        .correlate(GameRecord)
        .exists()
    )


def _eligible_ids(session):
    return set(
        session.scalars(
            select(GameRecord.id)
            .where(*eligibility(database_now(session)))
            .limit(semantic_index.MAX_INDEX_GAMES + 1)
        )
    )


def _check_snapshot(session, index, eligible):
    # TTL changes membership without advancing the search revision. The active
    # pointer can also move independently while the query embedding is in flight.
    if (
        _eligible_ids(session) != eligible
        or semantic_index.active_snapshot(session) != index
        or session.scalar(select(SearchRevision.revision).where(SearchRevision.id == 1))
        != index.search_revision
    ):
        raise CatalogChanged("Catalog or active index changed during retrieval")


def _fused_ids(lexical, scores, threshold, limit):
    semantic = sorted(
        (key for key, score in scores.items() if score >= threshold),
        key=lambda key: (-scores[key], key),
    )
    fused = Counter()
    for ranking in (lexical, semantic):
        for rank, key in enumerate(ranking[:limit], 1):
            fused[key] += 100 / (60 + rank)
    chosen = sorted(fused, key=lambda key: (-fused[key], key))[:limit]
    return chosen, {
        "candidate_count": len(chosen),
        "lexical_candidate_count": min(limit, len(lexical)),
        "semantic_candidate_count": min(limit, len(semantic)),
        "candidate_truncated": max(len(lexical), len(semantic), len(fused)) > limit,
    }


def indexed_shortlist(
    database, settings, intent, query, feedback, limit, expected_revision, *, client=None
):
    """Fuse two ID lists before loading payloads. Callers decide how to degrade on index errors."""
    if settings.retrieval_mode != "indexed_hybrid" or not semantic_index.configured(settings):
        raise semantic_index.IndexUnavailable("not_configured")
    if type(limit) is not int or not 1 <= limit <= 512:
        raise ValueError("Invalid candidate limit")
    with database.sessions() as session:
        revision = session.get(SearchRevision, 1).revision
        if expected_revision is not None and expected_revision != revision:
            raise CatalogChanged("Catalog changed before retrieval")
        index = semantic_index.active_snapshot(session)
        eligible = _eligible_ids(session)
        documents = semantic_index.validated_manifest(session, index, settings, revision, eligible)
        predicates = eligibility(database_now(session))
        query_terms, filter_only = _search_plan(session, intent, query, feedback, predicates)
        if intent.get("players") and intent["players"] > 1:
            allowed, lexical = set(), []
        else:
            allowed = set(
                session.scalars(
                    select(GameRecord.id)
                    .where(*predicates)
                    .limit(semantic_index.MAX_INDEX_GAMES + 1)
                )
            )
            lexical = _lexical_ids(session, predicates, query_terms, filter_only, limit)
        if not set(lexical) <= allowed <= eligible:
            raise CatalogChanged("Catalog changed during selection")

    # Release the DB connection before embedding, even for a slow provider.
    vector = (
        semantic_index.query_embedding(settings, query, index.dimensions, client)
        if allowed
        else None
    )
    with database.sessions() as session:
        _check_snapshot(session, index, eligible)
        scores = (
            semantic_index.score_snapshot(session, index, documents, vector, allowed)
            if vector is not None
            else {}
        )
        ids, counts = _fused_ids(lexical, scores, settings.semantic_min_score, limit)
        rows = (
            {
                key: payload
                for key, payload in session.execute(
                    select(GameRecord.id, GameRecord.payload)
                    .where(GameRecord.id.in_(ids))
                    .limit(limit)
                )
            }
            if ids
            else {}
        )
        _check_snapshot(session, index, eligible)
    if len(rows) != len(ids) or any(
        row["id"] != key or semantic_index.sha(document(row)) != documents[key][0]
        for key, row in rows.items()
    ):
        raise semantic_index.IndexUnavailable("index_stale")
    scope = {
        **counts,
        "candidate_source": "sql_semantic_rrf",
        "query_embedded": vector is not None,
        "eligible_corpus_size": len(eligible),
        "candidate_limit": limit,
        "query_terms_used": len(query_terms),
        "index_version": VERSION,
        "index_id": index.id,
        "index_generation": index.generation,
        "index_dimensions": index.dimensions,
    }
    return [rows[i] for i in ids], scope, [scores[i] for i in ids]
