"""Offline P3 workflow tests. Only synthetic fixtures, never an evaluation set."""

import json
import os
import socket
import sys
from pathlib import Path

import pytest
from playmatch.retrieval import EmbeddingUnavailable, document

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from scripts import p3_runner as runner  # noqa: E402


@pytest.fixture
def games(catalog):
    return [
        {
            **catalog[0],
            "id": f"archive-{i:02d}",
            "title": f"Archive{i:02d}",
            "title_zh": f"合成档案{i:02d}",
            "description": "ledger",
            "themes": [],
            "steam_app_id": 10100 + i,
        }
        for i in range(36)
    ]


class SyntheticEncoder:
    def __init__(self, directory):
        self.documents = []
        self.queries = []

    def encode_documents(self, texts, timeout):
        self.documents.extend(texts)
        return [[1, 0] if text.startswith("Archive35 ") else [0, 1] for text in texts]

    def encode(self, texts, timeout):
        self.queries.extend(texts)
        return [[1, 0]]


def test_offline_bm25_real_feedback_and_isolation(games, monkeypatch, tmp_path):
    existing = tmp_path / "protected.sqlite"
    existing.write_bytes(b"unchanged")
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{existing}")
    monkeypatch.setenv("LLM_API_KEY", "fixture-only")
    monkeypatch.setenv("LLM_MODEL", "unavailable")
    monkeypatch.setenv("LANGSMITH_TRACING", "true")
    monkeypatch.setenv("SEMANTIC_MIN_SCORE", "invalid")
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text("EMBEDDING_TIMEOUT_SECONDS=invalid")
    workflow = runner._workflow
    targets = set()

    def inspect(db, settings, meter, request, feedback):
        assert not settings.llm_enabled and not settings.llm_api_key
        assert os.environ["LANGSMITH_TRACING"] == "false"
        assert db.engine.name == "sqlite" and db.engine.url.database != str(existing)
        targets.add(Path(db.engine.url.database))
        assert request["country"] == "CN" and request["budget_minor"] is None
        assert set(request) == {"query", "country", "budget_minor", "exclude_owned", "rerank"}
        return workflow(db, settings, meter, request, feedback)

    monkeypatch.setattr(runner, "_workflow", inspect)
    cases = [
        {"id": "a", "query": "ledger"},
        {
            "id": "b",
            "query": "ledger",
            "forbidden_ids": ["archive-00"],
            "family": "fixture",
            "split": "ignored",
            "kind": "ignored",
            "country": "US",
            "budget_minor": 1,
            "history": ["fictional"],
            "personalize": True,
            "relevant_ids": ["archive-33"],
        },
        {"id": "c", "query": "unrelatedterm"},
    ]
    result = runner.run(cases, games, repeats=2, warmups=1)
    assert existing.read_bytes() == b"unchanged"
    assert len(targets) == 1 and not targets.pop().exists()
    assert os.environ["LANGSMITH_TRACING"] == "true" and os.environ["LLM_API_KEY"] == "fixture-only"
    assert set(result["rankings"]) == {
        "full_bm25",
        "full_bm25_rerank",
        "bounded_bm25",
        "bounded_bm25_rerank",
    }
    assert set(result["measurements"]["arms"]) == set(result["rankings"])
    for ids in result["rankings"].values():
        assert ids["a"] == [g["id"] for g in games[:5]]
        assert ids["b"] == [g["id"] for g in games[1:6]]
        assert ids["c"] == []
    metrics = result["measurements"]
    assert metrics["case_count"] == 3 and metrics["repeats"] == 2 and metrics["warmups"] == 1
    assert metrics["model"] is metrics["index"] is None
    assert metrics["api_cost_usd"] == 0 and metrics["network"] == "blocked"
    assert metrics["cpu_cost_usd"] is metrics["electricity_cost_usd"] is None
    for name, arm in metrics["arms"].items():
        assert arm["candidate_limit"] == (256 if name.startswith("full") else 32)
        assert arm["samples"] == arm["measured"]["workflow_calls"] == 6
        assert arm["warmup"]["workflow_calls"] == 3
        assert arm["measured"]["query_embeddings"] == arm["warmup"]["query_embeddings"] == 0
        ms = arm["latency_ms"]
        assert 0 <= ms["p50"] <= ms["p95"] == ms["max"]
    assert "fixture-only" not in json.dumps(result, allow_nan=False)


