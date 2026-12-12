"""Synthetic I/O tests. The container CI job separately exercises real PostgreSQL."""

import hashlib
import json
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from scripts import backup_postgres as tool  # noqa: E402

CONTAINER = "fixture-db-1"
TARGET = "playmatch_restore_fixture"
ARCHIVE = b"PGDMP\x00synthetic-private-data\xff"
SNAPSHOT = b"t|t" + (b"\n" + b"a" * 64) * 3


class Docker:
    def __init__(self):
        self.calls = []
        self.revision = b"17|0012|t"
        self.major = b"17"
        self.failure = None
        self.restored = []
        self.snapshots = [SNAPSHOT] * 3
        self.source_heartbeat = b"t"
        self.target_heartbeat = b"f"
        self.empty_challenges = b"t"

    def __call__(self, argv, *, stdin, input, stdout, stderr, timeout, check):
        assert argv[:6] == ["docker", "exec", "-i", "--user", "postgres", CONTAINER]
        assert stderr == subprocess.DEVNULL and timeout == 3600
        assert all("private" not in arg and "://" not in arg for arg in argv)
        assert not {"--clean", "--create", "--if-exists"} & set(argv)
        assert not any(
            word in (input or b"").upper() for word in [b"DROP ", b"DELETE ", b"TRUNCATE "]
        )
        cmd = argv[6]
        data = b""
        if cmd == "psql":
            assert "-X" in argv and "--set=ON_ERROR_STOP=1" in argv
            assert "--host=/var/run/postgresql" in argv and stdout == subprocess.PIPE
            if b"CREATE DATABASE" in input:
                cmd = "create"
                assert argv[argv.index("--dbname") + 1] == "postgres"
                assert b"WITH TEMPLATE template0" in input
            elif b"alembic_version" in input:
                cmd, data = "schema", self.revision
            elif b"account_challenges" in input:
                cmd, data = "challenges", self.empty_challenges
            elif b"jsonb_agg" in input:
                cmd, data = "snapshot", self.snapshots.pop(0)
            elif b"recommendation_worker_heartbeats" in input:
                cmd = "heartbeat"
                data = self.source_heartbeat if "playmatch" in argv else self.target_heartbeat
            else:
                cmd, data = "major", self.major
        elif cmd == "pg_dump":
            assert "--format=custom" in argv and "--no-password" in argv
            excluded = "--exclude-table-data=public.recommendation_worker_heartbeats" in argv
            assert excluded == (self.revision in (b"17|0012|t", b"17|0013|t"))
            assert ("--exclude-table-data=public.account_challenges" in argv) == (
                self.revision == b"17|0013|t"
            )
            stdout.write(ARCHIVE)
        else:
            assert cmd == "pg_restore" and stdout == subprocess.DEVNULL
            assert "--exit-on-error" in argv and "--format=custom" in argv
            if "--file=/dev/null" in argv:
                cmd = "decode"
                assert stdin.read() == ARCHIVE
            else:
                assert {"--no-owner", "--no-privileges", "--single-transaction"} <= set(argv)
                self.restored.append((argv[argv.index("--dbname") + 1], stdin.read()))
        self.calls.append(cmd)
        return subprocess.CompletedProcess(argv, int(self.failure == cmd), data + b"\n", ARCHIVE)


@pytest.fixture
def docker(monkeypatch, tmp_path):
    mock = Docker()
    monkeypatch.setattr(tool.subprocess, "run", mock)
    monkeypatch.setattr(tool.tempfile, "tempdir", str(tmp_path))
    return mock


@pytest.fixture
def bundle(docker, tmp_path):
    path = tmp_path / "new"
    digest = tool.backup(CONTAINER, path)
    assert docker.calls == ["schema", "pg_dump", "decode", "schema"]
    docker.calls.clear()
    return path, digest


def test_private_roundtrip_no_overwrite_or_sensitive_output(docker, tmp_path, capsys):
    path = tmp_path / "backup"
    common = ["--container", CONTAINER, "--directory", str(path)]
    assert tool.main(["backup", *common]) == 0
    output = capsys.readouterr().out
    assert "private" not in output
    digest = json.loads(output)["manifest_sha256"]
    assert stat.S_IMODE(path.stat().st_mode) == 0o700
    assert {p.name for p in path.iterdir()} == {tool.DUMP, tool.MANIFEST}
    assert all(stat.S_IMODE(p.stat().st_mode) == 0o600 for p in path.iterdir())
    assert digest == hashlib.sha256((path / tool.MANIFEST).read_bytes()).hexdigest()
    docker.calls.clear()
    assert tool.main(["backup", *common]) == 1
    assert tool.main(["verify", "--directory", str(path), "--manifest-sha256", digest]) == 0
    manifest = tool.verify(path, digest)
    assert manifest["archive_sha256"] == hashlib.sha256(ARCHIVE).hexdigest()
    assert manifest["archive_bytes"] == len(ARCHIVE) and not docker.calls
    assert tool.main(["restore", *common, "--manifest-sha256", digest, "--target", TARGET]) == 0
    assert docker.calls == ["major", "create", "pg_restore", "schema", "heartbeat"]
    assert docker.restored == [(TARGET, ARCHIVE)]


