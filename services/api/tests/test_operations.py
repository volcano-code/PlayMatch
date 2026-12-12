"""Internal probes and process heartbeats against isolated SQLite or PostgreSQL."""

import os
import subprocess
import sys
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from playmatch import operations, worker
from playmatch.config import Settings
from playmatch.main import create_app
from playmatch.models import (
    GameRecord,
    RecommendationWorkerHeartbeat,
    RunQueueLock,
    RunRecord,
)
from playmatch.operations import HEARTBEAT_INTERVAL, HEARTBEAT_TTL, WorkerHeartbeat
from playmatch.review_bundle import ReviewError
from playmatch.review_database import catalog_session
from playmatch.run_queue import RunQueue, database_now
from sqlalchemy import delete, event, func, inspect, select, update
from sqlalchemy.exc import OperationalError

API = Path(__file__).resolve().parents[1]
PRIVATE = "private-fixture-only"
BASE = {"ready", "database_up", "schema_ready"}


def settings_for(db, mode="external"):
    return Settings(
        _env_file=None,
        database_url=db.engine.url.render_as_string(hide_password=False),
        run_execution_mode=mode,
        run_poll_seconds=0.1,
        llm_model="",
        llm_api_key="",
    )


@pytest.fixture
def external(review_db, catalog):
    with TestClient(create_app(settings_for(review_db), catalog=catalog)) as client:
        yield client


def metrics(client):
    response = client.get("/metrics")
    assert response.status_code == 200 and response.headers["Cache-Control"] == "no-store"
    assert response.headers["content-type"].startswith("text/plain; version=0.0.4")
    assert PRIVATE not in response.text and "{" not in response.text
    lines = response.text.splitlines()
    assert len(lines) <= 18
    values = {}
    for header, sample in zip(lines[::2], lines[1::2], strict=True):
        name, value = sample.split()
        assert header == f"# TYPE {name} gauge" and name.startswith("playmatch_")
        key = name.removeprefix("playmatch_")
        assert key not in values
        values[key] = float(value)
    return values


def readiness(client, expected):
    response = client.get("/readyz")
    assert response.status_code == expected and response.headers["Cache-Control"] == "no-store"
    assert PRIVATE not in response.text
    body = response.json()
    assert set(body) == {"status", "database", "schema", "catalog", "worker"}
    assert body["status"] == ("ready" if expected == 200 else "not_ready")
    return body


def test_external_startup_does_not_make_liveness_depend_on_workers(external):
    assert external.get("/health").json() == {
        "status": "ok",
        "version": "0.1.0",
        "catalog_count": 4,
    }
    assert not {"/readyz", "/metrics"}.intersection(external.app.openapi()["paths"])
    assert readiness(external, 503) == {
        "status": "not_ready",
        "database": True,
        "schema": True,
        "catalog": True,
        "worker": False,
    }
    assert metrics(external) == {
        "ready": 0,
        "database_up": 1,
        "schema_ready": 1,
        "catalog_eligible": 4,
        "workers_active": 0,
        "runs_queued": 0,
        "runs_running": 0,
        "runs_failed": 0,
        "queue_oldest_seconds": 0,
    }


def test_embedded_requires_live_local_executor_even_with_external_heartbeat(review_db, catalog):
    WorkerHeartbeat(review_db).pulse()
    settings = settings_for(review_db, "embedded")
    with TestClient(create_app(settings, catalog=catalog)) as client:
        assert readiness(client, 200)["worker"]
        assert metrics(client)["workers_active"] == settings.run_workers
        client.app.state.executor.close()
        assert not readiness(client, 503)["worker"]
        assert metrics(client)["workers_active"] == 0


def test_catalog_eligibility_obeys_blocks_and_expiry(review_db):
    with TestClient(create_app(settings_for(review_db), catalog=[])) as client:
        WorkerHeartbeat(review_db).pulse()
        assert not readiness(client, 503)["catalog"]
        with review_db.sessions() as session, session.begin():
            session.add_all(
                [
                    GameRecord(id="blocked", title="x", payload={}, recommendation_blocked=True),
                    GameRecord(id="expired", title="y", payload={}, metadata_valid_until=0),
                ]
            )
        assert not readiness(client, 503)["catalog"]
        assert metrics(client)["catalog_eligible"] == 0
        with review_db.sessions() as session, session.begin():
            session.get(GameRecord, "expired").metadata_valid_until = database_now(session) + 120
        assert readiness(client, 200)["catalog"]
        assert metrics(client)["catalog_eligible"] == 1


