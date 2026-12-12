"""Opt-in ranking and owner-scoped profile tests. All records are synthetic."""

import json
from copy import deepcopy

import pytest
from playmatch.models import GameRecord
from playmatch.rerank import (
    MAX_PROFILE_GAMES,
    MAX_PROFILE_LABELS,
    MAX_RERANK_POOL,
    preference_profile,
    rerank,
)
from playmatch.workflow import filter_candidates, rule_intent
from sqlalchemy import event


def candidate(key, score=10.0, **fields):
    return {
        "game": {
            "id": key,
            "title": "Synthetic",
            "title_zh": "合成资料",
            "themes": [],
            "genres": [],
            "description": "fixture",
            **fields,
        },
        "score": score,
        "matched_themes": [],
        "query_score": score,
        "lexical_score": score,
        "semantic_score": None,
        "retrieval": "bm25",
    }


def vote(game_id, kind="like"):
    return {"game_id": game_id, "kind": kind}


def rank(
    rows, *, query="太空", intent=None, feedback=None, profile=None, evidence=True, personal=False
):
    return rerank(
        rows,
        intent or {},
        query,
        feedback or [],
        profile or {},
        use_reranker=evidence,
        personalize=personal,
    )


def ids(rows):
    return [row["game"]["id"] for row in rows]


def test_switches_off_preserve_entire_input_and_ignore_feedback():
    rows = [candidate(str(i), title="太空") for i in range(MAX_RERANK_POOL + 1)]
    before = deepcopy(rows)
    result, metadata = rank(rows, feedback=[vote("0", "dislike")], evidence=False)
    assert result == before == rows
    assert metadata == {"reranker": "off", "personalized": False, "rerank_pool_size": 0}


@pytest.mark.parametrize("field", ["title", "title_zh", "aliases"])
@pytest.mark.parametrize("peak", [10.0, 1.5])
def test_exact_normalized_title_or_alias_bonus_scales_with_retrieval_scores(field, peak):
    exact = "ＳＴＡＲ   trail"
    rows = [
        candidate("partial", peak, title="Star Trail Deluxe"),
        candidate("exact", peak * 0.8, **{field: [exact] if field == "aliases" else exact}),
        candidate("weak", peak * 0.1, title="Star Trail"),
    ]
    if peak < 2:
        for row in rows:
            row.update(retrieval="indexed_hybrid_rrf", semantic_score=0.85)
    before = deepcopy(rows)
    result, metadata = rank(rows, query="star TRAIL")
    assert ids(result) == ["exact", "partial", "weak"]
    assert result[0]["score"] == pytest.approx(peak * 1.25)
    assert result[1]["score"] == pytest.approx(peak * 1.10)
    assert ("别名" if field == "aliases" else "游戏名称") in result[0]["ranking_reasons"][0]
    assert {k: result[0][k] for k in rows[1] if k != "score"} == {
        k: v for k, v in rows[1].items() if k != "score"
    }
    assert rows == before
    assert metadata == {"reranker": "evidence_v1", "personalized": False, "rerank_pool_size": 3}


def test_topic_coverage_beats_repeated_words_with_stable_ties():
    rows = [
        candidate("prose", description="太空 解谜 " * 25),
        candidate("partial-b", 9.0, themes=["太空"] * 10),
        candidate("partial-a", 9.0, genres=["太空"]),
        candidate("both", 8.5, genres=["解谜"], themes=["太空"]),
    ]
    result, _ = rank(rows, query="太空 解谜", intent={"themes": ["太空", "太空", "解谜"]})
    assert ids(result) == ["both", "prose", "partial-b", "partial-a"]
    assert [r["score"] for r in result] == [11.5, 11.0, 10.5, 10.5]
    assert rank(rows, query="太空 解谜", intent={"themes": ["解谜", "太空"]})[0] == result


