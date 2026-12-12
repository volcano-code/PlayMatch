"""Frozen P3 input boundaries, constraint oracle and local handoff."""

import json
import re
import sys
from copy import deepcopy
from pathlib import Path

import pytest
from playmatch.benchmark import digest
from playmatch.p3_metrics import make_pack
from playmatch.p3_study import (
    ALL_ARMS,
    BM25_ARMS,
    DEVELOPMENT_FILES,
    FREEZE_SHA256,
    check_reference,
    check_separation,
    report,
    verify_freeze,
)

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from scripts import evaluate_p3 as cli  # noqa: E402


def test_frozen_queries_and_catalog_have_not_moved():
    frozen, catalog = cli.load_inputs()
    assert len(catalog) == 48
    splits = [c["split"] for c in frozen["cases"]]
    assert splits == ["calibration"] * 2 + ["holdout"] * 12 + ["diagnostic"] * 10
    assert digest(frozen) == FREEZE_SHA256
    baseline = cli.read_json(cli.EVALS / "p3-baseline.json")
    measured = cli.read_json(cli.EVALS / "p3-local-measurements.json")
    assert measured["freeze_sha256"] == baseline["freeze_sha256"] == FREEZE_SHA256
    assert measured["baseline_sha256"] == digest(baseline) == cli.REFERENCE_SHA256
    assert measured["case_count"] == len(splits)
    assert baseline["human_relevance"] is None
    assert set(measured["arms"]) == set(baseline["arms"]) == set(ALL_ARMS)
    for stats in measured["arms"].values():
        assert stats["samples"] == frozen["protocol"]["repeats"] * len(splits)
        assert stats["warmup"]["workflow_calls"] == frozen["protocol"]["warmups"] * len(splits)


@pytest.mark.parametrize("change", ["query", "catalog", "dev", "split", "protocol"])
def test_reject_snapshot_drift(change):
    frozen, catalog = cli.load_inputs()
    old = {key: cli.read_json(cli.EVALS / key) for key in DEVELOPMENT_FILES}
    if change == "catalog":
        catalog[0]["themes"].append("drift")
    elif change == "dev":
        old[DEVELOPMENT_FILES[0]]["cases"].pop()
    elif change == "protocol":
        frozen["protocol"]["repeats"] = 1
    else:
        frozen["cases"][0][change] = "changed"
    with pytest.raises(ValueError):
        verify_freeze(frozen, catalog, old)


@pytest.mark.parametrize(
    "update",
    [{"id": "a"}, {"family": "Ｆｉｒｓｔ"}, {"query": "A 甲！"}, {"query": "Dev ＴeＳＴ 。。"}],
)
def test_rejects_leakage_between_rows_and_development(update):
    first = {"id": "a", "query": "Ａ甲", "family": "first"}
    second = {"id": "b", "query": "B乙", "family": "second", **update}
    with pytest.raises(ValueError):
        check_separation([first, second], {"old": {"cases": [{"query": "devtest"}]}})


def test_development_families_cannot_be_reassigned_even_with_fresh_wording():
    with pytest.raises(ValueError, match="family"):
        check_separation(
            [{"query": "unseen", "family": "a b", "id": "q"}],
            {"dev": {"cases": [{"query": "previous", "family": "A-B"}]}},
        )


def blank_rankings(frozen, modes=BM25_ARMS):
    return {arm: {case["id"]: [] for case in frozen["cases"]} for arm in modes}


def test_constraint_violations_use_frozen_requirements_and_distinct_denominators():
    frozen, catalog = cli.load_inputs()
    ranks = blank_rankings(frozen)
    empty = report(frozen, catalog, ranks, with_model=False)
    arm = empty["arms"]["full_bm25"]
    assert arm["constraints"]["empty_despite_eligible"] == [f"c-0{i}" for i in range(1, 7)]
    assert arm["constraints"]["result_violation_rate"] is None
    assert arm["discovery_coverage"]["holdout"]["empty"] == 12
    assert arm["discovery_coverage"]["calibration"]["empty"] == 2
    # Fail both exclusion and language on the same row. Count the row only once.
    game = next(g for g in catalog if g["id"] == "steam-413150")
    game["evidence"] = []
    ranks["full_bm25"].update(
        {"c-06": [game["id"]], "c-07": [g["id"] for g in catalog[:2]], "c-03": ["steam-972660"]}
    )
    observed = report(frozen, catalog, ranks, with_model=False)
    probe = observed["arms"]["full_bm25"]["constraints"]
    assert probe["violated_queries"] == 2 and probe["violation_rate"] == 0.2
    assert probe["violating_results"] == 3 and probe["result_violation_rate"] == 0.75
    assert probe["cases"]["c-06"]["failure_counts"] == {"excluded_id": 1, "chinese_support": 1}
    assert probe["cases"]["c-07"]["failure_counts"] == {"platform": 2}
    assert observed["human_relevance"] is None
    assert "steam-" not in json.dumps(observed)


@pytest.mark.parametrize("fault", ["arm", "case", "duplicates", "catalog", "length"])
def test_all_rankings_are_bounded_complete_and_catalog_bound(fault):
    frozen, catalog = cli.load_inputs()
    ranks = blank_rankings(frozen)
    rows = ranks["full_bm25"]
    if fault == "arm":
        ranks.pop("bounded_bm25")
    elif fault == "case":
        rows.pop("q-01")
    else:
        rows["q-03"] = {
            "duplicates": [catalog[0]["id"]] * 2,
            "catalog": ["made-up"],
            "length": [g["id"] for g in catalog[:6]],
        }[fault]
    with pytest.raises(ValueError):
        report(frozen, catalog, ranks, with_model=False)


