"""Leased, budgeted automatic enrichment from discovered Steam identities.

One batch per database, no network transaction, source fencing, and atomic
metadata + lexical-index writes. Provider-specific network work stays outside transactions.
"""

import asyncio
import logging
import math
import re
from dataclasses import dataclass
from datetime import datetime
from secrets import token_hex

from sqlalchemy import Text, case, func, literal_column, select, update
from sqlalchemy.exc import SQLAlchemyError

from playmatch.catalog_import import digest
from playmatch.metadata_observation import MetadataObservation
from playmatch.metadata_provider import lookup_batch
from playmatch.metadata_quality import quality_status, record_quality
from playmatch.models import (
    CatalogLock,
    CatalogSource,
    EnrichmentJob,
    EnrichmentState,
    GameRecord,
    SteamDirectoryApp,
)
from playmatch.providers.cheapshark import ProviderRequestError
from playmatch.run_queue import database_now
from playmatch.schemas import Game

LEASE_SECONDS = 90
LOOKUP_TIMEOUT_SECONDS = LEASE_SECONDS - 15  # Leave time to publish or enter backoff.
REQUEST_RESERVATION = 6  # Upper bound incl. existing IGDB token/retry path, not actual calls.
RETRY_SECONDS = 86400


class EnrichmentLeaseLost(RuntimeError):
    pass


@dataclass(frozen=True)
class EnrichmentClaim:
    token: str
    identities: tuple[tuple[int, str], ...]


def source_hash(app) -> str:
    # Price-only signals/last_seen do not demand a new gameplay summary.
    return digest([app.appid, app.name, app.source_modified])


def lock_state(session):
    if (
        session.execute(
            update(EnrichmentState)
            .where(EnrichmentState.id == 1)
            .values(scan_cursor=EnrichmentState.scan_cursor)
        ).rowcount
        != 1
    ):
        raise RuntimeError("Metadata migration is required")
    return session.get(EnrichmentState, 1)


def lock_catalog(session):
    session.execute(
        update(CatalogLock).where(CatalogLock.id == 1).values(revision=CatalogLock.revision)
    )


def game_appid_text(session):
    """Match the expression index in 0010, including rows with non-Steam slugs."""
    if session.get_bind().dialect.name == "postgresql":
        return GameRecord.payload.op("->>", return_type=Text)(literal_column("'steam_app_id'"))
    return func.json_extract(GameRecord.payload, literal_column("'$.steam_app_id'")).cast(Text)


def protected_record(record: GameRecord | None) -> bool:
    return record is not None and (
        record.metadata_origin not in {"igdb_auto", "provider_auto"}
        or record.payload.get("metadata_status") == "curated"
    )


def record_identity_conflict(record: GameRecord | None, appid: int) -> bool:
    """Manual titles may have legacy slugs. Automatic records must use steam-{appid}."""
    return record is not None and (
        type(record.payload.get("steam_app_id")) is not int
        or record.payload["steam_app_id"] != appid
        or record.payload.get("id") != record.id
        or (not protected_record(record) and record.id != f"steam-{appid}")
    )


class _SourceConflict(ValueError):
    """Worker reports a rejected job. Operator imports must abort their transaction."""


def _source_ids(appid: int, sources: list[dict], origin: str) -> set[str]:
    if not isinstance(sources, list) or not 1 <= len(sources) <= 2:
        raise ValueError("Invalid metadata provenance")
    ids = set()
    for source in sources:
        if not isinstance(source, dict):
            raise ValueError("Invalid metadata provenance")
        key = source.get("provider_id")
        observed = source.get("observed_at")
        digest_value = source.get("content_hash")
        if (
            not isinstance(key, str)
            or not 1 <= len(key) <= 40
            or key in ids
            or not isinstance(observed, str)
            or len(observed) > 40
            or datetime.fromisoformat(observed).tzinfo is None
            or not isinstance(digest_value, str)
            or not re.fullmatch(r"[a-f0-9]{64}", digest_value)
        ):
            raise ValueError("Invalid metadata provenance")
        ids.add(key)
    if origin == "igdb_auto":
        if len(ids) != 1 or not re.fullmatch(r"[1-9][0-9]{0,18}", sources[0]["provider_id"]):
            raise ValueError("Invalid IGDB identity")
    elif origin == "provider_auto":
        steam = f"steam-store:{appid}"
        if steam not in ids or any(
            not re.fullmatch(r"rawg:[1-9][0-9]*", key) for key in ids - {steam}
        ):
            raise ValueError("Invalid Steam/RAWG identity")
    else:
        raise ValueError("Invalid metadata origin")
    return ids


