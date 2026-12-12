"""Private PlayMatch PostgreSQL 17 backups and fresh-database restores via Docker."""

import argparse
import hashlib
import json
import os
import re
import secrets
import stat
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

DUMP = "playmatch-backup.dump"
MANIFEST = "playmatch-backup.json"
REVISIONS = ("0011", "0012", "0013")
ACCOUNT_CHALLENGES = "public.account_challenges"
HEARTBEATS = "public.recommendation_worker_heartbeats"
REPOSITORY = Path(__file__).resolve().parents[1]
CONNECTION = ["--host=/var/run/postgresql", "--port=5432", "--username=playmatch", "--no-password"]
FIELDS = {
    "schema_version",
    "postgres_major",
    "source_database",
    "revision",
    "created_utc",
    "archive",
    "archive_bytes",
    "archive_sha256",
    "excluded_table_data",
}


class BackupError(Exception):
    """Only static error codes can reach the terminal."""


def require(condition, code):
    if not condition:
        raise BackupError(code)


def database_name(value, *, target=False):
    prefix = (
        r"playmatch_restore_[a-z0-9][a-z0-9_]*" if target else r"playmatch(?:_[a-z0-9][a-z0-9_]*)?"
    )
    require(
        isinstance(value, str) and len(value) <= 63 and re.fullmatch(prefix, value),
        "invalid_database_name",
    )
    return value


