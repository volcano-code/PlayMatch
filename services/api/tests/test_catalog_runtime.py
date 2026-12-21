"""P5 artifact integrity, actual SQL counts, and in-place upgrades."""

import hashlib
import json
from copy import deepcopy
from shutil import copyfile

import pytest
from playmatch.candidate_search import shortlist
from playmatch.catalog_runtime import PUBLISHED, SNAPSHOT, load_runtime_catalog, seed_catalog
from playmatch.catalog_search import coverage_sql, metadata_page
from playmatch.catalog_seed import DATA, catalog_coverage, load_release
from playmatch.models import GameRecord, SearchRevision
from playmatch.schemas import Game
from playmatch.workflow import rule_intent


def test_release_identity_and_field_provenance():
    games = load_runtime_catalog()
    by_id = {row["steam_app_id"]: row for row in games}
    assert len(games) == len(by_id) == len({r["title"].casefold() for r in games}) == 500
    assert {1366800, 431960, 221380}.isdisjoint(by_id)
    for legacy in load_release():
        entry = by_id[legacy["steam_app_id"]]
        for key in ("title", "title_zh", "id", "store_url", "description", "horror"):
            assert entry[key] == legacy[key]
        assert all(item in entry["evidence"] for item in legacy["evidence"])
    for appid, row in by_id.items():
        assert row["id"] == f"steam-{appid}"
        assert row["store_url"] == f"https://store.steampowered.com/app/{appid}/"
        assert row["estimated_hours"] is None
        assert row["details"]["release_date"] <= PUBLISHED[:10]
        assert row["details"]["publishers"] and row["details"]["developers"]
        assert any(
            e["field"] == "catalog_snapshot"
            and e["url"] == SNAPSHOT
            and e["observed_at"] == PUBLISHED
            for e in row["evidence"]
        )
    assert by_id[620]["details"]["party_sizes"] == {"online": [2], "local": [2]}
    assert by_id[1623730]["details"]["party_sizes"] == {"online": [2, 4]}
    assert by_id[730]["coop"] == "unknown"
    assert by_id[1055540]["chinese_support"] == "unknown"
    assert by_id[739630]["horror"] == "unknown"


@pytest.mark.parametrize(
    "change", ["checksum", "count", "duplicate", "identity", "unexpected", "orphan", "double"]
)
def test_bad_artifacts_rejected_even_before_database_write(tmp_path, change):
    for source in DATA.glob("*.json"):
        if source.name.startswith(("catalog", "party-sizes", "aliases")):
            copyfile(source, tmp_path / source.name)
    manifest = tmp_path / "catalog-p5-release.json"
    meta = json.loads(manifest.read_bytes())
    name = "party-sizes-v1.json" if change in {"orphan", "double"} else "catalog-p5.json"
    path = tmp_path / name
    part = meta["files"][name]
    entries = json.loads(path.read_bytes())
    if change == "checksum":
        part["sha256"] = "0" * 64
    elif change == "count":
        part["count"] += 1
    else:
        if change == "duplicate":
            entries[-1] = entries[0]
        elif change == "identity":
            entries[0]["app_id"] = 999999999
        elif change == "unexpected":
            entries[-1]["price"] = 10
        elif change == "orphan":
            entries[0]["steam_app_id"] = 1
        else:
            entries[-1] = entries[0]
        path.write_text(json.dumps(entries))
        part["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    manifest.write_text(json.dumps(meta))
    with pytest.raises(ValueError):
        load_runtime_catalog(tmp_path)


@pytest.mark.parametrize(
    "change", ["evidence", "date", "boolean", "gap", "repeat", "none", "orphan", "mode", "source"]
)
def test_supported_sizes_require_mode_and_separate_dated_evidence(change):
    row = next(r for r in load_runtime_catalog() if r["steam_app_id"] == 620)
    sizes = row["details"]["party_sizes"]
    source = next(e for e in row["evidence"] if e["field"] == "players_local")
    if change == "evidence":
        row["evidence"].remove(source)
    elif change == "date":
        source["observed_at"] = "2026-01-01"
    elif change == "boolean":
        sizes["local"] = [True]
    elif change == "gap":
        sizes["online"] = [2, 65]
    elif change == "repeat":
        sizes["local"] = [2, 2]
    elif change == "none":
        row["coop"] = "none"
    elif change == "orphan":
        del sizes["local"]
    elif change == "mode":
        row["details"]["play_modes"].remove("local")
    else:
        source["url"] = "http://example.invalid"
    with pytest.raises(ValueError):
        Game.model_validate(row)


def test_runtime_coverage_search_and_no_reindex_on_restart(review_db):
    with review_db.sessions() as session, session.begin():
        seed_catalog(session, None)
    with review_db.sessions() as session, session.begin():
        stats = coverage_sql(session)
        for field, count in catalog_coverage(load_runtime_catalog()).items():
            if field != "notes":
                assert stats[field] == count
        assert stats["total_games"] == stats["source_linked_games"] == 500
        assert stats["single_player_verified"] == 438
        assert stats["online_coop_verified"] == 182
        assert stats["local_coop_verified"] == 42
        assert stats["party_size_verified"] == 15
        assert stats["chinese_interface_verified"] == 498
        assert stats["with_aliases"] == 384
        for query in ("Game Science", "黑神话悟空", "Black Myth"):
            assert 2358720 in {
                item["steam_app_id"] for item in metadata_page(session, q=query)["items"]
            }
        for query, mode, size, expected in [
            ("四人联机", "online", 4, 10),
            ("本地双人", "local", 2, 5),
            ("7 人在线合作", "online", 7, 2),
            ("九人合作", "online", 9, 1),
            ("72人合作", "online", 72, 0),
        ]:
            intent = rule_intent({"query": query, "country": "CN"})
            rows, scope = shortlist(session, intent, query, [], 32)
            assert scope["candidate_source"] == "sql_postings"
            assert len(rows) == expected, query
            assert all(size in r["details"]["party_sizes"][mode] for r in rows)
        revision = session.get(SearchRevision, 1).revision
        seed_catalog(session, None)
    with review_db.sessions() as session:
        assert session.get(SearchRevision, 1).revision == revision


def test_upgrade_only_replaces_unchanged_manual_seed(review_db):
    old = load_release()
    with review_db.sessions() as session, session.begin():
        seed_catalog(session, old)
    with review_db.sessions() as session, session.begin():
        edited, blocked, managed, expired, unchanged = [
            session.get(GameRecord, entry["id"]) for entry in old[:5]
        ]
        revised = dict(deepcopy(edited.payload), description="保留人工校订")
        edited.payload = revised
        blocked.recommendation_blocked = True
        managed.metadata_origin = "provider"
        expired.metadata_valid_until = 1.0
        ids = [row.id for row in (edited, blocked, managed, expired, unchanged)]
    with review_db.sessions() as session, session.begin():
        seed_catalog(session, None)
    with review_db.sessions() as session:
        records = [session.get(GameRecord, key) for key in ids]
        assert records[0].payload == revised
        assert records[1].recommendation_blocked
        assert records[2].metadata_origin == "provider"
        assert records[3].metadata_valid_until == 1.0
        assert all("details" not in row.payload for row in records[:4])
        assert records[4].payload["details"]
        assert coverage_sql(session)["total_games"] == 500


def test_explicit_file_skips_expansion(monkeypatch, review_db):
    monkeypatch.setenv("PLAYMATCH_CATALOG_PATH", str(DATA / "catalog.json"))
    with review_db.sessions() as session, session.begin():
        seed_catalog(session, None)
    with review_db.sessions() as session:
        assert coverage_sql(session)["total_games"] == 24