def write_provider_record(
    session,
    appid: int,
    record: GameRecord | None,
    payload: dict,
    sources: list[dict],
    *,
    valid_until: float,
    origin: str = "provider_auto",
) -> None:
    """Publish one validated snapshot under the caller's catalog lock and transaction.

    The caller handles freshness, review preconditions or worker ownership. No
    scheduling state, leases, receipts or commits are created here.
    """
    payload = Game.model_validate(payload, strict=True).model_dump()
    game_id = f"steam-{appid}"
    if (
        type(appid) is not int
        or not 0 < appid <= 4294967295
        or payload["steam_app_id"] != appid
        or payload["id"] != game_id
        or payload["metadata_status"] != "provider"
        or protected_record(record)
        or record_identity_conflict(record, appid)
        or type(valid_until) not in (int, float)
        or not math.isfinite(valid_until)
        or valid_until <= 0
    ):
        raise ValueError("Unsafe normalized identity or ownership")
    active_ids = _source_ids(appid, sources, origin)
    existing = {
        row.provider_id: row
        for row in session.scalars(
            select(CatalogSource).where(
                (CatalogSource.game_id == game_id) | CatalogSource.provider_id.in_(active_ids)
            )
        )
    }
    if any(row.game_id != game_id for row in existing.values()):
        raise _SourceConflict("Provider identity cannot be remapped")

    if record is None:
        record = GameRecord(id=game_id)
        session.add(record)
    record.title, record.payload = payload["title"], payload
    record.metadata_origin = origin
    record.metadata_valid_until = valid_until
    record.recommendation_blocked = False
    session.flush()  # FK target and transactional lexical postings via the ORM hooks.
    for entry in sources:
        key = entry["provider_id"]
        source = existing.pop(key, None)
        if source is None:
            source = CatalogSource(provider_id=key, game_id=game_id)
            session.add(source)
        source.observed_at = entry["observed_at"]
        source.content_hash = entry["content_hash"]
    # Sources describe this exact snapshot. Remove superseded provider contributions.
    for stale in existing.values():
        session.delete(stale)


