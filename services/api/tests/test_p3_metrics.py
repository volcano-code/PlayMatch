"""Synthetic fixtures only. No grades in this module represent reviewer judgments."""

import json
import math
import re

import pytest
from playmatch.p3_metrics import make_pack, score_rankings, score_reviews, validate_reviews

FREEZE = "ab" * 32


def questions(n):
    return [
        {
            "id": f"q-{i:02d}",
            "query": f"合成问题 {i}",
            "family": f"private-family-{i}",
            "split": "calibration" if i % 2 else "holdout",
            "kind": "discovery",
        }
        for i in range(n)
    ]


def games(n):
    return [
        {
            "id": f"private-id-{i}",
            "title": f"Title {i}",
            "title_zh": f"合成标题 {i}",
            "description": "测试用简介",
            "themes": ["探索"],
            "genres": ["冒险"],
            "store_url": f"https://example.invalid/{i}",
        }
        for i in range(n)
    ]


def test_full_size_packs_are_reproducible_and_blind():
    cases, catalog = questions(14), games(48)
    orders, all_tokens = {}, set()
    for slot in ("A", "B"):
        pack = make_pack(cases, catalog, FREEZE, slot)
        assert pack == make_pack(cases[::-1], catalog[::-1], FREEZE, slot)
        assert pack.keys() == {"schema_version", "pack_id", "slot", "tasks"}
        assert pack["schema_version"] == 1 and pack["slot"] == slot
        assert re.fullmatch("[a-f0-9]{64}", pack["pack_id"])
        exposed = json.dumps(pack)
        for private in (
            "private-id-",
            "private-family-",
            "holdout",
            "calibration",
            "example.invalid",
        ):
            assert private not in exposed
        assert len(pack["tasks"]) == 14
        assert {task["query"] for task in pack["tasks"]} == {case["query"] for case in cases}
        orders[slot] = {}
        for task in pack["tasks"]:
            assert task.keys() == {"query", "candidates"}
            assert len(task["candidates"]) == 48
            order = tuple(row["title"] for row in task["candidates"])
            assert set(order) == {game["title"] for game in catalog}
            orders[slot][task["query"]] = order
            for row in task["candidates"]:
                assert row.keys() == {
                    "candidate_id",
                    "title",
                    "title_zh",
                    "description",
                    "themes",
                    "genres",
                }
                assert re.fullmatch("[a-f0-9]{24}", row["candidate_id"])
                all_tokens.add(row["candidate_id"])
        assert len(set(orders[slot].values())) == len(cases)
    assert len(all_tokens) == 2 * 14 * 48
    assert all(orders["A"][key] != orders["B"][key] for key in orders["A"])


def test_candidate_copies_cannot_mutate_the_catalog_or_another_task():
    cases, catalog = questions(2), games(2)
    tasks = make_pack(cases, catalog, FREEZE, "A")["tasks"]
    tasks[0]["candidates"][0]["themes"].clear()
    assert all(g["themes"] for g in catalog)
    assert all(g["themes"] for g in tasks[1]["candidates"])


@pytest.mark.parametrize(
    "slot,freeze", [("C", FREEZE), (None, FREEZE), ("A", "0"), ("B", "F" * 64)]
)
def test_invalid_pack_context(slot, freeze):
    with pytest.raises(ValueError):
        make_pack(questions(1), games(2), freeze, slot)


@pytest.mark.parametrize("bad", ["case", "game", "kind", "split", "query", "title", "genres"])
def test_bad_pack_records(bad):
    cases, catalog = questions(2), games(2)
    if bad == "case":
        cases.append(cases[0])
    elif bad == "game":
        catalog.append(catalog[0])
    elif bad in {"kind", "split", "query"}:
        cases[0][bad] = ""
    else:
        catalog[0][bad] = None
    with pytest.raises(ValueError):
        make_pack(cases, catalog, FREEZE, "A")


