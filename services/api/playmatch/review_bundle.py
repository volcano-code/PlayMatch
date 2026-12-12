"""Closed, bounded JSON formats for collection and operator approval."""

import json
import re
from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path

from playmatch.catalog_import import MAX_FILE_BYTES, digest
from playmatch.metadata_http import validate_attempts
from playmatch.metadata_observation import known_fields
from playmatch.metadata_quality import safe_counts
from playmatch.providers.metadata_sources import render_steam_facts
from playmatch.review_collection import validate_item

CANDIDATE = "playmatch_metadata_candidate"
REVIEW = "playmatch_metadata_review"
POLICIES = {1: "steam-store-rawg-v1", 2: "steam-store-rawg-v2"}
ACTIONS = ("inserted", "updated", "preserved", "unchanged", "rejected")
_COMMON = {"kind", "schema_version", "policy", "sha256", "created_at"}


class ReviewError(ValueError):
    """Only fixed codes are safe to return to the operator."""


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ReviewError("duplicate_key")
        result[key] = value
    return result


def _check_json(value):
    # Also reject exponent overflow (1e999), unpaired surrogates and nested NaN.
    data = json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    if len(data.encode()) > MAX_FILE_BYTES:
        raise ReviewError("file_too_large")


def read_json(path: Path) -> dict:
    with path.open("rb") as handle:
        raw = handle.read(MAX_FILE_BYTES + 1)
    if len(raw) > MAX_FILE_BYTES:
        raise ReviewError("file_too_large")
    try:
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
        _check_json(data)
        if not isinstance(data, dict):
            raise ReviewError("invalid_json")
        return data
    except ReviewError:
        raise
    except (ValueError, RecursionError, OverflowError):
        raise ReviewError("invalid_json") from None


def check_key(key):
    if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,100}", key):
        raise ReviewError("invalid_key")


