"""Durable, bounded source observations; reads never probe providers or mutate data.

Counters describe observed HTTP attempts and provider-stage normalization, not
unique games, committed catalog records, paid usage, or independent verification.
Persistence is best effort after a batch: a killed process or unavailable database
can leave requests unobserved. There is no attempt to reconstruct them from quotas.
"""

import math

from sqlalchemy import and_, delete, func, select, update

from playmatch.metadata_observation import COVERAGE_FIELDS, PROVIDERS, REASON_CODES
from playmatch.models import EnrichmentState, MetadataQualityDaily, MetadataQualityReceipt
from playmatch.run_queue import database_now

WINDOW_DAYS = 30
COUNT_FIELDS = (
    "requests",
    "succeeded",
    "failed",
    "auth_requests",
    "accepted",
    "rejected",
    "skipped",
)


def _count(value):
    return value if type(value) is int and value >= 0 else 0


def _duration(value):
    return (
        float(value) if type(value) in {int, float} and math.isfinite(value) and value >= 0 else 0.0
    )


def _safe_counts(raw):
    """Keep a closed vocabulary at persistence and again at the public read boundary."""
    raw = raw if isinstance(raw, dict) else {}
    result = {key: _count(raw.get(key)) for key in COUNT_FIELDS}
    result.update(
        {key: _duration(raw.get(key)) for key in ("duration_ms_total", "duration_ms_max")}
    )
    reasons = raw.get("reasons", {})
    result["reasons"] = {
        key: _count(value)
        for key, value in (reasons.items() if isinstance(reasons, dict) else ())
        if key in {f"{kind}:{code}" for kind in ("request", "record") for code in REASON_CODES}
        and _count(value)
    }
    fields = raw.get("fields", {})
    result["fields"] = {
        key: min(_count(value), result["accepted"])
        for key, value in (fields.items() if isinstance(fields, dict) else ())
        if key in COVERAGE_FIELDS and _count(value)
    }
    return result


def _merge(left, right):
    merged = {key: left[key] + right[key] for key in COUNT_FIELDS}
    merged["duration_ms_total"] = left["duration_ms_total"] + right["duration_ms_total"]
    merged["duration_ms_max"] = max(left["duration_ms_max"], right["duration_ms_max"])
    for key in ("reasons", "fields"):
        merged[key] = dict(left[key])
        for name, value in right[key].items():
            merged[key][name] = merged[key].get(name, 0) + value
    return merged


def record_quality(database, token: str, observation) -> None:
    """Atomically add one receipt and its counters, serialized across all workers.

    The scheduler row is used only as a mutex. A lost lease must not erase real
    request observations, and these counters cannot grant catalog write ownership.
    Receipt deduplication and retention cover the same 30-UTC-date window.
    """
    if not isinstance(token, str) or not 1 <= len(token) <= 64:
        raise ValueError("Invalid observation token")
    snapshot = observation.snapshot()
    snapshot = {
        provider: _safe_counts(counts)
        for provider, counts in snapshot.items()
        if provider in PROVIDERS
    }
    if not snapshot:
        return
    with database.sessions() as session, session.begin():
        if (
            session.execute(
                update(EnrichmentState)
                .where(EnrichmentState.id == 1)
                .values(scan_cursor=EnrichmentState.scan_cursor)
            ).rowcount
            != 1
        ):
            raise RuntimeError("Metadata migration is required")
        now = database_now(session)
        day = int(now // 86400)
        first_day = day - WINDOW_DAYS + 1
        if session.get(MetadataQualityReceipt, token) is not None:
            return
        session.add(MetadataQualityReceipt(token=token, day=day, observed_at=now))
        for provider, counts in sorted(snapshot.items()):
            row = session.get(MetadataQualityDaily, (day, provider))
            if row is None:
                session.add(MetadataQualityDaily(day=day, provider=provider, counts=counts))
            else:
                row.counts = _merge(_safe_counts(row.counts), counts)
        # Cleanup happens only while recording a new batch, never from the GET API.
        session.execute(delete(MetadataQualityDaily).where(MetadataQualityDaily.day < first_day))
        session.execute(
            delete(MetadataQualityReceipt).where(MetadataQualityReceipt.day < first_day)
        )


def quality_status(session) -> dict:
    now = database_now(session)
    day = int(now // 86400)
    first_day = day - WINDOW_DAYS + 1
    receipt_totals = (
        select(
            func.count().label("batch_count"),
            func.max(MetadataQualityReceipt.observed_at).label("latest"),
        )
        .select_from(MetadataQualityReceipt)
        .where(MetadataQualityReceipt.day >= first_day, MetadataQualityReceipt.day <= day)
        .subquery()
    )
    # One statement keeps receipt totals and source counters on the same snapshot
    # even with concurrent commits under PostgreSQL's READ COMMITTED isolation.
    rows = session.execute(
        select(
            receipt_totals.c.batch_count,
            receipt_totals.c.latest,
            MetadataQualityDaily.provider,
            MetadataQualityDaily.counts,
        )
        .select_from(receipt_totals)
        .outerjoin(
            MetadataQualityDaily,
            and_(MetadataQualityDaily.day >= first_day, MetadataQualityDaily.day <= day),
        )
    ).all()
    count, latest = rows[0][:2]
    aggregates = {}
    for _, _, provider, raw in rows:
        if provider in PROVIDERS:
            aggregates[provider] = _merge(
                aggregates.get(provider, _safe_counts({})), _safe_counts(raw)
            )
    providers = []
    for provider, counts in sorted(aggregates.items()):
        providers.append(
            {
                "provider": provider,
                **counts,
                "mean_duration_ms": round(counts["duration_ms_total"] / counts["requests"], 3)
                if counts["requests"]
                else None,
            }
        )
    return {
        "status": "observed" if count else "not_observed",
        "window_days": WINDOW_DAYS,
        "window_start_at": first_day * 86400,
        "observed_batches": count,
        "last_observed_at": latest,
        "providers": providers,
        "notes": [
            "统计范围为今日及前 29 个 UTC 日期，按批次观测持久化日期归档。",
            "实际请求包含已观测的失败与重试；预留请求额度不是实际调用次数或计费账单。",
            "校验通过与字段覆盖统计处理次数，含重复刷新；不代表不同游戏数、已入库数量或独立核验。",
            "进程强杀或数据库不可用时，尚未持久化的请求可能缺失；此页面不探测上游健康。",
            "样本可能来自测试替身；真实覆盖须在明确的数据环境中另行验收。",
        ],
    }
