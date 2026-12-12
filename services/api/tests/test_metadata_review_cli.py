"""Operator file boundary and strict SQLite read-only regression checks."""

import asyncio
import json
import os
import sqlite3
import subprocess
import sys
from copy import deepcopy
from pathlib import Path

import pytest
from playmatch.catalog_import import MAX_FILE_BYTES, digest
from playmatch.database import Database
from playmatch.metadata_review import apply_review, preview
from playmatch.models import CatalogSource, GameRecord, SteamDirectoryApp
from playmatch.review_bundle import ReviewError, make_candidate, read_json, validate_bundle
from playmatch.review_collection import collect_batch
from sqlalchemy import event
from sqlalchemy.engine import Engine

ROOT = Path(__file__).resolve().parents[3]
CLI = ROOT / "scripts/metadata_review.py"
FIXTURE = ROOT / "docs/examples/metadata-review-fixture.json"
DEMO = ROOT / "scripts/prepare_metadata_review_demo.py"
APPID = 4100000001


def cli(cwd, url, *args, script=CLI, success=True):
    env = {**os.environ, "DATABASE_URL": url, "RAWG_API_KEY": "private-test-value"}
    result = subprocess.run(
        [sys.executable, str(script), *map(str, args)],
        text=True,
        capture_output=True,
        timeout=15,
        env=env,
        cwd=cwd,
    )
    assert "private-test-value" not in result.stdout + result.stderr
    assert "Traceback" not in result.stderr
    assert result.returncode == (0 if success else 2), (result.stdout, result.stderr)
    if script == CLI:
        return json.loads(result.stdout if success else result.stderr.splitlines()[-1])


def batch(fixture=None, ids=None):
    attempts = []
    items, observations = asyncio.run(
        collect_batch(ids or [APPID], fixture=fixture or read_json(FIXTURE), attempts=attempts)
    )
    return make_candidate(
        items, observations, attempts=attempts, mode="synthetic", provider="steam_rawg"
    )


@pytest.fixture
def sample(tmp_path):
    path = tmp_path / "existing #1.db"
    url = f"sqlite:///{path}"
    db = Database(url)
    db.migrate()
    with db.sessions() as session, session.begin():
        session.add(
            SteamDirectoryApp(
                appid=APPID, name="Demo", name_normalized="demo", first_seen=1, last_seen=1
            )
        )
    db.close()
    return path, url


def files(directory):
    return {f.name: (f.stat().st_mtime_ns, f.read_bytes()) for f in directory.iterdir()}


def test_end_to_end_cli_opt_ins_no_clobber_and_offline_receipt(tmp_path):
    url = "sqlite:///demo/demo.db"
    collect = ("collect", "--appid", APPID, "--appid", APPID + 1, "--output", "candidate")
    assert cli(tmp_path, url, *collect, success=False)["error"] == "invalid_arguments"
    assert not list(tmp_path.iterdir())
    collected = cli(tmp_path, url, *collect, "--fixture", FIXTURE)
    assert collected["mode"] == "synthetic" and collected["scope"] == "collection"
    assert not (tmp_path / "demo").exists()
    assert collected["observations"]["rawg"]["requests"] == 3
    # An existing output short-circuits before live access, including dangling symlinks.
    assert cli(tmp_path, url, *collect, "--live", success=False)["error"] == "output_exists"
    command = ("preview", "candidate", "--key", "example", "--output", "review")
    assert cli(tmp_path, url, *command, success=False)["error"] == "database_missing"
    assert not (tmp_path / "demo").exists() and not (tmp_path / "review").exists()
    cli(tmp_path, "sqlite:///ignored.db", "demo", script=DEMO)
    assert not (tmp_path / "ignored.db").exists()
    before = files(tmp_path / "demo")
    result = cli(tmp_path, url, *command)
    assert result["sha256"] != collected["sha256"]
    assert [row["action"] for row in result["plan"]] == ["inserted", "rejected"]
    assert cli(tmp_path, url, *command, success=False)["error"] == "output_exists"
    apply = ("apply", "review", "--key", "example", "--confirm-sha256")
    assert cli(tmp_path, url, *apply, result["sha256"], success=False)["error"] == (
        "synthetic_requires_opt_in"
    )
    assert (
        cli(tmp_path, url, *apply, collected["sha256"], "--allow-synthetic", success=False)["error"]
        == "approval_mismatch"
    )
    assert files(tmp_path / "demo") == before
    receipt = cli(tmp_path, url, *apply, result["sha256"], "--allow-synthetic")
    assert receipt["inserted"] == receipt["rejected"] == 1
    assert receipt == cli(tmp_path, url, *apply, result["sha256"], "--allow-synthetic")