def test_full_denominators_fractional_gains_and_cutoffs():
    cases, catalog = questions(1), games(6)
    a, b, c, d, e, f = [g["id"] for g in catalog]
    labels = {"q-00": {a: 3, b: 2.5, c: 1.5, d: 1, e: 0, f: 2}}
    rankings = {"partial": {"q-00": [e, b, c, a, d, f]}, "ideal": {"q-00": [a, b, f, c, d]}}
    report = score_rankings(cases, catalog, labels, rankings)
    assert report["catalog_size"] == 6 and report["cutoffs"] == [1, 3, 5]
    assert report["positive_threshold"] == 2
    row = report["arms"]["partial"]["cases"]["q-00"]
    assert row["positive_count"] == 3 and row["result_count"] == 6
    assert row["recall_at_1"] == row["mrr_at_1"] == row["ndcg_at_1"] == 0
    assert row["recall_at_3"] == 1 / 3 and row["recall_at_5"] == 2 / 3
    assert row["mrr_at_3"] == row["mrr_at_5"] == 0.5
    second = (2**2.5 - 1) / math.log2(3)
    dcg3 = second + (2**1.5 - 1) / 2
    ideal3 = 7 + second + 3 / 2
    dcg5 = dcg3 + 7 / math.log2(5) + 1 / math.log2(6)
    ideal5 = ideal3 + (2**1.5 - 1) / math.log2(5) + 1 / math.log2(6)
    assert row["ndcg_at_3"] == pytest.approx(dcg3 / ideal3)
    assert row["ndcg_at_5"] == pytest.approx(dcg5 / ideal5)
    assert report["arms"]["ideal"]["overall"]["ndcg_at_5"] == 1


def test_macro_denominators_are_separate_and_empty_output_counts_as_a_miss():
    cases, catalog = questions(4), games(2)
    a, b = [g["id"] for g in catalog]
    grades = {
        "q-00": {a: 3, b: 0},
        "q-01": {a: 1, b: 0},
        "q-02": {a: 2, b: 2},
        "q-03": {a: 0, b: 0},
    }
    orders = {"q-00": [a], "q-01": [a], "q-02": [], "q-03": [b]}
    arm = score_rankings(cases, catalog, grades, {"fixture": orders})["arms"]["fixture"]
    rows, total = arm["cases"], arm["overall"]
    assert total["case_count"] == 4 and total["empty_result_count"] == 1
    assert total["positive_case_count"] == 2 and total["nonzero_gain_case_count"] == 3
    assert rows["q-01"]["recall_at_1"] is None and rows["q-01"]["ndcg_at_1"] == 1
    assert rows["q-02"]["recall_at_5"] == rows["q-02"]["ndcg_at_5"] == 0
    assert rows["q-03"]["ndcg_at_5"] is None
    for k in (1, 3, 5):
        assert total[f"recall_at_{k}"] == total[f"mrr_at_{k}"] == 0.5
        assert total[f"ndcg_at_{k}"] == pytest.approx(2 / 3)
        assert arm["by_split"]["holdout"][f"recall_at_{k}"] == 0.5
        assert arm["by_split"]["calibration"][f"mrr_at_{k}"] is None
        assert arm["by_split"]["calibration"][f"ndcg_at_{k}"] == 1
    empty = score_rankings(cases, catalog, dict.fromkeys(orders, grades["q-03"]), {"x": orders})
    assert empty["arms"]["x"]["overall"]["ndcg_at_5"] is None
    json.dumps(empty, allow_nan=False)


def test_nonzero_fractional_gain_does_not_round_to_an_undefined_denominator():
    grades = {"q-00": {"private-id-0": 1e-20}}
    rankings = {"arm": {"q-00": ["private-id-0"]}}
    report = score_rankings(questions(1), games(1), grades, rankings)
    assert report["arms"]["arm"]["overall"]["ndcg_at_1"] == 1


@pytest.mark.parametrize("invalid", [True, None, "1", -1, 3.1, math.inf, math.nan])
def test_non_numeric_nonfinite_or_out_of_range_grades(invalid):
    grades = {"q-00": {"private-id-0": invalid}}
    with pytest.raises(ValueError):
        score_rankings(questions(1), games(1), grades, {"arm": {"q-00": []}})


@pytest.mark.parametrize(
    "bad", ["missing", "extra", "partial", "unknown", "duplicate", "type", "empty", "arms"]
)
def test_case_catalog_and_ranking_identity_validation(bad):
    key = "private-id-0"
    labels, rankings = {"q-00": {key: 1}}, {"arm": {"q-00": [key]}}
    if bad == "missing":
        labels.clear()
    elif bad == "extra":
        rankings["arm"]["unexpected"] = []
    elif bad == "partial":
        labels["q-00"].clear()
    elif bad == "unknown":
        rankings["arm"]["q-00"] = ["absent"]
    elif bad == "duplicate":
        rankings["arm"]["q-00"].append(key)
    elif bad == "type":
        rankings["arm"]["q-00"] = [[]]
    elif bad == "empty":
        rankings["arm"].clear()
    else:
        rankings.clear()
    with pytest.raises(ValueError):
        score_rankings(questions(1), games(1), labels, rankings)


