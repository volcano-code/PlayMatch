"""Per-request HTTP evidence and offline compatibility with the P1.4 example."""

import gzip
import hashlib
import json
from copy import deepcopy
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
from playmatch import metadata_review, review_bundle, review_collection
from playmatch.catalog_import import digest
from playmatch.database import Database
from playmatch.metadata_review import apply_review, preview
from playmatch.models import GameRecord, MetadataReviewTarget, SteamDirectoryApp
from playmatch.providers import metadata_sources
from playmatch.review_bundle import ReviewError, make_candidate, read_json, validate_bundle
from playmatch.review_collection import collect_batch

EXAMPLES = Path(__file__).resolve().parents[2] / "docs/examples"
APPID = 4100000001
DLC = APPID + 1


def rehash(document):
    document["sha256"] = digest({k: v for k, v in document.items() if k != "sha256"})


async def synthetic(appids, fixture):
    attempts = []
    items, counts = await collect_batch(
        appids, fixture=fixture, attempts=attempts, rawg_key="private-environment-value"
    )
    return make_candidate(
        items,
        counts,
        attempts=attempts,
        mode="synthetic",
        provider="steam_rawg" if "rawg" in fixture else "steam_store",
    )


async def test_v2_records_http_attempts_in_execution_order_without_url_headers_or_body():
    fixture = read_json(EXAMPLES / "metadata-review-fixture.json")
    fixture["rawg"]["/games/90001"]["other"] = "private-body"
    candidate = await synthetic([DLC, APPID], fixture)
    assert candidate["schema_version"] == 2 and candidate["policy"] == "steam-store-rawg-v2"
    assert "private" not in json.dumps(candidate)
    attempts = candidate["http_attempts"]
    assert [(row["provider"], row["appid"]) for row in attempts] == [
        ("steam_store", DLC),
        ("steam_store", APPID),
        ("rawg", None),
        ("rawg", None),
        ("rawg", None),
    ]
    counts = candidate["observations"]
    assert counts["steam_store"]["requests"] == 2
    assert counts["rawg"]["requests"] == 3
    assert counts["rawg"]["skipped"] == 1
    bodies = [{str(appid): fixture["steam_store"][str(appid)]} for appid in (DLC, APPID)] + [
        fixture["rawg"][path] for path in ("/games", "/games/90001/stores", "/games/90001")
    ]
    for row, body in zip(attempts, bodies, strict=True):
        data = httpx.Response(200, json=body).content
        assert row == {
            "provider": row["provider"],
            "appid": row["appid"],
            "status": 200,
            "encoding": "identity",
            "response_bytes": len(data),
            "body_sha256": hashlib.sha256(data).hexdigest(),
        }
    validate_bundle(candidate)


async def test_optional_rawg_status_is_checked_even_when_steam_is_retained():
    fixture = read_json(EXAMPLES / "metadata-review-fixture.json")
    fixture["rawg"]["/games"] = 429
    candidate = await synthetic([APPID], fixture)
    primary, supplement = candidate["http_attempts"]
    assert primary["status"] == 200 and supplement["status"] == 429
    assert candidate["observations"]["rawg"]["reasons"] == {
        "request:rate_limited": 1,
        "record:rate_limited": 1,
    }
    assert set(candidate["items"][0]["facts"]) == {"steam_store"}
    supplement["status"] = 503
    rehash(candidate)
    with pytest.raises(ReviewError):
        validate_bundle(candidate)


class Chunks(httpx.AsyncByteStream):
    def __init__(self, wire, *, truncate=False):
        self.wire = wire
        self.truncate = truncate

    async def __aiter__(self):
        yield self.wire[:4]
        if self.truncate:
            raise httpx.ReadError("private transport context")
        yield self.wire[4:]


@pytest.mark.parametrize(
    ("status", "reason"),
    [
        (429, "rate_limited"),
        (403, "authentication_failed"),
        (503, "provider_unavailable"),
        (200, "network_unavailable"),
    ],
)
async def test_rawg_unread_or_truncated_stream_retains_primary_and_status(
    monkeypatch, status, reason
):
    primary = read_json(EXAMPLES / "metadata-review-fixture.json")["steam_store"][str(APPID)]

    def handler(request):
        if request.url.host == "store.steampowered.com":
            return httpx.Response(200, json={str(APPID): primary})
        return httpx.Response(status, stream=Chunks(b"private transport context", truncate=True))

    monkeypatch.setattr(
        review_collection, "_fixture_transport", lambda _: httpx.MockTransport(handler)
    )
    candidate = await synthetic([APPID], {"rawg": {}})
    assert set(candidate["items"][0]["facts"]) == {"steam_store"}
    assert candidate["observations"]["rawg"]["reasons"] == {
        "request:" + reason: 1,
        "record:" + reason: 1,
    }
    _, rawg = candidate["http_attempts"]
    assert rawg["status"] == status
    assert rawg["response_bytes"] is rawg["body_sha256"] is None
    assert "private" not in json.dumps(candidate)