def test_only_the_bounded_filtered_pool_can_be_scored():
    rows = [candidate(str(i)) for i in range(MAX_RERANK_POOL)]
    result, metadata = rank([*rows, candidate("outside", title="太空")])
    assert metadata["rerank_pool_size"] == len(result) == 32
    assert result == rows


def test_hard_rejections_cannot_be_reintroduced_by_name_or_preferences(catalog):
    rows = [{"game": game, "score": 5, "query_score": 5, "matched_themes": []} for game in catalog]
    intent = rule_intent({"query": "中文", "country": "CN"})
    feedback = [vote("space", "exclude"), vote("farm", "owned"), vote("mystery")]
    allowed, _ = filter_candidates(rows, intent, feedback)
    result, metadata = rank(
        allowed, intent=intent, query="Mystery", feedback=feedback, personal=True
    )
    assert ids(result) == ["action"]
    assert not metadata["personalized"]
    empty, _ = filter_candidates(rows, {**intent, "players": 2}, feedback)
    result, metadata = rank(empty, feedback=feedback, personal=True)
    assert result == [] and metadata["rerank_pool_size"] == 0 and not metadata["personalized"]


def test_exclusions_never_count_as_positive_query_terms():
    rows = [candidate("prose", description="恐怖 动作 战斗")]
    intent = {"themes": ["动作"], "excluded_themes": ["动作"], "exclude_horror": True}
    result, metadata = rank(
        rows, query="不要恐怖和战斗", intent=intent, feedback=[vote("prose")], personal=True
    )
    assert result == rows
    assert not metadata["personalized"]


def test_direct_vote_wins_over_similarity_and_inferred_signals_are_capped():
    rows = [candidate(key, themes=["太空"], genres=["RPG"]) for key in ("no", "peer", "yes")]
    feedback = [vote("yes"), vote("no", "dislike"), vote("private")]
    profile = {"themes": {"太空": 14}, "genres": {"rpg": 20}}
    result, metadata = rank(rows, feedback=feedback, profile=profile, evidence=False, personal=True)
    assert ids(result) == ["yes", "peer", "no"]
    assert [row["score"] for row in result] == [11, 10.6, 9]
    assert "不喜欢" in result[2]["ranking_reasons"][0]
    assert "相近" in result[1]["ranking_reasons"][0]
    assert metadata == {"reranker": "off", "personalized": True, "rerank_pool_size": 3}
    assert "private" not in json.dumps([result, metadata])


def test_same_category_in_themes_and_genres_is_counted_once():
    rows = [candidate("peer", themes=["太空"], genres=["太空"])]
    result, _ = rank(
        rows,
        feedback=[vote("other", "dislike")],
        personal=True,
        evidence=False,
        profile={"themes": {"太空": -1}, "genres": {"太空": -1}},
    )
    assert result[0]["score"] == 9.8


def test_preferences_cannot_rescue_an_unrelated_or_filter_only_match():
    rows = [
        candidate("unrelated", description="太空", themes=["悬疑"]),
        {**candidate("filter", 5, themes=["太空"]), "query_score": 0},
        candidate("weak", 0.1, themes=["太空"]),
    ]
    result, metadata = rank(
        rows,
        intent={"themes": ["太空"]},
        feedback=[vote(i) for i in ids(rows)],
        personal=True,
        evidence=False,
    )
    assert result[:2] == rows[:2]
    assert result[2]["score"] == 0.11
    assert metadata["personalized"]


@pytest.mark.parametrize("feedback", [[], [vote("a", "owned")], [vote("a"), vote("a", "exclude")]])
def test_no_usable_feedback_never_claims_personalization(feedback):
    rows = [candidate("a", themes=["太空"])]
    result, metadata = rank(
        rows, feedback=feedback, profile={"themes": {"太空": 1}}, evidence=False, personal=True
    )
    assert not metadata["personalized"] and result == rows


def record(key, themes, genres=None, **state):
    return GameRecord(
        id=key,
        title="Private reference title",
        payload=candidate(
            key,
            themes=themes,
            genres=genres or [],
            title="Private reference title",
            description="Private reference description",
            aliases=["Private alias"],
        )["game"],
        **state,
    )


