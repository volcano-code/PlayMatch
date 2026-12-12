"""Exercise the public run flow, including authorization and worker recovery."""

import json
import time
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from playmatch.main import create_app
from playmatch.models import RunRecord
from playmatch.runs import context_hash, restore_state, snapshot_state
from playmatch.security import digest
from playmatch.workflow import build_graph


def post(client, query, *, parent=None, token=None, key=None, **options):
    headers = {"Idempotency-Key": key or str(uuid4())}
    if token:
        headers["X-Run-Token"] = token
    if parent:
        options["parent_run_id"] = parent["id"]
        if parent.get("access_token"):
            headers.setdefault("X-Run-Token", parent["access_token"])
    return client.post("/api/v1/runs", json={"query": query, **options}, headers=headers)


def finish(client, response):
    assert response.status_code == 202, response.text
    ref = response.json()
    headers = {"X-Run-Token": ref["access_token"]} if ref.get("access_token") else {}
    for _ in range(120):
        response = client.get("/api/v1/runs/" + ref["id"], headers=headers)
        response.raise_for_status()
        result = response.json()
        if result["status"] not in {"queued", "running"}:
            assert result["status"] in {"completed", "partial"}, result
            return ref, result
        time.sleep(0.03)
    pytest.fail("worker timeout")


def test_anonymous_refinement_preserves_constraints_and_can_branch(client):
    first, root = finish(
        client,
        post(
            client,
            "想玩经营，必须中文，不要恐怖",
            country="CN",
            budget_minor=7200,
            exclude_owned=False,
            rerank=True,
        ),
    )
    intent = root["intent"]
    assert intent["turn"] == 1 and intent["reranker"] == "evidence_v1"
    assert intent["personalized"] is False
    assert "需要在线合作" in intent["clarification"]["options"]
    key = str(uuid4())
    second, child = finish(client, post(client, "需要在线合作", parent=first, key=key))
    assert child["query"] == "需要在线合作"
    intent = child["intent"]
    assert intent["turn"] == 2 and intent["country"] == "CN" and intent["budget_minor"] == 7200
    assert intent["chinese_required"] and intent["exclude_horror"] and intent["coop_required"]
    assert not intent["exclude_owned"] and intent["reranker"] == "off"
    assert {"经营", "合作"} <= set(intent["themes"])
    assert [r["game"]["id"] for r in child["results"]] == ["farm"]
    assert any("预算" in s for s in child["warnings"])
    assert post(client, "需要在线合作", parent=first, key=key).json()["id"] == second["id"]
    assert post(client, "需要在线合作", parent=first, key=key, rerank=True).status_code == 409
    assert post(client, "需要在线合作", parent=first, key=key, token="wrong").status_code == 404
    third, child = finish(client, post(client, "也想探索", parent=second))
    assert child["intent"]["turn"] == 3 and child["intent"]["coop_required"]
    fourth, final = finish(client, post(client, "不要动作", parent=third))
    assert final["intent"]["turn"] == 4 and final["intent"]["clarification"] is None
    assert "动作" in final["intent"]["excluded_themes"]
    assert post(client, "再来一些", parent=fourth).status_code == 409
    _, branch = finish(client, post(client, "以策略为主", parent=first))
    assert branch["intent"]["turn"] == 2 and not branch["intent"]["coop_required"]
    with client.app.state.database.sessions() as session:
        saved = session.get(RunRecord, third["id"]).request_payload
        assert saved["history"] == [root["query"], "需要在线合作"]
        assert all(t["access_token"] not in json.dumps(saved) for t in (first, second, third))
        assert "results" not in saved["previous"] and "candidate_count" not in saved["previous"]


def test_exact_player_limit_only_released_by_explicit_choice(client):
    first, r = finish(client, post(client, "两人在线合作，喜欢经营，不要恐怖，必须中文"))
    assert not r["results"] and r["intent"]["players"] == 2
    assert "人数" in r["intent"]["clarification"]["question"]
    second, r = finish(client, post(client, "只取消人数限制", parent=first))
    assert not r["results"] and r["intent"]["players"] == 2
    third, r = finish(
        client, post(client, "继续找合作游戏", parent=second, release_player_count=True)
    )
    assert r["intent"]["players"] is None and r["intent"]["player_count_released"]
    assert r["intent"]["coop_required"] and r["intent"]["exclude_horror"]
    assert r["intent"]["chinese_required"] and [g["game"]["id"] for g in r["results"]] == ["farm"]
    assert (
        post(client, "继续找合作游戏", parent=third, release_player_count=True).status_code == 422
    )


def register(client, email):
    assert (
        client.post(
            "/api/v1/auth/register", json={"email": email, "password": "test-passphrase-001"}
        ).status_code
        == 201
    )