def docker(container, command, *, failure, sql=None, stdin=None, stdout=subprocess.DEVNULL):
    require(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", container), "invalid_container")
    # No shell, terminal, DSN or password. SQL and archive contents only travel on pipes.
    result = subprocess.run(
        ["docker", "exec", "-i", "--user", "postgres", container, *command],
        stdin=stdin if stdin is not None else (None if sql else subprocess.DEVNULL),
        input=sql.encode() if sql else None,
        stdout=stdout,
        stderr=subprocess.DEVNULL,
        timeout=3600,
        check=False,
    )
    require(result.returncode == 0, failure)
    return result.stdout


def query(container, database, sql, failure="postgres_probe_failed"):
    output = docker(
        container,
        [
            "psql",
            *CONNECTION,
            "--dbname",
            database,
            "-X",
            "-qAt",
            "--set=ON_ERROR_STOP=1",
            "--file=-",
        ],
        sql=sql,
        stdout=subprocess.PIPE,
        failure=failure,
    )
    return output.strip()


def revision(container, database):
    result = query(
        container,
        database,
        f"""SELECT current_setting('server_version_num')::int / 10000,
                  version_num,
                  to_regclass('public.games') IS NOT NULL
                  AND to_regclass('public.runs') IS NOT NULL
                  AND to_regclass('public.run_events') IS NOT NULL
                  AND (version_num = '0011' OR to_regclass('{HEARTBEATS}') IS NOT NULL)
                  AND (version_num <> '0013' OR to_regclass('{ACCOUNT_CHALLENGES}') IS NOT NULL)
           FROM public.alembic_version;""",
    )
    for version in REVISIONS:
        if result == f"17|{version}|t".encode():
            return version
    raise BackupError("unsupported_postgres_or_schema")


def excluded_data(version):
    if version == "0013":
        return [HEARTBEATS, ACCOUNT_CHALLENGES]
    return [HEARTBEATS] if version == "0012" else []


def check_heartbeats(container, database, *, present):
    exists = query(container, database, f"SELECT EXISTS (SELECT 1 FROM {HEARTBEATS});")
    require(exists == (b"t" if present else b"f"), "unexpected_worker_heartbeat_state")


@contextmanager
def private_directory(directory, *, create=False):
    if create:
        require(not directory.resolve().is_relative_to(REPOSITORY), "backup_inside_repository")
        directory.mkdir(mode=0o700, exist_ok=False)
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        require(
            info.st_uid == os.getuid() and stat.S_IMODE(info.st_mode) == 0o700,
            "unsafe_directory",
        )
        yield fd
    finally:
        os.close(fd)


@contextmanager
def private_file(directory_fd, name, *, create=False):
    flags = os.O_CREAT | os.O_EXCL | os.O_RDWR if create else os.O_RDONLY
    fd = os.open(name, flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600, dir_fd=directory_fd)
    with os.fdopen(fd, "w+b" if create else "rb") as stream:
        info = os.fstat(fd)
        require(
            stat.S_ISREG(info.st_mode)
            and info.st_nlink == 1
            and info.st_uid == os.getuid()
            and stat.S_IMODE(info.st_mode) == 0o600,
            "unsafe_backup_file",
        )
        yield stream
        if create:
            stream.flush()
            os.fsync(fd)


def archive_info(stream, copy=None):
    stream.seek(0)
    require(stream.read(5) == b"PGDMP", "invalid_archive")
    stream.seek(0)
    sha = hashlib.sha256()
    size = 0
    while chunk := stream.read(1024 * 1024):
        sha.update(chunk)
        size += len(chunk)
        if copy is not None:
            copy.write(chunk)
    return size, sha.hexdigest()


def canonical(data):
    return (
        json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n"
    ).encode()


def backup(container, directory, database="playmatch"):
    database_name(database)
    with private_directory(directory, create=True) as directory_fd:
        version = revision(container, database)
        started = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        with private_file(directory_fd, DUMP, create=True) as archive:
            docker(
                container,
                [
                    "pg_dump",
                    *CONNECTION,
                    "--dbname",
                    database,
                    "--format=custom",
                    "--no-owner",
                    "--no-privileges",
                    *[f"--exclude-table-data={table}" for table in excluded_data(version)],
                ],
                stdout=archive,
                failure="dump_failed",
            )
            size, digest = archive_info(archive)
            archive.seek(0)
            # Decode all sections, including compressed table data, before publishing.
            docker(
                container,
                ["pg_restore", "--format=custom", "--file=/dev/null", "--exit-on-error"],
                stdin=archive,
                failure="archive_decode_failed",
            )
        require(revision(container, database) == version, "schema_changed_during_backup")
        document = canonical(
            {
                "schema_version": 1,
                "postgres_major": 17,
                "source_database": database,
                "revision": version,
                "created_utc": started,
                "archive": DUMP,
                "archive_bytes": size,
                "archive_sha256": digest,
                "excluded_table_data": excluded_data(version),
            }
        )
        # A failed dump has no valid manifest. Never reuse the directory for a retry.
        with private_file(directory_fd, MANIFEST, create=True) as manifest:
            manifest.write(document)
        os.fsync(directory_fd)
    # Persist the entry for the new bundle directory as well as its contents.
    parent = os.open(directory.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(parent)
    finally:
        os.close(parent)
    return hashlib.sha256(document).hexdigest()


def verify(directory, manifest_sha256, *, copy=None):
    with private_directory(directory) as directory_fd:
        with private_file(directory_fd, MANIFEST) as stream:
            raw = stream.read(4097)
        require(
            len(raw) <= 4096 and hashlib.sha256(raw).hexdigest() == manifest_sha256,
            "manifest_digest_mismatch",
        )
        doc = json.loads(raw)
        require(
            isinstance(doc, dict)
            and doc.keys() == FIELDS
            and canonical(doc) == raw
            and type(doc["schema_version"]) is int
            and doc["schema_version"] == 1
            and type(doc["postgres_major"]) is int
            and doc["postgres_major"] == 17
            and doc["revision"] in REVISIONS
            and doc["excluded_table_data"] == excluded_data(doc["revision"])
            and doc["archive"] == DUMP
            and isinstance(doc["created_utc"], str)
            and re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", doc["created_utc"])
            and type(doc["archive_bytes"]) is int,
            "invalid_manifest",
        )
        database_name(doc["source_database"])
        with private_file(directory_fd, DUMP) as archive:
            size, digest = archive_info(archive, copy)
        require(
            (size, digest) == (doc["archive_bytes"], doc["archive_sha256"]),
            "archive_digest_mismatch",
        )
    return doc


def restore(container, directory, manifest_sha256, target):
    database_name(target, target=True)
    # Restore exactly the bytes checked, even if the original file changes later.
    # Do not silently fall back to a different disk for a configured TMPDIR.
    with tempfile.TemporaryFile(dir=os.environ.get("TMPDIR")) as checked:
        doc = verify(directory, manifest_sha256, copy=checked)
        checked.seek(0)
        require(target != doc["source_database"], "source_is_target")
        major = query(
            container, "postgres", "SELECT current_setting('server_version_num')::int / 10000;"
        )
        require(major == b"17", "unsupported_postgres")
        # CREATE itself arbitrates collisions. No existing database is a restore destination.
        query(
            container,
            "postgres",
            f'CREATE DATABASE "{target}" WITH TEMPLATE template0;',
            "create_failed_new_database_required",
        )
        docker(
            container,
            [
                "pg_restore",
                *CONNECTION,
                "--dbname",
                target,
                "--format=custom",
                "--no-owner",
                "--no-privileges",
                "--single-transaction",
                "--exit-on-error",
            ],
            stdin=checked,
            failure="restore_failed_isolate_target",
        )
    require(revision(container, target) == doc["revision"], "restored_schema_mismatch")
    if doc["revision"] == "0013":
        empty = query(container, target, f"SELECT NOT EXISTS (SELECT 1 FROM {ACCOUNT_CHALLENGES});")
        require(empty == b"t", "restored_challenges_not_empty")
    if doc["revision"] in {"0012", "0013"}:
        check_heartbeats(container, target, present=False)


def fixture_snapshot(container, database):
    # Small disposable fixtures only. No row bodies or hashes are printed.
    sql = """
        SELECT EXISTS (SELECT 1 FROM public.games),
               EXISTS (SELECT 1 FROM public.runs r
                       WHERE r.status='completed' AND json_array_length(r.results)>0
                       AND EXISTS (SELECT 1 FROM public.run_events e
                                   WHERE e.run_id=r.id AND e.event='done'));
    """
    for table in ("games", "runs", "run_events"):
        sql += f"""
            SELECT encode(sha256(convert_to(jsonb_agg(to_jsonb(t) ORDER BY id)::text, 'UTF8')), 'hex')
            FROM public.{table} t;
        """
    snapshot = query(container, database, sql)
    require(re.fullmatch(rb"t\|t(?:\n[0-9a-f]{64}){3}", snapshot), "completed_fixture_required")
    return snapshot


def drill(container):
    if revision(container, "playmatch") in {"0012", "0013"}:
        check_heartbeats(container, "playmatch", present=True)
    before = fixture_snapshot(container, "playmatch")
    target = "playmatch_restore_" + secrets.token_hex(8)
    with tempfile.TemporaryDirectory(
        prefix="playmatch-drill-", dir=os.environ.get("TMPDIR")
    ) as temp:
        directory = Path(temp) / "private"
        digest = backup(container, directory)
        restore(container, directory, digest, target)
        require(fixture_snapshot(container, target) == before, "restored_fixture_mismatch")
        require(fixture_snapshot(container, "playmatch") == before, "source_fixture_changed")
    return target


class Parser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, "Invalid arguments. See --help.\n")


def main(argv=None):
    parser = Parser(description=__doc__, allow_abbrev=False)
    actions = parser.add_subparsers(dest="action", required=True)
    for name in ("backup", "verify", "restore", "drill"):
        cmd = actions.add_parser(name, allow_abbrev=False)
        if name != "verify":
            cmd.add_argument("--container", required=True)
        if name != "drill":
            cmd.add_argument("--directory", type=Path, required=True)
        if name in ("verify", "restore"):
            cmd.add_argument("--manifest-sha256", required=True)
        if name == "backup":
            cmd.add_argument("--database", default="playmatch")
        if name == "restore":
            cmd.add_argument("--target", required=True)
        if name == "drill":
            cmd.add_argument("--disposable", required=True, action="store_true")
    args = parser.parse_args(argv)
    result = {"action": args.action, "status": "ok"}
    try:
        if args.action == "backup":
            result["manifest_sha256"] = backup(args.container, args.directory, args.database)
        elif args.action == "verify":
            verify(args.directory, args.manifest_sha256)
        elif args.action == "restore":
            restore(args.container, args.directory, args.manifest_sha256, args.target)
        else:
            drill(args.container)
    except BackupError as error:
        print(json.dumps({"error": str(error)}), file=sys.stderr)
        return 1
    except (OSError, ValueError, RecursionError, subprocess.SubprocessError):
        print('{"error":"backup_io_or_format_failure"}', file=sys.stderr)
        return 1
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