@pytest.fixture
def synthetic_reviews():
    cases, catalog = questions(1), games(3)
    rankings = {"fixture": {"q-00": [game["id"] for game in catalog]}}
    reviews = []
    for slot, labels in (("A", [1, 0, 3]), ("B", [3, 0, 2])):
        pack = make_pack(cases, catalog, FREEZE, slot)
        grades = {
            row["candidate_id"]: labels[int(row["title"].split()[1])]
            for row in pack["tasks"][0]["candidates"]
        }
        reviews.append(
            {
                "schema_version": 1,
                "slot": slot,
                "pack_id": pack["pack_id"],
                "reviewer_id": f"synthetic-{slot}",
                "human_attested": True,
                "grades": grades,
            }
        )
    return cases, catalog, FREEZE, reviews, rankings


def test_review_alignment_threshold_agreement_and_no_reviewer_ids(synthetic_reviews):
    cases, catalog, freeze, sheets, rankings = synthetic_reviews
    assert validate_reviews(cases, catalog, freeze, sheets) is None
    result = score_reviews(*synthetic_reviews)
    assert result == score_reviews(cases, catalog, freeze, sheets[::-1], rankings)
    assert result["human_attested"] is True and result["identity_verified"] is False
    assert result["freeze_sha256"] == freeze and result["reviewer_count"] == 2
    assert "synthetic-" not in json.dumps(result)
    assert result["agreement"] == {
        "pair_count": 3,
        "exact_match_count": 1,
        "exact_match_rate": 1 / 3,
        "disagreement_count": 2,
        "mean_absolute_difference": 1,
        "threshold_disagreement_count": 1,
    }
    mean = {"q-00": {"private-id-0": 2, "private-id-1": 0, "private-id-2": 2.5}}
    assert result["arms"] == score_rankings(cases, catalog, mean, rankings)["arms"]
    assert result["arms"]["fixture"]["overall"]["recall_at_1"] == 0.5


@pytest.mark.parametrize(
    "key,value",
    [
        ("schema_version", True),
        ("schema_version", 1.0),
        ("schema_version", 2),
        ("reviewer_id", "SyNtHeTiC-a"),
        ("reviewer_id", "-no"),
        ("reviewer_id", "ab"),
        ("reviewer_id", "a" * 33),
        ("reviewer_id", "abc\n"),
        ("reviewer_id", "用户代号"),
        ("reviewer_id", None),
        ("human_attested", False),
        ("human_attested", 1),
        ("slot", "A"),
        ("slot", []),
        ("pack_id", "0" * 64),
        ("grades", []),
        ("extra", True),
    ],
)
def test_strict_review_shape(synthetic_reviews, key, value):
    synthetic_reviews[3][1][key] = value
    with pytest.raises(ValueError):
        score_reviews(*synthetic_reviews)


@pytest.mark.parametrize("grade", [0.0, 1.5, True, False, -1, 4, None, "3", math.nan])
def test_review_grades_are_strict_integers(synthetic_reviews, grade):
    labels = synthetic_reviews[3][0]["grades"]
    labels[next(iter(labels))] = grade
    with pytest.raises(ValueError):
        score_reviews(*synthetic_reviews)


@pytest.mark.parametrize(
    "fault", ["one", "three", "field", "missing", "extra", "swap", "freeze", "catalog", "split"]
)
def test_reviews_cannot_cross_snapshots_or_slots(synthetic_reviews, fault):
    cases, catalog, freeze, sheets, rankings = synthetic_reviews
    grades = sheets[0]["grades"]
    if fault == "one":
        sheets.pop()
    elif fault == "three":
        sheets.append(sheets[0])
    elif fault == "field":
        del sheets[1]["slot"]
    elif fault == "missing":
        grades.popitem()
    elif fault == "extra":
        grades["0" * 24] = 0
    elif fault == "swap":
        sheets[0]["grades"] = sheets[1]["grades"]
    elif fault == "freeze":
        freeze = "1" * 64
    elif fault == "catalog":
        catalog[0]["description"] = "修改后的简介"
    else:
        cases[0]["split"] = "calibration"
    with pytest.raises(ValueError):
        validate_reviews(cases, catalog, freeze, sheets)
    with pytest.raises(ValueError):
        score_reviews(cases, catalog, freeze, sheets, rankings)
