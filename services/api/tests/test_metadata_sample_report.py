"""Offline verification of a real SQLite review with synthetic Store evidence."""

import asyncio
import json
import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import httpx
import pytest
from playmatch.catalog_import import digest
from playmatch.metadata_review import apply_review, preview
from playmatch.review_bundle import ReviewError, make_candidate, read_json
from playmatch.review_collection import collect_batch
from playmatch.sample_catalog import prepare_sample
from playmatch.sample_report import build_report

FEATURED = 4100000001
CURATED = 620
IDS = [FEATURED, CURATED]
DESCRIPTION = "Synthetic description excluded from the public report"


@pytest.fixture
def sample(tmp_path):
    path = tmp_path / "sample"
    fixture = tmp_path / "featured.json"
    fixture.write_text(
        json.dumps(
            {
                "status": 1,
                "featured_win": [{"id": FEATURED, "type": 0, "name": "Synthetic Observatory"}],
            }
        )
    )
    prepare_sample(path, IDS, fixture=fixture)
    return path


def reviewed(sample, key="initial", *, apply=True):
    responses = {}
    for appid in IDS:
        data = {
            "steam_appid": appid,
            "type": "game",
            "name": "Synthetic Observatory",
            "short_description": f"{DESCRIPTION} {key}",
            "platforms": {"windows": True},
        }
        if appid == FEATURED:
            data.update(
                genres=[{"description": "Action"}], supported_languages="Simplified Chinese"
            )
        responses[str(appid)] = {"success": True, "data": data}
    attempts = []
    items, observations = asyncio.run(
        collect_batch(IDS, fixture={"steam_store": responses}, attempts=attempts)
    )
    candidate = make_candidate(
        items, observations, mode="synthetic", provider="steam_store", attempts=attempts
    )
    url = f"sqlite:///{sample}/sample.db"
    review = preview(url, candidate, key=key)
    if apply:
        apply_review(url, review, key=key, confirm_sha256=review["sha256"])
    return review


def files(path):
    return {f.name: (f.stat().st_mtime_ns, f.read_bytes()) for f in path.iterdir()}


def test_report_checks_committed_rows_offline_without_writing(sample, monkeypatch):
    review = reviewed(sample)
    before = files(sample)

    def deny(*_args, **_kwargs):
        pytest.fail("Verification cannot contact providers")

    monkeypatch.setattr(httpx.Client, "send", deny)
    monkeypatch.setattr(httpx.AsyncClient, "send", deny)
    report = build_report(sample, review)
    assert files(sample) == before
    assert report["mode"] == "synthetic" and report["official_sync"] is False
    assert report["review_sha256"] == review["sha256"]
    assert report["input_count"] == 2
    assert report["catalog"] == {
        "inserted": 1,
        "preserved": 1,
        "updated": 0,
        "unchanged": 0,
        "rejected": 0,
    }
    steam = report["providers"]["steam_store"]
    assert steam["requests"] == steam["accepted"] == 2
    assert steam["fields"] == {
        "description": 2,
        "platforms": 2,
        "genres": 1,
        "themes": 1,
        "chinese_support": 1,
        "coop": 0,
        "horror": 0,
    }
    assert {i["appid"]: (i["action"], i["identity_source"]) for i in report["items"]} == {
        FEATURED: ("inserted", "steam_store_featured"),
        CURATED: ("preserved", "curated_release"),
    }
    assert DESCRIPTION not in json.dumps(report)


def test_preview_alone_cannot_be_verified_as_a_committed_review(sample):
    review = reviewed(sample, apply=False)
    before = files(sample)
    with pytest.raises(ReviewError):
        build_report(sample, review)
    assert files(sample) == before


def test_only_latest_matching_review_is_verifiable_after_refresh(sample):
    initial = reviewed(sample)
    refreshed = reviewed(sample, "refresh")
    report = build_report(sample, refreshed)
    assert report["catalog"]["updated"] == 1 and report["catalog"]["preserved"] == 1
    with pytest.raises(ReviewError):
        build_report(sample, initial)


def test_unchanged_approval_still_binds_previous_expiry(sample):
    initial = reviewed(sample)
    url = f"sqlite:///{sample}/sample.db"
    unchanged = preview(url, initial["candidate"], key="no-change")
    apply_review(url, unchanged, key="no-change", confirm_sha256=unchanged["sha256"])
    assert build_report(sample, unchanged)["catalog"]["unchanged"] == 1
    with closing(sqlite3.connect(sample / "sample.db")) as conn, conn:
        result = conn.execute(
            "UPDATE games SET metadata_valid_until=metadata_valid_until+60 WHERE id=?",
            (f"steam-{FEATURED}",),
        )
        assert result.rowcount == 1
    with pytest.raises(ReviewError):
        build_report(sample, unchanged)


@pytest.mark.parametrize("change", ["body", "digest", "plan", "candidate"])
def test_review_and_candidate_must_match_the_exact_receipt(sample, change):
    review = reviewed(sample)
    if change == "body":
        review["candidate"]["items"][0]["payload"]["description"] = "edited"
    elif change == "digest":
        review["sha256"] = "0" * 64
    else:
        if change == "plan":
            review["plan"][0]["action"] = "updated"
        else:
            candidate = review["candidate"]
            candidate["http_attempts"][0]["body_sha256"] = "a" * 64
            candidate["sha256"] = digest({k: v for k, v in candidate.items() if k != "sha256"})
        review["sha256"] = digest({k: v for k, v in review.items() if k != "sha256"})
    with pytest.raises(ReviewError):
        build_report(sample, review)


