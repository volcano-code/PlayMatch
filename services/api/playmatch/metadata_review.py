"""Offline, per-target metadata planning and atomic operator approval."""

import re
from collections import Counter
from copy import deepcopy
from datetime import UTC, datetime, timedelta

from sqlalchemy import select

from playmatch.catalog_import import digest
from playmatch.metadata_enrichment import (
    game_appid_text,
    protected_record,
    record_identity_conflict,
    source_hash,
    write_provider_record,
)
from playmatch.models import (
    CatalogSource,
    EnrichmentJob,
    GameRecord,
    MetadataReviewReceipt,
    SteamDirectoryApp,
)
from playmatch.review_bundle import (
    ACTIONS,
    REVIEW,
    ReviewError,
    check_key,
    seal,
    timestamp,
    validate_bundle,
)
from playmatch.review_database import catalog_session
from playmatch.run_queue import database_now


def _game_state(record):
    return [
        record.id,
        record.title,
        record.payload,
        record.metadata_origin,
        record.metadata_valid_until,
        record.recommendation_blocked,
    ]


def _source_state(source):
    return {
        "provider_id": source.provider_id,
        "content_hash": source.content_hash,
        "observed_at": source.observed_at,
    }


def _classify(item, app, games, sources, duplicate):
    if "error" in item:
        return "rejected", item["error"], False
    game_id = item["payload"]["id"]
    record = games[0] if games else None
    incoming_ids = {s["provider_id"] for s in item["sources"]}
    if duplicate or any(s.game_id != game_id and s.provider_id in incoming_ids for s in sources):
        return "rejected", "source_remap", True
    if len(games) > 1 or record_identity_conflict(record, item["appid"]):
        return "rejected", "identity_conflict", True
    if protected_record(record):
        return "preserved", "protected_record", False
    if not app:
        return "rejected", "missing_discovery", False
    if record is None:
        return "inserted", "new_record", False

    # Compare the *whole* previous snapshot, including sources which would be
    # removed. Equal timestamps cannot authorize a different payload or mapping.
    incoming = timestamp(item["observed_at"])
    observed = [s.observed_at for s in sources]
    observed.extend(
        e["observed_at"] for e in record.payload.get("evidence", []) if e.get("observed_at")
    )
    try:
        previous = [datetime.fromisoformat(stamp) for stamp in observed]
        if not previous or any(stamp.tzinfo is None for stamp in previous):
            return "rejected", "unknown_freshness", True
    except (ValueError, TypeError):
        return "rejected", "unknown_freshness", True
    latest = max(previous)
    if incoming < latest:
        return "rejected", "stale_observation", True
    if incoming == latest:
        expected = sorted(item["sources"], key=lambda entry: entry["provider_id"])
        if (
            digest(record.payload) != digest(item["payload"])
            or record.title != item["payload"]["title"]
            or [_source_state(s) for s in sources] != expected
        ):
            return "rejected", "observation_conflict", True
        return "unchanged", "same_observation", False
    return "updated", "new_observation", False


def review_state(session, item, app, *, write=False):
    """Resolve the AppID, including legacy aliases, and every affected source."""
    appid = item["appid"]
    game_id = f"steam-{appid}"
    new_ids = {s["provider_id"] for s in item.get("sources", [])}
    query = (
        select(GameRecord)
        .where((GameRecord.id == game_id) | (game_appid_text(session) == str(appid)))
        .order_by(GameRecord.id)
    )
    games = list(session.scalars(query.with_for_update() if write else query))
    query = (
        select(CatalogSource)
        .where(
            CatalogSource.game_id.in_({game_id, *(g.id for g in games)})
            | CatalogSource.provider_id.in_(new_ids)
        )
        .order_by(CatalogSource.provider_id)
    )
    sources = list(session.scalars(query.with_for_update() if write else query))
    return (
        games,
        sources,
        {
            "source_hash": source_hash(app) if app else None,
            "game_count": len(games),
            "games_sha256": digest([_game_state(g) for g in games]),
            "source_count": len(sources),
            "sources_sha256": digest([[s.game_id, _source_state(s)] for s in sources]),
        },
    )


