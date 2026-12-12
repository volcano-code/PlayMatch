"""Prepare a disposable sample database from release games and exact Store identities.

The featured list supplies limited, independent evidence for a sample. It is not
a completed GetAppList traversal and cannot advance an official discovery cursor.
"""

import hashlib
import json
import os
import re
import time
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx
from sqlalchemy.engine import URL
from sqlalchemy.exc import SQLAlchemyError

from playmatch.catalog_collect import write_review
from playmatch.catalog_import import MAX_FILE_BYTES, digest
from playmatch.catalog_seed import load_release
from playmatch.database import Database
from playmatch.metadata_enrichment import source_hash
from playmatch.models import GameRecord, MetadataReviewTarget, SteamDirectoryApp
from playmatch.providers.metadata_sources import MAX_APPIDS_PER_BATCH
from playmatch.providers.steam_catalog import MAX_APPID
from playmatch.steam_sync import normalize_name

FEATURED_URL = "https://store.steampowered.com/api/featured"
_SENSITIVE = re.compile(r"://|(?:token|api[_-]?key|key|password|secret)\s*=|bearer\s+\S+", re.I)


class SampleError(ValueError):
    """Only fixed public error codes may cross the CLI boundary."""


def sample_target_id(manifest: dict) -> str:
    """Bind the sample's random identity and complete preparation evidence to the catalog."""
    nonce = manifest.get("nonce")
    if not isinstance(nonce, str) or not re.fullmatch("[0-9a-f]{32}", nonce):
        raise SampleError("invalid_nonce")
    return digest({key: value for key, value in manifest.items() if key != "target_id"})[:32]


def _unique_keys(pairs):
    row = {}
    for key, value in pairs:
        if key in row:
            raise SampleError("invalid_featured")
        row[key] = value
    return row


def _featured(raw: bytes, requested: set[int]) -> dict[int, str]:
    if len(raw) > MAX_FILE_BYTES:
        raise SampleError("response_limit")
    try:
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_keys)
        # Reject non-finite numbers and lone surrogates, also in ignored fields.
        json.dumps(data, allow_nan=False, ensure_ascii=False).encode()
    except (ValueError, RecursionError, OverflowError):
        raise SampleError("invalid_featured") from None
    if (
        not isinstance(data, dict)
        or type(data.get("status")) is not int
        or data["status"] != 1
        or not isinstance(data.get("featured_win"), list)
        or len(data["featured_win"]) > 1000
    ):
        raise SampleError("invalid_featured")
    matches = {}
    for row in data["featured_win"]:
        if not isinstance(row, dict) or type(row.get("id")) is not int:
            raise SampleError("invalid_featured")
        appid = row["id"]
        if appid not in requested:
            continue
        if appid in matches:
            raise SampleError("ambiguous_identity")
        if type(row.get("type")) is not int or row["type"] != 0:
            raise SampleError("unsupported_identity")
        name = row.get("name")
        if (
            not isinstance(name, str)
            or not 1 <= len(name) <= 1024
            or not name.strip()
            or not name.isprintable()
            or _SENSITIVE.search(normalize_name(name))
        ):
            raise SampleError("invalid_name")
        matches[appid] = name.strip()
    return matches


def _fetch() -> bytes:
    deadline = time.monotonic() + 20
    try:
        with httpx.Client(trust_env=False, follow_redirects=False, timeout=10) as client:
            with client.stream(
                "GET",
                FEATURED_URL,
                params={"l": "english", "cc": "us"},
                headers={"Accept": "application/json", "Accept-Encoding": "identity"},
            ) as response:
                if response.status_code == 429:
                    raise SampleError("rate_limited")
                if response.status_code != 200:
                    raise SampleError("upstream_unavailable")
                body = bytearray()
                for chunk in response.iter_bytes():
                    if len(body) + len(chunk) > MAX_FILE_BYTES or time.monotonic() > deadline:
                        raise SampleError("response_limit")
                    body.extend(chunk)
                return bytes(body)
    except httpx.HTTPError:
        raise SampleError("network_unavailable") from None


def _prepare(directory, appids, live, fixture):
    release = {row["steam_app_id"]: row for row in load_release()}
    requested = set(appids) - release.keys()
    matches = {}
    response = None
    if requested:
        if live:
            body = _fetch()
        else:
            with fixture.open("rb") as handle:
                body = handle.read(MAX_FILE_BYTES + 1)
        observed = datetime.now(UTC)
        matches = _featured(body, requested)
        response = {
            "status_code": 200 if live else None,
            "bytes": len(body),
            "sha256": hashlib.sha256(body).hexdigest(),
            "observed_at": observed.isoformat(),
        }

    items = []
    db = Database(URL.create("sqlite", database=str(directory / "sample.db")))
    try:
        db.migrate()
        with db.sessions() as session, session.begin():
            target = session.get(MetadataReviewTarget, 1)
            for appid in appids:
                item = {"appid": appid, "source": "missing", "source_hash": None}
                if appid in release:
                    game = release[appid]
                    session.add(GameRecord(id=game["id"], title=game["title"], payload=game))
                    item["source"] = "curated_release"
                elif appid in matches:
                    name = matches[appid]
                    row = SteamDirectoryApp(
                        appid=appid,
                        name=name,
                        name_normalized=normalize_name(name)[:512],
                        first_seen=observed.timestamp(),
                        last_seen=observed.timestamp(),
                    )
                    session.add(row)
                    item.update(source="steam_store_featured", source_hash=source_hash(row))
                items.append(item)
            # Reuse the migration's fresh UUID once, before any review exists.
            manifest = {
                "schema_version": 1,
                "mode": "live" if live else "synthetic",
                "official_sync": False,
                "nonce": target.target_id,
                "created_at": datetime.now(UTC).isoformat(),
                "requests": int(live and bool(requested)),
                "response": response,
                "items": items,
            }
            target.target_id = sample_target_id(manifest)
            manifest["target_id"] = target.target_id
    finally:
        db.close()
    return manifest


def prepare_sample(
    output_dir: Path, appids: list[int], *, live: bool = False, fixture: Path | None = None
) -> dict:
    """Reserve a new directory before any HTTP. Publish identities.json last."""
    if type(live) is not bool or live == (fixture is not None):
        raise SampleError("invalid_mode")
    if (
        not isinstance(appids, list)
        or not 1 <= len(appids) <= MAX_APPIDS_PER_BATCH
        or not all(type(appid) is int and 0 < appid <= MAX_APPID for appid in appids)
        or len(set(appids)) != len(appids)
    ):
        raise SampleError("invalid_appids")
    try:
        output_dir.mkdir(mode=0o700)
    except FileExistsError:
        raise SampleError("output_exists") from None
    except OSError:
        raise SampleError("file_error") from None

    try:
        with TemporaryDirectory(dir=output_dir) as staging:
            path = Path(staging)
            report = _prepare(path, list(appids), live, fixture)
            # Closing the sole SQLite connection checkpoints the private WAL.
            database = output_dir / "sample.db"
            os.link(path / "sample.db", database)
            try:
                write_review(output_dir / "identities.json", report)
            except Exception:
                if database.samefile(path / "sample.db"):
                    database.unlink()
                raise
            return report
    except SampleError:
        raise
    except OSError:
        raise SampleError("file_error") from None
    except (SQLAlchemyError, ValueError):
        raise SampleError("sample_unavailable") from None
    finally:
        # A failed call may remove its own empty reservation, never someone else's files.
        with suppress(OSError):
            output_dir.rmdir()