@pytest.mark.parametrize("journal", ["delete", "wal"])
def test_read_only_preview_does_not_change_journal_schema_or_any_database_file(sample, journal):
    path, url = sample
    with sqlite3.connect(path) as db:
        assert db.execute("PRAGMA journal_mode=" + journal).fetchone() == (journal,)
    db.close()
    before = files(path.parent)
    statements = []

    def trace(_conn, _cursor, statement, *_args):
        statements.append(statement.split()[0].upper())

    event.listen(Engine, "before_cursor_execute", trace)
    try:
        assert preview(url, batch(), key="pass")["plan"][0]["action"] == "inserted"
    finally:
        event.remove(Engine, "before_cursor_execute", trace)
    assert "SELECT" in statements and set(statements) <= {"BEGIN", "SELECT"}
    assert files(path.parent) == before


def test_active_wal_commits_are_visible_and_read_only(sample):
    path, url = sample
    db = sqlite3.connect(path)
    try:
        db.execute("UPDATE steam_directory_apps SET name='only in WAL'")
        db.commit()
        wal = Path(str(path) + "-wal")
        before = (path.read_bytes(), wal.read_bytes())
        row = preview(url, batch(), key="wal")["plan"][0]
        assert row["preconditions"]["source_hash"] == digest([APPID, "only in WAL", None])
        assert before == (path.read_bytes(), wal.read_bytes())
    finally:
        db.close()


def test_missing_migration_or_database_never_bootstrapped(tmp_path):
    candidate = batch()
    path = tmp_path / "empty.db"
    path.touch()
    with pytest.raises(ReviewError, match="migration_required"):
        preview(f"sqlite:///{path}", candidate, key="a")
    assert path.read_bytes() == b""
    with pytest.raises(ReviewError, match="database_missing"):
        preview(f"sqlite:///{tmp_path}/absent/demo.db", candidate, key="b")
    assert list(tmp_path.iterdir()) == [path]


def test_cli_sanitizes_configuration_connection_and_file_errors(tmp_path):
    (tmp_path / "input").write_text(json.dumps(batch()))
    args = ("preview", "input", "--output", "review", "--key", "demo")
    bad_url = "postgresql://operator:private-test-value@127.0.0.1:bad/db"
    result = cli(tmp_path, bad_url, *args, success=False)
    assert result == {"error": "database_unavailable"}
    result = cli(tmp_path, bad_url, *args, "--invalid", bad_url, success=False)
    assert result == {"error": "invalid_arguments"}
    assert not (tmp_path / "review").exists()


@pytest.mark.parametrize(
    "raw",
    [
        b'{"a":{"k":1,"k":2}}',
        b'{"n":NaN}',
        b'{"n":Infinity}',
        b'{"n":-Infinity}',
        b'{"n":1e999}',
        b'{"n":"\\ud800"}',
        b"[]",
        b"\xff",
    ],
)
def test_reject_ambiguous_or_invalid_json(tmp_path, raw):
    path = tmp_path / "input"
    path.write_bytes(raw)
    with pytest.raises(ReviewError):
        read_json(path)


def test_file_size_is_checked_before_decoding(tmp_path):
    path = tmp_path / "big"
    path.write_bytes(b"{}" + b" " * MAX_FILE_BYTES)
    with pytest.raises(ReviewError, match="file_too_large"):
        read_json(path)


def rehash(obj):
    obj["sha256"] = digest({k: v for k, v in obj.items() if k != "sha256"})


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("schema_version", True),
        ("kind", "playmatch_catalog_review"),
        ("policy", "older"),
        ("extra", None),
        ("mode", "fixture"),
        ("refresh_seconds", 604800.0),
        ("items", []),
        ("scope", "worker"),
        ("created_at", "2999-01-01T00:00:00+00:00"),
        ("expires_at", "2999-01-01T00:00:00+00:00"),
    ],
)
def test_rehashed_bad_candidate_is_rejected_before_database_access(field, value):
    candidate = batch()
    candidate[field] = value
    rehash(candidate)
    with pytest.raises(ReviewError) as caught:
        validate_bundle(candidate)
    assert "database" not in str(caught.value)


def test_reject_duplicate_ids_and_untrusted_observation_content():
    candidate = batch()
    candidate["items"] *= 2
    rehash(candidate)
    with pytest.raises(ReviewError, match="duplicate_appid"):
        validate_bundle(candidate)
    candidate = batch()
    candidate["observations"]["rawg"]["reasons"]["arbitrary body"] = 1
    rehash(candidate)
    with pytest.raises(ReviewError, match="invalid_observations"):
        validate_bundle(candidate)