def _item_plan(session, item, app, duplicate, seconds, *, write):
    appid = item["appid"]
    new_ids = {s["provider_id"] for s in item.get("sources", [])}
    games, sources, preconditions = review_state(session, item, app, write=write)
    action, reason, blocking = _classify(item, app, games, sources, duplicate)
    current = games[0].payload if games else {}
    changed, removed, added, dropped = [], [], [], []
    valid_until = None
    if action in {"inserted", "updated"}:
        valid_until = (timestamp(item["observed_at"]) + timedelta(seconds=seconds)).isoformat()
        changed = sorted(
            k
            for k, v in item["payload"].items()
            if k not in current or digest(current[k]) != digest(v)
        )
        # Unknown legacy keys and malformed source IDs must not leak into CLI logs.
        removed = sorted("sha256:" + digest(k) for k in current.keys() - item["payload"].keys())
        previous = {s.provider_id for s in sources}
        added = sorted(new_ids - previous)
        dropped = sorted(
            key
            if re.fullmatch(r"(?:(?:rawg|steam-store):)?[1-9][0-9]*", key)
            else "sha256:" + digest(key)
            for key in previous - new_ids
        )
    return {
        "appid": appid,
        "action": action,
        "reason": reason,
        "blocking": blocking,
        "changed_fields": changed,
        "removed_fields": removed,
        "added_sources": added,
        "removed_sources": dropped,
        "valid_until": valid_until,
        "preconditions": preconditions,
    }


def _plan(session, state, candidate, *, write):
    items = candidate["items"]
    ids = [item["appid"] for item in items]
    query = (
        select(SteamDirectoryApp)
        .where(SteamDirectoryApp.appid.in_(ids))
        .order_by(SteamDirectoryApp.appid)
    )
    apps = {a.appid: a for a in session.scalars(query.with_for_update() if write else query)}
    now = database_now(session)
    if timestamp(candidate["expires_at"]).timestamp() <= now:
        raise ReviewError("expired_candidate")
    if (
        state.lease_until > now
        and session.scalar(
            select(EnrichmentJob.appid)
            .where(EnrichmentJob.appid.in_(ids), EnrichmentJob.status == "processing")
            .limit(1)
        )
        is not None
    ):
        raise ReviewError("active_lease")
    counts = Counter(s["provider_id"] for item in items for s in item.get("sources", []))
    return [
        _item_plan(
            session,
            item,
            apps.get(item["appid"]),
            any(counts[s["provider_id"]] > 1 for s in item.get("sources", [])),
            candidate["refresh_seconds"],
            write=write,
        )
        for item in items
    ]


def preview(database_url: str, candidate: dict, *, key: str) -> dict:
    check_key(key)
    candidate = deepcopy(candidate)
    validate_bundle(candidate)
    with catalog_session(database_url) as (session, target_id, state, _lock):
        plan = _plan(session, state, candidate, write=False)
    return seal(REVIEW, target_id=target_id, key=key, candidate=candidate, plan=plan)


def apply_review(database_url: str, review: dict, *, key: str, confirm_sha256: str) -> dict:
    check_key(key)
    review = deepcopy(review)
    validate_bundle(review, review=True)
    if confirm_sha256 != review["sha256"] or key != review["key"]:
        raise ReviewError("approval_mismatch")
    candidate = review["candidate"]
    with catalog_session(database_url, write=True) as (session, target_id, state, lock):
        if review["target_id"] != target_id:
            raise ReviewError("wrong_target")
        existing = session.get(MetadataReviewReceipt, key)
        if existing:
            if existing.content_hash != confirm_sha256:
                raise ReviewError("key_conflict")
            return existing.report
        plan = _plan(session, state, candidate, write=True)
        if digest(plan) != digest(review["plan"]):
            raise ReviewError("target_changed")
        if any(row["blocking"] for row in plan):
            raise ReviewError("conflicting_records")
        counts = Counter(row["action"] for row in plan)
        if counts["rejected"] == len(plan):
            raise ReviewError("all_rejected")
        for item, row in zip(candidate["items"], plan, strict=True):
            if row["action"] in {"inserted", "updated"}:
                record = session.get(GameRecord, item["payload"]["id"])
                write_provider_record(
                    session,
                    item["appid"],
                    record,
                    item["payload"],
                    item["sources"],
                    valid_until=timestamp(row["valid_until"]).timestamp(),
                )
        if counts["inserted"] or counts["updated"]:
            lock.revision += 1
            session.flush()
        now = database_now(session)
        if now >= timestamp(candidate["expires_at"]).timestamp():
            raise ReviewError("expired_candidate")
        report = {
            "key": key,
            "sha256": confirm_sha256,
            "mode": candidate["mode"],
            "applied_at": datetime.fromtimestamp(now, UTC).isoformat(),
            **{k: counts[k] for k in ACTIONS},
        }
        session.add(
            MetadataReviewReceipt(
                key=key,
                content_hash=confirm_sha256,
                created_at=report["applied_at"],
                report=report,
            )
        )
    return report