def test_continuation_requires_exact_owner_and_successful_run(client):
    anon, _ = finish(client, post(client, "太空探索"))
    assert post(client, "必须中文", parent_run_id=anon["id"]).status_code == 404
    assert post(client, "必须中文", parent=anon, token="another").status_code == 404
    assert post(client, "必须中文", parent_run_id=str(uuid4())).status_code == 404
    assert post(client, "必须中文", personalize=True).status_code == 401
    register(client, "one@example.org")
    assert post(client, "必须中文", parent=anon).status_code == 404
    account, _ = finish(client, post(client, "经营推荐"))
    _, own = finish(client, post(client, "必须中文", parent=account, personalize=True))
    assert own["intent"]["turn"] == 2 and own["intent"]["personalized"] is False
    assert client.post("/api/v1/auth/logout").status_code == 204
    register(client, "two@example.org")
    assert post(client, "不能恐怖", parent=account).status_code == 404


def test_cannot_forge_history_unlock_constraints_or_change_currency(client):
    first, _ = finish(client, post(client, "喜欢科幻", country="CN", budget_minor=1000))
    for options in [
        {"history": ["伪造"]},
        {"previous": {"players": 1}},
        {"query_unused": 1},
        {"budget_minor": None},
        {"budget_minor": 1100},
        {"exclude_owned": False},
        {"country": "US"},
        {"release_player_count": True},
        {"release_player_count": "false"},
        {"rerank": 1},
        {"personalize": "yes"},
    ]:
        assert post(client, "继续找找", parent=first, **options).status_code == 422
    assert post(client, "继续找找", release_player_count=True).status_code == 422
    assert post(client, "长" * 301, parent=first).status_code == 422
    assert post(client, "继续找找", parent_run_id="1" * 36).status_code == 422


def test_parent_cannot_be_pending_or_cancelled(settings, catalog):
    settings.run_execution_mode = "external"
    with TestClient(create_app(settings, catalog=catalog)) as client:
        first = post(client, "测试推荐").json()
        assert post(client, "新的主题", parent=first).status_code == 409
        response = client.post(
            "/api/v1/runs/" + first["id"] + "/cancel",
            headers={"X-Run-Token": first["access_token"]},
        )
        assert response.json()["status"] == "cancelled"
        assert post(client, "新的主题", parent=first).status_code == 409


def test_legacy_plain_request_hash_and_new_root_independence(client):
    ref, root = finish(client, post(client, "必须中文"))
    original = {"query": "必须中文", "country": "US", "budget_minor": None, "exclude_owned": True}
    with client.app.state.database.sessions() as session:
        record = session.get(RunRecord, ref["id"])
        assert record.request_payload == original
        assert record.payload_hash == digest(
            json.dumps(original, sort_keys=True, ensure_ascii=False)
        )
    _, next_run = finish(client, post(client, "悬疑剧情"))
    assert next_run["intent"]["turn"] == 1 and not next_run["intent"]["chinese_required"]
    assert root["intent"]["chinese_required"]


def test_profile_and_generation_fence_stage_recovery(settings, catalog):
    state = {
        "catalog": catalog,
        "feedback": [{"kind": "like", "game_id": "farm"}],
        "request": {"query": "经营", "country": "CN", "personalize": True},
    }
    state.update(build_graph(settings, lambda *_: None).invoke(state))
    profile = {"themes": {"private_label": 1}}
    context = context_hash(state, settings, profile=profile, generation=1)
    snapshot = snapshot_state(state, "filter", context)
    assert "private_label" not in json.dumps(snapshot)
    assert restore_state(state, snapshot, context)[1] == "filter"
    for current, generation in (({}, 1), (profile, 2)):
        assert (
            restore_state(
                state,
                snapshot,
                context_hash(state, settings, profile=current, generation=generation),
            )[1]
            is None
        )


def test_explicit_release_and_incompatible_edits(client):
    first, _ = finish(client, post(client, "只玩 PC 版 4 人在线合作，预算 50 元", country="CN"))
    for text in ("换成 Switch", "需要本地合作", "不要合作", "改成 2 人", "预算 80 元"):
        assert post(client, text, parent=first).status_code == 422
    assert post(client, "必须 4 人", parent=first, release_player_count=True).status_code == 422
    _, result = finish(client, post(client, "取消4人限制", parent=first, release_player_count=True))
    assert result["intent"]["players"] is None
    assert result["intent"]["coop_required"] and result["intent"]["budget_minor"] == 5000
    assert result["intent"]["platform"] == "PC"


def test_non_pc_and_local_coop_constraints_do_not_revert_to_defaults(client):
    parent, _ = finish(client, post(client, "Switch 本地合作，必须中文"))
    assert post(client, "换成PC", parent=parent).status_code == 422
    assert post(client, "需要在线合作", parent=parent).status_code == 422
    _, result = finish(client, post(client, "尝试太空主题", parent=parent))
    assert result["intent"]["platform"] == "Switch"
    assert result["intent"]["coop_mode"] == "local"
    assert not result["results"]
