"""Reconcile an approved sample with its current SQLite rows, without HTTP or writes."""

import re
from collections import Counter
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.engine import URL

from playmatch.catalog_import import digest
from playmatch.catalog_search import search_fields
from playmatch.catalog_seed import load_release
from playmatch.metadata_enrichment import source_hash
from playmatch.metadata_observation import COVERAGE_FIELDS, known_fields
from playmatch.metadata_review import review_state
from playmatch.models import (
    GameSearchTerm,
    MetadataReviewReceipt,
    SteamDirectoryApp,
)
from playmatch.review_bundle import ACTIONS, ReviewError, read_json, timestamp, validate_bundle
from playmatch.review_database import catalog_session
from playmatch.sample_catalog import sample_target_id
from playmatch.search_terms import postings
from playmatch.steam_sync import normalize_name


def _identities(manifest, target_id, mode):
    if (
        manifest["mode"] != mode
        or manifest["target_id"] != target_id
        or sample_target_id(manifest) != target_id
        or manifest["official_sync"] is not False
        or type(manifest["schema_version"]) is not int
        or manifest["schema_version"] != 1
        or not isinstance(manifest["items"], list)
        or not 1 <= len(manifest["items"]) <= 10
    ):
        raise ReviewError("sample_mismatch")
    rows = {}
    for row in manifest["items"]:
        appid = row["appid"]
        if (
            type(appid) is not int
            or appid in rows
            or not 1 <= appid <= 4294967295
            or row["source"] not in {"curated_release", "steam_store_featured", "missing"}
        ):
            raise ReviewError("sample_mismatch")
        rows[appid] = row
    featured = any(row["source"] != "curated_release" for row in rows.values())
    requests = int(featured and mode == "live")
    if type(manifest["requests"]) is not int or manifest["requests"] != requests:
        raise ReviewError("sample_mismatch")
    response = manifest["response"]
    if featured:
        if not (
            response["status_code"] == (200 if requests else None)
            and re.fullmatch("[0-9a-f]{64}", response["sha256"])
            and type(response["bytes"]) is int
            and 0 < response["bytes"] <= 2_000_000
        ):
            raise ReviewError("sample_mismatch")
    elif response is not None:
        raise ReviewError("sample_mismatch")
    return rows, requests, response["sha256"] if response else None


def _verify_receipt(session, review):
    receipt = session.get(MetadataReviewReceipt, review["key"])
    if not receipt or receipt.content_hash != review["sha256"]:
        raise ReviewError("receipt_missing_or_mismatched")
    actions = Counter(row["action"] for row in review["plan"])
    totals = {key: actions[key] for key in ACTIONS}
    expected = {
        "key": review["key"],
        "mode": review["candidate"]["mode"],
        "sha256": review["sha256"],
        "applied_at": timestamp(receipt.created_at).isoformat(),
        **totals,
    }
    if digest(receipt.report) != digest(expected):
        raise ReviewError("receipt_missing_or_mismatched")
    return totals, expected["applied_at"]


def _verify_game(session, item, plan, curated, app):
    games, source_rows, current = review_state(session, item, app)
    if plan["action"] not in {"inserted", "updated"} and current != plan["preconditions"]:
        raise ReviewError("catalog_mismatch")
    if plan["action"] == "rejected" and not curated:
        # There is no approved replacement payload to check against in this case.
        return None
    if len(games) != 1 or games[0].id != f"steam-{item['appid']}":
        raise ReviewError("catalog_mismatch")
    game = games[0]
    expected = curated or item["payload"]
    if (
        digest(game.payload) != digest(expected)
        or game.title != expected["title"]
        or game.metadata_origin != ("manual" if curated else "provider_auto")
        or game.recommendation_blocked
        or (game.search_text, game.search_themes) != search_fields(expected)
        or (curated and game.metadata_valid_until is not None)
        or (
            plan["valid_until"]
            and game.metadata_valid_until != timestamp(plan["valid_until"]).timestamp()
        )
    ):
        raise ReviewError("catalog_mismatch")
    sources = {
        s.provider_id: (s.observed_at, s.content_hash) for s in source_rows if s.game_id == game.id
    }
    expected_sources = (
        {}
        if curated
        else {s["provider_id"]: (s["observed_at"], s["content_hash"]) for s in item["sources"]}
    )
    terms = dict(
        session.execute(
            select(GameSearchTerm.term, GameSearchTerm.weight).where(
                GameSearchTerm.game_id == game.id
            )
        ).all()
    )
    if sources != expected_sources or terms != postings(expected):
        raise ReviewError("index_or_source_mismatch")
    return len(terms)


def _verify_row(session, item, plan, identity, curated):
    appid = item["appid"]
    app = session.get(SteamDirectoryApp, appid)
    expected_source = "curated_release" if curated else "steam_store_featured" if app else "missing"
    identity_hash = source_hash(app) if app else None
    if (
        identity["source"] != expected_source
        or identity["source_hash"] != identity_hash
        or identity_hash != plan["preconditions"]["source_hash"]
        or (curated and app)
    ):
        raise ReviewError("identity_mismatch")
    term_count = _verify_game(session, item, plan, curated, app)
    payload = item.get("payload", {})
    reference_name = curated["title"] if curated else app.name if app else None
    return {
        "appid": appid,
        "identity_source": expected_source,
        "name_matches": normalize_name(reference_name) == normalize_name(payload["title"])
        if reference_name and payload
        else None,
        "action": plan["action"],
        "reason": plan["reason"],
        "observed_at": item.get("observed_at"),
        "valid_until": plan["valid_until"],
        "known_fields": sorted(known_fields(payload)),
        "verified_posting_count": term_count,
        "evidence_fields": sorted({e["field"] for e in payload.get("evidence", [])}),
    }


def build_report(sample_dir: Path, review: dict) -> dict:
    """Return only bounded counts, IDs, timings, fixed labels and digests."""
    validate_bundle(review, review=True)
    if review["schema_version"] != 2:
        raise ReviewError("requires_v2_review")
    candidate = review["candidate"]
    release = {row["steam_app_id"]: row for row in load_release()}
    try:
        manifest = read_json(sample_dir / "identities.json")
        url = URL.create("sqlite", database=str(sample_dir / "sample.db"))
        with catalog_session(url) as (session, target_id, _state, _lock):
            if target_id != review["target_id"]:
                raise ReviewError("wrong_target")
            identities, requests, body_hash = _identities(manifest, target_id, candidate["mode"])
            totals, applied = _verify_receipt(session, review)
            rows = [
                _verify_row(
                    session, item, plan, identities[item["appid"]], release.get(item["appid"])
                )
                for item, plan in zip(candidate["items"], review["plan"], strict=True)
            ]
    except ReviewError:
        raise
    except (OSError, KeyError, TypeError, ValueError, AttributeError):
        raise ReviewError("invalid_sample") from None
    return {
        "schema_version": 1,
        "kind": "playmatch_metadata_sample",
        "mode": candidate["mode"],
        "official_sync": False,
        "review_sha256": review["sha256"],
        "applied_at": applied,
        "input_count": len(rows),
        "preparation_requests": requests,
        "featured_sha256": body_hash,
        "http_attempts": candidate["http_attempts"],
        "providers": {
            name: {
                **counts,
                "fields": {k: counts["fields"].get(k, 0) for k in sorted(COVERAGE_FIELDS)},
            }
            for name, counts in candidate["observations"].items()
        },
        "catalog": totals,
        "items": rows,
    }
