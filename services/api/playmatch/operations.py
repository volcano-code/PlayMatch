"""Internal SQL probes. Neither endpoint reads payloads or contacts providers."""

import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from uuid import uuid4

from sqlalchemy import and_, delete, func, select, text, update
from sqlalchemy.exc import SQLAlchemyError

from playmatch.candidate_search import eligibility
from playmatch.models import (
    SCHEMA_VERSION,
    CatalogLock,
    GameRecord,
    RecommendationWorkerHeartbeat,
    RunQueueLock,
    RunRecord,
    SearchRevision,
)
from playmatch.run_queue import database_now

HEARTBEAT_INTERVAL = 5
HEARTBEAT_TTL = 30


class WorkerHeartbeat:
    """One ephemeral row per continuous supervisor. Only its own loop can renew it."""

    def __init__(self, database):
        self.database = database
        self.process_key = uuid4().hex
        self.next_due = 0.0

    def pulse(self) -> bool:
        monotonic = time.monotonic()
        if monotonic < self.next_due:
            return False
        self.next_due = monotonic + HEARTBEAT_INTERVAL
        with self.database.sessions() as session, session.begin():
            now = database_now(session)
            model = RecommendationWorkerHeartbeat
            # Bound crash residue even if a different process takes over after a restart.
            session.execute(delete(model).where(model.seen_at < now - HEARTBEAT_TTL))
            changed = session.execute(
                update(model).where(model.process_key == self.process_key).values(seen_at=now)
            )
            if not changed.rowcount:
                session.add(model(process_key=self.process_key, seen_at=now))
        return True

    def close(self):
        with self.database.sessions() as session, session.begin():
            model = RecommendationWorkerHeartbeat
            session.execute(delete(model).where(model.process_key == self.process_key))


@dataclass
class Observation:
    database: bool = False
    schema: bool = False
    catalog: bool = False
    worker: bool = False
    gauges: dict = field(default_factory=dict)

    @property
    def ready(self):
        return self.database and self.schema and self.catalog and self.worker

    def readiness(self):
        return {
            "status": "ready" if self.ready else "not_ready",
            "database": self.database,
            "schema": self.schema,
            "catalog": self.catalog,
            "worker": self.worker,
        }

    def prometheus(self):
        values = {
            "ready": int(self.ready),
            "database_up": int(self.database),
            "schema_ready": int(self.schema),
            **self.gauges,
        }
        return "".join(
            f"# TYPE playmatch_{name} gauge\nplaymatch_{name} {value}\n"
            for name, value in values.items()
        )


def _schema_ready(session):
    versions = session.scalars(text("SELECT version_num FROM alembic_version LIMIT 2")).all()
    if versions != [SCHEMA_VERSION]:
        return False
    # A restored database can have a current stamp but missing singleton rows.
    check = and_(
        *(
            select(model.id).where(model.id == 1).exists()
            for model in (RunQueueLock, CatalogLock, SearchRevision)
        )
    )
    return bool(session.scalar(select(check)))


def _workers(session, state):
    if state.settings.run_execution_mode == "embedded":
        executor = state.executor
        if executor is None or executor.stop.is_set():
            return 0
        return sum(thread.is_alive() for thread in executor.threads)
    # One database statement avoids treating a concurrent, newer pulse as future-dated.
    now = (
        func.extract("epoch", func.statement_timestamp())
        if session.bind.dialect.name == "postgresql"
        else (func.julianday("now") - 2440587.5) * 86400
    )
    seen = RecommendationWorkerHeartbeat.seen_at
    return session.scalar(
        select(func.count())
        .select_from(RecommendationWorkerHeartbeat)
        .where(seen.between(now - HEARTBEAT_TTL, now))
    )


def _queue_gauges(session, now):
    # Keep completed history out of the counts. Only queued records need timestamps.
    status = RunRecord.status
    oldest_queued = select(func.min(RunRecord.created_at)).where(status == "queued")
    queued, running, failed, oldest = session.execute(
        select(
            func.count().filter(status == "queued"),
            func.count().filter(status == "running"),
            func.count().filter(status == "failed"),
            oldest_queued.scalar_subquery(),
        ).where(status.in_(("queued", "running", "failed")))
    ).one()
    gauges = {"runs_queued": queued, "runs_running": running, "runs_failed": failed}
    if not queued:
        gauges["queue_oldest_seconds"] = 0
    else:
        try:
            admitted = datetime.fromisoformat(oldest)
            if not admitted.tzinfo:
                admitted = admitted.replace(tzinfo=UTC)
            gauges["queue_oldest_seconds"] = round(max(0, now - admitted.timestamp()), 3)
        except (ValueError, TypeError, OverflowError, OSError):
            # A malformed historical timestamp must not invent a zero wait.
            pass
    return gauges


def observe(state, *, detailed=False) -> Observation:
    """A failed dependency is never rendered as an empty healthy queue."""
    database_up = False
    try:
        with state.database.sessions() as session:
            now = database_now(session)
            database_up = True
            if not _schema_ready(session):
                return Observation(database=True)
            workers = _workers(session, state)
            if detailed:
                count = session.scalar(
                    select(func.count()).select_from(GameRecord).where(*eligibility(now))
                )
                gauges = {
                    "catalog_eligible": count,
                    "workers_active": workers,
                    **_queue_gauges(session, now),
                }
                has_games = count > 0
            else:
                # Verify the queue is readable without counting all retained runs.
                session.execute(select(RunRecord.status).limit(0))
                has_games = (
                    session.scalar(
                        select(1).select_from(GameRecord).where(*eligibility(now)).limit(1)
                    )
                    == 1
                )
                gauges = {}
            return Observation(True, True, has_games, workers > 0, gauges)
    except (SQLAlchemyError, OSError):
        return Observation(database=database_up)
