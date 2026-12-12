"""Open existing catalogs only. Do not use the runtime SQLite WAL initializer."""

import sqlite3
from contextlib import contextmanager
from pathlib import Path

from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from playmatch import catalog_search  # noqa: F401 -- register transactional posting events
from playmatch.models import (
    SCHEMA_VERSION,
    CatalogLock,
    EnrichmentState,
    MetadataReviewTarget,
    SearchRevision,
)
from playmatch.review_bundle import ReviewError


def _stamp(path):
    stat = path.stat()
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


def _sqlite(url, write):
    if url.query or url.database in {None, "", ":memory:"}:
        raise ReviewError("unsupported_database")
    path = Path(url.database).resolve()
    if not path.is_file():
        raise ReviewError("database_missing")
    wal, shm, journal = (Path(str(path) + suffix) for suffix in ("-wal", "-shm", "-journal"))
    before = _stamp(path)
    uri = path.as_uri() + ("?mode=rw" if write else "?mode=ro")
    # Opening an idle WAL database even with mode=ro can create -wal and -shm.
    # Only skip WAL processing for a quiescent file. Recheck after the last
    # SELECT and discard this snapshot if it may have raced an external writer.
    idle = not write and not wal.exists() and not journal.exists()
    if idle:
        uri += "&immutable=1"
    elif not write and wal.exists() and not shm.exists():
        raise ReviewError("database_busy")

    def verify():
        if idle and (_stamp(path) != before or wal.exists() or journal.exists()):
            raise ReviewError("database_busy")

    def connect():
        return sqlite3.connect(uri, uri=True, timeout=10)

    return create_engine("sqlite://", creator=connect, poolclass=NullPool), verify


@contextmanager
def catalog_session(database_url, *, write=False):
    engine = None
    try:
        url = make_url(database_url)
        verify = None
        if url.drivername in {"sqlite", "sqlite+pysqlite"}:
            engine, verify = _sqlite(url, write)
        elif url.drivername in {"postgresql", "postgresql+psycopg"}:
            engine = create_engine(url.set(drivername="postgresql+psycopg"), poolclass=NullPool)
        else:
            raise ReviewError("unsupported_database")
        with Session(engine, autoflush=False) as session, session.begin():
            conn = session.connection()
            if engine.dialect.name == "sqlite":
                if write:
                    conn.exec_driver_sql("PRAGMA foreign_keys=ON")
                conn.exec_driver_sql("BEGIN IMMEDIATE" if write else "BEGIN")
            elif not write:
                conn.exec_driver_sql("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            try:
                if session.scalars(text("SELECT version_num FROM alembic_version")).all() != [
                    SCHEMA_VERSION
                ]:
                    raise ReviewError("migration_required")
                target = session.get(MetadataReviewTarget, 1)
                # Same lock order as the leased worker. SQLite already holds a
                # reserved writer lock. PostgreSQL uses row locks without UPDATE.
                state = session.get(EnrichmentState, 1, with_for_update=write)
                lock = session.get(CatalogLock, 1, with_for_update=write)
                if not (state and lock and target and session.get(SearchRevision, 1)):
                    raise ReviewError("migration_required")
            except SQLAlchemyError:
                raise ReviewError("migration_required") from None
            yield session, target.target_id, state, lock
            if verify:
                verify()
    except ReviewError:
        raise
    except (OSError, SQLAlchemyError, sqlite3.Error, ValueError):
        raise ReviewError("database_unavailable") from None
    finally:
        if engine is not None:
            engine.dispose()