async def test_rawg_oversize_stream_is_closed_without_buffering_remainder(monkeypatch):
    monkeypatch.setattr(metadata_sources, "MAX_RESPONSE_BYTES", 1024)
    primary = read_json(EXAMPLES / "metadata-review-fixture.json")["steam_store"][str(APPID)]

    class Oversize(httpx.AsyncByteStream):
        closed = False

        async def __aiter__(self):
            yield b"x" * 1024
            yield b"x"
            pytest.fail("RAWG response must stop at the first oversized chunk")

        async def aclose(self):
            self.closed = True

    body = Oversize()

    def handler(request):
        if request.url.host == "store.steampowered.com":
            return httpx.Response(200, json={str(APPID): primary})
        return httpx.Response(200, stream=body)

    monkeypatch.setattr(
        review_collection, "_fixture_transport", lambda _: httpx.MockTransport(handler)
    )
    candidate = await synthetic([APPID], {"rawg": {}})
    assert body.closed
    assert set(candidate["items"][0]["facts"]) == {"steam_store"}
    assert candidate["http_attempts"][1]["body_sha256"] is None
    assert candidate["observations"]["rawg"]["reasons"]["request:response_too_large"] == 1


async def test_v2_digest_covers_compressed_wire_bytes_while_payload_uses_decoded_body(monkeypatch):
    primary = read_json(EXAMPLES / "metadata-review-fixture.json")["steam_store"][str(APPID)]
    primary["ignored"] = "private raw data"
    decoded = json.dumps({str(APPID): primary}).encode()
    wire = gzip.compress(decoded, mtime=0)

    def handler(request):
        assert request.url.params["appids"] == str(APPID)
        return httpx.Response(
            200,
            headers={"Content-Encoding": "gzip", "Set-Cookie": "private cookie"},
            stream=Chunks(wire),
        )

    monkeypatch.setattr(
        review_collection, "_fixture_transport", lambda _: httpx.MockTransport(handler)
    )
    candidate = await synthetic([APPID], {})
    assert candidate["items"][0]["payload"]["title"] == "Synthetic Observatory"
    assert candidate["http_attempts"] == [
        {
            "provider": "steam_store",
            "appid": APPID,
            "status": 200,
            "encoding": "gzip",
            "response_bytes": len(wire),
            "body_sha256": hashlib.sha256(wire).hexdigest(),
        }
    ]
    assert "private" not in json.dumps(candidate)


@pytest.mark.parametrize(
    ("failure", "status", "reason"),
    [
        ("connection", None, "network_unavailable"),
        ("partial", 200, "network_unavailable"),
        ("limit", 429, "rate_limited"),
    ],
)
async def test_v2_stops_at_failed_request_and_never_attests_unread_bytes(
    monkeypatch, failure, status, reason
):
    def handler(request):
        appid = request.url.params["appids"]
        if appid == "1":
            return httpx.Response(200, json={"1": {"success": False}})
        assert appid == "2"
        if failure == "connection":
            raise httpx.ConnectError("private connection details")
        return httpx.Response(status, stream=Chunks(b"private body", truncate=True))

    monkeypatch.setattr(
        review_collection, "_fixture_transport", lambda _: httpx.MockTransport(handler)
    )
    candidate = await synthetic([1, 2, 3], {})
    attempts = candidate["http_attempts"]
    assert [row["appid"] for row in attempts] == [1, 2]
    assert attempts[1]["status"] == status
    assert attempts[1]["response_bytes"] is attempts[1]["body_sha256"] is None
    counts = candidate["observations"]["steam_store"]
    assert counts["requests"] == 2 and counts["failed"] == 1 and counts["rejected"] == 3
    assert counts["reasons"] == {"request:" + reason: 1, "record:" + reason: 3}
    assert "private" not in json.dumps(candidate)


async def test_v2_rejects_resealed_attempt_order_count_type_and_source_changes():
    candidate = await synthetic([APPID, DLC], read_json(EXAMPLES / "metadata-review-fixture.json"))
    rows = candidate["http_attempts"]
    mutations = [
        {"provider": "rawg"},
        {"appid": float(APPID)},
        {"status": "200"},
        {"status": 599},
        {"status": None},
        {"encoding": None},
        {"encoding": "private-encoding"},
        {"response_bytes": True},
        {"response_bytes": -1},
        {"response_bytes": None},
        {"body_sha256": None},
        {"body_sha256": "z" * 64},
        {"request_url": "private-url"},
    ]
    invalid_logs = [
        [],
        rows[:-1],
        rows + rows[:1],
        [rows[1], rows[0], *rows[2:]],
        rows[::-1],
        [*rows[:-1], {**rows[-1], "appid": APPID}],
    ]
    invalid_logs.extend([{**rows[0], **change}, *rows[1:]] for change in mutations)
    for invalid in invalid_logs:
        changed = {**candidate, "http_attempts": invalid}
        rehash(changed)
        with pytest.raises(ReviewError) as caught:
            validate_bundle(changed)
        assert "private" not in str(caught.value)
    for requests in (1, 3):
        changed = deepcopy(candidate)
        changed["observations"]["steam_store"].update(requests=requests, succeeded=requests)
        rehash(changed)
        with pytest.raises(ReviewError, match="invalid_observations"):
            validate_bundle(changed)