def test_profile_only_uses_eligible_titles_from_owner_feedback(review_db):
    with review_db.sessions() as session, session.begin():
        session.add_all(
            [
                record("id-one", ["太空", "太空", "动作"], ["ＲＰＧ"]),
                record("id-two", ["解谜", "动作"], ["Adventure"]),
                record("ignored", ["排除"]),
                record("owned", ["已拥有"]),
                record("expired", ["已过期"], metadata_valid_until=0),
                record("blocked", ["已阻断"], recommendation_blocked=True),
                record("conflict", ["矛盾"]),
                record("other-account", ["其他账户"]),
            ]
        )
    feedback = [
        vote("id-one"),
        vote("id-one"),
        vote("id-two", "dislike"),
        vote("ignored", "exclude"),
        vote("ignored"),
        vote("owned", "owned"),
        vote("expired"),
        vote("blocked"),
        vote("missing"),
        vote("conflict"),
        vote("conflict", "dislike"),
    ]
    with review_db.sessions() as session:
        profile = preference_profile(session, feedback)
        assert preference_profile(session, list(reversed(feedback))) == profile
        assert preference_profile(session, [vote("other-account")]) == {"themes": {"其他账户": 1}}
        assert preference_profile(session, []) == {}
    assert profile == {"themes": {"太空": 1, "解谜": -1}, "genres": {"rpg": 1, "adventure": -1}}
    peer = candidate("new", themes=["太空"], genres=["RPG"])
    ranked, metadata = rank([peer], feedback=feedback, profile=profile, personal=True)
    assert ranked[0]["score"] == 11.4 and metadata["personalized"]
    public = json.dumps([ranked, metadata], ensure_ascii=False)
    assert not any(
        secret in public for secret in ("Private", "id-one", "id-two", "Adventure", "解谜")
    )


def test_profile_projection_and_label_counts_are_bounded(review_db):
    keys = [f"private-{i:03}" for i in range(MAX_PROFILE_GAMES + 5)]
    with review_db.sessions() as session, session.begin():
        session.add_all(
            record(key, ["shared", f"t{i:03}"], [f"g{i:03}"]) for i, key in enumerate(keys)
        )
    statements = []

    def capture(_conn, _cursor, statement, parameters, _context, _many):
        statements.append((statement.lower(), parameters))

    event.listen(review_db.engine, "before_cursor_execute", capture)
    try:
        with review_db.sessions() as session:
            profile = preference_profile(session, [vote(key) for key in reversed(keys)])
    finally:
        event.remove(review_db.engine, "before_cursor_execute", capture)
    assert all("feedback" not in statement for statement, _ in statements)
    ((statement, params),) = [(s, p) for s, p in statements if "from games" in s]
    assert "games.title" not in statement and "games.id in (" in statement
    values = params.values() if isinstance(params, dict) else params
    assert sum(v in keys for v in values) == MAX_PROFILE_GAMES
    assert profile["themes"]["shared"] == MAX_PROFILE_GAMES
    assert all(len(labels) == MAX_PROFILE_LABELS for labels in profile.values())
    assert "g000" in profile["genres"] and "g063" not in profile["genres"]


def test_generic_category_cannot_bury_a_specific_multi_term_hybrid_match():
    rows = [candidate("specific", 3.20, description="repair orbital radio towers")]
    rows.extend(candidate(f"broad-{i}", 3.19 - i * 0.01, themes=["puzzle"]) for i in range(7))
    for row in rows:
        row.update(retrieval="indexed_hybrid_rrf", semantic_score=0.85)
    result, _ = rank(
        rows, query="puzzle repair orbital radio towers", intent={"themes": ["puzzle"]}
    )
    assert result[0]["game"]["id"] == "specific"
    assert result[1]["game"]["id"] == "broad-0"
