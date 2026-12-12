"""Signed-in preference ranking with real run admission, SQLite checkpoints and SSE."""

import json
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from playmatch.main import create_app
from playmatch.models import RunRecord
from playmatch.run_queue import LeaseLost, RunQueue
from playmatch.runs import execute_claim

REFERENCE = "private-reference-id"
PRIVATE_TITLE = "Synthetic private reference"
PRIVATE_TOPIC = "参考专属主题"
PASSWORD = "synthetic-account-only"


@pytest.fixture
def api(settings, catalog):
    settings.run_execution_mode = "external"
    settings.retrieval_mode = "bm25"
    # Both candidates have equal BM25 scores. Only B shares a genre with a
    # reference game outside the retrieval set. Legacy liked themes cannot help.
    games = [
        {
            **catalog[0],
            "id": key,
            "steam_app_id": index,
            "title": title,
            "title_zh": title,
            "themes": [topic],
            "genres": [genre],
            "chinese_support": "unknown" if key == "b" else "verified",
            "description": "Synthetic fixture",
        }
        for index, (key, title, topic, genre) in enumerate(
            [
                ("a", "Alpha", "太空", "动作"),
                ("b", "Beta", "太空", "经营"),
                (REFERENCE, PRIVATE_TITLE, PRIVATE_TOPIC, "经营"),
            ],
            1,
        )
    ]
    with TestClient(create_app(settings, catalog=games)) as client:
        yield client


def sign_in(client, name, *, returning=False):
    action = "login" if returning else "register"
    response = client.post(
        f"/api/v1/auth/{action}",
        json={"email": f"{name}@example.com", "password": PASSWORD},
    )
    assert response.status_code == (200 if returning else 201)
    return response.json()["id"]


def feedback(client, kind, game_id=REFERENCE):
    assert (
        client.post("/api/v1/feedback", json={"game_id": game_id, "kind": kind}).status_code == 201
    )


def claim_run(client, **options):
    response = client.post(
        "/api/v1/runs",
        json={"query": "太空", **options},
        headers={"Idempotency-Key": str(uuid4())},
    )
    assert response.status_code == 202 and response.json()["access_token"] is None
    state = client.app.state
    claim = RunQueue(state.database, state.settings).claim()
    assert claim.run_id == response.json()["id"]
    return claim


def run(client, **options):
    claim = claim_run(client, **options)
    state = client.app.state
    execute_claim(state.database, state.settings, claim)
    response = client.get(f"/api/v1/runs/{claim.run_id}")
    assert response.status_code == 200 and response.json()["status"] == "completed"
    return response.json()


def ids(result):
    return [row["game"]["id"] for row in result["results"]]


def test_profile_is_opt_in_and_scoped_to_the_authenticated_owner(api):
    sign_in(api, "first")
    feedback(api, "like")
    default = run(api)
    assert ids(default) == ["a", "b"] and not default["intent"]["personalized"]
    first = run(api, personalize=True)
    assert ids(first) == ["b", "a"]
    assert first["intent"]["personalized"] and first["intent"]["reranker"] == "off"
    assert any("相近" in reason for reason in first["results"][0]["reasons"])
    assert first["results"][0]["score"] == round(default["results"][1]["score"] * 1.02, 6)
    assert ids(run(api, personalize=False)) == ["a", "b"]

    assert api.post("/api/v1/auth/logout").status_code == 204
    sign_in(api, "second")
    for suffix in ("", "/events"):
        assert api.get(f"/api/v1/runs/{first['id']}{suffix}").status_code == 404
    cold = run(api, personalize=True)
    assert ids(cold) == ["a", "b"] and not cold["intent"]["personalized"]
    feedback(api, "dislike")
    second = run(api, personalize=True)
    assert ids(second) == ["a", "b"] and second["intent"]["personalized"]
    assert any("降低" in reason for reason in second["results"][1]["reasons"])

    assert api.post("/api/v1/auth/logout").status_code == 204
    sign_in(api, "first", returning=True)
    assert ids(run(api, personalize=True)) == ["b", "a"]