def timestamp(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo != UTC or parsed.isoformat() != value:
        raise ReviewError("invalid_timestamp")
    return parsed


def _expiry(items, created, seconds):
    earliest = min(
        (timestamp(item["observed_at"]) for item in items if "error" not in item),
        default=created,
    )
    return (earliest + timedelta(seconds=seconds)).isoformat()


def seal(kind, **fields):
    version = fields["candidate"]["schema_version"] if kind == REVIEW else 2
    data = {
        "kind": kind,
        "schema_version": version,
        "policy": POLICIES[version],
        "created_at": datetime.now(UTC).isoformat(),
        **fields,
    }
    return {**data, "sha256": digest(data)}


def _check_header(obj, kind, fields):
    if (
        set(obj) != _COMMON | fields
        or obj["kind"] != kind
        or type(obj["schema_version"]) is not int
        or obj["schema_version"] not in POLICIES
        or obj["policy"] != POLICIES[obj["schema_version"]]
    ):
        raise ReviewError("unsupported_bundle")
    if digest({k: v for k, v in obj.items() if k != "sha256"}) != obj["sha256"]:
        raise ReviewError("digest_mismatch")
    created = timestamp(obj["created_at"])
    if created > datetime.now(UTC):
        raise ReviewError("future_observation")
    return created


def _coverage(items):
    steam, rawg = Counter(), Counter()
    for item in items:
        if "error" in item:
            continue
        facts = item["facts"]
        primary = render_steam_facts(
            {"steam_store": facts["steam_store"]}, item["observed_at"], review=True
        )["payload"]
        steam.update(known_fields(primary))
        if supplement := facts.get("rawg"):
            payload = item["payload"]
            genres = set(supplement["genres"])
            if genres.intersection(payload["genres"]):
                rawg["genres"] += 1
            if genres.union(supplement["tags"]).intersection(payload["themes"]):
                rawg["themes"] += 1
            if primary["horror"] == "unknown" and payload["horror"] == "yes":
                rawg["horror"] += 1
    return {"steam_store": steam, "rawg": rawg}


def _valid_steam_requests(version, row, total):
    if version == 1:
        return row["requests"] == 1
    # Transport/protocol errors abort the entire collection at the failing request.
    if row["failed"]:
        return row["failed"] == 1 and row["accepted"] == 0 and 1 <= row["requests"] <= total
    return row["requests"] == total


def _check_observations(obj):
    observations = obj["observations"]
    items = obj["items"]
    accepted = sum("error" not in item for item in items)
    supplemented = sum(len(item.get("sources", [])) == 2 for item in items)
    expected = {"steam_store": accepted}
    if obj["provider"] == "steam_rawg":
        expected["rawg"] = supplemented
    elif obj["provider"] != "steam_store" or supplemented:
        raise ReviewError("invalid_provider")
    if obj["scope"] != "collection" or set(observations) != expected.keys():
        raise ReviewError("invalid_observations")
    coverage = _coverage(items)
    for provider, count in expected.items():
        row = observations[provider]
        safe = safe_counts(row)
        requests = sum(v for k, v in safe["reasons"].items() if k.startswith("request:"))
        records = sum(v for k, v in safe["reasons"].items() if k.startswith("record:"))
        if (
            digest(row) != digest(safe)
            or row["fields"] != coverage[provider]
            or row["failed"] != requests
            or row["rejected"] + row["skipped"] != records
            or row["accepted"] != count
            or row["accepted"] + row["rejected"] + row["skipped"] != len(items)
            or row["succeeded"] + row["failed"] != row["requests"]
            or row["auth_requests"] != 0
            or row["duration_ms_total"] < row["duration_ms_max"]
            or (
                provider == "steam_store"
                and (
                    not _valid_steam_requests(obj["schema_version"], row, len(items))
                    or row["skipped"]
                    or (count and not row["succeeded"])
                    or {k: v for k, v in row["reasons"].items() if k.startswith("record:")}
                    != Counter("record:" + item["error"] for item in items if "error" in item)
                )
            )
            or (
                provider == "rawg"
                and (row["skipped"] != len(items) - accepted or row["succeeded"] < 3 * count)
            )
            or (provider == "rawg" and not 3 * count <= row["requests"] <= 5 * len(items))
        ):
            raise ReviewError("invalid_observations")


def _check_candidate(obj):
    fields = {"mode", "provider", "scope", "observations", "items", "refresh_seconds", "expires_at"}
    if obj.get("schema_version") == 2:
        fields.add("http_attempts")
    created = _check_header(obj, CANDIDATE, fields)
    items, seconds = obj["items"], obj["refresh_seconds"]
    if (
        obj["mode"] not in {"synthetic", "live"}
        or type(seconds) is not int
        or not 3600 <= seconds <= 2592000
        or not isinstance(items, list)
        or not 1 <= len(items) <= 10
    ):
        raise ReviewError("invalid_candidate")
    ids = set()
    for item in items:
        validate_item(item)
        if item["appid"] in ids:
            raise ReviewError("duplicate_appid")
        ids.add(item["appid"])
        if "error" not in item and timestamp(item["observed_at"]) > created:
            raise ReviewError("future_observation")
    if obj["expires_at"] != _expiry(items, created, seconds):
        raise ReviewError("invalid_expiry")
    _check_observations(obj)
    if obj["schema_version"] == 2:
        validate_attempts(obj["http_attempts"], obj["observations"], items)
    return created


def validate_bundle(obj: dict, *, review: bool = False) -> None:
    try:
        _check_json(obj)
        if not review:
            _check_candidate(obj)
            return
        created = _check_header(obj, REVIEW, {"key", "target_id", "candidate", "plan"})
        check_key(obj["key"])
        if not re.fullmatch("[a-f0-9]{32}", obj["target_id"]):
            raise ReviewError("invalid_target")
        if _check_candidate(obj["candidate"]) > created:
            raise ReviewError("invalid_timestamp")
        if obj["schema_version"] != obj["candidate"]["schema_version"]:
            raise ReviewError("unsupported_bundle")
        # The full plan, including every precondition, must also match a recomputation
        # under lock. Never take a write decision from the submitted plan.
        plan = obj["plan"]
        items = obj["candidate"]["items"]
        if not isinstance(plan, list) or len(plan) != len(items):
            raise ReviewError("invalid_plan")
        for row, item in zip(plan, items, strict=True):
            if row["appid"] != item["appid"] or row["action"] not in ACTIONS:
                raise ReviewError("invalid_plan")
    except ReviewError:
        raise
    except (
        ValueError,
        TypeError,
        AttributeError,
        KeyError,
        IndexError,
        OverflowError,
        RecursionError,
    ):
        raise ReviewError("invalid_bundle") from None


def make_candidate(
    items: list[dict],
    observations: dict,
    *,
    mode: str,
    provider: str,
    attempts: list[dict],
    refresh_seconds: int = 604800,
) -> dict:
    created = datetime.now(UTC)
    try:
        candidate = seal(
            CANDIDATE,
            created_at=created.isoformat(),
            mode=mode,
            provider=provider,
            scope="collection",
            observations=observations,
            http_attempts=attempts,
            items=items,
            refresh_seconds=refresh_seconds,
            expires_at=_expiry(items, created, refresh_seconds),
        )
        validate_bundle(candidate)
        return candidate
    except ReviewError:
        raise
    except (ValueError, TypeError, AttributeError, KeyError, OverflowError, RecursionError):
        raise ReviewError("invalid_candidate") from None