@pytest.mark.parametrize("change", ["digest", "tamper", "verified", "plan", "type", "extra"])
def test_mutations_never_publish_even_when_rehashed(sample, change):
    path, url = sample
    review = preview(url, batch(), key="demo")
    before = files(path.parent)
    item = review["candidate"]["items"][0]
    if change == "digest":
        review["sha256"] = "f" * 64
    elif change == "tamper":
        item["payload"]["description"] = "edited"
    elif change == "verified":
        item["payload"]["horror"] = "no"
        rehash(review["candidate"])
        rehash(review)
    else:
        field, value = {
            "plan": ("action", "updated"),
            "type": ("blocking", 0),
            "extra": ("secret", "x"),
        }[change]
        review["plan"][0][field] = value
        rehash(review)
    with pytest.raises(ReviewError):
        apply_review(url, review, key="demo", confirm_sha256=review["sha256"])
    assert files(path.parent) == before


def test_duplicate_supplement_across_apps_blocks_the_whole_batch(sample):
    path, url = sample
    one = batch()
    second = deepcopy(read_json(FIXTURE))
    extra = second["steam_store"][str(APPID + 1)] = deepcopy(second["steam_store"][str(APPID)])
    extra["data"]["steam_appid"] += 1
    second["rawg"]["/games/90001/stores"]["results"][0]["url"] = (
        f"https://store.steampowered.com/app/{APPID + 1}/"
    )
    other = batch(second, [APPID + 1])
    items = [*one["items"], *other["items"]]
    observations = one["observations"]
    for source in observations.values():
        source["accepted"] = 2
        for field in source["fields"]:
            source["fields"][field] *= 2
    observations["rawg"].update(requests=6, succeeded=6)
    observations["steam_store"].update(requests=2, succeeded=2)
    attempts = [
        one["http_attempts"][0],
        other["http_attempts"][0],
        *one["http_attempts"][1:],
        *other["http_attempts"][1:],
    ]
    candidate = make_candidate(
        items, observations, provider="steam_rawg", mode="synthetic", attempts=attempts
    )
    review = preview(url, candidate, key="dupe")
    assert all(row["blocking"] and row["reason"] == "source_remap" for row in review["plan"])
    with pytest.raises(ReviewError, match="conflicting_records"):
        apply_review(url, review, key="dupe", confirm_sha256=review["sha256"])


def test_preserve_legacy_curated_slug_and_its_igdb_source(sample, catalog):
    _, url = sample
    db = Database(url)
    try:
        with db.sessions() as session, session.begin():
            payload = {**catalog[0], "steam_app_id": APPID}
            session.add(GameRecord(id=payload["id"], title=payload["title"], payload=payload))
            session.flush()
            session.add(
                CatalogSource(
                    provider_id="123",
                    game_id=payload["id"],
                    content_hash="f" * 64,
                    observed_at="2020-01-01T00:00:00Z",
                )
            )
        review = preview(url, batch(), key="manual")
        assert review["plan"][0]["action"] == "preserved"
        assert (
            apply_review(url, review, key="manual", confirm_sha256=review["sha256"])["preserved"]
            == 1
        )
        with db.sessions() as session:
            assert session.get(CatalogSource, "123").game_id == payload["id"]
    finally:
        db.close()


def test_review_contents_are_detached_and_source_removals_explicit(sample):
    path, url = sample
    candidate = batch()
    reviewed = preview(url, candidate, key="first")
    candidate["items"][0]["payload"]["title"] = "later caller mutation"
    assert reviewed["plan"][0]["added_sources"] == ["rawg:90001", f"steam-store:{APPID}"]

    def mutate_input(_conn, _cursor, sql, *_args):
        if sql.startswith("SELECT"):
            reviewed["candidate"]["items"][0]["payload"]["title"] = "racing caller mutation"

    event.listen(Engine, "before_cursor_execute", mutate_input)
    try:
        apply_review(url, reviewed, key="first", confirm_sha256=reviewed["sha256"])
    finally:
        event.remove(Engine, "before_cursor_execute", mutate_input)
    with sqlite3.connect(path) as conn:
        assert conn.execute("SELECT title FROM games").fetchone() == ("Synthetic Observatory",)
    fixture = read_json(FIXTURE)
    fixture["rawg"]["/games"] = 503
    update = preview(url, batch(fixture), key="second")
    assert update["plan"][0]["removed_sources"] == ["rawg:90001"]
    assert "themes" in update["plan"][0]["changed_fields"]


@pytest.mark.parametrize("case", ["fabricated_coverage", "contradictory_success"])
def test_contradictory_counters_are_rejected_even_after_rehashing(case):
    candidate = batch()
    if case == "fabricated_coverage":
        candidate["observations"]["rawg"]["fields"]["coop"] = 1
    else:
        candidate["observations"]["steam_store"].update(
            succeeded=0, failed=1, reasons={"request:timeout": 1}
        )
    rehash(candidate)
    with pytest.raises(ReviewError, match="invalid_observations"):
        validate_bundle(candidate)
