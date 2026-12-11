"""Bounded, in-memory metadata-provider observations without identifying data.

Request counts describe actual HTTP attempts, including authentication and retries.
Record counts describe supplier validation, never committed database rows. Callers
persist a detached snapshot separately; a killed process can lose an in-flight batch.
"""

from __future__ import annotations

import asyncio
import math
import time
from collections.abc import Collection, Iterator
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass

PROVIDERS = frozenset({"steam_store", "rawg", "igdb"})
COVERAGE_FIELDS = frozenset(
    {"description", "platforms", "genres", "themes", "chinese_support", "coop", "horror"}
)
REASON_CODES = frozenset(
    {
        "unknown_error",
        "rate_limited",
        "authentication_failed",
        "authentication_unavailable",
        "invalid_token_response",
        "provider_unavailable",
        "upstream_unavailable",
        "response_too_large",
        "network_unavailable",
        "invalid_response",
        "invalid_json",
        "timeout",
        "cancelled",
        "not_configured",
        "identity_conflict",
        "not_verified_base_game",
        "pc_platform_missing",
        "invalid_metadata",
        "missing_description",
        "unmatched",
        "ambiguous_mapping",
        "ambiguous_response_limit",
        "invalid_source_timestamp",
        "invalid_game",
        "missing_or_ambiguous_steam_mapping",
        "primary_rejected",
    }
)


def reason_code(value: object) -> str:
    """Never retain arbitrary provider errors, URLs, bodies, or identifiers."""
    return value if isinstance(value, str) and value in REASON_CODES else "unknown_error"


def known_fields(payload: dict) -> set[str]:
    """Coverage for an already-normalized single-source payload."""
    fields = {key for key in ("description", "platforms", "genres", "themes") if payload.get(key)}
    for key, valid in (
        ("chinese_support", {"verified", "unsupported"}),
        ("coop", {"online", "local", "none"}),
        ("horror", {"yes", "no"}),
    ):
        if payload.get(key) in valid:
            fields.add(key)
    return fields


class MetadataObservation:
    """One batch's fixed-cardinality counters, with no record-level identifiers."""

    def __init__(self):
        self._providers: dict[str, dict] = {}

    def _row(self, provider: str) -> dict:
        if provider not in PROVIDERS:
            raise ValueError("Unsupported metadata provider")
        if provider not in self._providers:
            self._providers[provider] = {
                "requests": 0,
                "succeeded": 0,
                "failed": 0,
                "auth_requests": 0,
                "duration_ms_total": 0.0,
                "duration_ms_max": 0.0,
                "accepted": 0,
                "rejected": 0,
                "skipped": 0,
                "reasons": {},
                "fields": {},
            }
        return self._providers[provider]

    def request(
        self, provider: str, *, outcome: str, duration_ms: float, authentication: bool = False
    ) -> None:
        row = self._row(provider)
        row["requests"] += 1
        row["auth_requests"] += int(bool(authentication))
        row["succeeded" if outcome == "ok" else "failed"] += 1
        duration = (
            float(duration_ms)
            if type(duration_ms) in (float, int) and math.isfinite(duration_ms)
            else 0.0
        )
        duration = max(0.0, duration)
        row["duration_ms_total"] += duration
        row["duration_ms_max"] = max(row["duration_ms_max"], duration)
        if outcome != "ok":
            key = "request:" + reason_code(outcome)
            row["reasons"][key] = row["reasons"].get(key, 0) + 1

    def record(
        self,
        provider: str,
        *,
        outcome: str,
        reason: str | None = None,
        fields: Collection[str] = (),
    ) -> None:
        if outcome not in {"accepted", "rejected", "skipped"}:
            raise ValueError("Unsupported metadata record outcome")
        row = self._row(provider)
        row[outcome] += 1
        if reason is not None or outcome != "accepted":
            key = "record:" + reason_code(reason)
            row["reasons"][key] = row["reasons"].get(key, 0) + 1
        if outcome == "accepted":
            for key in COVERAGE_FIELDS.intersection(fields):
                row["fields"][key] = row["fields"].get(key, 0) + 1

    def snapshot(self) -> dict[str, dict]:
        return deepcopy(self._providers)


@dataclass
class _RequestOutcome:
    outcome: str = "ok"


@contextmanager
def observe_request(
    observer: MetadataObservation | None, provider: str, *, authentication: bool = False
) -> Iterator[_RequestOutcome]:
    """Wrap one HTTP attempt and decoding, excluding client-side pacing/backoff."""
    started = time.monotonic()
    sample = _RequestOutcome()
    try:
        yield sample
    except BaseException as error:
        if sample.outcome == "ok":
            if isinstance(error, asyncio.CancelledError):
                sample.outcome = "cancelled"
            elif isinstance(error, TimeoutError):
                sample.outcome = "timeout"
            else:
                sample.outcome = reason_code(getattr(error, "code", None))
        raise
    finally:
        if observer is not None:
            observer.request(
                provider,
                outcome=sample.outcome,
                duration_ms=max(0.0, (time.monotonic() - started) * 1000),
                authentication=authentication,
            )