def test_no_private_feedback_or_profile_in_runs_sse_or_persisted_checkpoints(api, monkeypatch):
    owner_id = sign_in(api, "private")
    feedback(api, "like")
    checkpoints = []
    save = RunQueue.checkpoint

    def capture(queue, claim, snapshot):
        save(queue, claim, snapshot)
        # Read persisted state before completion replaces it with the stage marker.
        with queue.database.sessions() as session:
            checkpoints.append(session.get(RunRecord, claim.run_id).agent_state)

    monkeypatch.setattr(RunQueue, "checkpoint", capture)
    result = run(api, personalize=True, rerank=True)
    assert ids(result) == ["b", "a"]
    assert result["intent"]["personalized"] and result["intent"]["reranker"] == "evidence_v1"
    assert [c["stage"] for c in checkpoints] == ["understand", "retrieve", "filter"]
    events = api.get(f"/api/v1/runs/{result['id']}/events")
    assert events.status_code == 200 and events.headers["cache-control"] == "no-store"
    data = [json.loads(line[6:]) for line in events.text.splitlines() if line.startswith("data: ")]
    assert [event["run"] for event in data if "run" in event] == [result]
    persisted = json.dumps([result, data, checkpoints], ensure_ascii=False)
    for secret in (
        owner_id,
        "private@example.com",
        PRIVATE_TOPIC,
        PRIVATE_TITLE,
        REFERENCE,
        '"feedback"',
        '"profile"',
    ):
        assert secret not in persisted


@pytest.mark.parametrize("kind", ["owned", "exclude"])
def test_even_a_liked_game_must_pass_hard_filters(api, kind):
    sign_in(api, "filtered")
    feedback(api, "like", "b")
    feedback(api, kind, "b")
    result = run(api, personalize=True, rerank=True)
    assert ids(result) == ["a"] and result["intent"]["rerank_pool_size"] == 1
    assert any("已拥有或明确排除" in warning for warning in result["warnings"])


def test_a_like_cannot_supply_missing_language_evidence(api):
    sign_in(api, "language")
    feedback(api, "like", "b")
    result = run(api, query="太空游戏，必须中文", personalize=True, rerank=True)
    assert ids(result) == ["a"] and result["intent"]["rerank_pool_size"] == 1
    assert any("中文支持尚未核验" in warning for warning in result["warnings"])


def test_changed_feedback_invalidates_a_filter_checkpoint_before_retry(api, monkeypatch):
    sign_in(api, "retry")
    feedback(api, "like")
    claim = claim_run(api, personalize=True)
    state = api.app.state
    queue = RunQueue(state.database, state.settings)
    save = RunQueue.checkpoint

    def interrupt_after_filter(worker_queue, active, snapshot):
        save(worker_queue, active, snapshot)
        if snapshot["stage"] == "filter":
            raise LeaseLost("Simulated interruption after checkpoint")

    with monkeypatch.context() as patch:
        patch.setattr(RunQueue, "checkpoint", interrupt_after_filter)
        execute_claim(state.database, state.settings, claim)
    queue.abandon(claim)
    with state.database.sessions() as session, session.begin():
        row = session.get(RunRecord, claim.run_id)
        assert row.agent_state["state"]["candidates"][0]["game"]["id"] == "b"
        row.available_at = 0  # Skip the retry delay without changing the resume context.
    feedback(api, "dislike")
    replacement = queue.claim()
    assert replacement.run_id == claim.run_id and replacement.attempt == 2
    execute_claim(state.database, state.settings, replacement)
    result = api.get(f"/api/v1/runs/{claim.run_id}").json()
    assert result["status"] == "completed" and ids(result) == ["a", "b"]
    assert any("降低" in reason for reason in result["results"][1]["reasons"])