def test_reference_checks_order_even_when_coverage_matches():
    frozen, catalog = cli.load_inputs()
    ranks = blank_rankings(frozen, ALL_ARMS)
    ranks["full_bm25"]["q-01"] = [g["id"] for g in catalog[:3]]
    full = report(frozen, catalog, ranks, with_model=True)
    offline = {k: ranks[k] for k in BM25_ARMS}
    check_reference(report(frozen, catalog, offline, with_model=False), full)
    offline["full_bm25"]["q-01"].reverse()
    with pytest.raises(ValueError, match="Rankings"):
        check_reference(report(frozen, catalog, offline, with_model=False), full)


@pytest.mark.parametrize(
    "data",
    [
        b'{"grades":{"abc":1,"abc":3}}',
        b'{"slot":"A","slot":"B"}',
        b"\xff",
        b"[NaN]",
        b'{"a":2.0}',
        b"x" * 2_000_001,
        b"[" * 4000,
    ],
)
def test_rejects_ambiguous_or_unbounded_review_files(data, tmp_path):
    path = tmp_path / "input.json"
    path.write_bytes(data)
    with pytest.raises(ValueError):
        cli.read_json(path, review=True)


def test_forms_have_no_rank_keys_and_never_overwrite_work(tmp_path):
    output = tmp_path / "forms"
    args = ["prepare", "--directory", str(output)]
    assert cli.main(args) == 0
    packs = []
    for slot in "AB":
        text = (output / f"review-{slot}.html").read_text()
        pack = json.loads(
            re.search(r'<script id="pack" type="application/json">(.*?)</script>', text)[1]
        )
        assert pack["slot"] == slot
        assert not any(
            s in text for s in ("steam-", "bm25", "rankings_sha256", "holdout", "indexed_hybrid")
        )
        assert len(pack["tasks"]) == 14
        assert all(len(t["candidates"]) == 48 for t in pack["tasks"])
        packs.append(pack)
    assert packs[0]["pack_id"] != packs[1]["pack_id"]
    first = output / "review-A.html"
    first.write_text("keep me")
    assert cli.main(args) == 2 and first.read_text() == "keep me"
    assert "</script><img" not in cli.render({"title": "</script><img>"})


def test_invalid_reviews_rejected_before_running_models(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(cli, "run", lambda *_a, **_kw: pytest.fail("Unexpected ranking execution"))
    path = tmp_path / "invalid.json"
    path.write_text('{"reviewer_id":"private-value"}')
    output = tmp_path / "report"
    assert cli.main(["score", "--directory", str(output), "--reviews", str(path), str(path)]) == 2
    assert "private-value" not in capsys.readouterr().err
    assert not output.exists()


def test_scoring_replays_frozen_ranks_without_trusting_supplied_results(monkeypatch, tmp_path):
    # Entirely invented data. Never attach test grades to release queries or catalog records.
    discovery = {
        "id": "demo",
        "family": "alpha",
        "query": "demo",
        "kind": "discovery",
        "split": "holdout",
    }
    probe = {"id": "control", "kind": "constraint", "requirements": {}, "split": "diagnostic"}
    game = {
        "id": "fictional",
        "title": "Demo",
        "title_zh": "示例",
        "description": "demo",
        "themes": [],
        "genres": [],
        "platforms": ["PC"],
        "evidence": [],
    }
    catalog = [game]
    frozen = {
        "cases": [discovery, probe],
        "catalog_sha256": "test",
        "discovery_origin": "synthetic",
        "protocol": {"warmups": 1, "repeats": 3},
    }
    monkeypatch.setattr(cli, "load_inputs", lambda: (frozen, catalog))
    monkeypatch.setattr(cli, "EVALS", tmp_path)
    ranks = blank_rankings(frozen, ALL_ARMS)
    for rows in ranks.values():
        rows["demo"] = [game["id"]]
    baseline = report(frozen, catalog, ranks, with_model=True)
    (tmp_path / "p3-baseline.json").write_text(json.dumps(baseline))
    monkeypatch.setattr(cli, "REFERENCE_SHA256", digest(baseline))
    fake = {
        "rankings": {k: deepcopy(ranks[k]) for k in BM25_ARMS},
        "measurements": {"arms": {k: {"latency_ms": {"p95": 1}} for k in BM25_ARMS}},
    }
    monkeypatch.setattr(cli, "run", lambda *_a, **_kw: fake)
    inputs = []
    for slot in "AB":
        pack = make_pack([discovery], catalog, FREEZE_SHA256, slot)
        token = pack["tasks"][0]["candidates"][0]["candidate_id"]
        path = tmp_path / f"dummy-{slot}.json"
        path.write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "slot": slot,
                    "pack_id": pack["pack_id"],
                    "reviewer_id": "test-" + slot,
                    "human_attested": True,
                    "grades": {token: 3},
                }
            )
        )
        inputs.append(str(path))
    output = tmp_path / "out"
    args = ["score", "--reviews", *inputs, "--directory"]
    assert cli.main([*args, str(output)]) == 0
    value = (output / "report.json").read_text()
    assert "test-A" not in value and "test-B" not in value
    measured = cli.read_json(output / "measurements.json")
    assert measured["scored_report_sha256"] == digest(json.loads(value))
    assert measured["scored_report_sha256"] != measured["baseline_sha256"]
    judged = json.loads(value)["human_relevance"]
    assert not judged["identity_verified"]
    assert judged["arms"]["full_bm25"]["by_split"]["holdout"]["recall_at_5"] == 1
    fake["rankings"]["full_bm25"]["demo"] = []
    assert cli.main([*args, str(tmp_path / "drift")]) == 2
    assert not (tmp_path / "drift").exists()