def test_same_database_rejected_before_connecting(docker, tmp_path):
    path = tmp_path / "backup"
    digest = tool.backup(CONTAINER, path, TARGET)
    docker.calls.clear()
    with pytest.raises(tool.BackupError, match="source_is_target"):
        tool.restore(CONTAINER, path, digest, TARGET)
    assert docker.calls == []


def test_pre_upgrade_backup_keeps_existing_schema_without_heartbeat_table(docker, tmp_path):
    docker.revision = b"17|0011|t"
    path = tmp_path / "before_upgrade"
    digest = tool.backup(CONTAINER, path)
    assert tool.verify(path, digest)["excluded_table_data"] == []
    tool.restore(CONTAINER, path, digest, TARGET)
    assert "heartbeat" not in docker.calls


def test_0013_excludes_temporary_codes_and_verifies_empty_restore(docker, tmp_path):
    docker.revision = b"17|0013|t"
    directory = tmp_path / "with-codes"
    receipt = tool.backup(CONTAINER, directory)
    assert tool.verify(directory, receipt)["excluded_table_data"] == [
        tool.HEARTBEATS,
        tool.ACCOUNT_CHALLENGES,
    ]
    tool.restore(CONTAINER, directory, receipt, TARGET)
    assert docker.calls[-2:] == ["challenges", "heartbeat"]
    docker.empty_challenges = b"f"
    with pytest.raises(tool.BackupError, match="restored_challenges_not_empty"):
        tool.restore(CONTAINER, directory, receipt, TARGET + "_unsafe")


def test_reject_replayed_or_absent_fixture_heartbeat(bundle, docker):
    assert tool.verify(*bundle)["excluded_table_data"] == [tool.HEARTBEATS]
    docker.target_heartbeat = b"t"
    with pytest.raises(tool.BackupError, match="unexpected_worker_heartbeat_state"):
        tool.restore(CONTAINER, *bundle, TARGET)
    docker.source_heartbeat = b"f"
    docker.calls.clear()
    with pytest.raises(tool.BackupError, match="unexpected_worker_heartbeat_state"):
        tool.drill(CONTAINER)
    assert docker.calls == ["schema", "heartbeat"]


@pytest.mark.parametrize(
    "name",
    [
        "playmatch",
        "postgres",
        "template0",
        "playmatch_restore_",
        "playmatch_restore_a;SELECT",
        "playmatch_restore_" + "x" * 46,
        "--help",
        "playmatch_restore_foo\n",
        "postgresql://host/db",
    ],
)
def test_invalid_destinations_never_open_docker(bundle, docker, name):
    with pytest.raises(tool.BackupError, match="invalid_database_name"):
        tool.restore(CONTAINER, *bundle, name)
    assert not docker.calls


@pytest.mark.parametrize("container", ["--privileged", "localhost:5432", "x y", "", "x\n", "$db"])
def test_invalid_container_never_runs_command(bundle, docker, container):
    with pytest.raises(tool.BackupError, match="invalid_container"):
        tool.restore(container, *bundle, TARGET)
    assert not docker.calls


def test_no_backup_inside_repository_even_via_alias(tmp_path, docker, monkeypatch):
    project = tmp_path / "project"
    project.mkdir()
    alias = tmp_path / "alias"
    alias.symlink_to(project)
    monkeypatch.setattr(tool, "REPOSITORY", project)
    with pytest.raises(tool.BackupError, match="backup_inside_repository"):
        tool.backup(CONTAINER, alias / "backup")
    assert not docker.calls and not list(project.iterdir())


@pytest.mark.parametrize("failure", ["pg_dump", "decode", "schema"])
def test_failed_backup_never_publishes_manifest_or_error_detail(tmp_path, docker, capsys, failure):
    docker.failure = failure
    path = tmp_path / "new"
    assert tool.main(["backup", "--container", CONTAINER, "--directory", str(path)]) == 1
    captured = capsys.readouterr()
    assert not captured.out and "private" not in captured.err
    assert not (path / tool.MANIFEST).exists()


def test_failed_create_never_calls_restore_or_retries(bundle, docker):
    docker.failure = "create"
    with pytest.raises(tool.BackupError, match="create_failed_new_database_required"):
        tool.restore(CONTAINER, *bundle, TARGET)
    assert docker.calls == ["major", "create"]