class MetadataEnricher:
    def __init__(self, database, settings, client):
        self.database, self.settings, self.client = database, settings, client
        per_app = getattr(client, "request_units_per_app", None)
        self.reserve_per_app = per_app is not None
        self.request_reservation = (
            per_app
            if self.reserve_per_app
            else getattr(client, "request_reservation", REQUEST_RESERVATION)
        )
        if type(self.request_reservation) is not int or self.request_reservation <= 0:
            raise ValueError("Invalid metadata request reservation")

    def claim(self) -> EnrichmentClaim | None:
        if not self.settings.metadata_enrichment_enabled or not self.settings.metadata_configured:
            return None
        with self.database.sessions() as session, session.begin():
            state = lock_state(session)
            now = database_now(session)
            state.heartbeat_at = now
            if state.lease_until > now:
                return None
            # Recover a batch whose owner died. Do not reset accumulated attempts.
            if state.lease_token:
                session.execute(
                    update(EnrichmentJob)
                    .where(EnrichmentJob.lease_token == state.lease_token)
                    .values(
                        status="pending",
                        lease_token=None,
                        available_at=case(
                            (EnrichmentJob.attempts >= 5, now + RETRY_SECONDS), else_=now
                        ),
                    )
                )
                state.lease_token = None
            if state.scan_due <= now:
                apps = list(
                    session.scalars(
                        select(SteamDirectoryApp)
                        .where(SteamDirectoryApp.appid > state.scan_cursor)
                        .order_by(SteamDirectoryApp.appid)
                        .limit(200)
                    )
                )
                for app in apps:
                    key = source_hash(app)
                    job = session.get(EnrichmentJob, app.appid)
                    if job is None:
                        session.add(
                            EnrichmentJob(
                                appid=app.appid, source_hash=key, status="pending", available_at=now
                            )
                        )
                    elif job.source_hash != key:
                        job.source_hash, job.status, job.available_at = key, "pending", now
                        job.attempts, job.last_error = 0, None
                        lock_catalog(session)
                        old_metadata = session.get(GameRecord, f"steam-{app.appid}")
                        if (
                            old_metadata
                            and not protected_record(old_metadata)
                            and not record_identity_conflict(old_metadata, app.appid)
                        ):
                            old_metadata.recommendation_blocked = True
                state.scan_cursor = apps[-1].appid if apps else 0
                state.scan_due = now + (1 if apps else 600)
                session.flush()
            if state.next_request_at > now:
                return None
            day = int(now // 86400)
            if day != state.request_day:
                state.request_day, state.reserved_requests = day, 0
                if state.last_error == "daily_budget_exhausted":
                    state.last_error = None
            remaining = self.settings.metadata_daily_requests - state.reserved_requests
            if remaining < self.request_reservation:
                state.next_request_at, state.last_error = (
                    (day + 1) * 86400,
                    "daily_budget_exhausted",
                )
                return None
            # Sequential AppDetails calls are budgeted per AppID. IGDB uses a
            # single fixed batch reservation including authentication and retries.
            limit = self.settings.metadata_batch_size
            if self.reserve_per_app:
                limit = min(limit, remaining // self.request_reservation)
            jobs = list(
                session.scalars(
                    select(EnrichmentJob)
                    .where(EnrichmentJob.available_at <= now)
                    .order_by(EnrichmentJob.available_at, EnrichmentJob.appid)
                    .limit(limit)
                )
            )
            if not jobs:
                return None
            state.lease_token, state.lease_until = token_hex(24), now + LEASE_SECONDS
            state.reserved_requests += self.request_reservation * (
                len(jobs) if self.reserve_per_app else 1
            )
            state.next_request_at = now + 2
            identities = []
            for job in jobs:
                app = session.get(SteamDirectoryApp, job.appid)
                job.source_hash = source_hash(app)
                job.lease_token, job.status = state.lease_token, "processing"
                job.attempts = 1 if job.attempts >= 5 else job.attempts + 1
                identities.append((job.appid, job.source_hash))
            return EnrichmentClaim(state.lease_token, tuple(identities))

    @staticmethod
    def _owned(state, claim, now):
        if state.lease_token != claim.token or state.lease_until <= now:
            raise EnrichmentLeaseLost("Metadata owner expired")

    def apply(self, claim: EnrichmentClaim, results: dict[int, dict]) -> None:
        if set(results) != {i for i, _ in claim.identities}:
            raise ValueError("Incomplete batch response")
        with self.database.sessions() as session, session.begin():
            state = lock_state(session)
            now = database_now(session)
            self._owned(state, claim, now)
            lock_catalog(session)
            succeeded = False
            for appid, expected in claim.identities:
                job = session.get(EnrichmentJob, appid)
                if job.lease_token != claim.token or job.status != "processing":
                    raise EnrichmentLeaseLost("Metadata job superseded")
                app = session.scalar(
                    select(SteamDirectoryApp)
                    .where(SteamDirectoryApp.appid == appid)
                    .with_for_update()
                )
                job.lease_token = None
                matches = list(
                    session.scalars(
                        select(GameRecord)
                        .where(
                            (GameRecord.id == f"steam-{appid}")
                            | (game_appid_text(session) == str(appid))
                        )
                        .limit(2)
                    )
                )
                record = matches[0] if matches else None
                if len(matches) > 1 or record_identity_conflict(record, appid):
                    job.status, job.last_error, job.available_at = (
                        "rejected",
                        "identity_conflict",
                        now + RETRY_SECONDS,
                    )
                    continue
                if source_hash(app) != expected:
                    job.source_hash, job.status, job.available_at = source_hash(app), "pending", now
                    job.last_error = "discovery_changed"
                    if record and not protected_record(record):
                        record.recommendation_blocked = True
                    continue
                value = results[appid]
                error = value.get("error")
                if error:
                    job.status = "unmatched" if error == "unmatched" else "rejected"
                    job.last_error = error[:48]
                    job.available_at = now + RETRY_SECONDS
                    if record and not protected_record(record):
                        record.recommendation_blocked = True
                    continue
                # Never overwrite curated/operator-imported records with automated data.
                if protected_record(record):
                    job.status, job.last_error, job.last_success = "preserved", None, now
                    job.available_at = now + self.settings.metadata_refresh_seconds
                    succeeded = True
                    continue
                provider_id = value["provider_id"]
                has_multi_source_provenance = isinstance(value.get("sources"), list) and bool(
                    value.get("sources")
                )
                source_entries = value.get("sources")
                if has_multi_source_provenance and provider_id != f"steam-store:{appid}":
                    raise ValueError("Invalid primary metadata identity")
                if not has_multi_source_provenance:
                    source_entries = [
                        {
                            "provider_id": provider_id,
                            "observed_at": value["observed_at"],
                            "content_hash": value["hash"],
                        }
                    ]
                if (
                    not has_multi_source_provenance
                    and job.provider_updated is not None
                    and (
                        value["updated_at"] < job.provider_updated
                        or (
                            value["updated_at"] == job.provider_updated
                            and value["hash"] != job.provider_hash
                        )
                    )
                ):
                    job.status, job.last_error, job.available_at = (
                        "rejected",
                        "stale_provider_data",
                        now + RETRY_SECONDS,
                    )
                    continue
                try:
                    write_provider_record(
                        session,
                        appid,
                        record,
                        value["payload"],
                        source_entries,
                        valid_until=now + self.settings.metadata_refresh_seconds,
                        origin="provider_auto" if has_multi_source_provenance else "igdb_auto",
                    )
                except _SourceConflict:
                    job.status, job.last_error, job.available_at = (
                        "rejected",
                        "identity_conflict",
                        now + RETRY_SECONDS,
                    )
                    if record:
                        record.recommendation_blocked = True
                    continue
                if has_multi_source_provenance:
                    # The Steam Store endpoint has no comparable source-modified timestamp.
                    # Do not compare its observation epoch with a legacy IGDB source version.
                    job.provider_updated, job.provider_hash = None, None
                else:
                    job.provider_updated, job.provider_hash = value["updated_at"], value["hash"]
                job.last_success, job.status, job.last_error, job.attempts = now, "ready", None, 0
                job.available_at = now + self.settings.metadata_refresh_seconds
                succeeded = True
            # The lease may have expired waiting for the catalog lock or during writes.
            session.flush()
            self._owned(state, claim, database_now(session))
            if succeeded:
                state.last_success = now
            state.lease_token, state.lease_until, state.last_error = None, 0, None

    def fail(self, claim: EnrichmentClaim, code: str) -> None:
        # Map arbitrary upstream values to a fixed public vocabulary, never response text.
        allowed = {
            "rate_limited",
            "authentication_failed",
            "authentication_unavailable",
            "not_configured",
            "identity_conflict",
            "ambiguous_response_limit",
            "invalid_response",
            "network_unavailable",
            "timeout",
            "invalid_json",
            "response_too_large",
        }
        code = code if code in allowed else "provider_unavailable"
        with self.database.sessions() as session, session.begin():
            state = lock_state(session)
            now = database_now(session)
            self._owned(state, claim, now)
            delay = 3600 if code.startswith("authentication") or code == "rate_limited" else 30
            for appid, _ in claim.identities:
                job = session.get(EnrichmentJob, appid)
                if job.lease_token != claim.token:
                    raise EnrichmentLeaseLost("Metadata job superseded")
                job.status = "backoff"
                job.available_at = now + (
                    RETRY_SECONDS if job.attempts >= 5 else max(delay, 30 * 2 ** (job.attempts - 1))
                )
                job.last_error, job.lease_token = code, None
            state.next_request_at = now + delay
            state.lease_token, state.lease_until, state.last_error = None, 0, code

    async def tick(self) -> bool:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + LOOKUP_TIMEOUT_SECONDS
        claim = self.claim()
        if claim is None:
            return False
        observation = MetadataObservation()
        observe = getattr(self.client, "set_observer", None)
        if observe is not None:
            observe(observation)
        try:
            appids = [i for i, _ in claim.identities]
            if loop.time() >= deadline:
                raise TimeoutError
            # One deadline for the entire batch, including inter-request pacing.
            async with asyncio.timeout_at(deadline):
                if hasattr(self.client, "lookup_batch"):
                    results = await self.client.lookup_batch(appids)
                else:
                    results = await lookup_batch(self.client, appids)
            if loop.time() >= deadline:
                raise TimeoutError
            self.apply(claim, results)
        except EnrichmentLeaseLost:
            return True
        except TimeoutError:
            self.fail(claim, "timeout")
        except ProviderRequestError as error:
            self.fail(claim, str(error))
        except (ValueError, TypeError, KeyError):
            self.fail(claim, "invalid_response")
        finally:
            if observe is not None:
                observe(None)
            try:
                # Requests happened even if the catalog transaction failed or the lease expired.
                # Store separately so counters neither grant ownership nor publish stale metadata.
                record_quality(self.database, claim.token, observation)
            except SQLAlchemyError:
                logging.warning("metadata_quality_persistence_unavailable")
        # SQL failures leave the lease/cursor intact for a different attempt.
        return True


def enrichment_status(session, settings) -> dict:
    state = session.get(EnrichmentState, 1)
    now = database_now(session)
    counts = dict(
        session.execute(
            select(EnrichmentJob.status, func.count()).group_by(EnrichmentJob.status)
        ).all()
    )
    fresh = (
        GameRecord.recommendation_blocked.is_(False),
        (GameRecord.metadata_valid_until.is_(None) | (GameRecord.metadata_valid_until > now)),
    )
    eligible = session.scalar(select(func.count()).select_from(GameRecord).where(*fresh))
    auto = session.scalar(
        select(func.count())
        .select_from(GameRecord)
        .where(GameRecord.metadata_origin.in_(("igdb_auto", "provider_auto")), *fresh)
    )
    recent = state.heartbeat_at is not None and now - state.heartbeat_at < LEASE_SECONDS * 2
    status = (
        "disabled"
        if not settings.metadata_enrichment_enabled
        else "not_configured"
        if not settings.metadata_configured
        else "worker_not_running"
        if not recent
        else "backoff"
        if state.last_error
        else "processing"
        if state.lease_token and state.lease_until > now
        else "ready"
        if state.last_success
        else "never_enriched"
    )
    return {
        "status": status,
        "enabled": settings.metadata_enrichment_enabled,
        "configured": settings.metadata_configured,
        "worker_recent": recent,
        "jobs_by_state": counts,
        "eligible_metadata": eligible,
        "automatic_metadata": auto,
        "last_success_at": state.last_success,
        "last_error": state.last_error,
        "next_request_at": state.next_request_at,
        "reserved_requests_today": state.reserved_requests
        if state.request_day == int(now // 86400)
        else 0,
        "request_budget": settings.metadata_daily_requests,
        "refresh_seconds": settings.metadata_refresh_seconds,
        "retrieval_candidate_limit": settings.retrieval_candidate_limit,
        "metadata_provider": settings.metadata_provider,
        "rawg_configured": settings.rawg_configured,
        "quality": quality_status(session),
        "notes": [
            "启用不等于已取得真实上游资料；未匹配或有歧义的 AppID 不自动生成简介。",
            "保留资料源原文；中文主题可来自固定词表映射，不冒充完整中文翻译。",
            "跨平台语言记录保持未知；不从缺失字段推断不支持或无恐怖。",
            "默认 BM25 路径下，大目录先以 SQL 词项索引召回有限候选，再执行 BM25/已有硬约束，不是全库向量召回。",
        ],
    }
