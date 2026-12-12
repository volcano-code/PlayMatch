"""Synthetic Steam Store responses only. All SQLite files are private to the test."""

import asyncio
import hashlib
import json
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from playmatch import sample_catalog
from playmatch.catalog_import import digest
from playmatch.catalog_seed import load_release
from playmatch.metadata_enrichment import source_hash
from playmatch.metadata_review import apply_review, preview
from playmatch.models import (
    EnrichmentJob,
    GameRecord,
    SteamDirectoryApp,
    SteamSyncReceipt,
    SteamSyncState,
)
from playmatch.review_bundle import make_candidate, read_json
from playmatch.review_collection import collect_batch
from playmatch.review_database import catalog_session
from playmatch.sample_catalog import SampleError, prepare_sample, sample_target_id
from sqlalchemy import select

SCRIPT = Path(__file__).resolve().parents[3] / "scripts/prepare_metadata_sample.py"
FEATURED = 4100000001
CURATED = 620
MISSING = 4100000002
NAME = "Synthetic Observatory"
ROW = {"id": FEATURED, "type": 0, "name": NAME}
PRIVATE = "private-synthetic-value"


def featured(*rows):
    return json.dumps({"status": 1, "featured_win": rows}).encode()


def fixture(tmp_path, body):
    path = tmp_path / "featured.json"
    path.write_bytes(body)
    return path