def test_all_eight_arms_actual_encoding_counts_and_skipped_hard_filters(games, monkeypatch):
    encoder = SyntheticEncoder(None)
    monkeypatch.setattr(runner, "LocalEncoder", lambda _: encoder)
    cases = [{"id": "a", "query": "铜勺"}, {"id": "b", "query": "7 players"}]
    report = runner.run(cases, games, model_dir=Path("synthetic"), repeats=2, warmups=1)
    metrics = report["measurements"]
    assert len(report["rankings"]) == len(metrics["arms"]) == 8
    index = metrics["index"]
    assert index["document_count"] == index["document_embeddings"] == len(encoder.documents) == 36
    assert index["document_characters"] == sum(len(document(g)) for g in games)
    assert index["dimensions"] == 2 and index["build_ms"] >= 0
    assert metrics["model"]["min_score"] == 0.65
    assert len(encoder.queries) == 18
    for name, ids in report["rankings"].items():
        semantic = "indexed_hybrid" in name
        assert ids["a"] == (["archive-35"] if semantic else [])
        assert ids["b"] == []
        stats = metrics["arms"][name]
        expected = cases if name.startswith("full") else cases[:1]
        for phase, n in [("warmup", 1), ("measured", 2)]:
            count = len(expected) * n if semantic else 0
            raw = sum(len(case["query"]) for case in expected) * n if semantic else 0
            assert stats[phase] == {
                "workflow_calls": 2 * n,
                "query_embeddings": count,
                "query_payload_characters": raw,
                "query_characters": raw + count * len(runner.QUERY_PREFIX),
            }


def test_nearest_rank_uses_all_observations_without_interpolation():
    assert runner._latency_ms([i * 1_000_000 for i in range(20, 0, -1)]) == {
        "mean": 10.5,
        "p50": 10,
        "p95": 19,
        "max": 20,
    }


def test_silent_model_fallback_fails_the_experiment(games, monkeypatch):
    monkeypatch.setattr(runner, "LocalEncoder", SyntheticEncoder)

    def unavailable(*args, **kwargs):
        raise EmbeddingUnavailable("synthetic failure")

    monkeypatch.setattr(runner, "search_index", unavailable)
    with pytest.raises(RuntimeError, match="fallback"):
        runner.run([{"id": "x", "query": "ledger"}], games, model_dir=Path("synthetic"))


def test_warmup_and_repeat_rankings_must_match(games, monkeypatch):
    workflow = runner._workflow
    calls = 0

    def unpredictable(*args):
        nonlocal calls
        output = workflow(*args)
        calls += 1
        if calls == 2:
            output["results"].reverse()
        return output

    monkeypatch.setattr(runner, "_workflow", unpredictable)
    with pytest.raises(RuntimeError, match="Non-deterministic"):
        runner.run([{"id": "same", "query": "ledger"}], games, warmups=1)


def test_network_block_and_restoration_even_on_failure(games, monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", lambda *_: pytest.fail("network lookup escaped"))
    previous = socket.getaddrinfo
    monkeypatch.setattr(runner, "_workflow", lambda *_: socket.getaddrinfo("example.invalid", 443))
    with pytest.raises(RuntimeError, match="Network access forbidden"):
        runner.run([{"id": "x", "query": "ledger"}], games)
    assert socket.getaddrinfo is previous


@pytest.mark.parametrize("kwargs", [{"repeats": True}, {"repeats": 0}, {"warmups": -1}])
def test_invalid_repetition_counts(games, kwargs):
    with pytest.raises(ValueError, match="repeats"):
        runner.run([{"id": "x", "query": "ledger"}], games, **kwargs)


def test_no_empty_or_ambiguous_experiments(games):
    case = {"id": "x", "query": "ledger"}
    for invalid in ([], [case, case]):
        with pytest.raises(ValueError, match="cases"):
            runner.run(invalid, games)
    with pytest.raises(ValueError, match="games"):
        runner.run([case], games[:32])
