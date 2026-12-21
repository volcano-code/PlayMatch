"""Verify mode and exact-size evidence across small catalogs, SQL and RRF."""

import pytest
from playmatch.candidate_search import indexed_shortlist, shortlist
from playmatch.config import Settings
from playmatch.followup import clarification, merge_intent
from playmatch.models import GameRecord, SearchRevision
from playmatch.semantic_index import build_index
from playmatch.workflow import build_graph, filter_candidates, rule_intent


def intent(query):
    return rule_intent({"query": query, "country": "CN"})


@pytest.mark.parametrize(
    ("query", "players", "mode"),
    [
        ("4人合作", 4, "online"),
        ("本地 2 人", 2, "local"),
        ("七个人一起联机", 7, "online"),
        ("九人同屏", 9, "local"),
        ("十二人合作", 12, "online"),
        ("本地分屏双人", 2, "local"),
        ("72 players online", 72, "online"),
        ("2 players local", 2, "local"),
        ("512人合作", 512, "online"),
        ("4-player local co-op", 4, "local"),
    ],
)
def test_exact_party_size(query, players, mode):
    parsed = intent(query)
    assert parsed["players"] == players
    assert parsed["coop_required"]
    assert parsed["coop_mode"] == mode


def test_first_person_and_currency_are_not_player_counts():
    parsed = intent("预算 72 人民币，第一人称动作")
    assert parsed["players"] is None and not parsed["single_player_required"]
    assert parsed["budget_minor"] == 7200
    assert intent("我想一个人玩")["single_player_required"]


@pytest.fixture
def multimode(catalog):
    # The title, themes and summary deliberately lack the 合作 keyword.
    base = catalog[0]
    fields = ["coop_online", "coop_local", "single_player", "players_online", "players_local"]
    return {
        **base,
        "id": "z-verified",
        "details": {
            "play_modes": ["online", "local", "single"],
            "party_sizes": {"online": [4, 12], "local": [2]},
        },
        "evidence": [{**base["evidence"][0], "field": field} for field in fields],
    }


def test_exact_sizes_do_not_transfer_across_modes_or_imply_smaller_groups(multimode):
    rows = [{"game": multimode}]
    for query in ("四人合作", "12 人联机", "双人同屏", "本地合作", "单人模式"):
        accepted, warnings = filter_candidates(rows, intent(query), [])
        assert accepted == rows and not warnings
    for query in ("2 人在线合作", "4 人本地合作", "三人在线合作", "72 人合作"):
        accepted, warnings = filter_candidates(rows, intent(query), [])
        assert not accepted and any("人数" in warning for warning in warnings)


def test_empty_sql_selection_explains_unknown_horror_without_inventing_a_count():
    _, warnings = filter_candidates([], intent("轻松治愈，不要恐怖元素"), [])
    assert "无法核验是否符合不含恐怖内容" in "".join(warnings)
    assert "已排除" not in "".join(warnings)


def test_release_prompt_is_specific_and_only_shown_on_no_results():
    parsed = intent("本地四人合作")
    assert "4 人本地合作" in clarification(parsed, False)["question"]
    assert "4 人本地合作" in "".join(filter_candidates([], parsed, [])[1])
    assert "取消人数" not in clarification(parsed, True)["question"]
    next_turn = merge_intent(
        {"previous": parsed, "history": ["本地四人合作"], "release_player_count": True},
        intent("取消人数限制"),
    )
    assert next_turn["players"] is None
    assert next_turn["coop_required"] and next_turn["coop_mode"] == "local"


@pytest.mark.parametrize("retrieval", ["keyword_baseline", "bm25"])
def test_mode_is_a_hard_filter_without_a_theme_match(multimode, retrieval):
    cfg = Settings(_env_file=None, llm_api_key="", llm_model="", retrieval_mode=retrieval)
    graph = build_graph(cfg, lambda *_: None)
    for query in ("4 人在线合作", "本地合作", "单人模式"):
        response = graph.invoke(
            {
                "request": {"query": query, "country": "CN"},
                "catalog": [multimode],
                "feedback": [],
            }
        )
        assert [result["game"]["id"] for result in response["results"]] == ["z-verified"]
        if query.startswith("4"):
            assert "4 人在线合作" in "".join(response["results"][0]["reasons"])
            assert "取消人数" not in response["intent"]["clarification"]["question"]


class Encoder:
    """An equal score for every game leaves earlier IDs ahead of z-verified."""

    def encode_documents(self, texts, timeout):
        return [[1, 0] for _ in texts]

    def encode(self, texts, timeout):
        return [[1, 0]]


def test_sql_and_indexed_filters_precede_top_k_and_match_python(review_db, multimode):
    falsified = [
        {"url": ""},
        {"observed_at": None},
        {"field": "description"},
    ]
    games = [
        {
            **multimode,
            "id": f"bad-{i}",
            "evidence": [{**item, **patch} for item in multimode["evidence"]],
        }
        for i, patch in enumerate(falsified)
    ]
    games += [
        {
            **multimode,
            "id": "no-size-proof",
            "evidence": [item for item in multimode["evidence"] if "players" not in item["field"]],
        },
        {
            **multimode,
            "id": "size-no-mode-proof",
            "evidence": [item for item in multimode["evidence"] if "players" in item["field"]],
        },
        {**multimode, "id": "legacy", "details": None, "description": "在线合作"},
        multimode,
    ]
    with review_db.sessions() as session, session.begin():
        for i, game in enumerate(games):
            payload = {**game, "steam_app_id": 9000 + i}
            session.add(GameRecord(id=game["id"], title=game["title"], payload=payload))
    settings = Settings(
        _env_file=None,
        retrieval_mode="indexed_hybrid",
        embedding_model="fixture",
        embedding_base_url="http://127.0.0.1:9090/v1",
        embedding_revision="test-mode-v1",
    )
    build_index(review_db, settings, activate=True, client=Encoder())
    for query, expected in [
        ("4 人在线合作", ["z-verified"]),
        ("本地双人", ["z-verified"]),
        ("12 players", ["z-verified"]),
        ("2人合作", []),
        ("72人合作", []),
        ("4 人本地合作", []),
        ("本地合作", ["no-size-proof"]),
        ("在线合作", ["legacy"]),
        ("单人模式", ["legacy"]),
    ]:
        parsed = intent(query)
        accepted, _ = filter_candidates([{"game": game} for game in games], parsed, [])
        assert sorted(row["game"]["id"] for row in accepted)[:1] == expected, query
        with review_db.sessions() as session:
            revision = session.get(SearchRevision, 1).revision
            actual, meta = shortlist(session, parsed, query, [], 1)
            assert meta["candidate_source"] == "sql_postings"
            assert [row["id"] for row in actual] == expected, query
        actual, meta, _ = indexed_shortlist(
            review_db, settings, parsed, query, [], 1, revision, client=Encoder()
        )
        assert [row["id"] for row in actual] == expected, query
        assert meta["query_embedded"] is bool(expected)