def test_multiple_workers_heartbeat_cadence_expiry_recovery_and_cleanup(
    external, review_db, monkeypatch
):
    tick = 10.0
    monkeypatch.setattr(operations, "time", SimpleNamespace(monotonic=lambda: tick))
    a, b = WorkerHeartbeat(review_db), WorkerHeartbeat(review_db)
    assert a.pulse() and b.pulse()
    assert readiness(external, 200)["worker"]
    assert metrics(external)["workers_active"] == 2
    b.close()
    assert metrics(external)["workers_active"] == 1
    with review_db.sessions() as session, session.begin():
        session.get(RecommendationWorkerHeartbeat, a.process_key).seen_at = (
            database_now(session) - HEARTBEAT_TTL - 1
        )
    tick += HEARTBEAT_INTERVAL - 0.01
    assert not a.pulse() and not readiness(external, 503)["worker"]
    assert metrics(external)["workers_active"] == 0
    assert b.pulse() is False
    tick += 0.02
    assert b.pulse()
    with review_db.sessions() as session:
        assert session.get(RecommendationWorkerHeartbeat, a.process_key) is None
    assert a.pulse()
    assert metrics(external)["workers_active"] == 2
    b.close()
    a.close()
    assert not readiness(external, 503)["worker"]


def test_future_heartbeat_is_not_ready(external, review_db):
    with review_db.sessions() as session, session.begin():
        session.add(
            RecommendationWorkerHeartbeat(process_key=PRIVATE, seen_at=database_now(session) + 300)
        )
    assert not readiness(external, 503)["worker"]
    assert metrics(external)["workers_active"] == 0


def test_queue_gauges_are_read_only_and_never_read_private_payloads(
    external, review_db, monkeypatch
):
    with review_db.sessions() as session, session.begin():
        now = database_now(session)
        for status, age in [
            ("queued", 128),
            ("queued", 20),
            ("running", 450),
            ("failed", 70),
            ("completed", 200),
            ("partial", 150),
            (PRIVATE, 900),
        ]:
            key = str(uuid4())
            session.add(
                RunRecord(
                    id=key,
                    idempotency_scope=PRIVATE,
                    idempotency_key_hash=key,
                    payload_hash=PRIVATE,
                    query=PRIVATE,
                    request_payload={"query": PRIVATE},
                    status=status,
                    mode="rules",
                    created_at=datetime.fromtimestamp(now - age, UTC).isoformat(),
                )
            )

    def block(*args, **kwargs):
        pytest.fail("Unexpected outbound HTTP during inspection")

    def check(_connection, _cursor, statement, *_args):
        sql = " ".join(statement.lower().split())
        assert sql.startswith("select ")
        assert all(word not in sql for word in ("payload", "query", "results", "warnings", "title"))

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", block)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", block)
    engine = external.app.state.database.engine
    event.listen(engine, "before_cursor_execute", check)
    try:
        readiness(external, 503)
        observed = metrics(external)
    finally:
        event.remove(engine, "before_cursor_execute", check)
    assert observed["runs_queued"] == 2
    assert observed["runs_running"] == observed["runs_failed"] == 1
    assert 127 <= observed["queue_oldest_seconds"] <= 135
    with review_db.sessions() as session, session.begin():
        session.execute(
            update(RunRecord).where(RunRecord.status == "queued").values(created_at=PRIVATE)
        )
    assert "queue_oldest_seconds" not in metrics(external)


def test_database_error_no_false_empty_queue_or_sensitive_error(external, monkeypatch, caplog):
    def fail(*_):
        raise OperationalError(PRIVATE, (PRIVATE,), OSError(PRIVATE))

    monkeypatch.setattr(operations, "database_now", fail)
    assert not readiness(external, 503)["database"]
    assert metrics(external) == {key: 0 for key in BASE}
    assert PRIVATE not in caplog.text


def test_missing_queue_singleton_never_ready(external, review_db):
    WorkerHeartbeat(review_db).pulse()
    with review_db.engine.begin() as connection:
        connection.execute(delete(RunQueueLock))
    assert not readiness(external, 503)["schema"]
    assert metrics(external) == {"database_up": 1, "schema_ready": 0, "ready": 0}


def test_0012_downgrade_upgrade_preserve_catalog_and_require_new_heartbeat(external, review_db):
    WorkerHeartbeat(review_db).pulse()
    assert readiness(external, 200)["schema"]
    config = Config(str(API / "alembic.ini"))
    url = settings_for(review_db).database_url
    with review_db.engine.begin() as connection:
        config.attributes["connection"] = connection
        command.downgrade(config, "0011")
    assert not inspect(review_db.engine).has_table(RecommendationWorkerHeartbeat.__tablename__)
    assert not readiness(external, 503)["schema"]
    with pytest.raises(ReviewError, match="migration_required"), catalog_session(url):
        pytest.fail("A downgraded database must not accept metadata review")
    review_db.migrate()
    assert readiness(external, 503)["schema"]
    assert metrics(external)["catalog_eligible"] == 4
    with catalog_session(url) as (session, *_):
        assert session.scalar(select(func.count()).select_from(RecommendationWorkerHeartbeat)) == 0
    WorkerHeartbeat(review_db).pulse()
    assert readiness(external, 200)["worker"]