def cli(tmp_path, *args, success=True):
    env = {
        **os.environ,
        "DATABASE_URL": "sqlite:///runtime.db",
        "STEAM_WEB_API_KEY": PRIVATE,
        "PLAYMATCH_CATALOG_PATH": "must-not-override-release.json",
    }
    result = subprocess.run(
        [sys.executable, str(SCRIPT), *map(str, args)],
        env=env,
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert result.returncode == (0 if success else 2), result.stderr
    assert PRIVATE not in result.stdout + result.stderr
    assert not (tmp_path / "runtime.db").exists()
    return json.loads(result.stdout if success else result.stderr)


def test_cli_prepares_only_requested_identities_for_offline_review(tmp_path):
    # The curated row must remain exactly as bundled even if its Store name now differs.
    body = featured(ROW, {**ROW, "id": CURATED}, {**ROW, "id": 9})
    output = tmp_path / "sample"
    report = cli(
        tmp_path,
        "--output-dir",
        output,
        "--appid",
        FEATURED,
        "--appid",
        CURATED,
        "--appid",
        MISSING,
        "--fixture",
        fixture(tmp_path, body),
    )
    assert sorted(file.name for file in output.iterdir()) == ["identities.json", "sample.db"]
    assert report == read_json(output / "identities.json")
    assert NAME not in json.dumps(report)
    assert report["mode"] == "synthetic" and report["requests"] == 0
    assert report["official_sync"] is False
    assert report["response"]["sha256"] == hashlib.sha256(body).hexdigest()
    assert report["response"]["bytes"] == len(body)
    assert report["response"]["status_code"] is None
    assert [item["source"] for item in report["items"]] == [
        "steam_store_featured",
        "curated_release",
        "missing",
    ]
    url = f"sqlite:///{output}/sample.db"
    game = next(g for g in load_release() if g["steam_app_id"] == CURATED)
    with catalog_session(url) as (session, target, _, _lock):
        assert report["target_id"] == target
        row = session.scalars(select(SteamDirectoryApp)).one()
        assert row.appid == FEATURED and row.name == NAME and row.name_normalized == NAME.casefold()
        assert row.source_modified is None and row.full_generation == 0
        assert (
            row.first_seen == datetime.fromisoformat(report["response"]["observed_at"]).timestamp()
        )
        assert report["items"][0]["source_hash"] == source_hash(row)
        assert session.scalars(select(GameRecord.payload)).one() == game
        state = session.get(SteamSyncState, 1)
        assert not state.requests and not state.completed_generation and state.last_success is None
        assert session.scalar(select(SteamSyncReceipt)) is None
        assert session.scalar(select(EnrichmentJob)) is None

    # Deliberately identical titles still produce three distinct outcomes by AppID.
    ids = [FEATURED, CURATED, MISSING]
    steam = {
        str(i): {
            "success": True,
            "data": {
                "steam_appid": i,
                "name": NAME,
                "type": "game",
                "platforms": {"windows": True},
                "short_description": "Fixture",
            },
        }
        for i in ids
    }
    attempts = []
    batch = asyncio.run(collect_batch(ids, fixture={"steam_store": steam}, attempts=attempts))
    candidate = make_candidate(*batch, mode="synthetic", provider="steam_store", attempts=attempts)
    review = preview(url, candidate, key="sample")
    assert [row["action"] for row in review["plan"]] == ["inserted", "preserved", "rejected"]
    receipt = apply_review(url, review, key="sample", confirm_sha256=review["sha256"])
    assert receipt["inserted"] == receipt["preserved"] == receipt["rejected"] == 1
    with catalog_session(url) as (session, *_):
        assert session.get(GameRecord, f"steam-{CURATED}").payload == game
        assert session.get(GameRecord, f"steam-{MISSING}") is None


def test_cli_requires_explicit_mode_and_never_overwrites_existing_paths(tmp_path):
    args = ("--output-dir", "run", "--appid", FEATURED)
    assert cli(tmp_path, *args, success=False) == {"error": "invalid_arguments"}
    assert cli(tmp_path, *args, "--live", "--fixture", PRIVATE, success=False) == {
        "error": "invalid_arguments"
    }
    assert not (tmp_path / "run").exists()
    (tmp_path / "run").mkdir()
    sentinel = tmp_path / "run/sample.db"
    sentinel.write_bytes(b"untouched")
    assert cli(tmp_path, *args, "--fixture", PRIVATE, success=False) == {"error": "output_exists"}
    assert sentinel.read_bytes() == b"untouched"


def test_fresh_database_id_binds_nonce_and_entire_preparation_manifest(tmp_path):
    path = fixture(tmp_path, featured(ROW))
    first = prepare_sample(tmp_path / "one", [FEATURED], fixture=path)
    second = prepare_sample(tmp_path / "two", [FEATURED], fixture=path)
    assert first["nonce"] != second["nonce"]
    with catalog_session(f"sqlite:///{tmp_path}/one/sample.db") as (_, target, *_rest):
        assert target == first["target_id"] == sample_target_id(first)
        assert target == digest({k: v for k, v in first.items() if k != "target_id"})[:32]
        assert target != sample_target_id({**first, "nonce": second["nonce"]})
        assert target != sample_target_id({**first, "mode": "live"})
        assert target != sample_target_id({**first, "items": []})
        first["response"]["sha256"] = "a" * 64
        assert target != sample_target_id(first)
    for nonce in (None, True, "a" * 31, "a" * 33, "A" * 32):
        with pytest.raises(SampleError, match="invalid_nonce"):
            sample_target_id({"nonce": nonce})


def test_curated_only_skips_http_and_never_makes_a_directory_identity(tmp_path, monkeypatch):
    monkeypatch.setattr(sample_catalog, "_fetch", lambda: pytest.fail("unexpected HTTP"))
    report = prepare_sample(tmp_path / "run", [CURATED], live=True)
    assert report["mode"] == "live" and report["requests"] == 0 and report["response"] is None
    assert report["items"] == [{"appid": CURATED, "source": "curated_release", "source_hash": None}]
    with catalog_session(f"sqlite:///{tmp_path}/run/sample.db") as (session, *_):
        assert session.scalar(select(SteamDirectoryApp)) is None


@pytest.mark.parametrize("ids", [[], [1, 1], [True], [0], [2**32], ["1"], list(range(1, 12))])
def test_appid_limits_are_checked_before_network_or_disk(tmp_path, monkeypatch, ids):
    monkeypatch.setattr(sample_catalog, "_fetch", lambda: pytest.fail("unexpected HTTP"))
    with pytest.raises(SampleError, match="invalid_appids"):
        prepare_sample(tmp_path / "run", ids, live=True)
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize(
    ("body", "code"),
    [
        (b'{"status":1,"featured_win":[],"featured_win":[]}', "invalid_featured"),
        (b'{"status":true,"featured_win":[]}', "invalid_featured"),
        (b'{"status":1,"featured_win":{} }', "invalid_featured"),
        (b'{"status":1,"featured_win":[],"extra":NaN}', "invalid_featured"),
        (b"x" * (sample_catalog.MAX_FILE_BYTES + 1), "response_limit"),
        (featured({**ROW, "id": str(FEATURED)}), "invalid_featured"),
        (featured(ROW, {**ROW, "name": "Other"}), "ambiguous_identity"),
        (featured({**ROW, "type": False}), "unsupported_identity"),
        (featured({**ROW, "type": 1}), "unsupported_identity"),
        (featured({**ROW, "name": " "}), "invalid_name"),
        (featured({**ROW, "name": "A\x00B"}), "invalid_name"),
        (featured({**ROW, "name": "x" * 1025}), "invalid_name"),
        (featured({**ROW, "name": f"https://example.invalid/?key={PRIVATE}"}), "invalid_name"),
    ],
    ids=[
        "duplicate-key",
        "status-type",
        "bad-list",
        "nonfinite",
        "size",
        "string-id",
        "duplicate-id",
        "bool-type",
        "not-app",
        "blank",
        "control",
        "long",
        "url",
    ],
)
def test_invalid_fixture_never_falls_back_to_live_or_leaves_a_database(
    tmp_path, monkeypatch, body, code
):
    monkeypatch.setattr(sample_catalog, "_fetch", lambda: pytest.fail("unexpected HTTP"))
    output = tmp_path / "run"
    with pytest.raises(SampleError, match=code):
        prepare_sample(output, [FEATURED], fixture=fixture(tmp_path, body))
    assert not output.exists()


def mock_client(monkeypatch, handler):
    client = httpx.Client

    def factory(**kwargs):
        assert kwargs["trust_env"] is kwargs["follow_redirects"] is False
        return client(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(httpx, "Client", factory)


def test_live_path_with_mock_transport_has_one_bounded_get_and_no_credentials(
    tmp_path, monkeypatch
):
    calls = []
    body = featured(ROW)

    def respond(request):
        calls.append(request)
        assert request.method == "GET"
        assert str(request.url) == "https://store.steampowered.com/api/featured?l=english&cc=us"
        assert "authorization" not in request.headers and "x-webapi-key" not in request.headers
        return httpx.Response(200, content=body)

    mock_client(monkeypatch, respond)
    monkeypatch.setenv("STEAM_WEB_API_KEY", PRIVATE)
    report = prepare_sample(tmp_path / "run", [FEATURED, MISSING], live=True)
    assert len(calls) == report["requests"] == 1
    assert report["mode"] == "live" and report["response"]["status_code"] == 200
    assert report["response"]["sha256"] == hashlib.sha256(body).hexdigest()
    assert PRIVATE not in json.dumps(report)
    dangling = tmp_path / "symlink"
    dangling.symlink_to(tmp_path / "absent")
    with pytest.raises(SampleError, match="output_exists"):
        prepare_sample(dangling, [FEATURED], live=True)
    assert len(calls) == 1 and dangling.is_symlink()


@pytest.mark.parametrize(
    ("status", "code"),
    [
        (302, "upstream_unavailable"),
        (429, "rate_limited"),
        (0, "network_unavailable"),
        (200, "response_limit"),
    ],
)
def test_mock_http_failures_are_bounded_and_redacted(tmp_path, monkeypatch, status, code):
    def respond(request):
        if status == 0:
            raise httpx.ConnectError(PRIVATE)
        if status == 200:
            return httpx.Response(status, content=b"x" * (sample_catalog.MAX_FILE_BYTES + 1))
        return httpx.Response(
            status, text=PRIVATE, headers={"location": "https://example.invalid/"}
        )

    mock_client(monkeypatch, respond)
    with pytest.raises(SampleError) as error:
        prepare_sample(tmp_path / "run", [FEATURED], live=True)
    assert str(error.value) == code
    assert not list(tmp_path.iterdir())


def test_featured_deadline_checked_before_buffering_more_small_chunks(tmp_path, monkeypatch):
    clock = SimpleNamespace(now=0)
    monkeypatch.setattr(sample_catalog, "time", SimpleNamespace(monotonic=lambda: clock.now))

    class SlowStream(httpx.SyncByteStream):
        def __iter__(self):
            for _ in range(3):
                clock.now += 7
                yield b" "
            pytest.fail("A slow response exceeded the deadline and kept reading")

    mock_client(monkeypatch, lambda request: httpx.Response(200, stream=SlowStream()))
    with pytest.raises(SampleError, match="response_limit"):
        prepare_sample(tmp_path / "run", [FEATURED], live=True)
    assert not list(tmp_path.iterdir())


def test_failure_to_publish_manifest_does_not_leave_unreported_database(tmp_path, monkeypatch):
    def fail(*_):
        raise OSError(PRIVATE)

    monkeypatch.setattr(sample_catalog, "write_review", fail)
    with pytest.raises(SampleError, match="file_error"):
        prepare_sample(tmp_path / "run", [FEATURED], fixture=fixture(tmp_path, featured(ROW)))
    assert not (tmp_path / "run").exists()
