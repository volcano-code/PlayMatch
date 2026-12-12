"""Bounded evidence from the existing HTTP calls, without request URLs or bodies."""

import hashlib
from collections import Counter
from typing import Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field

_EMPTY_SHA256 = hashlib.sha256(b"").hexdigest()


class Attempt(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", hide_input_in_errors=True)

    provider: Literal["steam_store", "rawg"]
    appid: int | None = Field(gt=0, le=4294967295)
    status: int | None = Field(ge=100, le=599)
    encoding: Literal["identity", "gzip", "deflate", "br", "zstd", "other"] | None
    response_bytes: int | None = Field(ge=0)
    body_sha256: str | None = Field(pattern=r"^[a-f0-9]{64}$")


class _DigestStream(httpx.AsyncByteStream):
    """Hash wire entity bytes as consumed. A truncated stream never gets a digest."""

    def __init__(self, stream, row):
        self.stream, self.row = stream, row

    async def __aiter__(self):
        sha = hashlib.sha256()
        size = 0
        async for chunk in self.stream:
            sha.update(chunk)
            size += len(chunk)
            yield chunk
        self.row.update(response_bytes=size, body_sha256=sha.hexdigest())

    async def aclose(self):
        await self.stream.aclose()


def audit_hooks(attempts: list[dict]):
    async def request_hook(request: httpx.Request):
        steam = request.url.host == "store.steampowered.com"
        row = {
            "provider": "steam_store" if steam else "rawg",
            "appid": int(request.url.params["appids"]) if steam else None,
            "status": None,
            "encoding": None,
            "response_bytes": None,
            "body_sha256": None,
        }
        attempts.append(row)
        request.extensions["playmatch_attempt"] = row

    async def response_hook(response: httpx.Response):
        row = response.request.extensions["playmatch_attempt"]
        encoding = response.headers.get("content-encoding", "identity").lower()
        row.update(
            status=response.status_code,
            encoding=encoding
            if encoding in {"identity", "gzip", "deflate", "br", "zstd"}
            else "other",
        )
        if response.is_stream_consumed:
            # In-memory fixtures arrive already decoded.
            row.update(
                encoding="identity",
                response_bytes=len(response.content),
                body_sha256=hashlib.sha256(response.content).hexdigest(),
            )
        else:
            response.stream = _DigestStream(response.stream, row)

    return {"request": [request_hook], "response": [response_hook]}


def validate_attempts(rows, observations, items):
    """Reconcile the ordered attempt log against detached provider counters."""
    if not isinstance(rows, list) or not 1 <= len(rows) <= 60:
        raise ValueError("invalid_attempts")
    attempts = [Attempt.model_validate(row) for row in rows]
    offset = 0
    for name in ("steam_store", "rawg"):
        if name not in observations:
            continue
        counts = observations[name]
        group = attempts[offset : offset + counts["requests"]]
        offset += counts["requests"]
        completed = 0
        statuses = Counter()
        for index, attempt in enumerate(group):
            expected = items[index]["appid"] if name == "steam_store" else None
            if (
                attempt.provider != name
                or attempt.appid != expected
                or (attempt.status is None) != (attempt.encoding is None)
                or (attempt.body_sha256 is None) != (attempt.response_bytes is None)
                or (attempt.status is None and attempt.body_sha256 is not None)
                or (attempt.response_bytes == 0) != (attempt.body_sha256 == _EMPTY_SHA256)
            ):
                raise ValueError("invalid_attempts")
            statuses[attempt.status] += 1
            if attempt.status == 200 and attempt.response_bytes:
                completed += 1
            elif name == "steam_store" and index != len(group) - 1:
                raise ValueError("invalid_attempts")
        # A completed 200 can still fail JSON/protocol validation.
        reasons = counts["reasons"]
        unavailable = sum(
            n for status, n in statuses.items() if status not in {None, 200, 401, 403, 429}
        )
        if (
            completed < counts["succeeded"]
            or statuses[429] != reasons.get("request:rate_limited", 0)
            or statuses[401] + statuses[403] != reasons.get("request:authentication_failed", 0)
            or unavailable != reasons.get("request:provider_unavailable", 0)
            or statuses[None]
            > reasons.get("request:network_unavailable", 0) + reasons.get("request:timeout", 0)
        ):
            raise ValueError("invalid_attempts")
    if offset != len(rows):
        raise ValueError("invalid_attempts")