@pytest.mark.parametrize(
    ("actual", "altered"),
    [(429, 403), (401, 429), (503, 401), (429, None)],
)
async def test_v2_http_error_status_must_match_the_reported_cause(actual, altered):
    candidate = await synthetic([APPID], {"steam_store": actual})
    attempt = candidate["http_attempts"][0]
    assert attempt["status"] == actual
    attempt["status"] = altered
    if altered is None:
        attempt.update(encoding=None, response_bytes=None, body_sha256=None)
    rehash(candidate)
    with pytest.raises(ReviewError):
        validate_bundle(candidate)


async def test_v2_cannot_attest_an_empty_success_or_conflicting_byte_count():
    empty = hashlib.sha256(b"").hexdigest()
    candidate = await synthetic([APPID], read_json(EXAMPLES / "metadata-review-fixture.json"))
    for changes in (
        {"response_bytes": 0},
        {"body_sha256": empty},
        {"response_bytes": 0, "body_sha256": empty},
        {"response_bytes": None, "body_sha256": None},
    ):
        altered = deepcopy(candidate)
        altered["http_attempts"][0].update(changes)
        rehash(altered)
        with pytest.raises(ReviewError):
            validate_bundle(altered)


async def test_v2_empty_protocol_failure_is_still_an_observed_http_response(monkeypatch):
    transport = httpx.MockTransport(lambda _: httpx.Response(200, content=b""))
    monkeypatch.setattr(review_collection, "_fixture_transport", lambda _: transport)
    candidate = await synthetic([APPID], {})
    (attempt,) = candidate["http_attempts"]
    assert attempt["status"] == 200 and attempt["response_bytes"] == 0
    assert attempt["body_sha256"] == hashlib.sha256(b"").hexdigest()
    assert candidate["observations"]["steam_store"]["reasons"]["request:invalid_json"] == 1


@pytest.fixture
def archived(monkeypatch):
    # Freeze both clocks inside the historical review window, including on future CI runs.
    old = read_json(EXAMPLES / "metadata-review-synthetic.json")
    now = datetime.fromisoformat(old["created_at"])

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            assert tz == UTC
            return now

    monkeypatch.setattr(review_bundle, "datetime", Clock)
    monkeypatch.setattr(metadata_review, "database_now", lambda _: now.timestamp())
    return old


def test_unmodified_v1_review_revalidates_repreviews_and_replays_on_matching_target(
    archived, tmp_path
):
    candidate = archived["candidate"]
    assert "http_attempts" not in candidate
    assert (
        len(candidate["items"]) == 2 and candidate["observations"]["steam_store"]["requests"] == 1
    )
    validate_bundle(candidate)
    validate_bundle(archived, review=True)
    url = f"sqlite:///{tmp_path / 'legacy.db'}"
    db = Database(url)
    try:
        db.migrate()
        # Recreate the exact disposable target for the checked-in synthetic fixture.
        with db.sessions() as session, session.begin():
            session.get(MetadataReviewTarget, 1).target_id = archived["target_id"]
            for appid, name in ((APPID, "Synthetic Observatory"), (DLC, "Synthetic Soundtrack")):
                session.add(
                    SteamDirectoryApp(
                        appid=appid,
                        name=name,
                        name_normalized=name.casefold(),
                        first_seen=1,
                        last_seen=1,
                        source_modified=1,
                    )
                )
        assert preview(url, candidate, key=archived["key"]) == archived
        args = {"key": archived["key"], "confirm_sha256": archived["sha256"]}
        receipt = apply_review(url, archived, **args)
        assert receipt["inserted"] == receipt["rejected"] == 1
        assert apply_review(url, archived, **args) == receipt
        with db.sessions() as session:
            assert (
                session.get(GameRecord, f"steam-{APPID}").payload
                == candidate["items"][0]["payload"]
            )
            assert session.get(GameRecord, f"steam-{DLC}") is None
    finally:
        db.close()


def test_old_candidate_cannot_be_wrapped_in_v2_or_mixed_with_attempt_evidence(archived):
    for changes in (
        {"schema_version": 2, "policy": "steam-store-rawg-v2"},
        {"schema_version": 1, "policy": "steam-store-rawg-v2"},
        {"schema_version": 2, "policy": "steam-store-rawg-v1"},
    ):
        mixed = {**archived, **changes}
        rehash(mixed)
        with pytest.raises(ReviewError, match="unsupported_bundle"):
            validate_bundle(mixed, review=True)
    candidate = {**archived["candidate"], "http_attempts": []}
    rehash(candidate)
    with pytest.raises(ReviewError, match="unsupported_bundle"):
        validate_bundle(candidate)