def test_once_neither_registers_nor_removes_existing_local_health(
    external, review_db, monkeypatch, tmp_path
):
    health = tmp_path / "other-worker"
    health.write_text("preserve")
    stamp = health.stat().st_mtime_ns
    monkeypatch.setattr(worker, "HEALTH_PATH", health)
    monkeypatch.setattr(worker, "Settings", lambda: settings_for(review_db))
    monkeypatch.setattr(worker.signal, "signal", lambda *_: None)
    monkeypatch.setattr(sys, "argv", ["worker", "--once"])
    monkeypatch.setattr(worker, "WorkerHeartbeat", lambda *_: pytest.fail("One-shot heartbeat"))
    assert worker.main() == 0
    assert health.read_text() == "preserve" and health.stat().st_mtime_ns == stamp
    assert not readiness(external, 503)["worker"]


def test_worker_local_health_expiry_and_no_database(monkeypatch, tmp_path):
    health = tmp_path / "health"
    monkeypatch.setattr(worker, "HEALTH_PATH", health)
    monkeypatch.setattr(worker, "Settings", lambda: pytest.fail("No configuration access"))
    monkeypatch.setattr(sys, "argv", ["worker", "--health"])
    assert worker.main() == 1
    health.touch()
    assert worker.main() == 0
    for stamp in (time.time() - HEARTBEAT_TTL - 1, time.time() + 60):
        os.utime(health, (stamp, stamp))
        assert worker.main() == 1


def test_supervision_renews_only_while_owning_a_live_child(monkeypatch):
    calls = []
    process = SimpleNamespace(
        pid=1,
        start=lambda: None,
        is_alive=lambda: len(calls) < 2,
        join=lambda **_: None,
        close=lambda: None,
        terminate=lambda: None,
        kill=lambda: None,
    )
    queue = SimpleNamespace(
        is_owned=lambda claim: calls.append("owner") is None,
        abandon=lambda claim: None,
    )
    monkeypatch.setattr(worker, "RunQueue", lambda *_: queue)
    monkeypatch.setattr(
        worker.multiprocessing,
        "get_context",
        lambda *_: SimpleNamespace(Process=lambda **_: process),
    )
    monkeypatch.setattr(worker, "_publish", lambda heartbeat: calls.append(heartbeat))
    worker.supervise(
        None,
        SimpleNamespace(model_dump=lambda: {}),
        SimpleNamespace(remaining=100),
        threading.Event(),
        heartbeat="published",
    )
    assert calls == ["owner", "published"]


def test_independent_worker_process_registers_and_withdraws(external, review_db, tmp_path):
    health = tmp_path / "process-health"
    process = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import sys; from pathlib import Path; from playmatch import worker; "
            "worker.HEALTH_PATH=Path(sys.argv.pop()); raise SystemExit(worker.main())",
            str(health),
        ],
        cwd=tmp_path,
        env={
            "PYTHONPATH": str(API),
            "DATABASE_URL": settings_for(review_db).database_url,
            "RUN_POLL_SECONDS": "0.1",
            "RUN_EXECUTION_MODE": "external",
        },
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        deadline = time.monotonic() + 20
        while process.poll() is None and time.monotonic() < deadline:
            if health.exists() and external.get("/readyz").status_code == 200:
                break
            time.sleep(0.1)
        assert process.poll() is None and health.exists()
        assert readiness(external, 200)["worker"] and metrics(external)["workers_active"] == 1
    finally:
        if process.poll() is None:
            process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)
    assert process.returncode == 0 and not health.exists()
    assert not readiness(external, 503)["worker"]


def test_sse_includes_terminal_commit_immediately_after_poll(external, review_db):
    """An event read must never be paired with a newer terminal status."""
    created = external.post(
        "/api/v1/runs", json={"query": "太空探索"}, headers={"Idempotency-Key": str(uuid4())}
    ).json()
    run_id = created["id"]
    endpoint = f"/api/v1/runs/{run_id}/events"
    headers = {"X-Run-Token": created["access_token"]}
    reader = external.app.state.database.engine
    committed = False

    def finish_after_read(conn, cursor, statement, parameters, context, many):
        nonlocal committed
        if (
            not committed
            and "run_events" in statement.lower()
            and statement.lstrip().lower().startswith("select")
        ):
            committed = True
            # A separate connection commits the status and final events together,
            # after the polling SELECT has already established its snapshot.
            with review_db.sessions.begin() as writer:
                RunQueue(review_db, external.app.state.settings).cancel(writer, run_id)

    event.listen(reader, "after_cursor_execute", finish_after_read)
    try:
        response = external.get(endpoint, headers=headers)
    finally:
        event.remove(reader, "after_cursor_execute", finish_after_read)
    assert committed and response.status_code == 200
    events = [line for line in response.text.splitlines() if line.startswith("event: ")]
    assert events[-2:] == ["event: result", "event: done"]
    assert events.count("event: done") == 1
    last_id = [line[4:] for line in response.text.splitlines() if line.startswith("id: ")][-1]
    exhausted = external.get(endpoint, headers={**headers, "Last-Event-ID": last_id})
    assert exhausted.status_code == 200 and exhausted.content == b""