def test_never_stage_private_backup_on_fallback_disk(bundle, docker, tmp_path, monkeypatch):
    monkeypatch.setenv("TMPDIR", str(tmp_path / "unavailable_encrypted_volume"))
    with pytest.raises(OSError):
        tool.restore(CONTAINER, *bundle, TARGET)
    assert not docker.calls


def test_changed_migration_during_dump_does_not_publish_manifest(tmp_path, docker, monkeypatch):
    versions = iter(("0011", "0012"))
    monkeypatch.setattr(tool, "revision", lambda *_: next(versions))
    docker.revision = b"17|0011|t"
    path = tmp_path / "drift"
    with pytest.raises(tool.BackupError, match="schema_changed_during_backup"):
        tool.backup(CONTAINER, path)
    assert not (path / tool.MANIFEST).exists()


def test_failed_restore_leaves_new_database_isolated(bundle, docker):
    docker.failure = "pg_restore"
    with pytest.raises(tool.BackupError, match="restore_failed_isolate_target"):
        tool.restore(CONTAINER, *bundle, TARGET)
    assert docker.calls == ["major", "create", "pg_restore"]


def test_reject_incompatible_postgres_or_migration(bundle, docker):
    docker.major = b"16"
    with pytest.raises(tool.BackupError, match="unsupported_postgres"):
        tool.restore(CONTAINER, *bundle, TARGET)
    assert docker.calls == ["major"]
    docker.major = b"17"
    docker.revision = b"17|0011|t"
    with pytest.raises(tool.BackupError, match="restored_schema_mismatch"):
        tool.restore(CONTAINER, *bundle, TARGET)


@pytest.mark.parametrize(
    "damage",
    [
        "archive",
        "receipt",
        "manifest",
        "filemode",
        "dirmode",
        "symlink",
        "dirlink",
        "hardlink",
        "fifo",
    ],
)
def test_reject_insecure_or_modified_backup_before_database_access(
    bundle, docker, tmp_path, damage
):
    path, digest = bundle
    archive = path / tool.DUMP
    if damage == "archive":
        archive.write_bytes(ARCHIVE[:-1])
    elif damage == "receipt":
        digest = "0" * 64
    elif damage == "manifest":
        (path / tool.MANIFEST).write_bytes(b"{}")
    elif damage == "filemode":
        archive.chmod(0o640)
    elif damage == "dirmode":
        path.chmod(0o755)
    elif damage == "symlink":
        saved = archive.rename(tmp_path / "copy")
        archive.symlink_to(saved)
    elif damage == "dirlink":
        original = path
        path = tmp_path / "link"
        path.symlink_to(original)
    elif damage == "hardlink":
        os.link(archive, tmp_path / "copy")
    else:
        archive.unlink()
        os.mkfifo(archive, mode=0o600)
    with pytest.raises((tool.BackupError, OSError)):
        tool.restore(CONTAINER, path, digest, TARGET)
    assert not docker.calls


@pytest.mark.parametrize(
    "field,value",
    [
        ("schema_version", True),
        ("revision", "0001"),
        ("postgres_major", 16),
        ("source_database", "-d"),
        ("archive", "../other"),
        ("unknown", True),
    ],
)
def test_reject_invalid_rehashed_manifests(bundle, docker, field, value):
    path, digest = bundle
    manifest = tool.verify(path, digest)
    manifest[field] = value
    raw = tool.canonical(manifest)
    (path / tool.MANIFEST).write_bytes(raw)
    with pytest.raises(tool.BackupError):
        tool.restore(CONTAINER, path, hashlib.sha256(raw).hexdigest(), TARGET)
    assert not docker.calls


def test_restores_checked_bytes_if_original_is_replaced(bundle, docker, monkeypatch):
    query = tool.query

    def swap(*args, **kwargs):
        (bundle[0] / tool.DUMP).write_bytes(b"replaced")
        return query(*args, **kwargs)

    monkeypatch.setattr(tool, "query", swap)
    tool.restore(CONTAINER, *bundle, TARGET)
    assert docker.restored == [(TARGET, ARCHIVE)]


def test_disposable_drill_requires_opt_in_and_validates_new_database(docker, tmp_path):
    command = ["drill", "--container", CONTAINER]
    with pytest.raises(SystemExit) as error:
        tool.main(command)
    assert error.value.code == 2 and not docker.calls
    assert tool.main([*command, "--disposable"]) == 0
    assert docker.calls.count("snapshot") == 3 and not list(tmp_path.iterdir())
    assert docker.restored[0][0].startswith("playmatch_restore_")


@pytest.mark.parametrize("index", [0, 1, 2])
def test_drill_requires_completed_fixture_and_identical_fingerprints(docker, index):
    docker.snapshots[index] = b"f|f" if index == 0 else SNAPSHOT.replace(b"a", b"b")
    with pytest.raises(tool.BackupError):
        tool.drill(CONTAINER)
    if index == 0:
        assert docker.calls == ["schema", "heartbeat", "snapshot"]