@pytest.mark.parametrize(
    "change",
    [
        "mixed-mode",
        "bool-schema",
        "featured-sha",
        "timestamp",
        "target",
        "source",
        "hash",
        "missing",
    ],
)
def test_sample_identity_evidence_must_match_approval(sample, change):
    review = reviewed(sample)
    file = sample / "identities.json"
    identity = read_json(file)
    if change == "mixed-mode":
        identity["mode"] = "live"
        identity["requests"] = 1
        identity["response"]["status_code"] = 200
    elif change == "bool-schema":
        identity["schema_version"] = True
    elif change == "featured-sha":
        identity["response"]["sha256"] = "b" * 64
    elif change == "timestamp":
        identity["response"]["observed_at"] = identity["created_at"]
    elif change == "target":
        identity["target_id"] = "0" * 32
    elif change == "source":
        identity["items"][0]["source"] = "curated_release"
    elif change == "hash":
        identity["items"][0]["source_hash"] = "f" * 64
    else:
        identity["items"].pop()
    file.write_text(json.dumps(identity))
    with pytest.raises(ReviewError):
        build_report(sample, review)


@pytest.mark.parametrize(
    "statement",
    [
        "INSERT INTO games(id,title,payload) SELECT 'legacy',title,payload FROM games WHERE id='steam-4100000001'",
        "UPDATE metadata_review_receipts SET report=json_set(report, '$.inserted', 2)",
        "UPDATE steam_directory_apps SET name='Renamed'",
        "UPDATE games SET title='Other' WHERE id='steam-4100000001'",
        "UPDATE games SET payload=json_set(payload, '$.description', 'Other') WHERE id='steam-4100000001'",
        "UPDATE games SET payload=json_set(payload, '$.description', 'Edited') WHERE id='steam-620'",
        "UPDATE games SET metadata_valid_until=0 WHERE id='steam-4100000001'",
        "UPDATE games SET recommendation_blocked=1 WHERE id='steam-4100000001'",
        "UPDATE games SET metadata_origin='manual' WHERE id='steam-4100000001'",
        "UPDATE catalog_sources SET content_hash='different'",
        "DELETE FROM catalog_sources",
        "UPDATE game_search_terms SET weight=weight+1 WHERE game_id='steam-4100000001'",
        "DELETE FROM game_search_terms WHERE game_id='steam-620'",
    ],
    ids=[
        "duplicate-appid",
        "receipt",
        "identity",
        "title",
        "payload",
        "curated",
        "expiry",
        "blocked",
        "ownership",
        "source-hash",
        "missing-source",
        "postings",
        "curated-postings",
    ],
)
def test_stored_catalog_drift_invalidates_report(sample, statement):
    review = reviewed(sample)
    with closing(sqlite3.connect(sample / "sample.db")) as conn, conn:
        assert conn.execute(statement).rowcount > 0
    before = files(sample)
    with pytest.raises(ReviewError):
        build_report(sample, review)
    assert files(sample) == before


def test_verification_cli_publishes_only_after_approval_and_never_overwrites(sample, tmp_path):
    review = reviewed(sample, apply=False)
    review_path = tmp_path / "review.json"
    review_path.write_text(json.dumps(review))
    report = tmp_path / "report.json"
    script = Path(__file__).resolve().parents[3] / "scripts/verify_metadata_sample.py"

    def run():
        result = subprocess.run(
            [
                sys.executable,
                str(script),
                "--sample-dir",
                str(sample),
                "--review",
                str(review_path),
                "--output",
                str(report),
            ],
            env={**os.environ, "DATABASE_URL": "sqlite:///ignored.db"},
            cwd=tmp_path,
            capture_output=True,
            text=True,
            timeout=15,
        )
        assert not (tmp_path / "ignored.db").exists()
        assert DESCRIPTION not in result.stdout + result.stderr
        assert "Traceback" not in result.stderr
        return result.returncode

    assert run() == 2 and not report.exists()
    apply_review(
        f"sqlite:///{sample}/sample.db", review, key=review["key"], confirm_sha256=review["sha256"]
    )
    normal_path = report
    report = sample / "sample.db-wal"
    assert run() == 2 and not report.exists()
    report = normal_path
    assert run() == 0
    assert read_json(report)["review_sha256"] == review["sha256"]
    snapshot = report.read_bytes()
    assert run() == 2
    assert report.read_bytes() == snapshot


def test_rejected_record_cannot_silently_appear_after_review(sample):
    attempts = []
    items, counts = asyncio.run(
        collect_batch(
            IDS,
            fixture={
                "steam_store": {
                    str(FEATURED): {"success": False},
                    str(CURATED): {
                        "success": True,
                        "data": {
                            "steam_appid": CURATED,
                            "type": "game",
                            "name": "Test",
                            "short_description": DESCRIPTION,
                            "platforms": {"windows": True},
                        },
                    },
                }
            },
            attempts=attempts,
        )
    )
    candidate = make_candidate(
        items, counts, mode="synthetic", provider="steam_store", attempts=attempts
    )
    url = f"sqlite:///{sample}/sample.db"
    review = preview(url, candidate, key="skipped")
    apply_review(url, review, key="skipped", confirm_sha256=review["sha256"])
    assert build_report(sample, review)["catalog"]["rejected"] == 1
    reviewed(sample, "later")
    with pytest.raises(ReviewError):
        build_report(sample, review)
